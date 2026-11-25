#!/usr/bin/env python3
"""udif2raw.py - stdlib-only UDIF (.dmg) -> raw disk image converter.

usage: udif2raw.py IN.dmg OUT.raw [--list] [--max-bytes N] [--part N]

Reads the 512-byte 'koly' trailer, the XML plist's resource-fork 'blkx' table (each a 'mish' block map)
and writes every partition's sectors at its sector offset into OUT (sparse; unmapped runs stay holes).
Run types: 0 zero, 1 raw, 2 ignore(zero), 0x80000004 ADC (unsupported), 0x80000005 zlib, 0x80000006 bzip2,
0x80000007 lzfse (needs the optional 'liblzfse' python module or the 'lzfse' CLI, else error),
0x80000008 lzma, 0x7ffffffe comment, 0xffffffff end.
With --part N only partition N (index in the blkx list) is written, starting at output offset 0.
--max-bytes stops after N output bytes (for tests). --list only prints the table.
Input is untrusted: all sizes are bounds-checked; output size is capped by the plist-declared sector counts.
"""
import bz2, lzma, plistlib, struct, subprocess, sys, zlib

SECT = 512


def lzfse_decode(buf, outlen):
    try:
        import liblzfse  # optional
        return liblzfse.decompress(buf)
    except ImportError:
        pass
    p = subprocess.run(['lzfse', '-decode'], input=buf, capture_output=True)
    if p.returncode:
        raise SystemExit('lzfse run found but no decoder available (install liblzfse or lzfse CLI)')
    return p.stdout


def read_koly(f, size):
    f.seek(size - 512)
    t = f.read(512)
    if t[:4] != b'koly':
        raise SystemExit('no koly trailer (not UDIF; maybe a raw APFS/HFS image already)')
    (ver, hlen, flags, runoff, dataoff, datalen, rsrcoff, rsrclen, segno, segcnt) = struct.unpack('>IIIQQQQQII', t[4:64])
    xmloff, xmllen = struct.unpack('>QQ', t[216:232])
    sectors = struct.unpack('>Q', t[492:500])[0]
    return dict(dataoff=dataoff, datalen=datalen, xmloff=xmloff, xmllen=xmllen, sectors=sectors, rsrcoff=rsrcoff, rsrclen=rsrclen)


def blkx_tables(f, k, size):
    if k['xmllen'] == 0 or k['xmloff'] + k['xmllen'] > size:
        raise SystemExit('bad XML plist range in koly')
    f.seek(k['xmloff'])
    pl = plistlib.loads(f.read(k['xmllen']))
    out = []
    for ent in pl['resource-fork']['blkx']:
        d = ent['Data']
        if d[:4] != b'mish':
            raise SystemExit('bad mish signature')
        ver, first, count, dataoff = struct.unpack('>IQQQ', d[4:32])
        nruns = struct.unpack('>I', d[200:204])[0]
        runs = []
        for i in range(nruns):
            r = d[204 + 40 * i: 244 + 40 * i]
            if len(r) < 40:
                raise SystemExit('truncated run table')
            typ, _c, sec, nsec, coff, clen = struct.unpack('>IIQQQQ', r)
            runs.append((typ, sec, nsec, coff, clen))
        out.append(dict(name=ent.get('Name', ''), first=first, count=count, dataoff=dataoff, runs=runs))
    return out


def main():
    a = sys.argv[1:]
    if len(a) < 2:
        raise SystemExit(__doc__)
    src, dst = a[0], a[1]
    listonly = '--list' in a
    maxb = int(a[a.index('--max-bytes') + 1]) if '--max-bytes' in a else None
    part = int(a[a.index('--part') + 1]) if '--part' in a else None
    with open(src, 'rb') as f:
        f.seek(0, 2)
        size = f.tell()
        k = read_koly(f, size)
        tabs = blkx_tables(f, k, size)
        print('koly: data %d+%d, sectors %d (%d bytes), %d blkx tables' % (k['dataoff'], k['datalen'], k['sectors'], k['sectors'] * SECT, len(tabs)))
        for i, t in enumerate(tabs):
            kinds = {}
            for r in t['runs']:
                kinds[hex(r[0])] = kinds.get(hex(r[0]), 0) + 1
            print('  [%d] %-50s first=%d count=%d runs=%d %s' % (i, t['name'][:50], t['first'], t['count'], len(t['runs']), kinds))
        if listonly:
            return
        written = 0
        with open(dst, 'wb') as o:
            for i, t in enumerate(tabs):
                if part is not None and i != part:
                    continue
                base = 0 if part is not None else t['first'] * SECT
                for typ, sec, nsec, coff, clen in t['runs']:
                    if typ in (0x7ffffffe, 0xffffffff):
                        continue
                    if sec + nsec > t['count']:
                        raise SystemExit('run beyond partition sector count')
                    outlen = nsec * SECT
                    pos = base + sec * SECT
                    if typ in (0, 2):
                        end = pos + outlen
                        if end > o.seek(0, 2):
                            o.truncate(end)  # hole
                        continue
                    off = k['dataoff'] + t['dataoff'] + coff
                    if off + clen > size:
                        raise SystemExit('run data outside file')
                    f.seek(off)
                    raw = f.read(clen)
                    if typ == 1:
                        data = raw
                    elif typ == 0x80000005:
                        data = zlib.decompress(raw)
                    elif typ == 0x80000006:
                        data = bz2.decompress(raw)
                    elif typ == 0x80000008:
                        data = lzma.decompress(raw)
                    elif typ == 0x80000007:
                        data = lzfse_decode(raw, outlen)
                    else:
                        raise SystemExit('unsupported run type 0x%x' % typ)
                    if len(data) != outlen:
                        raise SystemExit('run size mismatch: got %d want %d (type 0x%x)' % (len(data), outlen, typ))
                    o.seek(pos)
                    o.write(data)
                    written += outlen
                    if maxb is not None and written >= maxb:
                        print('stopped at --max-bytes')
                        print('wrote', written)
                        return
        print('done; data bytes written', written)


if __name__ == '__main__':
    main()
