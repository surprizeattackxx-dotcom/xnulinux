#!/bin/bash
# Build the "console shell" HFS+ root for the hosted XNU: Apple's x86_64 update ramdisk (launchd, dyld, libSystem) with
# its updater (ramrod) replaced by a launchd job that runs a shell on /dev/console, plus dash/toybox/l64tools from
# build-userland.sh.
#
# Usage: mkroot-shell.sh OUT_IMAGE
# Env:   W  build-userland.sh work dir (binaries in $W/out)   default ~/xnulinux-build/userland
#        R  extracted x86_64SURamDisk tree (never modified)     default ~/xnulinux-build/tahoe/su-tree
#        EXTRA_MB  free space to add, in MiB (for a host-disk root: hostdisk= in xnu.ko)  default 0
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT=${1:?usage: mkroot-shell.sh OUT_IMAGE}
W=${W:-$HOME/xnulinux-build/userland}
R=${R:-$HOME/xnulinux-build/tahoe/su-tree}
S=$W/root-shell

for f in dash toybox l64tools toybox.list; do [ -f "$W/out/$f" ] || { echo "missing $W/out/$f (run build-userland.sh)"; exit 1; }; done
rm -rf "$S"
cp -a "$R" "$S"

# shell and tools
install -m 0755 "$W/out/dash" "$S/bin/dash"
ln -sfn dash "$S/bin/sh"
install -m 0755 "$W/out/toybox" "$S/usr/bin/toybox"
install -m 0755 "$W/out/l64tools" "$S/usr/bin/l64tools"
ln -sfn ../usr/bin/l64tools "$S/bin/ps"
ln -sfn ../bin/l64tools "$S/usr/sbin/sysctl"
ln -sfn l64tools "$S/usr/bin/ctty"
ln -sfn l64tools "$S/usr/bin/fputest"
[ -e "$S/bin/sync" ] || ln -sfn ../usr/bin/l64tools "$S/bin/sync"
# toybox applets, at toybox's own paths, never over a tool the ramdisk already has (in any of the PATH directories)
n=0
while read -r p; do
	name=${p##*/}
	have=0
	for d in bin sbin usr/bin usr/sbin; do [ -e "$S/$d/$name" ] || [ -L "$S/$d/$name" ] && have=1; done
	[ $have = 1 ] && continue
	case $p in
	usr/bin/*) ln -s toybox "$S/$p" ;;
	bin/*|sbin/*) ln -s ../usr/bin/toybox "$S/$p" ;;
	esac
	n=$((n + 1))
done < "$W/out/toybox.list"

# launchd job: the console shell instead of the updater
rm -f "$S/System/Library/LaunchDaemons/com.apple.ramrod.plist"
cp -a "$HERE/overlay/." "$S/"
chmod 0644 "$S/System/Library/LaunchDaemons/com.xnulinux.console-shell.plist" "$S/private/etc/l64-shrc"
chmod 0755 "$S/private/etc/l64-console.sh"
mkdir -p "$S/private/var/root"
echo "root: $(find "$S" -type f | wc -l) files, $(find "$S" -type l | wc -l) links, $n toybox applets linked"

python3 -I "$HERE/../mkhfsplus.py" "$S" "$OUT" --name 'Macintosh HD' --extra-mb "${EXTRA_MB:-0}"
