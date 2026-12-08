#!/bin/sh
# xnulinux: started by launchd (com.xnulinux.console-shell) on /dev/console. Prints what is running, then hands the
# console to an interactive shell. launchd restarts this job when the shell exits.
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
