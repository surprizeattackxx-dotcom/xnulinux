#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""kcpatch.py KC: apply the hosted bring-up byte patches to Apple kexts inside a built kernel collection, in place.

Every patch names a fileset entry, a symbol from that entry's LC_SYMTAB, an offset, the exact original bytes and the
replacement. A patch whose original bytes do not match is an error (the collection is left untouched), so a different donor
build can never be patched blindly. A patch already applied is reported and skipped. A replacement may be a jump into a
kernel function (('jmp', SYMBOL)): the boot KC holds the kernel and its kexts at fixed distances, so a rel32 jmp reaches it.
Prelink-info patches replace an exact, unique, same-length piece of the __PRELINK_INFO XML (kext personalities).

Patches
  sandbox-rootless-md0  com.apple.security.sandbox  _rootless_protect_device+0x130  74 1f -> 90 90
      Sandbox finds the root device's IOMedia through a cache of published IOMedia objects. A hosted root on a bare BSD
      memory disk (rd=md0) has no IOMedia, walk_all_root_devices() fails, and every vnode_check_open of a character
      device returned EIO (launchd's /dev/null, so it ran without stdio and libignition failed silently). With the
      branch removed a failed walk counts as "walked, nothing protected": the device is not rootless-protected.
  smc-start / smc-readkey / smc-personality  com.apple.driver.AppleSMC
      DSMOS (Dont_Steal_Mac_OS_X) decrypts Apple-protected binaries (loginwindow) only after an AppleSMC answers
      smcReadKey('OSK0'/'OSK1'). There is no SMC on the hosted machine: AppleSMC's personality is retargeted from
      IOACPIPlatformDevice to IOPlatformDevice (the platform publishes an "APP0001" nub only when xnu.ko was given osk=),
      AppleSMC::start jumps to the kernel's linux64_smc_start (IOService::start + registerService, no hardware) and
      AppleSMCFamily::smcReadKey (DSMOS's vtable +0x850) to linux64_smc_read_key (OSK0/OSK1 from xnu.ko, else 0x84).
"""
import struct
import sys

KERNEL = 'com.apple.kernel'
PATCHES = [
    ('sandbox-rootless-md0', 'com.apple.security.sandbox', '_rootless_protect_device', 0x130, bytes.fromhex('741f'),
     bytes.fromhex('9090')),
    ('smc-start', 'com.apple.driver.AppleSMC', '__ZN8AppleSMC5startEP9IOService', 0, bytes.fromhex('554889e541'),
     ('jmp', '_linux64_smc_start')),
    ('smc-readkey', 'com.apple.driver.AppleSMC', '__ZN14AppleSMCFamily10smcReadKeyEjyPv', 0, bytes.fromhex('554889e549'),
     ('jmp', '_linux64_smc_read_key')),
]
_SMC_PERS = ('<string>APP0001</string>\n\t\t\t\t\t<key>IOPlatformHaltRestartAction</key>\n\t\t\t\t\t<integer>89000</integer>\n'
             '\t\t\t\t\t<key>IOPlatformPanicAction</key>\n\t\t\t\t\t<integer>89000</integer>\n\t\t\t\t\t<key>IOProbeScore</key>\n'
             '\t\t\t\t\t<integer>2000</integer>\n\t\t\t\t\t<key>IOProviderClass</key>\n\t\t\t\t\t<string>')
PLIST_PATCHES = [
    ('smc-personality', _SMC_PERS + 'IOACPIPlatformDevice</string>', _SMC_PERS + 'IOPlatformDevice</string>    '),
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
    prelink = None
    for c, p in cmds(b, 0):
        if c == LC_FILESET_ENTRY:
            vm, fo, eid = struct.unpack_from('<QQI', b, p + 8)
            entries[bytes(b[p + eid:b.index(b'\0', p + eid)]).decode()] = fo
        elif c == LC_SEGMENT_64:
            vm, vs, fo, fs = struct.unpack_from('<QQQQ', b, p + 24)
            segs.append((vm, fo, fs))
            if bytes(b[p + 8:p + 24]).rstrip(b'\0') == b'__PRELINK_INFO':
                prelink = (fo, fs)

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
        if isinstance(new, tuple):
            target = symbol(entries[KERNEL], new[1])
            if target is None:
                sys.exit(f'{pid}: kernel has no {new[1]} (XNU built without that apply-linux64-x86.py edit?)')
            rel = target - (va + off + 5)
            if not -2**31 <= rel < 2**31:
                sys.exit(f'{pid}: {new[1]} out of rel32 range')
            new = b'\xe9' + struct.pack('<i', rel)
        fo = fileoff(va + off)
        cur = bytes(b[fo:fo + len(old)])
        if cur == new:
            print(f'{pid}: already applied at {va + off:#x}')
        elif cur == old:
            todo.append((pid, va + off, fo, new))
        else:
            sys.exit(f'{pid}: unexpected bytes {cur.hex()} at {va + off:#x} (want {old.hex()}); collection untouched')
    for pid, old, new in PLIST_PATCHES:
        old, new = old.encode(), new.encode()
        assert len(old) == len(new), pid
        if prelink is None:
            sys.exit(f'{pid}: no __PRELINK_INFO segment')
        seg = bytes(b[prelink[0]:prelink[0] + prelink[1]])
        n_old, n_new = seg.count(old), seg.count(new)
        if n_new == 1 and n_old == 0:
            print(f'{pid}: already applied')
        elif n_old == 1 and n_new == 0:
            todo.append((pid, None, prelink[0] + seg.index(old), new))
        else:
            sys.exit(f'{pid}: prelink info has {n_old} originals / {n_new} patched copies (want 1/0); collection untouched')
    for pid, va, fo, new in todo:
        b[fo:fo + len(new)] = new
        print(f'{pid}: patched ' + (f'{va:#x}' if va is not None else 'prelink info'))
    if todo:
        open(path, 'wb').write(b)


if __name__ == '__main__':
    main()
