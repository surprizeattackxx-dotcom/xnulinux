#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Merge raw version-2 trust cache modules (im4p.py payloads) into one, for xnu.ko's single `trustcache=` module.

    tcmerge.py OUT IN [IN ...]

A full macOS boot loads several: the OS static trust cache (x86,StaticTrustCache) and the system cryptex's
(Cryptex1,SystemTrustCache, which vouches for the dyld shared cache). v2 module: u32 version = 2, uuid[16], u32 count,
then count 24-byte entries { cdhash[20], hash_type, flags, constraint_category, reserved } sorted by cdhash (the kernel
binary-searches them). The merged module takes the first input's UUID. Stdlib only.
"""
import struct
import sys


def main():
    out, ins = sys.argv[1], sys.argv[2:]
    entries = {}
    uuid = None
    for p in ins:
        b = open(p, 'rb').read()
        ver, u, n = struct.unpack_from('<I16sI', b, 0)
        if ver != 2 or len(b) != 24 + 24 * n:
            raise SystemExit('%s: not a v2 trust cache module (version %d, %d bytes, %d entries)' % (p, ver, len(b), n))
        uuid = uuid or u
        for i in range(n):
            e = b[24 + 24 * i:48 + 24 * i]
            entries.setdefault(e[:20], e)
        print('%s: %d entries' % (p, n))
    es = [entries[k] for k in sorted(entries)]
    with open(out, 'wb') as f:
        f.write(struct.pack('<I16sI', 2, uuid, len(es)))
        f.write(b''.join(es))
    print('%s: %d entries' % (out, len(es)))


main()
