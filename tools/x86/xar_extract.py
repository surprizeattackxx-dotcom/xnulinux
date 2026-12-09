#!/usr/bin/env python3
# xar_extract.py PKG [NAME OUT]: list a xar archive's files, or copy one uncompressed member (octet-stream) to OUT,
# checking its extracted-checksum (sha1/sha256) from the TOC.
import hashlib, struct, sys, zlib
import xml.etree.ElementTree as ET

f = open(sys.argv[1], 'rb')
magic, hsize, ver, tc, tu, ck = struct.unpack('>4sHHQQI', f.read(28))
assert magic == b'xar!'
f.seek(hsize)
toc = ET.fromstring(zlib.decompress(f.read(tc)))
heap = hsize + tc
files = {}
for fe in toc.iter('file'):
    n = fe.findtext('name')
    d = fe.find('data')
    if d is not None:
        files[n] = (int(d.findtext('offset')), int(d.findtext('length')), d.find('encoding').get('style'),
                    d.find('extracted-checksum').get('style'), d.findtext('extracted-checksum'))
if len(sys.argv) < 4:
    for n, v in files.items():
        print(n, v[1], v[2], v[3])
    sys.exit(0)
off, ln, enc, cks, ckv = files[sys.argv[2]]
assert enc == 'application/octet-stream', enc
h = hashlib.new(cks)
f.seek(heap + off)
left = ln
with open(sys.argv[3], 'wb') as o:
    while left:
        b = f.read(min(left, 64 << 20))
        h.update(b)
        o.write(b)
        left -= len(b)
print('wrote', sys.argv[3], ln, cks, 'OK' if h.hexdigest() == ckv.strip() else 'MISMATCH %s != %s' % (h.hexdigest(), ckv))
