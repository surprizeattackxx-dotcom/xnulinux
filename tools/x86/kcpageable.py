#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Retarget Apple's x86_64 pageable/system kernel collection (e.g. the recovery's BaseSystemKernelExtensions.kc) at a boot
collection rebuilt around a source-built kernel (kcbuild.py).

    kcpageable.py APPLE_BOOT_KC NEW_KERNEL PAGEABLE_IN PAGEABLE_OUT [--max-delta 0x1000] [--map-out map.json]

A pageable collection is linked against one boot collection: every reference into it is a format-11 chained pointer
(DYLD_CHAINED_PTR_X86_64_KERNEL_CACHE) with cacheLevel 0 whose 30-bit target is an offset from the boot collection's lowest
vmaddr. kcbuild.py leaves every boot kext where Apple put it and moves only the kernel, so only the level-0 pointers into Apple's
kernel change: each is named through Apple's kernel symbols (exact, else nearest preceding symbol + delta, same rules and checks as
kcbuild stage 1) and rewritten to the source-built kernel's address of that name. Level-1 pointers (into the pageable
collection itself) and pointers into boot kexts are left alone. Pointers live in the top-level LC_DYLD_CHAINED_FIXUPS and in each
fileset entry's own; both are walked (segment_offset relative to the image's first vmaddr, stride 1 byte). An unusable target is
an error unless --allow-unusable N permits up to N of them (they are then left pointing at Apple's address).
"""
import argparse
import json
import os
import struct
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kcbuild  # noqa: E402

LC_SEGMENT_64, LC_FILESET_ENTRY, LC_DYLD_CHAINED_FIXUPS = 0x19, 0x80000035, 0x80000034
MASK = 0x3fffffff


def cmds(b, off):
    n = struct.unpack_from('<I', b, off + 16)[0]
    p = off + 32
    for _ in range(n):
        c, sz = struct.unpack_from('<II', b, p)
        yield c, p, sz
        p += sz


def tables(b):
    """-> [(name, (dataoff, datasize), image_base)] for the top level and every fileset entry; plus top-level segments."""
    segs, out, entries = [], [], []
    for c, p, sz in cmds(b, 0):
        if c == LC_SEGMENT_64:
            vm, vs, fo, fs = struct.unpack_from('<4Q', b, p + 24)
            segs.append((vm, fs, fo))
        elif c == LC_DYLD_CHAINED_FIXUPS:
            out.append(('<top>', struct.unpack_from('<II', b, p + 8), None))
        elif c == LC_FILESET_ENTRY:
            vm, fo, sid = struct.unpack_from('<QQI', b, p + 8)
            entries.append((b[p + sid:p + sz].split(b'\0')[0].decode(), fo))
    top_base = min(vm for vm, fs, fo in segs)
    out = [(n, f, top_base) for n, f, _ in out]
    for eid, fo in entries:
        es = [struct.unpack_from('<Q', b, p + 24)[0] for c, p, _ in cmds(b, fo) if c == LC_SEGMENT_64]
        for c, p, sz in cmds(b, fo):
            if c == LC_DYLD_CHAINED_FIXUPS:
                out.append((eid, struct.unpack_from('<II', b, p + 8), min(es)))
    return segs, out


def walk(b, segs, fix, base):
    def fileoff(va):
        for vm, fs, fo in segs:
            if vm <= va < vm + fs:
                return fo + va - vm
        raise ValueError('chain slot %#x outside the file' % va)

    dataoff, _ = fix
    ver, starts_off, *_ = struct.unpack_from('<7I', b, dataoff)
    seg_count = struct.unpack_from('<I', b, dataoff + starts_off)[0]
    for i in range(seg_count):
        so = struct.unpack_from('<I', b, dataoff + starts_off + 4 + 4 * i)[0]
        if not so:
            continue
        o = dataoff + starts_off + so
        size, page_size, fmt, seg_off, maxp, page_count = struct.unpack_from('<IHHQIH', b, o)
        if fmt != 11:
            raise ValueError('pointer format %d (only 11 supported)' % fmt)
        for pi, ps in enumerate(struct.unpack_from('<%dH' % page_count, b, o + 22)):
            if ps == 0xffff:
                continue
            if ps & 0x8000:
                raise ValueError('multi-start pages not supported')
            va = base + seg_off + pi * page_size + ps
            while True:
                fo = fileoff(va)
                raw = struct.unpack_from('<Q', b, fo)[0]
                if raw >> 32 & 0x7ffff or raw >> 63:
                    raise ValueError('pointer at %#x has auth/diversity bits set: %#x (chain walk is off)' % (va, raw))
                yield va, fo, raw
                nxt = (raw >> 51) & 0xfff
                if not nxt:
                    break
                va += nxt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('apple_boot_kc')
    ap.add_argument('new_kernel')
    ap.add_argument('pageable_in')
    ap.add_argument('pageable_out')
    ap.add_argument('--max-delta', type=lambda s: int(s, 0), default=0x1000)
    ap.add_argument('--allow-unusable', type=int, default=0)
    ap.add_argument('--map-out')
    ap.add_argument('--nm', default=kcbuild.DEFAULT_NM)
    a = ap.parse_args()

    kc = kcbuild.KC(bytearray(open(a.apple_boot_kc, 'rb').read()))
    newsyms = kcbuild.llvm_nm_symbols(a.new_kernel, a.nm)
    buf = bytearray(open(a.pageable_in, 'rb').read())
    segs, tabs = tables(buf)

    recs = []          # (va, fileoff, raw, apple_target) for level-0 pointers into Apple's kernel
    levels, owners = Counter(), Counter()
    for name, fix, base in tabs:
        for va, fo, raw in walk(buf, segs, fix, base):
            lvl = (raw >> 30) & 3
            levels[lvl] += 1
            if lvl != 0:
                continue
            t = kc.base + (raw & MASK)
            if kc.in_kernel_seg(t):
                recs.append((va, fo, raw, t))
            else:
                owners['boot kext or other'] += 1
    print('fixup tables %d, pointers by cacheLevel %s, level-0 into Apple kernel %d (%d distinct), other level-0 %d' % (
        len(tabs), dict(levels), len(recs), len({r[3] for r in recs}), owners['boot kext or other']))

    # kcbuild's SymbolMap reads the Apple target from index 5 of each record
    smap = kcbuild.SymbolMap(kc, [], [(None,) * 5 + (r[3],) for r in recs], newsyms, lambda x: x, a.max_delta)
    st = Counter(r['status'] for r in smap.t.values())
    print('symbol map: %d targets, by status %s' % (len(smap.t), dict(st)))
    bad = [(t, r) for t, r in smap.t.items() if r['status'] not in ('exact', 'delta')]
    for t, r in sorted(bad, key=lambda x: -x[1]['ptrs'])[:30]:
        print('  unusable %#x ptrs %d [%s] %s' % (t, r['ptrs'], r['status'], r.get('name') or r.get('nearest')))
    if len(bad) > a.allow_unusable:
        sys.exit('%d unusable targets (allowed %d); output not written' % (len(bad), a.allow_unusable))
    if a.map_out:
        smap.dump(a.map_out)

    changed = same = 0
    for va, fo, raw, t in recs:
        new = smap.usable(t)
        if new is None:
            continue
        off = new - kc.base
        if not 0 <= off <= MASK:
            sys.exit('new target %#x out of the 30-bit range' % new)
        nraw = (raw & ~MASK) | off
        if nraw == raw:
            same += 1
            continue
        struct.pack_into('<Q', buf, fo, nraw)
        changed += 1
    # re-walk: the chain structure (next fields, levels) must be unchanged
    n2 = sum(1 for name, fix, base in tabs for _ in walk(buf, segs, fix, base))
    print('rewritten %d, already equal %d, pointers after re-walk %d' % (changed, same, n2))
    assert n2 == sum(levels.values())
    open(a.pageable_out, 'wb').write(buf)
    print('wrote', a.pageable_out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
