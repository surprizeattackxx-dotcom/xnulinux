#!/bin/bash
# Boot the console-shell root (tools/x86/userland/mkroot-shell.sh) in the test VM and LEAVE IT RUNNING.
# Talk to it with:  python3 xnucons.py live          (interactive, Ctrl-] quits)
#                   python3 xnucons.py run 'uname -a' 'ls /'
# Stop it with:     kill $(cat qemu.pid)
# Env: CPUS=N (XNU CPUs, default 1), GUI=1 (VNC screen + keyboard/mouse: xnuview.py), FB=1 (display: frames to vmtest/fb.raw, fbshot.py -> PNG; FB_W/FB_H), KC_FILE (kernel collection, default ../tahoe/kc_real.kc), HOSTDISK=IMG boots the root from that image file (writable, persistent) instead of a RAM copy. XEXTRA (extra xnu.ko params, e.g. fpu_keep=0), NOISE=1 starts two FPU-busy Linux processes in the guest (for fputest). SHELL_ROOT (root image, default ../tahoe/ramdisk-shell.img; not RAMDISK, which older iteration shells export), RAM_MB (XNU memory, default 256), BOOTARGS (default "rd=md0 -v").
cd /home/deck/xnulinux-build || exit 1
[ -f "vmtest/${KC_FILE:-../tahoe/kc_real.kc}" ] || [ -f tahoe/kc_real.kc ] || { echo "no kernel collection"; exit 1; }
./sync.sh || exit 1
export PATH="/home/deck/xnulinux-build/tools/gcc-root/usr/bin:/home/deck/Documents/Default Project/toolchain/pahole/usr/bin:$PATH" LD_LIBRARY_PATH="/home/deck/Documents/Default Project/toolchain/pahole/usr/lib"
make -C kdir M=$PWD/modules/fki-ko modules 2>&1 | grep -E 'error|Error'
make -C kdir M=$PWD/modules/xnu-ko KBUILD_EXTRA_SYMBOLS=$PWD/modules/fki-ko/Module.symvers KAFLAGS=-DXNU_DEBUGCON modules 2>&1 | grep -E 'error|Error|undefined'
[ -f modules/xnu-ko/xnu.ko ] || { echo "MODULE BUILD FAILED"; exit 1; }
unset LD_LIBRARY_PATH
cd vmtest || exit 1
if [ -f qemu.pid ] && kill -0 "$(cat qemu.pid)" 2>/dev/null; then kill "$(cat qemu.pid)"; sleep 1; fi
if [ -n "$HOSTDISK" ]; then
	# root on a host file: a QEMU virtio disk (guest /dev/vda) that xnu.ko serves as XNU's md0, writable and persistent
	[ -f "$HOSTDISK" ] || { echo "no $HOSTDISK (tools/x86/userland: EXTRA_MB=2048 ./mkroot-shell.sh IMG)"; exit 1; }
	# a run stopped with the root mounted leaves it marked dirty, and XNU refuses a dirty non-journaled HFS+ root
	python3 -I "$(dirname "$0")/hfsclean.py" "$HOSTDISK" > /dev/null || exit 1
	export QEXTRA="-drive file=$(realpath "$HOSTDISK"),if=virtio,format=raw,cache=writeback"
	ROOTRD= ROOTP="hostdisk=/dev/vda hostdisk_rw=1"
	BOOTARGS=${BOOTARGS:-rd=md0 -v l64rootrw=1}	# root mounted read-write from the start
else
	ROOTRD=${SHELL_ROOT:-../tahoe/ramdisk-shell.img} ROOTP="ramdisk=ramdisk.img"
fi
if [ -n "$FB" ]; then
	# the framebuffer, copied every second by xnu.ko (fb_dump) to a raw virtio disk backed by vmtest/fb.raw: fbshot.py makes a PNG
	FBW=${FB_W:-1280} FBH=${FB_H:-800}
	truncate -s $((FBW * FBH * 4)) fb.raw
	QEXTRA="$QEXTRA -drive file=$PWD/fb.raw,if=virtio,format=raw,cache=writethrough"
	export QEXTRA
	FBDEV=/dev/vda; [ -n "$HOSTDISK" ] && FBDEV=/dev/vdb
	XEXTRA="${XEXTRA:+$XEXTRA }fb_width=$FBW fb_height=$FBH fb_dump=$FBDEV fb_dump_ms=1000"
fi
if [ -n "$GUI" ]; then
	# a screen and input: the framebuffer on QEMU's std VGA (xnu.ko fb_vga), shown over VNC at 127.0.0.1:5905 (xnuview.py);
	# the VNC client's keys and pointer reach QEMU's USB keyboard and tablet, guest init forwards them to xnu.ko's input_in,
	# and l64hid in the guest macOS turns them into HID events
	export QDISPLAY="-vnc 127.0.0.1:5"
	QEXTRA="$QEXTRA -device qemu-xhci,id=xhci -device usb-kbd,bus=xhci.0 -device usb-tablet,bus=xhci.0"
	export QEXTRA
	XEXTRA="${XEXTRA:+$XEXTRA }fb_width=${FB_W:-1280} fb_height=${FB_H:-800} fb_vga=1 input_in=/input_in"
fi
# TRUSTCACHE=FILE: a raw trust cache module XNU loads as its static trust cache (a full system: tools/x86/tcmerge.py of the OS
# and cryptex trust caches, or AMFI kills hardened processes on shared-cache pages it cannot vouch for)
if [ -n "$TRUSTCACHE" ]; then export TCFILE=$(realpath "$TRUSTCACHE"); XEXTRA="${XEXTRA:+$XEXTRA }trustcache=trustcache.bin"; else export TCFILE=; fi
# OSK=FILE: the 64-byte SMC OSK key (user-supplied, as QEMU applesmc osk=) for DSMOS; xnu.ko osk= -> the kernel's OSK-only AppleSMC.
# Copied into the guest initramfs only (vmtest/initrd.gz, never committed); its contents are never printed.
if [ -n "$OSK" ]; then export OSKFILE=$(realpath "$OSK"); XEXTRA="${XEXTRA:+$XEXTRA }osk=osk.bin"; else export OSKFILE=; fi
# CPUS=N: XNU on N CPUs (Linux CPUs 0..N-1); the guest gets one more for Linux's own work (the screen copy, input, console)
[ "${CPUS:-1}" -gt 1 ] && export QSMP=$((CPUS + 1))
KFILE=${KC_FILE:-../tahoe/kc_real.kc} KC=0 RAMDISK=$ROOTRD \
XPARAMS="mode=2 image=kernel.development $ROOTP ram_mb=${RAM_MB:-256} cpus=${CPUS:-1} kmax=0 idle_max=0 assert_fatal=1 monitor_cpu=-1 console_in=/console_in ${XEXTRA:+$XEXTRA }bootargs=\"${BOOTARGS:-rd=md0 -v}\"" \
	./build.sh > /dev/null || { echo "INITRAMFS BUILD FAILED"; exit 1; }
./run-pause.sh
echo "VM running, pid $(cat qemu.pid); console: python3 xnucons.py live | run CMD...; stop: kill \$(cat qemu.pid)"
