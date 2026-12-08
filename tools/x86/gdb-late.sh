#!/bin/bash
# Boot the guest under gdb, let it run SECS seconds, interrupt, then single-step STEPS instructions.
# Usage: gdb-late.sh [secs] [steps]
SECS=${1:-60}
STEPS=${2:-60}
cd /home/deck/xnulinux-build/vmtest || exit 1
for p in $(pgrep -x qemu-system-x86); do kill $p; done
./run-gdb.sh
sleep 2
{
  echo "set pagination off"
  echo "set confirm off"
  echo "set debuginfod enabled off"
  echo "target remote 127.0.0.1:12345"
  echo "continue"
  echo "thread 1"
  echo "info registers rip rsp rax rbx rcx rdx rsi rdi rbp r12 r13 r14 r15 cr2 cr3 eflags"
  echo "x/12gx \$rsp"
  for i in $(seq 1 "$STEPS"); do
    echo "stepi"
    echo "printf \"%d: rip=%#lx rsp=%#lx rax=%#lx rcx=%#lx rdx=%#lx cr2=%#lx\\n\", $i, \$rip, \$rsp, \$rax, \$rcx, \$rdx, \$cr2"
    echo "x/i \$pc"
  done
  echo "kill"
  echo "quit"
} > gdbcmds-late
timeout $((SECS + 200)) gdb -q -batch -x gdbcmds-late > gdb-late.raw 2>&1 &
G=$!
sleep "$SECS"
pkill -INT -x gdb
wait $G
grep -vE '^warning|^\[New|Reading symbols|auto-load|safe-path|Auto-loading|debuginfod|^To |^line|^For more|info "\(gdb\)|^This GDB' gdb-late.raw > gdb-late.out
for p in $(pgrep -x qemu-system-x86); do kill $p; done
cut -c1-160 gdb-late.out
