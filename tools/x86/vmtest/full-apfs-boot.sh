#!/bin/bash
# Boot the full macOS 25G83 system from its APFS image (tahoe/full-apfs.img) on the hosted XNU.
#
# The image is a single APFS volume ("Macintosh HD") built inside the hosted recovery (hdiutil sparse image + newfs_apfs +
# ditto of userland/root-full), converted to raw with hfsget.py --sparse-to-raw. A BSD md device is not an IOKit disk, so
# rooting APFS straight from md0 fails in mount-phase-1 (apfs_boot_util finds no volume group). Instead the image sits as
# full.img on a small HFS+ "outer" disk (md0, mounted writable via l64rootrw=1), and XNU's imageboot (rp0=file:///full.img)
# attaches it through IOHDIXController as a real IOKit disk and roots from it.
#
#   SYNC_KC=1 (default) first puts the current tahoe/sysfullkc_g83.kc (retargeted to the current kernel by build-g83.sh)
#             into the image, and rebuilds outer.img if anything changed.
#   WAIT=N    seconds to let it boot before the summary (default 240).
#   OSK=FILE  the 64-byte SMC OSK key for DSMOS (Apple-protected loginwindow); see run-shell.sh. Default ~/.config/xnulinux/osk.bin
#             when that file exists.
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
T=$HERE/../tahoe
X="${X:-/home/deck/Documents/Default Project/xnulinux/tools/x86}"
A=${APFS_TOOL:-$HOME/xnulinux-build/tools/libdmg-apfs/build/apfs-tool}
KCP=/System/Library/KernelCollections/SystemKernelExtensions.kc
UUID=${BOOT_UUID:-978F6B34-8055-45F7-925E-00F12B771722}   # the image's volume UUID (apfs-tool IMG volumes)

if [ "${SYNC_KC:-1}" = 1 ]; then
	cur=$(mktemp -p "${TMPDIR:-/tmp}")
	"$A" "$T/full-apfs.img" extract "$KCP" "$cur" >/dev/null
	if ! cmp -s "$cur" "$T/sysfullkc_g83.kc"; then
		echo "full-apfs-boot: System KC out of date in the image; replacing"
		"$A" "$T/full-apfs.img" rm "$KCP" >/dev/null
		"$A" "$T/full-apfs.img" add -m 644 "$T/sysfullkc_g83.kc" "$KCP" >/dev/null
		rm -f "$T/outer.img"
	fi
	rm -f "$cur"
fi
if [ ! -f "$T/outer.img" ] || [ "$T/full-apfs.img" -nt "$T/outer.img" ]; then
	mkdir -p "$T/outer-root"
	ln -f "$T/full-apfs.img" "$T/outer-root/full.img"
	rm -f "$T/outer.img"
	python3 -I "$X/mkhfsplus.py" "$T/outer-root" "$T/outer.img" --name Outer --extra-mb 512 --no-check | grep 'image:'
fi

cd "$HERE"
[ -z "$OSK" ] && [ -f "$HOME/.config/xnulinux/osk.bin" ] && export OSK="$HOME/.config/xnulinux/osk.bin"
kill "$(cat qemu.pid 2>/dev/null)" 2>/dev/null || true
XEXTRA="boot_uuid=$UUID${FXEXTRA:+ $FXEXTRA}" BOOTARGS="rootdev=md0 rp0=file:///full.img -v l64rootrw=1${XNUARGS:+ $XNUARGS}" TRUSTCACHE=../tahoe/tc-full.bin \
	QMEM=2815M CPUS=${CPUS:-2} GUI=${GUI:-} KC_FILE=../tahoe/kc_g83.kc RAM_MB=2304 HOSTDISK=../tahoe/outer.img ./run-shell.sh | tail -1
sleep "${WAIT:-240}"
log() { tr -d '\r' < serial.log; }
echo "--- markers"
log | grep -a -i -E 'XNU panic|write locked|can.t mount root|=== xnulinux|Kernel trap|l64-gui|desktop started' | cut -c14-200 | head -10
echo "--- panic"
log | grep -a -v 'l64 user' | grep -a -A2 'XNU panic' | cut -c14-220 | head -4
echo "--- boot tasks (last)"
log | grep -a 'Subsystem: launchd' | sed 's/.*\[Event: //' | grep -v Skipping | cut -c1-140 | tail -6
echo "--- crashes"
log | grep -a -o 'darwin console: [^:]*: exited due to [A-Z]*' | sort | uniq -c | sort -rn | head -10
echo "--- lines: $(log | wc -l)"
