# SPDX-License-Identifier: GPL-2.0-only
"""How do the kexts of an x86_64 MH_FILESET kernel collection reach the kernel?  usage: kcscan.py KC [bundle-regex]"""
import re
import struct
import sys
from collections import Counter

import capstone as C
from capstone import x86

d = open(sys.argv[1], 'rb').read()
want = re.compile(sys.argv[2]) if len(sys.argv) > 2 else None
n = struct.unpack_from('<I', d, 16)[0]
off, entries, top = 32, [], []
for i in range(n):
    c, l = struct.unpack_from('<II', d, off)
    if c == 0x19:
        nm, va, vs, fo, fs = struct.unpack_from('<16s4Q', d, off + 8)
        top.append((va, vs, fo, fs))
    if c == 0x80000035:
        vmaddr, fileoff, nmoff = struct.unpack_from('<QQI', d, off + 8)
        entries.append((d[off + nmoff:off + l].split(b'\0')[0].decode(), vmaddr, fileoff))
    off += l


def fileoff(va):
    for v, vs, fo, fs in top:
        if v <= va < v + fs:
            return fo + va - v


def macho_sections(foff):
    """(segname, sectname, va, size, flags) for the Mach-O header at file offset foff"""
    ncmds = struct.unpack_from('<I', d, foff + 16)[0]
    p, out = foff + 32, []
    for _ in range(ncmds):
        c, l = struct.unpack_from('<II', d, p)
        if c == 0x19:
            nsec = struct.unpack_from('<I', d, p + 64)[0]
            for k in range(nsec):
                q = p + 72 + k * 80
                sn, sg, sva, ssz = struct.unpack_from('<16s16s2Q', d, q)
                fl = struct.unpack_from('<I', d, q + 64)[0]
                out.append((sg.split(b'\0')[0].decode(), sn.split(b'\0')[0].decode(), sva, ssz, fl))
        p += l
    return out


kern = next(e for e in entries if e[0] == 'com.apple.kernel')
ksec = macho_sections(kern[2])
kranges = [(s[2], s[2] + s[3]) for s in ksec if s[3]]
klo, khi = min(a for a, _ in kranges), max(b for _, b in kranges)
print('kernel spans %#x-%#x, %d sections' % (klo, khi, len(ksec)))


def in_kernel(a):
    return any(lo <= a < hi for lo, hi in kranges)


md = C.Cs(C.CS_ARCH_X86, C.CS_MODE_64)
md.detail = True
tot = Counter()
per = {}
for name, va, fo in entries:
    if name == 'com.apple.kernel' or (want and not want.search(name)):
        continue
    t = Counter()
    for sg, sn, sva, ssz, fl in macho_sections(fo):
        if not fl & 0x80000400:
            continue
        o = fileoff(sva)
        if o is None:
            continue
        for i in md.disasm(d[o:o + ssz], sva):
            t['insns'] += 1
            if i.mnemonic in ('call', 'jmp') and i.op_str.startswith('0x'):
                if in_kernel(int(i.op_str, 16)):
                    t['direct_call_jmp'] += 1
                continue
            for op in i.operands:
                if op.type == x86.X86_OP_MEM and op.mem.base == x86.X86_REG_RIP:
                    tgt = i.address + i.size + op.mem.disp
                    if in_kernel(tgt):
                        t['rip_into_kernel'] += 1
    per[name] = t
    tot.update(t)
print('kexts scanned', len(per))
print(dict(tot))
worst = sorted(per.items(), key=lambda kv: -(kv[1]['direct_call_jmp'] + kv[1]['rip_into_kernel']))[:6]
for k, v in worst:
    print(' ', k, dict(v))
