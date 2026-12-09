#!/bin/bash
# Run the hosted macOS recovery desktop on the REAL Linux kernel (no VM): fki.ko + xnu.ko, the screen and input through
# RAM files that tools/x86/xnu-desktop.py shows in a window.
#
#   sudo HOST_OK=1 ./host-desktop.sh            start (returns once XNU is running; XNU keeps Linux CPUs 0..CPUS-1)
#   python3 tools/x86/xnu-desktop.py           the window (as your user, after start)
#   sudo ./host-desktop.sh stop                 end the run and unload the modules
#
# RISK: this is the first run of this kernel on real hardware. A fault in the world switch can hard-reset the machine with
# no log. The kernel log is written line by line with fsync to host-run.log so it survives a reset. Same kernel image as
# the VM guest; tested there first (vmtest/soak.sh). Env: CPUS (default 2), RAM_MB (default 768; XNU's memory must be
# one contiguous block below 4 GiB: this board has 857 MiB there), B (build tree, default ~deck/xnulinux-build).
set -u
B=${B:-/home/deck/xnulinux-build}
LOG=$B/host-run.log
USR=${SUDO_USER:-deck}
FB=/dev/shm/xnu-fb.raw IN=/dev/shm/xnu-input CI=/dev/shm/xnu-console-in
W=${FB_W:-1280} H=${FB_H:-800}

[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
say() { echo "$*" | tee -a "$LOG"; sync -f "$LOG"; }

if [ "${1:-}" = stop ]; then
	if [ -e /sys/module/xnu/parameters/stop_run ]; then
		echo 1 > /sys/module/xnu/parameters/stop_run
		for _ in $(seq 1 50); do lsmod | grep -q '^xnu ' && pgrep -x insmod > /dev/null || break; sleep 0.2; done
	fi
	rmmod xnu 2>/dev/null; rmmod fki 2>/dev/null
	: > /sys/module/firmware_class/parameters/path
	[ -f "$B/host-logger.pid" ] && kill "$(cat "$B/host-logger.pid")" 2>/dev/null
	say "== stopped $(date)"
	exit 0
fi

if [ "${HOST_OK:-0}" != 1 ]; then
	echo "refusing without HOST_OK=1 (first real-hardware run; read the top of this script)"; exit 2
fi
K=$(uname -r)
for m in fki xnu; do
	v=$(modinfo -F vermagic "$B/modules/$m-ko/$m.ko" 2>/dev/null | cut -d' ' -f1)
	[ "$v" = "$K" ] || { echo "$m.ko is built for '$v', running '$K': rebuild the modules"; exit 1; }
done
lsmod | grep -qE '^(fki|xnu) ' && { echo "fki/xnu already loaded: sudo $0 stop"; exit 1; }
[ -f "$B/tahoe/kc_g83.kc" ] && [ -f "$B/tahoe/recovery-root.img" ] || { echo "missing tahoe/kc_g83.kc or recovery-root.img (build-g83.sh)"; exit 1; }

: > "$LOG"; chown "$USR:$USR" "$LOG"
say "== host desktop $(date) kernel $K cpus=${CPUS:-2} ram_mb=${RAM_MB:-768}"
dmesg -C
( dmesg -w --color=never | while IFS= read -r l; do echo "$l" >> "$LOG"; sync -f "$LOG"; done ) &
echo $! > "$B/host-logger.pid"
sleep 1

# a fresh root (a killed run leaves HFS+ dirty), the screen/input/console files, the kernel collection as firmware
sudo -u "$USR" cp --sparse=always "$B/tahoe/recovery-root.img" "$B/tahoe/recovery-host.img"
truncate -s $((W * H * 4)) "$FB"; : > "$IN"; : > "$CI"
chown "$USR:$USR" "$FB" "$IN" "$CI"; chmod 0644 "$FB"; chmod 0664 "$IN" "$CI"
mkdir -p "$B/firmware"; cp "$B/tahoe/kc_g83.kc" "$B/firmware/kernel.development"
printf '%s' "$B/firmware" > /sys/module/firmware_class/parameters/path
sync; echo 3 > /proc/sys/vm/drop_caches; say "caches dropped"

say "== insmod fki"
insmod "$B/modules/fki-ko/fki.ko" || { say "fki insmod failed"; exit 1; }
say "== insmod xnu (runs until: sudo $0 stop)"
insmod "$B/modules/xnu-ko/xnu.ko" mode=2 image=kernel.development \
	hostdisk="$B/tahoe/recovery-host.img" hostdisk_rw=1 ram_mb="${RAM_MB:-768}" cpus="${CPUS:-2}" \
	kmax=0 idle_max=0 assert_fatal=1 monitor_cpu=-1 \
	console_in="$CI" input_in="$IN" fb_width=$W fb_height=$H fb_dump="$FB" fb_dump_ms=33 \
	bootargs="rd=md0 -v l64rootrw=1" >> "$LOG" 2>&1 &
sleep 5
say "== XNU started (insmod pid $!). Window: python3 $(dirname "$(realpath "$0")")/xnu-desktop.py   Stop: sudo $0 stop"
