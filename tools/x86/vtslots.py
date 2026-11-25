#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""vtslots: slot-level C++ vtable comparison, Apple x86_64 kernel (inside a kernel collection, fileset entry
com.apple.kernel) vs a source-built x86_64 kernel.  Offline; reads bytes only.

usage: vtslots.py KC OUR_UNSTRIPPED_KERNEL [--llvm-nm PATH] [--all] [--json out.json] [CLASS_VTABLE_SYMBOL ...]

Apple side: chained fixups format 11 (DYLD_CHAINED_PTR_X86_64_KERNEL_CACHE) decoded as in kcrebind.py: target = lowest
vmaddr + (raw & 0x3fffffff), next = (raw>>51)&0xfff bytes, segment_offset relative to the vmaddr of the segment at fileoff 0.
Apple names come from the kernel entry's exported symtab only (unnamed slot -> '?').
Boundaries: the vtable ends at the next symbol (any kind) whose name exists in BOTH kernels, or at the section end.
Apple's bound is additionally refined by slot content: the run ends at the first word that is neither a pointer into
kernel text nor (for slots 0/1) zero.  Our bound likewise (value in __TEXT,__text range).
"""
import bisect, struct, subprocess, sys, json, argparse

NM = '/home/deck/Documents/Default Project/toolchain/llvm/bin/llvm-nm'


def macho_info(d, foff):
    ncmds = struct.unpack_from('<I', d, foff + 16)[0]
    p, segs, secs, cmds = foff + 32, [], [], {}
    for _ in range(ncmds):
        c, l = struct.unpack_from('<II', d, p)
        cmds.setdefault(c, p)
        if c == 0x19:
            nm, va, vs, fo, fs = struct.unpack_from('<16s4Q', d, p + 8)
            segs.append((nm.split(b'\0')[0].decode(), va, vs, fo, fs))
            for k in range(struct.unpack_from('<I', d, p + 64)[0]):
                q = p + 72 + k * 80
                sn, sg, sva, ssz = struct.unpack_from('<16s16s2Q', d, q)
                secs.append((sg.split(b'\0')[0].decode(), sn.split(b'\0')[0].decode(), sva, ssz))
        p += l
    return segs, secs, cmds


def fo_of(segs, va):
    for _, v, vs, fo, fs in segs:
        if v <= va < v + fs:
            return fo + va - v
    return None


def load_apple(path):
    d = open(path, 'rb').read()
    ncmds = struct.unpack_from('<I', d, 16)[0]
    segs, kern, chained, off = [], None, None, 32
    for _ in range(ncmds):
        c, l = struct.unpack_from('<II', d, off)
        if c == 0x19:
            nm, va, vs, fo, fs = struct.unpack_from('<16s4Q', d, off + 8)
            segs.append((nm.split(b'\0')[0].decode(), va, vs, fo, fs))
        elif c == 0x80000035:
            va, fo, nmoff = struct.unpack_from('<QQI', d, off + 8)
            if d[off + nmoff:off + l].split(b'\0')[0] == b'com.apple.kernel':
                kern = (va, fo)
        elif c == 0x80000034:
            chained = struct.unpack_from('<II', d, off + 8)
        off += l
    base = min(s[1] for s in segs)
    chain_base = next(s[1] for s in segs if s[3] == 0 and s[4])
    # chained pointers: loc_va -> target_va
    ptr = {}
    cb = chained[0]
    ver, so_, *_ = struct.unpack_from('<7I', d, cb)
    segcnt = struct.unpack_from('<I', d, cb + so_)[0]
    offs = struct.unpack_from('<%dI' % segcnt, d, cb + so_ + 4)
    for si, so in enumerate(offs):
        if not so:
            continue
        p = cb + so_ + so
        size, psz, fmt, seg_off, maxp, pcnt = struct.unpack_from('<IHHQIH', d, p)
        if fmt != 11:
            raise ValueError('pointer format %d unsupported' % fmt)
        pages = struct.unpack_from('<%dH' % pcnt, d, p + 22)
        segva = (chain_base + seg_off) & (2**64 - 1)
        for pi, ps in enumerate(pages):
            if ps == 0xFFFF or ps & 0x8000:
                continue
            loc = segva + pi * psz + ps
            while True:
                raw = struct.unpack_from('<Q', d, fo_of(segs, loc))[0]
                ptr[loc] = base + (raw & 0x3fffffff)
                nxt = (raw >> 51) & 0xfff
                if not nxt:
                    break
                loc += nxt
    ksegs, ksecs, kc = macho_info(d, kern[1])
    symoff, nsyms, stroff, _ = struct.unpack_from('<4I', d, kc[2] + 8)
    syms = []
    for i in range(nsyms):
        strx, t, ns, desc, val = struct.unpack_from('<IBBHQ', d, symoff + 16 * i)
        if t & 0xe0 or (t & 0x0e) != 0x0e or not ns:
            continue
        syms.append((val, d[stroff + strx:d.index(b'\0', stroff + strx)].decode('latin1')))
    return dict(d=d, segs=segs, ptr=ptr, ksecs=ksecs, syms=syms, nsyms=nsyms)


def load_ours(path, nm):
    d = open(path, 'rb').read()
    segs, secs, _ = macho_info(d, 0)
    out = subprocess.run([nm, '-n', path], capture_output=True, text=True).stdout.splitlines()
    syms = []
    for l in out:
        p = l.split(None, 2)
        if len(p) == 3 and p[1] in 'sStTdDbB':
            syms.append((int(p[0], 16), p[2]))
    return dict(d=d, segs=segs, secs=secs, syms=syms)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('kc'); ap.add_argument('ours')
    ap.add_argument('--llvm-nm', default=NM)
    ap.add_argument('--all', action='store_true', help='print every compared class, not only mismatches/suspects')
    ap.add_argument('--json')
    ap.add_argument('classes', nargs='*')
    a = ap.parse_args()
    A = load_apple(a.kc)
    O = load_ours(a.ours, a.llvm_nm)
    an = {}; on = {}
    for v, n in A['syms']: an.setdefault(n, v)
    for v, n in O['syms']: on.setdefault(n, v)
    both = set(an) & set(on)
    a_by = {}; o_by = {}
    for v, n in A['syms']: a_by.setdefault(v, n)
    for v, n in O['syms']: o_by.setdefault(v, n)
    # exported-ish names: prefer non-underscore-prefixed-local? keep first (nm -n order / symtab order)
    a_bound = sorted({an[n] for n in both})
    o_bound = sorted({on[n] for n in both})
    atext = next((s for s in A['ksecs'] if s[0] == '__TEXT' and s[1] == '__text'), None)
    otext = next((s for s in O['secs'] if s[0] == '__TEXT' and s[1] == '__text'), None)
    alo, ahi = atext[2], atext[2] + atext[3]
    olo, ohi = otext[2], otext[2] + otext[3]
    # Apple text-ish range for pointers: all executable kernel sections
    arng = [(s[2], s[2] + s[3]) for s in A['ksecs'] if s[0] in ('__TEXT', '__HIB') ]
    def a_is_code(v): return any(lo <= v < hi for lo, hi in arng)
    orng = [(s[2], s[2] + s[3]) for s in O['secs'] if s[0] in ('__TEXT', '__HIB')]
    def o_is_code(v): return any(lo <= v < hi for lo, hi in orng)
    a_names = {}  # addr -> name preferring exported (leading '_' names exist for all); first wins
    for v, n in A['syms']:
        a_names.setdefault(v, n)
    o_names = {}
    for v, n in O['syms']:
        o_names.setdefault(v, n)

    def a_slots(addr, limit):
        # The kernel entry's own __DATA_CONST words are NOT in the chained-fixup chains in this KC (they are stored as
        # already-slid absolute pointers); chained entries, if any hit, take precedence (decoded format 11).
        out = []
        i = 0
        while addr + 8 * i < limit:
            loc = addr + 8 * i
            raw = struct.unpack_from('<Q', A['d'], fo_of(A['segs'], loc))[0]
            v = A['ptr'].get(loc, raw)
            if i >= 2 and not a_is_code(v):
                break
            out.append(v)
            i += 1
        return out

    def o_slots(addr, limit):
        out = []
        i = 0
        while addr + 8 * i < limit:
            raw = struct.unpack_from('<Q', O['d'], fo_of(O['segs'], addr + 8 * i))[0]
            if i >= 2 and not o_is_code(raw):
                break
            out.append(raw)
            i += 1
        return out

    def limit(bound, addr, secs):
        j = bisect.bisect_right(bound, addr)
        nb = bound[j] if j < len(bound) else 2**64
        for s in secs:
            if s[2] <= addr < s[2] + s[3]:
                return min(nb, s[2] + s[3])
        return addr

    asecs = [s for s in A['ksecs']]
    vts = sorted(n for n in an if n.startswith('__ZTV') and n in on)
    absent = sorted(n for n in an if n.startswith('__ZTV') and n not in on)
    results = []
    for vt in vts:
        aa, oa = an[vt], on[vt]
        sa = a_slots(aa, limit(a_bound, aa, asecs))
        so = o_slots(oa, limit(o_bound, oa, O['secs']))
        # drop leading two words
        fa = [a_names.get(v, '?') for v in sa[2:]]
        fo = [o_names.get(v, '?') for v in so[2:]]
        fa_raw = [None if v == 0 else v for v in sa[2:]]
        first = None
        for i in range(min(len(fa), len(fo))):
            if fa[i] != '?' and fo[i] != '?' and fa[i] != fo[i]:
                first = i; break
        # same name at different index
        shifted = []
        ai = {}
        for i, n in enumerate(fa):
            if n != '?': ai.setdefault(n, i)
        oi = {}
        for i, n in enumerate(fo):
            if n != '?': oi.setdefault(n, i)
        for n in ai:
            if n in oi and ai[n] != oi[n]:
                shifted.append((n, ai[n], oi[n]))
        # an Apple-named slot where ours is a different-named function counts as mismatch; '?' vs name = unnamed diff
        unn = [i for i in range(min(len(fa), len(fo))) if (fa[i] == '?') != (fo[i] == '?') or fa[i] == '?' and fo[i] == '?' and False]
        if first is not None or shifted:
            verdict = 'ORDER/COUNT MISMATCH'
        elif len(fa) != len(fo):
            verdict = 'COUNT DIFFERS (unnamed/bound-uncertain)'
        elif any(fa[i] == '?' for i in range(len(fa))):
            verdict = 'SAME-LAYOUT-UNNAMED-DIFFERENCES'
        else:
            verdict = 'IDENTICAL'
        results.append(dict(vt=vt, apple_slots=len(fa), our_slots=len(fo), apple_named=sum(n != '?' for n in fa),
                            verdict=verdict, first_mismatch=first, shifted=shifted[:6],
                            apple_names=fa, our_names=fo))
    from collections import Counter
    cnt = Counter(r['verdict'] for r in results)
    print('Apple symtab entries %d (%d defined sects), ours %d syms, common names %d' % (A['nsyms'], len(A['syms']), len(O['syms']), len(both)))
    print('vtables in Apple %d, present in ours %d, absent in ours %d' % (len(vts) + len(absent), len(vts), len(absent)))
    print('verdicts:', dict(cnt))
    for r in results:
        show = a.all or r['verdict'] != 'IDENTICAL' and r['verdict'] != 'SAME-LAYOUT-UNNAMED-DIFFERENCES' or r['vt'] in a.classes
        if not show:
            continue
        print('\n%s: apple slots=%d (named %d)  ours slots=%d  => %s' % (r['vt'], r['apple_slots'], r['apple_named'], r['our_slots'], r['verdict']))
        f = r['first_mismatch']
        if f is not None:
            print('  first named mismatch at fn-slot %d (vtable word %d): apple=%s ours=%s' % (f, f + 2, r['apple_names'][f], r['our_names'][f]))
        for n, i, j in r['shifted'][:6]:
            print('  %s: apple slot %d, ours slot %d' % (n, i, j))
        if r['vt'] in a.classes or r['verdict'].startswith('ORDER'):
            n = max(len(r['apple_names']), len(r['our_names']))
            lo = 0 if f is None else max(0, f - 2)
            for i in range(lo, min(n, lo + 14) if r['vt'] not in a.classes else n):
                print('   %3d  apple=%-45s ours=%s' % (i, r['apple_names'][i] if i < len(r['apple_names']) else '-', r['our_names'][i] if i < len(r['our_names']) else '-'))
    if a.json:
        json.dump(results, open(a.json, 'w'), indent=1)


if __name__ == '__main__':
    main()
