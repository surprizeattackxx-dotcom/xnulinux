#!/bin/bash
# Boot the console-shell root (tools/x86/userland/mkroot-shell.sh) in the test VM and LEAVE IT RUNNING.
# Talk to it with:  python3 xnucons.py live          (interactive, Ctrl-] quits)
#                   python3 xnucons.py run 'uname -a' 'ls /'
# Stop it with:     kill $(cat qemu.pid)
# Env: XEXTRA (extra xnu.ko params, e.g. fpu_keep=0), NOISE=1 starts two FPU-busy Linux processes in the guest (for fputest). SHELL_ROOT (root image, default ../tahoe/ramdisk-shell.img; not RAMDISK, which older iteration shells export), RAM_MB (XNU memory, default 256), BOOTARGS (default "rd=md0 -v").
cd /home/deck/xnulinux-build || exit 1
[ -f tahoe/kc_real.kc ] || { echo "no tahoe/kc_real.kc: run kc-iter.sh once"; exit 1; }
./sync.sh || exit 1
export PATH="/home/deck/Documents/Default Project/toolchain/pahole/usr/bin:$PATH" LD_LIBRARY_PATH="/home/deck/Documents/Default Project/toolchain/pahole/usr/lib"
make -C kdir M=$PWD/modules/fki-ko modules 2>&1 | grep -E 'error|Error'
make -C kdir M=$PWD/modules/xnu-ko KBUILD_EXTRA_SYMBOLS=$PWD/modules/fki-ko/Module.symvers KAFLAGS=-DXNU_DEBUGCON modules 2>&1 | grep -E 'error|Error|undefined'
[ -f modules/xnu-ko/xnu.ko ] || { echo "MODULE BUILD FAILED"; exit 1; }
unset LD_LIBRARY_PATH
cd vmtest || exit 1
if [ -f qemu.pid ] && kill -0 "$(cat qemu.pid)" 2>/dev/null; then kill "$(cat qemu.pid)"; sleep 1; fi
KFILE=../tahoe/kc_real.kc KC=0 RAMDISK=${SHELL_ROOT:-../tahoe/ramdisk-shell.img} \
XPARAMS="mode=2 image=kernel.development ramdisk=ramdisk.img ram_mb=${RAM_MB:-256} cpus=1 kmax=0 idle_max=0 assert_fatal=1 monitor_cpu=-1 console_in=/console_in ${XEXTRA:+$XEXTRA }bootargs=\"${BOOTARGS:-rd=md0 -v}\"" \
	./build.sh > /dev/null || { echo "INITRAMFS BUILD FAILED"; exit 1; }
./run-pause.sh
echo "VM running, pid $(cat qemu.pid); console: python3 xnucons.py live | run CMD...; stop: kill \$(cat qemu.pid)"
