#!/bin/bash
# Full collection iteration: apply patches -> RELEASE build -> relink at Apple's slots -> rebuild the kernel collection -> VM run.
# KC_SKIP_BUILD=1 reuses the existing RELEASE kernel objects (module-only changes).   WAIT=<seconds> to give the guest.
cd /home/deck/xnulinux-build || exit 1
T=/home/deck/xnulinux-build/tahoe
if [ "${KC_SKIP_BUILD:-0}" != 1 ]; then
  python3 apply-linux64-x86.py > apply.out 2>&1 || { echo 'APPLY FAILED:'; tail -3 apply.out; exit 1; }
  grep -v 'already applied' apply.out
  KCFG=RELEASE JOBS=12 ./build-xnu.sh > xnu-release-build.log 2>&1; rc=$?
  echo "RELEASE_BUILD_RC=$rc errors=$(grep -c 'error:' xnu-release-build.log)"
  [ $rc = 0 ] || exit 1
  ./kc-relink.sh > kc-relink.log 2>&1 || { echo 'RELINK FAILED'; tail -5 kc-relink.log; exit 1; }
fi
K=$T/root/System/Library/KernelCollections/BootKernelExtensions.kc
N=xnu12377/BUILD/obj/RELEASE_X86_64/kernel.kc.unstripped
/home/deck/xnulinux-build/kcbuild.sh $K $N --stage 4 --cache $T/scan-v2.pickle --out $T/kc_real.kc > $T/kcbuild.log 2>&1 || { echo 'KCBUILD FAILED'; tail -5 $T/kcbuild.log; exit 1; }
python3 -I "/home/deck/Documents/Default Project/xnulinux/tools/x86/kcpatch.py" $T/kc_real.kc || { echo KCPATCH FAILED; exit 1; }
echo "KC built: $(stat -c %s $T/kc_real.kc) bytes"
cd vmtest
KFILE=$T/kc_real.kc KC=0 WAIT=${WAIT:-45} LINES_MAX=3 ./iter.sh > iter.out 2>&1
grep -a 'error' iter.out | head -3
python3 -I stk.py 2>/dev/null | head -${STK:-0}
