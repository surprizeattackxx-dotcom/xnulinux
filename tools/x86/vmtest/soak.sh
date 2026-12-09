#!/bin/bash
# Soak: N boots of the recovery desktop on CPUS XNU CPUs (default 2), each with load once the console shell answers.
# Usage: soak.sh [N] [SECS_PER_BOOT]. Every boot's serial log goes to soak-logs/<stamp>-<i>.log; a summary line per boot
# is appended to soak-logs/summary.txt. Load: two parallel `find /` walks, a 200 MB dd through the root disk, then the
# check that both CPUs are online and the desktop job ran. A boot that stalls (no desktop, no panic) gets every vCPU
# sampled with gdb (QEMU gdb stub, no breakpoints): soak-logs/<id>.stall, symbolized with /tmp/ksyms.txt. Kills only the QEMU it started (qemu.pid).
cd "$(dirname "$0")" || exit 1
N=${1:-10} SECS=${2:-150} CPUS=${CPUS:-2}
mkdir -p soak-logs
stamp=$(date +%m%d-%H%M)
for i in $(seq 1 "$N"); do
	kill "$(cat qemu.pid 2>/dev/null)" 2>/dev/null; sleep 1
	cp --sparse=always ../tahoe/recovery-root.img ../tahoe/recovery-test.img
	QGDB="-gdb tcp:127.0.0.1:12346" CPUS=$CPUS GUI=1 KC_FILE=../tahoe/kc_g83.kc RAM_MB=${RAM_MB:-1536} HOSTDISK=../tahoe/recovery-test.img ./run-shell.sh > /dev/null 2>&1
	t0=$(date +%s)
	load=skip
	# wait for the shell (or a panic), then load it
	for _ in $(seq 1 40); do
		grep -a -q 'XNU panic\|run ends' serial.log 2>/dev/null && break
		if grep -a -q 'console shell ready' serial.log 2>/dev/null; then
			load=$(timeout 120 python3 -I xnucons.py run --timeout 110 \
				'(find / -xdev > /dev/null 2>&1 &) ; (find /System -xdev > /dev/null 2>&1 &) ; dd if=/dev/zero of=/private/var/tmp/soak.bin bs=1m count=200 2>&1 | tail -1 ; rm -f /private/var/tmp/soak.bin ; sysctl -n hw.activecpu' 2>&1 | tr -d '\r' | tail -1)
			break
		fi
		sleep 3
	done
	left=$(( SECS - ($(date +%s) - t0) )); [ "$left" -gt 0 ] && sleep "$left"
	cp serial.log "soak-logs/$stamp-$i.log"
	if ! grep -a -q 'desktop started\|XNU panic' serial.log; then	# stalled: where is every vCPU (gdb, no breakpoints)
		timeout 60 gdb -q -batch -x sample-cpus.py 2>/dev/null | grep '^round' > "soak-logs/$stamp-$i.cpus"
		python3 -I symsamp.py "soak-logs/$stamp-$i.cpus" > "soak-logs/$stamp-$i.stall" 2>&1
	fi
	panic=$(tr -d '\r' < serial.log | grep -a -A1 'XNU panic' | tail -1 | cut -c14-140)
	crashes=$(grep -a -c 'crashed:' serial.log)
	desk=$(grep -a -c 'desktop started' serial.log)
	echo "$stamp-$i cpus=$CPUS desktop=$desk crashes=$crashes load=[$load] panic=[$panic]" | tee -a soak-logs/summary.txt
done
kill "$(cat qemu.pid 2>/dev/null)" 2>/dev/null
exit 0
