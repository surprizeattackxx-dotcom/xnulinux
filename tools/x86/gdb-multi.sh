#!/bin/bash
# usage: gdb-multi.sh ADDR... ; breaks on each slid address, reports which are hit (runs 25s)
cd /home/deck/xnulinux-build/vmtest || exit 1
for p in $(pgrep -x qemu-system-x86); do kill $p; done
SLIDE=${SLIDE:-0x10000000}
./run-gdb.sh; sleep 2
{
echo "set pagination off"; echo "set confirm off"; echo "set debuginfod enabled off"; echo "target remote 127.0.0.1:12345"
for a in "$@"; do echo "hbreak *$(python3 -I -c "print(hex($a+$SLIDE))")"; done
echo "continue"
echo "printf \"HIT rip=%lx\\n\", \$rip"
echo "continue"
echo "printf \"HIT rip=%lx\\n\", \$rip"
echo "continue"
echo "printf \"HIT rip=%lx\\n\", \$rip"
echo "kill"; echo "quit"
} > gdbcmds-multi
timeout 120 gdb -q -batch -x gdbcmds-multi /home/deck/xnulinux-build/kdir/vmlinux 2>&1 | grep -a 'HIT\|Breakpoint\|rror' | head
for p in $(pgrep -x qemu-system-x86); do kill $p; done
