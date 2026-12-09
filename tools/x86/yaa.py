#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Stream the payloadv2 pbzx/YAA chunks of an Apple update asset zip.

usage: yaa.py list  <zip|dir> <index.tsv>
       yaa.py grab  <zip|dir> <outdir> <regex> [<regex> ...]   (extract matching regular files / symlinks)
       yaa.py owners <zip|dir> <owners.tsv>  (entries not owned by root:wheel: path uid gid mode)
       yaa.py tree  <zip|dir> <outdir>      (the whole system: dirs, files, symlinks, modes, mtimes; then the hardlink
                                             groups of links.txt: '=path' starts a group, '+path' links to it)
<zip|dir>: the update asset zip, or an extracted AssetData/payloadv2 directory holding payload.NNN.

pbzx: 'pbzx' + u64 flags, then blocks of (u64 usize, u64 csize, data); csize==usize means stored, else xz.
YAA entry: 'YAA1' + u16 header length (whole header incl. these 6 bytes), then fields: 3-char key + type char:
  '1','2','4','8' = u8/u16/u32/u64   'P' = u16 length + string   'T' = 12 bytes timespec   'F' = u16-prefixed blob
  'A' = blob whose u16 size is in the header, 'B' = blob whose u32 size is in the header (data follows the header)
"""
import lzma
import os
import re
import struct
import sys
import zipfile


def pbzx_stream(zf, names):
    for n in names:
        with (zf.open(n) if zf else open(n, 'rb')) as f:
            if f.read(4) != b'pbzx':
                raise SystemExit('bad pbzx in ' + n)
            f.read(8)
            while True:
                h = f.read(16)
                if len(h) < 16:
                    break
                usz, csz = struct.unpack('>QQ', h)
                d = f.read(csz)
                if len(d) < csz:
                    raise SystemExit('short block in ' + n)
                yield lzma.decompress(d) if d[:6] == b'\xfd7zXZ\x00' else d


class Buf:
    def __init__(self, it):
        self.it, self.b, self.pos = it, bytearray(), 0
        self.total = 0

    def read(self, n):
        while len(self.b) - self.pos < n:
            try:
                self.b += next(self.it)
            except StopIteration:
                break
            if self.pos > (1 << 24):
                del self.b[:self.pos]
                self.pos = 0
        r = bytes(self.b[self.pos:self.pos + n])
        self.pos += len(r)
        self.total += len(r)
        return r

    def skip(self, n):
        while n > 0:
            c = min(n, 1 << 22)
            if len(self.read(c)) < c:
                return
            n -= c


def entries(buf):
    while True:
        h = buf.read(6)
        if len(h) < 6:
            return
        if h[:4] != b'YAA1':
            raise SystemExit('lost sync at %d: %r' % (buf.total, h))
        hl = struct.unpack('<H', h[4:6])[0]
        body = buf.read(hl - 6)
        e, blobs, i = {}, [], 0
        while i < len(body):
            k, t = body[i:i + 3].decode(), chr(body[i + 3])
            i += 4
            if t == '1':
                v = body[i]; i += 1
            elif t == '2':
                v = struct.unpack('<H', body[i:i + 2])[0]; i += 2
            elif t == '4':
                v = struct.unpack('<I', body[i:i + 4])[0]; i += 4
            elif t == '8':
                v = struct.unpack('<Q', body[i:i + 8])[0]; i += 8
            elif t == 'P':
                n = struct.unpack('<H', body[i:i + 2])[0]; v = body[i + 2:i + 2 + n].decode(errors='replace'); i += 2 + n
            elif t == 'T':
                v = body[i:i + 12]; i += 12
            elif t == 'S':
                v = body[i:i + 8]; i += 8
            elif t == 'A':
                v = struct.unpack('<H', body[i:i + 2])[0]; i += 2; blobs.append((k, v))
            elif t == 'B':
                v = struct.unpack('<I', body[i:i + 4])[0]; i += 4; blobs.append((k, v))
            elif t == 'F':
                n = struct.unpack('<H', body[i:i + 2])[0]; v = body[i + 2:i + 2 + n]; i += 2 + n
            else:
                raise SystemExit('unknown field %s%s' % (k, t))
            e[k] = v
        yield e, blobs


def copy_blobs(buf, blobs, o):
    """Consume an entry's data blobs in order, writing only DAT (file contents) to o (None: discard)."""
    for k, size in blobs:
        if k != 'DAT' or o is None:
            buf.skip(size)
            continue
        left = size
        while left:
            c = buf.read(min(left, 1 << 22))
            if not c:
                raise SystemExit('truncated data')
            o.write(c)
            left -= len(c)


def tree(buf, outdir, links):
    n = nf = 0
    dirs = []
    for e, blobs in entries(buf):
        p = e.get('PAT', '')
        t = e.get('TYP')
        dst = os.path.join(outdir, p.lstrip('/')) if p else outdir
        mode = e.get('MOD', 0o644) & 0o7777
        if t == ord('D'):
            os.makedirs(dst, exist_ok=True)
            dirs.append((dst, mode, e.get('MTM')))
            copy_blobs(buf, blobs, None)
        elif t == ord('F'):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, 'wb') as o:
                copy_blobs(buf, blobs, o)
            os.chmod(dst, mode)
            m = e.get('MTM')
            if m:
                s_, = struct.unpack('<Q', m[:8])
                os.utime(dst, (s_, s_))
            nf += 1
        elif t == ord('L'):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.lexists(dst):
                os.unlink(dst)
            os.symlink(e.get('LNK', ''), dst)
            copy_blobs(buf, blobs, None)
        else:
            print('skip', chr(t) if t else '?', p)
            copy_blobs(buf, blobs, None)
        n += 1
        if n % 50000 == 0:
            print(n, 'entries', buf.total >> 20, 'MiB', flush=True)
    for d, mode, m in reversed(dirs):
        os.chmod(d, mode | 0o700)	# keep owner-writable so the tree can be edited and removed
        if m:
            s_, = struct.unpack('<Q', m[:8])
            os.utime(d, (s_, s_))
    nl = 0
    if links and os.path.exists(links):
        head = None
        for l in open(links, encoding='utf-8', errors='surrogateescape'):
            l = l.rstrip('\n')
            if l[:1] == '=':
                head = os.path.join(outdir, l[1:])
            elif l[:1] == '+' and head:
                dst = os.path.join(outdir, l[1:])
                if os.path.exists(head):
                    if os.path.lexists(dst):
                        os.unlink(dst)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    os.link(head, dst)
                    nl += 1
    print('entries', n, 'files', nf, 'hardlinks', nl)


def main():
    mode, zpath = sys.argv[1], sys.argv[2]
    if os.path.isdir(zpath):
        zf, links = None, os.path.join(zpath, 'links.txt')
        names = sorted(os.path.join(zpath, n) for n in os.listdir(zpath) if re.fullmatch(r'payload\.\d+', n))
    else:
        zf, links = zipfile.ZipFile(zpath), None
        names = sorted(n for n in zf.namelist() if re.search(r'AssetData/payloadv2/payload\.\d+$', n))
    buf = Buf(pbzx_stream(zf, names))
    if mode == 'tree':
        tree(buf, sys.argv[3], links)
        return
    if mode == 'owners':
        # every entry not owned by root:wheel: path, uid, gid, mode (octal) -- mkhfsplus.py --owners applies them
        with open(sys.argv[3], 'w') as out:
            for e, blobs in entries(buf):
                copy_blobs(buf, blobs, None)
                u, g = e.get('UID', 0), e.get('GID', 0)
                if u or g:
                    out.write('%s\t%d\t%d\t%o\n' % (e.get('PAT', ''), u, g, e.get('MOD', 0) & 0o7777))
        return
    n = 0
    if mode == 'list':
        out = open(sys.argv[3], 'w')
        for e, blobs in entries(buf):
            size = sum(s for _, s in blobs)
            out.write('%s\t%s\t%d\t%s\n' % (e.get('TYP', '?'), e.get('PAT', ''), size, ','.join(k for k, _ in blobs)))
            buf.skip(size)
            n += 1
            if n % 20000 == 0:
                out.flush()
                print(n, buf.total >> 20, 'MiB', flush=True)
        out.close()
        print('entries', n)
    else:
        outdir = sys.argv[3]
        pats = [re.compile(p) for p in sys.argv[4:]]
        for e, blobs in entries(buf):
            size = sum(s for _, s in blobs)
            p = e.get('PAT', '')
            if any(r.search(p) for r in pats) and e.get('TYP') in (ord('F'), ord('L')):
                dst = os.path.join(outdir, p.lstrip('/'))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if e.get('TYP') == ord('L'):
                    try:
                        os.symlink(e.get('LNK', ''), dst)
                    except FileExistsError:
                        pass
                    buf.skip(size)
                else:
                    with open(dst, 'wb') as o:
                        copy_blobs(buf, blobs, o)
                    print('extracted', p, size, flush=True)
            else:
                buf.skip(size)


main()
