#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""dscwhere.py CACHE_DIR PAGEFILE RIP...: name the dyld shared cache image (and nearest symbol) that holds user code RIPs.

PAGEFILE holds the 4 KiB guest page that contains the first RIP (read from the running VM, e.g. with gdb). The page's bytes are
searched for in every dyld_shared_cache_x86_64h* file under CACHE_DIR; the match gives that page's unslid cache address and
so the cache slide. Each RIP is unslid with it and named by the image whose __TEXT holds it, plus the nearest preceding symbol
from that image's LC_SYMTAB (exported/global symbols; local ones live in the separate .symbols file). Stdlib only.
"""
import mmap
import os
import struct
import sys

LC_SEGMENT_64, LC_SYMTAB = 0x19, 0x2


def main():
    cdir, pagefile = sys.argv[1], sys.argv[2]
    rips = [int(x, 16) for x in sys.argv[3:]]
    page = open(pagefile, 'rb').read()
    files = sorted(os.path.join(cdir, f) for f in os.listdir(cdir)
                   if f.startswith('dyld_shared_cache_x86_64h') and not f.endswith(('.atlas', '.map', '.symbols')))
    caches = []
    for path in files:
        f = open(path, 'rb')
        m = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        moff, mcount = struct.unpack_from('<II', m, 0x10)
        maps = [struct.unpack_from('<QQQII', m, moff + 32 * i) for i in range(mcount)]  # address size fileOffset maxProt initProt
        caches.append((path, m, maps))

    def file_to_vm(ci, fo):
        for addr, size, foff, _, _ in caches[ci][2]:
            if foff <= fo < foff + size:
                return addr + fo - foff
        return None

    def vm_to_file(va):
        for ci, (_, m, maps) in enumerate(caches):
            for addr, size, foff, _, _ in maps:
                if addr <= va < addr + size:
                    return ci, foff + va - addr
        return None, None

    slide = None
    for ci, (path, m, _) in enumerate(caches):
        pos = m.find(page)
        if pos >= 0:
            va = file_to_vm(ci, pos)
            slide = (rips[0] & ~0xfff) - va
            print('page found in %s at file 0x%x, cache vm 0x%x; slide 0x%x' % (os.path.basename(path), pos, va, slide))
            break
    if slide is None:
        sys.exit('page not found in the cache files')
    main_m = caches[0][1]
    # images: newer header fields imagesOffset/imagesCount at 0x1c0 (older: 0x18)
    ioff, icount = struct.unpack_from('<II', main_m, 0x1c0)
    if not icount:
        ioff, icount = struct.unpack_from('<II', main_m, 0x18)
    images = []
    for i in range(icount):
        addr, _, _, pathoff, _ = struct.unpack_from('<QQQII', main_m, ioff + 32 * i)
        images.append((addr, main_m[pathoff:main_m.find(b'\0', pathoff)].decode()))
    images.sort()

    def text_range(addr):
        ci, fo = vm_to_file(addr)
        m = caches[ci][1]
        n = struct.unpack_from('<I', m, fo + 16)[0]
        p = fo + 32
        segs, symtab = [], None
        for _ in range(n):
            c, sz = struct.unpack_from('<II', m, p)
            if c == LC_SEGMENT_64:
                name = m[p + 8:p + 24].rstrip(b'\0').decode()
                vm, vs = struct.unpack_from('<QQ', m, p + 24)
                segs.append((name, vm, vs))
            elif c == LC_SYMTAB:
                symtab = struct.unpack_from('<IIII', m, p + 8)
            p += sz
        return segs, symtab

    for rip in rips:
        va = rip - slide
        img = None
        for addr, path in images:
            if addr <= va:
                img = (addr, path)
            else:
                break
        if not img:
            print('%x: no image' % rip)
            continue
        segs, symtab = text_range(img[0])
        text = [s for s in segs if s[0] == '__TEXT']
        if not text or not (text[0][1] <= va < text[0][1] + text[0][2]):
            print('%x (cache 0x%x): not in __TEXT of %s' % (rip, va, img[1]))
            continue
        best = None
        if symtab:
            symoff, nsyms, stroff, _ = symtab
            le = [s for s in segs if s[0] == '__LINKEDIT']
            # symoff/stroff are file offsets in the cache file that holds __LINKEDIT
            lci, _ = vm_to_file(le[0][1]) if le else (0, 0)
            lm = caches[lci][1]
            for i in range(nsyms):
                strx, typ, sect, _, val = struct.unpack_from('<IBBhQ', lm, symoff + 16 * i)
                if sect and val <= va and (best is None or val > best[0]):
                    best = (val, lm[stroff + strx:lm.find(b'\0', stroff + strx)].decode(errors='replace'))
        print('%x (cache 0x%x): %s %s' % (rip, va, os.path.basename(img[1]),
                                          '%s+0x%x' % (best[1], va - best[0]) if best else '?'))


if __name__ == '__main__':
    main()
