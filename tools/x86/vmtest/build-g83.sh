#!/bin/bash
# Full rebuild for the 26.6.2 recovery (25G83) collections: XNU RELEASE, relink at the 25G83 kernel slots, boot KC (kcbuild +
# kcpatch) -> tahoe/kc_g83.kc, System KC retargeted (kcpageable) -> tahoe/syskc_g83.kc, then the recovery root image.
# SKIP_XNU=1 skips the XNU build (relink and later steps only). SKIP_ROOT=1 skips the root image.
set -eo pipefail
cd /home/deck/xnulinux-build
T=tahoe
G="$T/basesystem-x/macOS Base System/System/Library/KernelCollections"
X="/home/deck/Documents/Default Project/xnulinux/tools/x86"
if [ -z "$SKIP_XNU" ]; then
	KCFG=RELEASE JOBS=12 ./build-xnu.sh > xnu-release-build.log 2>&1 || { echo "XNU BUILD FAILED"; grep -m5 'error:' xnu-release-build.log; exit 1; }
	echo "xnu: built"
fi
KC_SLOTS=25G83 ./kc-relink.sh > kc-relink-g83.log 2>&1 || { echo "RELINK FAILED"; tail -5 kc-relink-g83.log; exit 1; }
cp xnu12377/BUILD/obj/RELEASE_X86_64/kernel.kc.unstripped $T/kernel-g83.unstripped
./kcbuild.sh "$G/BootKernelExtensions.kc" $T/kernel-g83.unstripped --stage 4 --cache $T/scan-g83.pickle --out $T/kc_g83.kc \
	> $T/kcbuild-g83.log 2>&1 || { echo "KCBUILD FAILED"; tail -5 $T/kcbuild-g83.log; exit 1; }
grep 'unusable targets' $T/kcbuild-g83.log
python3 -I "$X/kcpatch.py" $T/kc_g83.kc
tools/venv/bin/python -I "$X/kcpageable.py" "$G/BootKernelExtensions.kc" $T/kernel-g83.unstripped \
	"$G/BaseSystemKernelExtensions.kc" $T/syskc_g83.kc | grep -v Warning
# the full system's System KC too: a pageable KC is retargeted to one kernel build, and a stale one panics early in
# IOKit (garbage vtables: safeMetaCast GP). Images that carry it (full-apfs.img) need it replaced after every rebuild.
FULLKC="$T/system-25G83/System/Library/KernelCollections/SystemKernelExtensions.kc"
[ -f "$FULLKC" ] && tools/venv/bin/python -I "$X/kcpageable.py" "$G/BootKernelExtensions.kc" $T/kernel-g83.unstripped \
	"$FULLKC" $T/sysfullkc_g83.kc --allow-unusable 40 | grep -v Warning	# 35 _tb_* (Tightbeam RPC) targets this kernel lacks
if [ -z "$SKIP_ROOT" ]; then
	old=userland/root-recovery
	# keep one previous root (each is 2.3 GB; 30 of them once filled 69 GB)
	[ -e "$old" ] && { rm -rf "$old.prev"; mv "$old" "$old.prev"; }
	"$X/userland/mkroot-recovery.sh" $T/recovery-root.img 2>&1 | grep 'image:\|check_image\|root:'
fi
echo "BUILD-G83 OK"
