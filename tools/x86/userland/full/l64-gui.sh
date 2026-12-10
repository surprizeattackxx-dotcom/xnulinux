#!/bin/sh
# xnulinux: bring up the full macOS desktop on the hosted XNU (launchd job com.xnulinux.gui, once per boot).
#  1. Load the System kernel collection (IONDRVSupport: the boot framebuffer driver); kernelmanagerd does not do it here yet.
#  2. WindowServer started before there was a display: restart it (launchd starts it again) once the framebuffer is up.
#  3. loginwindow (Apple's job) then shows Setup Assistant or the login screen; report which GUI processes came up.
log() { echo "l64-gui: $*" > /dev/console; }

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
old=$(pgrep -x WindowServer)
killall WindowServer 2>/dev/null
# loginwindow already attached to the display-less WindowServer and does not reconnect to the new one (screen stays black,
# loginwindow idle). Restarting it once the new WindowServer is up is not enough either: the first new loginwindow also stays
# black (seen at 4 s and at 45 s after WindowServer), the second one draws Setup Assistant / the login screen. So restart twice.
i=0
while [ $i -lt 30 ]; do
	sleep 1
	i=$((i + 1))
	new=$(pgrep -x WindowServer)
	[ -n "$new" ] && [ "$new" != "$old" ] && break
done
sleep 5
killall loginwindow 2>/dev/null
sleep 30
killall loginwindow 2>/dev/null
log "desktop started (WindowServer and loginwindow restarted)"
i=0
while [ $i -lt 40 ]; do
	sleep 15
	i=$((i + 1))
	log "gui: $(ps -A -o comm= 2>/dev/null | grep -E 'WindowServer|loginwindow|Setup Assistant|Finder|Dock$|SystemUIServer' | sed 's|.*/||' | sort -u | tr '\n' ' ')"
done
