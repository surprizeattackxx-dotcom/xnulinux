#include <stdio.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/mount.h>
#include <sys/syscall.h>
#include <sys/reboot.h>
#include <sys/ioctl.h>
#include <string.h>
#include <stdlib.h>
#include <termios.h>
#include <sched.h>
#include <poll.h>
#include <stdint.h>
#include <linux/input.h>

/* Guest-only init for the QEMU test VM: loads fki.ko then xnu.ko and powers the guest off. */
static int load(const char *path, const char *args)
{
	int fd = open(path, O_RDONLY);
	if (fd < 0) { printf("INIT: open %s failed\n", path); return -1; }
	long r = syscall(SYS_finit_module, fd, args, 0);
	printf("INIT: finit_module %s -> %ld\n", path, r);
	if (r) perror("INIT: errno");
	close(fd);
	return (int)r;
}

static void wr(const char *p, const char *v)
{
	int fd = open(p, O_WRONLY);
	if (fd >= 0) { write(fd, v, strlen(v)); close(fd); }
}


/*
 * console_in=<path> in the xnu.ko params: forward the guest's serial input (ttyS0, a QEMU socket chardev on the host side)
 * into that file, which xnu.ko polls as XNU's console input (LINUX64_CALL_CONSOLE_READ). The file must exist before
 * xnu.ko loads. Raw mode: no Linux echo or line editing; XNU's tty does both.
 */
static void console_forwarder(const char *params)
{
	const char *p = strstr(params, "console_in=");
	char path[256];
	size_t n = 0;

	if (!p) return;
	for (p += 11; *p && *p != ' ' && n < sizeof(path) - 1; ) path[n++] = *p++;
	path[n] = 0;
	int out = open(path, O_WRONLY | O_CREAT | O_TRUNC | O_APPEND, 0644);
	if (out < 0) { printf("INIT: console_in %s: open failed\n", path); return; }
	pid_t pid = fork();
	if (pid != 0) {
		close(out);
		if (pid > 0) printf("INIT: console input: ttyS0 -> %s (pid %d)\n", path, (int)pid);
		return;
	}
	int in = open("/dev/ttyS0", O_RDONLY | O_NOCTTY);
	if (in < 0) _exit(1);
	struct termios t;
	if (tcgetattr(in, &t) == 0) {
		t.c_iflag &= ~(IGNBRK | BRKINT | PARMRK | ISTRIP | INLCR | IGNCR | ICRNL | IXON);
		t.c_lflag &= ~(ECHO | ECHONL | ICANON | ISIG | IEXTEN);
		t.c_cc[VMIN] = 1;
		t.c_cc[VTIME] = 0;
		tcsetattr(in, TCSANOW, &t);
	}
	char buf[256];
	for (;;) {
		ssize_t r = read(in, buf, sizeof(buf));
		if (r > 0) { if (write(out, buf, (size_t)r) < 0) _exit(1); }
		else usleep(100000);
	}
}


/*
 * input_in=<path> in the xnu.ko params: forward every Linux input device (QEMU's usb-kbd and usb-tablet behind its xHCI:
 * the VNC client's keys and pointer) into that file as 8-byte {u16 type, u16 code, s32 value} records, which xnu.ko serves
 * to XNU (LINUX64_CALL_INPUT_READ; l64hid in the guest macOS reads them with sysctl kern.l64_input). New devices (USB
 * enumerates after boot) are picked up within a second.
 */
static void input_forwarder(const char *params)
{
	const char *p = strstr(params, "input_in=");
	char path[256];
	size_t n = 0;

	if (!p) return;
	for (p += 9; *p && *p != ' ' && n < sizeof(path) - 1; ) path[n++] = *p++;
	path[n] = 0;
	int out = open(path, O_WRONLY | O_CREAT | O_TRUNC | O_APPEND, 0644);
	if (out < 0) { printf("INIT: input_in %s: open failed\n", path); return; }
	pid_t pid = fork();
	if (pid != 0) {
		close(out);
		if (pid > 0) printf("INIT: input: /dev/input/event* -> %s (pid %d)\n", path, (int)pid);
		return;
	}
	struct pollfd fds[32];
	int nfds = 0, seen[32] = {0};
	for (unsigned tick = 0;; tick++) {
		if (tick % 5 == 0) {
			for (int i = 0; i < 32 && nfds < 32; i++) {
				char dev[64];
				if (seen[i]) continue;
				snprintf(dev, sizeof(dev), "/dev/input/event%d", i);
				int fd = open(dev, O_RDONLY | O_NONBLOCK);
				if (fd < 0) continue;
				seen[i] = 1;
				fds[nfds].fd = fd; fds[nfds].events = POLLIN; nfds++;
				char name[128] = "?";
				ioctl(fd, EVIOCGNAME(sizeof(name)), name);
				printf("INIT: input device %s: %s\n", dev, name);
			}
		}
		if (poll(fds, nfds, 200) <= 0) continue;
		for (int i = 0; i < nfds; i++) {
			struct input_event ev[64];
			if (!(fds[i].revents & POLLIN)) continue;
			ssize_t r = read(fds[i].fd, ev, sizeof(ev));
			if (r <= 0) continue;
			unsigned char rec[64 * 8];
			size_t m = 0;
			for (size_t k = 0; k < (size_t)r / sizeof(ev[0]); k++) {
				uint16_t t = ev[k].type, c = ev[k].code;
				int32_t v = ev[k].value;
				if (t != EV_SYN && t != EV_KEY && t != EV_REL && t != EV_ABS) continue;
				memcpy(rec + m, &t, 2); memcpy(rec + m + 2, &c, 2); memcpy(rec + m + 4, &v, 4); m += 8;
			}
			if (m && write(out, rec, m) < 0) _exit(1);
		}
	}
}

/*
 * /noise in the initramfs: start two Linux processes that keep their own SSE/AVX state busy (and yield often), so
 * whenever XNU lets Linux schedule, another task's vector state gets loaded on that CPU. fputest in the guest then
 * shows whether XNU's user vector state survives that.
 */
static void start_noise(void)
{
	if (access("/noise", F_OK) != 0) return;
	for (int k = 0; k < 2; k++) {
		pid_t pid = fork();
		if (pid != 0) { if (pid > 0) printf("INIT: FPU noise process %d\n", (int)pid); continue; }
		volatile double acc = 1.0 + k;
		for (unsigned long i = 0;; i++) {
			acc = acc * 1.0000001 + 0.5;
			if (acc > 1e12) acc = 1.0 + k;
			if ((i & 0xfffff) == 0) sched_yield();
		}
	}
}

int main(void)
{
	mount("proc", "/proc", "proc", 0, 0);
	mount("sysfs", "/sys", "sysfs", 0, 0);
	mount("devtmpfs", "/dev", "devtmpfs", 0, 0);
	setvbuf(stdout, NULL, _IONBF, 0);
	printf("INIT: up\n");
	wr("/sys/module/firmware_class/parameters/path", "/firmware");
	if (!load("/mods/fki.ko", "contig_lo_mb=256")) {
		printf("INIT: loading xnu.ko (may block while XNU runs)\n");
		char params[1024] = "mode=2 image=kernel.development ram_mb=256 cpus=1 kmax=200 idle_max=2000 assert_fatal=1 monitor_cpu=-1";
		FILE *pf = fopen("/params", "r");
		if (pf) { if (fgets(params, sizeof params, pf)) params[strcspn(params, "\n")] = 0; fclose(pf); printf("INIT: params from /params\n"); }
		console_forwarder(params);
		input_forwarder(params);
		start_noise();
		{	/* fb_dump on a raw virtio disk (run-shell.sh FB=1): write dirty pages back within ~1 s, so the host sees fresh frames */
			FILE *v = fopen("/proc/sys/vm/dirty_expire_centisecs", "w");
			if (v) { fputs("50", v); fclose(v); }
			v = fopen("/proc/sys/vm/dirty_writeback_centisecs", "w");
			if (v) { fputs("50", v); fclose(v); }
		}
		load("/mods/xnu.ko", params);
	}
	printf("INIT: xnu.ko returned, guest survived\n");
	sync();
	reboot(RB_POWER_OFF);
	for (;;) pause();
}
