#!/bin/bash
set -e
cd /home/deck/xnulinux-build/vmtest
mkdir -p root/{proc,sys,dev,firmware,mods}
gcc -static -O2 -I/home/deck/xnulinux-build/api -o root/init init.c
cp ../modules/fki-ko/fki.ko ../modules/xnu-ko/xnu.ko root/mods/
cp ../xnu12377/BUILD/obj/${KOBJ:-DEVELOPMENT_X86_64/kernel.development} root/firmware/kernel.development
if [ -n "$KFILE" ]; then cp "$KFILE" root/firmware/kernel.development; fi
if [ "${KC:-0}" = 1 ]; then python3 '/home/deck/Documents/Default Project/xnulinux/tools/x86/mkfileset.py' root/firmware/kernel.development root/firmware/kernel.development.kc && mv root/firmware/kernel.development.kc root/firmware/kernel.development; fi
if [ -n "$RAMDISK" ]; then cp "$RAMDISK" root/firmware/ramdisk.img; else rm -f root/firmware/ramdisk.img; fi
if [ -n "$TCFILE" ]; then cp "$TCFILE" root/firmware/trustcache.bin; else rm -f root/firmware/trustcache.bin; fi
if [ -n "$OSKFILE" ]; then install -m 600 "$OSKFILE" root/firmware/osk.bin; else rm -f root/firmware/osk.bin; fi
if [ -n "$XPARAMS" ]; then printf '%s\n' "$XPARAMS" > root/params; else rm -f root/params; fi
if [ -n "$NOISE" ]; then touch root/noise; else rm -f root/noise; fi
(cd root && find . | cpio -o -H newc --quiet | gzip -1 > ../initrd.gz)
ls -l initrd.gz
