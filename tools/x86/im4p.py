#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Unwrap an IMG4 payload (IM4P): print its type and description, write the raw payload.

    im4p.py IN.im4p OUT

IM4P ::= SEQUENCE { "IM4P" IA5String, type IA5String, description IA5String, data OCTET STRING, [compression ...] }
Only uncompressed payloads are written (trust caches, "trcs", are stored raw). Stdlib only.
"""
import sys


def tlv(b, i):
    tag = b[i]
    i += 1
    n = b[i]
    i += 1
    if n & 0x80:
        k = n & 0x7f
        n = int.from_bytes(b[i:i + k], 'big')
        i += k
    return tag, i, n


def main():
    b = open(sys.argv[1], 'rb').read()
    tag, i, n = tlv(b, 0)
    assert tag == 0x30, 'not a DER SEQUENCE'
    end = i + n
    items = []
    while i < end:
        tag, j, n = tlv(b, i)
        items.append((tag, b[j:j + n]))
        i = j + n
    assert items[0] == (0x16, b'IM4P'), 'not an IM4P'
    typ, desc, data = items[1][1].decode(), items[2][1].decode(), items[3][1]
    if len(items) > 4:
        raise SystemExit('compressed payload (%d fields): not handled' % len(items))
    open(sys.argv[2], 'wb').write(data)
    print('%s: type %s, %r, %d bytes' % (sys.argv[1], typ, desc, len(data)))


main()
