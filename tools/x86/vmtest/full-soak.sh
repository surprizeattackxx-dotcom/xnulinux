#!/bin/bash
# full-soak.sh N [CPUS]: boot the full macOS image N times (GUI=1, default CPUS=2) and per boot report: XNU panic, whether
# l64-gui finished, how many loginwindow restarts it took, whether the screen shows something (colour count of a VNC shot)
# and the pointer-to-screen latency (latprobe.py). Serial logs of panicking boots go to soak-logs/full-<i>.serial.
cd "$(dirname "$0")"
N=${1:-4}; C=${2:-2}
for ((i = 1; i <= N; i++)); do
	kill "$(cat qemu.pid 2>/dev/null)" 2>/dev/null; sleep 2
	QGDB="-gdb tcp:127.0.0.1:12346" CPUS=$C GUI=1 WAIT=1 ./full-apfs-boot.sh > /dev/null 2>&1
	res=timeout
	for ((t = 0; t < 360; t += 5)); do
		sleep 5
		log=$(tr -d '\r' < serial.log)
		if grep -a -q 'XNU panic' <<< "$log"; then res=PANIC; cp serial.log "soak-logs/full-$i.serial"; break; fi
		if grep -a -q 'desktop started' <<< "$log"; then res=up; break; fi
	done
	tries=$(tr -d '\r' < serial.log | grep -a -o 'restarted [0-9]* time' | awk '{print $2}')
	shot=- lat=-
	if [ $res = up ]; then
		sleep 15
		python3 -I xnuview.py shot /tmp/full-soak.png > /dev/null 2>&1
		shot=$(python3 -I -c "
import zlib, struct
d = open('/tmp/full-soak.png', 'rb').read(); i = d.index(b'IDAT'); n = struct.unpack('>I', d[i-4:i])[0]
print(len(set(zlib.decompress(d[i+4:i+4+n])[::997])))")
		lat=$(python3 -I latprobe.py 10 | tail -1)
		sleep 60
		tr -d '\r' < serial.log | grep -a -q 'XNU panic' && { res=up-then-PANIC; cp serial.log "soak-logs/full-$i.serial"; }
	fi
	echo "boot $i cpus $C: $res, loginwindow restarts ${tries:--}, screen colours $shot, latency: $lat"
done
kill "$(cat qemu.pid 2>/dev/null)" 2>/dev/null
