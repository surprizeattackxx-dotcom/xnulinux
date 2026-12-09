#!/bin/bash
# Build an HFS+ root for the hosted XNU from a full macOS install's files (not the recovery): the installer's payloadv2 chunks
# unpacked with `tools/x86/yaa.py tree` (Finder, Dock, loginwindow, the apps), plus the system cryptex (the dyld shared cache:
# payloadv2/image_patches/cryptex-system-x86_64 rebuilt with userland/ripatch inside the hosted system, mounted there with
# hdiutil and copied out with `ditto --nohfsCompression`), the full System kernel collection retargeted at our boot collection
# (tools/x86/kcpageable.py), and the console shell / HID / GUI jobs.
#
# Usage: mkroot-full.sh OUT_IMAGE
# Env:   SYS      unpacked payload tree                                  default ~/xnulinux-build/tahoe/system-25G83
#        CRYPTEX  the system cryptex's contents (holds System/Library/dyld) default ~/xnulinux-build/tahoe/cryptex-os
#        SYSKC    retargeted SystemKernelExtensions.kc                    default ~/xnulinux-build/tahoe/sysfullkc_g83.kc
#        W        build-userland.sh work dir (binaries in $W/out)        default ~/xnulinux-build/userland
#        OWNERS   `tools/x86/yaa.py owners` of the payload (non-root owners) default ~/xnulinux-build/tahoe/system-25G83.owners
#        EXTRA_MB free space to add, in MiB                               default 4096
#
# A Mac's root is a sealed System volume plus a writable Data volume joined by firmlinks (usr/share/firmlinks). Here root is one
# writable HFS+ volume: System/Volumes/Data is filled from Apple's own template and every firmlink becomes a symlink into it.
# The tree is a hard-link copy of SYS (cp -al): anything changed is unlinked first, so SYS itself stays pristine.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT=${1:?usage: mkroot-full.sh OUT_IMAGE}
SYS=${SYS:-$HOME/xnulinux-build/tahoe/system-25G83}
CRYPTEX=${CRYPTEX:-$HOME/xnulinux-build/tahoe/cryptex-os}
SYSKC=${SYSKC:-$HOME/xnulinux-build/tahoe/sysfullkc_g83.kc}
W=${W:-$HOME/xnulinux-build/userland}
OWNERS=${OWNERS:-$HOME/xnulinux-build/tahoe/system-25G83.owners}
S=$W/root-full

[ -x "$SYS/sbin/launchd" ] || { echo "no unpacked system at $SYS"; exit 1; }
[ -e "$CRYPTEX/System/Library/dyld" ] || { echo "no system cryptex contents at $CRYPTEX"; exit 1; }
[ -f "$SYSKC" ] || { echo "no $SYSKC (tools/x86/kcpageable.py)"; exit 1; }
for f in dash toybox l64tools l64hid ripatch toybox.list; do [ -f "$W/out/$f" ] || { echo "missing $W/out/$f (run build-userland.sh)"; exit 1; }; done
# keep one previous tree (hard links: cheap)
[ -e "$S" ] && { rm -rf "$S.prev"; mv "$S" "$S.prev"; }
mkdir -p "$S"
# everything but the volfs/nofollow/resolve namespace stubs (kernel-provided on a Mac, plain empty files and dirs here)
( cd "$SYS" && find . -mindepth 1 -maxdepth 1 ! -name .file ! -name .vol ! -name .nofollow ! -name .resolve -exec cp -al {} "$S/" \; )

D=$S/System/Volumes/Data
mkdir -p "$D"
tar -C "$S/System/Library/Templates/Data" -cf - . | tar -C "$D" -xf -
nf=0
while IFS=$'\t' read -r src rel; do
	[ -n "$src" ] || continue
	p=${src#/}
	mkdir -p "$D/$rel"
	if [ -d "$S/$p" ] && [ ! -L "$S/$p" ]; then
		# move what the System side holds into Data (Data wins on name clashes), then link
		( cd "$S/$p" && find . -mindepth 1 -maxdepth 1 -exec sh -c 'for x; do [ -e "$0/$x" ] || mv "$x" "$0/$x"; done' "$D/$rel" {} + )
		rm -rf "$S/$p"
	fi
	rm -f "$S/$p"
	mkdir -p "$(dirname "$S/$p")"
	up=$(dirname "$p" | sed -e 's|[^/][^/]*|..|g' -e 's|^\.$||')
	ln -s "${up:+$up/}System/Volumes/Data/$rel" "$S/$p"
	nf=$((nf + 1))
done < "$S/usr/share/firmlinks"
mkdir -p "$D/private/var/root" "$D/private/tmp" "$D/private/var/tmp" "$D/Volumes" "$D/Users/Shared"
chmod 1777 "$D/private/tmp" "$D/private/var/tmp"

# the system cryptex where dyld looks for the shared cache: Apple's System/Cryptexes/OS is a symlink to
# System/Volumes/Preboot/Cryptexes/OS, where a Mac mounts the cryptex from the Preboot volume; here it is a plain directory
mkdir -p "$S/System/Volumes/Preboot/Cryptexes/OS"
cp -a "$CRYPTEX/." "$S/System/Volumes/Preboot/Cryptexes/OS/"
[ -e "$S/System/Cryptexes/OS/System/Library/dyld" ] || { echo "System/Cryptexes/OS does not reach the cryptex"; exit 1; }
# launchd's dyld found no cache there ("no such file, no dyld cache"): on a Mac, launchd's ignition grafts the cryptex first,
# which this boot (rd=md0, ignition boot spec "ramdisk") does not do. dyld also looks in /System/Library/dyld/ (where the
# recovery keeps its cache): point that at the cryptex's.
[ -e "$S/System/Library/dyld" ] || ln -s ../Cryptexes/OS/System/Library/dyld "$S/System/Library/dyld"

# the System kernel collection, linked against our boot collection
rm -f "$S/System/Library/KernelCollections/SystemKernelExtensions.kc"
cp "$SYSKC" "$S/System/Library/KernelCollections/SystemKernelExtensions.kc"

# shell and tools, never over anything Apple ships
put() { [ -e "$S/$2" ] || [ -L "$S/$2" ] || install -m 0755 "$1" "$S/$2"; }
put "$W/out/dash" bin/dash
[ -e "$S/bin/sh" ] || ln -s dash "$S/bin/sh"
put "$W/out/toybox" usr/bin/toybox
put "$W/out/l64tools" usr/bin/l64tools
for t in fputest ctty; do [ -e "$S/usr/bin/$t" ] || ln -s l64tools "$S/usr/bin/$t"; done
put "$W/out/l64hid" usr/libexec/l64hid
put "$W/out/ripatch" usr/bin/ripatch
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

# jobs: console shell, HID, and the GUI bring-up (no recovery apps: loginwindow is the desktop here)
# A full system's launchd takes its system jobs from the prebuilt cache System/Library/xpc/launchd.plist (LaunchDaemons:
# plist path -> job dictionary), not by scanning System/Library/LaunchDaemons, and here it never got to /Library/LaunchDaemons.
# Add ours to the cache (unlinked first: the tree is a hard-link copy of SYS).
cp -a "$HERE/overlay/private/." "$D/private/"
J=(overlay/System/Library/LaunchDaemons/com.xnulinux.console-shell.plist recovery/com.xnulinux.gui.plist recovery/com.xnulinux.hid.plist)
for j in "${J[@]}"; do install -m 0644 "$HERE/$j" "$S/System/Library/LaunchDaemons/"; done
C=$S/System/Library/xpc/launchd.plist
cp "$C" "$C.new" && rm -f "$C" && mv "$C.new" "$C"
python3 -I - "$C" "${J[@]/#/$HERE/}" <<'PY'
import os, plistlib, sys
c = sys.argv[1]
d = plistlib.load(open(c, 'rb'))
for j in sys.argv[2:]:
    d['LaunchDaemons']['/System/Library/LaunchDaemons/' + os.path.basename(j)] = plistlib.load(open(j, 'rb'))
plistlib.dump(d, open(c, 'wb'), fmt=plistlib.FMT_BINARY)
print('launchd.plist: %d system jobs' % len(d['LaunchDaemons']))
PY
chmod 0644 "$D/private/etc/l64-shrc"
chmod 0755 "$D/private/etc/l64-console.sh"
install -m 0755 "$HERE/full/l64-gui.sh" "$D/private/etc/l64-gui.sh"
# a console shell even while launchd's boot tasks block (see full/early-shell.sh)
B=$S/usr/libexec/MobileAssetEarlyBootTask
[ -e "$B.apple" ] || mv "$B" "$B.apple"
rm -f "$B"; install -m 0755 "$HERE/full/early-shell.sh" "$B"
echo "root: $(find "$S" -type f | wc -l) files, $(du -sh "$S" | cut -f1), $nf firmlinks, $n toybox applets linked"

# owners: daemons running as their own accounts need their directories (WindowServer logs, analyticsd, ...); the Data
# volume was filled from System/Library/Templates/Data, so template owners apply there too
O=$W/root-full.owners
awk -F'\t' -v OFS='\t' '{ print $1, $2, $3; if (sub(/^System\/Library\/Templates\/Data\//, "System/Volumes/Data/", $1)) print $1, $2, $3 }' "$OWNERS" > "$O"
python3 -I "$HERE/../mkhfsplus.py" "$S" "$OUT" --name 'Macintosh HD' --extra-mb "${EXTRA_MB:-4096}" --owners "$O"
