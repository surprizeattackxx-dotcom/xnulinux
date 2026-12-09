#!/bin/bash
# fputest soak with Linux FPU noise: N runs of S seconds on a fresh VM, for one xnu.ko setting.
# Usage: fpu-soak.sh LABEL N S [xnu.ko params...]     (e.g. fpu-soak.sh fixed 8 30, fpu-soak.sh control 3 30 fpu_keep=0)
cd /home/deck/xnulinux-build/vmtest || exit 1
label=$1 n=$2 secs=$3
shift 3
[ -f qemu.pid ] && kill "$(cat qemu.pid)" 2>/dev/null
sleep 1
XEXTRA="$*" NOISE=1 ./run-shell.sh > run-shell.out 2>&1 || { echo "$label: VM start failed"; exit 1; }
cmds=()
for i in $(seq 1 "$n"); do cmds+=("fputest $secs"); done
timeout $(( n * (secs + 15) + 300 )) python3 -I xnucons.py run --timeout 300 "${cmds[@]}" 2>&1 | grep -v '^xnu#' |
	sed "s/^/[$label] /"
echo "[$label] oops/panic lines: $(grep -a -c 'Oops\|Kernel panic\|XNU panic' serial.log)"
kill "$(cat qemu.pid)" 2>/dev/null
