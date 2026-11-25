#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Wrap a source-built x86_64 XNU kernel (MH_EXECUTE) into a minimal MH_FILESET kernel collection that holds only the kernel.

    mkfileset.py KERNEL OUTPUT [--hdr-off 0x8000]

The kernel's bytes are not moved. The collection's top-level header is written into unused padding of the kernel's __TEXT segment
(between its Mach-O header and its first section), and the kernel's own header gets MH_DYLIB_IN_CACHE, which is what XNU tests
(kernel_mach_header_is_in_fileset). XNU then takes the MH_FILESET path of i386_slide_and_rebase_image(): the boot-args block carries the
header's physical address in KC_hdrs_vaddr (xnu.ko finds it by scanning for the MH_FILESET header), kernel_collection_slide() finds no
chained fixups and returns, and kernel_collection_adjust_mh_addrs() slides every header and symbol, including the kernel's.

Top-level load commands: a __TEXT segment that is just the header page (kernel_collection_slide() derives the slide as
header address - vmaddr of the segment named __TEXT, so it must start at the header), the kernel's own __TEXT renamed __TEXT_EXEC, every
other kernel segment as it is (no sections), and one LC_FILESET_ENTRY for com.apple.kernel. The segments span the kernel so that
kc_highest_nonlinkedit_vmaddr (ml_static_mfree's bound) covers all of it.
"""
import struct
import sys

MH_FILESET, MH_DYLIB_IN_CACHE = 12, 0x80000000
LC_SEGMENT_64, LC_FILESET_ENTRY = 0x19, 0x80000035
CPU_X86_64, CPU_SUBTYPE = 0x01000007, 3


def main():
    args = sys.argv[1:]
    hdr_off = 0x8000
    if '--hdr-off' in args:
        i = args.index('--hdr-off')
        hdr_off = int(args[i + 1], 0)
        del args[i:i + 2]
    src, dst = args
    data = bytearray(open(src, 'rb').read())
    magic, cpu, sub, ftype, ncmds, sizeofcmds, flags, _ = struct.unpack_from('<8I', data, 0)
    if (magic, cpu, ftype) != (0xfeedfacf, CPU_X86_64, 2):
        raise SystemExit('not an x86_64 MH_EXECUTE kernel')
    off, segs = 32, []
    for _ in range(ncmds):
        c, l = struct.unpack_from('<II', data, off)
        if c == LC_SEGMENT_64:
            name, va, vsz, fo, fsz, mp, ip, nsect, sflags = struct.unpack_from('<16s4Q4I', data, off + 8)
            segs.append((name.split(b'\0')[0].decode(), va, vsz, fo, fsz, mp, ip))
        off += l
    text = next(s for s in segs if s[0] == '__TEXT' and s[3] == 0)
    text_va = text[1]
    first_sect_fo = None
    off = 32
    for _ in range(ncmds):
        c, l = struct.unpack_from('<II', data, off)
        if c == LC_SEGMENT_64:
            nsect = struct.unpack_from('<I', data, off + 64)[0]
            for k in range(nsect):
                q = off + 72 + k * 80
                sfo = struct.unpack_from('<I', data, q + 48)[0]
                if sfo and (first_sect_fo is None or sfo < first_sect_fo):
                    first_sect_fo = sfo
        off += l
    kernel_hdr_end = 32 + sizeofcmds
    if first_sect_fo is None:
        raise SystemExit('kernel has no sections')
    if not (kernel_hdr_end < hdr_off and hdr_off + 0x2000 <= first_sect_fo):
        raise SystemExit('no room for the collection header: kernel header ends at %#x, first section at %#x' % (kernel_hdr_end, first_sect_fo))
    if any(data[hdr_off:hdr_off + 0x2000]):
        raise SystemExit('padding at %#x is not zero' % hdr_off)

    cmds = []

    def segcmd(name, va, vsz, fo, fsz, mp, ip):
        return struct.pack('<II16s4Q4I', LC_SEGMENT_64, 72, name.encode().ljust(16, b'\0'), va, vsz, fo, fsz, mp, ip, 0, 0)

    cmds.append(segcmd('__TEXT', text_va + hdr_off, 0x1000, hdr_off, 0x1000, 5, 5))
    # __PRELINK_INFO,__info: the kext info plist XNU's KLDBootstrap reads (here: no kexts), in the page after the header
    plist = (b'<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
             b'"http://www.apple.com/DTDs/PropertyList-1.0.dtd"><plist version="1.0"><dict><key>_PrelinkInfoDictionary</key>'
             b'<array></array></dict></plist>\0')
    data[hdr_off + 0x1000:hdr_off + 0x1000 + len(plist)] = plist
    info_va = text_va + hdr_off + 0x1000
    cmds.append(struct.pack('<II16s4Q4I', LC_SEGMENT_64, 72 + 80, b'__PRELINK_INFO'.ljust(16, b'\0'), info_va, 0x1000, hdr_off + 0x1000, 0x1000, 3, 3, 1, 0)
                + struct.pack('<16s16s2Q8I', b'__info'.ljust(16, b'\0'), b'__PRELINK_INFO'.ljust(16, b'\0'), info_va, len(plist), hdr_off + 0x1000, 0, 0, 0, 0, 0, 0, 0))
    for name, va, vsz, fo, fsz, mp, ip in segs:
        if name in ('__PRELINK_INFO', '__PRELINK_TEXT') and not vsz:
            continue
        cmds.append(segcmd('__TEXT_EXEC' if name == '__TEXT' else name, va, vsz, fo, fsz, mp, ip))
    eid = b'com.apple.kernel\0'
    esz = (32 + len(eid) + 7) & ~7
    cmds.append(struct.pack('<IIQQII', LC_FILESET_ENTRY, esz, text_va, 0, 32, 0) + eid.ljust(esz - 32, b'\0'))
    body = b''.join(cmds)
    top = struct.pack('<8I', 0xfeedfacf, CPU_X86_64, CPU_SUBTYPE, MH_FILESET, len(cmds), len(body), 0, 0) + body
    if len(top) > 0x1000:
        raise SystemExit('collection header does not fit one page (%d bytes)' % len(top))
    data[hdr_off:hdr_off + len(top)] = top
    struct.pack_into('<I', data, 24, flags | MH_DYLIB_IN_CACHE)
    open(dst, 'wb').write(data)
    print('wrote %s: top-level MH_FILESET header at file offset %#x = vmaddr %#x (%d load commands, %d bytes); kernel header flags %#x -> %#x'
          % (dst, hdr_off, text_va + hdr_off, len(cmds), len(top), flags, flags | MH_DYLIB_IN_CACHE))


main()
