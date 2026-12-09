#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Print the segment slots of com.apple.kernel in an x86_64 MH_FILESET kernel collection, and optionally check that a
source-built kernel's segments fit them (the gap up to the next occupied range in the collection).

    kcslots.py KC [--kernel KERNEL.macho] [--relink-args]

--relink-args prints the `a SEG OFFSET` lines for kc-relink.sh (offsets from 0xffffff8000000000).
"""
import struct
import sys

LC_SEGMENT_64, LC_FILESET_ENTRY = 0x19, 0x80000035
BASE = 0xffffff8000000000


def segs(data, off0=0):
    magic, cpu, sub, ftype, ncmds, sizeofcmds, flags, _ = struct.unpack_from('<8I', data, off0)
    assert magic == 0xfeedfacf, hex(magic)
    off, out, entries = off0 + 32, [], []
    for _ in range(ncmds):
        c, l = struct.unpack_from('<II', data, off)
        if c == LC_SEGMENT_64:
            name = data[off + 8:off + 24].split(b'\0')[0].decode()
            vm, vs, fo, fs = struct.unpack_from('<4Q', data, off + 24)
            out.append((name, vm, vs, fo, fs))
        elif c == LC_FILESET_ENTRY:
            vm, fo, sid = struct.unpack_from('<QQI', data, off + 8)
            eid = data[off + sid:off + l].split(b'\0')[0].decode()
            entries.append((eid, vm, fo))
        off += l
    return ftype, out, entries


def main():
    args = sys.argv[1:]
    kpath = None
    if '--kernel' in args:
        i = args.index('--kernel')
        kpath = args[i + 1]
        del args[i:i + 2]
    relink = '--relink-args' in args
    args = [a for a in args if a != '--relink-args']
    kc = open(args[0], 'rb').read()
    _, top, entries = segs(kc)
    kent = [e for e in entries if e[0] == 'com.apple.kernel']
    assert kent, 'no com.apple.kernel entry'
    _, ksegs, _ = segs(kc, kent[0][2])
    # every occupied range in the collection except the kernel's own segments
    occupied = []
    for eid, vm, fo in entries:
        if eid == 'com.apple.kernel':
            continue
        _, es, _ = segs(kc, fo)
        occupied += [(s[1], s[1] + s[2]) for s in es if s[2]]
    occupied.sort()
    print('collection entries: %d' % len(entries))
    print('%-18s %-18s %-10s %-10s' % ('segment', 'vmaddr', 'vmsize', 'room'))
    room = {}
    for name, vm, vs, fo, fs in ksegs:
        nxt = min([a for a, b in occupied if a >= vm] + [vm + (1 << 40)])
        nxtk = min([s[1] for s in ksegs if s[1] > vm] + [nxt])
        room[name] = min(nxt, nxtk) - vm
        print('%-18s %#-18x %#-10x %#-10x' % (name, vm, vs, room[name]))
    if relink:
        print(' '.join('a %s %#x;' % (n, vm - BASE) for n, vm, vs, fo, fs in ksegs))
    if kpath:
        _, nsegs, _ = segs(open(kpath, 'rb').read())
        bad = 0
        for name, vm, vs, fo, fs in nsegs:
            r = room.get(name)
            ok = r is None or vs <= r
            bad += not ok
            print('new %-14s vmsize %#-10x room %s %s' % (name, vs, hex(r) if r is not None else '-', 'OK' if ok else 'TOO BIG'))
        return 1 if bad else 0
    return 0


if __name__ == '__main__':
    sys.exit(main())
