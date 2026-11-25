#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""kcrebind: compute how the kexts of an Apple x86_64 MH_FILESET kernel collection
must be rebound from Apple's com.apple.kernel to a different (source-built) x86_64 kernel.

Offline analysis only; nothing here loads or boots anything.

  kcrebind.py KC --new-kernel UNSTRIPPED_KERNEL [--llvm-nm PATH] [--dry-run]
              [--slide N] [--map-out map.json] [--cache scan.pickle] [--top 40]

What it does
  1. Symbol map: every kernel address that a kext reaches by a direct call/jmp rel32
     (x86 sections, linear disassembly with capstone, skipdata on) or by a chained-fixup
     pointer (format 11, DYLD_CHAINED_PTR_X86_64_KERNEL_CACHE), named via the KC's
     LC_SYMTAB of the com.apple.kernel fileset entry.  Unnamed targets are classified
     with LC_FUNCTION_STARTS / nearest-preceding-symbol (no symbol sizes exist in nlist,
     so "inside a function" means "between two function starts", not a size check).
  2. Compare against the source-built kernel's symbol table (llvm-nm).
  3. rewrite_calls(): patch rel32 call/jmp sites to new addresses (or count with dry_run).
  4. Chained pointers in kext segments that point into the kernel (counted + examples;
     NOT rewritten: the 30-bit target field is a base-relative offset and the data
     pointers need a policy decision for vtables/metaclass data).
"""
import argparse
import bisect
import pickle
import re
import struct
import subprocess
import sys
from collections import Counter, defaultdict

LC_SEGMENT_64 = 0x19
LC_SYMTAB = 0x2
LC_FUNCTION_STARTS = 0x26
LC_FILESET_ENTRY = 0x80000035
LC_DYLD_CHAINED_FIXUPS = 0x80000034
KERNEL_ID = 'com.apple.kernel'
DEFAULT_NM = '/home/deck/Documents/Default Project/toolchain/llvm/bin/llvm-nm'


# ---------------------------------------------------------------- KC parsing
class KC:
    def __init__(self, d):
        self.d = d
        magic, cpu = struct.unpack_from('<II', d, 0)
        if magic != 0xfeedfacf or cpu != 0x01000007:
            raise ValueError('not an x86_64 Mach-O')
        self.ncmds = struct.unpack_from('<I', d, 16)[0]
        self.top = []        # (name, va, vmsize, fileoff, filesize) in LC order (index = chained seg index)
        self.entries = {}    # id -> (vmaddr, fileoff)
        self.chained = None  # (dataoff, datasize)
        off = 32
        for _ in range(self.ncmds):
            c, l = struct.unpack_from('<II', d, off)
            if c == LC_SEGMENT_64:
                nm, va, vs, fo, fs = struct.unpack_from('<16s4Q', d, off + 8)
                self.top.append((nm.split(b'\0')[0].decode(), va, vs, fo, fs))
            elif c == LC_FILESET_ENTRY:
                va, fo, nmoff = struct.unpack_from('<QQI', d, off + 8)
                self.entries[d[off + nmoff:off + l].split(b'\0')[0].decode()] = (va, fo)
            elif c == LC_DYLD_CHAINED_FIXUPS:
                self.chained = struct.unpack_from('<II', d, off + 8)
            off += l
        if KERNEL_ID not in self.entries:
            raise ValueError('no com.apple.kernel fileset entry')
        self.base = min(s[1] for s in self.top)
        # chained-fixup segment_offset is relative to the vmaddr of the segment at fileoff 0 (__TEXT, 0x...200000; __HIB's
        # offset is negative), but the 30-bit pointer *target* is relative to the lowest vmaddr (__HIB, 0x...100000).
        # Both established empirically (segment shapes / function-start hit rate), not from a spec.
        self.chain_base = next(s[1] for s in self.top if s[3] == 0 and s[4])
        self.kernel_hdr = self.entries[KERNEL_ID][1]
        self._load_kernel()

    def fileoff(self, va):
        for _, v, vs, fo, fs in self.top:
            if v <= va < v + fs:
                return fo + va - v
        return None

    def macho(self, foff):
        """-> dict(segs=[(name,va,vmsize,fileoff,filesize)], secs=[(seg,sect,va,size,flags)], cmds={cmd:fileoff_of_cmd})"""
        d = self.d
        ncmds = struct.unpack_from('<I', d, foff + 16)[0]
        p, segs, secs, cmds = foff + 32, [], [], {}
        for _ in range(ncmds):
            c, l = struct.unpack_from('<II', d, p)
            cmds.setdefault(c, p)
            if c == LC_SEGMENT_64:
                nm, va, vs, fo, fs = struct.unpack_from('<16s4Q', d, p + 8)
                segs.append((nm.split(b'\0')[0].decode(), va, vs, fo, fs))
                nsec = struct.unpack_from('<I', d, p + 64)[0]
                for k in range(nsec):
                    q = p + 72 + k * 80
                    sn, sg, sva, ssz = struct.unpack_from('<16s16s2Q', d, q)
                    fl = struct.unpack_from('<I', d, q + 64)[0]
                    secs.append((sg.split(b'\0')[0].decode(), sn.split(b'\0')[0].decode(), sva, ssz, fl))
            p += l
        return dict(segs=segs, secs=secs, cmds=cmds)

    def _load_kernel(self):
        d = self.d
        k = self.macho(self.kernel_hdr)
        self.ksecs = [s for s in k['secs'] if s[3]]
        self.ksegs = k['segs']
        self.kranges = sorted((s[2], s[2] + s[3]) for s in self.ksecs)
        self._kstarts = [a for a, _ in self.kranges]
        # symbols
        symoff, nsyms, stroff, strsize = struct.unpack_from('<4I', d, k['cmds'][LC_SYMTAB] + 8)
        self.syms = []   # (addr, name, external, n_sect)
        for i in range(nsyms):
            strx, ntype, nsect, ndesc, nval = struct.unpack_from('<IBBHQ', d, symoff + 16 * i)
            if ntype & 0xe0 or (ntype & 0x0e) != 0x0e or not nsect:
                continue
            e = d.index(b'\0', stroff + strx)
            self.syms.append((nval, d[stroff + strx:e].decode('latin1'), bool(ntype & 1) and not ntype & 0x10, nsect))
        self.nsyms_total = nsyms
        self.by_addr = defaultdict(list)
        for a, n, ext, _ in self.syms:
            self.by_addr[a].append((n, ext))
        for a in self.by_addr:   # exported first, then name
            self.by_addr[a].sort(key=lambda t: (not t[1], t[0]))
        self.sym_addrs = sorted(self.by_addr)
        # function starts
        self.fstarts = []
        if LC_FUNCTION_STARTS in k['cmds']:
            o, sz = struct.unpack_from('<II', d, k['cmds'][LC_FUNCTION_STARTS] + 8)
            a, p, end = self.entries[KERNEL_ID][0], o, o + sz
            while p < end:
                v = sh = 0
                while True:
                    b = d[p]; p += 1
                    v |= (b & 0x7f) << sh; sh += 7
                    if not b & 0x80:
                        break
                if v == 0:
                    break
                a += v
                self.fstarts.append(a)
            self.fstarts = sorted(set(self.fstarts))
        self.fstart_set = set(self.fstarts)

    def in_kernel(self, a):
        i = bisect.bisect_right(self._kstarts, a) - 1
        return i >= 0 and a < self.kranges[i][1]

    def kernel_section(self, a):
        for s in self.ksecs:
            if s[2] <= a < s[2] + s[3]:
                return s
        return None

    def kext_list(self):
        return [(n, va, fo) for n, (va, fo) in self.entries.items() if n != KERNEL_ID]

    # ------------- symbol lookup
    def name_of(self, a):
        l = self.by_addr.get(a)
        return l[0][0] if l else None

    def classify(self, a):
        """For an address with no exact symbol: (category, nearest_symbol_name, distance)."""
        i = bisect.bisect_right(self.sym_addrs, a) - 1
        near = (self.by_addr[self.sym_addrs[i]][0][0], a - self.sym_addrs[i]) if i >= 0 else (None, None)
        sec = self.kernel_section(a)
        executable = bool(sec and sec[4] & 0x80000400)
        if not executable or not self.fstarts:
            return 'data_or_no_funcinfo', near[0], near[1]
        j = bisect.bisect_right(self.fstarts, a) - 1
        if j < 0:
            return 'no_function', near[0], near[1]
        fs = self.fstarts[j]
        if fs == a:
            return 'function_start_without_symbol', near[0], near[1]
        l = self.by_addr.get(fs)
        if l:
            ext = any(e for _, e in l)
            return ('inside_exported_function' if ext else 'inside_local_function'), l[0][0], a - fs
        return 'inside_unsymbolized_function', near[0], near[1]


# ---------------------------------------------------------------- call-site scan
def scan_calls(kc):
    """Linear (skipdata) disassembly of kext executable sections.
    -> (sites, stats); site = (kext, site_va, insn_va, insn_size, kind, target)  site_va = address of the rel32 field."""
    import capstone as C
    md = C.Cs(C.CS_ARCH_X86, C.CS_MODE_64)
    md.detail = False
    md.skipdata = True
    d = kc.d
    sites, st = [], Counter()
    for name, va, fo in kc.kext_list():
        for sg, sn, sva, ssz, fl in kc.macho(fo)['secs']:
            if not fl & 0x80000400 or not ssz:
                continue
            o = kc.fileoff(sva)
            if o is None:
                continue
            for a, size, mn, ops in md.disasm_lite(bytes(d[o:o + ssz]), sva):
                if mn in ('call', 'jmp') and ops.startswith('0x'):
                    t = int(ops, 16)
                    if not kc.in_kernel(t):
                        continue
                    ins = d[o + a - sva:o + a - sva + size]
                    if size >= 5 and ins[-5] in (0xE8, 0xE9) and \
                            struct.unpack('<i', ins[-4:])[0] == t - (a + size):
                        sites.append((name, a + size - 4, a, size, mn, t))
                    else:
                        st['odd_encoding'] += 1
                elif mn[0] == 'j' and ops.startswith('0x') and kc.in_kernel(int(ops, 16)):
                    st['jcc_into_kernel'] += 1
                elif mn == '.byte':
                    st['skipdata_bytes'] += size
            st['sections'] += 1
    st['kexts'] = len(kc.kext_list())
    return sites, st


def build_symbol_map(kc, sites):
    """-> {target_addr: {'name','aliases','external','refs','kexts'}} plus unresolved dict with classification."""
    refs = Counter(s[5] for s in sites)
    kx = defaultdict(set)
    for s in sites:
        kx[s[5]].add(s[0])
    res, unres = {}, {}
    for t, n in refs.items():
        l = kc.by_addr.get(t)
        if l:
            res[t] = dict(name=l[0][0], aliases=[x[0] for x in l[1:]], external=l[0][1], refs=n, kexts=len(kx[t]))
        else:
            cat, near, dist = kc.classify(t)
            unres[t] = dict(refs=n, kexts=len(kx[t]), category=cat, nearest=near, distance=dist)
    return res, unres


# ---------------------------------------------------------------- new-kernel symbols
def load_new_symbols(path, nm=DEFAULT_NM):
    out = subprocess.run([nm, '--defined-only', '--no-sort', path], capture_output=True, text=True, check=True).stdout
    m = {}
    for line in out.splitlines():
        p = line.split(None, 2)
        if len(p) == 3 and re.fullmatch(r'[0-9a-fA-F]+', p[0]) and p[1] not in ('-', 'a', 'A', 'U', 'u'):
            m.setdefault(p[2], int(p[0], 16))
    return m


# ---------------------------------------------------------------- rewrite
def rewrite_calls(kc_bytes, symbol_map_new_addr, new_kernel_slide=0, sites=None, dry_run=False):
    """Rewrite every direct call/jmp rel32 in the kexts' executable sections whose target is a
    named Apple-kernel symbol that has an entry in symbol_map_new_addr (name -> new link address).
    new target = symbol_map_new_addr[name] + new_kernel_slide; displacement = target - (field_va+4).
    Site VAs are the KC's own (kexts are not moved).  Returns (patched_bytearray_or_None, report).
    Any alias of the Apple symbol is accepted (exported first)."""
    kc = KC(kc_bytes)
    if sites is None:
        sites, _ = scan_calls(kc)
    buf = None if dry_run else bytearray(kc_bytes)
    rep = Counter()
    missing, out_of_range = Counter(), []
    for kext, field_va, ins_va, size, kind, tgt in sites:
        names = [n for n, _ in kc.by_addr.get(tgt, [])]
        if not names:
            rep['skipped_no_apple_symbol'] += 1
            continue
        new = next((symbol_map_new_addr[n] for n in names if n in symbol_map_new_addr), None)
        if new is None:
            rep['skipped_missing_in_new_kernel'] += 1
            missing[names[0]] += 1
            continue
        disp = new + new_kernel_slide - (field_va + 4)
        if not -(1 << 31) <= disp < (1 << 31):
            rep['out_of_int32_range'] += 1
            out_of_range.append((kext, hex(field_va), names[0], disp))
            continue
        rep['rewritable' if dry_run else 'rewritten'] += 1
        if not dry_run:
            fo = kc.fileoff(field_va)
            struct.pack_into('<i', buf, fo, disp)
    rep['sites_total'] = len(sites)
    return buf, dict(rep, missing_names=missing, out_of_range=out_of_range)


# ---------------------------------------------------------------- chained fixups
def chained_pointers(kc):
    """Walk all chains of LC_DYLD_CHAINED_FIXUPS (format 11).  Yields (seg_index, loc_va, raw, target_va)."""
    d = kc.d
    if not kc.chained:
        return
    base = kc.chained[0]
    ver, starts_off, imp_off, sym_off, imp_cnt, imp_fmt, sym_fmt = struct.unpack_from('<7I', d, base)
    seg_count = struct.unpack_from('<I', d, base + starts_off)[0]
    offs = struct.unpack_from('<%dI' % seg_count, d, base + starts_off + 4)
    for si, so in enumerate(offs):
        if not so:
            continue
        p = base + starts_off + so
        size, page_size, fmt, seg_off, maxp, page_count = struct.unpack_from('<IHHQIH', d, p)
        if fmt != 11:
            raise ValueError('segment %d pointer format %d (only 11 supported)' % (si, fmt))
        pages = struct.unpack_from('<%dH' % page_count, d, p + 22)
        segva = (kc.chain_base + seg_off) & 0xffffffffffffffff
        for pi, ps in enumerate(pages):
            if ps == 0xFFFF:
                continue
            if ps & 0x8000:
                raise ValueError('DYLD_CHAINED_PTR_START_MULTI not supported')
            loc = segva + pi * page_size + ps
            while True:
                fo = kc.fileoff(loc)
                raw = struct.unpack_from('<Q', d, fo)[0]
                target = kc.base + (raw & 0x3fffffff)   # target base = lowest vmaddr (empirical: 27k hit function starts; 0x...200000 hits 692)
                yield si, loc, raw, target
                nxt = (raw >> 51) & 0xfff
                if not nxt:
                    break
                loc += nxt   # stride is 1 byte for format 11 (checked: stride 4 walks into non-pointer data)


def chained_into_kernel(kc):
    """Chained pointers located in kext segments whose target lies in a kernel section.
    -> (records, stats)  record = (kext, seg_name, loc_va, target_va)"""
    owners = []
    for n, (va, fo) in kc.entries.items():
        for sg, sva, svs, _, _ in kc.macho(fo)['segs']:
            if svs:
                owners.append((sva, sva + svs, n, sg))
    owners.sort()
    starts = [o[0] for o in owners]
    recs, st = [], Counter()
    for si, loc, raw, target in chained_pointers(kc):
        i = bisect.bisect_right(starts, loc) - 1
        own = owners[i] if i >= 0 and loc < owners[i][1] else None
        st['pointers_total'] += 1
        if own is None:
            st['owner_unknown'] += 1
            continue
        if own[2] == KERNEL_ID:
            st['pointers_in_kernel_segments'] += 1
            continue
        st['pointers_in_kext_segments'] += 1
        if kc.in_kernel(target):
            recs.append((own[2], own[3], loc, target))
    return recs, st


# ---------------------------------------------------------------- CLI
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('kc')
    ap.add_argument('--new-kernel', required=True, help='unstripped source-built kernel (Mach-O)')
    ap.add_argument('--llvm-nm', default=DEFAULT_NM)
    ap.add_argument('--slide', type=lambda s: int(s, 0), default=0, help='new kernel slide added to new addresses')
    ap.add_argument('--dry-run', action='store_true', help='count only, do not patch')
    ap.add_argument('--out', help='write patched KC here (omit with --dry-run)')
    ap.add_argument('--map-out', help='write JSON symbol map')
    ap.add_argument('--cache', help='pickle cache for the disassembly scan')
    ap.add_argument('--top', type=int, default=40)
    a = ap.parse_args()
    if not a.dry_run and not a.out:
        ap.error('--out required unless --dry-run')

    data = open(a.kc, 'rb').read()
    kc = KC(data)
    print('KC lowest vmaddr %#x, chained-fixup base %#x, %d kexts; kernel entry %#x, %d symtab entries (%d defined N_SECT), %d function starts'
          % (kc.base, kc.chain_base, len(kc.kext_list()), kc.entries[KERNEL_ID][0], kc.nsyms_total, len(kc.syms), len(kc.fstarts)))
    sites = stats = None
    if a.cache:
        try:
            sites, stats = pickle.load(open(a.cache, 'rb'))
        except OSError:
            pass
    if sites is None:
        sites, stats = scan_calls(kc)
        if a.cache:
            pickle.dump((sites, stats), open(a.cache, 'wb'))
    print('scan:', dict(stats))
    res, unres = build_symbol_map(kc, sites)
    rs = sum(v['refs'] for v in res.values())
    us = sum(v['refs'] for v in unres.values())
    print('\n== call/jmp rel32 targets into kernel: %d sites, %d distinct targets' % (len(sites), len(res) + len(unres)))
    print('resolved to a name : %d targets (%d sites); exported(N_EXT): %d targets'
          % (len(res), rs, sum(1 for v in res.values() if v['external'])))
    print('unresolved         : %d targets (%d sites)' % (len(unres), us))
    print('resolved targets that are LC_FUNCTION_STARTS entries: %d of %d; data-section targets: %d'
          % (sum(1 for t in res if t in kc.fstart_set), len(res),
             sum(1 for t in res if not (kc.kernel_section(t) or (0,)*5)[4] & 0x80000400)))
    cat = Counter()
    catsites = Counter()
    for v in unres.values():
        cat[v['category']] += 1
        catsites[v['category']] += v['refs']
    for c in cat:
        print('   %-32s targets %5d  sites %6d' % (c, cat[c], catsites[c]))
    for t, v in sorted(unres.items(), key=lambda kv: -kv[1]['refs'])[:10]:
        print('   unresolved %#x refs=%d %s nearest=%s+%s' % (t, v['refs'], v['category'], v['nearest'], v['distance']))

    # chained
    recs, cst = chained_into_kernel(kc)
    print('\n== chained fixups:', dict(cst))
    ctargets = Counter(r[3] for r in recs)
    cres = {t: kc.name_of(t) for t in ctargets}
    print('chained pointers in kext segments pointing into kernel sections: %d (%d distinct targets, %d named)'
          % (len(recs), len(ctargets), sum(1 for v in cres.values() if v)))
    print('   by kext segment:', dict(Counter(r[1] for r in recs)))
    print('   by kernel section:', dict(Counter((kc.kernel_section(r[3]) or ('?', '?'))[:2] for r in recs)))
    seen = set()
    shown = 0
    for kext, sg, loc, t in recs:
        if t in seen:
            continue
        seen.add(t)
        nm = kc.name_of(t)
        if nm is None:
            c, near, dist = kc.classify(t)
            nm = '<unnamed: %s near %s+%s>' % (c, near, dist)
        print('   e.g. %s %s @%#x -> %#x %s' % (kext, sg, loc, t, nm))
        shown += 1
        if shown == 5:
            break
    # data targets of chained pointers also need symbols; add to union
    new = load_new_symbols(a.new_kernel, a.llvm_nm)
    print('\n== source-built kernel: %d defined symbols' % len(new))

    def present(addr_info_names):
        return next((n for n in addr_info_names if n in new), None)

    union = {}   # addr -> dict(names, refs_calls, refs_ptrs)
    for t, v in res.items():
        union[t] = dict(names=[v['name']] + v['aliases'], calls=v['refs'], ptrs=0)
    for t, n in ctargets.items():
        names = [x[0] for x in kc.by_addr.get(t, [])]
        if names:
            u = union.setdefault(t, dict(names=names, calls=0, ptrs=0))
            u['ptrs'] = n
    pres = {t: u for t, u in union.items() if present(u['names'])}
    miss = {t: u for t, u in union.items() if t not in pres}
    for label, key in (('call/jmp', 'calls'), ('chained', 'ptrs')):
        ts = [u for u in union.values() if u[key]]
        pm = [u for u in ts if present(u['names'])]
        print('%-9s named targets %5d: present in source kernel %5d, MISSING %5d  (sites missing: %d of %d)'
              % (label, len(ts), len(pm), len(ts) - len(pm),
                 sum(u[key] for u in ts if not present(u['names'])), sum(u[key] for u in ts)))
    print('union (calls+chained) named: %d present, %d MISSING' % (len(pres), len(miss)))
    print('\nTop %d missing symbols (refs = call sites + chained pointers):' % a.top)
    for t, u in sorted(miss.items(), key=lambda kv: -(kv[1]['calls'] + kv[1]['ptrs']))[:a.top]:
        print('  %6d  (calls %5d, ptrs %4d)  %#x %s' % (u['calls'] + u['ptrs'], u['calls'], u['ptrs'], t, u['names'][0]))

    # rewrite
    smap = {}
    for u in pres.values():
        n = present(u['names'])
        smap[n] = new[n]
    for u in union.values():     # all aliases that exist
        for n in u['names']:
            if n in new:
                smap[n] = new[n]
    buf, rep = rewrite_calls(data, smap, a.slide, sites=sites, dry_run=a.dry_run)
    print('\n== rewrite_calls (%s, slide %#x):' % ('dry-run' if a.dry_run else 'patch', a.slide),
          {k: v for k, v in rep.items() if k not in ('missing_names', 'out_of_range')})
    print('   out-of-int32-range sites:', len(rep['out_of_range']), rep['out_of_range'][:5])
    if buf is not None:
        open(a.out, 'wb').write(buf)
        print('   wrote', a.out)
    if a.map_out:
        import json
        json.dump(dict(
            calls={hex(t): dict(v, new=new.get(v['name'])) for t, v in res.items()},
            unresolved_calls={hex(t): v for t, v in unres.items()},
            chained_targets={hex(t): dict(name=cres[t], refs=n) for t, n in ctargets.items()},
            missing={hex(t): u for t, u in miss.items()}), open(a.map_out, 'w'), indent=1)
        print('   wrote', a.map_out)


if __name__ == '__main__':
    main()
