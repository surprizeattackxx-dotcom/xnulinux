#!/bin/bash
# Build an HFS+ root from Apple's x86_64 macOS recovery (BaseSystem.dmg, macrecovery.py) for the hosted XNU: the whole recovery
# system (launchd, WindowServer, AppKit, the recovery apps), its System kernel collection retargeted at our boot collection
# (tools/x86/kcpageable.py), and the console shell job from mkroot-shell.sh alongside Apple's daemons (nothing removed), so a
# shell is still there when the GUI is not.
#
# Usage: mkroot-recovery.sh OUT_IMAGE
# Env:   R        the extracted BaseSystem volume: BaseSystem.dmg is UDIF with an HFS+ partition; `7z x -snld` it, recreate the
#                 links 7z refuses, then resolve HFS+ hard links (7z leaves them empty) with tools/x86/hfslinks.py on the raw
#                 partition (`dmg extract BaseSystem.dmg part.img 3`)   default ~/xnulinux-build/tahoe/basesystem-x/macOS Base System
#        SYSKC    retargeted BaseSystemKernelExtensions.kc              default ~/xnulinux-build/tahoe/syskc_g83.kc
#        W        build-userland.sh work dir (binaries in $W/out)       default ~/xnulinux-build/userland
#        EXTRA_MB free space to add, in MiB                             default 512
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT=${1:?usage: mkroot-recovery.sh OUT_IMAGE}
R=${R:-$HOME/xnulinux-build/tahoe/basesystem-x/macOS Base System}
SYSKC=${SYSKC:-$HOME/xnulinux-build/tahoe/syskc_g83.kc}
W=${W:-$HOME/xnulinux-build/userland}
S=$W/root-recovery

[ -x "$R/sbin/launchd" ] || { echo "no recovery tree at $R"; exit 1; }
[ -f "$SYSKC" ] || { echo "no $SYSKC (tools/x86/kcpageable.py)"; exit 1; }
for f in dash toybox l64tools l64hid ripatch toybox.list; do [ -f "$W/out/$f" ] || { echo "missing $W/out/$f (run build-userland.sh)"; exit 1; }; done
if [ -e "$S" ]; then mv "$S" "$S.old.$$"; echo "previous tree moved to $S.old.$$ (delete it yourself)"; fi
mkdir -p "$S"
# everything but the hidden HFS+ hard-link store (the links themselves are already resolved); tar keeps hard links
tar -C "$R" --exclude="./\[HFS+ Private Data\]" -cf - . | tar -C "$S" -xf -
[ ! -e "$S/[HFS+ Private Data]" ] || { echo "hard-link store was not excluded"; exit 1; }
# /private, /Library, /Users, ... are symlinks into System/Volumes/Data, the writable Data volume a Mac mounts there (recovery
# fills it at boot). Here root is one writable HFS+ volume: populate the Data directory from Apple's own template.
tar -C "$S/System/Library/Templates/Data" -cf - . | tar -C "$S/System/Volumes/Data" -xf -

# the System kernel collection, linked against our boot collection
cp "$SYSKC" "$S/System/Library/KernelCollections/BaseSystemKernelExtensions.kc"

# shell and tools, never over anything Apple ships
put() { [ -e "$S/$2" ] || [ -L "$S/$2" ] || install -m 0755 "$1" "$S/$2"; }
put "$W/out/dash" bin/dash
[ -e "$S/bin/sh" ] || ln -s dash "$S/bin/sh"
put "$W/out/toybox" usr/bin/toybox
put "$W/out/l64tools" usr/bin/l64tools
for t in fputest ctty; do [ -e "$S/usr/bin/$t" ] || ln -s l64tools "$S/usr/bin/$t"; done
[ -e "$S/bin/sync" ] || ln -s ../usr/bin/l64tools "$S/bin/sync"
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

# the console shell job (alongside Apple's jobs)
cp -a "$HERE/overlay/System/." "$S/System/"
cp -a "$HERE/overlay/private/." "$S/System/Volumes/Data/private/"
D=$S/System/Volumes/Data
chmod 0644 "$S/System/Library/LaunchDaemons/com.xnulinux.console-shell.plist" "$D/private/etc/l64-shrc"
chmod 0755 "$D/private/etc/l64-console.sh"
# the desktop: the GUI job (System kernel collection, WindowServer restart, the recovery apps) and l64hid (keyboard, pointer)
install -m 0644 "$HERE/recovery/com.xnulinux.gui.plist" "$HERE/recovery/com.xnulinux.hid.plist" "$S/System/Library/LaunchDaemons/"
install -m 0755 "$HERE/recovery/l64-gui.sh" "$D/private/etc/l64-gui.sh"
# recoveryosd restarts the machine soon after it starts here (its pmset call fails, then it runs /sbin/reboot), and it can win
# the race against the GUI job's bootout: mark its job Disabled so launchd never loads it
python3 -I -c 'import plistlib, sys; p = sys.argv[1]; d = plistlib.load(open(p, "rb")); d["Disabled"] = True; plistlib.dump(d, open(p, "wb"))' \
	"$S/System/Library/LaunchDaemons/com.apple.recoveryosd.plist"
mkdir -p "$D/private/var/root"
echo "root: $(find "$S" -type f | wc -l) files, $(du -sh "$S" | cut -f1), $n toybox applets linked"

python3 -I "$HERE/../mkhfsplus.py" "$S" "$OUT" --name 'macOS Base System' --extra-mb "${EXTRA_MB:-512}"
