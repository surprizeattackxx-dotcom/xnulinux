#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""kcpatch.py KC: apply the hosted bring-up byte patches to Apple kexts inside a built kernel collection, in place.

Every patch names a fileset entry, a symbol from that entry's LC_SYMTAB, an offset, the exact original bytes and the
replacement. A patch whose original bytes do not match is an error (the collection is left untouched), so a different donor
build can never be patched blindly. A patch already applied is reported and skipped.

Patches
  sandbox-rootless-md0  com.apple.security.sandbox  _rootless_protect_device+0x130  74 1f -> 90 90
      Sandbox finds the root device's IOMedia through a cache of published IOMedia objects. A hosted root on a bare BSD
      memory disk (rd=md0) has no IOMedia, walk_all_root_devices() fails, and every vnode_check_open of a character
      device returned EIO (launchd's /dev/null, so it ran without stdio and libignition failed silently). With the
      branch removed a failed walk counts as "walked, nothing protected": the device is not rootless-protected.
"""
import struct
import sys

PATCHES = [
    ('sandbox-rootless-md0', 'com.apple.security.sandbox', '_rootless_protect_device', 0x130, bytes.fromhex('741f'),
     bytes.fromhex('9090')),
]

LC_SEGMENT_64, LC_SYMTAB, LC_FILESET_ENTRY = 0x19, 0x2, 0x80000035


def cmds(b, off):
    n = struct.unpack_from('<I', b, off + 16)[0]
    p = off + 32
    for _ in range(n):
        c, sz = struct.unpack_from('<II', b, p)
        yield c, p
        p += sz


def main():
    path = sys.argv[1]
    b = bytearray(open(path, 'rb').read())
    entries = {}
    segs = []
    for c, p in cmds(b, 0):
        if c == LC_FILESET_ENTRY:
            vm, fo, eid = struct.unpack_from('<QQI', b, p + 8)
            entries[bytes(b[p + eid:b.index(b'\0', p + eid)]).decode()] = fo
        elif c == LC_SEGMENT_64:
            vm, vs, fo, fs = struct.unpack_from('<QQQQ', b, p + 24)
            segs.append((vm, fo, fs))

    def fileoff(va):
        for vm, fo, fs in segs:
            if vm <= va < vm + fs:
                return fo + va - vm
        return None

    def symbol(entry_off, name):
        for c, p in cmds(b, entry_off):
            if c == LC_SYMTAB:
                symoff, nsyms, stroff, _ = struct.unpack_from('<IIII', b, p + 8)
                for i in range(nsyms):
                    strx, typ, sect, _, val = struct.unpack_from('<IBBhQ', b, symoff + 16 * i)
                    e = b.index(b'\0', stroff + strx)
                    if sect and bytes(b[stroff + strx:e]).decode(errors='replace') == name:
                        return val
        return None

    todo = []
    for pid, entry, sym, off, old, new in PATCHES:
        if entry not in entries:
            sys.exit(f'{pid}: no fileset entry {entry}')
        va = symbol(entries[entry], sym)
        if va is None:
            sys.exit(f'{pid}: {sym} not in {entry} symtab')
        fo = fileoff(va + off)
        cur = bytes(b[fo:fo + len(old)])
        if cur == new:
            print(f'{pid}: already applied at {va + off:#x}')
        elif cur == old:
            todo.append((pid, va + off, fo, new))
        else:
            sys.exit(f'{pid}: unexpected bytes {cur.hex()} at {va + off:#x} (want {old.hex()}); collection untouched')
    for pid, va, fo, new in todo:
        b[fo:fo + len(new)] = new
        print(f'{pid}: patched {va:#x}')
    if todo:
        open(path, 'wb').write(b)


if __name__ == '__main__':
    main()
