#!/bin/sh
# xnulinux: bring up the recovery desktop on the hosted XNU (launchd job com.xnulinux.gui, once per boot).
#  1. recoveryosd restarts the machine soon after it starts here (its pmset call fails, then it runs /sbin/reboot); the
#     image marks it Disabled, this stops it in case it was loaded anyway.
#  2. Load the System kernel collection (IONDRVSupport: the boot framebuffer driver); kernelmanagerd does not do it on its
#     own here yet.
#  3. WindowServer started before there was a display: restart it (launchd starts it again) once the framebuffer is up.
#  4. Start the recovery apps (Recovery Springboard: the "macOS Recovery" picker) and a Terminal.
log() { echo "l64-gui: $*" > /dev/console; }

launchctl bootout system/com.apple.recoveryosd 2>/dev/null && log "recoveryosd stopped (it would restart the machine)"

i=0
until ioreg -c IONDRVFramebuffer 2>/dev/null | grep -q IONDRVFramebuffer; do
	if [ $((i % 20)) = 0 ]; then
		log "loading the System kernel collection (IONDRVSupport)"
		kmutil load -b com.apple.iokit.IONDRVSupport > /dev/null 2>&1
	fi
	i=$((i + 1))
	[ $i -ge 180 ] && { log "no framebuffer driver after 180 s, giving up"; exit 1; }
	sleep 1
done
log "framebuffer driver up after ${i} s; restarting WindowServer"
killall WindowServer 2>/dev/null
i=0
until pgrep -x WindowServer > /dev/null 2>&1 || ps -A | grep -q '[W]indowServer'; do
	i=$((i + 1)); [ $i -ge 30 ] && break; sleep 1
done
sleep 6
log "starting Recovery Springboard and Terminal"
"/System/Installation/CDIS/Recovery Springboard.app/Contents/MacOS/Recovery Springboard" > /var/log/l64-springboard.log 2>&1 &
sleep 3
/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal > /var/log/l64-terminal.log 2>&1 &
log "desktop started"
wait
