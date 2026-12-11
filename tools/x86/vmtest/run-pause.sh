#!/bin/bash
Q=/home/deck/xnulinux-build/tools/qemu-root
cd /home/deck/xnulinux-build/vmtest
rm -f serial.log mon.sock debugcon.log ser.sock
LD_LIBRARY_PATH="$Q/usr/lib" setsid "$Q/usr/bin/qemu-system-x86_64" -machine q35,max-ram-below-4g=3584M -accel kvm -cpu host -smp ${QSMP:-2} -m ${QMEM:-3500M} \
  -kernel /boot/vmlinuz-linux-neptune-72 -initrd initrd.gz \
  -append "console=ttyS0 loglevel=7 panic=-1 nokaslr rdinit=/init${KAPPEND:+ $KAPPEND}" \
  ${QDISPLAY:--display none} -chardev socket,id=ser0,path=ser.sock,server=on,wait=off,logfile=serial.log -serial chardev:ser0 -monitor unix:mon.sock,server,nowait -no-reboot -action shutdown=pause -action panic=pause -nic none -debugcon file:debugcon.log $QEXTRA $QGDB > qemu.out 2>&1 < /dev/null &
echo $! > qemu.pid
