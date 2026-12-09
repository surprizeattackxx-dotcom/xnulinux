#!/bin/bash
# The hosted macOS (Apple's 26.6.2 recovery system on xnulinux) in a window: boots the test VM with GUI=1 and opens
# xnuview.py on its VNC screen. The desktop comes up ~2.5 min after boot (the System kernel collection loads slowly).
#   run-gui.sh            start from a fresh copy of ../tahoe/recovery-root.img
#   KEEP=1 run-gui.sh     reuse ../tahoe/recovery-test.img (only after a clean shutdown: a killed VM leaves it dirty, unmountable)
# Stop: kill $(cat qemu.pid)
cd "$(dirname "$0")" || exit 1
IMG=../tahoe/recovery-test.img
if [ -z "$KEEP" ] || [ ! -f "$IMG" ]; then cp --sparse=always ../tahoe/recovery-root.img "$IMG" || exit 1; fi
GUI=1 KC_FILE=../tahoe/kc_g83.kc RAM_MB=${RAM_MB:-1536} HOSTDISK=$IMG ./run-shell.sh || exit 1
for i in $(seq 50); do (exec 3<>/dev/tcp/127.0.0.1/5905) 2>/dev/null && break; sleep 0.2; done
setsid python3 -I "$PWD/xnuview.py" > xnuview.log 2>&1 < /dev/null &
echo "viewer open (the desktop appears in ~2.5 min); console shell: python3 xnucons.py live"
