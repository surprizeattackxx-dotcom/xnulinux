#!/bin/sh
# xnulinux: launchd boot task wrapper (installed as /usr/libexec/MobileAssetEarlyBootTask; Apple's binary moved to *.apple).
# The boot task is Async + AllowCrash in launchd's embedded boot plist, so launchd starts it early and does not wait for it.
# A full system's launchd only starts RunAtLoad jobs (our console shell among them) once its boot tasks are done; while
# something blocks them, this still puts a shell on the console.
L64_EARLY=1 /bin/sh /etc/l64-console.sh < /dev/console > /dev/console 2>&1 &
exec /usr/libexec/MobileAssetEarlyBootTask.apple "$@"
