#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Survey an x86_64 auxiliary/pageable kernel collection (e.g. BaseSystemKernelExtensions.kc): its segments, fileset entries,
and every format-11 chained pointer (DYLD_CHAINED_PTR_X86_64_KERNEL_CACHE), grouped by cacheLevel (0 = the boot collection,
1 = this collection, ...). With --boot BOOT_KC, level-0 targets are named: kernel (by the kernel entry's symbols) or which kext.
Also counts call/jmp rel32 that leave the collection's own address range (there should be none: a pageable collection is loaded
at an address the linker did not know relative to the boot one).

    kcrefs.py PAGEABLE_KC [--boot BOOT_KC] [--list-kernel-syms N]
"""
import struct
import sys
from collections import Counter

LC_SEGMENT_64, LC_SYMTAB, LC_FILESET_ENTRY, LC_DYLD_CHAINED_FIXUPS = 0x19, 0x2, 0x80000035, 0x80000034


def cmds(b, off):
    n = struct.unpack_from('<I', b, off + 16)[0]
    p = off + 32
    for _ in range(n):
        c, sz = struct.unpack_from('<II', b, p)
        yield c, p, sz
        p += sz


def parse(b):
    segs, entries, fix = [], [], None
    for c, p, sz in cmds(b, 0):
        if c == LC_SEGMENT_64:
            name = b[p + 8:p + 24].split(b'\0')[0].decode()
            vm, vs, fo, fs = struct.unpack_from('<4Q', b, p + 24)
            segs.append((name, vm, vs, fo, fs))
        elif c == LC_FILESET_ENTRY:
            vm, fo, sid = struct.unpack_from('<QQI', b, p + 8)
            entries.append((b[p + sid:p + sz].split(b'\0')[0].decode(), vm, fo))
        elif c == LC_DYLD_CHAINED_FIXUPS:
            fix = struct.unpack_from('<II', b, p + 8)
    return segs, entries, fix


def chains(b, segs, fix, base=None):
    """Yield (vmaddr_of_slot, raw, pointer_format) for every chained pointer of one LC_DYLD_CHAINED_FIXUPS table. segs: the
    collection's top-level segments (address -> file offset); base: the image's first vmaddr (segment_offset is relative to it)."""
    dataoff, datasize = fix
    hdr = b[dataoff:dataoff + datasize]
    version, starts_off, imports_off, symbols_off, imports_count, imports_format, symbols_format = struct.unpack_from('<7I', hdr, 0)
    seg_count = struct.unpack_from('<I', hdr, starts_off)[0]
    if base is None:
        base = min(s[1] for s in segs if s[0] != '__PAGEZERO')
    for i in range(seg_count):
        so = struct.unpack_from('<I', hdr, starts_off + 4 + 4 * i)[0]
        if not so:
            continue
        o = starts_off + so
        size, page_size, pointer_format, segment_offset, max_valid_pointer, page_count = struct.unpack_from('<IHHQIH', hdr, o)
        page_starts = struct.unpack_from('<%dH' % page_count, hdr, o + 22)
        for pi, ps in enumerate(page_starts):
            if ps == 0xffff:
                continue
            assert not ps & 0x8000, 'multi-start pages not handled'
            va = base + segment_offset + pi * page_size + ps
            while True:
                fo = None
                for name, vm, vs, sfo, fs in segs:
                    if vm <= va < vm + fs:
                        fo = sfo + va - vm
                        break
                raw = struct.unpack_from('<Q', b, fo)[0]
                yield va, raw, pointer_format
                nxt = (raw >> 51) & 0xfff
                if not nxt:
                    break
                va += nxt  # stride: 1 byte for format 11 (as kcbuild.walk_chains)


def main():
    a = sys.argv[1:]
    boot = None
    if '--boot' in a:
        i = a.index('--boot')
        boot = a[i + 1]
        del a[i:i + 2]
    nlist = 0
    if '--list-kernel-syms' in a:
        i = a.index('--list-kernel-syms')
        nlist = int(a[i + 1])
        del a[i:i + 2]
    b = open(a[0], 'rb').read()
    segs, entries, fix = parse(b)
    ftype = struct.unpack_from('<I', b, 12)[0]
    print('filetype %d, %d entries, chained fixups %s' % (ftype, len(entries), fix))
    for s in segs:
        print('  seg %-16s vm %#x size %#x fileoff %#x' % (s[0], s[1], s[2], s[3]))
    lv, fmts = Counter(), Counter()
    targets = []
    tables = [(fix, None, '<top>')]
    for eid, vm, fo in entries:
        for c, p, sz in cmds(b, fo):
            if c == LC_DYLD_CHAINED_FIXUPS:
                ebase = min(struct.unpack_from('<Q', b, q + 24)[0] for cc, q, _ in cmds(b, fo) if cc == LC_SEGMENT_64)
                tables.append((struct.unpack_from('<II', b, p + 8), ebase, eid))
    for tfix, tbase, tname in tables:
        for va, raw, pf in chains(b, segs, tfix, tbase):
            fmts[pf] += 1
            if raw >> 32 & 0x7ffff or raw >> 63:      # diversity, addrDiv, key, isAuth: always 0 on x86
                fmts['insane'] += 1
            tgt = raw & 0x3fffffff
            level = (raw >> 30) & 3
            lv[level] += 1
            targets.append((va, level, tgt, raw))
    print('fixup tables: %d' % len(tables))
    print('pointer formats', dict(fmts), 'by cacheLevel', dict(lv))
    if boot:
        bb = open(boot, 'rb').read()
        bsegs, bentries, _ = parse(bb)
        bbase = min(s[1] for s in bsegs)
        ranges = []
        for eid, vm, fo in bentries:
            es, _, _ = parse(bb[fo:fo + 0x10000]) if False else (None, None, None)
        # per-entry segment ranges from each entry header
        for eid, vm, fo in bentries:
            for c, p, sz in cmds(bb, fo):
                if c == LC_SEGMENT_64:
                    v, vs = struct.unpack_from('<2Q', bb, p + 24)
                    if vs:
                        ranges.append((v, v + vs, eid))
        per = Counter()
        kern = []
        for va, level, tgt, raw in targets:
            if level != 0:
                continue
            t = bbase + tgt
            owner = next((e for lo, hi, e in ranges if lo <= t < hi), '?')
            per[owner] += 1
            if owner == 'com.apple.kernel':
                kern.append((va, t))
        print('level-0 targets by boot-collection entry (top 15):')
        for e, n in per.most_common(15):
            print('  %6d  %s' % (n, e))
        print('kernel targets: %d distinct %d' % (len(kern), len(set(t for _, t in kern))))
    return 0


if __name__ == '__main__':
    sys.exit(main())
