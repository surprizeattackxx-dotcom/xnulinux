#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check every page of dyld shared cache files against their own embedded code signatures.

    dsccheck.py CACHE_FILE [CACHE_FILE ...]

A cache file's header has codeSignatureOffset (u64 at 0x28) and codeSignatureSize (0x30): an embedded-signature superblob
(magic 0xfade0cc0, big endian) with one or more code directories (0xfade0c02), each hashing the file in pages
(hashOffset, nCodeSlots, hashSize, hashType, pageSize = 2**log2, codeLimit). The kernel validates mapped pages the same way;
a mismatch here means the file itself is damaged (e.g. by a copy step). Prints per file: pages checked, bad pages. Stdlib only.
"""
import hashlib
import struct
import sys

HT = {1: 'sha1', 2: 'sha256', 3: 'sha256', 4: 'sha384'}


def check(path):
    f = open(path, 'rb')
    h = f.read(0x100)
    if not h.startswith(b'dyld_v1'):
        return '%s: not a dyld cache' % path
    cso, css = struct.unpack_from('<QQ', h, 0x28)
    f.seek(cso)
    sb = f.read(css)
    magic, length, count = struct.unpack_from('>III', sb, 0)
    assert magic == 0xfade0cc0, hex(magic)
    out = []
    for i in range(count):
        typ, off = struct.unpack_from('>II', sb, 12 + 8 * i)
        m, = struct.unpack_from('>I', sb, off)
        if m != 0xfade0c02:
            continue
        cd = sb[off:]
        (ver, flags, hash_off, ident_off, n_special, n_code, code_limit, hash_size, hash_type, platform,
         page_log) = struct.unpack_from('>IIIIIIIBBBB', cd, 8)
        if ver >= 0x20300 and code_limit == 0:
            code_limit, = struct.unpack_from('>Q', cd, 0x38)
        algo = HT.get(hash_type)
        page = 1 << page_log
        bad = []
        f.seek(0)
        for s in range(n_code):
            data = f.read(min(page, code_limit - s * page))
            want = cd[hash_off + s * hash_size:hash_off + (s + 1) * hash_size]
            if hashlib.new(algo, data).digest()[:hash_size] != want:
                bad.append(s)
        out.append('%s: cd type %#x %s page %d: %d pages, %d bad%s' % (
            path.rsplit('/', 1)[-1], typ, algo, page, n_code, len(bad),
            (' first at offsets ' + ', '.join(hex(b * page) for b in bad[:8])) if bad else ''))
    return '\n'.join(out)


for p in sys.argv[1:]:
    print(check(p), flush=True)
