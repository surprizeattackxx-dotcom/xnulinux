#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Resolve HFS+ file hard links in a tree that 7z extracted from an HFS+ volume.

    hfslinks.py HFS_PARTITION_IMAGE EXTRACTED_VOLUME_DIR [--dry-run]

HFS+ stores a file hard link as an empty catalog file record with Finder type 'hlnk' and creator 'hfs+' whose BSD `special`
field is the number N of the real file, "[HFS+ Private Data]/iNodeN" (TN1150, "Hard Links"). 7z extracts the link as an empty
file. This reads the catalog B-tree of the raw partition (e.g. `dmg extract BaseSystem.dmg part.img 3`), names every link by
walking parent IDs, and replaces each empty file in EXTRACTED_VOLUME_DIR (the directory 7z made for the volume, which holds
"[HFS+ Private Data]") with a hard link (same file system) to its iNode file. Directory hard links are reported, not handled.
Stdlib only; the image is only read.
"""
import os
import struct
import sys
from collections import Counter

PRIV = '[HFS+ Private Data]'


def main():
    args = [a for a in sys.argv[1:] if a != '--dry-run']
    dry = '--dry-run' in sys.argv
    img, tree = args
    f = open(img, 'rb')

    def rd(off, n):
        f.seek(off)
        return f.read(n)

    vh = rd(1024, 512)
    sig = vh[0:2]
    if sig not in (b'H+', b'HX'):
        sys.exit('not an HFS+/HFSX volume header: %r' % sig)
    bsize = struct.unpack_from('>I', vh, 40)[0]
    cat = vh[0x110:0x110 + 80]
    logical = struct.unpack_from('>Q', cat, 0)[0]
    exts = [struct.unpack_from('>II', cat, 16 + 8 * i) for i in range(8)]
    covered = sum(c for _, c in exts) * bsize
    if covered < logical:
        sys.exit('catalog file continues in the extents overflow file (not handled)')

    def cat_read(off, n):
        out, pos = b'', 0
        for start, count in exts:
            ln = count * bsize
            if off < pos + ln and n:
                a = off - pos
                take = min(n, ln - a)
                out += rd(start * bsize + a, take)
                off += take
                n -= take
            pos += ln
        return out

    hdr = cat_read(0, 512)
    depth, root, leafrecs, first_leaf, last_leaf, nodesize = struct.unpack_from('>HIIIIH', hdr, 14)
    names = {}          # cnid -> (parent, name) for folders and files
    links = []          # (parent, name, inode)
    dirlinks = 0
    kinds = Counter()
    node = first_leaf
    while node:
        nd = cat_read(node * nodesize, nodesize)
        flink, blink, kind, height, nrec = struct.unpack_from('>IIbBH', nd, 0)
        assert kind == -1, 'expected a leaf node'
        offs = struct.unpack_from('>%dH' % (nrec + 1), nd, nodesize - 2 * (nrec + 1))[::-1]
        for i in range(nrec):
            r = offs[i]
            klen, parent, nlen = struct.unpack_from('>HIH', nd, r)
            name = nd[r + 8:r + 8 + 2 * nlen].decode('utf-16-be').translate({ord('/'): ':', ord(':'): '/'})
            rec = r + 2 + klen
            rtype = struct.unpack_from('>H', nd, rec)[0]
            kinds[rtype] += 1
            if rtype == 1:                                   # folder
                names[struct.unpack_from('>I', nd, rec + 8)[0]] = (parent, name)
            elif rtype == 2:                                 # file
                cnid = struct.unpack_from('>I', nd, rec + 8)[0]
                names[cnid] = (parent, name)
                special = struct.unpack_from('>I', nd, rec + 44)[0]
                ftype, creator = nd[rec + 48:rec + 52], nd[rec + 52:rec + 56]
                if (ftype, creator) == (b'hlnk', b'hfs+'):
                    links.append((parent, name, special))
                elif (ftype, creator) == (b'fdrp', b'MACS'):
                    dirlinks += 1
        node = flink

    def path(cnid):
        parts = []
        while cnid in names and cnid != 2:
            parent, name = names[cnid]
            parts.append(name)
            cnid = parent
        return '/'.join(reversed(parts))

    print('catalog records by type %s; file hard links %d (to %d iNodes); directory hard links %d' % (
        dict(kinds), len(links), len({n for _, _, n in links}), dirlinks))
    done = missing = notempty = 0
    for parent, name, inode in links:
        rel = (path(parent) + '/' + name).lstrip('/')
        dst = os.path.join(tree, rel)
        src = os.path.join(tree, PRIV, 'iNode%d' % inode)
        if not os.path.exists(src) or not os.path.lexists(dst):
            missing += 1
            if missing <= 5:
                print('  missing:', rel, '->', 'iNode%d' % inode, os.path.exists(src), os.path.lexists(dst))
            continue
        if os.path.getsize(dst) != 0:
            notempty += 1
            continue
        if not dry:
            os.unlink(dst)
            os.link(src, dst)
        done += 1
    print('resolved %d, missing %d, not empty (left alone) %d%s' % (done, missing, notempty, ' (dry run)' if dry else ''))
    return 1 if missing else 0


if __name__ == '__main__':
    sys.exit(main())
