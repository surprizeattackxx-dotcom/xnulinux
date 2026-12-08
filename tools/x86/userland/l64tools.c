/*
 * l64tools: tiny ps(1) and sysctl(8) for the hosted XNU's minimal root (the Apple update ramdisk has neither).
 * Multi-call: behaves as `ps`, `sysctl` or `ctty` by argv[0] basename (or `l64tools ps ...`).
 *
 *   ps                       pid ppid uid stat command, for every process (KERN_PROC_ALL)
 *   sysctl NAME...           print NAME = value (strings, integers, kern.boottime-style timevals, raw hex otherwise)
 *   sysctl -a [PREFIX]       walk the whole tree (or one subtree) with the sysctl {0,2} "next" iterator
 *   sysctl -n NAME           value only
 *   sysctl -w NAME=VALUE     set an integer or string sysctl
 *   ctty CMD [ARG...]        make stdin's terminal this session's controlling tty (job control, ^C), then exec CMD
 */
#include <errno.h>
#include <libgen.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/sysctl.h>
#include <sys/time.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

/* ------------------------------------------------------------------ ps */
static const char *pstat(const struct kinfo_proc *kp)
{
	switch (kp->kp_proc.p_stat) {
	case SIDL: return "I";
	case SRUN: return "R";
	case SSLEEP: return "S";
	case SSTOP: return "T";
	case SZOMB: return "Z";
	default: return "?";
	}
}

/* argv of a process from KERN_PROCARGS2: {int argc; exec path; NULs; argv[0..argc-1]; env...} */
static void pargs(pid_t pid, char *out, size_t outlen)
{
	int mib[3] = { CTL_KERN, KERN_PROCARGS2, pid };
	static char buf[16384];
	size_t len = sizeof(buf);

	out[0] = 0;
	if (sysctl(mib, 3, buf, &len, NULL, 0) != 0 || len < sizeof(int))
		return;
	int argc;
	memcpy(&argc, buf, sizeof(argc));
	char *p = buf + sizeof(int), *end = buf + len;
	while (p < end && *p) p++;		/* exec path */
	while (p < end && !*p) p++;		/* padding */
	size_t o = 0;
	for (int i = 0; i < argc && p < end; i++) {
		size_t n = strnlen(p, (size_t)(end - p));
		if (o + n + 2 >= outlen) break;
		if (o) out[o++] = ' ';
		memcpy(out + o, p, n);
		o += n;
		p += n + 1;
	}
	out[o] = 0;
}

static int do_ps(void)
{
	int mib[4] = { CTL_KERN, KERN_PROC, KERN_PROC_ALL, 0 };
	size_t len = 0;
	if (sysctl(mib, 3, NULL, &len, NULL, 0) != 0) { perror("ps: sysctl kern.proc.all"); return 1; }
	len += len / 4 + 16 * sizeof(struct kinfo_proc);
	struct kinfo_proc *kp = malloc(len);
	if (!kp) return 1;
	if (sysctl(mib, 3, kp, &len, NULL, 0) != 0) { perror("ps: sysctl kern.proc.all"); return 1; }
	size_t n = len / sizeof(*kp);
	/* KERN_PROC_ALL lists newest first: print by ascending pid */
	for (size_t i = 0; i < n; i++)
		for (size_t j = i + 1; j < n; j++)
			if (kp[j].kp_proc.p_pid < kp[i].kp_proc.p_pid) {
				struct kinfo_proc t = kp[i]; kp[i] = kp[j]; kp[j] = t;
			}
	printf("  PID  PPID   UID STAT COMMAND\n");
	for (size_t i = 0; i < n; i++) {
		char args[512];
		pargs(kp[i].kp_proc.p_pid, args, sizeof(args));
		printf("%5d %5d %5u %-4s %s\n", kp[i].kp_proc.p_pid, kp[i].kp_eproc.e_ppid,
		    kp[i].kp_eproc.e_ucred.cr_uid, pstat(&kp[i]), args[0] ? args : kp[i].kp_proc.p_comm);
	}
	free(kp);
	return 0;
}

/* ------------------------------------------------------------------ sysctl */
static int nflag;

/* name -> mib through the {0,3} name2oid node */
static int name2mib(const char *name, int *mib, size_t *miblen)
{
	return sysctlnametomib(name, mib, miblen);
}

/* mib -> name through {0,1} */
static int mib2name(const int *mib, size_t miblen, char *name, size_t namelen)
{
	int q[CTL_MAXNAME + 2] = { 0, 1 };
	memcpy(q + 2, mib, miblen * sizeof(int));
	return sysctl(q, (u_int)(miblen + 2), name, &namelen, NULL, 0);
}

/* kind and format through {0,4}: u_int kind, then a format string ("A" string, "I" int, "Q" quad, "S,timeval" ...) */
static int oidfmt(const int *mib, size_t miblen, u_int *kind, char *fmt, size_t fmtlen)
{
	int q[CTL_MAXNAME + 2] = { 0, 4 };
	char buf[256];
	size_t len = sizeof(buf);
	memcpy(q + 2, mib, miblen * sizeof(int));
	if (sysctl(q, (u_int)(miblen + 2), buf, &len, NULL, 0) != 0)
		return -1;
	memcpy(kind, buf, sizeof(*kind));
	snprintf(fmt, fmtlen, "%s", buf + sizeof(u_int));
	return 0;
}

static void show(const char *name, const int *mib, size_t miblen, int quiet_errors)
{
	u_int kind = 0;
	char fmt[64] = "";
	if (oidfmt(mib, miblen, &kind, fmt, sizeof(fmt)) != 0) {
		if (!quiet_errors) fprintf(stderr, "sysctl: %s: %s\n", name, strerror(errno));
		return;
	}
	if ((kind & CTLTYPE) == CTLTYPE_NODE)
		return;
	static unsigned char val[65536];
	size_t len = sizeof(val);
	if (sysctl((int *)mib, (u_int)miblen, val, &len, NULL, 0) != 0) {
		if (!quiet_errors) fprintf(stderr, "sysctl: %s: %s\n", name, strerror(errno));
		return;
	}
	if (!nflag) printf("%s: ", name);
	switch (kind & CTLTYPE) {
	case CTLTYPE_STRING:
		printf("%.*s\n", (int)len, (char *)val);
		return;
	case CTLTYPE_INT:
		for (size_t o = 0; o + sizeof(int) <= len; o += sizeof(int)) {
			int v; memcpy(&v, val + o, sizeof(v));
			printf(o ? " %d" : "%d", v);
		}
		printf("\n");
		return;
	case CTLTYPE_QUAD:
		for (size_t o = 0; o + 8 <= len; o += 8) {
			long long v; memcpy(&v, val + o, sizeof(v));
			printf(o ? " %lld" : "%lld", v);
		}
		printf("\n");
		return;
	}
	if (!strcmp(fmt, "S,timeval") && len >= sizeof(struct timeval)) {
		struct timeval tv; memcpy(&tv, val, sizeof(tv));
		time_t t = tv.tv_sec;
		char tb[64];
		strftime(tb, sizeof(tb), "%a %b %e %H:%M:%S %Y", gmtime(&t));
		printf("{ sec = %ld, usec = %d } %s UTC\n", (long)tv.tv_sec, (int)tv.tv_usec, tb);
		return;
	}
	printf("<%s, %zu bytes>", fmt[0] ? fmt : "opaque", len);
	for (size_t i = 0; i < len && i < 32; i++) printf(" %02x", val[i]);
	printf(len > 32 ? " ...\n" : "\n");
}

static int do_all(const char *prefix)
{
	int mib[CTL_MAXNAME], next[CTL_MAXNAME + 2];
	size_t miblen = 1;
	mib[0] = 1;	/* start before CTL_KERN */
	int first = 1, count = 0;
	size_t plen = prefix ? strlen(prefix) : 0;
	if (prefix) {
		miblen = CTL_MAXNAME;
		if (name2mib(prefix, mib, &miblen) != 0) { fprintf(stderr, "sysctl: %s: %s\n", prefix, strerror(errno)); return 1; }
		first = 1;
	}
	for (;;) {
		int q[CTL_MAXNAME + 2] = { 0, 2 };
		size_t nlen = sizeof(next);
		if (first && !prefix) {
			/* {0,2} with an empty name starts at the first OID */
			if (sysctl(q, 2, next, &nlen, NULL, 0) != 0) break;
		} else {
			memcpy(q + 2, mib, miblen * sizeof(int));
			if (sysctl(q, (u_int)(miblen + 2), next, &nlen, NULL, 0) != 0) break;
		}
		first = 0;
		miblen = nlen / sizeof(int);
		memcpy(mib, next, nlen);
		char name[256];
		if (mib2name(mib, miblen, name, sizeof(name)) != 0) continue;
		if (prefix && (strncmp(name, prefix, plen) || (name[plen] && name[plen] != '.'))) break;
		show(name, mib, miblen, 1);
		if (++count > 20000) break;
	}
	return 0;
}

static int set_one(const char *arg)
{
	char name[256];
	const char *eq = strchr(arg, '=');
	if (!eq || (size_t)(eq - arg) >= sizeof(name)) { fprintf(stderr, "sysctl: -w wants name=value\n"); return 1; }
	memcpy(name, arg, (size_t)(eq - arg));
	name[eq - arg] = 0;
	int mib[CTL_MAXNAME];
	size_t miblen = CTL_MAXNAME;
	u_int kind = 0;
	char fmt[64];
	if (name2mib(name, mib, &miblen) != 0 || oidfmt(mib, miblen, &kind, fmt, sizeof(fmt)) != 0) {
		fprintf(stderr, "sysctl: unknown oid '%s'\n", name);
		return 1;
	}
	int r;
	if ((kind & CTLTYPE) == CTLTYPE_STRING) {
		r = sysctl(mib, (u_int)miblen, NULL, NULL, (void *)(eq + 1), strlen(eq + 1) + 1);
	} else if ((kind & CTLTYPE) == CTLTYPE_QUAD) {
		long long v = strtoll(eq + 1, NULL, 0);
		r = sysctl(mib, (u_int)miblen, NULL, NULL, &v, sizeof(v));
	} else {
		int v = (int)strtol(eq + 1, NULL, 0);
		r = sysctl(mib, (u_int)miblen, NULL, NULL, &v, sizeof(v));
	}
	if (r != 0) { fprintf(stderr, "sysctl: %s: %s\n", name, strerror(errno)); return 1; }
	show(name, mib, miblen, 0);
	return 0;
}

static int do_sysctl(int argc, char **argv)
{
	int c, aflag = 0, wflag = 0;
	while ((c = getopt(argc, argv, "anw")) != -1) {
		if (c == 'a') aflag = 1;
		else if (c == 'n') nflag = 1;
		else if (c == 'w') wflag = 1;
		else { fprintf(stderr, "usage: sysctl [-n] name... | sysctl -w name=value | sysctl -a [prefix]\n"); return 2; }
	}
	if (wflag) {
		int rc = 0;
		for (; optind < argc; optind++) rc |= set_one(argv[optind]);
		return rc;
	}
	if (aflag)
		return do_all(optind < argc ? argv[optind] : NULL);
	if (optind >= argc) { fprintf(stderr, "usage: sysctl [-n] name... | sysctl -a [prefix]\n"); return 2; }
	int rc = 0;
	for (; optind < argc; optind++) {
		int mib[CTL_MAXNAME];
		size_t miblen = CTL_MAXNAME;
		if (name2mib(argv[optind], mib, &miblen) != 0) {
			fprintf(stderr, "sysctl: unknown oid '%s'\n", argv[optind]);
			rc = 1;
			continue;
		}
		u_int kind = 0; char fmt[64];
		if (oidfmt(mib, miblen, &kind, fmt, sizeof(fmt)) == 0 && (kind & CTLTYPE) == CTLTYPE_NODE) {
			do_all(argv[optind]);
			continue;
		}
		show(argv[optind], mib, miblen, 0);
	}
	return rc;
}

/* ------------------------------------------------------------------ ctty */
static int do_ctty(int argc, char **argv)
{
	if (argc < 2) { fprintf(stderr, "usage: ctty CMD [ARG...]\n"); return 2; }
	if (getsid(0) != getpid() && setsid() < 0)
		perror("ctty: setsid");
	if (ioctl(0, TIOCSCTTY, 0) < 0)
		perror("ctty: TIOCSCTTY");
	else if (tcsetpgrp(0, getpgrp()) < 0)
		perror("ctty: tcsetpgrp");
	execvp(argv[1], argv + 1);
	perror(argv[1]);
	return 127;
}

int main(int argc, char **argv)
{
	const char *me = basename(argv[0]);
	if (!strcmp(me, "l64tools") && argc > 1) {
		argv++; argc--;
		me = argv[0];
	}
	if (!strcmp(me, "ps")) return do_ps();
	if (!strcmp(me, "sysctl")) return do_sysctl(argc, argv);
	if (!strcmp(me, "ctty")) return do_ctty(argc, argv);
	fprintf(stderr, "l64tools: run as ps, sysctl or ctty\n");
	return 2;
}
