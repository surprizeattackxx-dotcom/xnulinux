#!/bin/sh
# xnulinux: started by launchd (com.xnulinux.console-shell) on /dev/console. Prints what is running, then hands the
# console to an interactive shell. launchd restarts this job when the shell exits.
# one shell per console: two readers split the input between them. The full system's early shell (L64_EARLY=1, from the
# MobileAssetEarlyBootTask wrapper) records this boot; launchd's job then leaves the console to it.
M=/private/var/db/l64-console.boot
B=$(sysctl -n kern.boottime 2>/dev/null)
if [ -n "$L64_EARLY" ]; then
	echo "$B" > $M 2>/dev/null
elif [ -f $M ] && [ "$(cat $M)" = "$B" ]; then
	exec sleep 2147483647
fi
sysctl -w vm.shared_region_trace_level=0 >/dev/null 2>&1	# no shared cache here: every exec would log a check_np failure
mount -uw / >/dev/null 2>&1				# the RAM disk root is mounted read-only; writes stay in RAM
echo
echo "=== xnulinux: macOS userspace on a hosted XNU ==="
uname -a
sysctl kern.ostype kern.osrelease kern.version hw.model hw.ncpu hw.memsize kern.boottime
echo "--- mounts"
mount
echo "--- processes"
ps
echo "--- /"
ls -l /
echo "=== console shell ready (dash). 'exit' restarts it. ==="
# the console becomes the shell session's controlling tty: job control and ^C work
exec /usr/bin/ctty /bin/sh -i
