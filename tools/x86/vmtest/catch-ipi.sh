#!/bin/bash
# catch-ipi.sh [N]: boot the full image on 2 CPUs (gdb stub on) up to N times until an "IPI timeout" panic, then snapshot
# every vCPU with stall-watch.sh (symbolized frames in soak-logs/ipi-catch.sym, serial log in soak-logs/ipi-catch.serial).
cd "$(dirname "$0")"
N=${1:-6}
for ((i = 1; i <= N; i++)); do
	kill "$(cat qemu.pid 2>/dev/null)" 2>/dev/null; sleep 2
	QGDB="-gdb tcp:127.0.0.1:12346" CPUS=2 GUI=${GUI-1} WAIT=1 ./full-apfs-boot.sh > /dev/null 2>&1
	# keep the pointer moving (VNC, as a user would): the panics showed up after pointer input
	( sleep 60; while kill -0 "$(cat qemu.pid)" 2>/dev/null; do python3 -I latprobe.py 40 > /dev/null 2>&1 || sleep 2; done ) &
	mover=$!
	for ((t = 0; t < 420; t += 2)); do
		sleep 2
		tr -d '\r' < serial.log | grep -a -q 'XNU panic' && break
	done
	kill $mover 2>/dev/null; pkill -f latprobe.py 2>/dev/null
	if tr -d '\r' < serial.log | grep -a -q 'IPI timeout'; then
		MAXWAIT=1 ROUNDS=5 bash stall-watch.sh ipi-catch > soak-logs/ipi-catch.sym 2>&1
		cp serial.log soak-logs/ipi-catch.serial
		echo "boot $i: IPI timeout caught"
		exit 0
	fi
	echo "boot $i: $(tr -d '\r' < serial.log | grep -a -A1 'XNU panic:' | tail -1 | cut -c1-100 || echo no panic)"
done
exit 1
