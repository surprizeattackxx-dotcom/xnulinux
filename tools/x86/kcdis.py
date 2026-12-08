#!/usr/bin/env python3
"""kcdis.py KC ADDR [COUNT]: disassemble COUNT instructions at an unslid vmaddr of a kernel collection (top-level segments)."""
import struct
import sys

import capstone

b = open(sys.argv[1], 'rb').read()
addr = int(sys.argv[2], 16)
count = int(sys.argv[3]) if len(sys.argv) > 3 else 40
ncmds = struct.unpack_from('<I', b, 16)[0]
p = 32
for _ in range(ncmds):
    cmd, size = struct.unpack_from('<II', b, p)
    if cmd == 0x19:
        vm, vs, fo, fs = struct.unpack_from('<QQQQ', b, p + 24)
        if vm <= addr < vm + fs:
            o = fo + addr - vm
            md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
            for n, i in enumerate(md.disasm(b[o:o + 16 * count], addr)):
                if n >= count:
                    break
                print(f'{i.address:#x}: {i.bytes.hex():<22} {i.mnemonic} {i.op_str}')
            sys.exit(0)
    p += size
print('address not in a top-level segment')
