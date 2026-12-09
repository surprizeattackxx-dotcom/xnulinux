#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Copy one file's data fork out of an HFS+ image, following the extents overflow B-tree (7z does not: a large, fragmented
file written by the hosted system comes out truncated, with "Headers Error").

    hfsget.py IMAGE /path/in/volume OUT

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


def main():
    img, path, out = sys.argv[1:4]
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
    left = size
    with open(out, 'wb') as o:
        for start, cnt in allx:
            if not cnt or not left:
                continue
            f.seek(start * bs)
            n = min(cnt * bs, left)
            while n:
                c = f.read(min(n, 64 << 20))
                o.write(c)
                n -= len(c)
                left -= len(c)
    print('wrote', out, size, 'bytes,', len([e for e in allx if e[1]]), 'extents')


main()
