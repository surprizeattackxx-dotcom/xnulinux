#!/usr/bin/env python3
"""kcwhere.py KC ADDR... : name the fileset entry/segment/section holding each (unslid) address, plus the nearest symbol
from that entry's LC_SYMTAB when the entry has one."""
import struct
import sys

LC_SEGMENT_64, LC_SYMTAB, LC_FILESET_ENTRY = 0x19, 0x2, 0x80000035


def cmds(b, off):
    ncmds = struct.unpack_from('<I', b, off + 16)[0]
    p = off + 32
    for _ in range(ncmds):
        cmd, size = struct.unpack_from('<II', b, p)
        yield cmd, p, size
        p += size


def segs(b, off):
    out = []
    for cmd, p, _ in cmds(b, off):
        if cmd == LC_SEGMENT_64:
            name = b[p + 8:p + 24].rstrip(b'\0').decode()
            vm, vs = struct.unpack_from('<QQ', b, p + 24)
            nsect = struct.unpack_from('<I', b, p + 64)[0]
            sects = []
            for i in range(nsect):
                q = p + 72 + 80 * i
                sn = b[q:q + 16].rstrip(b'\0').decode()
                sa, ss = struct.unpack_from('<QQ', b, q + 32)
                sects.append((sn, sa, ss))
            out.append((name, vm, vs, sects))
    return out


def syms(b, off):
    for cmd, p, _ in cmds(b, off):
        if cmd == LC_SYMTAB:
            symoff, nsyms, stroff, _ = struct.unpack_from('<IIII', b, p + 8)
            res = []
            for i in range(nsyms):
                q = symoff + 16 * i
                strx, typ, sect, _, val = struct.unpack_from('<IBBhQ', b, q)
                if sect and not (typ & 0xe0) and val:
                    e = b.index(b'\0', stroff + strx)
                    res.append((val, b[stroff + strx:e].decode(errors='replace')))
            return sorted(res)
    return []


def main():
    b = open(sys.argv[1], 'rb').read()
    entries = []
    for cmd, p, _ in cmds(b, 0):
        if cmd == LC_FILESET_ENTRY:
            vm, fo, eid = struct.unpack_from('<QQI', b, p + 8)
            name = b[p + eid:b.index(b'\0', p + eid)].decode()
            entries.append((name, fo))
    for a in sys.argv[2:]:
        addr = int(a, 16)
        hit = None
        for name, fo in entries:
            for sn, vm, vs, sects in segs(b, fo):
                if vm <= addr < vm + vs and sn != '__LINKEDIT':
                    sec = next((s for s, sa, ss in sects if sa <= addr < sa + ss), '?')
                    hit = (name, fo, sn, sec)
                    break
            if hit:
                break
        if not hit:
            print(a, 'not in any entry')
            continue
        name, fo, sn, sec = hit
        s = syms(b, fo)
        near = max((x for x in s if x[0] <= addr), default=None)
        sym = f'{near[1]}+{addr - near[0]:#x}' if near else '(no symtab)'
        print(a, name, sn, sec, sym)


if __name__ == '__main__':
    main()
