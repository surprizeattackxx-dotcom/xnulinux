#include <stdio.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/mount.h>
#include <sys/syscall.h>
#include <sys/reboot.h>
#include <string.h>
#include <stdlib.h>
#include <termios.h>
#include <sched.h>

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
