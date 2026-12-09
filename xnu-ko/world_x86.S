// SPDX-License-Identifier: APSL-2.0
/*
 * x86_64 world switch for hosted XNU.
 *
 * XNU owns IDT/GDT/TSS, CR3 and %gs (cpu_data) while it runs. Linux's copies are saved
 * in struct xnu_world on entry and restored before every upcall, because Linux reads
 * `current` through %gs and its kernel #PF path must never see XNU's descriptors.
 * The save-area offsets below mirror world.h (checked with _Static_assert there).
 *
 * No CR3 handoff: XNU uses its own page tables. The host only maps the image temporarily
 * to copy it into place and to give vstart a boot-args address.
 */
#include <linux/linkage.h>
#include <asm/linkage.h>
#include <asm/unwind_hints.h>

#define W_RBX 0
#define W_RBP 8
#define W_R12 16
#define W_R13 24
#define W_R14 32
#define W_R15 40
#define W_RSP 48
#define W_LGS 56
#define W_LKGS 64
#define W_LCR3 72
#define W_LIDT 80
#define W_LGDT 96
#define W_LTR 112
#define W_FLAGS 120
#define W_KEYS 128
#define W_XRBX 216
#define W_XRBP 224
#define W_XR12 232
#define W_XR13 240
#define W_XR14 248
#define W_XR15 256
#define W_XRSP 264
#define W_XGS 272
#define W_XKGS 280
#define W_XCR3 288
#define W_XIDT 304
#define W_XGDT 320
#define W_XTR 336
#define W_LCR4 344
#define W_LSCET 352
#define W_XCR4 360
#define W_LGDTRW 368
#define W_LCS 376
#define W_LSS 384
#define W_LDS 392
#define W_LES 400
#define W_LFSB 408
#define W_XCS 416
#define W_XSS 424
#define W_XDS 432
#define W_XES 440
#define W_XFSB 448
#define MSR_FS_BASE 0xc0000100
#define W_HSTK 456
#define W_XCR0 464
#define W_LXCR0 472
#define W_XXCR0 480
#define W_XFPU 488
#define W_XFPUL 496
#define MSR_S_CET 0x6a2

#define MSR_GS_BASE 0xc0000101
#define MSR_KERNEL_GS_BASE 0xc0000102

/* Read an MSR into %r9 (clobbers %rax/%rdx/%rcx). */
.macro rdmsr_r9 msr
	movl	$\msr, %ecx
	rdmsr
	movl	%eax, %eax			/* zero-extend the low half: it was being dropped */
	shlq	$32, %rdx
	orq	%rdx, %rax
	movq	%rax, %r9
.endm

/* Write %r9 to an MSR (clobbers %rax/%rdx/%rcx, preserves %r9). */
.macro wrmsr_r9 msr
	movl	$\msr, %ecx
	movq	%r9, %rax
	movq	%r9, %rdx
	shrq	$32, %rdx
	wrmsr
.endm


/*
 * CR4 and CET state. XNU rewrites CR4 (PCIDE, SMEP, CET off, ...) and its code has no ENDBR landing pads, but Linux
 * runs with CR4.CET and IA32_S_CET.ENDBR_EN set, so the first indirect jump into XNU would raise #CP. While XNU runs
 * IBT enforcement is turned off; Linux's CR4 and S_CET are saved on entry and put back on every return to Linux.
 * Loading a CR3 with PCID bits needs CR4.PCIDE already set, and setting PCIDE needs CR3[11:0] == 0, so CR3 is loaded
 * twice (without, then with the PCID) around the final CR4 write.
 */
.macro SAVE_LINUX_CR4
	movq	%cr4, %r9
	movq	%r9, W_LCR4(%r8)
	movq	$0, W_LSCET(%r8)
	btq	$23, %r9			/* CR4.CET */
	jnc	.Lsl\@
	movl	$MSR_S_CET, %ecx
	rdmsr
	shlq	$32, %rdx
	orq	%rdx, %rax
	movq	%rax, W_LSCET(%r8)
.Lsl\@:
.endm

/* IBT enforcement off (only if Linux had it on), for as long as XNU runs. */
.macro IBT_OFF
	movq	W_LSCET(%r8), %rax
	testq	%rax, %rax
	jz	.Lio\@
	btrq	$2, %rax			/* ENDBR_EN */
	movq	%rax, %rdx
	shrq	$32, %rdx
	movl	$MSR_S_CET, %ecx
	wrmsr
.Lio\@:
.endm

/* Load CR4 = \cr4 and CR3 = \cr3 (save-area offsets of the pair), in the order the CPU accepts. */
.macro LOAD_CR34 cr3 cr4
	movq	\cr4(%r8), %r9
	btrq	$17, %r9			/* PCIDE off first */
	movq	%r9, %cr4
	movq	\cr3(%r8), %r9
	andq	$~0xfff, %r9
	movq	%r9, %cr3
	movq	\cr4(%r8), %r9
	movq	%r9, %cr4
	movq	\cr3(%r8), %r9
	movq	%r9, %cr3
.endm

/* Everything of Linux's CR/CET state, for the return to Linux. */
.macro RESTORE_LINUX_CR_HOOK
	/* hook calls see XNU's address space (a1 is a pointer into XNU memory); XNU's tables carry Linux's whole kernel half */
	LOAD_CR34 W_XCR3 W_LCR4
	clts
	movq	W_LSCET(%r8), %rax
	testq	%rax, %rax
	jz	.Lrh\@
	movq	%rax, %rdx
	shrq	$32, %rdx
	movl	$MSR_S_CET, %ecx
	wrmsr
.Lrh\@:
.endm

.macro RESTORE_LINUX_CR
	LOAD_CR34 W_LCR3 W_LCR4
	clts
	movq	W_LSCET(%r8), %rax
	testq	%rax, %rax
	jz	.Lrl\@
	movq	%rax, %rdx
	shrq	$32, %rdx
	movl	$MSR_S_CET, %ecx
	wrmsr
.Lrl\@:
.endm


/*
 * LTR faults (#GP) when the TSS descriptor is already marked busy, and it also writes the busy bit back into the GDT, which
 * faults (#PF) on a read-only mapping. Linux's own GDT is read-only (cpu_entry_area) and CR0.WP cannot be cleared under
 * CR4.CET, so Linux's TR is reloaded the way load_direct_gdt()/load_fixmap_gdt() do it: point GDTR at the writable alias,
 * clear the busy bit, LTR, then put the read-only GDT back. XNU's GDT is ordinary writable memory: clear the bit, LTR.
 */
.macro LTR_LINUX
	subq	$16, %rsp
	movzwl	W_LGDT(%r8), %eax
	movw	%ax, (%rsp)
	movq	W_LGDTRW(%r8), %rdx
	movq	%rdx, 2(%rsp)
	lgdt	(%rsp)
	movzwl	W_LTR(%r8), %eax
	andl	$0xfff8, %eax
	addq	%rax, %rdx
	andb	$0xfd, 5(%rdx)		/* busy (type 0xb) -> available (0x9) */
	movzwl	W_LTR(%r8), %eax
	ltr	%ax
	lgdt	W_LGDT(%r8)
	addq	$16, %rsp
.endm

.macro LTR_XNU
	movzwl	W_XTR(%r8), %eax
	movq	W_XGDT+2(%r8), %rdx
	andl	$0xfff8, %eax
	addq	%rax, %rdx
	andb	$0xfd, 5(%rdx)		/* busy -> available */
	movzwl	W_XTR(%r8), %eax
	ltr	%ax
.endm

/*
 * Segment registers. Each world has its own GDT and its own selector values (Linux: CS 0x10, SS null; XNU: CS 0x8, SS 0x18), and
 * CS decides "kernel or user?" in both kernels' exception stubs, so swapping the GDT is not enough: reload CS (far return),
 * SS, DS, ES and the FS base (Linux's holds the current task's TLS) together with it. The GDT must already be the right one.
 */
.macro SAVE_XCR0 field
	pushq	%rax
	pushq	%rcx
	pushq	%rdx
	xorl	%ecx, %ecx
	xgetbv
	shlq	$32, %rdx
	orq	%rdx, %rax
	movq	%rax, \field(%r8)
	popq	%rdx
	popq	%rcx
	popq	%rax
.endm

.macro LOAD_XCR0 field
	pushq	%rax
	pushq	%rcx
	pushq	%rdx
	movq	\field(%r8), %rax
	testq	%rax, %rax
	jz	.Lxc\@
	movq	%rax, %rdx
	shrq	$32, %rdx
	xorl	%ecx, %ecx
	xsetbv
.Lxc\@:
	popq	%rdx
	popq	%rcx
	popq	%rax
.endm

.macro SAVE_SEGS cs ss ds es fsb
	xorl	%eax, %eax
	movw	%cs, %ax
	movq	%rax, \cs(%r8)
	movw	%ss, %ax
	movq	%rax, \ss(%r8)
	movw	%ds, %ax
	movq	%rax, \ds(%r8)
	movw	%es, %ax
	movq	%rax, \es(%r8)
	xorq	%r9, %r9
	rdmsr_r9 MSR_FS_BASE
	movq	%r9, \fsb(%r8)
.endm

/*
 * XNU never reloads CS/SS/DS/ES itself (it relies on the descriptor caches it was entered with), so what is saved at an upcall is the
 * host's own selectors, which mean something else in XNU's GDT (0x18 is a ring-3 code segment there). XNU's GDT is fixed:
 * KERNEL64_CS 0x08, null data selectors.
 */
.macro XNU_SEL_CONST
	movq	$0x08, W_XCS(%r8)
	movq	$0, W_XSS(%r8)
	movq	$0, W_XDS(%r8)
	movq	$0, W_XES(%r8)
.endm

.macro LOAD_SEGS cs ss ds es fsb
	movq	\ss(%r8), %rax
	movw	%ax, %ss
	movq	\ds(%r8), %rax
	movw	%ax, %ds
	movq	\es(%r8), %rax
	movw	%ax, %es
	movq	\fsb(%r8), %r9
	wrmsr_r9 MSR_FS_BASE
	pushq	\cs(%r8)
	leaq	.Lcs\@(%rip), %rax
	pushq	%rax
	lretq
.Lcs\@:
.endm

/*
 * Trace markers for the VM harness: with -DXNU_DEBUGCON each DBGC writes one byte to port 0xe9 (QEMU's -debugcon), so the last
 * marker before a fault shows how far the world switch got without a debugger. Compiled out otherwise.
 */
#ifdef XNU_DEBUGCON
.macro DBGC ch
	pushq	%rax
	pushq	%rdx
	movl	$\ch, %eax
	movw	$0xe9, %dx
	outb	%al, %dx
	popq	%rdx
	popq	%rax
.endm
#else
.macro DBGC ch
.endm
#endif

/*
 * Restore all Linux state and return to the caller of xnu_world_switch_in. r8 = this
 * CPU's save area, r12 = result. Expanded inside each function so objtool sees a real
 * return in each and never mistakes a world switch for a noreturn function.
 */
.macro WORLD_EXIT
	RESTORE_LINUX_CR
	lidt	W_LIDT(%r8)
	lgdt	W_LGDT(%r8)
	LTR_LINUX
	LOAD_SEGS W_LCS W_LSS W_LDS W_LES W_LFSB
	LOAD_XCR0 W_LXCR0
	movq	W_LGS(%r8), %r9
	wrmsr_r9 MSR_GS_BASE
	movq	W_LKGS(%r8), %r9
	wrmsr_r9 MSR_KERNEL_GS_BASE
	movq	W_FLAGS(%r8), %rdi
	leaq	W_KEYS(%r8), %rsi
	movq	%r12, W_FLAGS(%r8)	/* stash result across fki_leave */
	call	fki_leave
	movq	W_RSP(%r8), %rsp
	addq	$24, %rsp
	movq	W_RBX(%r8), %rbx
	movq	W_RBP(%r8), %rbp
	movq	W_R12(%r8), %r12
	movq	W_R13(%r8), %r13
	movq	W_R14(%r8), %r14
	movq	W_R15(%r8), %r15
	movq	W_FLAGS(%r8), %rax	/* the stashed result */
	popq	%r15
	popq	%r14
	popq	%r13
	popq	%r12
	popq	%rbx
	popq	%rbp
	RET
.endm

/*
 * xnu_world_switch_in(w, fn, arg): %rdi = w, %rsi = fn, %rdx = arg.
 */
SYM_FUNC_START(xnu_world_switch_in)
	ENDBR
	pushq	%rbp
	pushq	%rbx
	pushq	%r12
	pushq	%r13
	pushq	%r14
	pushq	%r15
	subq	$24, %rsp
	movq	%rdi, 0(%rsp)
	movq	%rsi, 8(%rsp)
	movq	%rdx, 16(%rsp)
	movq	%rdi, %r8

	movq	%rbx, W_RBX(%r8)
	movq	%rbp, W_RBP(%r8)
	movq	%r12, W_R12(%r8)
	movq	%r13, W_R13(%r8)
	movq	%r14, W_R14(%r8)
	movq	%r15, W_R15(%r8)
	movq	%rsp, W_RSP(%r8)

	xorq	%r9, %r9
	rdmsr_r9 MSR_GS_BASE
	movq	%r9, W_LGS(%r8)
	xorq	%r9, %r9
	rdmsr_r9 MSR_KERNEL_GS_BASE
	movq	%r9, W_LKGS(%r8)
	movq	%cr3, %r9
	movq	%r9, W_LCR3(%r8)
	SAVE_LINUX_CR4
	SAVE_SEGS W_LCS W_LSS W_LDS W_LES W_LFSB
	SAVE_XCR0 W_LXCR0
	sidt	W_LIDT(%r8)
	sgdt	W_LGDT(%r8)
	str	%ax
	movzwl	%ax, %eax
	movq	%rax, W_LTR(%r8)

	xorl	%edi, %edi			/* x86 has no PAC keys */
	leaq	W_KEYS(%r8), %rsi
	call	fki_enter			/* IRQs and preemption off; returns saved flags in %rax */
	movq	%rax, W_FLAGS(%r8)
	movq	0(%rsp), %r8

	/* XNU state is zero on the first call: vstart installs it before its first upcall. */
	movq	W_XGS(%r8), %r9
	testq	%r9, %r9
	jz	1f
	wrmsr_r9 MSR_GS_BASE
1:	movq	W_XKGS(%r8), %r9
	testq	%r9, %r9
	jz	2f
	wrmsr_r9 MSR_KERNEL_GS_BASE
2:	movq	W_XCR3(%r8), %r9
	testq	%r9, %r9
	jz	3f
	LOAD_CR34 W_XCR3 W_XCR4
3:	cmpw	$0, W_XIDT(%r8)
	je	4f
	lidt	W_XIDT(%r8)
4:	cmpw	$0, W_XGDT(%r8)
	je	5f
	lgdt	W_XGDT(%r8)
5:	cmpw	$0, W_XTR(%r8)
	je	6f
	LTR_XNU
6:
	cmpq	$0, W_XCS(%r8)
	je	.Lfirst_entry
	XNU_SEL_CONST
	LOAD_SEGS W_XCS W_XSS W_XDS W_XES W_XFSB
.Lfirst_entry:
	IBT_OFF
	movq	8(%rsp), %r11			/* fn */
	movq	16(%rsp), %rdi			/* arg */
	movq	%r8, %r12			/* r12 is callee-saved across fn and xnu_hook */
	call	__x86_indirect_thunk_r11
	movq	%r12, %r8			/* w */
	xorl	%r12d, %r12d			/* fn returned normally */
	WORLD_EXIT
SYM_FUNC_END(xnu_world_switch_in)
	/* Objtool cannot describe a return onto the saved stack frame. */
	.pushsection .discard.func_stack_frame_non_standard,"a"
	.quad	xnu_world_switch_in
	.quad	xnu_world_abort
	.popsection

/*
 * xnu_world_abort(w): entered from an upcall that asked to end the run. Never returns
 * to XNU; unwinds straight to xnu_world_switch_in's caller with result 1.
 */
SYM_FUNC_START(xnu_world_abort)
	ENDBR
	movq	%rdi, %r8
	movl	$1, %r12d
	WORLD_EXIT
SYM_FUNC_END(xnu_world_abort)

/*
 * xnu_world_upcall_asm(w, stage, a1, a2): the address in XNU's linux64_hook.
 */
SYM_FUNC_START(xnu_world_upcall_asm)
	ENDBR
	/*
	 * Interrupts off for the whole switch, whatever the caller had: an interrupt between the IDT and GS swaps lands in the
	 * wrong kernel's stub with the other kernel's GS (seen: a virtio-blk interrupt with XNU's IDT and Linux's GS, looping
	 * on #PF in ks_dispatch_kernel). XNU calls the hook from code that runs with interrupts on (the hosted md strategy).
	 * The caller's RFLAGS (IF included) comes back with the popfq after XNU's state is restored.
	 */
	pushfq
	cli
	pushq	%rbp
	pushq	%rbx
	pushq	%r12
	pushq	%r13
	pushq	%r14
	pushq	%r15
	subq	$40, %rsp
	movq	%rdi, 0(%rsp)
	movq	%rsi, 8(%rsp)
	movq	%rdx, 16(%rsp)
	movq	%rcx, 24(%rsp)
	movq	%rdi, %r8
	DBGC 65

	movq	%rbx, W_XRBX(%r8)
	movq	%rbp, W_XRBP(%r8)
	movq	%r12, W_XR12(%r8)
	movq	%r13, W_XR13(%r8)
	movq	%r14, W_XR14(%r8)
	movq	%r15, W_XR15(%r8)
	movq	%rsp, W_XRSP(%r8)

	xorq	%r9, %r9
	rdmsr_r9 MSR_GS_BASE
	movq	%r9, W_XGS(%r8)
	xorq	%r9, %r9
	rdmsr_r9 MSR_KERNEL_GS_BASE
	movq	%r9, W_XKGS(%r8)
	movq	%cr3, %r9
	movq	%r9, W_XCR3(%r8)
	movq	%cr4, %r9
	movq	%r9, W_XCR4(%r8)
	movq	%cr0, %r9
	movq	%r9, W_XCR0(%r8)
	SAVE_XCR0 W_XXCR0
	/*
	 * XNU's live FPU/vector registers belong to the thread that was running: x86 XNU saves them only when it switches
	 * threads. The hook's Linux code reuses them (replayed interrupts, SIMD in softirqs, other tasks run by a yield or
	 * an idle sleep), so keep them in the world's XSAVE area across EVERY upcall, saved and restored with XNU's XCR0
	 * loaded, whatever CR0.TS says (skipping when TS was set still let corruption through). XSAVE needs TS clear;
	 * XNU's CR0, TS included, is put back after the XRSTOR on the way out.
	 */
	movq	$0, W_XFPUL(%r8)
	movq	W_XFPU(%r8), %rcx
	testq	%rcx, %rcx
	jz	7f
	clts
	movq	$0, 512(%rcx)			/* XSTATE_BV: XSAVE leaves bits outside the mask as they were, and an */
						/* early upcall (XNU still on Linux's XCR0, with PKRU) would make XRSTOR #GP */
	movq	W_XXCR0(%r8), %rax
	movq	%rax, %rdx
	shrq	$32, %rdx
	xsave64	(%rcx)
	movq	$1, W_XFPUL(%r8)
7:
	SAVE_SEGS W_XCS W_XSS W_XDS W_XES W_XFSB
	sidt	W_XIDT(%r8)
	sgdt	W_XGDT(%r8)
	str	%ax
	movzwl	%ax, %eax
	movq	%rax, W_XTR(%r8)

	/*
	 * XNU runs on thread stacks it allocated in its own kernel map; those addresses do not exist under Linux's CR3. Move the
	 * 40-byte argument frame to a host-owned stack (in Linux's direct map, which XNU's tables also carry) before CR3 changes.
	 * The XNU stack is left untouched; W_XRSP brings it back on resume.
	 */
	movq	W_HSTK(%r8), %rax
	subq	$40, %rax
	movq	0(%rsp), %r9
	movq	%r9, 0(%rax)
	movq	8(%rsp), %r9
	movq	%r9, 8(%rax)
	movq	16(%rsp), %r9
	movq	%r9, 16(%rax)
	movq	24(%rsp), %r9
	movq	%r9, 24(%rax)
	movq	32(%rsp), %r9
	movq	%r9, 32(%rax)
	movq	%rax, %rsp
	UNWIND_HINT_UNDEFINED

	/* Hand Linux its own machine state back before any C code here touches `current`. */
	DBGC 66
	RESTORE_LINUX_CR_HOOK
	DBGC 98
	lidt	W_LIDT(%r8)
	lgdt	W_LGDT(%r8)
	LTR_LINUX
	LOAD_SEGS W_LCS W_LSS W_LDS W_LES W_LFSB
	LOAD_XCR0 W_LXCR0
	movq	W_LGS(%r8), %r9
	wrmsr_r9 MSR_GS_BASE
	movq	W_LKGS(%r8), %r9
	wrmsr_r9 MSR_KERNEL_GS_BASE

	movq	8(%rsp), %rdi			/* stage */
	movq	16(%rsp), %rsi			/* a1 */
	movq	24(%rsp), %rdx			/* a2 */
	movq	%r8, %r12
	DBGC 67
	call	xnu_hook
	DBGC 68
	testq	%rax, %rax
	jnz	9f
	movq	%r12, %r8

	/* Resume XNU with exactly the machine state it left with. */
	LOAD_CR34 W_XCR3 W_XCR4
	LOAD_XCR0 W_XXCR0
	cmpq	$0, W_XFPUL(%r8)		/* XNU's vector state, as the upcall found it (CR0.TS is clear here) */
	je	8f
	movq	W_XFPU(%r8), %rcx
	movq	W_XXCR0(%r8), %rax
	movq	%rax, %rdx
	shrq	$32, %rdx
	xrstor64 (%rcx)
8:
	movq	W_XCR0(%r8), %r9
	movq	%r9, %cr0
	DBGC 69
	IBT_OFF
	lidt	W_XIDT(%r8)
	lgdt	W_XGDT(%r8)
	DBGC 70
	LTR_XNU
	DBGC 71
	XNU_SEL_CONST
	LOAD_SEGS W_XCS W_XSS W_XDS W_XES W_XFSB
	DBGC 72
	movq	W_XGS(%r8), %r9
	wrmsr_r9 MSR_GS_BASE
	movq	W_XKGS(%r8), %r9
	wrmsr_r9 MSR_KERNEL_GS_BASE
	DBGC 73
	movq	W_XRSP(%r8), %rsp
	addq	$40, %rsp
	movq	W_XRBX(%r8), %rbx
	movq	W_XRBP(%r8), %rbp
	movq	W_XR12(%r8), %r12
	movq	W_XR13(%r8), %r13
	movq	W_XR14(%r8), %r14
	movq	W_XR15(%r8), %r15
	xorl	%eax, %eax
	popq	%r15
	popq	%r14
	popq	%r13
	popq	%r12
	popq	%rbx
	popq	%rbp
	popfq
	RET
9:	movq	%r12, %rdi
	call	xnu_world_abort
	ud2					/* xnu_world_abort never returns */
SYM_FUNC_END(xnu_world_upcall_asm)

SYM_FUNC_START(xnu_world_fault_abort)
	ENDBR
	xorl	%eax, %eax
	RET
SYM_FUNC_END(xnu_world_fault_abort)

SYM_FUNC_START(xnu_fault_tramp)
	ENDBR
	RET
SYM_FUNC_END(xnu_fault_tramp)
