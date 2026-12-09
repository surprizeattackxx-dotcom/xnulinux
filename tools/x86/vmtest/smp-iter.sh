#!/bin/bash
# smp-iter.sh [SECS]: apply + build everything (xnu, collections, root), boot the recovery GUI with CPUS (default 2),
# wait SECS (default 45) and print the CPU/boot markers or the first panic.
cd ~/xnulinux-build || exit 1
python3 apply-linux64-x86.py > /tmp/ap.log 2>&1 || { tail -3 /tmp/ap.log; echo "APPLY FAILED"; exit 1; }
if [ -z "$NOBUILD" ]; then
	./build-g83.sh > build-g83-last.log 2>&1
	grep -m5 ' error' build-g83-last.log
	grep -q 'BUILD-G83 OK' build-g83-last.log || { tail -3 build-g83-last.log; echo "BUILD FAILED"; exit 1; }
fi
cd vmtest || exit 1
[ -f qemu.pid ] && kill "$(cat qemu.pid)" 2>/dev/null; sleep 1
cp --sparse=always ../tahoe/recovery-root.img ../tahoe/recovery-test.img
CPUS=${CPUS:-2} GUI=1 KC_FILE=../tahoe/kc_g83.kc RAM_MB=${RAM_MB:-1536} HOSTDISK=../tahoe/recovery-test.img ./run-shell.sh 2>&1 | tail -1 | cut -c1-40
sleep "${1:-45}"
tr -d '\r' < serial.log | grep -a -i 'XNU CPUs\|cpu starts\|Started cpu\|Failed to start\|XNU panic\|Kernel trap\|shell ready\|l64-gui\|did not\|MACH Reboot' | grep -v 'AppleKeyStore\|Command line' | cut -c1-170 | head -30
n=$(grep -a -n 'XNU panic' serial.log | head -1 | cut -d: -f1)
if [ -n "$n" ]; then
	sed -n "$((n+1)),$((n+3))p" serial.log | tr -d '\r' | cut -c1-200
	~/xnulinux-build/userland/llvm/bin/llvm-nm -n ~/xnulinux-build/tahoe/kernel-g83.unstripped > /tmp/ksyms.txt
	for a in $(sed -n "$n,$((n+40))p" serial.log | grep -a -o 'trap at 0x[0-9a-f]*\|caller 0x[0-9a-f]*\|stk 0x[0-9a-f]*' | grep -o '0x[0-9a-f]*' | head -14); do
		u=$(printf '%x' $((a - 0x10000000)))
		awk -v A=$u '$1<=A && ($2=="T"||$2=="t") {s=$3} END{print A, s}' /tmp/ksyms.txt
	done
fi
