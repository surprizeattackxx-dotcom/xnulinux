#!/bin/bash
# One iteration: sync sources, rebuild both modules, rebuild the initramfs, run the paused guest, report.
# Optional: XNU=1 first rebuilds the XNU kernel (apply script + build-xnu.sh).
cd /home/deck/xnulinux-build || exit 1
if [ "${XNU:-0}" = 1 ]; then
  python3 apply-linux64-x86.py > apply.out 2>&1 || { echo 'APPLY FAILED:'; tail -3 apply.out; exit 1; }
  grep -v 'already applied' apply.out
  JOBS=12 ./build-xnu.sh > xnu-x86-linux64-build.log 2>&1; echo "XNU_BUILD_RC=$?  errors=$(grep -c 'error:' xnu-x86-linux64-build.log)"
fi
./sync.sh || exit 1
export PATH="/home/deck/Documents/Default Project/toolchain/pahole/usr/bin:$PATH" LD_LIBRARY_PATH="/home/deck/Documents/Default Project/toolchain/pahole/usr/lib"
make -C kdir M=$PWD/modules/fki-ko modules 2>&1 | grep -E 'error|Error'
make -C kdir M=$PWD/modules/xnu-ko KBUILD_EXTRA_SYMBOLS=$PWD/modules/fki-ko/Module.symvers KAFLAGS=-DXNU_DEBUGCON modules 2>&1 | grep -E 'warning|error|Error|undefined'
[ -f modules/xnu-ko/xnu.ko ] || { echo "MODULE BUILD FAILED"; exit 1; }
cd vmtest || exit 1
./build.sh >/dev/null
for p in $(pgrep -x qemu-system-x86); do kill $p; done
./run-pause.sh; sleep "${WAIT:-12}"
timeout 100 python3 -I mon.py > mon.out 2>&1
for p in $(pgrep -x qemu-system-x86); do kill $p; done
echo "---- serial (from entering kernel) ----"
awk '/entering kernel/{f=1} f' serial.log | cut -c1-200 | head -${LINES_MAX:-25}
if ! grep -aq 'guest survived' serial.log; then
  echo "---- guest did not finish: registers ----"
  grep -E '^(RIP|CR2|IDT|GDT|CR3)' mon.out | cut -c1-110
  python3 -I - <<'E'
import re,subprocess
t=open('/home/deck/xnulinux-build/vmtest/mon.out').read()
L='/home/deck/Documents/Default Project/toolchain/llvm/bin/llvm-symbolizer'
o='/home/deck/xnulinux-build/xnu12377/BUILD/obj/DEVELOPMENT_X86_64/kernel.development.unstripped'
seen={}
for v in re.findall(r'(?:RIP=|0x)(ffffff80[0-9a-f]{8})',t):
    a=int(v,16)
    if 0xffffff8000100000<=a<0xffffff8001900000:
        n=subprocess.run([L,'--obj='+o,'-f','0x%x'%a],capture_output=True,text=True).stdout.split('\n')[0]
        seen.setdefault(n,v)
for n,v in seen.items(): print(v,n)
E
fi
echo "---- debugcon markers ----"; cat debugcon.log 2>/dev/null | head -c 300; echo
