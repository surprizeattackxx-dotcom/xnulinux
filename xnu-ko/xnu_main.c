// SPDX-License-Identifier: APSL-2.0
/*
 * xnu.ko: hosts an XNU kernel image inside Linux. Talks to Linux only
 * through FKI (fki.h); <linux/module.h> provides the module ABI.
 *
 * mode=1: load, slide and sign the image, call two XNU functions (a smoke test).
 * mode=2: a bare kernel image; mode=3: a kernel collection. Hand XNU boot args
 *        and an ADT and run arm_init in the XNU world; XNU calls into this
 *        module through linux64_hook (the interface: linux64_abi.h).
 */
#include <linux/module.h>
#include <linux/smp.h>
#include <linux/uaccess.h>
#ifdef CONFIG_X86_64
#include <asm/tsc.h>
#include <asm/io.h>
#include <linux/pci.h>
#include <linux/vmalloc.h>
#include <asm/special_insns.h>
#include <asm/pgtable_types.h>
#include <asm/msr.h>
#endif
#include "../fki-ko/fki.h"
#include "xrt.h"
#include "macho.h"
#include "adt.h"
#include "world.h"
#include "../xnu-patches/include/linux64_abi.h"

#ifndef ENOSYS
#define ENOSYS 38
#endif

/*
 * PAC keys exist only on arm64. x86's fki_enter() ignores its keys argument, so hand it
 * a zeroed dummy: this keeps the arm64 call sites unchanged and the x86 world struct lean.
 */
#ifdef CONFIG_X86_64
static struct fki_pac_keys xnu_x86_no_keys;
#define XNU_KEYS (&xnu_x86_no_keys)
#else
#define XNU_KEYS (XNU_KEYS)
#endif

static char *image = "xnu/kernel.macho";
module_param(image, charp, 0444);
static int mode = 2;
module_param(mode, int, 0444);
static int ram_mb = 256;
module_param(ram_mb, int, 0444);
static int kmax;	/* end the run after this many XNU kprintf lines (0: no limit) */
module_param(kmax, int, 0444);
static int kcount;
static int idle_max;	/* end the run after this many XNU idle rounds (0: never) */
module_param(idle_max, int, 0444);
static int quiet_console = 1;	/* drop the known high-volume console and kprintf lines (see quiet_line) */
module_param(quiet_console, int, 0444);
static int quiet_line(const char *l, unsigned n)
{
	static const char *const pfx[] = { "com.apple.xpc.launchd|", "kmutil: AppleImage4", "cryptexd: AppleImage4", "ACMTRM", "ACM:",
		"AppleCredentialManagerUserClient", "hfs: set hardlink bit", "Couldn't alloc class", "  dynamic: platformVersion" };
	for (unsigned i = 0; i < sizeof(pfx) / sizeof(pfx[0]); i++) {
		unsigned k = 0;
		while (pfx[i][k] && k < n && l[k] == pfx[i][k]) k++;
		if (!pfx[i][k]) return 1;
	}
	for (unsigned k = 0; k + 18 <= n; k++)	/* "... triggered unnest of range ..." */
		if (!x_strncmp(l + k, "triggered unnest", 16)) return 1;
	return 0;
}
/* XNU's CPUs: Linux CPUs 0 .. cpus-1 (XNU's CPU 0 is Linux CPU 0, where xnu.ko's loading task runs) */
#define XNU_MAX_CPUS 16
static int cpus = 1;
module_param(cpus, int, 0444);
static struct xnu_world worlds[XNU_MAX_CPUS];		/* worlds[0] is xnu_W's twin: see xnu_worlds */
struct xnu_world *xnu_worlds[LINUX64_CPU_SLOTS];	/* by CPU slot (world.S finds its CPU's save area here) */
static signed char linux_cpu_of_slot[LINUX64_CPU_SLOTS];
static unsigned long long cpu_mpidr[XNU_MAX_CPUS];
static void *cpu_thread[XNU_MAX_CPUS];
static volatile int cpu_running[XNU_MAX_CPUS];
static u64_t a_cpu_entry;			/* XNU's linux64_cpu_entry */
static inline unsigned this_slot(void)
{
#ifdef CONFIG_ARM64
	unsigned long m;

	__asm__ volatile("mrs %0, mpidr_el1" : "=r"(m));
	return LINUX64_CPU_SLOT(m);
#else
	return smp_processor_id() & (LINUX64_CPU_SLOTS - 1);
#endif
}

#ifdef CONFIG_X86_64
/*
 * The SYSCALL MSRs belong to whichever kernel's world is live. XNU writes its own (user `syscall` must reach XNU's entry, not
 * Linux's under XNU's page tables, which ended in a #PF/#DF loop on launchd's first system call); Linux code only runs in an
 * upcall or after the run, so its values go back on every upcall and when the world exits, and XNU's are restored before
 * resuming it. Linux's values are the same on every CPU, but keep both per CPU slot.
 */
static const u32 x86_sys_msr[4] = { MSR_STAR, MSR_LSTAR, MSR_CSTAR, MSR_SYSCALL_MASK };
static u64 x86_sys_lin[LINUX64_CPU_SLOTS][4], x86_sys_xnu[LINUX64_CPU_SLOTS][4];

static void x86_sys_msrs_to_linux(unsigned s)
{
	int i;

	for (i = 0; i < 4; i++) {
		u64 v = native_rdmsrq(x86_sys_msr[i]);
		x86_sys_xnu[s][i] = v;
		if (v != x86_sys_lin[s][i])
			native_wrmsrq(x86_sys_msr[i], x86_sys_lin[s][i]);
	}
}

static void x86_sys_msrs_to_xnu(unsigned s)
{
	int i;

	for (i = 0; i < 4; i++)
		if (x86_sys_xnu[s][i] != x86_sys_lin[s][i])
			native_wrmsrq(x86_sys_msr[i], x86_sys_xnu[s][i]);
}

/* The C wrappers resolve this CPU's save area; world_x86.S does the actual switch. */
long xnu_world_call(unsigned long fn, unsigned long arg)
{
	unsigned s = this_slot();
	struct xnu_world *w = xnu_worlds[s];
	long r;
	int i;

	for (i = 0; i < 4; i++)
		x86_sys_lin[s][i] = native_rdmsrq(x86_sys_msr[i]);
	w->linux_gdt_rw = fki_gdt_rw_alias();
	r = xnu_world_switch_in(w, fn, arg);
	for (i = 0; i < 4; i++)		/* the world is gone (returned, aborted or faulted out): Linux's entry points back */
		native_wrmsrq(x86_sys_msr[i], x86_sys_lin[s][i]);
	return r;
}

long xnu_world_upcall(unsigned long stage, unsigned long a1, unsigned long a2)
{
	/*
	 * XNU enters with its own %gs (cpu_data) live, so smp_processor_id()/this_slot() cannot be used here: RDPID gives
	 * Linux's cpu id (IA32_TSC_AUX), the slot of this CPU's save area. The assembly upcall turns Linux's %gs back on
	 * before it calls the C hook handler.
	 */
	unsigned long aux;

	__asm__ volatile (".byte 0xf3, 0x0f, 0xc7, 0xf8" : "=a"(aux));	/* rdpid %rax */
	return xnu_world_upcall_asm(xnu_worlds[LINUX64_CPU_SLOT(aux & 0xfff)], stage, a1, a2);
}
#endif

/* Writing 1 ends the run at XNU's next call into the host; insmod returns and the module can be removed */
static int stop_run;
module_param(stop_run, int, 0644);
static int assert_fatal;	/* 1: a failed XNU assert() ends the run; 0: report it and let XNU continue */
module_param(assert_fatal, int, 0444);

static struct xnu_image img;
#ifndef CONFIG_X86_64
static struct fki_region l2page;
#endif
#ifdef CONFIG_X86_64
static struct fki_region x86_pdpages[4];	/* one PD per GiB of the DRAM block (below 4 GiB) */
static unsigned long long *x86_pdpt;
static unsigned x86_pdpt_slot;
#endif
static unsigned long long *window_slot, *window_l1;
static unsigned char window_owned[512];
static u64_t diag_va[6];
#define XNU_L1_FIRST 384	/* VM_MIN_KERNEL_ADDRESS 0xffffffe000000000 */
#define XNU_L1_LAST 495	/* VM_MAX_KERNEL_ADDRESS 0xfffffffbffffffff */
static void *blob;
/* A root RAM disk (firmware blob): placed in XNU's DRAM after the ADT, /chosen/memory-map RAMDisk, boot-arg rd=md0. */
static char *ramdisk;
/* Extra XNU boot arguments, appended to the built-in command line */
static char *bootargs;
module_param(bootargs, charp, 0444);
/*
 * x86: the SIP (csr) configuration handed to XNU in boot_args (kBootArgsFlagCSRActiveConfig). 0 enforces everything; with the
 * root on a bare BSD memory disk Sandbox's rootless check finds no IOKit entry for the root device and fails every device
 * open (launchd's /dev/null) with EIO. 0x843 = ALLOW_UNTRUSTED_KEXTS | ALLOW_UNRESTRICTED_FS | ALLOW_UNAUTHENTICATED_ROOT |
 * bit 11, the value the OpenCore/QEMU Tahoe prototype booted with.
 */
static unsigned int csr_config = 0x843;
module_param(csr_config, uint, 0444);
module_param(ramdisk, charp, 0444);
static const void *rd_data; static unsigned long rd_size; static void *rd_blob;
/* The static trust cache a bootloader passes (raw trust cache module, e.g. the payload of the OS's StaticTrustCache.img4) */
static char *trustcache;
module_param(trustcache, charp, 0444);
static const void *tc_data; static unsigned long tc_size; static void *tc_blob;
#define TC_SEG_SIZE (tc_size ? tc_size + 8 : 0)	/* trust_cache_offsets_t { num_caches = 1, offsets[1] } + the module */
/*
 * osk=FILE: the 64-byte SMC OSK key (OSK0 then OSK1, as QEMU's applesmc osk=) for DSMOS, which decrypts Apple-protected
 * binaries (loginwindow). User-supplied, never built in and never logged: it goes to /chosen linux64-osk, which the kernel's
 * OSK-only AppleSMC stand-in copies and deletes (apply-linux64-x86.py, linux64_smc_setup). A trailing newline is ignored.
 */
static char *osk;
module_param(osk, charp, 0444);
static unsigned char osk_key[64]; static int osk_ok;
/*
 * The display's framebuffer (boot_args Video, 32 bpp): reserved in the boot data like the RAM disk, so XNU never hands its pages
 * out; XnuDisplay (kexts/XnuDisplay) copies each frame WindowServer swaps into it. fb_width=0 boots without one. A host thread
 * writes it to fb_dump (raw BGRA, fb_width x fb_height) every fb_dump_ms milliseconds when both are set.
 */
static int fb_width = 1280, fb_height = 800;
module_param(fb_width, int, 0444);
module_param(fb_height, int, 0444);
static char *fb_dump;
module_param(fb_dump, charp, 0444);
static int fb_dump_ms = 1000;
module_param(fb_dump_ms, int, 0444);
/* fb_vga=1: show the framebuffer on the VM's display adapter (QEMU's std VGA, PCI 1234:1111, in Bochs VBE mode at
 * fb_width x fb_height x 32): changed rows are copied to its linear framebuffer every fb_vga_ms. QEMU then shows it (VNC). */
static int fb_vga, fb_vga_ms = 30;
module_param(fb_vga, int, 0444);
module_param(fb_vga_ms, int, 0444);

/* XNU's hardware cursor (boot-arg -l64hwcur; LINUX64_CALL_CURSOR): IOFramebuffer gives it to us instead of WindowServer
 * drawing it into the framebuffer, and fb_vga draws it over the picture. Layout = struct linux64_cursor in XNU. */
#define CUR_MAX 128
#define CUR_HDR 24
struct xnu_cursor {
	u32 seq;
	s32 x, y;
	u32 visible, width, height;
	u32 pixels[CUR_MAX * CUR_MAX];	/* ARGB, not premultiplied; 0x00ffffff = invert */
};
static struct xnu_cursor cur;
static unsigned long cur_gen;
static DEFINE_SPINLOCK(cur_lock);
static u64_t fb_off;	/* the framebuffer's offset in the contiguous region (its Linux address: img.region.va + fb_off) */
#define FB_SIZE (fb_width > 0 && fb_height > 0 ? (u64_t)fb_width * fb_height * 4 : 0)
#define BOOT_EXTRA (((rd_size + 0x3fff) & ~0x3fffULL) + ((TC_SEG_SIZE + 0x3fff) & ~0x3fffULL) + ((FB_SIZE + 0x3fff) & ~0x3fffULL))
/* A root disk backed by a host file (an HFS+ image): XNU's memdev md0 in host mode (LINUX64_CALL_RAMDISK_SIZE, _RW). */
static char *hostdisk;
static int hostdisk_rw;
module_param(hostdisk, charp, 0444);
module_param(hostdisk_rw, int, 0444);
static void *hd_file; static fki_u64 hd_size;
/* Console input for XNU's /dev/console: bytes appended to this host file are typed in (LINUX64_CALL_CONSOLE_READ) */
static char *console_in;
module_param(console_in, charp, 0444);
static void *ci_file; static fki_u64 ci_off;
/*
 * Input events for XnuInput (kexts/XnuInput): a host file of 8-byte records {u16 type, u16 code, s32 value} as Linux's evdev
 * (tools/hosted/xnu-input.py appends them); LINUX64_CALL_INPUT_READ reads the whole records written since the load.
 */
static char *input_in;
module_param(input_in, charp, 0444);
static char *keystore;		/* the hosted keystore's file (XnuEAN's EAN blobs): read and written through LINUX64_CALL_KEYSTORE_RW */
module_param(keystore, charp, 0444);
static void *ks_file;
/* The hosted system's block disk (kexts/XnuDisk: IOKit media, e.g. an APFS container), read-write (LINUX64_CALL_DISK_SIZE, _RW) */
static char *disk;
module_param(disk, charp, 0444);
static void *dk_file; static fki_u64 dk_size;
/*
 * What iBoot tells an APFS boot in /chosen: the system volume's UUID (boot-uuid; boot-arg rd=uuid finds the root by it) and
 * the volume group's folder in Preboot (apfs-preboot-uuid: kern.apfsprebootuuid, from which dyld's libignition grafts the
 * boot cryptexes, the OS cryptex with the dyld shared cache, before launchd runs).
 */
static char *boot_uuid, *preboot_uuid;
module_param(boot_uuid, charp, 0444);
module_param(preboot_uuid, charp, 0444);
/*
 * root_uuid: the root volume itself, by its APFS volume UUID, as /chosen root-matching (IOFindBSDRoot takes it before
 * boot-uuid): BSD disk numbers follow probe order and change from boot to boot, and the boot-uuid route waits on APFS to
 * publish boot-uuid-media from its volume group tree, which a disk that never booted on a Mac does not have yet.
 */
static char *root_uuid;
module_param(root_uuid, charp, 0444);
#ifndef CONFIG_X86_64
static char root_matching[256];
#endif
static void *in_file; static fki_u64 in_off;
struct xnu_world xnu_W;

static void logs(const char *s) { fki_log(s, x_strlen(s)); }
static void logs_alert(const char *s) { fki_log_alert(s, x_strlen(s)); }
static void logkv(const char *k, u64_t v)
{
	char buf[96]; char *p = buf;
	while (*k) *p++ = *k++;
	*p++ = ' '; *p++ = '0'; *p++ = 'x';
	for (int i = 60; i >= 0; i -= 4) *p++ = "0123456789abcdef"[(v >> i) & 15];
	*p = 0;
	logs(buf);
}

#ifdef CONFIG_X86_64
/* XNU's first CR3 (see build_x86_bootstrap_cr3): a PML4, a PDPT and up to four PDs (one per GiB below 4 GiB) */
static struct fki_region x86_bs_pml4, x86_bs_pdpt, x86_bs_pd[4];
static struct fki_region x86_hostmap;		/* XNU copies Linux's kernel-half PML4 slots from here (see linux64_hostmap) */

/*
 * x86 XNU's vstart runs on the firmware's identity map and touches physical addresses directly (bzero(physfree), its first
 * page tables) until it installs its own CR3. Under Linux nothing maps them, so give XNU a bootstrap PML4: the identity
 * map of its DRAM block (2 MiB pages, low half) plus Linux's kernel half (the module, the stack and the XNU window all
 * stay reachable). XNU replaces it with its own tables, and the world switch saves/restores whichever CR3 it is using.
 */
static unsigned long xnu_fpu_bytes;	/* the XSAVE area size (CPUID 0xD.0 ECX, at least 4096) */
static void *xnu_fpu_raw;	/* kzalloc block holding xnu_W.xnu_fpu_area */
static int fpu_keep = 1;	/* keep XNU's live vector state across upcalls (0: the old behaviour, for A/B tests) */
module_param(fpu_keep, int, 0444);
static int build_x86_bootstrap_cr3(u64_t phys, u64_t size)
{
	unsigned long long *pml4, *pdpt, *lin;
	unsigned long cr3 = __read_cr3() & PTE_PFN_MASK;
	u64_t a, end = (phys + size + 0x1fffffULL) & ~0x1fffffULL, first = phys & ~0x1fffffULL;
	int err, i;

	if (end > 0x100000000ULL) { logs("xnu: x86 bootstrap map: DRAM is not below 4 GiB"); return -22; }
	err = fki_contig_alloc(4096, &x86_bs_pml4);
	if (err) return err;
	err = fki_contig_alloc(4096, &x86_bs_pdpt);
	if (err) return err;
	pml4 = x86_bs_pml4.va; pdpt = x86_bs_pdpt.va;
	lin = phys_to_virt(cr3);
	for (i = 256; i < 512; i++) pml4[i] = lin[i];		/* Linux's kernel half, XNU window included */
	pml4[0] = x86_bs_pdpt.pa | 3ULL;
	for (a = first; a < end; a += 0x200000ULL) {
		unsigned g = (unsigned)(a >> 30);
		unsigned long long *pd;

		if (!x86_bs_pd[g].va) {
			err = fki_contig_alloc(4096, &x86_bs_pd[g]);
			if (err) return err;
			pdpt[g] = x86_bs_pd[g].pa | 3ULL;
		}
		pd = x86_bs_pd[g].va;
		pd[(a >> 21) & 511] = a | (1ULL << 7) | 3ULL;		/* PS | RW | P */
	}
	/*
	 * XNU will build and load its own PML4, which has neither this module nor Linux's direct map. Publish a copy of Linux's
	 * PML4 and of the PDPT under PML4[511] (kernel text, module area) for XNU to graft in (linux64_hostmap).
	 */
	err = fki_contig_alloc(8192, &x86_hostmap);
	if (err) return err;
	x_memcpy(x86_hostmap.va, lin, 4096);
	x_memcpy((char *)x86_hostmap.va + 4096, phys_to_virt(lin[511] & PTE_PFN_MASK), 4096);
	/* slots XNU claims itself (510 kexts, 509 physmap, 493 double map) must not be in use by Linux's vmalloc/vmemmap */
	for (i = 493; i <= 493; i++)
		if (lin[i]) { logkv("xnu: Linux uses PML4 slot XNU needs for its double map", (u64_t)i); return -16; }
	logkv("xnu: x86 host map page", (u64_t)(unsigned long)x86_hostmap.va);
	{
		void *hs = kzalloc(16384, GFP_KERNEL);

		if (!hs) return -ENOMEM;
		xnu_W.host_stack_top = ((u64_t)(unsigned long)hs + 16384) & ~15ULL;
	}
	{
		/* XSAVE area for XNU's live vector state across upcalls: sized for every feature the CPU has (CPUID 0xD.0 ECX),
		 * whatever XCR0 XNU picks; zeroed (XRSTOR checks the header); 64-byte aligned */
		unsigned int eax = 0xd, ebx, ecx = 0, edx;

		asm volatile("cpuid" : "+a"(eax), "=b"(ebx), "+c"(ecx), "=d"(edx));
		if (fpu_keep) {
			xnu_fpu_raw = kzalloc((ecx > 4096 ? ecx : 4096) + 64, GFP_KERNEL);
			if (!xnu_fpu_raw) return -ENOMEM;
			xnu_W.xnu_fpu_area = ((u64_t)(unsigned long)xnu_fpu_raw + 63) & ~63ULL;
			xnu_fpu_bytes = ecx > 4096 ? ecx : 4096;
			logkv("xnu: XSAVE area for XNU vector state, bytes", (u64_t)(ecx > 4096 ? ecx : 4096));
		}
	}
	xnu_W.xnu_cr3 = x86_bs_pml4.pa;				/* the world switch loads this for the first entry */
	/*
	 * Linux runs with CR4.UMIP; a Mac never does, and macOS userspace executes SIDT to read its CPU number (libmalloc
	 * rack_get_thread_index), which faults #GP under UMIP and kills launchd. XNU's world runs without it.
	 */
	xnu_W.xnu_cr4 = __read_cr4() & ~X86_CR4_UMIP;
	logkv("xnu: x86 bootstrap CR3", x86_bs_pml4.pa);
	return 0;
}
static void free_x86_bootstrap_cr3(void)
{
	int i;

	xnu_W.xnu_fpu_area = 0;
	kfree(xnu_fpu_raw);
	xnu_fpu_raw = NULL;

	for (i = 0; i < 4; i++) if (x86_bs_pd[i].va) fki_contig_free(&x86_bs_pd[i]);
	if (x86_bs_pdpt.va) fki_contig_free(&x86_bs_pdpt);
	if (x86_hostmap.va) fki_contig_free(&x86_hostmap);
	if (x86_bs_pml4.va) fki_contig_free(&x86_bs_pml4);
}
#endif

/* ---- M1 ---- */
typedef unsigned long (*strlen_fn)(const char *);
typedef unsigned int (*crc32_fn)(unsigned int, const void *, unsigned long);

static int run_m1(void)
{
	struct fki_pac_keys saved; unsigned long c;
	c = fki_enter(XNU_KEYS, &saved);
	int n = macho_rebase(&img);
	fki_leave(c, &saved);
	logkv("xnu: threaded fixups applied", (u64_t)n);
	if (n < 0) return n;
	u64_t v = macho_sym(&img, "_version"), sl = macho_sym(&img, "_strlen"), cr = macho_sym(&img, "_crc32");
	if (!v || !sl || !cr) { logs("xnu: symbols missing"); return 0; }
	c = fki_enter(XNU_KEYS, &saved);
	unsigned long len = ((strlen_fn)sl)((const char *)v);
	unsigned int crc = ((crc32_fn)cr)(0, (const void *)v, len);
	fki_leave(c, &saved);
	logs("xnu: XNU code ran inside Linux; XNU's version string:");
	fki_log((const char *)v, len);
	logkv("xnu: strlen(version) computed by XNU", len);
	logkv("xnu: crc32(version) computed by XNU", crc);
	return 0;
}

/* ---- M2a ---- */
static u64_t xnu_slide_dbg;	/* image slide, for the panic stack dump */
#define XNU_FAKE_PHYS 0x800000000ULL	/* XNU's view of the region's first byte */
#define BOOT_LINE 1024

struct boot_args_v2 {			/* pexpert/arm64/boot.h layout */
	unsigned short Revision, Version;
	u64_t virtBase, physBase, memSize, topOfKernelData;
	struct { u64_t v_baseAddr, v_display, v_rowBytes, v_width, v_height, v_depth; } Video;
	unsigned int machineType;
	void *deviceTreeP;
	unsigned int deviceTreeLength;
	char CommandLine[BOOT_LINE];
	u64_t bootFlags, memSizeActual;
};

/* pexpert/pexpert/i386/boot.h: the exact 4096-byte x86 boot_args. */
struct boot_args_x86 {
	u16 Revision, Version;
	u8 efiMode, debugMode;
	u16 flags;
	char CommandLine[BOOT_LINE];
	u32 MemoryMap, MemoryMapSize, MemoryMapDescriptorSize, MemoryMapDescriptorVersion;
	struct { u32 v_baseAddr, v_display, v_rowBytes, v_width, v_height, v_depth; } VideoV1;
	u32 deviceTreeP, deviceTreeLength;
	u32 kaddr, ksize;
	u32 efiRuntimeServicesPageStart, efiRuntimeServicesPageCount;
	u64 efiRuntimeServicesVirtualPageStart;
	u32 efiSystemTable, kslide;
	u32 performanceDataStart, performanceDataSize;
	u32 keyStoreDataStart, keyStoreDataSize;
	u64 bootMemStart, bootMemSize, PhysicalMemorySize, FSBFrequency, pciConfigSpaceBaseAddress;
	u32 pciConfigSpaceStartBusNumber, pciConfigSpaceEndBusNumber, csrActiveConfig, csrCapabilities, boot_SMC_plimit;
	u16 bootProgressMeterStart, bootProgressMeterEnd;
	struct { u32 v_display, v_rowBytes, v_width, v_height, v_depth; u8 v_rotate, v_resv_byte[3];
		u32 v_resv[6]; u64 v_baseAddr; } Video;
	u32 apfsDataStart, apfsDataSize;
	u64 KC_hdrs_vaddr;
	u64 arvRootHashStart, arvRootHashSize, arvManifestStart, arvManifestSize;
	u64 bsARVRootHashStart, bsARVRootHashSize, bsARVManifestStart, bsARVManifestSize;
	u32 __reserved4[692];
};
_Static_assert(sizeof(struct boot_args_x86) == 4096, "x86 boot_args layout");

/*
 * The machine's model (the device tree root's "model", hw.model): user space takes the product type from it
 * (MobileGestalt ProductType), and apsd aborts without one, which holds up login (loginwindow's MDM pre-login check-in
 * waits on apsd). It must have the form of a Mac model identifier.
 */
static char *model = "VirtualMac2,1";	/* Apple's own virtual Mac's model identifier */
module_param(model, charp, 0444);

/* the compressor's limit is in VM pages: 6 GB either way */
static const char *cmdline = "debug=0x8 -v -noprogress serial=0 startup_debug=1";
static const char *cmdline_4k = " vm_compression_limit=1572864";
static const char *cmdline_16k = " vm_compression_limit=393216 linux64_vm16k=1";
/* vm16k=1 (the default): XNU's VM pages are 16 KB, as on a Mac, over the host's 4 KB translation granule (XNU's
 * PAGE_RATIO 4): a quarter of the page faults of 4 KB pages; vm16k=0 gives 4 KB VM pages */
static int vm16k = 1;
module_param(vm16k, int, 0444);


/* Walk XNU's kernel tables (inside its contiguous DRAM) for va and log the descriptors. */
static unsigned long long *tbl_va(u64_t desc)
{
	u64_t pa = desc & 0x0000fffffffff000ULL;
	if (pa < img.region.pa || pa >= img.region.pa + img.region.size) return 0;
	return (unsigned long long *)((char *)img.region.va + (pa - img.region.pa));
}

static void walk_log(const char *what, u64_t va, const unsigned long long *l1)
{
	u64_t d1 = l1[(va >> 30) & 511], d2 = 0, d3 = 0;
	logs(what);
	logkv("xnu:   va", va);
	logkv("xnu:   L1", d1);
	if ((d1 & 3) == 3) {
		unsigned long long *t2 = tbl_va(d1);
		if (!t2) { logs("xnu:   L2 table outside XNU DRAM"); return; }
		d2 = t2[(va >> 21) & 511];
		logkv("xnu:   L2", d2);
		if ((d2 & 3) == 3) {
			unsigned long long *t3 = tbl_va(d2);
			if (!t3) { logs("xnu:   L3 table outside XNU DRAM"); return; }
			d3 = t3[(va >> 12) & 511];
			logkv("xnu:   L3", d3);
		}
	}
}

/*
 * Kernel page faults on XNU addresses, taken in Linux's vectors while XNU runs (XNU's keys and stack live), go to
 * XNU's own linux64_kernel_fault (vm_fault on the kernel map). in_xnu is 0 while host code runs (upcalls, monitor).
 */
static volatile int in_xnu_slot[LINUX64_CPU_SLOTS];
#define in_xnu in_xnu_slot[this_slot()]
static unsigned long (*xnu_kfault)(unsigned long far, unsigned long esr);
static unsigned long (*xnu_kfault_recover)(unsigned long pc, unsigned long far, unsigned long esr);
static unsigned long kfaults;
static unsigned long kfault_moved;	/* kernel faults whose vm_fault came back on another CPU (the monitor's moved=) */

#define XNU_VA_LO 0xffffffe000000000ULL
#define XNU_VA_HI 0xfffffffc00000000ULL
/*
 * A kernel fault XNU's vm_fault should resolve is not resolved here, inside Linux's exception handler (a kprobe: no
 * sleeping, no rescheduling, and a nested fault in it is a missed kprobe and an oops), because vm_fault may page in
 * from disk (a file I/O upcall that lets Linux schedule) or block the thread. The exception instead returns into
 * xnu_fault_tramp (world.S) with every register as it was; the trampoline calls xnu_fault_deferred in XNU's own
 * context, then returns (eret) to the faulting instruction, to the copyio recovery path, or to the abort.
 */
/* each CPU's: the fault handler and the trampoline it returns into run on the same CPU, with nothing between them */
static struct { unsigned long far, esr, pc, pstate; } xnu_deferred_slot[LINUX64_CPU_SLOTS];
#define xnu_deferred xnu_deferred_slot[this_slot()]
extern void xnu_fault_tramp(void);
extern void xnu_world_fault_abort(void);

/*
 * No shadow call stack here: vm_fault may block, and the thread may come back on another CPU, whose Linux task's shadow
 * stack x18 then points into (the return address pushed on the first CPU's would be popped from the second's). XNU never
 * saves x18 per thread, so the register follows the CPU: what this calls pushes and pops on the current CPU's.
 */
#ifdef CONFIG_ARM64
#define XNU_NO_SCS __attribute__((no_sanitize("shadow-call-stack")))
#else
#define XNU_NO_SCS
#endif
unsigned long xnu_fault_deferred(unsigned long *frame) XNU_NO_SCS;
unsigned long xnu_fault_deferred(unsigned long *frame)
{
	unsigned long far = xnu_deferred.far, esr = xnu_deferred.esr, pc = xnu_deferred.pc;
	/* per CPU: with one global record, two CPUs faulting at once reset each other's count, and a CPU looping on one
	 * address never reached the every-64 yield below (it held its Linux CPU, and Linux with it, for good) */
	static unsigned long last_far_slot[LINUX64_CPU_SLOTS], repeats_slot[LINUX64_CPU_SLOTS];
	unsigned s0 = this_slot();
	unsigned long repeats = (far == last_far_slot[s0]) ? repeats_slot[s0] + 1 : 0;
	repeats_slot[s0] = repeats;
	last_far_slot[s0] = far;

	frame[31] = xnu_deferred.pstate;	/* the SPSR the trampoline returns with */
	/*
	 * The same address faulting again is normal (libmalloc's MADV_FREE_REUSABLE clears a page's referenced and
	 * modified state, so each reuse takes one fault). Only report it, rarely, when it looks endless.
	 */
	long kr = xnu_kfault(far, esr);
	if (this_slot() != s0) {
#ifdef CONFIG_ARM64
		/*
		 * vm_fault blocked and the thread came back on another CPU. xnu_fault_tramp's eret restores every register
		 * of the faulting context from frame, x18 included: that would be the first CPU's shadow stack pointer, and
		 * from then on this CPU's upcalls push and pop on the first CPU's Linux task's shadow stack while that CPU
		 * uses it too (corrupted shadow stacks, FPAC in whatever Linux code runs next). x18 follows the CPU.
		 */
		unsigned long x18;

		__asm__ volatile("mov %0, x18" : "=r"(x18));
		frame[18] = x18;
#endif
		kfault_moved++;
	}
	if (kr == 0) {
		if (repeats && (repeats & (repeats - 1)) == 0 && repeats >= 1024) {
			logkv("xnu: one address keeps taking resolved kernel faults, repeats", repeats);
			logkv("xnu:   far", far);
			logkv("xnu:   esr", esr);
			logkv("xnu:   pc ", pc);
			logkv("xnu:   lr ", frame[30]);
		}
		/* a fault loop runs with interrupts masked: let Linux take its interrupts now and then (RCU, network) */
		if ((repeats & 63) == 63)
			xnu_world_upcall(LINUX64_CALL_PREEMPTED, 0, 0);
		return pc;
	}
	/* inside copyin/copyout: the routine's recovery path returns EFAULT to its caller, as XNU's own abort handler does */
	if (xnu_kfault_recover) {
		unsigned long rpc = xnu_kfault_recover(pc, far, esr);
		if (rpc) {
			frame[0] = 14;	/* EFAULT */
			return rpc;
		}
	}
	in_xnu = 0;
	logs("xnu: XNU took a fault vm_fault cannot resolve; ending the run");
	logkv("xnu:   pc ", pc);
	logkv("xnu:   lr ", frame[30]);
	logkv("xnu:   far", far);
	logkv("xnu:   esr", esr);
	return (unsigned long)xnu_world_fault_abort;
}

#ifndef CONFIG_X86_64
static int xnu_fault(unsigned long far, unsigned long esr, void *regs)
{
	if (!in_xnu)
		return 1;
	unsigned long fpc = fki_regs_pc(regs);
	if (far && ((far >= XNU_VA_LO && far < XNU_VA_HI) || far < 0x0001000000000000ULL) && xnu_kfault &&
	    fpc >= XNU_VA_LO && fpc < XNU_VA_HI) {
		kfaults++;
		xnu_deferred.far = far;
		xnu_deferred.esr = esr;
		xnu_deferred.pc = fpc;
		xnu_deferred.pstate = fki_regs_pstate(regs);
		fki_regs_set_pc(regs, (unsigned long)xnu_fault_tramp);
		return 0;
	}
	/*
	 * An XNU fault nothing resolves (a bug, or a NULL dereference): report it and end the run instead of letting Linux
	 * oops with XNU's keys and stack live (which takes the machine with it). The exception returns into
	 * xnu_world_fault_abort, which puts Linux's keys back and leaves through xnu_world_abort.
	 */
	unsigned long pc = fki_regs_pc(regs);
	if (pc < XNU_VA_LO || pc >= XNU_VA_HI)
		return 1;
	/* inside copyin/copyout: the routine's recovery path returns EFAULT to its caller, as XNU's own abort handler does */
	/*
	 * brk #0xff00: XNU's UBSan minimal soft trap (signed overflow). XNU's own exception handler notes it
	 * (ubsan_handle_brk_trap) and resumes after the brk; do the same.
	 */
	if ((esr >> 26) == 0x3c && (esr & 0xffff) == 0xff00) {
		static unsigned long ubsan_traps;
		if (ubsan_traps++ < 8)
			logkv("xnu: UBSan soft trap (signed overflow), resuming; pc", pc);
		fki_regs_set_pc(regs, pc + 4);
		return 0;
	}
	if (xnu_kfault_recover) {
		unsigned long rpc = xnu_kfault_recover(pc, far, esr);
		if (rpc) {
			fki_regs_set_reg(regs, 0, 14);	/* EFAULT */
			fki_regs_set_pc(regs, rpc);
			return 0;
		}
	}
	in_xnu = 0;
	logs("xnu: XNU took a fault it cannot handle; ending the run");
	logkv("xnu:   pc ", pc);
	logkv("xnu:   lr ", fki_regs_lr(regs));
	logkv("xnu:   far", far);
	logkv("xnu:   esr", esr);
	logkv("xnu:   CPU slot", this_slot());
	logkv("xnu:   x0 ", fki_regs_reg(regs, 0));
	logkv("xnu:   x1 ", fki_regs_reg(regs, 1));
	{	/* XNU's frame-pointer chain (return addresses with the kernel's all-ones top in place of their PAC bits) */
		unsigned long *fp = (unsigned long *)fki_regs_reg(regs, 29);
		for (int i = 0; i < 12 && fp && !((unsigned long)fp & 15) && (unsigned long)fp >= XNU_VA_LO &&
		    (unsigned long)fp < XNU_VA_HI; i++) {
			logkv("xnu:   frame", fp[1] | 0xffffff8000000000ul);
			if ((unsigned long *)fp[0] <= fp) break;
			fp = (unsigned long *)fp[0];
		}
	}
	fki_regs_set_pc(regs, (unsigned long)xnu_world_fault_abort);
	return 0;
}

#endif /* !CONFIG_X86_64 */

/* A secondary CPU's host thread: its own world, entered at linux64_cpu_entry(cpu_data); returns when the run ends */
static unsigned long cpu_start_arg[XNU_MAX_CPUS];
static u64_t cpu_start_t0[XNU_MAX_CPUS];	/* host counter at LINUX64_CALL_CPU_START (how long its thread took to run) */
#ifdef CONFIG_X86_64
static void *cpu_world_mem[XNU_MAX_CPUS][2];	/* kzalloc blocks of the secondary save areas: host stack, XSAVE area */
#endif
static int park_secondaries;	/* diagnostics: 1 keeps secondary CPUs out of XNU */
module_param(park_secondaries, int, 0444);
static int cpu_fn(void *arg)
{
	int c = (int)(unsigned long)arg;

	fki_thread_wait(&cpu_start_arg[c]);	/* until XNU starts this CPU (LINUX64_CALL_CPU_START) */
	if (!cpu_start_arg[c])
		return 0;			/* the run ended first: told to stop */
	logkv("xnu: XNU CPU starts on Linux CPU", (u64_t)c);
	logkv("xnu:   its thread ran this many us after the start request", (fki_counter() - cpu_start_t0[c]) * 1000000ULL / fki_counter_frequency());
	if (park_secondaries) {	/* diagnostics: the CPU is asked for but never enters XNU */
		logkv("xnu: secondary CPU parked (park_secondaries)", (u64_t)c);
		cpu_running[c] = 0;
		while (!fki_thread_should_stop())
			fki_msleep(10);
		return 0;
	}
	in_xnu = 1;
	long r = xnu_world_call(a_cpu_entry, cpu_start_arg[c]);
	in_xnu = 0;
	if (!r) logkv("xnu: linux64_cpu_entry returned (unexpected) on CPU", (u64_t)c);
	stop_run = 1;			/* one CPU's run ending (a fatal fault, a stop) ends all of them */
	cpu_running[c] = 0;
	while (!fki_thread_should_stop())	/* kthread_stop() from the module's exit wants the thread alive */
		fki_msleep(10);
	return 0;
}

/*
 * Where the time goes: host-counter ticks spent in each kind of call into the host (the rest of a CPU's time is XNU
 * running, user or kernel). The monitor prints the share of each over its last interval (perf=1).
 */
#define ACCT_N 64
static unsigned long acct_ticks_slot[LINUX64_CPU_SLOTS][ACCT_N], acct_calls_slot[LINUX64_CPU_SLOTS][ACCT_N], acct_disk_slot[LINUX64_CPU_SLOTS];
static int perf;
module_param(perf, int, 0644);
static volatile const unsigned long *xnu_el0_stat;	/* XNU's linux64_el0_stat[cpu][count, ticks][class] */
static inline unsigned acct_bucket(unsigned long call) { return call >= 800 && call < 800 + ACCT_N - 1 ? call - 800 : ACCT_N - 1; }
static inline void acct_add(unsigned long call, u64_t ticks)
{
	unsigned b = acct_bucket(call), s = this_slot();	/* per CPU: no atomics (and none of the compiler's out-of-line ones) */
	acct_ticks_slot[s][b] += ticks;
	acct_calls_slot[s][b]++;
}

/* XNU calls into the host: enum linux64_call (linux64_abi.h); a non-zero return ends the run */
static long xnu_hook_body(unsigned long call, unsigned long a1, unsigned long a2);

#ifdef CONFIG_X86_64
/* Is va mapped in the page tables live in CR3 right now (XNU's, during an upcall)? Every table page is real RAM, so the
 * walk reads them through Linux's direct map. Only used by panic diagnostics. */
static int x86_va_mapped(unsigned long va)
{
	unsigned long e = __read_cr3() & PTE_PFN_MASK;
	static const int shift[4] = { 39, 30, 21, 12 };
	int l;

	for (l = 0; l < 4; l++) {
		e = ((unsigned long *)phys_to_virt(e))[(va >> shift[l]) & 511];
		if (!(e & _PAGE_PRESENT))
			return 0;
		if (l && l < 3 && (e & _PAGE_PSE))
			return 1;
		e &= PTE_PFN_MASK;
	}
	return 1;
}
#endif
#ifdef CONFIG_X86_64
/*
 * A hardware interrupt that reached XNU's IDT (only possible while XNU user code runs with IF=1) was accepted by the CPU
 * there: it is in service at the LAPIC and will not be delivered again. Replay it through Linux's IDT, which is loaded
 * during an upcall, so Linux's own handler runs and EOIs it, as KVM does for external interrupts after a VM exit.
 * `int n` from CPL0 pushes the same frame as a hardware interrupt for n >= 32 (no error code).
 */
static void x86_replay_vector(unsigned long v)
{
	switch (v) {
	case 32: asm volatile("int $32" ::: "memory"); break;
	case 33: asm volatile("int $33" ::: "memory"); break;
	case 34: asm volatile("int $34" ::: "memory"); break;
	case 35: asm volatile("int $35" ::: "memory"); break;
	case 36: asm volatile("int $36" ::: "memory"); break;
	case 37: asm volatile("int $37" ::: "memory"); break;
	case 38: asm volatile("int $38" ::: "memory"); break;
	case 39: asm volatile("int $39" ::: "memory"); break;
	case 40: asm volatile("int $40" ::: "memory"); break;
	case 41: asm volatile("int $41" ::: "memory"); break;
	case 42: asm volatile("int $42" ::: "memory"); break;
	case 43: asm volatile("int $43" ::: "memory"); break;
	case 44: asm volatile("int $44" ::: "memory"); break;
	case 45: asm volatile("int $45" ::: "memory"); break;
	case 46: asm volatile("int $46" ::: "memory"); break;
	case 47: asm volatile("int $47" ::: "memory"); break;
	case 48: asm volatile("int $48" ::: "memory"); break;
	case 49: asm volatile("int $49" ::: "memory"); break;
	case 50: asm volatile("int $50" ::: "memory"); break;
	case 51: asm volatile("int $51" ::: "memory"); break;
	case 52: asm volatile("int $52" ::: "memory"); break;
	case 53: asm volatile("int $53" ::: "memory"); break;
	case 54: asm volatile("int $54" ::: "memory"); break;
	case 55: asm volatile("int $55" ::: "memory"); break;
	case 56: asm volatile("int $56" ::: "memory"); break;
	case 57: asm volatile("int $57" ::: "memory"); break;
	case 58: asm volatile("int $58" ::: "memory"); break;
	case 59: asm volatile("int $59" ::: "memory"); break;
	case 60: asm volatile("int $60" ::: "memory"); break;
	case 61: asm volatile("int $61" ::: "memory"); break;
	case 62: asm volatile("int $62" ::: "memory"); break;
	case 63: asm volatile("int $63" ::: "memory"); break;
	case 64: asm volatile("int $64" ::: "memory"); break;
	case 65: asm volatile("int $65" ::: "memory"); break;
	case 66: asm volatile("int $66" ::: "memory"); break;
	case 67: asm volatile("int $67" ::: "memory"); break;
	case 68: asm volatile("int $68" ::: "memory"); break;
	case 69: asm volatile("int $69" ::: "memory"); break;
	case 70: asm volatile("int $70" ::: "memory"); break;
	case 71: asm volatile("int $71" ::: "memory"); break;
	case 72: asm volatile("int $72" ::: "memory"); break;
	case 73: asm volatile("int $73" ::: "memory"); break;
	case 74: asm volatile("int $74" ::: "memory"); break;
	case 75: asm volatile("int $75" ::: "memory"); break;
	case 76: asm volatile("int $76" ::: "memory"); break;
	case 77: asm volatile("int $77" ::: "memory"); break;
	case 78: asm volatile("int $78" ::: "memory"); break;
	case 79: asm volatile("int $79" ::: "memory"); break;
	case 80: asm volatile("int $80" ::: "memory"); break;
	case 81: asm volatile("int $81" ::: "memory"); break;
	case 82: asm volatile("int $82" ::: "memory"); break;
	case 83: asm volatile("int $83" ::: "memory"); break;
	case 84: asm volatile("int $84" ::: "memory"); break;
	case 85: asm volatile("int $85" ::: "memory"); break;
	case 86: asm volatile("int $86" ::: "memory"); break;
	case 87: asm volatile("int $87" ::: "memory"); break;
	case 88: asm volatile("int $88" ::: "memory"); break;
	case 89: asm volatile("int $89" ::: "memory"); break;
	case 90: asm volatile("int $90" ::: "memory"); break;
	case 91: asm volatile("int $91" ::: "memory"); break;
	case 92: asm volatile("int $92" ::: "memory"); break;
	case 93: asm volatile("int $93" ::: "memory"); break;
	case 94: asm volatile("int $94" ::: "memory"); break;
	case 95: asm volatile("int $95" ::: "memory"); break;
	case 96: asm volatile("int $96" ::: "memory"); break;
	case 97: asm volatile("int $97" ::: "memory"); break;
	case 98: asm volatile("int $98" ::: "memory"); break;
	case 99: asm volatile("int $99" ::: "memory"); break;
	case 100: asm volatile("int $100" ::: "memory"); break;
	case 101: asm volatile("int $101" ::: "memory"); break;
	case 102: asm volatile("int $102" ::: "memory"); break;
	case 103: asm volatile("int $103" ::: "memory"); break;
	case 104: asm volatile("int $104" ::: "memory"); break;
	case 105: asm volatile("int $105" ::: "memory"); break;
	case 106: asm volatile("int $106" ::: "memory"); break;
	case 107: asm volatile("int $107" ::: "memory"); break;
	case 108: asm volatile("int $108" ::: "memory"); break;
	case 109: asm volatile("int $109" ::: "memory"); break;
	case 110: asm volatile("int $110" ::: "memory"); break;
	case 111: asm volatile("int $111" ::: "memory"); break;
	case 112: asm volatile("int $112" ::: "memory"); break;
	case 113: asm volatile("int $113" ::: "memory"); break;
	case 114: asm volatile("int $114" ::: "memory"); break;
	case 115: asm volatile("int $115" ::: "memory"); break;
	case 116: asm volatile("int $116" ::: "memory"); break;
	case 117: asm volatile("int $117" ::: "memory"); break;
	case 118: asm volatile("int $118" ::: "memory"); break;
	case 119: asm volatile("int $119" ::: "memory"); break;
	case 120: asm volatile("int $120" ::: "memory"); break;
	case 121: asm volatile("int $121" ::: "memory"); break;
	case 122: asm volatile("int $122" ::: "memory"); break;
	case 123: asm volatile("int $123" ::: "memory"); break;
	case 124: asm volatile("int $124" ::: "memory"); break;
	case 125: asm volatile("int $125" ::: "memory"); break;
	case 126: asm volatile("int $126" ::: "memory"); break;
	case 127: asm volatile("int $127" ::: "memory"); break;
	case 128: asm volatile("int $128" ::: "memory"); break;
	case 129: asm volatile("int $129" ::: "memory"); break;
	case 130: asm volatile("int $130" ::: "memory"); break;
	case 131: asm volatile("int $131" ::: "memory"); break;
	case 132: asm volatile("int $132" ::: "memory"); break;
	case 133: asm volatile("int $133" ::: "memory"); break;
	case 134: asm volatile("int $134" ::: "memory"); break;
	case 135: asm volatile("int $135" ::: "memory"); break;
	case 136: asm volatile("int $136" ::: "memory"); break;
	case 137: asm volatile("int $137" ::: "memory"); break;
	case 138: asm volatile("int $138" ::: "memory"); break;
	case 139: asm volatile("int $139" ::: "memory"); break;
	case 140: asm volatile("int $140" ::: "memory"); break;
	case 141: asm volatile("int $141" ::: "memory"); break;
	case 142: asm volatile("int $142" ::: "memory"); break;
	case 143: asm volatile("int $143" ::: "memory"); break;
	case 144: asm volatile("int $144" ::: "memory"); break;
	case 145: asm volatile("int $145" ::: "memory"); break;
	case 146: asm volatile("int $146" ::: "memory"); break;
	case 147: asm volatile("int $147" ::: "memory"); break;
	case 148: asm volatile("int $148" ::: "memory"); break;
	case 149: asm volatile("int $149" ::: "memory"); break;
	case 150: asm volatile("int $150" ::: "memory"); break;
	case 151: asm volatile("int $151" ::: "memory"); break;
	case 152: asm volatile("int $152" ::: "memory"); break;
	case 153: asm volatile("int $153" ::: "memory"); break;
	case 154: asm volatile("int $154" ::: "memory"); break;
	case 155: asm volatile("int $155" ::: "memory"); break;
	case 156: asm volatile("int $156" ::: "memory"); break;
	case 157: asm volatile("int $157" ::: "memory"); break;
	case 158: asm volatile("int $158" ::: "memory"); break;
	case 159: asm volatile("int $159" ::: "memory"); break;
	case 160: asm volatile("int $160" ::: "memory"); break;
	case 161: asm volatile("int $161" ::: "memory"); break;
	case 162: asm volatile("int $162" ::: "memory"); break;
	case 163: asm volatile("int $163" ::: "memory"); break;
	case 164: asm volatile("int $164" ::: "memory"); break;
	case 165: asm volatile("int $165" ::: "memory"); break;
	case 166: asm volatile("int $166" ::: "memory"); break;
	case 167: asm volatile("int $167" ::: "memory"); break;
	case 168: asm volatile("int $168" ::: "memory"); break;
	case 169: asm volatile("int $169" ::: "memory"); break;
	case 170: asm volatile("int $170" ::: "memory"); break;
	case 171: asm volatile("int $171" ::: "memory"); break;
	case 172: asm volatile("int $172" ::: "memory"); break;
	case 173: asm volatile("int $173" ::: "memory"); break;
	case 174: asm volatile("int $174" ::: "memory"); break;
	case 175: asm volatile("int $175" ::: "memory"); break;
	case 176: asm volatile("int $176" ::: "memory"); break;
	case 177: asm volatile("int $177" ::: "memory"); break;
	case 178: asm volatile("int $178" ::: "memory"); break;
	case 179: asm volatile("int $179" ::: "memory"); break;
	case 180: asm volatile("int $180" ::: "memory"); break;
	case 181: asm volatile("int $181" ::: "memory"); break;
	case 182: asm volatile("int $182" ::: "memory"); break;
	case 183: asm volatile("int $183" ::: "memory"); break;
	case 184: asm volatile("int $184" ::: "memory"); break;
	case 185: asm volatile("int $185" ::: "memory"); break;
	case 186: asm volatile("int $186" ::: "memory"); break;
	case 187: asm volatile("int $187" ::: "memory"); break;
	case 188: asm volatile("int $188" ::: "memory"); break;
	case 189: asm volatile("int $189" ::: "memory"); break;
	case 190: asm volatile("int $190" ::: "memory"); break;
	case 191: asm volatile("int $191" ::: "memory"); break;
	case 192: asm volatile("int $192" ::: "memory"); break;
	case 193: asm volatile("int $193" ::: "memory"); break;
	case 194: asm volatile("int $194" ::: "memory"); break;
	case 195: asm volatile("int $195" ::: "memory"); break;
	case 196: asm volatile("int $196" ::: "memory"); break;
	case 197: asm volatile("int $197" ::: "memory"); break;
	case 198: asm volatile("int $198" ::: "memory"); break;
	case 199: asm volatile("int $199" ::: "memory"); break;
	case 200: asm volatile("int $200" ::: "memory"); break;
	case 201: asm volatile("int $201" ::: "memory"); break;
	case 202: asm volatile("int $202" ::: "memory"); break;
	case 203: asm volatile("int $203" ::: "memory"); break;
	case 204: asm volatile("int $204" ::: "memory"); break;
	case 205: asm volatile("int $205" ::: "memory"); break;
	case 206: asm volatile("int $206" ::: "memory"); break;
	case 207: asm volatile("int $207" ::: "memory"); break;
	case 208: asm volatile("int $208" ::: "memory"); break;
	case 209: asm volatile("int $209" ::: "memory"); break;
	case 210: asm volatile("int $210" ::: "memory"); break;
	case 211: asm volatile("int $211" ::: "memory"); break;
	case 212: asm volatile("int $212" ::: "memory"); break;
	case 213: asm volatile("int $213" ::: "memory"); break;
	case 214: asm volatile("int $214" ::: "memory"); break;
	case 215: asm volatile("int $215" ::: "memory"); break;
	case 216: asm volatile("int $216" ::: "memory"); break;
	case 217: asm volatile("int $217" ::: "memory"); break;
	case 218: asm volatile("int $218" ::: "memory"); break;
	case 219: asm volatile("int $219" ::: "memory"); break;
	case 220: asm volatile("int $220" ::: "memory"); break;
	case 221: asm volatile("int $221" ::: "memory"); break;
	case 222: asm volatile("int $222" ::: "memory"); break;
	case 223: asm volatile("int $223" ::: "memory"); break;
	case 224: asm volatile("int $224" ::: "memory"); break;
	case 225: asm volatile("int $225" ::: "memory"); break;
	case 226: asm volatile("int $226" ::: "memory"); break;
	case 227: asm volatile("int $227" ::: "memory"); break;
	case 228: asm volatile("int $228" ::: "memory"); break;
	case 229: asm volatile("int $229" ::: "memory"); break;
	case 230: asm volatile("int $230" ::: "memory"); break;
	case 231: asm volatile("int $231" ::: "memory"); break;
	case 232: asm volatile("int $232" ::: "memory"); break;
	case 233: asm volatile("int $233" ::: "memory"); break;
	case 234: asm volatile("int $234" ::: "memory"); break;
	case 235: asm volatile("int $235" ::: "memory"); break;
	case 236: asm volatile("int $236" ::: "memory"); break;
	case 237: asm volatile("int $237" ::: "memory"); break;
	case 238: asm volatile("int $238" ::: "memory"); break;
	case 239: asm volatile("int $239" ::: "memory"); break;
	case 240: asm volatile("int $240" ::: "memory"); break;
	case 241: asm volatile("int $241" ::: "memory"); break;
	case 242: asm volatile("int $242" ::: "memory"); break;
	case 243: asm volatile("int $243" ::: "memory"); break;
	case 244: asm volatile("int $244" ::: "memory"); break;
	case 245: asm volatile("int $245" ::: "memory"); break;
	case 246: asm volatile("int $246" ::: "memory"); break;
	case 247: asm volatile("int $247" ::: "memory"); break;
	case 248: asm volatile("int $248" ::: "memory"); break;
	case 249: asm volatile("int $249" ::: "memory"); break;
	case 250: asm volatile("int $250" ::: "memory"); break;
	case 251: asm volatile("int $251" ::: "memory"); break;
	case 252: asm volatile("int $252" ::: "memory"); break;
	case 253: asm volatile("int $253" ::: "memory"); break;
	case 254: asm volatile("int $254" ::: "memory"); break;
	case 255: asm volatile("int $255" ::: "memory"); break;
	default: break;
	}
}
#endif
#ifdef CONFIG_X86_64
/* debugging the XSAVE area kept across upcalls: what XRSTOR checks (XSTATE_BV within XCR0, header bytes 520..575 zero,
 * MXCSR reserved bits clear); logs the first few bad states with where they were seen */
static void fpu_area_check(const char *when, unsigned long call)
{
	static int told;
	const unsigned char *a = (const unsigned char *)(unsigned long)xnu_W.xnu_fpu_area;
	u64_t bv;
	unsigned int mx;
	int i, bad = 0;

	if (!a || !xnu_W.xnu_fpu_live || told >= 6)
		return;
	bv = *(const u64_t *)(a + 512);
	mx = *(const unsigned int *)(a + 24);
	for (i = 520; i < 576; i++)
		if (a[i]) bad |= 1;
	if (bv & ~xnu_W.xnu_xcr0) bad |= 2;
	if (mx & 0xffff0000u) bad |= 4;
	if (!bad)
		return;
	told++;
	logs(when);
	logkv("xnu:   fpu area bad bits", (u64_t)bad);
	logkv("xnu:   call", call);
	logkv("xnu:   XSTATE_BV", bv);
	logkv("xnu:   XCOMP_BV", *(const u64_t *)(a + 520));
	logkv("xnu:   header 528", *(const u64_t *)(a + 528));
	logkv("xnu:   MXCSR", mx);
	logkv("xnu:   xnu xcr0", xnu_W.xnu_xcr0);
}
#endif
/* each CPU's host calls so far, the last one's number, and whether it is inside one: the monitor's silent-CPU check */
static unsigned long upcalls_slot[LINUX64_CPU_SLOTS], last_call_slot[LINUX64_CPU_SLOTS];
static volatile int in_call_slot[LINUX64_CPU_SLOTS];
static char *put_dec(char *p, unsigned long v);
static void put_str(char **p, const char *s);
static volatile u64_t call_t0_slot[LINUX64_CPU_SLOTS];	/* host counter when this CPU entered its current host call */
long xnu_hook(unsigned long call, unsigned long a1, unsigned long a2)
{
	unsigned in_s = this_slot();	/* the thread is bound to its CPU while in the host */
	upcalls_slot[in_s]++;
	last_call_slot[in_s] = call;
#ifdef CONFIG_ARM64
	{
		/* debugging: an XNU stack Linux's overflow check would reject (bit 14 of sp set) */
		static int told;
		unsigned long sp;

		__asm__ volatile("mov %0, sp" : "=r"(sp));
		if ((sp & 0x4000) && told < 3) {
			told++;
			logkv("xnu: upcall on an XNU stack with sp bit 14 set, sp", sp);
			logkv("xnu:   call", call);
		}
	}
#endif
#ifdef CONFIG_X86_64
	x86_sys_msrs_to_linux(in_s);
#endif
	in_xnu = 0;
	if (*(volatile int *)&stop_run) {	/* the host asked the run to end (scripts/xnulinux-boot.sh stop): XNU is abandoned here */
		logs("xnu: run stopped by the host (stop_run)");
		return 1;
	}
	u64_t t0 = fki_counter();
	call_t0_slot[in_s] = t0;
	in_call_slot[in_s] = 1;
#ifdef CONFIG_X86_64
	fpu_area_check("xnu: XSAVE area bad right after the upcall's XSAVE", call);
#endif
	long r = xnu_hook_body(call, a1, a2);
#ifdef CONFIG_X86_64
	fpu_area_check("xnu: XSAVE area bad after the hook ran", call);
#endif
	in_call_slot[in_s] = 0;
	acct_add(call, fki_counter() - t0);
	if (!r) in_xnu = 1;
#ifdef CONFIG_X86_64
	if (!r) x86_sys_msrs_to_xnu(in_s);	/* resuming XNU (non-zero: the run ends; xnu_world_call puts Linux's back) */
#endif
	return r;
}

/* several XNU CPUs can be in the host at once: the console and input files' offsets and the console line buffer are shared */
static DEFINE_MUTEX(io_lock);

static long xnu_hook_body(unsigned long call, unsigned long a1, unsigned long a2)
{
	if (call == LINUX64_CALL_CONSOLE_READ) {		/* console input: new bytes of console_in */
		struct linux64_buf_req *q = (struct linux64_buf_req *)a1;
		if (!q) return 0;
		q->result = 0;
		mutex_lock(&io_lock);
		if (ci_file) {
			long n = fki_file_rw(ci_file, 0, q->buf, (unsigned long)q->len, ci_off);
			if (n > 0) { ci_off += n; q->result = n; }
		}
		mutex_unlock(&io_lock);
		return 0;
	}
	if (call == LINUX64_CALL_INPUT_READ) {		/* input events: whole 8-byte records of input_in, into q->buf */
		struct linux64_buf_req *q = (struct linux64_buf_req *)a1;
		if (!q) return 0;
		q->result = 0;
		mutex_lock(&io_lock);
		if (in_file && q->len >= 8) {
			long n = fki_file_rw(in_file, 0, q->buf, (unsigned long)(q->len & ~7ULL), in_off);
			if (n > 0) { n &= ~7L; in_off += n; q->result = n; }
		}
		mutex_unlock(&io_lock);
		return 0;
	}
	if (call == LINUX64_CALL_NET_SEND || call == LINUX64_CALL_NET_RECV) {	/* XNU's Ethernet link: one frame each way */
		struct linux64_buf_req *q = (struct linux64_buf_req *)a1;
		if (!q) return 0;
		q->result = call == LINUX64_CALL_NET_SEND ? fki_net_send(q->buf, (unsigned long)q->len) : fki_net_recv(q->buf, (unsigned long)q->len);
		return 0;
	}
	if (call == LINUX64_CALL_WALLCLOCK) {		/* the host's wall clock for XNU's calendar: a1 -> u64[2] {seconds, nanoseconds} UTC */
		if (a1) fki_realtime(&((fki_u64 *)a1)[0], &((fki_u64 *)a1)[1]);
		return 0;
	}
	if (call == LINUX64_CALL_CURSOR) {	/* XNU's hardware cursor changed: a2 bytes of it at a1 (0 = may we draw one?) */
		unsigned long flags;

		if (!fb_vga || !a1 || (a2 && a2 != CUR_HDR && a2 != sizeof(struct xnu_cursor)))
			return 1;
		if (a2) {
			spin_lock_irqsave(&cur_lock, flags);
			memcpy(&cur, (const void *)a1, a2);
			cur_gen++;
			spin_unlock_irqrestore(&cur_lock, flags);
		}
		return 0;
	}
	if (call == LINUX64_CALL_RANDOM) {	/* a1: a2 bytes from Linux's generator */
		if (a1) fki_random((void *)a1, a2);
		return 0;
	}
	if (call == LINUX64_CALL_HOSTCALL) {		/* host call: q->result = the reply's length or -errno */
		struct linux64_hostcall_req *q = (struct linux64_hostcall_req *)a1;
		if (q) q->result = fki_hostcall(q->req, (unsigned long)q->len, q->reply, (unsigned long)q->max);
		return 0;
	}
	if (call == LINUX64_CALL_DISK_SIZE) {		/* the block disk's size in bytes into *a1, 0 when there is none */
		if (a1) *(u64_t *)a1 = dk_file ? dk_size : 0;
		return 0;
	}
	if (call == LINUX64_CALL_DISK_RW) {		/* block disk I/O: q->result = bytes moved or -errno */
		struct linux64_rw_req *q = (struct linux64_rw_req *)a1;
		if (q) q->result = dk_file ? fki_file_rw(dk_file, (int)q->write, q->buf, (unsigned long)q->len, q->off) : -6;
		if (q && q->result > 0) acct_disk_slot[this_slot()] += (unsigned long)q->result;
		return 0;
	}
	if (call == LINUX64_CALL_KEYSTORE_RW) {		/* the keystore file: q->result = bytes moved or -errno */
		struct linux64_rw_req *q = (struct linux64_rw_req *)a1;
		if (!q) return 0;
		q->result = ks_file ? fki_file_rw(ks_file, (int)q->write, q->buf, (unsigned long)q->len, q->off) : -6;
		return 0;
	}
	if (call == LINUX64_CALL_RAMDISK_SIZE) {		/* host disk size in bytes into *a1, 0 when there is none */
		if (a1) *(u64_t *)a1 = hd_file ? hd_size : 0;
		return 0;
	}
	if (call == LINUX64_CALL_RAMDISK_RW) {		/* host disk I/O: q->result = bytes moved or -errno */
		struct linux64_rw_req *q = (struct linux64_rw_req *)a1;
		if (!q) return 0;
		if (!hd_file) q->result = -6;
		else if (q->write && !hostdisk_rw) q->result = -30;
		else q->result = fki_file_rw(hd_file, (int)q->write, q->buf, (unsigned long)q->len, q->off);
		return 0;
	}
	if (call == LINUX64_CALL_RAMDISK_SYNC) {		/* XNU sync(2) / DKIOCSYNCHRONIZE: the host disk's dirty pages to stable storage */
		if (hd_file && hostdisk_rw) (void)fki_file_sync(hd_file);
		return 0;
	}
	if (call == LINUX64_CALL_CONSOLE_WRITE) {		/* XNU console bytes (/dev/console): line-buffered into the host log */
		static char line[1000]; static unsigned n;
		const char *b = (const char *)a1; unsigned long i;
		mutex_lock(&io_lock);
		for (i = 0; b && i < a2; i++) {
			char c = b[i];
			if (c == '\r') continue;
			if (c != '\n') line[n++] = c;
			if (c == '\n' || n == sizeof(line) - 1) {
				static char m[1024]; unsigned j = 0, k;
				const char *p = "darwin console: ";
				while (*p) m[j++] = *p++;
				for (k = 0; k < n; k++) m[j++] = line[k];
				m[j] = 0;
				/* quiet_console: launchd's and AppleImage4's chatter (thousands of lines a second) stays out */
				if (!(quiet_console && quiet_line(line, n)))
					logs(m);
				n = 0;
			}
		}
		/* a prompt (a write that ends in "# ", "$ " or "> " without a newline): show it now */
		if (n >= 2 && line[n - 1] == ' ' && (line[n - 2] == '#' || line[n - 2] == '$' || line[n - 2] == '>')) {
			static char m[1024]; unsigned j = 0, k;
			const char *p = "darwin console: ";
			while (*p) m[j++] = *p++;
			for (k = 0; k < n; k++) m[j++] = line[k];
			m[j] = 0; n = 0;
			logs(m);
		}
		mutex_unlock(&io_lock);
		return 0;
	}
	if (call == LINUX64_CALL_KPRINTF) {		/* XNU kprintf */
		char m[260]; const char *f = (const char *)a1; unsigned i = 0, j = 0;
		m[j++] = 'x'; m[j++] = 'n'; m[j++] = 'u'; m[j++] = ']'; m[j++] = ' ';
		while (f && f[i] && j < sizeof(m) - 1) { if (f[i] != '\n') m[j++] = f[i]; i++; }
		m[j] = 0;
		/* the per-entry startup trace is thousands of lines: count it, do not print it */
		if (!(f && !x_strncmp(f, "kernel_startup_initialize_upto[", 31)) && !(quiet_console && quiet_line(m + 5, j - 5)))
			logs(m);
		if (kmax && ++kcount >= kmax) { logs("xnu: kprintf budget reached"); return 1; }
		return 0;
	}
	if (call == LINUX64_CALL_KERNEL_TABLES && window_l1) {	/* install XNU's kernel L1 entries (the kernel VA range only) */
		/*
		 * XNU's L1 table (cpu_tte) is read through the bootstrap window, and installing XNU's entry for the window's
		 * own slot replaces that window: XNU's tables need not map cpu_tte at this stage (L3 0 here), so the rest of
		 * the table is read from a copy taken first, never through the slot being replaced (it faulted in Linux's
		 * context, an oops, whenever the TLB no longer held the bootstrap entry).
		 */
		static unsigned long long tte[512];
		x_memcpy(tte, (const void *)a1, sizeof(tte));
		walk_log("xnu: XNU table walk for arm_init (text)", diag_va[0], tte);
		walk_log("xnu: XNU table walk for the Mach-O header", diag_va[1], tte);
		walk_log("xnu: XNU table walk for boot args", diag_va[2], tte);
		walk_log("xnu: XNU table walk for the cpu_tte page", a1, tte);
		int n = 0, last = -1;
		for (int i = XNU_L1_FIRST; i <= XNU_L1_LAST; i++) {
			if (!(tte[i] & 1)) continue;
			if (window_l1[i] && &window_l1[i] != window_slot) { logkv("xnu: L1 slot in use by Linux, refusing:", i); return 1; }
			window_l1[i] = tte[i]; window_owned[i] = 1; n++; last = i;
		}
		if (last >= 0) fki_window_set(&window_l1[last], tte[last]);	/* barrier + TLB flush */
		logkv("xnu: XNU L1 entries installed", n);
		/* Touch XNU memory through XNU's own tables now (Linux context: a fault here is a readable oops). */
		logkv("xnu: probe text word", *(volatile unsigned int *)diag_va[0]);
		logkv("xnu: probe Mach-O magic", *(volatile unsigned int *)diag_va[1]);
		logkv("xnu: probe boot args Version", ((volatile struct boot_args_v2 *)diag_va[2])->Version);
		logkv("xnu: probe ADT word", *(volatile unsigned int *)diag_va[3]);
		if (diag_va[4]) { volatile unsigned int *pc = (void *)diag_va[4]; unsigned v = *pc; *pc = v; logkv("xnu: probe port_crumb (rw)", v); }
		if (diag_va[5]) { unsigned long l = ((unsigned long (*)(const char *))diag_va[5])("xnulinux"); logkv("xnu: probe exec strlen through XNU tables", l); }
		logs("xnu: probes done");
	}
	if (call == LINUX64_CALL_PREEMPTED) {		/* XNU busy: a host IRQ preempted its user code; let Linux handle it */
#ifdef CONFIG_X86_64
		if (a1 > 1) {	/* x86: an NMI (XNU's kernel runs with IF clear) found XNU's kernel at a1 = u64 {rip, rbp, rsp} */
			static unsigned long knmis;
			knmis++;
			if ((knmis & (knmis - 1)) == 0) {
				unsigned long at[3] = { 0, 0, 0 }, fp, fr[2];
				int n;

				if (fki_read_nofault(at, (const void *)a1, sizeof(at)))
					at[0] = at[1] = 0;
				logkv("xnu: NMI in XNU's kernel (an XNU CPU stuck with interrupts off?), count", knmis);
				logkv("xnu:   interrupted RIP", at[0]);
				logkv("xnu:   rsp", at[2]);
				/* the frame-pointer chain: the host script symbolizes with the image slide */
				for (fp = at[1], n = 0; n < 16 && fp >= 0xffffff8000000000UL && !(fp & 7); n++, fp = fr[0]) {
					if (fki_read_nofault(fr, (const void *)fp, sizeof(fr)))
						break;
					logkv("xnu:   caller", fr[1]);
					if (fr[0] <= fp)	/* the chain only goes up the stack */
						break;
				}
			}
		}
		x86_replay_vector(a2);		/* a2 = the vector XNU's IDT took (x86 only) */
#endif
		fki_yield();
		return 0;
	}
	if (call == LINUX64_CALL_IDLE) {		/* XNU idle: let Linux run until XNU's next timer deadline */
		static unsigned long idles;
		idles++;
		if ((idles & (idles - 1)) == 0) logkv("xnu: XNU idle, count", idles);
		if (!a1)		/* a timer is due: only let Linux take its interrupts */
			fki_yield();
		else {			/* sleep until XNU's next timer, at most 20 ms (XNU's devices are polled from its timers) */
			u64_t ns = a1 < 20000000ULL ? a1 : 20000000ULL;
			fki_idle_until(fki_counter() + ns * fki_counter_frequency() / 1000000000ULL, ns,
			    (const volatile unsigned int *)a2);
		}
		return idle_max && idles >= (unsigned long)idle_max;
	}
	if (call == LINUX64_CALL_ASSERT) {		/* XNU assert() failed */
		const struct linux64_assert_info *a = (const void *)a1;
		char m[240]; unsigned j = 0, i;
		const char *parts[3] = { "xnu: XNU assert failed: ", a->file, ": " };
		for (int p = 0; p < 3; p++)
			for (i = 0; parts[p] && parts[p][i] && j < sizeof(m) - 1; i++) m[j++] = parts[p][i];
		for (i = 0; a->expr && a->expr[i] && j < sizeof(m) - 1; i++) m[j++] = a->expr[i];
		m[j] = 0;
		logs(m);
		logkv("xnu:   at line", a->line);
		return assert_fatal;
	}
	if (call == LINUX64_CALL_USER_ENTER) {		/* the first entry into user space (linux64_el0_run follows) */
		logkv("xnu: XNU enters user space (EL0); user pc", a1);
		return 0;
	}
	if (call == LINUX64_CALL_PANIC) {
		static char m[2000]; const char *f = (const char *)a1; unsigned i = 0;
		while (f && f[i] && i < sizeof(m) - 1) { m[i] = f[i]; i++; }
		m[i] = 0;
		logs_alert("xnu: XNU panic:");
		logs_alert(m);
		logkv("xnu: panic on Linux CPU", (u64_t)this_slot());
		for (int c = 0; c < cpus; c++) {	/* where every XNU CPU is: its last host call, inside it or not, for how long */
			unsigned sl = LINUX64_CPU_SLOT(cpu_mpidr[c]);
			char ab[200]; char *q = ab;
			put_str(&q, "xnu:   XNU CPU "); q = put_dec(q, (unsigned long)c);
			put_str(&q, " last host call "); q = put_dec(q, last_call_slot[sl]);
			put_str(&q, in_call_slot[sl] ? " (inside it for " : " (back in XNU; entered it ");
			q = put_dec(q, (unsigned long)((fki_counter() - call_t0_slot[sl]) * 1000ULL / fki_counter_frequency()));
			put_str(&q, in_call_slot[sl] ? " ms)" : " ms ago)");
			put_str(&q, " upcalls "); q = put_dec(q, upcalls_slot[sl]);
			*q = 0;
			logs(ab);
		}
		logkv("xnu: panic caller", a2);
#ifdef CONFIG_X86_64
		{	/* x86: the frame-pointer chain is often broken by frameless leaf routines; list every word on this stack that points
			 * into the kernel image (the host script symbolizes them with the slide printed here) */
			unsigned long *sp = __builtin_frame_address(0);
			unsigned long end = (((unsigned long)sp >> 14) + 1) << 14, n = 0;	/* to the top of the 16 KiB kernel stack */
			unsigned long *first;
			{	/* the trapped context's RSP is in the message ("RSP: 0x...."): scan that thread stack instead */
				unsigned long fr = 0; unsigned k;

				for (k = 0; m[k] && k + 7 < sizeof(m); k++)
					if (m[k] == 'R' && m[k+1] == 'S' && m[k+2] == 'P' && m[k+3] == ':' && m[k+5] == '0' && m[k+6] == 'x') {
						for (k += 7; (m[k] >= '0' && m[k] <= '9') || (m[k] >= 'a' && m[k] <= 'f'); k++)
							fr = fr * 16 + (m[k] <= '9' ? m[k] - '0' : m[k] - 'a' + 10);
						break;
					}
				if (fr >> 48 == 0xffff) {
					sp = (unsigned long *)(fr & ~7ul);
					end = (fr + 0x1000) < (((fr >> 14) + 1) << 14) ? (fr + 0x1000) : (((fr >> 14) + 1) << 14);
					logkv("xnu: scanning trapped stack from", fr);
				}
			}

			logkv("xnu: image slide", xnu_slide_dbg);
			first = sp;
			for (; (unsigned long)sp < end && n < 240; sp++) {
				unsigned long v;
				/* A stack ends at a guard page under XNU's CR3: a plain read past the live page oopsed Linux. Check each
				 * page in the live page tables before touching it; stop at the first unmapped one. */
				if ((sp == first || !((unsigned long)sp & 0xfff)) && !x86_va_mapped((unsigned long)sp)) {
					logkv("xnu: stack scan stopped (unmapped) at", (unsigned long)sp);
					break;
				}
				v = *sp;
				if (v >= 0xffffff8000100000ul + xnu_slide_dbg && v < 0xffffff8000100000ul + xnu_slide_dbg + 0x5000000ul) { logkv("xnu: stk", v); n++; }
			}
		}
#endif
		{	/* the frame-pointer chain from here through XNU's frames (the hook runs on XNU's stack); return addresses
			 * with their pointer-authentication bits replaced by the kernel's all-ones top */
			unsigned long *fp = __builtin_frame_address(0);
			for (i = 0; i < 24 && fp && !((unsigned long)fp & 15) && (unsigned long)fp >> 48 == 0xffff; i++) {
				unsigned long lr = fp[1] | 0xffffff8000000000ul;
				logkv("xnu:   frame", lr);
				if ((unsigned long *)fp[0] <= fp) break;
				fp = (unsigned long *)fp[0];
			}
		}
		return 1;
	}
	if (call == LINUX64_CALL_CPU_START) {	/* start XNU's CPU of MPIDR a1 at linux64_cpu_entry(a2), asynchronously */
		int c = linux_cpu_of_slot[LINUX64_CPU_SLOT(a1)];
		logkv("xnu: XNU asks to start its CPU on Linux CPU", (u64_t)c);
		/* its thread was made before XNU ran (an upcall runs with preemption off: no thread creation here) */
		if (c <= 0 || c >= cpus || !cpu_thread[c] || !a2 || cpu_start_arg[c]) {
			logkv("xnu: XNU asked to start a CPU it was not given, MPIDR", a1);
			return 0;
		}
#ifdef CONFIG_X86_64
		/* its first entry runs on the starting CPU's XNU page tables (the kernel half is shared; vstart's AP path then
		 * loads IdlePML4) with XNU's CR4 */
		worlds[c].xnu_cr3 = xnu_worlds[this_slot()]->xnu_cr3;
		worlds[c].xnu_cr4 = xnu_worlds[this_slot()]->xnu_cr4;
#endif
		cpu_running[c] = 1;
		cpu_start_t0[c] = fki_counter();
		WRITE_ONCE(cpu_start_arg[c], a2);
		fki_thread_wake(cpu_thread[c]);
		return 0;
	}
	if (call == LINUX64_CALL_IPI) {		/* XNU's CPU of MPIDR a1 has an IPI pending: make it look */
		int c = linux_cpu_of_slot[LINUX64_CPU_SLOT(a1)];
		if (c >= 0)
			fki_kick_cpu(c);
		return 0;
	}
	if (call == LINUX64_CALL_KERNEL_TABLES)
		return 0;
	{	/* a call this module does not know (an XNU built against a newer linux64_abi.h): say so once, go on */
		static unsigned long told;
		if (told != call) { told = call; logkv("xnu: unknown call from XNU", call); }
	}
	return 0;
}

/*
 * Boot handoff. The XNU "DRAM" region is described by (virtBase, physBase, size): XNU sees base_va as the
 * kernel virtual address of physBase. The image's vmlow sits at base_va + image_off.
 */
#ifndef CONFIG_X86_64
static struct boot_args_v2 *build_boot(unsigned char *base_va, u64_t phys, u64_t size, u64_t image_off, u64_t image_size)
{
	u64_t off_args = (image_off + image_size + 0x3fff) & ~0x3fffULL;
	struct boot_args_v2 *ba = (void *)(base_va + off_args);
	u64_t off_dt = off_args + 0x4000;
	struct adt a;
	static unsigned char seed[256];

	fki_random(seed, sizeof(seed));
	/*
	 * XNU identifies its CPUs by MPIDR: its CPU 0 runs here, bound to Linux CPU 0; CPUs 1 .. cpus-1 are Linux's of the
	 * same numbers, started when XNU asks (LINUX64_CALL_CPU_START). Their slots in the per-CPU arrays must differ.
	 */
	int berr = fki_bind_cpu(0);
	if (berr) { logkv("xnu: cannot bind to cpu0, err", (u64_t)berr); return 0; }
	if (cpus < 1) cpus = 1;
	if (cpus > XNU_MAX_CPUS) cpus = XNU_MAX_CPUS;
	if (cpus > fki_num_cpus()) cpus = fki_num_cpus();
	for (int i = 0; i < LINUX64_CPU_SLOTS; i++) linux_cpu_of_slot[i] = -1;
	for (int c = 0; c < cpus; c++) {
		fki_u64 m = 0;
		if (fki_cpu_mpidr(c, &m) || linux_cpu_of_slot[LINUX64_CPU_SLOT(m)] >= 0) {
			logkv("xnu: no distinct MPIDR slot for Linux CPU, using CPUs below it:", (u64_t)c);
			cpus = c;
			break;
		}
		cpu_mpidr[c] = m & 0xffff;	/* XNU compares Aff1:Aff0 */
		linux_cpu_of_slot[LINUX64_CPU_SLOT(m)] = (signed char)c;
		xnu_worlds[LINUX64_CPU_SLOT(m)] = c ? &worlds[c] : &xnu_W;
	}
	u64_t mpidr = cpu_mpidr[0];
	logkv("xnu: running on MPIDR Aff1:Aff0", mpidr);
	logkv("xnu: XNU CPUs", (u64_t)cpus);

	adt_init(&a, base_va + off_dt, 0x40000);
	adt_node(&a, 3, 6);				/* / */
	adt_prop_str(&a, "name", "device-tree");
	{	/* the platform's own name, then the model: user space's product type (MobileGestalt) comes from this list */
		static char compat[96];
		static const char own[] = "xnulinux,linux64";
		unsigned n = sizeof(own), m = (unsigned)x_strlen(model);
		x_memcpy(compat, own, n);
		if (m && n + m + 1 <= sizeof(compat) && x_strcmp(model, "xnulinux")) {
			x_memcpy(compat + n, model, m + 1);
			n += m + 1;
		}
		adt_prop(&a, "compatible", compat, n);
	}
	adt_prop_str(&a, "model", model);
	if (root_uuid && x_strlen(root_uuid) == 36) {
		static const char pre[] = "<dict><key>IOProviderClass</key><string>IOMedia</string><key>IOPropertyMatch</key>"
		    "<dict><key>UUID</key><string>", post[] = "</string></dict></dict>";
		x_memcpy(root_matching, pre, sizeof(pre) - 1);
		x_memcpy(root_matching + sizeof(pre) - 1, root_uuid, 36);
		x_memcpy(root_matching + sizeof(pre) - 1 + 36, post, sizeof(post));
	}
	adt_node(&a, 22 + (boot_uuid ? 1 : 0) + (preboot_uuid ? 1 : 0) + (root_matching[0] ? 1 : 0), 3);	/* /chosen */
	if (root_matching[0]) adt_prop_str(&a, "root-matching", root_matching);
	if (boot_uuid) adt_prop_str(&a, "boot-uuid", boot_uuid);
	if (preboot_uuid) adt_prop_str(&a, "apfs-preboot-uuid", preboot_uuid);
	adt_prop_str(&a, "name", "chosen");
	adt_prop_u64(&a, "dram-base", phys);
	adt_prop_u64(&a, "dram-size", size);
	adt_prop(&a, "random-seed", seed, sizeof(seed));
	adt_prop_str(&a, "firmware-version", "xnulinux-m2");
	adt_prop_u32(&a, "debug-enabled", 1);
	{
		/* the SHA-384 of the boot manifest a bootloader would pass; there is none, so zeros (27's Image4 needs the property) */
		static const unsigned char zero48[48];
		adt_prop(&a, "boot-manifest-hash", zero48, sizeof(zero48));
	}
	{
		/* NVRAM as iBoot hands it over: the bank size and the image (blank: IODTNVRAM formats it as a CHRP store) */
		static unsigned char nvram[0x10000];
		adt_prop_u32(&a, "nvram-bank-size", sizeof(nvram));
		adt_prop_u32(&a, "nvram-bank-count", 1);
		adt_prop_u32(&a, "nvram-current-bank", 0);
		adt_prop(&a, "nvram-proxy-data", nvram, sizeof(nvram));
	}
	/*
	 * The identity a bootloader states for the AP, which Image4 reads: Apple's VM platform (chip 0xFE00, board 0x20)
	 * in an insecure, non-production mode, as a development VM boots.
	 */
	adt_prop_str(&a, "crypto-hash-method", "sha2-384");
	adt_prop_u32(&a, "chip-id", 0xfe00);
	adt_prop_u32(&a, "board-id", 0x20);
	adt_prop_u64(&a, "unique-chip-id", 0x0000584e554c4e58ULL);
	adt_prop_u32(&a, "chip-epoch", 0);
	adt_prop_u32(&a, "security-domain", 1);
	adt_prop_u32(&a, "certificate-production-status", 0);
	adt_prop_u32(&a, "certificate-security-mode", 0);
	adt_prop_u32(&a, "effective-production-status-ap", 0);
	adt_prop_u32(&a, "effective-security-mode-ap", 0);
	adt_prop_u32(&a, "mix-n-match-prevention-status", 0);
	u64_t off_rd = (off_dt + 0x40000 + 0x3fff) & ~0x3fffULL;	/* the RAM disk, after the ADT's room */
	u64_t off_tc = (off_rd + rd_size + 0x3fff) & ~0x3fffULL;	/* the trust cache segment, after the RAM disk */
	u64_t off_fb = (off_tc + TC_SEG_SIZE + 0x3fff) & ~0x3fffULL;	/* the framebuffer, after the trust cache */
	adt_node(&a, 1 + (rd_size ? 1 : 0) + (tc_size ? 1 : 0), 0);	/* /chosen/memory-map (no AuxKC) */
	adt_prop_str(&a, "name", "memory-map");
	if (rd_size) {
		u64_t rd[2] = { phys + off_rd, rd_size };
		adt_prop(&a, "RAMDisk", rd, sizeof(rd));
	}
	if (tc_size) {
		u64_t tc[2] = { phys + off_tc, TC_SEG_SIZE };	/* DTTrustCacheRange: load_static_trust_cache() */
		adt_prop(&a, "TrustCache", tc, sizeof(tc));
	}
	adt_node(&a, 1, 0);				/* /chosen/manifest-properties: AppleImage4 reads it (empty: no manifest) */
	adt_prop_str(&a, "name", "manifest-properties");
	adt_node(&a, 3, 0);				/* /chosen/asmb: the SIP configuration a bootloader passes (csr_bootstrap) */
	adt_prop_str(&a, "name", "asmb");
	adt_prop_u64(&a, "lp-sip0", 0x2);		/* CSR_ALLOW_UNTRUSTED_KEXTS, as DroidVM boots */
	adt_prop_u32(&a, "lp-sip1", 1);			/* CSR_ALLOW_UNAUTHENTICATED_ROOT */
	adt_node(&a, 1, cpus);				/* /cpus */
	adt_prop_str(&a, "name", "cpus");
	/*
	 * /cpus/cpu0, without device_type "cpu": that would match Apple's CPU driver (AppleARMCPU, IONameMatch "cpu"),
	 * which drives the AIC interrupts and IPIs of real hardware. While hosted, the CPU is Linux's.
	 */
	for (int c = 0; c < cpus; c++) {	/* compatible: kexts/XnuCPU registers each with XNU and starts it */
		static char cname[XNU_MAX_CPUS][8];
		cname[c][0] = 'c'; cname[c][1] = 'p'; cname[c][2] = 'u';
		if (c < 10) { cname[c][3] = '0' + c; cname[c][4] = 0; } else { cname[c][3] = '1'; cname[c][4] = '0' + c - 10; cname[c][5] = 0; }
		adt_node(&a, 6, 0);
		adt_prop_str(&a, "name", cname[c]);
		adt_prop_str(&a, "compatible", "xnulinux,cpu");
		adt_prop_str(&a, "state", c ? "waiting" : "running");
		adt_prop_u32(&a, "reg", (unsigned)cpu_mpidr[c]);
		adt_prop_u64(&a, "timebase-frequency", fki_counter_frequency());
		adt_prop_u32(&a, "cluster-type", 'P');	/* the AMP scheduler wants E/M/P, not SMP */
	}
	adt_node(&a, 1, 0);				/* /defaults: XNU looks these up without checking */
	adt_prop_str(&a, "name", "defaults");
	adt_node(&a, 4, 0);				/* /product */
	adt_prop_str(&a, "name", "product");
	/*
	 * MobileGestalt's product type in sandboxed processes: their profiles let them read only these two /product
	 * properties (apsd's: "sub-product-type", "unique-model"), and apsd aborts without a product type
	 */
	adt_prop_str(&a, "sub-product-type", model);
	adt_prop_str(&a, "unique-model", model);
	adt_prop_str(&a, "product-name", "xnulinux");
	adt_node(&a, 1, 0);				/* /options: NVRAM's node (AppleImage4 keeps its nonce seeds there) */
	adt_prop_str(&a, "name", "options");
	adt_node(&a, 3, FB_SIZE ? 1 : 0);		/* /arm-io: XNU needs a nonzero SoC base */
	adt_prop_str(&a, "name", "arm-io");
	adt_prop_str(&a, "device_type", "linux64-io");
	{ u64_t ranges[3] = { 0, 0x7000000000ULL, 0x10000000ULL }; adt_prop(&a, "ranges", ranges, sizeof(ranges)); }
	if (FB_SIZE) {
		/*
		 * /arm-io/gpu, compatible "paravirtualizedgraphics,gpu" as on Apple's VM: IOMobileFramebuffer.framework then waits
		 * for the framebuffers of the AppleParavirtGPU services (XnuDisplay; it matches IOResources, not this node, which
		 * no driver claims: /arm-io's device_type keeps Apple's ARM IO driver off). Without the node WindowServer counted
		 * no framebuffer and ran headless.
		 */
		adt_node(&a, 2, 0);
		adt_prop_str(&a, "name", "gpu");
		adt_prop_str(&a, "compatible", "paravirtualizedgraphics,gpu");
	}
	if (a.err) { logs("xnu: ADT overflow"); return 0; }
	u64_t dt_len = adt_size(&a);

	ba->Revision = 2; ba->Version = 2;
	ba->virtBase = (u64_t)base_va;
	ba->physBase = phys;
	ba->memSize = size;
	ba->memSizeActual = size;
	ba->topOfKernelData = phys + ((off_dt + dt_len + 0x3fff) & ~0x3fffULL);
	if (rd_size) {
		x_memcpy(base_va + off_rd, rd_data, rd_size);
		ba->topOfKernelData = phys + ((off_rd + rd_size + 0x3fff) & ~0x3fffULL);
		logkv("xnu: root RAM disk bytes", rd_size);
	}
	if (tc_size) {
		unsigned int hdr[2] = { 1, 8 };
		x_memcpy(base_va + off_tc, hdr, sizeof(hdr));
		x_memcpy(base_va + off_tc + 8, tc_data, tc_size);
		ba->topOfKernelData = phys + ((off_tc + TC_SEG_SIZE + 0x3fff) & ~0x3fffULL);
		logkv("xnu: static trust cache bytes", tc_size);
	}
	if (FB_SIZE) {
		unsigned int *px = (unsigned int *)(base_va + off_fb);
		for (u64_t i = 0; i < FB_SIZE / 4; i++)
			px[i] = 0xff000000;	/* opaque black until the first frame */
		ba->Video.v_baseAddr = phys + off_fb;
		ba->Video.v_display = 0;	/* no boot console drawn into it (the console is the serial line) */
		ba->Video.v_rowBytes = (u64_t)fb_width * 4;
		ba->Video.v_width = (u64_t)fb_width;
		ba->Video.v_height = (u64_t)fb_height;
		ba->Video.v_depth = 32;
		ba->topOfKernelData = phys + ((off_fb + FB_SIZE + 0x3fff) & ~0x3fffULL);
		fb_off = off_fb;
		logkv("xnu: framebuffer bytes", FB_SIZE);
	}
	ba->deviceTreeP = base_va + off_dt;
	ba->deviceTreeLength = (unsigned)dt_len;
	x_memcpy(ba->CommandLine, cmdline, x_strlen(cmdline) + 1);
	{
		const char *pg = vm16k ? cmdline_16k : cmdline_4k;
		x_memcpy(ba->CommandLine + x_strlen(ba->CommandLine), pg, x_strlen(pg) + 1);
	}
	if (rd_size || hd_file) {
		const char *rd = " rd=md0";
		x_memcpy(ba->CommandLine + x_strlen(ba->CommandLine), rd, x_strlen(rd) + 1);
	}
	if (bootargs && x_strlen(ba->CommandLine) + 1 + x_strlen(bootargs) < sizeof(ba->CommandLine)) {
		char *e = ba->CommandLine + x_strlen(ba->CommandLine);
		*e++ = ' ';
		x_memcpy(e, bootargs, x_strlen(bootargs) + 1);
	}
	logkv("xnu: boot args at", (u64_t)ba);
	logkv("xnu: ADT bytes", dt_len);
	logkv("xnu: topOfKernelData (phys)", ba->topOfKernelData);
	return ba;
}


#endif /* !CONFIG_X86_64 */

/* x86 boot handoff: vstart takes the virtual address of boot_args and reads an EFI memory map. */
static struct boot_args_x86 *build_boot_x86(unsigned char *base_va, u64_t phys, u64_t size,
    u64_t image_off, u64_t image_size)
{
	u64_t off_args = (image_off + image_size + 0xfff) & ~0xfffULL;
	u64_t off_map = off_args + 4096;
	struct boot_args_x86 *ba = (void *)(base_va + off_args);
	struct { u32 Type, Pad; u64 PhysicalStart, VirtualStart, NumberOfPages, Attribute; } *map;
	int berr;

	if (!boot_cpu_has(X86_FEATURE_RDPID)) {	/* XNU and the upcall find their CPU's slot with RDPID (linux64.h) */
		logs("xnu: this CPU has no RDPID, which the hosted XNU needs");
		return 0;
	}
	/* XNU's CPU 0 is Linux CPU 0: bind here before vstart reads %gs (cpu_data) and installs its IDT. */
	berr = fki_bind_cpu(0);
	if (berr) { logkv("xnu: cannot bind to cpu0, err", (u64_t)berr); return 0; }
	if (cpus < 1) cpus = 1;
	if (cpus > XNU_MAX_CPUS) cpus = XNU_MAX_CPUS;
	if (cpus > fki_num_cpus()) cpus = fki_num_cpus();
	for (int i = 0; i < LINUX64_CPU_SLOTS; i++) linux_cpu_of_slot[i] = -1;
	for (int c = 0; c < cpus; c++) {
		cpu_mpidr[c] = c;			/* x86: XNU CPU n is Linux CPU n */
		linux_cpu_of_slot[c & (LINUX64_CPU_SLOTS - 1)] = (signed char)c;
		xnu_worlds[c & (LINUX64_CPU_SLOTS - 1)] = c ? &worlds[c] : &xnu_W;
	}

	memset(ba, 0, sizeof(*ba));
	ba->Revision = 0;			/* kBootArgsRevision2_0 */
	ba->Version = 2;			/* kBootArgsVersion */
	ba->efiMode = 64;			/* kBootArgsEfiMode64 */
	ba->flags = 1 << 3;			/* kBootArgsFlagCSRActiveConfig */
	ba->csrActiveConfig = csr_config;
	x_memcpy(ba->CommandLine, cmdline, x_strlen(cmdline) + 1);
	{
		const char *pg = vm16k ? cmdline_16k : cmdline_4k;
		x_memcpy(ba->CommandLine + x_strlen(ba->CommandLine), pg, x_strlen(pg) + 1);
	}
	if (bootargs && x_strlen(ba->CommandLine) + 1 + x_strlen(bootargs) < sizeof(ba->CommandLine)) {
		char *e = ba->CommandLine + x_strlen(ba->CommandLine);
		*e++ = ' ';
		x_memcpy(e, bootargs, x_strlen(bootargs) + 1);
	}
	map = (void *)(base_va + off_map);
	map->Type = 7;				/* kEfiConventionalMemory */
	map->Pad = 0;
	map->PhysicalStart = phys;
	map->VirtualStart = 0;
	map->NumberOfPages = size >> 12;
	map->Attribute = 0;
	ba->MemoryMap = (u32)phys + off_map;
	ba->MemoryMapSize = sizeof(*map);
	ba->MemoryMapDescriptorSize = sizeof(*map);
	ba->MemoryMapDescriptorVersion = 1;
	{
		/*
		 * Minimal Apple device tree: x86 XNU walks /efi/platform for the TSC/FSB frequencies (osfmk/i386/tsc.c) and /chosen
		 * for its boot data. Written with the same ADT helpers as the arm64 path.
		 */
		u64_t off_dt = off_map + 4096;
		u64_t tsc_hz = (u64_t)tsc_khz * 1000ULL;
		struct adt a;

		adt_init(&a, base_va + off_dt, 0x10000);
		adt_node(&a, 3, 5);				/* / */
		adt_prop_str(&a, "name", "device-tree");
		adt_prop_str(&a, "model", "MacBookPro16,1");	/* AppleMobileFileIntegrity and the platform kexts key off a Mac model */
		adt_prop_str(&a, "compatible", "MacBookPro16,1");
		static unsigned char x86_seed[256];

		fki_random(x86_seed, sizeof(x86_seed));
		u64_t off_rd = (off_dt + 0x10000 + 0xfff) & ~0xfffULL;	/* the root RAM disk follows the device tree (page aligned) */
		/* the static trust cache segment (trust_cache_offsets_t { 1, 8 } + the module) follows the RAM disk */
		u64_t off_tc = (off_rd + rd_size + 0xfff) & ~0xfffULL;

		adt_node(&a, 7 + (preboot_uuid ? 1 : 0) + (osk_ok ? 1 : 0), (rd_size || tc_size) ? 1 : 0);	/* /chosen */
		adt_prop_str(&a, "name", "chosen");
		/* kern.bootuuid (IOGetBootUUID) reads /chosen boot-uuid, as a bootloader passes it; libignition gives up without it */
		adt_prop_str(&a, "boot-uuid", boot_uuid ? boot_uuid : "368C57E1-2C56-4EE3-8238-AA5CA2E8187D");
		if (preboot_uuid) adt_prop_str(&a, "apfs-preboot-uuid", preboot_uuid);
		if (osk_ok) {
			unsigned long i;

			adt_prop(&a, "linux64-osk", osk_key, sizeof(osk_key));
			for (i = 0; i < sizeof(osk_key); i++) ((volatile unsigned char *)osk_key)[i] = 0;
		}
		adt_prop(&a, "random-seed", x86_seed, sizeof(x86_seed));	/* PE_get_random_seed panics without it */
		{	/* IOLinux64Platform registers and starts this many CPUs (XNU CPU n = Linux CPU n) */
			u32 n = (u32)cpus;

			adt_prop(&a, "linux64-cpus", &n, sizeof(n));
		}
		{	/* IODTNVRAM (on /options below) sizes its store from these; no nvram-proxy-data: it starts empty, in memory */
			u32 bank_size = 0x10000, bank_count = 1, bank_current = 0;

			adt_prop(&a, "nvram-bank-size", &bank_size, sizeof(bank_size));
			adt_prop(&a, "nvram-bank-count", &bank_count, sizeof(bank_count));
			adt_prop(&a, "nvram-current-bank", &bank_current, sizeof(bank_current));
		}
		if (rd_size || tc_size) {
			u64_t rdp[2] = { phys + off_rd, rd_size };
			u64_t tcp[2] = { phys + off_tc, TC_SEG_SIZE };

			/* /chosen/memory-map: IOKitBSDInit turns RAMDisk into /dev/md0; load_static_trust_cache() reads TrustCache
			 * (a full system needs the OS and cryptex trust caches, or AMFI kills hardened processes on shared-cache pages) */
			adt_node(&a, 1 + (rd_size ? 1 : 0) + (tc_size ? 1 : 0), 0);
			adt_prop_str(&a, "name", "memory-map");
			if (rd_size) adt_prop(&a, "RAMDisk", rdp, sizeof(rdp));
			if (tc_size) adt_prop(&a, "TrustCache", tcp, sizeof(tcp));
		}
		adt_node(&a, 2, 1);				/* /efi */
		adt_prop_str(&a, "name", "efi");
		adt_prop_str(&a, "firmware-abi", "EFI64");
		adt_node(&a, 5, 0);				/* /efi/platform */
		adt_prop_str(&a, "name", "platform");
		{	/* system-id: XNU derives IOPlatformUUID from it (publishPlatformUUIDAndSerial). Without it gethostuuid() waits for
			 * a UUID that never comes: trustd blocked there and kernelmanagerd behind it, ~2 min before the System KC loaded */
			static const unsigned char system_id[16] = { 'x', 'n', 'u', 'l', 'i', 'n', 'u', 'x', '-', 'h', 'o', 's', 't', 'e', 'd', '1' };

			adt_prop(&a, "system-id", system_id, sizeof(system_id));
		}
		adt_prop_u64(&a, "FSBFrequency", 100000000ULL);
		adt_prop_u64(&a, "TSCFrequency", tsc_hz);
		adt_prop_u64(&a, "CPUFrequency", tsc_hz);
		adt_node(&a, 2, 0);				/* /model: AppleMobileFileIntegrity panics without this node */
		adt_prop_str(&a, "name", "model");
		adt_prop_str(&a, "model", "MacBookPro16,1");
		adt_node(&a, 2, 0);				/* /product: read by initUDIDEnforcement */
		adt_prop_str(&a, "name", "product");
		adt_prop_str(&a, "product-name", "MacBookPro16,1");
		adt_node(&a, 1, 0);				/* /options: IOPlatformExpertDevice::createNVRAM puts IODTNVRAM here (kernelmanagerd
							 * exits with "NVRAM isn't supported on this system" without it) */
		adt_prop_str(&a, "name", "options");
		if (a.err) { logs("xnu: x86 device tree does not fit"); return 0; }
		ba->deviceTreeP = (u32)(phys + off_dt);
		ba->deviceTreeLength = (u32)adt_size(&a);
		logkv("xnu: x86 device tree phys", phys + off_dt);
		logkv("xnu: x86 device tree bytes", (u64_t)adt_size(&a));
		/* kaddr+ksize is where XNU starts handing out free memory: it must cover the boot args, map and tree too */
		ba->kaddr = (u32)(phys + image_off);
		ba->ksize = (u32)(((off_dt + adt_size(&a) + 0xfff) & ~0xfffULL) - image_off);
		if (rd_size) {
			if (off_rd + rd_size + 0x100000 > size) { logs("xnu: x86 RAM disk does not fit the DRAM block"); return 0; }
			x_memcpy(base_va + off_rd, rd_data, rd_size);
			ba->ksize = (u32)(((off_rd + rd_size + 0xfff) & ~0xfffULL) - image_off);
			logkv("xnu: x86 root RAM disk phys", phys + off_rd);
			logkv("xnu: x86 root RAM disk bytes", rd_size);
		}
		if (tc_size) {
			unsigned int hdr[2] = { 1, 8 };

			if (off_tc + TC_SEG_SIZE + 0x100000 > size) { logs("xnu: x86 trust cache does not fit the DRAM block"); return 0; }
			x_memcpy(base_va + off_tc, hdr, sizeof(hdr));
			x_memcpy(base_va + off_tc + 8, tc_data, tc_size);
			ba->ksize = (u32)(((off_tc + TC_SEG_SIZE + 0xfff) & ~0xfffULL) - image_off);
			logkv("xnu: x86 static trust cache bytes", tc_size);
		}
		if (FB_SIZE) {
			/*
			 * The display: a boot framebuffer as boot.efi leaves the GOP one (boot_args Video, 32 bpp), 2 MiB aligned
			 * after the RAM disk (or the device tree) and inside kaddr+ksize, so XNU never hands its pages out. XNU's
			 * IOLinux64Platform publishes it as the "display" nub IONDRVSupport's IONDRVFramebuffer drives (IOBootNDRV);
			 * fb_dump copies it to a host file.
			 */
			u64_t end = tc_size ? off_tc + TC_SEG_SIZE : rd_size ? off_rd + rd_size : off_dt + adt_size(&a);
			u64_t off_fb = (end + 0x1fffffULL) & ~0x1fffffULL;

			if (off_fb + FB_SIZE + 0x1000000 > size) { logs("xnu: x86 framebuffer does not fit the DRAM block"); return 0; }
			for (u64_t i = 0; i < FB_SIZE / 4; i++)
				((u32 *)(base_va + off_fb))[i] = 0xff202020;	/* dark grey: a visible "nothing drawn yet" */
			ba->Video.v_baseAddr = phys + off_fb;
			ba->Video.v_display = 1;			/* GRAPHICS_MODE */
			ba->Video.v_rowBytes = (u32)fb_width * 4;
			ba->Video.v_width = (u32)fb_width;
			ba->Video.v_height = (u32)fb_height;
			ba->Video.v_depth = 32;
			ba->ksize = (u32)(((off_fb + FB_SIZE + 0xfff) & ~0xfffULL) - image_off);
			fb_off = off_fb;
			logkv("xnu: x86 framebuffer phys", phys + off_fb);
			logkv("xnu: x86 framebuffer bytes", FB_SIZE);
		}
	}
	ba->PhysicalMemorySize = size;
	ba->bootMemStart = phys;
	ba->bootMemSize = size;
	ba->kslide = 0;				/* loaded at the link address */
	ba->KC_hdrs_vaddr = 0;		/* no chained fixups: not slid */
	logkv("xnu: x86 boot args at", (u64_t)ba);
	logkv("xnu: x86 boot args phys", phys + off_args);
	logkv("xnu: x86 memory map bytes", ba->MemoryMapSize);
	return ba;
}

/*
 * Monitor: XNU runs with interrupts masked on its CPU, so when it spins nothing reaches Linux. A helper
 * thread on another CPU prints XNU's debug counters (linux64_dbg, see the XNU patch) every 2 s.
 */
static volatile const unsigned long *xnu_dbg;
static void *monitor;
static int monitor_cpu = -2;	/* -2: the first Linux CPU XNU does not run on; -1: no monitor */
module_param(monitor_cpu, int, 0444);

static char *put_dec(char *p, unsigned long v)
{
	char t[24]; int n = 0;
	do { t[n++] = '0' + v % 10; v /= 10; } while (v);
	while (n) *p++ = t[--n];
	return p;
}

static void put_str(char **p, const char *s) { while (*s) *(*p)++ = *s++; }
static void put_hex(char **p, unsigned long v) { for (int i = 44; i >= 0; i -= 4) *(*p)++ = "0123456789abcdef"[(v >> i) & 15]; }

/* XNU's counters (enum linux64_counter) every 2 s for the first 3 minutes, then every 20 s */
/* writing 1 asks XNU for a dump of its threads at its next idle (/sys/module/xnu/parameters/dump_threads) */
static int dump_threads;
module_param(dump_threads, int, 0644);

/* perf=1: per 2 s, each call kind's share of the interval in permille of one CPU, its count, and disk bytes */
static void acct_report(void)
{
	static unsigned long last_t, last_ticks[ACCT_N], last_calls[ACCT_N], last_disk;
	unsigned long now = fki_counter(), dt = now - last_t, total = 0;
	char buf[800]; char *p = buf;
	if (!last_t) { last_t = now; return; }
	last_t = now;
	put_str(&p, "xnu: perf ms="); p = put_dec(p, dt * 1000 / fki_counter_frequency());
	for (unsigned b = 0; b < ACCT_N && p < buf + sizeof(buf) - 48; b++) {
		unsigned long t = 0, c = 0, d, n;
		for (unsigned s = 0; s < LINUX64_CPU_SLOTS; s++) { t += READ_ONCE(acct_ticks_slot[s][b]); c += READ_ONCE(acct_calls_slot[s][b]); }
		d = t - last_ticks[b]; n = c - last_calls[b];
		last_ticks[b] = t; last_calls[b] = c;
		if (!n) continue;
		total += d;
		put_str(&p, b == ACCT_N - 1 ? " other" : " c"); if (b != ACCT_N - 1) p = put_dec(p, 800 + b);
		put_str(&p, "="); p = put_dec(p, d * 1000 / dt);
		put_str(&p, "%o/"); p = put_dec(p, n);
	}
	put_str(&p, " host="); p = put_dec(p, total * 1000 / dt);
	if (xnu_el0_stat) {	/* XNU's user-space exceptions by class: count and permille of the interval until back in user space */
		static const char *cls[LINUX64_EL0_CLASSES] = { " svc=", " dabt=", " iabt=", " irq=", " other=" };
		static unsigned long last_n[LINUX64_EL0_CLASSES], last_t[LINUX64_EL0_CLASSES];
		for (unsigned c = 0; c < LINUX64_EL0_CLASSES; c++) {
			unsigned long n = 0, t = 0;
			for (unsigned s = 0; s < LINUX64_EL0_CPUS; s++) {
				n += READ_ONCE(xnu_el0_stat[(s * 2 + 0) * LINUX64_EL0_CLASSES + c]);
				t += READ_ONCE(xnu_el0_stat[(s * 2 + 1) * LINUX64_EL0_CLASSES + c]);
			}
			put_str(&p, cls[c]); p = put_dec(p, n - last_n[c]); put_str(&p, "/"); p = put_dec(p, (t - last_t[c]) * 1000 / dt); put_str(&p, "%o");
			last_n[c] = n; last_t[c] = t;
		}
	}
	unsigned long disk = 0;
	for (unsigned s = 0; s < LINUX64_CPU_SLOTS; s++) disk += READ_ONCE(acct_disk_slot[s]);
	put_str(&p, "%o diskKB="); p = put_dec(p, (disk - last_disk) >> 10);
	last_disk = disk;
	*p = 0;
	logs(buf);
}

static int monitor_fn(void *arg)
{
	static const struct { int i; const char *name; } dec[] = {
		{ LINUX64_CTR_IDLE_THREAD, " idle_thread=" }, { LINUX64_CTR_MACHINE_IDLE, " machine_idle=" },
		{ LINUX64_CTR_CPU_IDLE, " cpu_idle=" }, { LINUX64_CTR_HOST_IDLE, " host_idle=" }, { LINUX64_CTR_SWITCHES, " switches=" },
		{ LINUX64_CTR_LAST_CALL, " last_call=" }, { LINUX64_CTR_RTCLOCK, " rtclock=" }, { LINUX64_CTR_EL0_EXC, " el0exc=" },
	}, hex[] = {
		{ LINUX64_CTR_EL0_ESR, " esr=0x" }, { LINUX64_CTR_EL0_FAR, " far=0x" }, { LINUX64_CTR_EL0_PC, " pc=0x" },
		{ LINUX64_CTR_BAD_ESR, " bad_esr=0x" }, { LINUX64_CTR_THREAD, " thread=0x" },
	};
	int lines = 0;
	unsigned long ticks = 0;
	(void)arg;
	while (!fki_thread_should_stop()) {
		fki_msleep(2000);
		if (xnu_dbg && *(volatile int *)&dump_threads) {
			((volatile unsigned long *)xnu_dbg)[LINUX64_CTR_DUMP_REQ] = 1;
			dump_threads = 0;
		}
		{	/* a CPU in XNU that has not called the host for 2 s holds its Linux CPU with interrupts masked */
			static unsigned long seen[XNU_MAX_CPUS], still[XNU_MAX_CPUS];
			for (int c = 0; c < cpus && xnu_dbg; c++) {
				unsigned s = LINUX64_CPU_SLOT(cpu_mpidr[c]);
				if ((c && !cpu_running[c]) || upcalls_slot[s] != seen[c]) { seen[c] = upcalls_slot[s]; still[c] = 0; continue; }
				if (++still[c] == 1) {
					struct xnu_world *w = xnu_worlds[s];
#ifdef CONFIG_X86_64
					unsigned long fp = 0;	/* no XNU frame chain in the x86 save area */
#else
					unsigned long fp = w->xnu_regs[10];
#endif
					{
						char ab[160]; char *q = ab;
						put_str(&q, "xnu: XNU CPU "); q = put_dec(q, (unsigned long)c);
						put_str(&q, " made no host call for 2 s (its Linux CPU held, interrupts masked); last call ");
						q = put_dec(q, last_call_slot[s]); put_str(&q, in_call_slot[s] ? " (inside it)" : " (back in XNU)");
						*q = 0;
						logs_alert(ab);
					}
					logkv("xnu: XNU CPU silent for 2 s (no host call), cpu", (u64_t)c);
					logkv("xnu:   its last host call", last_call_slot[s]);
					logkv("xnu:   still inside it (1) or back in XNU (0)", in_call_slot[s]);
#ifdef CONFIG_X86_64
					logkv("xnu:   rsp at that call", w->xnu_rsp);
#else
					logkv("xnu:   lr at that call", w->xnu_regs[11]);
#endif
					for (int f = 0; f < 16 && fp >= XNU_VA_LO && fp < XNU_VA_HI && !(fp & 7); f++) {
						logkv("xnu:   frame", ((unsigned long *)fp)[1]);
						fp = ((unsigned long *)fp)[0];
					}
				}
			}
		}
		if (perf && cpus > 1) {	/* each XNU CPU's host calls so far and the last one's number */
			char cb[200]; char *q = cb;
			put_str(&q, "xnu: calls");
			for (int c = 0; c < cpus; c++) {
				unsigned s = LINUX64_CPU_SLOT(cpu_mpidr[c]);
				put_str(&q, " "); q = put_dec(q, upcalls_slot[s]); put_str(&q, "/"); q = put_dec(q, last_call_slot[s]);
			}
			*q = 0;
			logs(cb);
		}
		if (perf)
			acct_report();
		if (!xnu_dbg || (lines >= 90 && (++ticks % 10) != 0))
			continue;
		char buf[420]; char *p = buf;
		put_str(&p, "xnu: monitor");
		for (unsigned i = 0; i < sizeof(dec) / sizeof(dec[0]); i++) { put_str(&p, dec[i].name); p = put_dec(p, xnu_dbg[dec[i].i]); }
		put_str(&p, " kfaults="); p = put_dec(p, kfaults);
		put_str(&p, " moved="); p = put_dec(p, kfault_moved);
		for (unsigned i = 0; i < sizeof(hex) / sizeof(hex[0]); i++) { put_str(&p, hex[i].name); put_hex(&p, xnu_dbg[hex[i].i]); }
		*p = 0;
		logs(buf);
		lines++;
	}
	return 0;
}

/* The framebuffer to fb_dump every fb_dump_ms (a host thread: plain Linux context, XNU keeps running on its CPU). */
static void *fb_thread;
static int fb_fn(void *arg)
{
	void *f = fki_file_open(fb_dump, 1, 0);
	(void)arg;
	if (!f) { logs("xnu: cannot open fb_dump (create the file first)"); return 0; }
	while (!fki_thread_should_stop()) {
		fki_msleep(fb_dump_ms);
		fki_file_pwrite(f, (unsigned char *)img.region.va + fb_off, FB_SIZE, 0);
	}
	fki_file_close(f);
	return 0;
}

static void *vga_thread;

/* the hardware cursor over the VGA picture: the rectangle it was last drawn in (cur_w 0: none), and a private copy */
static long cur_x0, cur_y0, cur_w, cur_h;
static unsigned long cur_seen;
static u32 *cur_px;		/* CUR_MAX * CUR_MAX pixels, then CUR_MAX for one output line */

static void vga_cursor(void __iomem *lfb, const unsigned char *shadow, unsigned long row, bool hit)
{
	unsigned long flags, gen;
	long cx, cy, cw, ch, x0, x1, y0, y1, r, c;
	u32 vis, *line;

	if (!cur_px)
		cur_px = vzalloc((CUR_MAX * CUR_MAX + CUR_MAX) * 4);
	if (!cur_px)
		return;
	line = cur_px + CUR_MAX * CUR_MAX;
	spin_lock_irqsave(&cur_lock, flags);
	gen = cur_gen;
	cx = cur.x; cy = cur.y; cw = cur.width; ch = cur.height; vis = cur.visible;
	if (cw > CUR_MAX || ch > CUR_MAX)
		cw = ch = 0;
	if (gen != cur_seen && cw && ch)
		memcpy(cur_px, cur.pixels, cw * ch * 4);
	spin_unlock_irqrestore(&cur_lock, flags);
	if (gen == cur_seen && !hit)
		return;
	cur_seen = gen;
	/* put back what the cursor covered */
	for (r = 0; cur_w && r < cur_h; r++)
		memcpy_toio((unsigned char __iomem *)lfb + (cur_y0 + r) * row + cur_x0 * 4,
			    shadow + (cur_y0 + r) * row + cur_x0 * 4, cur_w * 4);
	cur_w = 0;
	if (!vis || !cw || !ch)
		return;
	x0 = cx < 0 ? 0 : cx; x1 = cx + cw > fb_width ? fb_width : cx + cw;
	y0 = cy < 0 ? 0 : cy; y1 = cy + ch > fb_height ? fb_height : cy + ch;
	if (x0 >= x1 || y0 >= y1)
		return;
	for (r = y0; r < y1; r++) {
		const u32 *d = (const u32 *)(shadow + r * row);
		const u32 *p = cur_px + (r - cy) * cw;

		for (c = x0; c < x1; c++) {
			u32 s = p[c - cx], dst = d[c], a = s >> 24, out;

			if (a == 0)
				out = (s & 0xffffff) == 0xffffff ? (~dst & 0xffffff) : dst;	/* invert, or clear */
			else if (a == 0xff)
				out = s & 0xffffff;
			else
				out = ((((s >> 16) & 0xff) * a + ((dst >> 16) & 0xff) * (255 - a)) / 255) << 16 |
				      ((((s >> 8) & 0xff) * a + ((dst >> 8) & 0xff) * (255 - a)) / 255) << 8 |
				      (((s & 0xff) * a + (dst & 0xff) * (255 - a)) / 255);
			line[c - x0] = out;
		}
		memcpy_toio((unsigned char __iomem *)lfb + r * row + x0 * 4, line, (x1 - x0) * 4);
	}
	cur_x0 = x0; cur_y0 = y0; cur_w = x1 - x0; cur_h = y1 - y0;
}

static void vbe_write(u16 index, u16 value)
{
	outw(index, 0x1ce);
	outw(value, 0x1cf);
}
static int vga_fn(void *arg)
{
	struct pci_dev *pd = pci_get_device(0x1234, 0x1111, NULL);
	const unsigned char *src = (const unsigned char *)img.region.va + fb_off;
	unsigned long row = (unsigned long)fb_width * 4, y;
	unsigned char *shadow;
	void __iomem *lfb;
	u16 cmd;

	(void)arg;
	if (!pd) { logs("xnu: fb_vga: no QEMU std VGA (PCI 1234:1111)"); return 0; }
	if (pci_resource_len(pd, 0) < FB_SIZE) { logs("xnu: fb_vga: VGA memory too small (raise -global VGA.vgamem_mb)"); pci_dev_put(pd); return 0; }
	pci_read_config_word(pd, PCI_COMMAND, &cmd);
	pci_write_config_word(pd, PCI_COMMAND, cmd | PCI_COMMAND_MEMORY | PCI_COMMAND_IO);
	lfb = ioremap_wc(pci_resource_start(pd, 0), FB_SIZE);
	shadow = vzalloc(FB_SIZE);
	if (!lfb || !shadow) { logs("xnu: fb_vga: cannot map the VGA memory"); goto out; }
	vbe_write(4, 0);			/* VBE_DISPI_INDEX_ENABLE: off while setting the mode */
	vbe_write(1, fb_width);			/* XRES */
	vbe_write(2, fb_height);		/* YRES */
	vbe_write(3, 32);			/* BPP */
	vbe_write(6, fb_width);			/* VIRT_WIDTH */
	vbe_write(7, fb_height);		/* VIRT_HEIGHT */
	vbe_write(8, 0);			/* X_OFFSET */
	vbe_write(9, 0);			/* Y_OFFSET */
	vbe_write(4, 0x01 | 0x40);		/* ENABLED | LFB_ENABLED */
	memset_io(lfb, 0, FB_SIZE);
	logkv("xnu: fb_vga: framebuffer shown on the VM display, width", fb_width);
	while (!fki_thread_should_stop()) {
		bool hit = false;	/* a copied row went over the drawn cursor */

		for (y = 0; y < (unsigned long)fb_height; y++) {
			const unsigned char *s = src + y * row;
			unsigned char *sh = shadow + y * row;
			if (memcmp(s, sh, row)) {
				memcpy(sh, s, row);
				memcpy_toio((unsigned char __iomem *)lfb + y * row, sh, row);
				if (cur_w && (long)y >= cur_y0 && (long)y < cur_y0 + cur_h)
					hit = true;
			}
		}
		vga_cursor(lfb, shadow, row, hit);
		fki_msleep(fb_vga_ms);
	}
out:
	if (cur_px) vfree(cur_px);
	if (shadow) vfree(shadow);
	if (lfb) iounmap(lfb);
	pci_dev_put(pd);
	return 0;
}

#define XNU_WINDOW_BASE (img.vmlow & ~0x1fffffULL)	/* 2 MiB aligned, at or below the image's vmlow */

#ifdef CONFIG_X86_64
static u64_t x86_kc_hdr_phys;	/* physical address of the collection's top-level header; 0 when booting a bare kernel */
#endif
static int enter_arm_init(struct boot_args_v2 *ba)
{
#ifdef CONFIG_X86_64
	/*
	 * XNU on x86 needs virtual = physical | 0xffffff8000000000 for its static kernel, so the image runs slid by wherever
	 * its DRAM block is: apply the kernel's local relocations and slide the in-memory Mach-O header (what boot.efi does).
	 */
	{
		int n = macho_rebase_locrel(&img, (void *)(img.vmlow + img.slide));
		u64_t mh_unslid = 0;
		int segs;

		logkv("xnu: x86 image slide", img.slide);
		xnu_slide_dbg = img.slide;
		logkv("xnu: x86 relocations applied", (u64_t)(long long)n);
		if (n < 0) return n;
		{
			/*
			 * A kernel linked into a kernel collection (MH_DYLIB_IN_CACHE) carries the collection's top-level MH_FILESET header
			 * in its __TEXT padding (tools/x86/mkfileset.py). XNU then slides every header and symbol itself
			 * (i386_slide_and_rebase_image), so nothing here slides the load commands; the boot args tell it where the header is.
			 */
			u64_t mh_vm = macho_text_mh(&img);
			const struct mh64 *kh = (const struct mh64 *)img.file;

			if (img.filetype == MH_FILESET) {
				/* a full collection: its top-level header is at the image's __TEXT (file offset 0) */
				u64_t found = mh_vm + img.slide - XNU_WINDOW_BASE;

				logkv("xnu: x86 kernel collection header phys", found);
				x86_kc_hdr_phys = found;
				((struct boot_args_x86 *)ba)->Revision = 1;
				((struct boot_args_x86 *)ba)->KC_hdrs_vaddr = found;
				segs = 0;
			} else if (mh_vm && (kh->flags & 0x80000000U)) {
				u64_t found = 0;

				for (u64_t o = 0x1000; o + sizeof(struct mh64) < 0x100000 && o + sizeof(struct mh64) < img.file_size; o += 0x1000) {
					const struct mh64 *t = (const struct mh64 *)(img.file + o);
					if (t->magic == 0xfeedfacfU && t->filetype == MH_FILESET) { found = mh_vm + o + img.slide - XNU_WINDOW_BASE; break; }
				}
				if (!found) { logs("xnu: kernel is flagged as a collection member but no MH_FILESET header was found in its padding"); return -22; }
				logkv("xnu: x86 kernel collection header phys", found);
				x86_kc_hdr_phys = found;
				((struct boot_args_x86 *)ba)->Revision = 1;
				((struct boot_args_x86 *)ba)->KC_hdrs_vaddr = found;
				segs = 0;
			} else {
				segs = macho_slide_header(&img, &mh_unslid);
			}
		}
		logkv("xnu: load commands slid (segments)", (u64_t)(long long)segs);
	}
#else
	if (img.filetype == MH_FILESET) {
		/* kernel collection at its link address: XNU applies the chained fixups itself; nothing slides */
		if (img.slide) { logs("xnu: a kernel collection must not slide"); return -22; }
		logs("xnu: kernel collection: XNU applies its chained fixups (kernel_collection_slide)");
	} else {
		struct fki_pac_keys saved; unsigned long c = fki_enter(XNU_KEYS, &saved);
		int n = macho_rebase(&img);
		fki_leave(c, &saved);
		logkv("xnu: threaded fixups applied", (u64_t)n);
		if (n < 0) return n;

		u64_t mh_unslid = 0;
		int segs = macho_slide_header(&img, &mh_unslid);
		logkv("xnu: load commands slid (segments)", (u64_t)segs);
	}
#endif
#ifdef CONFIG_X86_64
	u64_t a_init = macho_sym(&img, "_vstart");
#else
	u64_t a_init = macho_sym(&img, "_arm_init");
#endif
	u64_t a_hook = macho_sym(&img, "_linux64_hook"), a_slide = macho_sym(&img, "_linux64_slide");
	logkv("xnu: kernel entry at", a_init);
	if (!a_init || !a_hook || !a_slide) { logs("xnu: kernel entry or linux64_hook missing (kernel without the LINUX64 patch?)"); return -2; }
	*(u64_t *)a_hook = (u64_t)xnu_world_upcall;
	*(u64_t *)a_slide = img.slide;
#ifdef CONFIG_X86_64
	{
		u64_t a_hostmap = macho_sym(&img, "_linux64_hostmap");

		if (!a_hostmap) { logs("xnu: kernel without linux64_hostmap (rebuild with the host-map patch)"); return -2; }
		*(u64_t *)a_hostmap = (u64_t)(unsigned long)x86_hostmap.va;
	}
#endif

	diag_va[0] = a_init; diag_va[1] = img.vmlow; diag_va[2] = (u64_t)ba;
#ifdef CONFIG_X86_64
	diag_va[3] = 0;			/* x86 boot_args has a 32-bit deviceTreeP at a different offset */
#else
	diag_va[3] = (u64_t)ba->deviceTreeP;
#endif
	diag_va[4] = macho_sym(&img, "_port_crumb");
	diag_va[5] = macho_sym(&img, "_strlen");
	xnu_dbg = (const unsigned long *)macho_sym(&img, "_linux64_dbg");
	xnu_el0_stat = (const unsigned long *)macho_sym(&img, "_linux64_el0_stat");
	{	/* the helpers run where XNU does not: a CPU running XNU lets Linux in only at XNU's calls into the host */
		int host_cpu = cpus < fki_num_cpus() ? cpus : fki_num_cpus() - 1;
		if (monitor_cpu == -2)
			monitor_cpu = host_cpu;
		if (xnu_dbg && monitor_cpu >= 0)
			monitor = fki_thread_start(monitor_fn, 0, monitor_cpu, "xnu-monitor");
		if (fb_off && fb_dump && fb_dump_ms > 0 && img.region.va)
			fb_thread = fki_thread_start(fb_fn, 0, monitor_cpu >= 0 ? monitor_cpu : host_cpu, "xnu-fb");
		if (fb_off && fb_vga && fb_vga_ms > 0 && img.region.va)
			vga_thread = fki_thread_start(vga_fn, 0, monitor_cpu >= 0 ? monitor_cpu : host_cpu, "xnu-vga");
	}
#ifndef CONFIG_X86_64
	/* x86: XNU owns its IDT and handles #PF with its own kernel_trap; no Linux fault forwarding. */
	xnu_kfault = (void *)macho_sym(&img, "_linux64_kernel_fault");
	xnu_kfault_recover = (void *)macho_sym(&img, "_linux64_kernel_fault_recover");
	if (xnu_kfault && fki_fault_register(0xffffffe000000000ULL, 0xfffffffc00000000ULL, xnu_fault) == 0)
		logs("xnu: kernel faults on XNU addresses go to XNU's vm_fault");
#endif
#ifdef CONFIG_ARM64
	{
		/*
		 * XNU's user half starts as Linux's TTBR0. Its TCR stays Linux's (T0SZ 16, 4-level): a 4K XNU user pmap's
		 * hardware root (hw_ttep) is an L0 table whose first entry points at its L1 (ttep), as the walk showed.
		 */
		unsigned long long tcr, ttbr0;

		__asm__ volatile("mrs %0, tcr_el1" : "=r"(tcr));
		__asm__ volatile("mrs %0, ttbr0_el1" : "=r"(ttbr0));
		/*
		 * TCR.A1 off in XNU's world: Linux takes the ASID from TTBR1 (A1 = 1), XNU's pmaps put theirs in TTBR0. With
		 * Linux's A1 every XNU user pmap ran under Linux's one ASID, so XNU's per-ASID TLB flushes missed and a freed
		 * pmap's cached table walk (the exec'd child's stack L2) served the parent: a translation fault that repeats
		 * after vm_fault. The world switch drops the local TLB both ways, so the two ASID spaces never mix.
		 */
		xnu_W.xnu_tcr = tcr & ~(1ULL << 22);
		xnu_W.xnu_ttbr0 = ttbr0;
	}
#endif
	a_cpu_entry = macho_sym(&img, "_linux64_cpu_entry");
#ifndef CONFIG_X86_64
	for (int c = 1; c < cpus; c++) {	/* the secondary CPUs' save areas start as the boot CPU's: XNU's keys, user TTBR0/TCR */
		worlds[c].xnu_keys = xnu_W.xnu_keys;
		worlds[c].xnu_tcr = xnu_W.xnu_tcr;
		worlds[c].xnu_ttbr0 = xnu_W.xnu_ttbr0;
	}
#endif
	if (cpus > 1 && !a_cpu_entry) { logs("xnu: kernel without linux64_cpu_entry: one CPU"); cpus = 1; }
#ifdef CONFIG_X86_64
	for (int c = 1; c < cpus; c++) {	/* each secondary CPU's own save area: host stack, XSAVE area, XNU's CR4 (CR3: at its start) */
		void *hs = kzalloc(16384, GFP_KERNEL);
		void *fa = xnu_fpu_bytes ? kzalloc(xnu_fpu_bytes + 64, GFP_KERNEL) : NULL;

		if (!hs || (xnu_fpu_bytes && !fa)) {
			kfree(hs);
			kfree(fa);
			logkv("xnu: no memory for the save area of CPU, running with CPUs below it:", (u64_t)c);
			cpus = c;
			break;
		}
		cpu_world_mem[c][0] = hs;
		cpu_world_mem[c][1] = fa;
		worlds[c].host_stack_top = ((u64_t)(unsigned long)hs + 16384) & ~15ULL;
		worlds[c].xnu_fpu_area = fa ? (((u64_t)(unsigned long)fa + 63) & ~63ULL) : 0;
		worlds[c].xnu_cr4 = xnu_W.xnu_cr4;
	}
#endif
	for (int c = 1; c < cpus; c++) {	/* each secondary CPU's host thread, waiting for XNU to start that CPU */
		cpu_start_arg[c] = 0;
		cpu_thread[c] = fki_thread_start(cpu_fn, (void *)(unsigned long)c, c, "xnu-cpu");
		if (!cpu_thread[c]) { logkv("xnu: cannot make a thread for CPU, running with CPUs below it:", (u64_t)c); cpus = c; }
	}
	logs("xnu: entering kernel");
	in_xnu = 1;
#ifdef CONFIG_X86_64
	/* x86 vstart takes boot_args' PHYSICAL address (the firmware's identity map): the window is base + physical */
	long r = xnu_world_call(a_init, (unsigned long)ba - XNU_WINDOW_BASE);
#else
	long r = xnu_world_call(a_init, (unsigned long)ba);	/* virtual address of boot_args */
#endif
	in_xnu = 0;
	stop_run = 1;		/* the other CPUs end at their next call into the host (kicked out of idle) */
	for (int c = 1; c < cpus; c++) {
		for (int t = 0; cpu_running[c] && t < 500; t++) { fki_kick_cpu(c); fki_msleep(10); }
		if (cpu_running[c]) logkv("xnu: CPU did not leave XNU in 5 s:", (u64_t)c);
		fki_thread_stop(cpu_thread[c]);
		cpu_thread[c] = 0;
#ifdef CONFIG_X86_64
		kfree(cpu_world_mem[c][0]);
		kfree(cpu_world_mem[c][1]);
		cpu_world_mem[c][0] = cpu_world_mem[c][1] = NULL;
		worlds[c].xnu_fpu_area = 0;
#endif
	}
#ifndef CONFIG_X86_64
	fki_fault_unregister();
	logkv("xnu: kernel faults forwarded to XNU", kfaults);
#endif
	fki_thread_stop(monitor);
	monitor = 0;
	fki_thread_stop(fb_thread);
	fki_thread_stop(vga_thread);
	fb_thread = 0;
	logkv(r ? "xnu: run ended by stage hook, r =" : "xnu: kernel entry returned (unexpected), r =", (u64_t)r);
	return 0;
}

#ifndef CONFIG_X86_64
/* M2a: the image in a vmalloc region with synthetic physical addresses. */
static int run_m2a(void)
{
	u64_t image_size = img.vmhigh - img.vmlow;
	struct boot_args_v2 *ba = build_boot(img.region.va, XNU_FAKE_PHYS, img.region.size, 0, image_size);
	if (!ba) return -22;
	return enter_arm_init(ba);
}

#endif /* !CONFIG_X86_64 */

/*
 * M2b: XNU at its own link address in the top foreign window, on physically contiguous memory with real
 * physical addresses, so that the page tables XNU builds can be walked by the hardware.
 */

static int run_m2b(void)
{
	u64_t image_size = img.vmhigh - img.vmlow;
	u64_t image_off = img.vmlow - XNU_WINDOW_BASE;
	u64_t want = image_off + image_size + 0x60000 + BOOT_EXTRA + ((u64_t)ram_mb << 20);
	int err;

#ifdef CONFIG_X86_64
	/*
	 * x86_64 bootstrap window. XNU links in the top PML4 slot (ffffff8000000000..,
	 * PML4 511 / PDPT 0), which Linux leaves unused. Install one PDPT entry pointing
	 * at a temporary page directory with 2 MiB pages so vstart can execute and we can
	 * lay down the image and boot args. XNU's vstart then installs its own IDT/GDT/TSS
	 * and switches CR3; the world switch restores Linux's state on every upcall.
	 */
	fki_u64 pdpt_pa;

	if (img.vmlow < 0xffffff8000000000ULL || img.vmhigh > 0xffffffc000000000ULL) {
		logs("xnu: unexpected x86 link address"); return -22;
	}
	err = fki_contig_alloc(want, &img.region);
	if (err) { logkv("xnu: contiguous allocation failed, err", (u64_t)err); return err; }
	logkv("xnu: contiguous DRAM at phys", img.region.pa);
	logkv("xnu: contiguous DRAM size", img.region.size);
	if (img.region.pa & 0x1fffff) { logs("xnu: region not 2 MiB aligned"); return -22; }
	/* boot_args::kaddr/MemoryMap are 32-bit physical addresses in Apple's x86 boot protocol. */
	if (img.region.pa + img.region.size > 0x100000000ULL) {
		logs("xnu: x86 DRAM must be below 4 GiB (the runtime ZONE_DMA32 allocation did not land there)");
		fki_contig_free(&img.region);
		return -22;
	}
	err = fki_window_l1(XNU_WINDOW_BASE, &x86_pdpt, &pdpt_pa);
	if (err) { logs("xnu: no top-level table for the x86 window"); return err; }
	x86_pdpt_slot = (XNU_WINDOW_BASE >> 30) & 511;
	{
		u64_t lo = img.region.pa & ~0x1fffffULL, hi = (img.region.pa + img.region.size + 0x1fffffULL) & ~0x1fffffULL;
		unsigned g0 = (unsigned)(lo >> 30), g1 = (unsigned)((hi - 1) >> 30);

		if (hi > 0x100000000ULL) { logs("xnu: x86 DRAM must lie below 4 GiB"); return -22; }
		for (unsigned g = g0; g <= g1; g++)
			if (x86_pdpt[x86_pdpt_slot + g]) { logkv("xnu: x86 window slot in use by Linux:", x86_pdpt_slot + g); return -16; }
		/* virtual = base + physical: XNU's static kernel region is ml_static_ptovirt(phys) = phys | 0xffffff8000000000; one PD per GiB */
		for (unsigned g = g0; g <= g1; g++) {
			unsigned long long *pd;

			err = fki_contig_alloc(4096, &x86_pdpages[g]);
			if (err) return err;
			pd = x86_pdpages[g].va;
			for (u64_t a2 = (lo > ((u64_t)g << 30) ? lo : ((u64_t)g << 30)); a2 < hi && (a2 >> 30) == g; a2 += 0x200000ULL)
				pd[(a2 >> 21) & 511] = a2 | (1ULL << 7) | 3ULL;
			fki_window_set(&x86_pdpt[x86_pdpt_slot + g], x86_pdpages[g].pa | 3ULL);
		}
	}
	logs("xnu: x86 bootstrap window mapped");
	err = build_x86_bootstrap_cr3(img.region.pa, img.region.size);
	if (err) return err;

	/* the DRAM block as XNU sees it: virtual base + physical, and the image slid by the block's physical address */
	unsigned char *base = (unsigned char *)(XNU_WINDOW_BASE + img.region.pa);
	img.slide = img.region.pa + image_off - (img.vmlow - XNU_WINDOW_BASE);
	err = macho_copy(&img, base + image_off);
	if (err) return err;
	struct boot_args_x86 *ba = build_boot_x86(base, img.region.pa, img.region.size, image_off, image_size);
	if (!ba) return -22;
	logkv("xnu: x86 image copied to", (u64_t)(base + image_off));
	return enter_arm_init((void *)ba);
#else
	if (img.vmlow < 0xffffffe000000000ULL) { logs("xnu: unexpected link address"); return -22; }

	err = fki_contig_alloc(want, &img.region);
	if (err) { logkv("xnu: contiguous allocation failed, err", (u64_t)err); return err; }
	logkv("xnu: contiguous DRAM at phys", img.region.pa);
	logkv("xnu: contiguous DRAM size", img.region.size);
	if (img.region.pa & 0x1fffff) { logs("xnu: region not 2 MiB aligned"); return -22; }

	err = fki_contig_alloc(4096, &l2page);
	if (err) return err;
	unsigned long long *l2 = l2page.va;
	unsigned first = (XNU_WINDOW_BASE >> 21) & 511;
	/*
	 * One bootstrap L2 table: map what fits in the window's 1 GiB L1 slot. XNU only touches the image, the
	 * boot data and its first bootstrap allocations before it hands us its own kernel L1 entries (stage 210),
	 * which map all of its DRAM, so DRAM beyond the slot needs no bootstrap mapping.
	 */
	u64_t boot_map = img.region.size;
	if (boot_map > ((u64_t)(512 - first) << 21)) boot_map = (u64_t)(512 - first) << 21;
	if (boot_map < image_off + image_size + 0x60000 + BOOT_EXTRA + (64ULL << 20)) {
		logs("xnu: image and boot data do not fit in the bootstrap window"); return -22;
	}
	logkv("xnu: bootstrap window base", XNU_WINDOW_BASE);
	logkv("xnu: bootstrap window bytes", boot_map);
	for (u64_t o = 0; o < boot_map; o += 0x200000) {
		/* 2 MiB block: normal WB (AttrIdx 0 in Linux's MAIR), inner shareable, AF, EL1 RWX, UXN */
		l2[first + (o >> 21)] = (img.region.pa + o) | (1ULL << 54) | (1ULL << 10) | (3ULL << 8) | 1;
	}
	unsigned long long *l1; fki_u64 l1pa;
	err = fki_window_l1(XNU_WINDOW_BASE, &l1, &l1pa);
	if (err) { logs("xnu: no L1 table for the top window"); return err; }
	unsigned idx = (XNU_WINDOW_BASE >> 30) & 511;
	logkv("xnu: top window L1 table at phys", l1pa);
	logkv("xnu: L1 slot", idx);
	if (l1[idx]) { logkv("xnu: L1 slot already used by Linux:", l1[idx]); return -16; }
	window_slot = &l1[idx];
	window_l1 = l1;
	window_owned[idx] = 1;
	fki_window_set(window_slot, l2page.pa | 3);
	logs("xnu: bootstrap window mapped");

	unsigned char *base = (unsigned char *)XNU_WINDOW_BASE;
	macho_copy(&img, base + image_off);
	img.slide = 0;
	struct boot_args_v2 *ba = build_boot(base, img.region.pa, img.region.size, image_off, image_size);
	if (!ba) return -22;
	return enter_arm_init(ba);
#endif
}

static int __init xnu_init(void)
{
	const void *data; unsigned long size;
	int err;

	if (fki_version() != 0)
		return -22;
#ifdef CONFIG_X86_64
	logkv("xnu: module .text base", (u64_t)(unsigned long)THIS_MODULE->mem[MOD_TEXT].base);	/* maps a fault RIP to a symbol */
#endif
	if (ramdisk) {
		err = fki_blob_get(ramdisk, &rd_data, &rd_size, &rd_blob);
		if (err) { logkv("xnu: cannot read the RAM disk, err", (u64_t)err); return err; }
	}
	if (trustcache) {
		err = fki_blob_get(trustcache, &tc_data, &tc_size, &tc_blob);
		if (err) { logkv("xnu: cannot read the trust cache, err", (u64_t)err); return err; }
	}
	if (osk) {
		const void *k; unsigned long ksz; void *kblob;

		err = fki_blob_get(osk, &k, &ksz, &kblob);
		if (err) { logkv("xnu: cannot read the osk file, err", (u64_t)err); return err; }
		if (ksz == sizeof(osk_key) + 1 && ((const char *)k)[sizeof(osk_key)] == '\n') ksz--;
		if (ksz != sizeof(osk_key)) {
			logkv("xnu: osk file must hold 64 bytes, size", (u64_t)ksz);
			fki_blob_put(kblob);
			return -22;
		}
		x_memcpy(osk_key, k, sizeof(osk_key));
		osk_ok = 1;
		fki_blob_put(kblob);
		logs("xnu: SMC OSK key loaded (64 bytes)");
	}
	if (console_in) {
		fki_u64 sz = 0;
		ci_file = fki_file_open(console_in, 0, &sz);
		ci_off = sz;	/* only what is written after the load */
		if (!ci_file) logs("xnu: cannot open console_in");
	}
	if (keystore) {
		fki_u64 sz;
		ks_file = fki_file_open(keystore, 1, &sz);
		if (!ks_file) logs("xnu: cannot open the keystore file");
	}
	if (input_in) {
		fki_u64 sz = 0;
		in_file = fki_file_open(input_in, 0, &sz);
		in_off = sz & ~7ULL;	/* only what is written after the load */
		if (!in_file) logs("xnu: cannot open input_in");
	}
	if (disk) {
		dk_file = fki_file_open(disk, 1, &dk_size);
		if (!dk_file) { logs("xnu: cannot open the block disk"); return -2; }
		logkv("xnu: block disk bytes", dk_size);
	}
	if (hostdisk) {
		hd_file = fki_file_open(hostdisk, hostdisk_rw, &hd_size);
		if (!hd_file) { logs("xnu: cannot open the host disk"); return -2; }
		logkv("xnu: host disk bytes", hd_size);
	}
	err = fki_blob_get(image, &data, &size, &blob);
	if (err) { logkv("xnu: cannot read image, err", (u64_t)err); return err; }
#ifdef CONFIG_X86_64
	err = macho_load(&img, data, size, ~0UL);	/* parse only: run_m2b places the image itself */
#else
	err = macho_load(&img, data, size, mode == 3 ? ~0UL : mode == 2 ? (unsigned long)ram_mb << 20 : 0);
#endif
	if (err) { logkv("xnu: load failed", (u64_t)err); fki_blob_put(blob); blob = 0; return err; }
	logkv("xnu: image vmlow", img.vmlow);
	logkv("xnu: image size", img.vmhigh - img.vmlow);
	if (mode != 3) {
		logkv("xnu: region at", (u64_t)img.region.va);
		logkv("xnu: region size", img.region.size);
	}

	fki_random(XNU_KEYS, sizeof(*XNU_KEYS));
	XNU_KEYS->sctlr_en = ~0ULL;

#ifdef CONFIG_X86_64
	/* x86 has no ARM L1 window trick in mode 2a: always use the contiguous path. */
	return mode == 1 ? run_m1() : run_m2b();
#else
	return mode == 1 ? run_m1() : mode == 3 ? run_m2b() : run_m2a();
#endif
}

static void __exit xnu_exit(void)
{
	if (window_l1) {
		int last = -1;
		for (int i = 0; i < 512; i++) if (window_owned[i]) { window_l1[i] = 0; last = i; }
		if (last >= 0) fki_window_set(&window_l1[last], 0);
	}
#ifdef CONFIG_X86_64
	for (unsigned g = 0; g < 4; g++) {
		if (x86_pdpt && x86_pdpages[g].va && x86_pdpt[x86_pdpt_slot + g]) {
			x86_pdpt[x86_pdpt_slot + g] = 0;
			fki_window_set(&x86_pdpt[x86_pdpt_slot + g], 0);
		}
		if (x86_pdpages[g].va) fki_contig_free(&x86_pdpages[g]);
	}
	free_x86_bootstrap_cr3();
	if (img.region.va) fki_contig_free(&img.region);
#else
	if (mode == 3) {
		if (img.region.va) fki_contig_free(&img.region);
		if (l2page.va) fki_contig_free(&l2page);
	} else if (img.region.va) fki_region_free(&img.region);
#endif
	if (blob) fki_blob_put(blob);
	if (rd_blob) fki_blob_put(rd_blob);
	if (tc_blob) fki_blob_put(tc_blob);
	if (hd_file) fki_file_close(hd_file);
	if (ks_file) fki_file_close(ks_file);
	if (dk_file) fki_file_close(dk_file);
	if (ci_file) fki_file_close(ci_file);
	if (in_file) fki_file_close(in_file);
}

module_init(xnu_init);
module_exit(xnu_exit);
MODULE_LICENSE("Proprietary");	/* APSL-2.0 side: not GPL-compatible; taints the kernel like ZFS */
MODULE_DESCRIPTION("XNU personality (PoC)");
