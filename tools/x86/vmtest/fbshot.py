#!/usr/bin/env python3
"""fbshot.py [RAW] [OUT.png] [--size WxH]: the hosted XNU's framebuffer (xnu.ko fb_dump, 32 bpp BGRA rows; run-shell.sh FB=1
writes it to vmtest/fb.raw) as a PNG. Stdlib only. Prints how many distinct colours the frame has (1 = nothing drawn)."""
import struct
import sys
import zlib


def main():
    a = sys.argv[1:]
    w, h = 1280, 800
    if '--size' in a:
        i = a.index('--size')
        w, h = (int(x) for x in a[i + 1].lower().split('x'))
        del a[i:i + 2]
    src = a[0] if a else 'fb.raw'
    out = a[1] if len(a) > 1 else 'fb.png'
    raw = open(src, 'rb').read()
    if len(raw) < w * h * 4:
        sys.exit('%s: %d bytes, want %d for %dx%d' % (src, len(raw), w * h * 4, w, h))
    rows = bytearray()
    colours = set()
    for y in range(h):
        line = raw[y * w * 4:(y + 1) * w * 4]
        rgb = bytearray(w * 3)
        rgb[0::3] = line[2::4]
        rgb[1::3] = line[1::4]
        rgb[2::3] = line[0::4]
        if y % 16 == 0:
            colours.update(struct.unpack_from('<%dI' % (w // 16), line[::1][:w * 4:1], 0)[::1])
        rows += b'\0' + rgb

    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)

    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) + \
        chunk(b'IDAT', zlib.compress(bytes(rows), 6)) + chunk(b'IEND', b'')
    open(out, 'wb').write(png)
    print('%s: %dx%d, ~%d distinct colours (sampled)' % (out, w, h, len(colours)))


if __name__ == '__main__':
    main()
