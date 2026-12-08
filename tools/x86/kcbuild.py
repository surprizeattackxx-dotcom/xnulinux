#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Rebuild Apple's x86_64 BootKernelExtensions.kc (MH_FILESET) around a source-built kernel.

    kcbuild.py APPLE_KC NEW_KERNEL --out OUT_KC [--stage 1|2|3|4] [--cache scan.pickle] [--map-out map.json]
    kcbuild.py --check OUT_KC [--orig APPLE_KC] [--new-kernel NEW_KERNEL] [--cache scan.pickle]

NEW_KERNEL is an unstripped x86_64 MH_EXECUTE linked at the segment addresses of Apple's com.apple.kernel (the slots that
Apple's kernel occupies in the collection; the kexts occupy the holes between them and stay exactly where they are).

Stages (--stage N stops after stage N; the output file then holds the work of stages 1..N; stage 1 only writes --map-out):
  1  symbol map   every Apple-kernel address reached from a kext (call/jmp rel32 target or chained-pointer target) is named
                  through the kernel entry's LC_SYMTAB (exact symbol, else nearest preceding symbol + delta) and looked up by
                  name (llvm-nm) in the new kernel.
  2  calls        the rel32 of every direct call/jmp/jcc from kext code into the kernel is rewritten (int32 range checked). Sites come
                  from a capstone skipdata sweep (as in kcrebind.py) plus a brute-force E8/E9 pass for sites the sweep lost sync on.
                  A site whose target is not a symbol (data bytes in __text that decode as a call) is left alone and reported.
  3  chains       the 30-bit target field (offset from the lowest vmaddr) of every format-11 chained pointer
                  (DYLD_CHAINED_PTR_X86_64_KERNEL_CACHE) that points into the kernel is rewritten; every other bit and the
                  chain structure stay as they are (chains are re-walked and compared).
  4  kernel       the com.apple.kernel contents are replaced: segment bytes go to the new kernel's vmaddrs (file offset =
                  top-level segment mapping), the kernel entry's Mach-O header becomes the new kernel's (segment/section file
                  offsets remapped, MH_DYLIB_IN_CACHE set), its __LINKEDIT (symtab, strtab, function starts, ...) and any
                  __LINKINFO that does not fit Apple's slot are appended to the file and the top-level __LINKEDIT is extended,
                  LC_FILESET_ENTRY is updated. __PRELINK_INFO and every kext region are left alone.

Self-test: extract the com.apple.kernel entry of the KC into a standalone Mach-O and use that as NEW_KERNEL; stages 2 and 3 then
change nothing and the output differs from the input only in the kernel header, the appended __LINKEDIT and the top-level
__LINKEDIT size fields.

--standin: development aid. The kernel is not linked at Apple's addresses, so every segment is shifted by name onto the
slot of the same-named Apple kernel segment (and symbol/section/entry addresses with it). The result is self-consistent but
the code inside is not meant to run.
"""
import argparse
import bisect
import json
import pickle
import re
import struct
import subprocess
import sys
from collections import Counter, defaultdict

LC_SEGMENT_64, LC_SYMTAB, LC_DYSYMTAB, LC_UNIXTHREAD = 0x19, 0x2, 0xb, 0x5
LC_FILESET_ENTRY, LC_DYLD_CHAINED_FIXUPS = 0x80000035, 0x80000034
LINKEDIT_DATA_CMDS = {0x1d, 0x1e, 0x26, 0x29, 0x2b, 0x2e, 0x80000033, 0x80000034}
MH_FILESET, MH_DYLIB_IN_CACHE = 12, 0x80000000
KERNEL_ID = 'com.apple.kernel'
DEFAULT_NM = '/home/deck/Documents/Default Project/toolchain/llvm/bin/llvm-nm'
M64 = 0xffffffffffffffff
PAGE = 0x1000
APPEND_ALIGN = 0x4000
FMT11_TARGET_MASK = 0x3fffffff


def cstr(b):
    return bytes(b).split(b'\0')[0].decode('latin1')


def up(v, a=PAGE):
    return (v + a - 1) // a * a


# ------------------------------------------------------------------ Mach-O
class Mach:
    """Load commands of one Mach-O header at offset `off` of buffer `d` (kernel file or kernel entry inside the KC)."""

    def __init__(self, d, off=0):
        self.d, self.off = d, off
        magic, self.cpu, self.sub, self.ftype, ncmds, self.sizeofcmds, self.flags, _ = struct.unpack_from('<8I', d, off)
        if magic != 0xfeedfacf or self.cpu != 0x01000007:
            raise ValueError('not an x86_64 Mach-O at %#x' % off)
        self.cmds, self.segs = [], []     # cmds: (cmd, cmdoff, cmdsize); segs: dicts
        p = off + 32
        for _ in range(ncmds):
            c, l = struct.unpack_from('<II', d, p)
            self.cmds.append((c, p, l))
            if c == LC_SEGMENT_64:
                nm, va, vs, fo, fs, mp, ip, nsec, fl = struct.unpack_from('<16s4Q4I', d, p + 8)
                seg = dict(name=cstr(nm), va=va, vmsize=vs, fileoff=fo, filesize=fs, maxprot=mp, initprot=ip, cmdoff=p, secs=[])
                for k in range(nsec):
                    q = p + 72 + k * 80
                    sn, sg, sva, ssz, sfo = struct.unpack_from('<16s16s2QI', d, q)
                    fl2 = struct.unpack_from('<I', d, q + 64)[0]
                    seg['secs'].append(dict(name=cstr(sn), seg=cstr(sg), va=sva, size=ssz, offset=sfo, flags=fl2, cmdoff=q))
                self.segs.append(seg)
            p += l

    def cmd(self, c):
        return next((o for cc, o, _ in self.cmds if cc == c), None)

    def seg(self, name):
        return next((s for s in self.segs if s['name'] == name), None)

    def sections(self):
        return [s for g in self.segs for s in g['secs']]

    def symtab(self):
        o = self.cmd(LC_SYMTAB)
        return struct.unpack_from('<4I', self.d, o + 8) if o is not None else None

    def read_symbols(self, fileoff_of=lambda x: x):
        """-> [(name, value, ntype, nsect)] from this header's LC_SYMTAB; `fileoff_of` maps the symtab's offsets to buffer offsets."""
        symoff, nsyms, stroff, strsize = self.symtab()
        d = self.d
        out = []
        for i in range(nsyms):
            strx, ntype, nsect, ndesc, nval = struct.unpack_from('<IBBHQ', d, fileoff_of(symoff) + 16 * i)
            e = d.index(b'\0', fileoff_of(stroff) + strx)
            out.append((bytes(d[fileoff_of(stroff) + strx:e]).decode('latin1'), nval, ntype, nsect))
        return out


# ------------------------------------------------------------------ the collection
class KC:
    def __init__(self, d):
        self.d = d
        magic, cpu, _, ftype, ncmds = struct.unpack_from('<5I', d, 0)
        if magic != 0xfeedfacf or cpu != 0x01000007 or ftype != MH_FILESET:
            raise ValueError('not an x86_64 MH_FILESET')
        self.top = []          # dicts in LC order (index = chained-fixup segment index)
        self.entries = {}      # id -> dict(va, fileoff, cmdoff)
        self.chained = None
        off = 32
        for _ in range(ncmds):
            c, l = struct.unpack_from('<II', d, off)
            if c == LC_SEGMENT_64:
                nm, va, vs, fo, fs = struct.unpack_from('<16s4Q', d, off + 8)
                self.top.append(dict(name=cstr(nm), va=va, vmsize=vs, fileoff=fo, filesize=fs, cmdoff=off))
            elif c == LC_FILESET_ENTRY:
                va, fo, nmoff = struct.unpack_from('<QQI', d, off + 8)
                self.entries[cstr(d[off + nmoff:off + l])] = dict(va=va, fileoff=fo, cmdoff=off)
            elif c == LC_DYLD_CHAINED_FIXUPS:
                self.chained = struct.unpack_from('<II', d, off + 8)
            off += l
        if KERNEL_ID not in self.entries:
            raise ValueError('no com.apple.kernel fileset entry')
        self.base = min(s['va'] for s in self.top)
        # chained-fixup segment_offset is relative to the vmaddr of the segment at fileoff 0 (__TEXT), the 30-bit target to the
        # lowest vmaddr (__HIB): both established empirically (see kcrebind.py).
        self.chain_base = next(s['va'] for s in self.top if s['fileoff'] == 0 and s['filesize'])
        self._fs = sorted((s['va'], s['va'] + s['filesize'], s['fileoff']) for s in self.top if s['filesize'])
        self._fsv = [s[0] for s in self._fs]
        self.kernel = Mach(d, self.entries[KERNEL_ID]['fileoff'])
        # kernel layout as the KC describes it
        self.ksegs = [s for s in self.kernel.segs if s['vmsize'] and s['name'] not in ('__LINKEDIT', '__LINKINFO')]
        self.kranges = sorted((s['va'], s['va'] + s['vmsize']) for s in self.ksegs)
        self._kv = [a for a, _ in self.kranges]
        self.ksecs = sorted((s['va'], s['va'] + s['size'], s) for s in self.kernel.sections() if s['size'])
        self._ksv = [x[0] for x in self.ksecs]
        self._load_symbols()

    def fileoff(self, va):
        i = bisect.bisect_right(self._fsv, va) - 1
        if i >= 0 and va < self._fs[i][1]:
            return self._fs[i][2] + va - self._fs[i][0]
        return None

    def _load_symbols(self):
        self.syms = [s for s in self.kernel.read_symbols() if not s[2] & 0xe0 and (s[2] & 0x0e) == 0x0e and s[3]]
        self.by_addr = defaultdict(list)
        for n, a, t, _ in self.syms:
            self.by_addr[a].append((n, bool(t & 1) and not t & 0x10))
        for a in self.by_addr:
            self.by_addr[a].sort(key=lambda t: (not t[1], t[0]))
        self.sym_addrs = sorted(self.by_addr)

    def in_kernel_seg(self, a):
        i = bisect.bisect_right(self._kv, a) - 1
        return i >= 0 and a < self.kranges[i][1]

    def kernel_section(self, a):
        i = bisect.bisect_right(self._ksv, a) - 1
        while i >= 0:
            lo, hi, s = self.ksecs[i]
            if lo <= a < hi:
                return s
            if a - lo > 0x1000000:
                break
            i -= 1
        return None

    def in_kernel(self, a):
        return self.kernel_section(a) is not None

    def kext_entries(self):
        return [(n, e) for n, e in self.entries.items() if n != KERNEL_ID]


# ------------------------------------------------------------------ scans (same semantics as kcrebind.py)
def scan_calls(kc):
    """Linear (skipdata) disassembly of every kext executable section.
    -> sites [(kext, field_va, insn_va, size, mnemonic, target)], stats"""
    import capstone as C
    md = C.Cs(C.CS_ARCH_X86, C.CS_MODE_64)
    md.detail = False
    md.skipdata = True
    d = kc.d
    sites, st = [], Counter()
    for name, e in kc.kext_entries():
        for sec in Mach(d, e['fileoff']).sections():
            if not sec['flags'] & 0x80000400 or not sec['size']:
                continue
            o = kc.fileoff(sec['va'])
            if o is None:
                continue
            sva = sec['va']
            for a, size, mn, ops in md.disasm_lite(bytes(d[o:o + sec['size']]), sva):
                if mn in ('call', 'jmp') and ops.startswith('0x'):
                    t = int(ops, 16)
                    if not kc.in_kernel(t):
                        continue
                    ins = d[o + a - sva:o + a - sva + size]
                    if size >= 5 and ins[-5] in (0xE8, 0xE9) and struct.unpack('<i', ins[-4:])[0] == t - (a + size):
                        sites.append((name, a + size - 4, a, size, mn, t))
                    else:
                        st['odd_encoding'] += 1
                elif mn[0] == 'j' and ops.startswith('0x') and kc.in_kernel(int(ops, 16)):
                    # Conditional tail calls (`jne _proc_pid`): 0F 8x rel32. These must be rebound like call/jmp; left alone
                    # they jump into the middle of whatever the new kernel has at Apple's old address.
                    t = int(ops, 16)
                    ins = d[o + a - sva:o + a - sva + size]
                    if size >= 6 and ins[-6] == 0x0F and 0x80 <= ins[-5] <= 0x8F and struct.unpack('<i', ins[-4:])[0] == t - (a + size):
                        sites.append((name, a + size - 4, a, size, mn, t))
                        st['jcc_into_kernel'] += 1
                    else:
                        st['odd_encoding'] += 1
                elif mn == '.byte':
                    st['skipdata_bytes'] += size
            st['sections'] += 1
    st['kexts'] = len(kc.kext_entries())
    return sites, st


def extra_call_sites(kc, sites):
    """Linear sweeps lose sync after instructions capstone mis-sizes (e.g. `67 0f b9 /r` ud1 traps, 43 genuine
    `call ___stack_chk_fail`/`call _memmove` sites are lost that way). Brute force: any E8/E9 in kext code whose rel32 lands exactly on a
    kernel symbol address and which the sweep did not report, kept if the target is already called >= 50 times by swept sites, or the preceding bytes
    re-synchronise (a decode from one of the 16 previous bytes reaches the opcode without an invalid instruction). -> (accepted_sites, rejected_count, total_candidates)"""
    import capstone as C
    md = C.Cs(C.CS_ARCH_X86, C.CS_MODE_64)
    have = {s[1] for s in sites}
    syms = set(kc.sym_addrs)
    freq = Counter(s[5] for s in sites)
    acc, rej = [], 0
    for name, e in kc.kext_entries():
        for sec in Mach(kc.d, e['fileoff']).sections():
            if not sec['flags'] & 0x80000400 or not sec['size']:
                continue
            o = kc.fileoff(sec['va'])
            if o is None:
                continue
            b = bytes(kc.d[o:o + sec['size']])
            for op in (0xe8, 0xe9):
                i = b.find(bytes([op]))
                while i != -1:
                    if i + 5 <= len(b):
                        f = sec['va'] + i + 1
                        t = f + 4 + struct.unpack_from('<i', b, i + 1)[0]
                        if t in syms and f not in have:
                            good = freq[t] >= 50      # heavily used targets (___stack_chk_fail, _memmove, ...) are not coincidences
                            for k in range(0 if good else 1, 17):
                                if good:
                                    break
                                if i - k < 0:
                                    break
                                pos = i - k
                                for ins in md.disasm(b[i - k:i], sec['va'] + i - k):
                                    pos = ins.address - sec['va'] + ins.size
                                if pos == i:
                                    good = True
                                    break
                            if good:
                                acc.append((name, f, f - 1, 5, 'call' if op == 0xe8 else 'jmp', t))
                            else:
                                rej += 1
                    i = b.find(bytes([op]), i + 1)
    return acc, rej


def walk_chains(kc, d=None):
    """All chained pointers (format 11). -> [(seg_index, loc_va, fileoff, raw)] in chain order."""
    d = kc.d if d is None else d
    out = []
    if not kc.chained:
        return out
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
        segva = (kc.chain_base + seg_off) & M64
        for pi, ps in enumerate(pages):
            if ps == 0xFFFF:
                continue
            if ps & 0x8000:
                raise ValueError('DYLD_CHAINED_PTR_START_MULTI not supported')
            loc = segva + pi * page_size + ps
            while True:
                fo = kc.fileoff(loc)
                raw = struct.unpack_from('<Q', d, fo)[0]
                out.append((si, loc, fo, raw))
                nxt = (raw >> 51) & 0xfff
                if not nxt:
                    break
                loc += nxt        # stride: 1 byte for format 11
    return out


def chain_target(kc, raw):
    return kc.base + (raw & FMT11_TARGET_MASK)


def segment_owners(kc):
    """Sorted [(va, end, owner, segname)] of every non-empty segment of every fileset entry."""
    owners = []
    for n, e in kc.entries.items():
        for s in Mach(kc.d, e['fileoff']).segs:
            if s['vmsize'] and s['name'] != '__LINKEDIT':
                owners.append((s['va'], s['va'] + s['vmsize'], n, s['name']))
    owners.sort()
    return owners


def owner_of(owners, starts, a):
    i = bisect.bisect_right(starts, a) - 1
    return owners[i] if i >= 0 and a < owners[i][1] else None


def chained_into_kernel(kc, chain=None):
    """-> (records [(kext, segname, loc_va, fileoff, raw, target)], stats). Records: chained pointers in kext segments whose
    target lies in a kernel *section* (what kcrebind counts) or merely in a kernel *segment* (stats['target_in_kernel_segment_only'])."""
    chain = walk_chains(kc) if chain is None else chain
    owners = segment_owners(kc)
    starts = [o[0] for o in owners]
    recs, st = [], Counter()
    for si, loc, fo, raw in chain:
        own = owner_of(owners, starts, loc)
        st['pointers_total'] += 1
        if own is None:
            st['owner_unknown'] += 1
            continue
        if own[2] == KERNEL_ID:
            st['pointers_in_kernel_segments'] += 1
            continue
        t = chain_target(kc, raw)
        if kc.in_kernel(t):
            recs.append((own[2], own[3], loc, fo, raw, t))
        elif kc.in_kernel_seg(t):
            st['target_in_kernel_segment_only'] += 1
            recs.append((own[2], own[3], loc, fo, raw, t))
    st['pointers_into_kernel'] = len(recs)
    return recs, st


def unchained_pointer_scan(kc, chain):
    """Aligned 8-byte values in kext segments that lie in the kernel's address range and are not chained locations. Counts only."""
    locs = {fo for _, _, fo, _ in chain}
    lo, hi = kc.kranges[0][0], kc.kranges[-1][1]
    d = kc.d
    res, ex = Counter(), []
    res['_qwords_scanned'] = 0
    for n, e in kc.kext_entries():
        for s in Mach(d, e['fileoff']).segs:
            if not s['filesize'] or s['name'] == '__LINKEDIT':
                continue
            o = kc.fileoff(s['va'])
            if o is None:
                continue
            o8 = (o + 7) & ~7
            mv = memoryview(d)[o8:o + s['filesize'] - ((o + s['filesize'] - o8) % 8)].cast('Q')
            res['_qwords_scanned'] += len(mv)
            for i, v in enumerate(mv):
                if lo <= v < hi and (o8 + i * 8) not in locs and kc.in_kernel_seg(v):
                    res[s['name']] += 1
                    if len(ex) < 8:
                        ex.append((n, s['name'], s['va'] + (o8 + i * 8 - o), v))
    return res, ex


# ------------------------------------------------------------------ new kernel
def llvm_nm_symbols(path, nm):
    out = subprocess.run([nm, '--defined-only', '--no-sort', path], capture_output=True, text=True, check=True).stdout
    syms = {}
    for line in out.splitlines():
        p = line.split(None, 2)
        if len(p) == 3 and re.fullmatch(r'[0-9a-fA-F]+', p[0]) and p[1] not in ('-', 'a', 'A', 'U', 'u'):
            ext = p[1].isupper()
            old = syms.get(p[2])
            if old is None or (ext and not old[1]):      # an exported definition wins over a same-named local one
                syms[p[2]] = (int(p[0], 16), ext)
    return syms


class Placement:
    """Where each segment of the new kernel goes inside the collection."""

    def __init__(self, kc, nk, standin):
        self.kc, self.nk, self.standin = kc, nk, standin
        top_le = next(s for s in kc.top if s['name'] == '__LINKEDIT')
        self.top_linkedit = top_le
        # kernel slots: top-level segments holding a non-empty kernel segment (everything but __LINKEDIT/__LINKINFO)
        self.slots = []
        for t in kc.top:
            if t['name'] != '__LINKEDIT' and t['filesize'] and any(t['va'] <= s['va'] < t['va'] + t['vmsize'] for s in kc.ksegs):
                self.slots.append(t)
        apple = {s['name']: s for s in kc.kernel.segs}
        self.plan = []        # dicts: seg, mode, final_va
        for s in nk.segs:
            n = s['name']
            if n == '__LINKEDIT':
                mode, va = 'append', None
            elif n == '__LINKINFO' and s['vmsize']:
                a = apple.get('__LINKINFO')
                if a and up(s['filesize']) <= a['vmsize'] and (standin or s['va'] == a['va']):
                    mode, va = 'inlinkinfo', a['va']
                else:
                    mode, va = 'append', None
            elif not s['vmsize']:
                mode = 'empty'
                va = apple[n]['va'] if standin and n in apple else s['va']
            else:
                mode = 'slot'
                va = apple[n]['va'] if standin and n in apple and apple[n]['vmsize'] else s['va']
                if standin and not (n in apple and apple[n]['vmsize']):
                    raise SystemExit('--standin: no Apple kernel segment named %s' % n)
            self.plan.append(dict(seg=s, mode=mode, final_va=va))

    def check(self):
        """-> list of problems (empty = every segment sits in a kernel slot)."""
        bad = []
        for p in self.plan:
            s = p['seg']
            if p['mode'] != 'slot':
                continue
            va = p['final_va']
            slot = next((t for t in self.slots if t['va'] <= va and va + s['vmsize'] <= t['va'] + t['vmsize']), None)
            p['slot'] = slot['name'] if slot else None
            if slot is None:
                bad.append('%s [%#x,%#x) lies in no kernel slot of the collection' % (s['name'], va, va + s['vmsize']))
        spans = sorted((p['final_va'], p['final_va'] + p['seg']['vmsize'], p['seg']['name']) for p in self.plan if p['mode'] == 'slot')
        for (a0, a1, n0), (b0, b1, n1) in zip(spans, spans[1:]):
            if b0 < a1:
                bad.append('segments %s and %s overlap' % (n0, n1))
        return bad

    def tr(self, a):
        """new-kernel address -> collection address (identity unless --standin)."""
        if not self.standin:
            return a
        for closed in (0, 1):
            for p in self.plan:
                s = p['seg']
                if p['mode'] == 'slot' and s['va'] <= a < s['va'] + s['vmsize'] + closed:
                    return a + p['final_va'] - s['va']
        return a


# ------------------------------------------------------------------ stage 1
class SymbolMap:
    def __init__(self, kc, call_sites, chain_recs, newsyms, tr, max_delta):
        self.t = {}     # apple target -> dict(status, name, delta, new, kinds)
        nd = sorted({a for a, _ in newsyms.values()})
        self.conflicts = []
        calls = Counter(s[5] for s in call_sites)
        ptrs = Counter(r[5] for r in chain_recs)
        for t in set(calls) | set(ptrs):
            r = dict(calls=calls.get(t, 0), ptrs=ptrs.get(t, 0), delta=0, name=None, new=None)
            names = kc.by_addr.get(t)
            if names:
                base = t
            else:
                i = bisect.bisect_right(kc.sym_addrs, t) - 1
                base = kc.sym_addrs[i] if i >= 0 else None
                names = kc.by_addr.get(base)
                if names is None:
                    r['status'] = 'no_symbol'
                    self.t[t] = r
                    continue
                sa, sb = kc.kernel_section(base), kc.kernel_section(t)
                if sa is not sb:
                    r['status'] = 'nearest_symbol_in_other_section'
                    r['nearest'] = names[0][0]
                    r['delta'] = t - base
                    self.t[t] = r
                    continue
                r['delta'] = t - base
            r['name'] = names[0][0]
            found = [(n, newsyms[n][0]) for n, _ in names if n in newsyms]
            if not found:
                r['status'] = 'missing_in_new_kernel'
                self.t[t] = r
                continue
            if len({a for _, a in found}) > 1:
                self.conflicts.append((hex(t), found))
            nb = tr(found[0][1])
            r['name'] = found[0][0]
            r['new'] = nb + r['delta']
            j = bisect.bisect_right(nd, found[0][1])
            if r['delta'] and (r['delta'] > max_delta or (j < len(nd) and r['delta'] >= nd[j] - found[0][1])):
                r['status'] = 'delta_too_large' if r['delta'] > max_delta else 'delta_crosses_next_new_symbol'
            else:
                r['status'] = 'exact' if not r['delta'] else 'delta'
            self.t[t] = r

    def usable(self, t):
        r = self.t.get(t)
        return r['new'] if r and r['status'] in ('exact', 'delta') else None

    def report(self, kc, top=25):
        print('== stage 1: symbol map (Apple kernel address -> new kernel address)')
        for kind in ('calls', 'ptrs'):
            ts = [r for r in self.t.values() if r[kind]]
            print('%-6s %5d distinct targets / %6d refs; by status: %s' % (
                kind, len(ts), sum(r[kind] for r in ts),
                dict(Counter(r['status'] for r in ts))))
            dl = [(t, r) for t, r in self.t.items() if r[kind] and r['delta']]
            print('       delta != 0: %d targets (%d refs); largest delta %s' % (
                len(dl), sum(r[kind] for _, r in dl), max((r['delta'] for _, r in dl), default=0)))
            for t, r in sorted(dl, key=lambda x: -x[1]['delta'])[:6]:
                print('         %#x = %s+%d -> %s [%s] refs %d' % (t, r['name'] or r.get('nearest'), r['delta'],
                                                                   hex(r['new']) if r['new'] else None, r['status'], r[kind]))
        bad = [(t, r) for t, r in self.t.items() if r['status'] not in ('exact', 'delta')]
        print('unusable targets (no name / missing / bad delta): %d (%d call refs, %d pointer refs)' % (
            len(bad), sum(r['calls'] for _, r in bad), sum(r['ptrs'] for _, r in bad)))
        for t, r in sorted(bad, key=lambda x: -(x[1]['calls'] + x[1]['ptrs']))[:top]:
            c, near, dist = kc_classify(kc, t)
            print('   %#x calls %d ptrs %d [%s] %s+%d  (%s)' % (t, r['calls'], r['ptrs'], r['status'], near, dist, c))
        print('alias conflicts (same Apple address, different new addresses by name): %d' % len(self.conflicts))
        sec = Counter()
        for t, r in self.t.items():
            if r['ptrs']:
                s = kc.kernel_section(t)
                sec[(s['seg'], s['name']) if s else ('<none>', hex(t))] += r['ptrs']
        print('chained refs by kernel section:', dict(sec))

    def dump(self, path):
        json.dump({hex(t): dict(r, new=hex(r['new']) if r['new'] else None) for t, r in sorted(self.t.items())},
                  open(path, 'w'), indent=1)


def kc_classify(kc, a):
    i = bisect.bisect_right(kc.sym_addrs, a) - 1
    if i < 0:
        return 'before_first_symbol', None, 0
    s = kc.sym_addrs[i]
    sec = kc.kernel_section(a)
    return ('%s,%s' % (sec['seg'], sec['name']) if sec else 'no_section'), kc.by_addr[s][0][0], a - s


# ------------------------------------------------------------------ stage 2
def rewrite_calls(buf, kc, sites, smap, verify=True):
    rep = Counter()
    oor, skipped = [], []
    for kext, field_va, ins_va, size, mn, t in sites:
        new = smap.usable(t)
        if new is None:
            rep['skipped_unusable_target'] += 1
            skipped.append((kext, hex(field_va), hex(t)))
            continue
        disp = new - (field_va + 4)
        if not -(1 << 31) <= disp < (1 << 31):
            rep['out_of_int32_range'] += 1
            oor.append((kext, hex(field_va), hex(t), disp))
            continue
        struct.pack_into('<i', buf, kc.fileoff(field_va), disp)
        rep['rewritten'] += 1
        if disp != t - (field_va + 4):
            rep['changed'] += 1
    if verify:    # re-parse: decode every rewritten site again
        bad = 0
        oor_set = {o[1] for o in oor}
        for kext, field_va, ins_va, size, mn, t in sites:
            new = smap.usable(t)
            if new is None:
                continue
            d = struct.unpack_from('<i', buf, kc.fileoff(field_va))[0]
            if field_va + 4 + d != new and hex(field_va) not in oor_set:
                bad += 1
        rep['verify_mismatch'] = bad
    return rep, oor, skipped


# ------------------------------------------------------------------ stage 3
def rewrite_chains(buf, kc, recs, smap, chain_before):
    rep = Counter()
    unusable = []
    for kext, seg, loc, fo, raw, t in recs:
        new = smap.usable(t)
        if new is None:
            rep['skipped_unusable_target'] += 1
            unusable.append((kext, hex(loc), hex(t)))
            continue
        off = new - kc.base
        if not 0 <= off <= FMT11_TARGET_MASK:
            rep['target_offset_out_of_30_bits'] += 1
            continue
        struct.pack_into('<Q', buf, fo, (raw & ~FMT11_TARGET_MASK) | off)
        rep['rewritten'] += 1
        if off != raw & FMT11_TARGET_MASK:
            rep['changed'] += 1
    after = walk_chains(kc, buf)
    ok = len(after) == len(chain_before) and all(
        a[0] == b[0] and a[1] == b[1] and a[2] == b[2] and (a[3] >> 30) == (b[3] >> 30) for a, b in zip(after, chain_before))
    rep['chain_rewalk_same_structure'] = int(ok)
    rep['pointers_after'] = len(after)
    return rep, unusable


# ------------------------------------------------------------------ stage 4
def replace_kernel(buf, kc, nk_data, nk, pl, report):
    problems = pl.check()
    if problems:
        raise SystemExit('new kernel does not fit the collection:\n  ' + '\n  '.join(problems))
    top_le = pl.top_linkedit
    if top_le['fileoff'] + top_le['filesize'] != len(buf):
        raise SystemExit('top-level __LINKEDIT is not at the end of the file')
    # 4a. empty the kernel slots (everything the old kernel owned; the kernel header page lives inside the first slot)
    for t in pl.slots:
        fo = t['fileoff']
        buf[fo:fo + t['filesize']] = bytes(t['filesize'])
    # 4b. append LINKINFO (if it does not fit) and LINKEDIT
    app_fo = len(buf)
    place = {}                     # segment name -> (va, fileoff)
    for p in pl.plan:
        s = p['seg']
        if p['mode'] != 'append':
            continue
        app_fo = up(app_fo, APPEND_ALIGN)
        buf.extend(bytes(app_fo - len(buf)))
        buf.extend(nk_data[s['fileoff']:s['fileoff'] + s['filesize']])
        buf.extend(bytes(up(s['filesize']) - s['filesize']))
        p['final_va'] = top_le['va'] + (app_fo - top_le['fileoff'])
        place[s['name']] = (p['final_va'], app_fo)
        app_fo = len(buf)
    new_end = up(len(buf), APPEND_ALIGN)
    buf.extend(bytes(new_end - len(buf)))
    struct.pack_into('<2Q', buf, top_le['cmdoff'] + 32, new_end - top_le['fileoff'], top_le['fileoff'])   # vmsize, fileoff (unchanged)
    struct.pack_into('<Q', buf, top_le['cmdoff'] + 48, new_end - top_le['fileoff'])                          # filesize
    top_le['vmsize'] = top_le['filesize'] = new_end - top_le['fileoff']
    kc._fs = sorted((s['va'], s['va'] + s['filesize'], s['fileoff']) for s in kc.top if s['filesize'])
    kc._fsv = [s[0] for s in kc._fs]
    # 4c. copy segment bytes to the slots
    def fo_of(va):
        i = bisect.bisect_right(kc._fsv, va) - 1
        if i < 0 or va >= kc._fs[i][1]:
            return None
        return kc._fs[i][2] + va - kc._fs[i][0]

    hdr = next(p for p in pl.plan if p['seg']['fileoff'] == 0 and p['seg']['filesize'])
    for p in pl.plan:
        s = p['seg']
        if p['mode'] in ('slot', 'inlinkinfo') and s['filesize']:
            fo = fo_of(p['final_va'])
            if fo is None or fo + s['filesize'] > len(buf):
                raise SystemExit('cannot place %s' % s['name'])
            buf[fo:fo + s['filesize']] = nk_data[s['fileoff']:s['fileoff'] + s['filesize']]
            place[s['name']] = (p['final_va'], fo)
        elif p['mode'] == 'empty':
            place[s['name']] = (p['final_va'], fo_of(p['final_va']) or 0)
    hdr_va, hdr_fo = place[hdr['seg']['name']]
    # 4d. patch the kernel entry's header (now sitting in the buffer) with remapped offsets
    m = Mach(buf, hdr_fo)
    le_old = nk.seg('__LINKEDIT')
    le_va, le_fo = place['__LINKEDIT']
    shift = le_fo - le_old['fileoff']
    struct.pack_into('<I', buf, hdr_fo + 24, m.flags | MH_DYLIB_IN_CACHE)
    for seg in m.segs:
        va, fo = place[seg['name']]
        c = seg['cmdoff']
        struct.pack_into('<Q', buf, c + 24, va)                      # vmaddr
        struct.pack_into('<Q', buf, c + 40, fo)                      # fileoff (collection file offset)
        if seg['name'] == '__LINKEDIT':
            struct.pack_into('<Q', buf, c + 32, up(le_old['filesize']))   # vmsize; filesize stays
        for sec in seg['secs']:
            q = sec['cmdoff']
            struct.pack_into('<Q', buf, q + 32, sec['va'] + va - seg['va'])
            if sec['offset']:
                struct.pack_into('<I', buf, q + 48, sec['offset'] - seg['fileoff'] + fo)
    lo, hi = le_old['fileoff'], le_old['fileoff'] + le_old['filesize']
    for cmd, o, l in m.cmds:
        offs = []
        if cmd == LC_SYMTAB:
            offs = [8, 16]
        elif cmd == LC_DYSYMTAB:
            offs = [32, 40, 48, 56, 64, 72]
        elif cmd in LINKEDIT_DATA_CMDS:
            offs = [8]
        elif cmd in (0x22, 0x80000022):
            offs = [8, 16, 24, 32, 40]
        elif cmd == LC_UNIXTHREAD and pl.standin:
            rip = struct.unpack_from('<Q', buf, o + 8 + 8 + 16 * 8)[0]
            struct.pack_into('<Q', buf, o + 8 + 8 + 16 * 8, pl.tr(rip))
        for k in offs:
            v = struct.unpack_from('<I', buf, o + k)[0]
            if v:
                if not lo <= v <= hi:
                    raise SystemExit('load command %#x offset field +%d = %#x is outside the new __LINKEDIT [%#x,%#x]' % (cmd, k, v, lo, hi))
                struct.pack_into('<I', buf, o + k, v + shift)
    if pl.standin:    # translate symbol values (nlist) in the appended symtab
        symoff, nsyms, stroff, strsize = m.symtab()
        for i in range(nsyms):
            q = symoff + 16 * i
            ntype, nsect = struct.unpack_from('<BB', buf, q + 4)
            if (ntype & 0x0e) == 0x0e and nsect and not ntype & 0xe0:
                v = struct.unpack_from('<Q', buf, q + 8)[0]
                struct.pack_into('<Q', buf, q + 8, pl.tr(v))
    # 4e. fileset entry
    e = kc.entries[KERNEL_ID]
    struct.pack_into('<QQ', buf, e['cmdoff'] + 8, hdr_va, hdr_fo)
    report['kernel_header_va'] = hex(hdr_va)
    report['kernel_header_fileoff'] = hex(hdr_fo)
    report['appended'] = {k: (hex(v[0]), hex(v[1])) for k, v in place.items() if k in ('__LINKEDIT', '__LINKINFO') and v[1] >= top_le['fileoff']}
    report['file_size'] = hex(len(buf))
    report['segments'] = {p['seg']['name']: dict(mode=p['mode'], va=hex(place[p['seg']['name']][0]), size=hex(p['seg']['vmsize']),
                                                 slot=p.get('slot')) for p in pl.plan}


# ------------------------------------------------------------------ check (re-parse)
def check_kc(path, orig=None, new_kernel=None, nm=DEFAULT_NM, cache=None, rescan=False, standin=False):
    d = bytearray(open(path, 'rb').read())
    kc = KC(d)
    ok = True
    print('== check %s: %#x bytes, %d top-level segments, %d fileset entries' % (path, len(d), len(kc.top), len(kc.entries)))
    # top-level layout
    last = 0
    for t in sorted(kc.top, key=lambda t: t['fileoff']):
        if t['filesize'] and t['fileoff'] + t['filesize'] > len(d):
            print('  FAIL segment %s runs past EOF' % t['name'])
            ok = False
        if t['filesize'] and t['fileoff'] < last:
            print('  FAIL segment %s overlaps previous in the file' % t['name'])
            ok = False
        if t['filesize']:
            last = t['fileoff'] + t['filesize']
            if kc.fileoff(t['va']) != t['fileoff']:
                print('  note: segment %s fileoff %#x != va-mapping %#x' % (t['name'], t['fileoff'], kc.fileoff(t['va'])))
    print('  last top-level segment ends at %#x (file %#x)' % (last, len(d)))
    k = kc.kernel
    print('  kernel entry: va %#x fileoff %#x filetype %d flags %#x MH_DYLIB_IN_CACHE=%s ncmds %d' % (
        kc.entries[KERNEL_ID]['va'], kc.entries[KERNEL_ID]['fileoff'], k.ftype, k.flags, bool(k.flags & MH_DYLIB_IN_CACHE), len(k.cmds)))
    for s in k.segs:
        fo = kc.fileoff(s['va']) if s['vmsize'] else None
        good = (not s['filesize']) or (fo == s['fileoff'] and fo + s['filesize'] <= len(d))
        for sec in s['secs']:
            if sec['offset'] and kc.fileoff(sec['va']) != sec['offset']:
                good = False
        if not good:
            ok = False
        print('   %-18s va %#x vmsize %#x fileoff %#x filesize %#x %s' % (s['name'], s['va'], s['vmsize'], s['fileoff'], s['filesize'], 'ok' if good else 'MISMATCH'))
    if not k.flags & MH_DYLIB_IN_CACHE:
        ok = False
    st = k.symtab()
    print('  kernel LC_SYMTAB symoff %#x nsyms %d stroff %#x strsize %#x -> %d defined symbols parsed' % (st[0], st[1], st[2], st[3], len(kc.syms)))
    if st[0] + 16 * st[1] > len(d) or st[2] + st[3] > len(d):
        ok = False
        print('  FAIL symtab beyond EOF')
    hs = k.cmd(0x26)
    if hs:
        o, sz = struct.unpack_from('<II', d, hs + 8)
        a, p, n = kc.entries[KERNEL_ID]['va'], o, 0
        while p < o + sz:
            v = sh = 0
            while True:
                b = d[p]
                p += 1
                v |= (b & 0x7f) << sh
                sh += 7
                if not b & 0x80:
                    break
            if not v:
                break
            a += v
            n += 1
        print('  LC_FUNCTION_STARTS: %d entries, last %#x' % (n, a & M64))
    # chains
    chain = walk_chains(kc)
    recs, cst = chained_into_kernel(kc, chain)
    print('  chains: %s' % dict(cst))
    names = Counter()
    for kext, seg, loc, fo, raw, t in recs:
        names['exact_symbol' if t in kc.by_addr else 'no_exact_symbol'] += 1
    print('  chained pointers into the (new) kernel: %d, %s; distinct targets %d' % (len(recs), dict(names), len({r[5] for r in recs})))
    if cst['pointers_in_kernel_segments']:
        print('  WARN: chain entries inside kernel segments (they would walk over the new kernel\'s plain pointers)')
        ok = False
    # sites
    sites = None
    if cache:
        try:
            sites, _ = pickle.load(open(cache, 'rb'))
        except OSError:
            pass
    if rescan or sites is None and not cache:
        sites, sst = scan_calls(kc)
        print('  call scan: %d sites into the new kernel, %s' % (len(sites), dict(sst)))
    if sites is not None and orig:
        osites = sites + extra_call_sites(KC(bytearray(open(orig, 'rb').read())), sites)[0]
        print('  call sites = %d cached + %d from the brute-force pass' % (len(sites), len(osites) - len(sites)))
        sites = osites
    if sites is not None and not rescan:
        c = Counter()
        for kext, field_va, ins_va, size, mn, t0 in sites:
            tgt = field_va + 4 + struct.unpack_from('<i', d, kc.fileoff(field_va))[0]
            c['on_new_symbol' if tgt in kc.by_addr else ('in_new_kernel_not_at_symbol' if kc.in_kernel(tgt) else 'outside_kernel')] += 1
        print('  cached call sites re-decoded from this file: %d -> %s' % (len(sites), dict(c)))
    if orig and new_kernel:
        o = KC(bytearray(open(orig, 'rb').read()))
        nk_data = open(new_kernel, 'rb').read()
        nk = Mach(nk_data)
        pl = Placement(o, nk, standin)
        nsyms = llvm_nm_symbols(new_kernel, nm)
        # kernel syms of the output must equal the new kernel's (translated)
        out_syms = defaultdict(set)
        for n, a, t, s in k.read_symbols():
            if (t & 0x0e) == 0x0e and s:
                out_syms[n].add(a)
        miss = diff = 0
        for n, (a, ext) in nsyms.items():
            if n not in out_syms:
                miss += 1
            elif pl.tr(a) not in out_syms[n]:
                diff += 1
        print('  symtab vs llvm-nm of the new kernel: %d names, %d missing from output symtab, %d with a different address' % (len(nsyms), miss, diff))
        ok &= miss == 0 and diff == 0
        # segment bytes
        bad = []
        for s in nk.segs:
            if not s['filesize'] or s['name'] in ('__LINKEDIT',):
                continue
            ks = k.seg(s['name'])
            fo = kc.fileoff(ks['va'])
            a = bytes(d[fo:fo + s['filesize']])
            b = bytes(nk_data[s['fileoff']:s['fileoff'] + s['filesize']])
            if s['fileoff'] == 0:
                skip = 32 + nk.sizeofcmds
                a, b = a[skip:], b[skip:]
            if a != b:
                bad.append(s['name'])
        print('  new-kernel segment bytes equal in output: %s' % ('all' if not bad else 'DIFFER: %s' % bad))
        ok &= not bad
        # untouched regions: every top-level segment that is not a kernel slot (and not the header page) must equal the original
        # except for the patched call fields and chain slots
        patched = set()
        for kext, field_va, *_ in (sites or []):
            fo = kc.fileoff(field_va)
            patched.update(range(fo, fo + 4))
        for _, _, fo, _ in chain:
            patched.update(range(fo, fo + 8))
        kslot_fo = {t['fileoff'] for t in Placement(o, nk, standin).slots}
        a_, b_ = o.d, d
        stray = cnt = 0
        for t in o.top:
            if not t['filesize'] or t['fileoff'] in kslot_fo or t['fileoff'] == 0:
                continue
            lo, hi = t['fileoff'], t['fileoff'] + t['filesize']
            for i in range(lo, hi, 0x1000):
                j = min(i + 0x1000, hi)
                if a_[i:j] != b_[i:j]:
                    for x in range(i, j):
                        if a_[x] != b_[x]:
                            cnt += 1
                            if x not in patched:
                                stray += 1
        print('  bytes differing from the original outside kernel slots/header page: %d; outside patched call fields/chain slots: %d%s' % (
            cnt, stray, '' if sites is not None else ' (no call-site list given: call fields unknown, stray includes them)'))
        ok &= stray == 0 or sites is None
        # chains: same structure
        ch0 = walk_chains(o)
        same = len(ch0) == len(chain) and all(x[0] == y[0] and x[1] == y[1] and (x[3] >> 30) == (y[3] >> 30) for x, y in zip(ch0, chain))
        print('  chains: %d before, %d after, same locations/segments/next-links/upper bits: %s' % (len(ch0), len(chain), same))
        ok &= same
    print('== check %s' % ('PASSED' if ok else 'FAILED'))
    return ok


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('kc', help="Apple's BootKernelExtensions.kc (or, with --check, the collection to check)")
    ap.add_argument('new_kernel', nargs='?', help='unstripped kernel linked at the kernel slots of the collection')
    ap.add_argument('--out')
    ap.add_argument('--stage', type=int, default=4, choices=(1, 2, 3, 4))
    ap.add_argument('--check', action='store_true')
    ap.add_argument('--orig', help='with --check: Apple KC to compare against')
    ap.add_argument('--new-kernel', dest='new_kernel_opt')
    ap.add_argument('--standin', action='store_true')
    ap.add_argument('--llvm-nm', default=DEFAULT_NM)
    ap.add_argument('--cache', help='pickle cache of the call-site disassembly scan of the ORIGINAL Apple KC')
    ap.add_argument('--rescan', action='store_true', help='with --check: re-disassemble instead of decoding the cached sites')
    ap.add_argument('--map-out')
    ap.add_argument('--max-delta', type=lambda s: int(s, 0), default=0x1000,
                    help='largest nearest-symbol+delta that is still rewritten (default 0x1000)')
    a = ap.parse_args()
    if a.check:
        ok = check_kc(a.kc, a.orig, a.new_kernel or a.new_kernel_opt, a.llvm_nm, a.cache, a.rescan, a.standin)
        sys.exit(0 if ok else 1)
    if not a.new_kernel:
        ap.error('NEW_KERNEL required')
    buf = bytearray(open(a.kc, 'rb').read())
    kc = KC(buf)
    nk_data = open(a.new_kernel, 'rb').read()
    nk = Mach(nk_data)
    if nk.ftype != 2:
        sys.exit('new kernel is not MH_EXECUTE')
    pl = Placement(kc, nk, a.standin)
    print('Apple KC: %#x bytes, %d kexts, kernel entry %#x, %d kernel symbols; new kernel: %d segments' % (
        len(buf), len(kc.kext_entries()), kc.entries[KERNEL_ID]['va'], len(kc.syms), len(nk.segs)))
    print('kernel slots in the collection:', [(t['name'], hex(t['va']), hex(t['vmsize'])) for t in pl.slots])
    problems = pl.check()
    for p in pl.plan:
        s = p['seg']
        print('  new %-17s va %#x vmsize %#x -> %s %s' % (s['name'], s['va'], s['vmsize'], p['mode'],
                                                       '%#x slot %s' % (p['final_va'], p.get('slot')) if p['final_va'] else ''))
    if problems and a.stage >= 4:
        sys.exit('placement problems: ' + '; '.join(problems) + '\n(--standin shifts the segments by name for tests)')
    # stage 1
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
    print('call scan:', len(sites), 'rel32 call/jmp sites into kernel sections;', dict(stats))
    extras, nrej = extra_call_sites(kc, sites)
    print('brute-force E8/E9 pass: %d more call/jmp sites that the linear sweep lost sync on (%d candidates rejected as not re-synchronising)' % (len(extras), nrej))
    sites = sites + extras
    chain = walk_chains(kc)
    recs, cst = chained_into_kernel(kc, chain)
    print('chains:', dict(cst), '(%d distinct targets)' % len({r[5] for r in recs}))
    un, ex = unchained_pointer_scan(kc, chain)
    print('unchained 8-byte values in the kernel range inside kext segments: %s %s' % (dict(un), ex))
    newsyms = llvm_nm_symbols(a.new_kernel, a.llvm_nm)
    print('new kernel: %d defined symbols' % len(newsyms))
    smap = SymbolMap(kc, sites, recs, newsyms, pl.tr, a.max_delta)
    smap.report(kc)
    if a.map_out:
        smap.dump(a.map_out)
        print('wrote', a.map_out)
    if a.stage >= 2:
        rep, oor, skipped = rewrite_calls(buf, kc, sites, smap)
        print('== stage 2: calls', dict(rep), 'out of int32:', oor[:5], 'skipped:', skipped[:5])
    if a.stage >= 3:
        rep, unusable = rewrite_chains(buf, kc, recs, smap, chain)
        print('== stage 3: chains', dict(rep), 'unusable:', unusable[:5])
    if a.stage >= 4:
        rep = {}
        replace_kernel(buf, kc, nk_data, nk, pl, rep)
        print('== stage 4: kernel', json.dumps(rep, indent=1))
    if a.out and a.stage >= 2:
        open(a.out, 'wb').write(buf)
        print('wrote', a.out)


if __name__ == '__main__':
    main()
