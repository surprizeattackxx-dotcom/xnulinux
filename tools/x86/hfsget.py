#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Copy one file's data fork out of an HFS+ image, following the extents overflow B-tree (7z does not: a large, fragmented
file written by the hosted system comes out truncated, with "Headers Error").

    hfsget.py IMAGE /path/in/volume OUT
    hfsget.py --head IMAGE /path [N]                (size and the first N bytes, hex)
    hfsget.py --sparse-to-raw IMAGE /path.sparseimage OUT  (an Apple sparse image inside the volume -> raw, holes kept)

Reads the volume header, walks every catalog leaf record to map (parentID, name) -> CNID, resolves the path from the root
folder (CNID 2), then gathers the file's first eight extents plus the overflow records (forkType 0, that fileID) in start-block
order and copies exactly logicalSize bytes. Stdlib only; the image is only read.
"""
import struct
import sys


def extents(b, off):
    return [struct.unpack_from('>II', b, off + 8 * i) for i in range(8)]


def fork(vh, off):
    size, = struct.unpack_from('>Q', vh, off)
    total, = struct.unpack_from('>I', vh, off + 12)
    return size, total, extents(vh, off + 16)


def read_fork(f, bs, exts, length):
    out = bytearray()
    for start, cnt in exts:
        if not cnt or len(out) >= length:
            continue
        f.seek(start * bs)
        out += f.read(cnt * bs)
    return bytes(out[:length])


def leaves(data):
    nsize, = struct.unpack_from('>H', data, 32)
    first, = struct.unpack_from('>I', data, 24)
    n = first
    while n:
        node = data[n * nsize:(n + 1) * nsize]
        flink, _, kind, _, nrec = struct.unpack_from('>IIbBH', node, 0)
        if kind != -1:
            raise SystemExit('not a leaf node %d' % n)
        for i in range(nrec):
            o, = struct.unpack_from('>H', node, nsize - 2 * (i + 1))
            yield node, o
        n = flink


class HfsFile:
    """A file's data fork inside an HFS+ image, read by offset through its extents."""

    def __init__(self, f, bs, size, exts):
        self.f, self.bs, self.size = f, bs, size
        self.runs = []  # (file offset, image offset, length)
        pos = 0
        for start, cnt in exts:
            if cnt:
                self.runs.append((pos, start * bs, cnt * bs))
                pos += cnt * bs

    def pread(self, off, n):
        out = bytearray()
        n = max(0, min(n, self.size - off))
        for fo, io, ln in self.runs:
            if not n:
                break
            if fo <= off < fo + ln:
                k = min(n, fo + ln - off)
                self.f.seek(io + off - fo)
                out += self.f.read(k)
                off += k
                n -= k
        return bytes(out)


def locate(img, path):
    f = open(img, 'rb')
    f.seek(1024)
    vh = f.read(512)
    assert vh[:2] in (b'H+', b'HX'), 'no HFS+ header'
    bs, = struct.unpack_from('>I', vh, 40)
    ex_size, _, ex_exts = fork(vh, 192)
    cat_size, _, cat_exts = fork(vh, 272)
    ext_tree = read_fork(f, bs, ex_exts, ex_size)
    # overflow extents of every file (the catalog's own included): fileID -> [(startBlock, (start, count)...)]
    over = {}
    for node, o in leaves(ext_tree):
        klen, = struct.unpack_from('>H', node, o)
        ftype, _, fid, sblk = struct.unpack_from('>BBII', node, o + 2)
        if ftype == 0:
            over.setdefault(fid, []).append((sblk, extents(node, o + 2 + klen)))
    cat_all = list(cat_exts) + [e for _, es in sorted(over.get(4, [])) for e in es]
    cat = read_fork(f, bs, cat_all, cat_size)
    names = {}
    files = {}
    for node, o in leaves(cat):
        klen, = struct.unpack_from('>H', node, o)
        parent, nlen = struct.unpack_from('>IH', node, o + 2)
        name = node[o + 8:o + 8 + 2 * nlen].decode('utf-16-be')
        r = o + 2 + klen
        rtype, = struct.unpack_from('>h', node, r)
        if rtype == 1:  # folder
            cnid, = struct.unpack_from('>I', node, r + 8)
            names[(parent, name)] = cnid
        elif rtype == 2:  # file
            cnid, = struct.unpack_from('>I', node, r + 8)
            names[(parent, name)] = cnid
            files[cnid] = fork(node, r + 88)
    cnid = 2
    for part in [p for p in path.split('/') if p]:
        if (cnid, part) not in names:
            raise SystemExit('not found: %s (at %r)' % (path, part))
        cnid = names[(cnid, part)]
    if cnid not in files:
        raise SystemExit('not a file: ' + path)
    size, total, first = files[cnid]
    allx = list(first) + [e for _, es in sorted(over.get(cnid, [])) for e in es]
    got = sum(c for _, c in allx)
    if got < total:
        raise SystemExit('extents cover %d of %d blocks' % (got, total))
    return HfsFile(f, bs, size, allx)


def sparse_to_raw(hf, out):
    """An Apple sparse image (UDSP) to a raw image; absent bands stay holes in OUT.

    Layout (from hdiutil's own output): a chain of 4 KiB headers, each followed by the bands its table lists.
      first:        'sprs', u32 version (3), u32 sectors per band, u32 1, u32 total sectors, u64 next header (at 20),
                    table at 64: 1008 u32 entries
      continuation: 'sprs', u32 0, u32 1, u64 next header (at 12), table at 56: 1010 u32 entries
    An entry is the 1-based image band number (0: unused) of the band stored at that slot; next header 0 ends the chain."""
    h = hf.pread(0, 4096)
    magic, ver, spb, _, nsect = struct.unpack_from('>4sIIII', h, 0)
    if magic != b'sprs' or ver != 3:
        raise SystemExit('not a version 3 sparse image (%r v%d)' % (magic, ver))
    band = spb * 512
    nxt, = struct.unpack_from('>Q', h, 20)
    tab, cnt = 64, 1008
    off = 0
    used = 0
    with open(out, 'wb') as o:
        o.truncate(nsect * 512)
        while True:
            for i in range(cnt):
                b, = struct.unpack_from('>I', h, tab + 4 * i)
                if not b:
                    continue
                data = hf.pread(off + 4096 + i * band, band)
                if data.count(0) != len(data):
                    o.seek((b - 1) * band)
                    o.write(data)
                used += 1
            if not nxt:
                break
            off = nxt
            h = hf.pread(off, 4096)
            if h[:4] != b'sprs':
                raise SystemExit('no sparse image header at %#x' % off)
            nxt, = struct.unpack_from('>Q', h, 12)
            tab, cnt = 56, 1010
    print('sparse image: %d sectors, band %d KiB, %d bands stored -> %s' % (nsect, band >> 10, used, out))


def main():
    args = sys.argv[1:]
    mode = 'copy'
    if args and args[0] in ('--sparse-to-raw', '--head'):
        mode = args.pop(0)
    img, path = args[0], args[1]
    hf = locate(img, path)
    if mode == '--head':
        print(hf.size, hf.pread(0, int(args[2]) if len(args) > 2 else 128).hex())
        return
    out = args[2]
    if mode == '--sparse-to-raw':
        sparse_to_raw(hf, out)
        return
    left = hf.size
    with open(out, 'wb') as o:
        for fo, io, ln in hf.runs:
            if not left:
                break
            hf.f.seek(io)
            n = min(ln, left)
            while n:
                c = hf.f.read(min(n, 64 << 20))
                o.write(c)
                n -= len(c)
                left -= len(c)
    print('wrote', out, hf.size, 'bytes,', len(hf.runs), 'extents')


main()
