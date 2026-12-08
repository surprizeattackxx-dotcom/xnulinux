#!/usr/bin/env python3
"""mpocmp.py KC ENTRY_FILEOFF OPS_VA NSLOTS MAC_POLICY_H
Decode a kext's struct mac_policy_ops (format-11 chained pointers in the KC), name every slot from the kext's symtab
(hook_<name>) and compare the slot index with the field order of struct mac_policy_ops in our mac_policy.h."""
import re
import struct
import sys

import kcwhere as K

kc, fo, ops, nslots, hdr = sys.argv[1], int(sys.argv[2], 0), int(sys.argv[3], 16), int(sys.argv[4]), sys.argv[5]
b = open(kc, 'rb').read()

# lowest vmaddr of the KC (chained pointer targets are offsets from it) and vmaddr -> file offset
segs = []
n = struct.unpack_from('<I', b, 16)[0]
p = 32
for _ in range(n):
    c, sz = struct.unpack_from('<II', b, p)
    if c == 0x19:
        vm, vs, f, fs = struct.unpack_from('<QQQQ', b, p + 24)
        segs.append((vm, vs, f, fs))
    p += sz
base = min(s[0] for s in segs if s[1])


def off(va):
    for vm, vs, f, fs in segs:
        if vm <= va < vm + fs:
            return f + va - vm
    return None


syms = dict((v, nm) for v, nm in K.syms(b, fo))
src = open(hdr).read()
body = src[src.index('struct mac_policy_ops {'):]
body = body[:body.index('};')]
fields = re.findall(r'\bmpo_([A-Za-z0-9_]+)\s*;', body)

slots = []
for i in range(nslots):
    raw = struct.unpack_from('<Q', b, off(ops + 8 * i))[0]
    if raw == 0:
        slots.append(None)
        continue
    tgt = base + (raw & 0x3FFFFFFF)
    nm = syms.get(tgt, hex(tgt))
    slots.append(nm)

mism = 0
for i, nm in enumerate(slots):
    ours = fields[i] if i < len(fields) else '<past our struct>'
    if nm is None:
        continue
    name = nm[len('_hook_'):] if nm.startswith('_hook_') else nm
    flag = '' if name == ours else '   <-- MISMATCH'
    if flag:
        mism += 1
    print(f'{i:3d} kext {name:45s} ours {ours}{flag}')
print('our fields', len(fields), 'kext slots', nslots, 'mismatches', mism)
