#!/usr/bin/env python3
# hfsclean.py IMAGE: mark a (non-journaled) HFS+ image cleanly unmounted, after a VM was stopped with the volume mounted
# read-write (sync first in the guest). Without it XNU refuses the root: "cannot mount dirty non-journaled volumes".
# Sets kHFSVolumeUnmountedBit (0x100), clears kHFSBootVolumeInconsistentBit (0x800) in both volume headers.
import os, struct, sys

p = sys.argv[1]
sz = os.path.getsize(p)
with open(p, 'r+b') as f:
    f.seek(1024)
    if f.read(2) not in (b'H+', b'HX'):
        print('%s: not HFS+, nothing to clean' % p)
        sys.exit(0)
    for off in (1024, sz - 1024):
        f.seek(off)
        h = f.read(8)
        if h[:2] not in (b'H+', b'HX'):
            sys.exit('%s: no HFS+ volume header at %#x' % (p, off))
        a, = struct.unpack('>I', h[4:8])
        n = (a | 0x100) & ~0x800
        f.seek(off + 4)
        f.write(struct.pack('>I', n))
        print('%#x attributes %#x -> %#x' % (off, a, n))
