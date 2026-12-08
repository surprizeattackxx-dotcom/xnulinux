# QEMU test harness (copies of `~/xnulinux-build/vmtest`)

The guest boots the host's own Linux kernel with a minimal static `init` that loads `fki.ko` and `xnu.ko`.

- `build.sh` packs the initramfs (modules, kernel collection as `firmware/kernel.development`, optional root image as
  `firmware/ramdisk.img`, xnu.ko params in `/params`).
- `run-pause.sh` starts QEMU in its own session. ttyS0 is a socket chardev (`ser.sock`) that also logs to `serial.log`;
  the monitor is `mon.sock`.
- `init.c`: with `console_in=<path>` in the params, a child forwards ttyS0 input (raw) into that file, which xnu.ko
  feeds to XNU's console (LINUX64_CALL_CONSOLE_READ).
- `run-shell.sh` boots the console-shell root (`tools/x86/userland/mkroot-shell.sh`) and leaves the VM running;
  `tools/x86/xnucons.py live` is the interactive console, `xnucons.py run CMD...` scripts it.
- `iter.sh` is the older one-shot iteration loop (`kc-iter.sh` calls it).
