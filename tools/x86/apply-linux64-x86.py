#!/usr/bin/env python3
"""Apply the x86_64 LINUX64 hosted machine layer to the staged XNU tree.

Idempotent: each edit is asserted to be present exactly once, and a marker
comment makes a second run a no-op. Keeps the native paths intact behind
`if (!linux64_hook)`, so the same tree still boots on hardware.
"""
import os
import sys

TREE = "/home/deck/xnulinux-build/xnu12377"
MARK = "/* LINUX64-X86 */\n"


def edit(rel, old, new):
    path = os.path.join(TREE, rel)
    with open(path, "r") as f:
        text = f.read()
    if new in text:
        print("already applied", rel)
        return
    n = text.count(old)
    if n != 1:
        sys.exit(f"{rel}: expected one anchor, found {n}: {old[:90]!r}")
    with open(path, "w") as f:
        f.write(text.replace(old, new, 1))
    print("patched", rel)


FILES = os.path.join(os.path.dirname(os.path.realpath(__file__)), "xnu-files")
if not os.path.isdir(FILES):
    FILES = "/home/deck/Documents/Default Project/xnulinux/tools/x86/xnu-files"


def put(rel):
    """Install a whole new file (tools/x86/xnu-files/REL) into the tree, when missing or different."""
    with open(os.path.join(FILES, rel), "rb") as f:
        data = f.read()
    path = os.path.join(TREE, rel)
    if os.path.exists(path) and open(path, "rb").read() == data:
        print("already applied", rel)
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    print("installed", rel)


# ---------------------------------------------------------------- i386_init.c
edit("osfmk/i386/i386_init.c",
     "#include <libkern/kernel_mach_header.h>\n#include <mach/dyld_kernel_fixups.h>\n",
     "#include <libkern/kernel_mach_header.h>\n#include <mach/dyld_kernel_fixups.h>\n"
     + MARK + "#include <linux64/linux64.h>\n")

edit("osfmk/i386/i386_init.c",
     "static boot_args        *kernelBootArgs;\n",
     "static boot_args        *kernelBootArgs;\n\n"
     + MARK +
     "/* The hosted machine layer's state; xnu.ko writes linux64_hook/slide before entering vstart. */\n"
     "uintptr_t               linux64_hook;\n"
     "uintptr_t               linux64_slide;\n" + MARK +
     "uintptr_t               linux64_hostmap;\t/* VA of 2 pages: Linux's PML4, then Linux's PDPT under PML4[511] */\n"
     "unsigned int            linux64_vint[LINUX64_CPU_SLOTS];\n"
     "unsigned int            linux64_ipi_pending[LINUX64_CPU_SLOTS];\n"
     "unsigned long           linux64_dbg[LINUX64_NCOUNTERS];\n")

edit("osfmk/i386/i386_init.c",
     "\tphysmap_base = new_physmap_base;\n\tphysmap_max = new_physmap_max;\n\tset_cr3_raw((uintptr_t)ID_MAP_VTOP(IdlePML4));\n",
     "\tphysmap_base = new_physmap_base;\n\tphysmap_max = new_physmap_max;\n"
     "\tset_cr3_raw((uintptr_t)ID_MAP_VTOP(IdlePML4));\n")

edit("osfmk/i386/i386_init.c",
     "__attribute__((noreturn))\nvoid\nvstart(vm_offset_t boot_args_start)\n",
     MARK +
     "/* LINUX64: a failed assert() has no XNU vector while hosted; let the host decide. */\n"
     "void\n"
     "linux64_assert_report(const char *file, int line, const char *expr)\n"
     "{\n"
     "\tstruct linux64_assert_info a = { file, line, expr };\n"
     "\tlinux64_call(LINUX64_CALL_ASSERT, &a);\n"
     "}\n\n"
     "/* LINUX64: a secondary CPU. xnu.ko's thread for it enters here (start_cpu: LINUX64_CALL_CPU_START) on the kernel page\n"
     " * tables; it takes vstart's AP path with its cpu number from cpu_data (the LAPIC is Linux's: no APIC id to look up). */\n"
     "static int linux64_ap_cpu[LINUX64_CPU_SLOTS];\n"
     "void linux64_cpu_entry(cpu_data_t *cpu_data_ptr);\n"
     "void\n"
     "linux64_cpu_entry(cpu_data_t *cpu_data_ptr)\n"
     "{\n"
     "\tlinux64_ap_cpu[linux64_cpu_slot()] = cpu_data_ptr->cpu_number;\n"
     "\tvstart(0);\n"
     "}\n\n"
     "__attribute__((noreturn))\nvoid\nvstart(vm_offset_t boot_args_start)\n")

edit("osfmk/i386/i386_init.c",
     "\tif (is_boot_cpu) {\n\t\tvstart_idt_init(TRUE);\n\t\tpostcode(VSTART_IDT_INIT);\n\n"
     "\t\t/*\n"
     "\t\t * Ensure that any %gs-relative access results in an immediate fault\n"
     "\t\t * until gsbase is properly initialized below\n"
     "\t\t */\n\t\twrmsr64(MSR_IA32_GS_BASE, EARLY_GSBASE_MAGIC);\n",
     "\tif (is_boot_cpu) {\n\t\tvstart_idt_init(TRUE);\n\t\tpostcode(VSTART_IDT_INIT);\n\n"
     "\t\t/*\n"
     "\t\t * Ensure that any %gs-relative access results in an immediate fault\n"
     "\t\t * until gsbase is properly initialized below\n"
     "\t\t */\n\t\twrmsr64(MSR_IA32_GS_BASE, EARLY_GSBASE_MAGIC);\n")

edit("osfmk/i386/i386_init.c",
     "\t\tcpu_data_alloc(TRUE);\n\n"
     "\t\tcpu_desc_init(cpu_datap(0));\n"
     "\t\tpostcode(VSTART_CPU_DESC_INIT);\n"
     "\t\tcpu_desc_load(cpu_datap(0));\n\n"
     "\t\tpostcode(VSTART_CPU_MODE_INIT);\n"
     "\t\tcpu_syscall_init(cpu_datap(0)); /* cpu_syscall_init() will be\n"
     "\t\t                                 * invoked on the APs\n"
     "\t\t                                 * via i386_init_slave()\n"
     "\t\t                                 */\n",
     "\t\tcpu_data_alloc(TRUE);\n\n"
     + MARK +
     "\t\t/* LINUX64: XNU owns the IDT/GDT/TSS while it runs; the host saves and restores\n"
     "\t\t * Linux's descriptors on every world transition. Keep XNU's own setup native. */\n"
     "\t\tcpu_desc_init(cpu_datap(0));\n"
     "\t\tpostcode(VSTART_CPU_DESC_INIT);\n"
     "\t\tcpu_desc_load(cpu_datap(0));\n\n"
     "\t\tpostcode(VSTART_CPU_MODE_INIT);\n"
     "\t\tcpu_syscall_init(cpu_datap(0)); /* cpu_syscall_init() will be\n"
     "\t\t                                 * invoked on the APs\n"
     "\t\t                                 * via i386_init_slave()\n"
     "\t\t                                 */\n")

edit("osfmk/i386/i386_init.c",
     "\t\t/* Switch to kernel's page tables (from the Boot PTs) */\n\t\tset_cr3_raw((uintptr_t)ID_MAP_VTOP(IdlePML4));\n",
     "\t\t/* Switch to kernel's page tables (from the Boot PTs) */\n"
     "\t\tset_cr3_raw((uintptr_t)ID_MAP_VTOP(IdlePML4));\n")

# -------------------------------------------------------------- i386_vm_init.c
edit("osfmk/i386/i386_vm_init.c",
     "#include <libkern/kernel_mach_header.h>\n",
     "#include <libkern/kernel_mach_header.h>\n" + MARK + "#include <linux64/linux64.h>\n")

edit("osfmk/i386/i386_vm_init.c",
     "\tvm_kernel_slide     = base_address - static_base_address;\n\tif (args->kslide) {\n",
     "\tvm_kernel_slide     = base_address - static_base_address;\n"
     + MARK +
     "\tif (linux64_hook) {\n"
     "\t\t/* xnu.ko already slid and rebased the image; its slide is authoritative. */\n"
     "\t\tvm_kernel_slide = (vm_offset_t)linux64_slide;\n"
     "\t} else if (args->kslide) {\n")

# --------------------------------------------------------------------- pmap.c
edit("osfmk/x86_64/pmap.c",
     "\tkernel_pmap->pm_eptp = 0;\n\n\tpmap_pcid_initialize_kernel(kernel_pmap);\n",
     "\tkernel_pmap->pm_eptp = 0;\n\n"
     + MARK +
     "\tif (linux64_hook) {\n"
     "\t\t/* Hand XNU's kernel root to the host: it copies our upper-half entries into\n"
     "\t\t * Linux's CR3 so both kernels use one set of kernel mappings. */\n"
     "\t\tlinux64_call2(LINUX64_CALL_KERNEL_TABLES, (unsigned long)kernel_pmap->pm_pml4, 0);\n"
     "\t}\n\n"
     "\tpmap_pcid_initialize_kernel(kernel_pmap);\n")
# pmap.c needs the header too; append after a stable early include
edit("osfmk/x86_64/pmap.c",
     "#include <mach/vm_param.h>\n",
     "#include <mach/vm_param.h>\n" + MARK + "#include <linux64/linux64.h>\n")

# ----------------------------------------------------------- machine_routines.c
edit("osfmk/i386/machine_routines.c",
     "#include <i386/machine_routines.h>\n",
     "#include <i386/machine_routines.h>\n" + MARK + "#include <linux64/linux64.h>\n")

edit("osfmk/i386/machine_routines.c",
     "boolean_t\nml_get_interrupts_enabled(void)\n{\n\tunsigned long flags;\n\n\t__asm__ volatile (\"pushf; pop\t%0\":  \"=r\" (flags));\n\treturn (flags & EFL_IF) != 0;\n}\n",
     "boolean_t\nml_get_interrupts_enabled(void)\n{\n\tunsigned long flags;\n\n"
     + MARK +
     "\tif (linux64_hook)\n\t\treturn (LINUX64_VINT != 0);\n\n"
     "\t__asm__ volatile (\"pushf; pop\t%0\":  \"=r\" (flags));\n\treturn (flags & EFL_IF) != 0;\n}\n")

edit("osfmk/i386/machine_routines.c",
     "boolean_t\nml_set_interrupts_enabled(boolean_t enable)\n{\n\tunsigned long flags;\n\tboolean_t istate;\n\n\t__asm__ volatile (\"pushf; pop\t%0\"  :  \"=r\" (flags));\n",
     "boolean_t\nml_set_interrupts_enabled(boolean_t enable)\n{\n\tunsigned long flags;\n\tboolean_t istate;\n\n"
     + MARK +
     "\tif (linux64_hook) {\n"
     "\t\t/* Hardware IF stays clear: Linux takes interrupts only during an upcall. */\n"
     "\t\tistate = (LINUX64_VINT != 0);\n"
     "\t\t" + "/* LINUX64-X86 */ " + "if (enable && !istate && linux64_ipi_pending[linux64_cpu_slot()]) {\n"
     "\t\t\textern void linux64_x86_ipi_take(x86_saved_state_t *regs);\n"
     "\t\t\tlinux64_x86_ipi_take(NULL);\t\t/* an IPI that arrived while interrupts were off */\n"
     "\t\t}\n"
     "\t\tLINUX64_VINT = (enable != FALSE);\n"
     "\t\tif (enable && get_preemption_level() == 0 && (*ast_pending() & AST_URGENT)) {\n"
     "\t\t\t/* real hardware enters ast_taken_kernel() through an interrupt gate, i.e. with interrupts off */\n"
     "\t\t\tLINUX64_VINT = 0;\n"
     "\t\t\tast_taken_kernel();\n"
     "\t\t\tLINUX64_VINT = 1;\n"
     "\t\t}\n"
     "\t\treturn istate;\n"
     "\t}\n\n"
     "\t__asm__ volatile (\"pushf; pop\t%0\"  :  \"=r\" (flags));\n")

edit("osfmk/i386/machine_routines.c",
     "boolean_t\nml_early_set_interrupts_enabled(boolean_t enable)\n{\n\tif (enable == TRUE) {\n",
     "boolean_t\nml_early_set_interrupts_enabled(boolean_t enable)\n{\n"
     + MARK +
     "\tif (linux64_hook)\n\t\treturn FALSE;\n\n"
     "\tif (enable == TRUE) {\n")

# hosted: always log the bootstrap steps (the tunable path does not reach kprintf here), so a stall shows which step it is in
edit("osfmk/kern/startup.c",
     "static inline void\nkernel_bootstrap_log(const char *message)\n{\n\tif ((startup_debug & STARTUP_DEBUG_VERBOSE) &&\n\t    startup_phase >= STARTUP_SUB_KPRINTF) {\n",
     "extern unsigned long linux64_hook;\n" + MARK +
     "static inline void\nkernel_bootstrap_log(const char *message)\n{\n\tif (linux64_hook || ((startup_debug & STARTUP_DEBUG_VERBOSE) &&\n\t    startup_phase >= STARTUP_SUB_KPRINTF)) {\n")
edit("osfmk/kern/startup.c",
     "static inline void\nkernel_bootstrap_thread_log(const char *message)\n{\n\tif ((startup_debug & STARTUP_DEBUG_VERBOSE) &&\n\t    startup_phase >= STARTUP_SUB_KPRINTF) {\n",
     "static inline void\nkernel_bootstrap_thread_log(const char *message)\n{\n\tif (linux64_hook || ((startup_debug & STARTUP_DEBUG_VERBOSE) &&\n\t    startup_phase >= STARTUP_SUB_KPRINTF)) {\n")

edit("osfmk/kern/startup.c",
     "\t\tkprintf(\"kernel_bootstrap: %s\\n\", message);\n",
     "\t\tif (linux64_hook) {\n\t\t\tprintf(\"kernel_bootstrap: %s\\n\", message);\n\t\t} else {\n\t\t\tkprintf(\"kernel_bootstrap: %s\\n\", message);\n\t\t}\n")
edit("osfmk/kern/startup.c",
     "\t\tkprintf(\"kernel_bootstrap_thread: %s\\n\", message);\n",
     "\t\tif (linux64_hook) {\n\t\t\tprintf(\"kernel_bootstrap_thread: %s\\n\", message);\n\t\t} else {\n\t\t\tkprintf(\"kernel_bootstrap_thread: %s\\n\", message);\n\t\t}\n")

# hosted: nothing in the platform matches hfs.kext (no IOMedia), so load the filesystem for the RAM-disk root ourselves before vfs_mountroot
edit("bsd/kern/bsd_init.c",
     "\t/* Mount the root file system. */\n\twhile (TRUE) {\n",
     MARK + "\tif (linux64_hook) {\n"
     "\t\textern OSReturn OSKextLoadKextWithIdentifier(const char *);\n"
     "\t\tOSReturn kr = OSKextLoadKextWithIdentifier(\"com.apple.filesystems.hfs.kext\");\n"
     "\t\tkprintf(\"linux64: load hfs.kext -> 0x%x\\n\", kr);\n"
     "\t\tprintf(\"linux64: load hfs.kext -> 0x%x\\n\", kr);\n"
     "\t}\n"
     "\t/* Mount the root file system. */\n\twhile (TRUE) {\n")
edit("bsd/kern/bsd_init.c",
     "#include <sys/proc_internal.h>\n",
     "#include <sys/proc_internal.h>\n" + MARK + "#include <linux64/linux64.h>\n#include <libkern/OSKextLib.h>\n")

# diagnostic (hosted): which filesystems vfs_mountroot tries, and what each returns
edit("bsd/vfs/vfs_subr.c",
     "\t\tif (!error) {\n\t\t\tif (bdevvp_rootvp != rootvp) {\n",
     MARK + "\t\tif (linux64_hook) {\n\t\t\tprintf(\"linux64: mountroot try %s -> %d\\n\", vfsp->vfc_name, error);\n\t\t}\n"
     "\t\tif (!error) {\n\t\t\tif (bdevvp_rootvp != rootvp) {\n")
edit("bsd/vfs/vfs_subr.c",
     "\tfor (vfsp = vfsconf; vfsp; vfsp = vfsp->vfc_next) {\n\t\tif (vfsp->vfc_mountroot == NULL\n",
     MARK + "\tif (linux64_hook) {\n\t\tfor (vfsp = vfsconf; vfsp; vfsp = vfsp->vfc_next) {\n"
     "\t\t\tprintf(\"linux64: vfs %s mountroot %p flags 0x%x\\n\", vfsp->vfc_name, (void *)vfsp->vfc_mountroot, (unsigned)vfsp->vfc_vfsflags);\n"
     "\t\t}\n\t}\n"
     "\tfor (vfsp = vfsconf; vfsp; vfsp = vfsp->vfc_next) {\n\t\tif (vfsp->vfc_mountroot == NULL\n")
edit("bsd/vfs/kpi_vfs.c",
     "\tdesccount = vfe->vfe_vopcnt;\n\tif ((desccount <= 0) || ((desccount > 8)) || (vfe->vfe_vfsops == (struct vfsops *)NULL)\n",
     MARK + "\tif (linux64_hook) {\n\t\tprintf(\"linux64: vfs_fsadd(%s) vopcnt %d flags 0x%x\\n\", vfe->vfe_fsname, (int)vfe->vfe_vopcnt, (unsigned)vfe->vfe_flags);\n\t}\n"
     "\tdesccount = vfe->vfe_vopcnt;\n\tif ((desccount <= 0) || ((desccount > 8)) || (vfe->vfe_vfsops == (struct vfsops *)NULL)\n")
edit("bsd/vfs/kpi_vfs.c",
     "\t/* Non-threadsafe filesystems are not supported */\n\tif ((vfe->vfe_flags &  (VFS_TBLTHREADSAFE | VFS_TBLFSNODELOCK)) == 0) {\n\t\treturn EINVAL;\n",
     "\t/* Non-threadsafe filesystems are not supported */\n\tif ((vfe->vfe_flags &  (VFS_TBLTHREADSAFE | VFS_TBLFSNODELOCK)) == 0) {\n" + MARK + "\t\tprintf(\"linux64: vfs_fsadd: not threadsafe\\n\");\n\t\treturn EINVAL;\n")
edit("bsd/vfs/kpi_vfs.c",
     "#include <sys/vnode_internal.h>\n",
     "#include <sys/vnode_internal.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("iokit/bsddev/IOKitBSDInit.cpp",
     "kern_return_t\nIOKitBSDInit( void )\n",
     MARK + "extern \"C\" void\nlinux64_rematch_bsd(void)\n{\n"
     "\tIOService *prov = IOService::getResourceService();\n"
     "\t/* already started by IOKit matching (it is with the recovery's collections): a second start registers hfs's sysctls\n"
     "\t * again -> panic \"attempting to register a sysctl at previously registered slot\" */\n"
     "\t/* (its service is not findable by class name: ask the VFS table, giving matching up to 2 s) */\n"
     "\textern int linux64_vfs_registered(const char *name);\n"
     "\tfor (int i = 0; i < 20; i++) {\n"
     "\t\tif (linux64_vfs_registered(\"hfs\")) {\n"
     "\t\t\tprintf(\"linux64: hfs already started by matching\\n\");\n"
     "\t\t\treturn;\n"
     "\t\t}\n"
     "\t\tIOSleep(100);\n"
     "\t}\n"
     "\tOSObject *o = OSMetaClass::allocClassWithName(\"com_apple_filesystems_hfs\");\n"
     "\tIOService *svc = OSDynamicCast(IOService, o);\n"
     "\tprintf(\"linux64: direct-start hfs obj %p svc %p\\n\", (void *)o, (void *)svc);\n"
     "\tif (svc) {\n"
     "\t\tbool ok = svc->init() && svc->attach(prov) && svc->start(prov);\n"
     "\t\tprintf(\"linux64: direct-start hfs -> %d\\n\", (int)ok);\n"
     "\t} else if (o) {\n"
     "\t\to->release();\n"
     "\t}\n}\n\n"
     "kern_return_t\nIOKitBSDInit( void )\n")
edit("bsd/kern/bsd_init.c",
     "\t\tprintf(\"linux64: load hfs.kext -> 0x%x\\n\", kr);\n",
     "\t\tprintf(\"linux64: load hfs.kext -> 0x%x\\n\", kr);\n"
     "\t\t{ extern void linux64_rematch_bsd(void); linux64_rematch_bsd(); printf(\"linux64: rematch done\\n\"); }\n")
edit("bsd/vfs/vfs_subr.c",
     "#include <sys/vnode_internal.h>\n",
     "#include <sys/vnode_internal.h>\n" + MARK + "#include <linux64/linux64.h>\n")

# --------------------------------------------------------------------- pmCPU.c
edit("osfmk/i386/pmCPU.c",
     "#include <i386/lapic.h>\n",
     "#include <i386/lapic.h>\n" + MARK + "#include <linux64/linux64.h>\n")

edit("osfmk/i386/pmCPU.c",
     "\tctime = mach_absolute_time();\n\tesdeadline = my_cpu->rtclock_timer.queue.earliest_soft_deadline;\n",
     "\tctime = mach_absolute_time();\n"
     + MARK +
     "\tif (linux64_hook) {\n"
     "\t\tlinux64_count(LINUX64_CTR_MACHINE_IDLE);\n"
     "\t\t(void)linux64_x86_dump_threads;\t/* thread dump diagnostic: off (its list walk faults) */\n"
     "\t\tuint64_t deadline = my_cpu->rtclock_timer.deadline;\n"
     "\t\t/* x86 mach_absolute_time is in nanoseconds (an earlier /1000 made every idle sleep 1000x too short: ~10k wakeups/s) */\n"
     "\t\tuint64_t ns = deadline > ctime ? deadline - ctime : 0;\n"
     "\t\t/* as a halted CPU does: out of the active set while idle (TLB shootdowns skip it and are caught up by\n"
     "\t\t * MARK_CPU_ACTIVE), then the IPIs that woke it */\n"
     "\t\tMARK_CPU_IDLE(cnum);\n"
     "\t\tlong idle_r = linux64_call2(LINUX64_CALL_IDLE, ns,\n"
     "\t\t    (unsigned long)&linux64_ipi_pending[linux64_cpu_slot()]);\n"
     "\t\tMARK_CPU_ACTIVE(cnum);\n"
     "\t\t{\n"
     "\t\t\textern void linux64_x86_ipi_take(x86_saved_state_t *regs);\n"
     "\t\t\tlinux64_x86_ipi_take(NULL);\n"
     "\t\t}\n"
     "\t\tif (idle_r)\n"
     "\t\t\treturn;\n"
     "\t\tif (ns == 0) {\n"
     "\t\t\tlinux64_count(LINUX64_CTR_RTCLOCK);\n"
     "\t\t\trtclock_intr(NULL);\n"
     "\t\t}\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tesdeadline = my_cpu->rtclock_timer.queue.earliest_soft_deadline;\n")


# diagnostic: dump every XNU thread's kernel stack once, after DUMP_AT idles (hosted only)
edit("osfmk/i386/pmCPU.c",
     "/*\n * Called when the CPU is idle.  It calls into the power management kext\n",
     MARK +
     "#include <kern/thread.h>\n#include <i386/thread.h>\n"
     "extern vm_offset_t kernel_stack_size;\n"
     "static void\nlinux64_x86_dump_threads(void)\n{\n"
     "\tthread_t t;\n\tint n = 0;\n\n"
     "\tqe_foreach_element(t, &threads, threads) {\n"
     "\t\tif (n > 150) break;\n"
     "\t\tvm_offset_t ks = t->kernel_stack;\n"
     "\t\tuint64_t r[10] = { 0 };\n"
     "\t\tint k = 0;\n"
     "\t\tif (ks && (ks >> 48) == 0xffff && (ks & (kernel_stack_size - 1)) == 0) {\n"
     "\t\t\tstruct x86_kernel_state *iks = STACK_IKS(ks);\n"
     "\t\t\tuint64_t *fp = (uint64_t *)iks->k_rbp;\n"
     "\t\t\tr[k++] = iks->k_rip;\n"
     "\t\t\tfor (int i = 0; i < 9 && fp && (vm_offset_t)fp >= ks && (vm_offset_t)fp < ks + kernel_stack_size - 16; i++) {\n"
     "\t\t\t\tr[k++] = fp[1];\n"
     "\t\t\t\tif ((uint64_t *)fp[0] <= fp) break;\n"
     "\t\t\t\tfp = (uint64_t *)fp[0];\n"
     "\t\t\t}\n"
     "\t\t}\n"
     "\t\tprintf(\"DT %d st %x ev %lx : %llx %llx %llx %llx %llx %llx %llx %llx %llx %llx\\n\", n++, t->state, (unsigned long)t->wait_event,\n"
     "\t\t    r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9]);\n"
     "\t}\n}\n\n"
     "/*\n * Called when the CPU is idle.  It calls into the power management kext\n")

# --------------------------------------------------------- rtclock.c (NULL-safe)
edit("osfmk/i386/rtclock.c",
     "\tuint64_t        rip;\n\tboolean_t       user_mode = FALSE;\n\n\tassert(get_preemption_level() > 0);\n\tassert(!ml_get_interrupts_enabled());\n\n\tif (is_saved_state64(tregs) == TRUE) {\n",
     "\tuint64_t        rip;\n\tboolean_t       user_mode = FALSE;\n\n"
     + MARK +
     "\tif (linux64_hook && tregs == NULL) {\n"
     "\t\ttimer_intr(FALSE, 0);\n"
     "\t\treturn 0;\n"
     "\t}\n\n"
     "\tassert(get_preemption_level() > 0);\n\tassert(!ml_get_interrupts_enabled());\n\n\tif (is_saved_state64(tregs) == TRUE) {\n")
edit("osfmk/i386/rtclock.c",
     "#include <i386/rtclock_protos.h>\n",
     "#include <i386/rtclock_protos.h>\n" + MARK + "#include <linux64/linux64.h>\n")

# ---------------------------------------------------------------------- trap.c
edit("osfmk/i386/trap.c",
     "#include <i386/trap_internal.h>\n",
     "#include <i386/trap_internal.h>\n" + MARK + "#include <linux64/linux64.h>\n")

# hosted XNU runs with the hardware IF clear and keeps interrupt state in LINUX64_VINT: kernel_trap must use that state, or it skips vm_fault for
# every kernel page fault after early boot ("intr" false) and panics on lazily populated kernel memory
edit("osfmk/i386/trap.c",
     "\tintr  = (saved_state->isf.rflags & EFL_IF) != 0;        /* state of ints at trap */\n",
     "\tintr  = (saved_state->isf.rflags & EFL_IF) != 0;        /* state of ints at trap */\n" + MARK +
     "\tif (linux64_hook) {\n\t\tintr = (LINUX64_VINT != 0);\n\t}\n")

edit("osfmk/i386/trap.c",
     "\treturn NULL;\n}\n\n/*\n * Trap from kernel mode.  Only page-fault errors are recoverable,\n",
     "\treturn NULL;\n}\n\n" + MARK +
     "/* LINUX64: forwarded #PF: resolve exactly like kernel_trap's T_PAGE_FAULT case. */\n"
     "kern_return_t linux64_kernel_fault(uint64_t far, uint64_t code);\n"
     "kern_return_t\n"
     "linux64_kernel_fault(uint64_t far, uint64_t code)\n"
     "{\n"
     "\tvm_prot_t prot = VM_PROT_READ;\n"
     "\tvm_map_t map = kernel_map;\n\n"
     "\tif (code & T_PF_WRITE)\n\t\tprot |= VM_PROT_WRITE;\n"
     "\tif (code & T_PF_EXECUTE)\n\t\tprot |= VM_PROT_EXECUTE;\n"
     "\tif (!VM_KERNEL_ADDRESS(far)) {\n"
     "\t\tthread_t thread = current_thread();\n"
     "\t\tif (thread == THREAD_NULL || thread->map == VM_MAP_NULL || thread->map == kernel_map)\n"
     "\t\t\treturn KERN_FAILURE;\n"
     "\t\tmap = thread->map;\n"
     "\t}\n"
     "\treturn vm_fault(map, far, prot, FALSE, VM_KERN_MEMORY_NONE, THREAD_UNINT, NULL, 0);\n"
     "}\n\n"
     "/* LINUX64: the copyio recovery address for a fault vm_fault could not resolve. */\n"
     "uint64_t linux64_kernel_fault_recover(uint64_t pc, uint64_t far, uint64_t code);\n"
     "uint64_t\n"
     "linux64_kernel_fault_recover(uint64_t pc, uint64_t far, uint64_t code)\n"
     "{\n"
     "\tstruct recovery const *rp;\n\n"
     "\t(void)far; (void)code;\n"
     "\trp = find_recovery_entry(pc);\n"
     "\treturn rp == NULL ? 0 : (uint64_t)rp->recover_addr;\n"
     "}\n\n"
     "/*\n * Trap from kernel mode.  Only page-fault errors are recoverable,\n")

# XNU owns its IDT: kernel_trap handles #PF natively. The helper remains available
# for diagnostics but is not interposed into the native fault path.

# ---------------------------------------------------- generic: console/kprintf
edit("osfmk/console/serial_console.c",
     "#include <console/serial_protos.h>\n",
     "#include <console/serial_protos.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("osfmk/console/serial_console.c",
     "void\nconsole_write(char *str, int size)\n{\n\tif (disableConsoleOutput) {\n",
     "void\nconsole_write(char *str, int size)\n{\n"
     + MARK +
     "\tif (linux64_hook && str && size > 0) {\n"
     "\t\tlinux64_call2(LINUX64_CALL_CONSOLE_WRITE, (unsigned long)str, (unsigned long)size);\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tif (disableConsoleOutput) {\n")

edit("osfmk/console/serial_general.c",
     "#include <kern/spl.h>\n",
     "#include <kern/spl.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("osfmk/console/serial_general.c",
     "/*\n *  This routine will start a thread that polls the serial port, listening for\n *  characters that have been typed.\n */\n",
     MARK +
     "/* LINUX64: hosted console input comes from the host, polled like a UART. */\n"
     "static int\n"
     "linux64_console_getc(void)\n"
     "{\n"
     "\tstatic char buf[64];\n\tstatic int n, i;\n\n"
     "\tif (i < n)\n\t\treturn (unsigned char)buf[i++];\n"
     "\tstruct linux64_buf_req q = { .buf = buf, .len = sizeof(buf), .result = 0 };\n"
     "\tlinux64_call(LINUX64_CALL_CONSOLE_READ, &q);\n"
     "\tn = q.result > 0 ? (int)q.result : 0;\n\ti = 0;\n"
     "\treturn n ? (unsigned char)buf[i++] : -1;\n"
     "}\n\n"
     "/*\n *  This routine will start a thread that polls the serial port, listening for\n *  characters that have been typed.\n */\n")
edit("osfmk/console/serial_general.c",
     "\tif (!(serialmode & SERIALMODE_INPUT)) { /* Leave if we do not want a serial console */\n",
     "\tif (!(serialmode & SERIALMODE_INPUT) && !linux64_hook) { /* Leave if we do not want a serial console */\n")
edit("osfmk/console/serial_general.c",
     "\twhile (1) {\n\t\tchr = _serial_getc(false); /* Get a character if there is one */\n",
     "\twhile (1) {\n"
     + MARK +
     "\t\tchr = linux64_hook ? linux64_console_getc() : _serial_getc(false);\n")

# --------------------------------------------------------- generic: printf path
edit("osfmk/kern/printf.c",
     "#include <debug.h>\n",
     "#include <debug.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("osfmk/kern/printf.c",
     "vprintf_internal(const char *fmt, va_list ap_in, void *caller)\n{\n\tif (fmt) {\n",
     "vprintf_internal(const char *fmt, va_list ap_in, void *caller)\n{\n"
     + MARK +
     "\tif (linux64_hook && fmt) {\n"
     "\t\textern int vsnprintf(char *, size_t, const char *, va_list);\n"
     "\t\tchar buf[256];\n\t\tva_list ap;\n"
     "\t\tva_copy(ap, ap_in);\n\t\tvsnprintf(buf, sizeof(buf), fmt, ap);\n\t\tva_end(ap);\n"
     "\t\tlinux64_call(LINUX64_CALL_KPRINTF, buf);\n\t\t(void)caller;\n\t\treturn 0;\n\t}\n"
     "\tif (fmt) {\n")
edit("pexpert/i386/pe_kprintf.c",
     "#include <stdarg.h>\n",
     "#include <stdarg.h>\n" + MARK + "#include <linux64/linux64.h>\n")

# ------------------------------------------------------------ generic: assert
edit("osfmk/kern/assert.h",
     "#define assert(ex) \\\n\t(mach_assert_enabled_expr(ex) && !(ex) \\\n\t? (void)mach_assert_abort(#ex) : (void)0)\n",
     MARK +
     "#if defined(XNU_KERNEL_PRIVATE) && (defined(__arm64__) || defined(__x86_64__))\n"
     "#ifdef __cplusplus\nextern \"C\" {\n#endif\n"
     "extern unsigned long linux64_hook;\n"
     "extern void linux64_assert_report(const char *file, int line, const char *expr);\n"
     "#ifdef __cplusplus\n}\n#endif\n"
     "#define assert(ex) \\\n\t(mach_assert_enabled_expr(ex) && !(ex) \\\n"
     "\t? (linux64_hook ? linux64_assert_report(__FILE_NAME__, __LINE__, #ex) \\\n"
     "\t: (void)mach_assert_abort(#ex)) : (void)0)\n"
     "#else\n"
     "#define assert(ex) \\\n\t(mach_assert_enabled_expr(ex) && !(ex) \\\n\t? (void)mach_assert_abort(#ex) : (void)0)\n"
     "#endif\n")

# -------------------------------------------------------------- generic: panic
edit("osfmk/kern/debug.c",
     "#include <mach_assert.h>\n",
     "#include <mach_assert.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("osfmk/kern/debug.c",
     "\tTRAP_DEBUGGER;\n\n\tret = CPUDEBUGGERRET;\n",
     MARK +
     "\t/* LINUX64: Linux does not deliver XNU's uncategorized trap, so call the\n"
     "\t * stackshot handler directly (it needs no trap frame) and skip it. */\n"
     "\tif (linux64_hook && db_op == DBOP_STACKSHOT) {\n"
     "\t\thandle_debugger_trap(0, 0, 0, NULL);\n"
     "\t\tgoto trapped;\n"
     "\t}\n\n"
     "\tTRAP_DEBUGGER;\n"
     "trapped:\n\n\tret = CPUDEBUGGERRET;\n")
edit("osfmk/kern/debug.c",
     "#pragma clang diagnostic pop\n\n#if defined(__x86_64__) && (DEVELOPMENT || DEBUG)\n\tread_lbr();\n#endif\n",
     "#pragma clang diagnostic pop\n\n" + MARK +
     "#if defined(__arm64__) || defined(__x86_64__)\n"
     "\tif (linux64_hook) {\n"
     "\t\tstatic char linux64_panic_buf[512];\n"
     "\t\tconst char *msg = panic_format_str;\n"
     "\t\tif (panic_args != NULL && panic_format_str != NULL) {\n"
     "\t\t\textern int vsnprintf(char *, size_t, const char *, va_list);\n"
     "\t\t\tva_list ap;\n\t\t\tva_copy(ap, *panic_args);\n"
     "\t\t\tvsnprintf(linux64_panic_buf, sizeof(linux64_panic_buf), panic_format_str, ap);\n"
     "\t\t\tva_end(ap);\n\t\t\tmsg = linux64_panic_buf;\n\t\t}\n"
     "\t\tlinux64_call2(LINUX64_CALL_PANIC, (unsigned long)msg, panic_caller);\n"
     "\t}\n#endif\n\n"
     "#if defined(__x86_64__) && (DEVELOPMENT || DEBUG)\n\tread_lbr();\n#endif\n")

# ------------------------------------------------------------- generic: entropy
edit("osfmk/prng/prng_random.c",
     "#include <kern/locks.h>\n",
     "#include <kern/locks.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("osfmk/prng/prng_random.c",
     "read_random(void * buffer, u_int numbytes)\n{\n\tprng_funcs.refresh(prng_ctx);\n",
     "read_random(void * buffer, u_int numbytes)\n{\n"
     + MARK +
     "\tif (prng_funcs.generate == NULL && linux64_hook) {\n"
     "\t\tlinux64_random(buffer, numbytes);\n\t\treturn;\n\t}\n"
     "\tprng_funcs.refresh(prng_ctx);\n")

edit("libkern/crypto/corecrypto_rand.c",
     "#include <libkern/crypto/crypto_internal.h>\n",
     "#include <libkern/crypto/crypto_internal.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("libkern/crypto/corecrypto_rand.c",
     "int\ncc_rand_generate(void *out, size_t outlen)\n{\n\tstruct ccrng_state *rng_state = NULL;\n\tint error = -1;\n\n\tif (g_crypto_funcs) {\n",
     "int\ncc_rand_generate(void *out, size_t outlen)\n{\n\tstruct ccrng_state *rng_state = NULL;\n\tint error = -1;\n\n"
     + MARK +
     "\tif (g_crypto_funcs == NULL && linux64_hook) {\n"
     "\t\tlinux64_random(out, outlen);\n\t\treturn 0;\n\t}\n"
     "\tif (g_crypto_funcs) {\n")
edit("libkern/crypto/corecrypto_rand.c",
     "crypto_random_generate(\n\tcrypto_random_ctx_t ctx,\n\tvoid *random,\n\tsize_t random_size)\n{\n\tg_crypto_funcs->random_generate_fn(ctx, random, random_size);\n}\n",
     "crypto_random_generate(\n\tcrypto_random_ctx_t ctx,\n\tvoid *random,\n\tsize_t random_size)\n{\n"
     + MARK +
     "\tif (g_crypto_funcs == NULL && linux64_hook) {\n"
     "\t\tlinux64_random(random, random_size);\n\t\treturn;\n\t}\n"
     "\tg_crypto_funcs->random_generate_fn(ctx, random, random_size);\n}\n")

# ------------------------------------------------------------ pe_bootargs.c
# vstart calls pal_serial_init() (-> PE_parse_boot_argn) before PE_init_platform() sets PE_state.bootArgs. On hardware the
# firmware's identity mapping makes the resulting read of address 8 harmless (it reads 0 = no boot-args); under the host's
# page tables it faults, and with XNU's IDT but the host's GDT/TSS that is a triple fault. No boot-args yet means "".
edit("pexpert/i386/pe_bootargs.c",
     "char *\nPE_boot_args(\n\tvoid)\n{\n\treturn ((boot_args *)PE_state.bootArgs)->CommandLine;\n}",
     "char *\nPE_boot_args(\n\tvoid)\n{\n"
     + MARK +
     "\tstatic char linux64_no_boot_args[1];\n"
     "\tif (PE_state.bootArgs == NULL) {\n\t\treturn linux64_no_boot_args;\n\t}\n"
     "\treturn ((boot_args *)PE_state.bootArgs)->CommandLine;\n}")

# ------------------------------------------------------------ pe_serial.c
# serial_init() probes MMIO/legacy/PCIe UARTs through ml_phys_write before the physmap exists (hardware reaches them through
# the firmware's identity map; under the host's page tables that faults). A hosted XNU has no UART: console output goes to
# the host through linux64_hook, so skip the probe.
edit("pexpert/i386/pe_serial.c",
     "#include <machine/machine_routines.h>\n",
     "#include <machine/machine_routines.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("pexpert/i386/pe_serial.c",
     "int\nserial_init( void )\n{\n\tunsigned new_uart_baud_rate = 0;\n",
     "int\nserial_init( void )\n{\n\tunsigned new_uart_baud_rate = 0;\n\n"
     + MARK +
     "\tif (linux64_hook) {\n\t\treturn 0;\n\t}\n")

# ------------------------------------------------------------------- cpuid.c
# cpuid_set_cpufamily() only knows Intel family-6 models up to Comet Lake and panics "Unsupported CPU" on anything newer
# (Alder Lake and later never ran macOS). A hosted XNU runs on whatever the host has: use the newest family it knows;
# the feature bits it actually checks still come straight from cpuid.
edit("osfmk/i386/cpuid.c",
     "#include <i386/machine_routines.h>\n",
     "#include <i386/machine_routines.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("osfmk/i386/cpuid.c",
     "\t\t}\n\t\tbreak;\n\t}\n\n\tinfo_p->cpuid_cpufamily = cpufamily;\n",
     "\t\t}\n\t\tbreak;\n\t}\n\n"
     + MARK +
     "\tif (cpufamily == CPUFAMILY_UNKNOWN && linux64_hook && info_p->cpuid_family == 6) {\n"
     "\t\tcpufamily = CPUFAMILY_INTEL_COMETLAKE;\n\t}\n"
     "\tinfo_p->cpuid_cpufamily = cpufamily;\n")

# ----------------------------------------------- host kernel mappings in XNU's page tables
# XNU builds its own PML4 in Idle_PTs_init() and loads it; the host (Linux) module text/data, the world save area and Linux's
# direct map are then unmapped, so the first call to linux64_hook faults (stale global TLB entries hid it for a while).
# xnu.ko publishes a page with a copy of Linux's PML4 (page 0) and of the PDPT under its PML4[511] (page 1) in
# linux64_hostmap; graft Linux's kernel-half PML4 slots that XNU left empty and the top two PDPT entries of slot 511 (Linux's
# kernel text and module area) before the CR3 load. (linux64_hostmap is declared in the state block above: an edit
# anchored inside another edit's text re-applies it on every run.)
edit("osfmk/i386/i386_init.c",
     "\tidt64_remap();\n\n\tpostcode(VSTART_SET_CR3);\n",
     "\tidt64_remap();\n\n" + MARK +
     "\tif (linux64_hostmap) {\n"
     "\t\tpml4_entry_t const *hp = (pml4_entry_t const *)linux64_hostmap;\n"
     "\t\tpdpt_entry_t const *hd = (pdpt_entry_t const *)(linux64_hostmap + PAGE_SIZE);\n"
     "\t\tfor (int i = 256; i < KERNEL_PML4_INDEX; i++) {\n"
     "\t\t\tif (hp[i] && !IdlePML4[i]) {\n\t\t\t\tIdlePML4[i] = hp[i];\n\t\t\t}\n"
     "\t\t}\n"
     "\t\tIdlePDPT[510] = hd[510];\t/* Linux kernel text */\n"
     "\t\tIdlePDPT[511] = hd[511];\t/* Linux module area */\n"
     "\t}\n\n\tpostcode(VSTART_SET_CR3);\n")
# pmap_create() gives every new address space only XNU's own kernel slots (kernel, kexts, physmap, double map). The Linux slots
# grafted above (direct map: the upcall host stack, W save area) were missing from task pmaps, so the first upcall made while a
# task's CR3 was live (launchd's, right after "VM Swap Subsystem is ON") pushed onto an unmapped host stack: #PF -> #DF loop.
# Share every kernel-half slot the kernel pmap has with the new pmap, as XNU already does for its own slots.
edit("osfmk/x86_64/pmap.c",
     "\t\tpml4_entry_t    *pml4u = pmap64_user_pml4(p, 0ULL);\n\t\tpml4u[KERNEL_DBLMAP_PML4_INDEX] = kpml4[KERNEL_DBLMAP_PML4_INDEX];\n",
     "\t\tpml4_entry_t    *pml4u = pmap64_user_pml4(p, 0ULL);\n\t\tpml4u[KERNEL_DBLMAP_PML4_INDEX] = kpml4[KERNEL_DBLMAP_PML4_INDEX];\n"
     + MARK +
     "\t\tif (linux64_hook) {\n"
     "\t\t\tfor (i = 256; i < 512; i++) {\n"
     "\t\t\t\tif (!pml4[i] && kpml4[i]) {\n\t\t\t\t\tpml4[i] = kpml4[i];\n\t\t\t\t}\n"
     "\t\t\t}\n"
     "\t\t}\n")

# ------------------------------------------------------------ trap.c interrupt(): host interrupts from user mode
# Hosted XNU keeps the hardware IF clear in the kernel and never programs the real LAPIC/IOAPIC, so every hardware vector that
# reaches XNU's IDT is one of Linux's. That only happens while user code runs (iretq restores the user IF=1): the first was
# Linux's LOCAL_TIMER_VECTOR 0xEC arriving in launchd, which went to PE_incoming_interrupt() and called a NULL handler.
# The CPU has already accepted the vector (in service at the LAPIC, not pending any more), so hand Linux the vector number:
# the host replays it through its own IDT (which EOIs it) and may schedule. XNU's own timer has no hardware interrupt when
# hosted, so run rtclock_intr() here once its deadline has passed (quantum expiry/preemption of user code).
edit("osfmk/i386/trap.c",
     "\tipl = get_preemption_level();\n\n\t/*\n\t * Handle local APIC interrupts\n\t * else call platform expert for devices.\n\t */\n\thandled = lapic_interrupt(interrupt_num, state);\n\n\tif (!handled) {\n",
     "\tipl = get_preemption_level();\n\n" + MARK +
     "\tif (linux64_hook) {\n"
     "\t\t/* Linux may run other tasks for seconds here: look idle to pmap so TLB shootdowns don't wait on this CPU\n"
     "\t\t * (they queue for it and MARK_CPU_ACTIVE runs them), as linux64_x86_call_away() does. */\n"
     "\t\tMARK_CPU_IDLE(cpu_number());\n"
     "\t\t{\n"
     "\t\t\t/* from the kernel only an NMI gets here (XNU's kernel runs with IF clear): hand the host where it was */\n"
     "\t\t\tstatic uint64_t l64_nmi_at[MAX_CPUS][3];\n"
     "\t\t\tunsigned long at = 0;\n"
     "\t\t\tif (!user_mode) {\n"
     "\t\t\t\tuint64_t *f = l64_nmi_at[cpu_number()];\n"
     "\t\t\t\tf[0] = rip; f[1] = state64->rbp; f[2] = state64->isf.rsp;\n"
     "\t\t\t\tat = (unsigned long)f;\n"
     "\t\t\t}\n"
     "\t\t\tlinux64_call2(LINUX64_CALL_PREEMPTED, at, (unsigned long)interrupt_num);\n"
     "\t\t}\n"
     "\t\tMARK_CPU_ACTIVE(cpu_number());\n"
     "\t\t" + "/* LINUX64-X86 */ " + "{\n"
     "\t\t\textern void linux64_x86_ipi_take(x86_saved_state_t *regs);\n"
     "\t\t\tlinux64_x86_ipi_take(state);\t/* the host interrupt may have been another CPU's kick */\n"
     "\t\t}\n"
     "\t\tif (mach_absolute_time() >= cdp->rtclock_timer.deadline) {\n"
     "\t\t\trtclock_intr(state);\n"
     "\t\t}\n"
     "\t\thandled = 1;\n"
     "\t} else {\n"
     "\t\thandled = lapic_interrupt(interrupt_num, state);\n"
     "\t}\n\n\tif (!handled) {\n")

# ------------------------------------------------------------ idt64.s: no hardware `sti` in the hosted kernel
# The system-call handlers enable interrupts with a raw `sti` before calling the C handler. Hosted XNU must keep the hardware
# IF clear in kernel mode (Linux's interrupts would arrive in XNU's IDT at any point, including in the middle of an upcall's
# world switch: a nested upcall then reused the host stack and the run ended in a #GP/#PF/#DF cascade right after launchd's
# first syscalls). Hosted, HOSTED_STI sets the virtual flag through ml_set_interrupts_enabled(TRUE) instead.
edit("osfmk/x86_64/idt64.s",
     "#include <mach/i386/syscall_sw.h>\n",
     "#include <mach/i386/syscall_sw.h>\n"
     "/* LINUX64-X86 */\n"
     "#define HOSTED_STI \\\n"
     "\tcmpq\t$0, EXT(linux64_hook)(%rip) ; jne 7f ; sti ; jmp 8f ; \\\n"
     "7: ; push %rbp ; mov %rsp, %rbp ; and $-16, %rsp ; \\\n"
     "\tpush %rax ; push %rcx ; push %rdx ; push %rsi ; push %rdi ; push %r8 ; push %r9 ; push %r10 ; push %r11 ; \\\n"
     "\tsub $8, %rsp ; mov $1, %edi ; call EXT(ml_set_interrupts_enabled) ; add $8, %rsp ; \\\n"
     "\tpop %r11 ; pop %r10 ; pop %r9 ; pop %r8 ; pop %rdi ; pop %rsi ; pop %rdx ; pop %rcx ; pop %rax ; \\\n"
     "\tmov %rbp, %rsp ; pop %rbp ; \\\n"
     "8:\n")
for _call in ("CCALL1(unix_syscall, %r15)", "CCALL1(mach_call_munger, %r15)", "CCALL1(machdep_syscall, %r15)",
              "CCALL1(unix_syscall64, %r15)", "CCALL1(mach_call_munger64, %r15)", "CCALL1(machdep_syscall64, %r15)"):
    edit("osfmk/x86_64/idt64.s", "\tsti\n\n\t" + _call + "\n", "\tHOSTED_STI\t/* LINUX64-X86 */\n\n\t" + _call + "\n")
for _call in ("CCALL3(i386_exception, $(EXC_SYSCALL), %rax, $1)", "CCALL3(i386_exception, $EXC_SYSCALL, $0x6000, $1)"):
    edit("osfmk/x86_64/idt64.s", "\tsti\n\t" + _call + "\n", "\tHOSTED_STI\t/* LINUX64-X86 */\n\t" + _call + "\n")

# ------------------------------------------------------------ model_dep.c: hosted halt/reboot ends the run
# After launchd asks for a reboot XNU prints "MACH Reboot" and spins in halt_all_cpus() forever (PEHaltRestart has no
# hardware to act on when hosted). End the run through the panic call so insmod returns and the host keeps going.
edit("osfmk/i386/AT386/model_dep.c",
     "#include <libkern/crc.h>\n",
     "#include <libkern/crc.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("osfmk/i386/AT386/model_dep.c",
     "\t\tprintf(\"CPU halted\\n\");\n\t\tPEHaltRestart( kPEHaltCPU );\n\t}\n\twhile (1) {\n",
     "\t\tprintf(\"CPU halted\\n\");\n\t\tPEHaltRestart( kPEHaltCPU );\n\t}\n" + MARK +
     "\tif (linux64_hook) {\n"
     "\t\tlinux64_call2(LINUX64_CALL_PANIC,\n"
     "\t\t    (unsigned long)(reboot ? \"hosted XNU: MACH Reboot requested, run ends\" : \"hosted XNU: CPU halt requested, run ends\"), 0);\n"
     "\t}\n"
     "\twhile (1) {\n")

# ------------------------------------------------------------ systemcalls.c: hosted syscall trace (boot-arg l64trace=N)
# Diagnostic: log the first N BSD system calls (number, first three arguments, error, return value). Off unless the boot-arg is set.
edit("bsd/dev/i386/systemcalls.c",
     "\terror = (*(callp->sy_call))((void *) p, vt, &(uthread->uu_rval[0]));\n\tAUDIT_SYSCALL_EXIT(code, p, uthread, error);\n",
     "\terror = (*(callp->sy_call))((void *) p, vt, &(uthread->uu_rval[0]));\n\tAUDIT_SYSCALL_EXIT(code, p, uthread, error);\n" + MARK +
     "\t{\n\t\textern unsigned long linux64_hook;\n\t\tstatic int l64trace = -1;\n"
     "\t\tif (linux64_hook) {\n"
     "\t\t\tif (l64trace < 0 && !PE_parse_boot_argn(\"l64trace\", &l64trace, sizeof(l64trace))) {\n\t\t\t\tl64trace = 0;\n\t\t\t}\n"
     "\t\t\tif (l64trace > 0) {\n"
     "\t\t\t\tl64trace--;\n"
     "\t\t\t\tuint64_t *a = (uint64_t *)vt;\n"
     "\t\t\t\tchar l64s[256] = \"\";\n\t\t\t\tsize_t l64n = 0;\n"
     "\t\t\t\tif (a && (code == 5 || code == 33 || code == 338 || code == 340 || code == 59 || code == 136 || code == 167)) {\n"
     "\t\t\t\t\t(void)copyinstr((user_addr_t)a[0], l64s, sizeof(l64s), &l64n);\n"
     "\t\t\t\t} else if (a && code == 463) {\n"
     "\t\t\t\t\t(void)copyinstr((user_addr_t)a[1], l64s, sizeof(l64s), &l64n);\n"
     "\t\t\t\t} else if (a && code == 202) {\n"
     "\t\t\t\t\tint nm[4] = { 0 };\n"
     "\t\t\t\t\t(void)copyin((user_addr_t)a[0], nm, sizeof(nm));\n"
     "\t\t\t\t\tsnprintf(l64s, sizeof(l64s), \"mib %d.%d.%d.%d\", nm[0], nm[1], nm[2], nm[3]);\n"
     "\t\t\t\t\tif (nm[0] == 0 && nm[1] == 3) {\n\t\t\t\t\t\tsize_t l64o = strlen(l64s);\n\t\t\t\t\t\tl64s[l64o++] = ' ';\n"
     "\t\t\t\t\t\t(void)copyinstr((user_addr_t)a[4], l64s + l64o, sizeof(l64s) - l64o, &l64n);\n\t\t\t\t\t}\n"
     "\t\t\t\t\tif (nm[0] >= 100 && a[4] && a[5]) {\n"
     "\t\t\t\t\t\tuint8_t l64b[40];\n\t\t\t\t\t\tsize_t l64m = a[5] < sizeof(l64b) ? a[5] : sizeof(l64b), l64o = strlen(l64s);\n"
     "\t\t\t\t\t\tif (copyin((user_addr_t)a[4], l64b, l64m) == 0) {\n"
     "\t\t\t\t\t\t\tfor (size_t l64i = 0; l64i < l64m && l64o + 3 < sizeof(l64s); l64i++, l64o += 2) {\n"
     "\t\t\t\t\t\t\t\tsnprintf(l64s + l64o, sizeof(l64s) - l64o, \"%02x\", l64b[l64i]);\n"
     "\t\t\t\t\t\t\t}\n\t\t\t\t\t\t}\n\t\t\t\t\t}\n"
     "\t\t\t\t\tif (nm[0] >= 100 && a[2] && a[3] && error == 0) {\n"
     "\t\t\t\t\t\tuint8_t l64b[48];\n\t\t\t\t\t\tsize_t l64ol = 0, l64o = strlen(l64s);\n"
     "\t\t\t\t\t\t(void)copyin((user_addr_t)a[3], &l64ol, sizeof(l64ol));\n"
     "\t\t\t\t\t\tsize_t l64m = l64ol < sizeof(l64b) ? l64ol : sizeof(l64b);\n"
     "\t\t\t\t\t\tl64o += snprintf(l64s + l64o, sizeof(l64s) - l64o, \" old[%lu]=\", (unsigned long)l64ol);\n"
     "\t\t\t\t\t\tif (copyin((user_addr_t)a[2], l64b, l64m) == 0) {\n"
     "\t\t\t\t\t\t\tfor (size_t l64i = 0; l64i < l64m && l64o + 3 < sizeof(l64s); l64i++, l64o += 2) {\n"
     "\t\t\t\t\t\t\t\tsnprintf(l64s + l64o, sizeof(l64s) - l64o, \"%02x\", l64b[l64i]);\n"
     "\t\t\t\t\t\t\t}\n\t\t\t\t\t\t}\n\t\t\t\t\t}\n"
     "\t\t\t\t} else if (a && (code == 4 || code == 397) && a[2]) {\n"
     "\t\t\t\t\tsize_t l64c = a[2] < sizeof(l64s) - 1 ? a[2] : sizeof(l64s) - 1;\n"
     "\t\t\t\t\t(void)copyin((user_addr_t)a[1], l64s, l64c);\n\t\t\t\t\tl64s[l64c] = 0;\n"
     "\t\t\t\t\tfor (size_t l64i = 0; l64i < l64c; l64i++) {\n\t\t\t\t\t\tif (l64s[l64i] == '\\n' || l64s[l64i] == '\\r') {\n\t\t\t\t\t\t\tl64s[l64i] = '|';\n\t\t\t\t\t\t}\n\t\t\t\t\t}\n"
     "\t\t\t\t} else if (a && code == 274) {\n"
     "\t\t\t\t\t(void)copyinstr((user_addr_t)a[0], l64s, sizeof(l64s), &l64n);\n"
     "\t\t\t\t}\n"
     "\t\t\t\tl64s[sizeof(l64s) - 1] = 0;\n"
     "\t\t\t\tprintf(\"l64sc pid %d sc %u (%llx %llx %llx) '%s' -> err %d rv %llx\\n\", proc_pid(p), code,\n"
     "\t\t\t\t    a ? a[0] : 0, a ? a[1] : 0, a ? a[2] : 0, l64s, error, (unsigned long long)uthread->uu_rval[0]);\n"
     "\t\t\t}\n"
     "\t\t}\n"
     "\t}\n")

# diagnostic (hosted): user exceptions (where a user process crashed)
edit("osfmk/i386/trap.c",
     "\t\t * ASTs processed in locore\n\t\t */\n\t\ti386_exception(exc, code, subcode);\n",
     "\t\t * ASTs processed in locore\n\t\t */\n" + MARK +
     "\t\t{\n\t\t\textern unsigned long linux64_hook;\n"
     "\t\t\tif (linux64_hook && is_saved_state64(saved_state)) {\n"
     "\t\t\t\tx86_saved_state64_t *l64r = saved_state64(saved_state);\n"
     "\t\t\t\tprintf(\"l64 user exc %d pid %d trap %d err %x rip %llx cr2 %llx rsp %llx code %llx sub %llx\\n\", exc,\n"
     "\t\t\t\t    (int)task_pid(current_task()), type, err, (unsigned long long)rip, (unsigned long long)vaddr,\n"
     "\t\t\t\t    (unsigned long long)l64r->isf.rsp, (unsigned long long)code, (unsigned long long)subcode);\n"
     "\t\t\t\tprintf(\"l64 user regs rax %llx rbx %llx rcx %llx rdx %llx rsi %llx rdi %llx rbp %llx r12 %llx r13 %llx r14 %llx r15 %llx\\n\",\n"
     "\t\t\t\t    l64r->rax, l64r->rbx, l64r->rcx, l64r->rdx, l64r->rsi, l64r->rdi, l64r->rbp, l64r->r12, l64r->r13, l64r->r14, l64r->r15);\n"
     "\t\t\t\tprintf(\"l64 user exc cpu %d tid %llu cr3 %llx task_cr3 %llx active_cr3 %llx pmap cr3 %llx ucr3 %llx\\n\",\n"
     "\t\t\t\t    cpu_number(), thread_tid(current_thread()), (unsigned long long)get_cr3_raw(),\n"
     "\t\t\t\t    (unsigned long long)current_cpu_datap()->cpu_task_cr3, (unsigned long long)current_cpu_datap()->cpu_active_cr3,\n"
     "\t\t\t\t    (unsigned long long)current_task()->map->pmap->pm_cr3, (unsigned long long)current_task()->map->pmap->pm_ucr3);\n"
     "\t\t\t\t/* the dyld shared cache's slide: rip - 0x7ff800000000 - slide is an offset into the cache's .map */\n"
     "\t\t\t\tprintf(\"l64 user exc dsc slide %llx\\n\", (unsigned long long)current_task()->task_shared_region_slide);\n"
     "\t\t\t\t{\t/* return addresses up the frame-pointer chain (user stack, copyin) */\n"
     "\t\t\t\t\tuint64_t l64fp = l64r->rbp, l64fr[2];\n"
     "\t\t\t\t\tchar l64bt[16 * 17 + 1];\n"
     "\t\t\t\t\tint l64n = 0, l64o = 0;\n"
     "\t\t\t\t\twhile (l64n < 16 && l64fp && !(l64fp & 7) && copyin((user_addr_t)l64fp, l64fr, sizeof(l64fr)) == 0) {\n"
     "\t\t\t\t\t\tl64o += snprintf(l64bt + l64o, sizeof(l64bt) - l64o, \" %llx\", (unsigned long long)l64fr[1]);\n"
     "\t\t\t\t\t\tif (l64fr[0] <= l64fp) {\n"
     "\t\t\t\t\t\t\tbreak;\n"
     "\t\t\t\t\t\t}\n"
     "\t\t\t\t\t\tl64fp = l64fr[0];\n"
     "\t\t\t\t\t\tl64n++;\n"
     "\t\t\t\t\t}\n"
     "\t\t\t\t\tl64bt[l64o] = 0;\n"
     "\t\t\t\t\tprintf(\"l64 user exc bt%s\\n\", l64bt);\n"
     "\t\t\t\t}\n"
     "\t\t\t\t{\n"
     "\t\t\t\t\tvm_map_t l64m = current_map();\t/* unlocked: a diagnostic in a process about to crash */\n"
     "\t\t\t\t\tunsigned char l64b[96];\n"
     "\t\t\t\t\textern char *commPagePtr64;\n"
     "\t\t\t\t\tif (commPagePtr64) {\t/* the 64-bit commpage (the kernel's copy of what user space maps) */\n"
     "\t\t\t\t\t\tmemcpy(l64b, commPagePtr64, sizeof(l64b));\n"
     "\t\t\t\t\t\tchar l64h[2 * sizeof(l64b) + 1];\n"
     "\t\t\t\t\t\tfor (unsigned l64i = 0; l64i < sizeof(l64b); l64i++) {\n"
     "\t\t\t\t\t\t\tl64h[2 * l64i] = \"0123456789abcdef\"[l64b[l64i] >> 4];\n"
     "\t\t\t\t\t\t\tl64h[2 * l64i + 1] = \"0123456789abcdef\"[l64b[l64i] & 15];\n"
     "\t\t\t\t\t\t}\n"
     "\t\t\t\t\t\tl64h[2 * sizeof(l64b)] = 0;\n"
     "\t\t\t\t\t\tprintf(\"l64 user exc commpage: %s\\n\", l64h);\n"
     "\t\t\t\t\t}\n"
     "\t\t\t\t\tvm_map_entry_t l64e = vm_map_lookup(l64m, (vm_map_address_t)vaddr);\n"
     "\t\t\t\t\tprintf(\"l64 user exc map: entry %s [%llx-%llx) prot %x\\n\", l64e ? \"found\" : \"NONE\",\n"
     "\t\t\t\t\t    l64e ? (unsigned long long)l64e->vme_start : 0ULL, l64e ? (unsigned long long)l64e->vme_end : 0ULL,\n"
     "\t\t\t\t\t    l64e ? (unsigned)l64e->protection : 0);\n"
     "\t\t\t\t}\n"
     "\t\t\t}\n\t\t}\n"
     "\t\ti386_exception(exc, code, subcode);\n")

# diagnostic (hosted): Mach trap trace (boot-arg l64mtrace=N): trap number, first two arguments, return value
edit("osfmk/i386/bsd_i386.c",
     "\tretval = mach_call((void *)&args);\n\nskip_machcall:\n",
     "\tretval = mach_call((void *)&args);\n" + MARK +
     "\t{\n\t\textern unsigned long linux64_hook;\n\t\tstatic int l64mtrace = -1;\n"
     "\t\tif (linux64_hook) {\n"
     "\t\t\tif (l64mtrace < 0 && !PE_parse_boot_argn(\"l64mtrace\", &l64mtrace, sizeof(l64mtrace))) {\n\t\t\t\tl64mtrace = 0;\n\t\t\t}\n"
     "\t\t\tif (l64mtrace > 0) {\n\t\t\t\tl64mtrace--;\n"
     "\t\t\t\tprintf(\"l64mt pid %d trap %d (%llx %llx) -> %llx\\n\", (int)task_pid(current_task()), call_number,\n"
     "\t\t\t\t    (unsigned long long)args.arg1, (unsigned long long)args.arg2, (unsigned long long)retval);\n"
     "\t\t\t}\n\t\t}\n\t}\n"
     "\nskip_machcall:\n")

# hosted: XNU's calendar from the host's wall clock (no RTC; the x86 platform expert has no time source)
edit("iokit/Kernel/IOPlatformExpert.cpp",
     "#include <IOKit/IOPlatformExpert.h>\n",
     "#include <IOKit/IOPlatformExpert.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("iokit/Kernel/IOPlatformExpert.cpp",
     "\t*secs = 0;\n\tif (gIOPlatform) {\n\t\tgIOPlatform->getUTCTimeOfDay(secs, &nsecs);\n\t}\n",
     "\t*secs = 0;\n" + MARK +
     "\tif (linux64_hook) {\n"
     "\t\tuint64_t host[2] = { 0, 0 };\t/* {seconds, nanoseconds} UTC, upcall 812 */\n"
     "\t\tlinux64_call(LINUX64_CALL_WALLCLOCK, host);\n"
     "\t\t*secs = (clock_sec_t)host[0];\n"
     "\t\tnsecs = (clock_nsec_t)(host[1] % NSEC_PER_SEC);\n"
     "\t} else if (gIOPlatform) {\n\t\tgIOPlatform->getUTCTimeOfDay(secs, &nsecs);\n\t}\n")

# diagnostic (hosted): name the MAC policy and hook behind an EIO
edit("security/mac_internal.h",
     "\t            int __step_err = mpc->mpc_ops->mpo_ ## check (args); \\\n\t            MAC_CHECK_RSLT(check, mpc);                          \\\n",
     "\t            int __step_err = mpc->mpc_ops->mpo_ ## check (args); \\\n"
     "\t            if (__step_err == EIO) { extern unsigned long linux64_hook; if (linux64_hook) printf(\"l64 MAC %s %s -> EIO\\n\", mpc->mpc_name, #check); } \\\n"
     "\t            MAC_CHECK_RSLT(check, mpc);                          \\\n")

# ---------------------------------------------------------- TrustCache/Types.h (ABI drift vs the Tahoe kexts)
# Tahoe's AMFI (built against a newer libTrustCache) walks FOUR trust-cache lists in queryRuntime(): rt->staticTCHead,
# rt->engineeringTCHead, mutableRT->[0] and mutableRT->[1]. Our 12377.121 TrustCacheMutableRuntime_t has one head, so the
# fourth list head was the next kernel variable (trust_cache_rt_lock, value 0x33000000) and the first exec (launchd) faulted
# in AMFI queryChain(). Give both runtime structs the newer kext's room, zeroed by trustCacheInitializeRuntime()'s memset.
edit("EXTERNAL_HEADERS/TrustCache/Types.h",
     "    /* Loadable trust caches on the system */\n    TrustCache_t *loadableTCHead;\n} TrustCacheMutableRuntime_t;\n",
     "    /* Loadable trust caches on the system */\n    TrustCache_t *loadableTCHead;\n"
     "    /* LINUX64-X86: second list head + spare room the Tahoe AMFI kext expects (kept zero) */\n"
     "    TrustCache_t *linux64_tcHead2;\n    uintptr_t linux64_reserved[6];\n} TrustCacheMutableRuntime_t;\n")
edit("EXTERNAL_HEADERS/TrustCache/Types.h",
     "    /* Mutable runtime instance */\n    TrustCacheMutableRuntime_t *mutableRT;\n} TrustCacheRuntime_t;\n",
     "    /* Mutable runtime instance */\n    TrustCacheMutableRuntime_t *mutableRT;\n"
     "    /* LINUX64-X86: spare room for newer-kext fields (kept zero) */\n    uintptr_t linux64_reserved[6];\n} TrustCacheRuntime_t;\n")

# ------------------------------------------------------------------- tsc.c
# tsc_init() derives the TSC frequency from CPUID leaf 0x15 (zero in a VM, and not meaningful for a hosted kernel) or the
# FLEX_RATIO MSRs. The host already knows the TSC frequency and publishes it in /efi/platform: use it, as the VMM branch does.
edit("osfmk/i386/tsc.c",
     "#include <i386/cpuid.h>\n",
     "#include <i386/cpuid.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("osfmk/i386/tsc.c",
     "\tboolean_t       N_by_2_bus_ratio = FALSE;\n\n\tif (cpuid_vmm_present()) {\n",
     "\tboolean_t       N_by_2_bus_ratio = FALSE;\n\n"
     + MARK +
     "\tif (linux64_hook) {\n"
     "\t\tuint64_t tf = EFI_get_frequency(\"TSCFrequency\"), bf = EFI_get_frequency(\"FSBFrequency\");\n"
     "\t\tif (tf && bf) {\n"
     "\t\t\tbusFreq = bf;\n"
     "\t\t\tbusFCvtt2n = ((1 * Giga) << 32) / busFreq;\n"
     "\t\t\tbusFCvtn2t = 0xFFFFFFFFFFFFFFFFULL / busFCvtt2n;\n"
     "\t\t\ttscFreq = tf;\n"
     "\t\t\ttscFCvtt2n = ((1 * Giga) << 32) / tscFreq;\n"
     "\t\t\ttscFCvtn2t = 0xFFFFFFFFFFFFFFFFULL / tscFCvtt2n;\n"
     "\t\t\ttscGranularity = tscFreq / busFreq;\n"
     "\t\t\tbus2tsc = tmrCvt(busFCvtt2n, tscFCvtn2t);\n"
     "\t\t\treturn;\n"
     "\t\t}\n"
     "\t}\n\n"
     "\tif (cpuid_vmm_present()) {\n")

# ------------------------------------------------------------------- acpi.c
# A hosted XNU gets no EFI system table (the host owns firmware/ACPI), so the RSDP search in efi_get_cfgtbl_by_guid() walks
# garbage; 0 would read as "uninitialized" to the percpu code, so report one CPU.
edit("osfmk/i386/acpi.c",
     "#include <i386/pmap.h>\n",
     "#include <i386/pmap.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("osfmk/i386/acpi.c",
     "\tuint64_t rsdp_physaddr;\n\n\trsdp_physaddr = efi_get_rsdp_physaddr();\n\tif (__improbable(rsdp_physaddr == 0)) {\n\t\tDBG(\"acpi_count_enabled_logical_processors:",
     "\tuint64_t rsdp_physaddr;\n\n" + MARK + "\tif (linux64_hook) {\n\t\t/* the host's CPU count (xnu.ko's /chosen linux64-cpus): per-CPU areas and max_cpus are sized from this */\n\t\tDTEntry chosen;\n\t\tvoid const *prop;\n\t\tunsigned int size;\n\n\t\tif (SecureDTLookupEntry(NULL, \"/chosen\", &chosen) == kSuccess &&\n\t\t    SecureDTGetProperty(chosen, \"linux64-cpus\", &prop, &size) == kSuccess && size == sizeof(uint32_t) &&\n\t\t    *(uint32_t const *)prop >= 1) {\n\t\t\treturn *(uint32_t const *)prop;\n\t\t}\n\t\treturn 1;\n\t}\n\n\trsdp_physaddr = efi_get_rsdp_physaddr();\n\tif (__improbable(rsdp_physaddr == 0)) {\n\t\tDBG(\"acpi_count_enabled_logical_processors:")

# ------------------------------------------------------------------- kalloc.c
# A hosted kernel is a bare Mach-O (no kernelcache), which PE_get_primary_kc_format() reports as Dynamic; kalloc_type_view_parse()
# panics on that. With no prelinked kexts the only __kalloc_type section is XNU's own, exactly the Static case.
edit("osfmk/kern/kalloc.c",
     "\tif (kc_format == KCFormatStatic) {\n\t\t/*\n\t\t * If kc is static or KCGEN",
     "\tif (kc_format == KCFormatStatic || (linux64_hook && kc_format == KCFormatDynamic)) {\n\t\t/*\n\t\t * If kc is static or KCGEN")
edit("osfmk/kern/kalloc.c",
     "#include <kern/kalloc.h>\n",
     "#include <kern/kalloc.h>\n" + MARK + "#include <linux64/linux64.h>\n")

# The compiler that builds the hosted kernel has no typed-allocation signature support, so every fixed kalloc_type view is
# classified KT_DATA_ONLY and goes to the data heap: the list of views that need type zones is legitimately empty.
edit("osfmk/kern/kalloc.c",
     "\t * Final update\n\t */\n\tassert(c_idx == p_idx);\n",
     "\t * Final update\n\t */\n" + MARK + "\tif (count == 0) {\n\t\t*kt_skip_list = 0;\n\t\treturn ++kt_skip_list;\n\t}\n\tassert(c_idx == p_idx);\n")

edit("osfmk/kern/kalloc.c",
     "\t/*\n\t * Apply policy to determine how many zones to create for each size\n\t * class.\n\t */\n\tkalloc_type_apply_policy(kt_freq_list, kt_freq_list_total,\n\t    kt_zones_sig, kt_zones_type, kt_fixed_zones);\n",
     MARK + "\tif (kt_count == 0) {\n\t\treturn;\t/* no type zones to create (see create_iterators_fixed) */\n\t}\n"
     "\t/*\n\t * Apply policy to determine how many zones to create for each size\n\t * class.\n\t */\n\tkalloc_type_apply_policy(kt_freq_list, kt_freq_list_total,\n\t    kt_zones_sig, kt_zones_type, kt_fixed_zones);\n")

edit("osfmk/kern/kalloc.c",
     "\tkt_count = kalloc_type_view_parse(KTV_VAR);\n\tassert(kt_count < UINT32_MAX);\n",
     "\tkt_count = kalloc_type_view_parse(KTV_VAR);\n\tassert(kt_count < UINT32_MAX);\n" + MARK + "\tif (kt_count == 0) {\n\t\treturn;\n\t}\n")

# ------------------------------------------------------------------- corecrypto_rand.c
# No corecrypto kext in a bare hosted kernel: every crypto_random_* entry point needs the host-backed fallback, not just generate.
edit("libkern/crypto/corecrypto_rand.c",
     "\tuint64_t *random)\n{\n\tg_crypto_funcs->random_uniform_fn(ctx, bound, random);\n}",
     "\tuint64_t *random)\n{\n" + MARK +
     "\tif (g_crypto_funcs == NULL && linux64_hook) {\n"
     "\t\tuint64_t v, limit;\n"
     "\t\tif (bound <= 1) {\n\t\t\t*random = 0;\n\t\t\treturn;\n\t\t}\n"
     "\t\tlimit = (0 - bound) % bound;\t/* reject the biased low range */\n"
     "\t\tdo {\n\t\t\tlinux64_random(&v, sizeof(v));\n\t\t} while (v < limit);\n"
     "\t\t*random = v % bound;\n\t\treturn;\n\t}\n"
     "\tg_crypto_funcs->random_uniform_fn(ctx, bound, random);\n}")
edit("libkern/crypto/corecrypto_rand.c",
     "{\n\treturn g_crypto_funcs->random_kmem_ctx_size_fn();\n}",
     "{\n" + MARK + "\tif (g_crypto_funcs == NULL && linux64_hook) {\n\t\treturn 64;\n\t}\n\treturn g_crypto_funcs->random_kmem_ctx_size_fn();\n}")
edit("libkern/crypto/corecrypto_rand.c",
     "{\n\tg_crypto_funcs->random_kmem_init_fn(ctx);",
     "{\n" + MARK + "\tif (g_crypto_funcs == NULL && linux64_hook) {\n\t\treturn;\n\t}\n\tg_crypto_funcs->random_kmem_init_fn(ctx);")

# ------------------------------------------------------------------- IOKit platform expert
# On a Mac the platform expert (AppleACPIPlatformExpert) is a kext in the kernelcache; a bare hosted kernel has only
# IOPanicPlatform, which panics. A minimal in-kernel expert with a higher probe score takes the platform device instead.
# xnu.ko puts a boot framebuffer in boot_args Video (as boot.efi does with the GOP one). On a Mac the PCI GPU (or ACPI) carries
# it; the hosted platform has neither, but IONDRVSupport's IONDRVFramebuffer also matches an IOPlatformDevice named "display"
# (personality 2) and drives the boot framebuffer through IOBootNDRV when one of the nub's device-memory ranges contains
# getConsoleInfo()'s v_baseAddr (IOGraphics IONDRVFramebuffer.cpp, IOBootNDRV::fromRegistryEntry). IONDRVSupport is in the
# System kernel collection: the nub waits, registered, until kernelmanagerd loads that collection and matching runs again.
PLATFORM_START_TAIL = (MARK +
     "\t/* the in-memory IODTNVRAM createNVRAM() put on /options (xnu.ko's device tree has one): registered, so user space\n"
     "\t * finds NVRAM (kernelmanagerd exits without it) */\n"
     "\tif (linux64_hook) {\n"
     "\t\tpublishNVRAM();\n"
     "\t\tpublishPlatformUUIDAndSerial();\t/* x86: a Mac's EFI NVRAM driver does it (registerNVRAMController); without it\n"
     "\t\t\t\t\t\t * gethostuuid() blocks, and trustd + kernelmanagerd with it, ~2 min */\n"
     "\t}\n"
     "\tregisterService();\n"
     "\tif (linux64_hook) {\n"
     "\t\tPE_Video v = {};\n"
     "\n"
     "\t\tif (PE_current_console(&v) == 0 && v.v_baseAddr && v.v_width && v.v_height && v.v_rowBytes) {\n"
     "\t\t\tIOPlatformDevice *nub = new IOPlatformDevice;\n"
     "\t\t\tIOPhysicalAddress base = (IOPhysicalAddress)(v.v_baseAddr & ~3UL);\n"
     "\t\t\tIOPhysicalLength len = round_page((IOPhysicalLength)v.v_rowBytes * v.v_height);\n"
     "\t\t\tIODeviceMemory *mem = IODeviceMemory::withRange(base, len);\n"
     "\n"
     "\t\t\tif (nub && mem && nub->init()) {\n"
     "\t\t\t\tOSArray *ranges = OSArray::withObjects((const OSObject **)&mem, 1, 1);\n"
     "\n"
     "\t\t\t\tnub->setName(\"display\");\n"
     "\t\t\t\tnub->setProperty(\"name\", (void *)\"display\", sizeof(\"display\"));\n"
     "\t\t\t\tnub->setProperty(\"AAPL,boot-display\", kOSBooleanTrue);\n"
     "\t\t\t\tif (ranges) {\n"
     "\t\t\t\t\tnub->setDeviceMemory(ranges);\n"
     "\t\t\t\t\tranges->release();\n"
     "\t\t\t\t}\n"
     "\t\t\t\tif (nub->attach(this)) {\n"
     "\t\t\t\t\tnub->registerService();\n"
     "\t\t\t\t\tIOLog(\"linux64: display nub %lux%lu at 0x%llx (%llu bytes)\\n\", v.v_width, v.v_height,\n"
     "\t\t\t\t\t    (unsigned long long)base, (unsigned long long)len);\n"
     "\t\t\t\t}\n"
     "\t\t\t}\n"
     "\t\t\tOSSafeReleaseNULL(mem);\n"
     "\t\t\tOSSafeReleaseNULL(nub);\n"
     "\t\t}\n"
     "\t}\n"
     "\treturn true;\n}\n")
edit("iokit/Kernel/IOPlatformExpert.cpp",
     "class IOPanicPlatform : IOPlatformExpert {\n",
     MARK +
     "class IOLinux64Platform : public IOPlatformExpert {\n\tOSDeclareDefaultStructors(IOLinux64Platform);\n\npublic:\n\tbool start(IOService * provider) APPLE_KEXT_OVERRIDE;\n\tbool getTargetName(char * name, int maxLength) APPLE_KEXT_OVERRIDE;\n\tbool getProductName(char * name, int maxLength) APPLE_KEXT_OVERRIDE;\n\tbool getMachineName(char * name, int maxLength) APPLE_KEXT_OVERRIDE;\n\tbool getModelName(char * name, int maxLength) APPLE_KEXT_OVERRIDE;\n};\n\n"
     "OSDefineMetaClassAndStructors(IOLinux64Platform, IOPlatformExpert);\n\n/* hw.target / hw.product: what IODTPlatformExpert answers on an Intel Mac without a bridge chip (libignition reads both) */\nbool\nIOLinux64Platform::getTargetName(char * name, int maxLength)\n{\n\tstrlcpy(name, \"\", maxLength);\n\treturn true;\n}\n\nbool\nIOLinux64Platform::getProductName(char * name, int maxLength)\n{\n\tstrlcpy(name, \"MacBookPro16,1\", maxLength);\n\treturn true;\n}\n\n/* hw.machine (uname -m) and hw.model, as an Intel Mac reports them */\nbool\nIOLinux64Platform::getMachineName(char * name, int maxLength)\n{\n\tstrlcpy(name, \"x86_64\", maxLength);\n\treturn true;\n}\n\nbool\nIOLinux64Platform::getModelName(char * name, int maxLength)\n{\n\tstrlcpy(name, \"MacBookPro16,1\", maxLength);\n\treturn true;\n}\n\n"
     "extern \"C\" void ml_set_max_cpus(unsigned int);\n\nbool\nIOLinux64Platform::start(IOService * provider)\n{\n\tif (!IOPlatformExpert::start(provider)) {\n\t\treturn false;\n\t}\n\t/* what the ACPI CPU enumeration does on a Mac: commpage_init_cpu_capabilities() waits for it (ml_wait_max_cpus).\n\t * xnu.ko's /chosen linux64-cpus; this runs before linux64_x86_start_cpus() starts them, and only the first value counts. */\n\tunsigned int ncpu = 1;\n\tif (IORegistryEntry * chosen = IORegistryEntry::fromPath(\"/chosen\", gIODTPlane)) {\n\t\tOSData * d = OSDynamicCast(OSData, chosen->getProperty(\"linux64-cpus\"));\n\t\tif (d && d->getLength() == sizeof(uint32_t) && *(const uint32_t *)d->getBytesNoCopy() >= 1) {\n\t\t\tncpu = *(const uint32_t *)d->getBytesNoCopy();\n\t\t}\n\t\tchosen->release();\n\t}\n\tml_set_max_cpus(ncpu);\n\t/* IOKitInitializeTime() waits 30 s each for these; no RTC/NVRAM driver exists on a hosted machine (the host owns both) */\n\tpublishResource(\"IORTC\", this);\n\tpublishResource(\"IONVRAM\", this);\n\tlinux64_smc_setup(this);\t/* the OSK-only AppleSMC (see linux64_smc_start) */\n\tlinux64_vbl_setup();\t/* a vblank for the boot framebuffer (see linux64_fb_published) */\n" + PLATFORM_START_TAIL + "\n"
     "class IOPanicPlatform : IOPlatformExpert {\n")
edit("iokit/KernelConfigTables.cpp",
     "    \"(\"\n    \"   {\"\n    \"     'IOClass'         = IOPanicPlatform;\"",
     "    \"(\"\n    \"   {\"\n    \"     'IOClass'         = IOLinux64Platform;\"\n    \"     'IOProviderClass' = IOPlatformExpertDevice;\"\n    \"     'IOProbeScore'    = 1000:32;\"\n    \"   },\"\n    \"   {\"\n    \"     'IOClass'         = IOPanicPlatform;\"")

# ------------------------------------------------------------------- IOPlatformExpert.cpp: an AppleSMC that only answers the OSK keys
# DSMOS (com.apple.Dont_Steal_Mac_OS_X) installs the page transform that decrypts Apple-protected binaries (loginwindow's
# __TEXT, PROTECTED_VERSION_1) only after an AppleSMC registers and answers smcReadKey('OSK0'/'OSK1', 32 bytes) with a key whose
# hash matches the one built into DSMOS. The hosted machine has no SMC. When xnu.ko's /chosen carries linux64-osk (64 bytes
# from a file the user supplies with osk=; never built in), the platform publishes an "APP0001" nub, AppleSMC matches it (its
# personality retargeted from IOACPIPlatformDevice to IOPlatformDevice by tools/x86/kcpatch.py), and kcpatch jumps
# AppleSMC::start and AppleSMCFamily::smcReadKey into linux64_smc_start / linux64_smc_read_key here. Every other key reads
# as kSMCKeyNotFound; no halt/restart/panic actions and no user client, since no SMC hardware is behind it.
# ------------------------------------------------------------------- IOPlatformExpert.cpp: a vblank for the boot framebuffer
# The display is Apple's IONDRVFramebuffer driven by its built-in IOBootNDRV, which has no VBL interrupt service, so
# IOFramebuffer::open()'s registerForInterruptType('vbl ') fails and handleVBL never runs: the framebuffer's shared memory
# (vblTime/vblCount/vblDelta) never advances. Observed with it: ~2.5 s from a pointer move to the cursor on screen
# (vmtest/latprobe.py) on idle CPUs, the input reaching XNU at once. This gives the first IONDRVFramebuffer a 60 Hz VBL from
# a kernel timer: on its first publish its object gets a private copy of its vtable whose registerForInterruptType /
# unregisterInterrupt / setInterruptState slots (346-348 in IONDRVSupport of 25G83, from the KC's own vtable symbols; 394
# slots in all) take 'vbl ' when the NDRV has none and pass everything else to Apple's methods. -l64novbl turns it off.
VBL_HELPERS = (
     "#include <kern/thread_call.h>\n"
     "#include <kern/clock.h>\n"
     "\n"
     "typedef void (*linux64_fb_proc)(OSObject *, void *);\n"
     "typedef IOReturn (*linux64_fb_reg_t)(IOService *, uint32_t, linux64_fb_proc, OSObject *, void *, void **);\n"
     "typedef IOReturn (*linux64_fb_unreg_t)(IOService *, void *);\n"
     "typedef IOReturn (*linux64_fb_state_t)(IOService *, void *, uint32_t);\n"
     "enum { L64_FB_SLOT_REG = 346, L64_FB_SLOT_UNREG = 347, L64_FB_SLOT_STATE = 348, L64_FB_SLOTS = 394 };\n"
     "static struct {\n"
     "\tIOService *fb;\n"
     "\tlinux64_fb_proc proc;\n"
     "\tOSObject *target;\n"
     "\tvoid *ref;\n"
     "\tvolatile bool on;\n"
     "\tthread_call_t tc;\n"
     "\tuint64_t interval, next, ticks;\n"
     "\tlinux64_fb_reg_t reg;\n"
     "\tlinux64_fb_unreg_t unreg;\n"
     "\tlinux64_fb_state_t state;\n"
     "} linux64_vbl;\n"
     "\n"
     "static void\n"
     "linux64_vbl_tick(thread_call_param_t, thread_call_param_t)\n"
     "{\n"
     "\tlinux64_fb_proc proc = linux64_vbl.proc;\n"
     "\n"
     "\tif (linux64_vbl.on && proc) {\n"
     "\t\tproc(linux64_vbl.target, linux64_vbl.ref);\t/* IOFramebuffer::handleVBL */\n"
     "\t\tlinux64_vbl.ticks++;\n"
     "\t}\n"
     "\tif (!proc) {\n"
     "\t\treturn;\t\t/* unregistered: stop */\n"
     "\t}\n"
     "\tuint64_t now = mach_absolute_time();\n"
     "\tlinux64_vbl.next += linux64_vbl.interval;\n"
     "\tif (linux64_vbl.next <= now) {\n"
     "\t\tlinux64_vbl.next = now + linux64_vbl.interval;\n"
     "\t}\n"
     "\tthread_call_enter_delayed(linux64_vbl.tc, linux64_vbl.next);\n"
     "}\n"
     "\n"
     "static IOReturn\n"
     "linux64_fb_reg(IOService *self, uint32_t type, linux64_fb_proc proc, OSObject *target, void *ref, void **iref)\n"
     "{\n"
     "\tIOReturn r = linux64_vbl.reg(self, type, proc, target, ref, iref);\n"
     "\n"
     "\tif (r == kIOReturnSuccess || type != 'vbl ' || self != linux64_vbl.fb || linux64_vbl.proc || !proc || !iref) {\n"
     "\t\treturn r;\n"
     "\t}\n"
     "\tlinux64_vbl.target = target;\n"
     "\tlinux64_vbl.ref = ref;\n"
     "\tlinux64_vbl.on = true;\n"
     "\tlinux64_vbl.proc = proc;\n"
     "\t*iref = &linux64_vbl;\n"
     "\tlinux64_vbl.next = mach_absolute_time() + linux64_vbl.interval;\n"
     "\tthread_call_enter_delayed(linux64_vbl.tc, linux64_vbl.next);\n"
     "\tIOLog(\"linux64: display VBL: 60 Hz timer (the boot NDRV has no VBL service)\\n\");\n"
     "\treturn kIOReturnSuccess;\n"
     "}\n"
     "\n"
     "static IOReturn\n"
     "linux64_fb_unreg(IOService *self, void *iref)\n"
     "{\n"
     "\tif (iref != (void *)&linux64_vbl) {\n"
     "\t\treturn linux64_vbl.unreg(self, iref);\n"
     "\t}\n"
     "\tlinux64_vbl.on = false;\n"
     "\tlinux64_vbl.proc = nullptr;\n"
     "\treturn kIOReturnSuccess;\n"
     "}\n"
     "\n"
     "static IOReturn\n"
     "linux64_fb_state(IOService *self, void *iref, uint32_t state)\n"
     "{\n"
     "\tif (iref != (void *)&linux64_vbl) {\n"
     "\t\treturn linux64_vbl.state(self, iref, state);\n"
     "\t}\n"
     "\tlinux64_vbl.on = (state != 0);\t/* kEnabledInterruptState */\n"
     "\treturn kIOReturnSuccess;\n"
     "}\n"
     "\n"
     "/* hardware cursor (on; -l64nohwcur turns it off): IOFramebuffer hands the cursor to the \"hardware\", xnu.ko draws it over the framebuffer when\n"
     " * it copies it to the screen, so a pointer move no longer makes WindowServer redraw the screen in software */\n"
     "typedef IOReturn (*linux64_fb_getattr_t)(IOService *, uint32_t, uintptr_t *);\n"
     "typedef IOReturn (*linux64_fb_curimg_t)(IOService *, void *);\n"
     "typedef IOReturn (*linux64_fb_curstate_t)(IOService *, int32_t, int32_t, bool);\n"
     "typedef bool (*linux64_fb_convert_t)(IOService *, void *, void *, void *);\n"
     "enum { L64_FB_SLOT_GETATTR = 326, L64_FB_SLOT_CURIMG = 334, L64_FB_SLOT_CURSTATE = 335 };\n"
     "/* IOFramebuffer::convertCursorImage is not virtual: reach it from IOFramebuffer::attach (slot 206, inherited unchanged by\n"
     " * IONDRVFramebuffer) at their fixed distance inside IOGraphicsFamily (25G83 System KC symbols) */\n"
     "enum { L64_FB_SLOT_ATTACH = 206, L64_FB_CONVERT_FROM_ATTACH = 0x1bce, L64_CUR_MAX = 128 };\n"
     "struct linux64_hwcursor_desc {\t\t/* IOHardwareCursorDescriptor */\n"
     "\tuint16_t majorVersion, minorVersion;\n"
     "\tuint32_t height, width, bitDepth, maskBitDepth, numColors;\n"
     "\tuint32_t *colorEncodings;\n"
     "\tuint32_t flags, supportedSpecialEncodings;\n"
     "\tuint32_t specialEncodings[16];\n"
     "};\n"
     "struct linux64_hwcursor_info {\t\t/* IOHardwareCursorInfo */\n"
     "\tuint16_t majorVersion, minorVersion;\n"
     "\tuint32_t cursorHeight, cursorWidth;\n"
     "\tvoid *colorMap;\n"
     "\tuint8_t *hardwareCursorData;\n"
     "\tuint16_t cursorHotSpotX, cursorHotSpotY;\n"
     "\tuint32_t reserved[5];\n"
     "};\n"
     "/* handed to xnu.ko with LINUX64_CALL_CURSOR after every change (a2: 24 = the fields only, sizeof = with the pixels) */\n"
     "static struct linux64_cursor {\n"
     "\tvolatile uint32_t seq;\n"
     "\tint32_t x, y;\n"
     "\tuint32_t visible, width, height;\n"
     "\tuint32_t pixels[L64_CUR_MAX * L64_CUR_MAX];\t/* ARGB, not premultiplied; 0x00ffffff = invert the screen */\n"
     "} *linux64_cursor_shared;\n"
     "static uint32_t *linux64_cursor_staging;\n"
     "static struct {\n"
     "\tlinux64_fb_getattr_t getattr;\n"
     "\tlinux64_fb_convert_t convert;\n"
     "\tunsigned long attrq, imgs, imgfails, states;\n"
     "} linux64_cur;\n"
     "\n"
     "static IOReturn\n"
     "linux64_fb_getattr(IOService *self, uint32_t attr, uintptr_t *value)\n"
     "{\n"
     "\tif (attr == 'crsr' && value && self == linux64_vbl.fb) {\n"
     "\t\t*value = 1;\t/* kIOFBHWCursorSupported */\n"
     "\t\treturn kIOReturnSuccess;\n"
     "\t}\n"
     "\treturn linux64_cur.getattr(self, attr, value);\n"
     "}\n"
     "\n"
     "static IOReturn\n"
     "linux64_fb_curimg(IOService *self, void *img)\n"
     "{\n"
     "\tstruct linux64_hwcursor_desc desc;\n"
     "\tstruct linux64_hwcursor_info info;\n"
     "\n"
     "\tbzero(&desc, sizeof(desc));\n"
     "\tbzero(&info, sizeof(info));\n"
     "\tdesc.majorVersion = 1;\n"
     "\tdesc.height = desc.width = L64_CUR_MAX;\n"
     "\tdesc.bitDepth = 32;\n"
     "\tdesc.supportedSpecialEncodings = 0x04;\t\t/* kInvertingEncodedPixel */\n"
     "\tdesc.specialEncodings[1] = 0x00ffffff;\t\t/* [kInvertingEncoding] */\n"
     "\tinfo.majorVersion = 1;\n"
     "\tinfo.hardwareCursorData = (uint8_t *)linux64_cursor_staging;\n"
     "\tif (!linux64_cur.convert(self, img, &desc, &info) || !info.cursorWidth || !info.cursorHeight ||\n"
     "\t    info.cursorWidth > L64_CUR_MAX || info.cursorHeight > L64_CUR_MAX) {\n"
     "\t\tif (linux64_cur.imgfails++ < 4) {\n"
     "\t\t\tIOLog(\"linux64: cursor: image %p not converted\\n\", img);\n"
     "\t\t}\n"
     "\t\treturn kIOReturnUnsupported;\n"
     "\t}\n"
     "\tlinux64_cursor_shared->seq++;\n"
     "\t__atomic_thread_fence(__ATOMIC_SEQ_CST);\n"
     "\tmemcpy(linux64_cursor_shared->pixels, linux64_cursor_staging, info.cursorWidth * info.cursorHeight * 4);\n"
     "\tlinux64_cursor_shared->width = info.cursorWidth;\n"
     "\tlinux64_cursor_shared->height = info.cursorHeight;\n"
     "\t__atomic_thread_fence(__ATOMIC_SEQ_CST);\n"
     "\tlinux64_cursor_shared->seq++;\n"
     "\t(void)linux64_call2(LINUX64_CALL_CURSOR, (unsigned long)linux64_cursor_shared, sizeof(*linux64_cursor_shared));\n"
     "\tif (linux64_cur.imgs++ == 0) {\n"
     "\t\tIOLog(\"linux64: cursor: hardware cursor in use (%ux%u)\\n\", info.cursorWidth, info.cursorHeight);\n"
     "\t}\n"
     "\treturn kIOReturnSuccess;\n"
     "}\n"
     "\n"
     "static IOReturn\n"
     "linux64_fb_curstate(IOService *, int32_t x, int32_t y, bool visible)\n"
     "{\n"
     "\tlinux64_cursor_shared->seq++;\n"
     "\t__atomic_thread_fence(__ATOMIC_SEQ_CST);\n"
     "\tlinux64_cursor_shared->x = x;\n"
     "\tlinux64_cursor_shared->y = y;\n"
     "\tlinux64_cursor_shared->visible = visible;\n"
     "\t__atomic_thread_fence(__ATOMIC_SEQ_CST);\n"
     "\tlinux64_cursor_shared->seq++;\n"
     "\t(void)linux64_call2(LINUX64_CALL_CURSOR, (unsigned long)linux64_cursor_shared, 24);\n"
     "\tlinux64_cur.states++;\n"
     "\treturn kIOReturnSuccess;\n"
     "}\n"
     "\n"
     "/* hook the cursor slots when the convert routine is where the symbols say (both start with push rbp; mov rbp, rsp) */\n"
     "static void\n"
     "linux64_cursor_hook(void **vt, void **copy)\n"
     "{\n"
     "\tconst uint8_t *attach = (const uint8_t *)vt[L64_FB_SLOT_ATTACH];\n"
     "\tconst uint8_t *conv = attach + L64_FB_CONVERT_FROM_ATTACH;\n"
     "\tstatic const uint8_t prologue[4] = { 0x55, 0x48, 0x89, 0xe5 };\n"
     "\n"
     "\tif (memcmp(attach, prologue, 4) != 0 || memcmp(conv, prologue, 4) != 0) {\n"
     "\t\tIOLog(\"linux64: cursor: convertCursorImage not found; no hardware cursor\\n\");\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tlinux64_cursor_shared = (struct linux64_cursor *)IOMallocZero(sizeof(*linux64_cursor_shared));\n"
     "\tlinux64_cursor_staging = (uint32_t *)IOMallocZero(L64_CUR_MAX * L64_CUR_MAX * 4);\n"
     "\tif (!linux64_cursor_shared || !linux64_cursor_staging) {\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tif (linux64_call2(LINUX64_CALL_CURSOR, (unsigned long)linux64_cursor_shared, 0) != 0) {\t/* probe */\n"
     "\t\tIOLog(\"linux64: cursor: the host does not draw a cursor; no hardware cursor\\n\");\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tlinux64_cur.convert = (linux64_fb_convert_t)conv;\n"
     "\tlinux64_cur.getattr = (linux64_fb_getattr_t)vt[L64_FB_SLOT_GETATTR];\n"
     "\tcopy[2 + L64_FB_SLOT_GETATTR] = (void *)&linux64_fb_getattr;\n"
     "\tcopy[2 + L64_FB_SLOT_CURIMG] = (void *)&linux64_fb_curimg;\n"
     "\tcopy[2 + L64_FB_SLOT_CURSTATE] = (void *)&linux64_fb_curstate;\n"
     "\tIOLog(\"linux64: display: hardware cursor hooks on\\n\");\n"
     "}\n"
     "\n"
     "static bool\n"
     "linux64_fb_published(void *, void *, IOService *svc, IONotifier *)\n"
     "{\n"
     "\tif (linux64_vbl.fb || !svc || strcmp(svc->getMetaClass()->getClassName(), \"IONDRVFramebuffer\") != 0) {\n"
     "\t\treturn true;\n"
     "\t}\n"
     "\tvoid **vt = *(void ***)svc;\n"
     "\tint hw = 0;\n"
     "\tvoid **copy = (void **)IOMalloc((L64_FB_SLOTS + 2) * sizeof(void *));\n"
     "\tthread_call_t tc = thread_call_allocate(linux64_vbl_tick, nullptr);\n"
     "\n"
     "\tif (!copy || !tc) {\n"
     "\t\treturn true;\n"
     "\t}\n"
     "\tmemcpy(copy, vt - 2, (L64_FB_SLOTS + 2) * sizeof(void *));\t/* offset-to-top, RTTI, then the slots */\n"
     "\tlinux64_vbl.reg = (linux64_fb_reg_t)vt[L64_FB_SLOT_REG];\n"
     "\tlinux64_vbl.unreg = (linux64_fb_unreg_t)vt[L64_FB_SLOT_UNREG];\n"
     "\tlinux64_vbl.state = (linux64_fb_state_t)vt[L64_FB_SLOT_STATE];\n"
     "\tcopy[2 + L64_FB_SLOT_REG] = (void *)&linux64_fb_reg;\n"
     "\tcopy[2 + L64_FB_SLOT_UNREG] = (void *)&linux64_fb_unreg;\n"
     "\tcopy[2 + L64_FB_SLOT_STATE] = (void *)&linux64_fb_state;\n"
     "\tif (!PE_parse_boot_argn(\"-l64nohwcur\", &hw, sizeof(hw))) {\n"
     "\t\tlinux64_cursor_hook(vt, copy);\n"
     "\t}\n"
     "\tnanoseconds_to_absolutetime(16666667ULL, &linux64_vbl.interval);\n"
     "\tlinux64_vbl.tc = tc;\n"
     "\tlinux64_vbl.fb = svc;\n"
     "\t*(void ***)svc = copy + 2;\n"
     "\tIOLog(\"linux64: display VBL hook on %s\\n\", svc->getName());\n"
     "\treturn true;\n"
     "}\n"
     "\n"
     "static void\n"
     "linux64_vbl_setup(void)\n"
     "{\n"
     "\tint off = 0;\n"
     "\n"
     "\tif (PE_parse_boot_argn(\"-l64novbl\", &off, sizeof(off))) {\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tOSDictionary *m = IOService::serviceMatching(\"IONDRVFramebuffer\");\n"
     "\tif (m) {\n"
     "\t\t(void)IOService::addMatchingNotification(gIOFirstPublishNotification, m, linux64_fb_published, nullptr, nullptr, 0);\n"
     "\t\tm->release();\n"
     "\t}\n"
     "}\n"
     "\n")
SMC_HELPERS = (MARK +
     "static uint8_t linux64_osk[64];\n"
     "static bool linux64_osk_loaded;\n"
     "\n"
     "extern \"C\" bool linux64_smc_start(IOService * self, IOService * provider);\n"
     "extern \"C\" uint8_t linux64_smc_read_key(IOService * self, uint32_t key, uint64_t size, void * buf);\n"
     "\n"
     "extern \"C\" bool\n"
     "linux64_smc_start(IOService * self, IOService * provider)\n"
     "{\n"
     "\tif (!self->IOService::start(provider)) {\n"
     "\t\treturn false;\n"
     "\t}\n"
     "\tself->removeProperty(\"IOPlatformHaltRestartAction\");\n"
     "\tself->removeProperty(\"IOPlatformPanicAction\");\n"
     "\tself->removeProperty(\"IOUserClientClass\");\n"
     "\tself->registerService();\n"
     "\tIOLog(\"linux64: AppleSMC stand-in registered (answers OSK0/OSK1 only)\\n\");\n"
     "\treturn true;\n"
     "}\n"
     "\n"
     "extern \"C\" uint8_t\n"
     "linux64_smc_read_key(IOService * self __unused, uint32_t key, uint64_t size, void * buf)\n"
     "{\n"
     "\tif (linux64_osk_loaded && buf && size == 32 && (key == 0x4f534b30 || key == 0x4f534b31)) {\t/* 'OSK0', 'OSK1' */\n"
     "\t\tmemcpy(buf, linux64_osk + (key == 0x4f534b31 ? 32 : 0), 32);\n"
     "\t\treturn 0;\n"
     "\t}\n"
     "\treturn 0x84;\t/* kSMCKeyNotFound */\n"
     "}\n"
     "\n"
     "static void\n"
     "linux64_smc_setup(IOService * platform)\n"
     "{\n"
     "\tIORegistryEntry * chosen = IORegistryEntry::fromPath(\"/chosen\", gIODTPlane);\n"
     "\n"
     "\tif (chosen == nullptr) {\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tif (OSData * d = OSDynamicCast(OSData, chosen->getProperty(\"linux64-osk\"))) {\n"
     "\t\tif (d->getLength() == sizeof(linux64_osk)) {\n"
     "\t\t\tmemcpy(linux64_osk, d->getBytesNoCopy(), sizeof(linux64_osk));\n"
     "\t\t\tlinux64_osk_loaded = true;\n"
     "\t\t}\n"
     "\t\tchosen->removeProperty(\"linux64-osk\");\t/* only the kernel keeps a copy */\n"
     "\t}\n"
     "\tchosen->release();\n"
     "\tif (!linux64_osk_loaded) {\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tIOPlatformDevice * nub = new IOPlatformDevice;\n"
     "\tif (nub && nub->init()) {\n"
     "\t\tnub->setName(\"APP0001\");\n"
     "\t\tnub->setProperty(\"name\", (void *)\"APP0001\", sizeof(\"APP0001\"));\n"
     "\t\tif (nub->attach(platform)) {\n"
     "\t\t\tnub->registerService();\n"
     "\t\t\tIOLog(\"linux64: SMC nub APP0001 published (OSK from xnu.ko)\\n\");\n"
     "\t\t}\n"
     "\t}\n"
     "\tOSSafeReleaseNULL(nub);\n"
     "}\n"
     "\n" + MARK + VBL_HELPERS)
edit("iokit/Kernel/IOPlatformExpert.cpp",
     MARK + "class IOLinux64Platform : public IOPlatformExpert {\n",
     SMC_HELPERS + MARK + "class IOLinux64Platform : public IOPlatformExpert {\n")
# (IOLinux64Platform::start's linux64_smc_setup(this) call is inside that class's own edit above: a separate edit of the same
# text made a re-run miss "already applied" and insert the class a second time)

# ------------------------------------------------------------------- lapic_native.c
# A hosted XNU must never touch the real APIC: Linux owns it (timer vector, LVTs, x2APIC mode, IPIs). XNU's timers and IPIs reach the
# host through LINUX64_CALL_IDLE / LINUX64_CALL_IPI instead. So: (1) every MSR access in this file is shadowed (reads 0, writes
# dropped) when hosted; (2) the register layer is a no-op table; (3) lapic_init/lapic_configure/lapic_reinit return early with just
# enough state (APIC id 0, cpu map) for the rest of the kernel.
edit("osfmk/i386/lapic_native.c",
     "#include <i386/machine_check.h>\n",
     "#include <i386/machine_check.h>\n" + MARK +
     "#include <linux64/linux64.h>\n"
     "static uint64_t lapic_h_deadline;\t/* hosted: the TSC-deadline MSR is a variable (config reads it back until non-zero) */\n"
     "static inline uint64_t lapic_h_rdmsr64(uint32_t m) { return linux64_hook ? (m == 0x6e0 ? lapic_h_deadline : 0) : rdmsr64(m); }\n"
     "static inline void lapic_h_wrmsr64(uint32_t m, uint64_t v) { if (!linux64_hook) { wrmsr64(m, v); } else if (m == 0x6e0) { lapic_h_deadline = v; } }\n"
     "#undef rdmsr\n#undef wrmsr\n#define rdmsr64 lapic_h_rdmsr64\n#define wrmsr64 lapic_h_wrmsr64\n"
     "#define rdmsr(m, l, h) do { uint64_t _v = lapic_h_rdmsr64(m); (l) = (uint32_t)_v; (h) = (uint32_t)(_v >> 32); } while (0)\n"
     "#define wrmsr(m, l, h) lapic_h_wrmsr64((m), ((uint64_t)(h) << 32) | (uint32_t)(l))\n")
edit("osfmk/i386/lapic_native.c",
     "void\nlapic_init(void)\n{\n\tuint32_t        lo;\n\tuint32_t        hi;\n\tboolean_t       is_boot_processor;\n\tboolean_t       is_lapic_enabled;\n",
     MARK +
     "static void lapic_h_init(void) {}\n"
     "static uint32_t lapic_h_read(lapic_register_t r) { (void)r; return 0; }\n"
     "static void lapic_h_write(lapic_register_t r, uint32_t v) { (void)r; (void)v; }\n"
     "static uint64_t lapic_h_read_icr(void) { return 0; }\n"
     "static void lapic_h_write_icr(uint32_t d, uint32_t c) { (void)d; (void)c; }\n"
     "static lapic_ops_table_t lapic_hosted_ops = { lapic_h_init, lapic_h_read, lapic_h_write, lapic_h_read_icr, lapic_h_write_icr };\n\n"
     "void\nlapic_init(void)\n{\n\tuint32_t        lo;\n\tuint32_t        hi;\n\tboolean_t       is_boot_processor;\n\tboolean_t       is_lapic_enabled;\n\n"
     "\tif (linux64_hook) {\n\t\tlapic_ops = &lapic_hosted_ops;\n\t\tlapic_cpu_map_init();\n\t\tlapic_cpu_map(0, 0);\n\t\tcurrent_cpu_datap()->cpu_phys_number = 0;\n\t\treturn;\n\t}\n")
edit("osfmk/i386/lapic_native.c",
     "void\nlapic_configure(bool for_wake)\n{\n\tint     value;\n",
     "void\nlapic_configure(bool for_wake)\n{\n\tint     value;\n\n" + MARK + "\tif (linux64_hook) {\n\t\treturn;\n\t}\n")
edit("osfmk/i386/lapic_native.c",
     "lapic_reinit(bool for_wake)\n{\n\tuint32_t        lo;\n\tuint32_t        hi;\n\tboolean_t       is_boot_processor;\n\tboolean_t       is_lapic_enabled;\n\tboolean_t       is_local_x2apic;\n",
     "lapic_reinit(bool for_wake)\n{\n\tuint32_t        lo;\n\tuint32_t        hi;\n\tboolean_t       is_boot_processor;\n\tboolean_t       is_lapic_enabled;\n\tboolean_t       is_local_x2apic;\n\n" + MARK + "\tif (linux64_hook) {\n\t\treturn;\n\t}\n")

# ------------------------------------------------------------------- proc_reg.h
# A hosted XNU shares the CPU with Linux: XNU's writes to LSTAR/STAR/FMASK/SYSENTER_*, EFER, PAT, the MTRRs, DEBUGCTL, the perf
# counters and the feature controls would break Linux's syscall entry and memory typing after the first upcall. Only the segment base
# MSRs pass (the world switch already swaps them) and so do the SYSCALL MSRs STAR/LSTAR/CSTAR/FMASK: xnu.ko puts Linux's back on
# every upcall and at world exit, and XNU's before resuming it (without them launchd's first `syscall` entered Linux's entry
# point under XNU's page tables). Everything else is dropped.
edit("osfmk/i386/proc_reg.h",
     "#define wrmsr(msr, lo, hi) \\\n\t__asm__ volatile(\"wrmsr\" : : \"c\" (msr), \"a\" (lo), \"d\" (hi))\n",
     MARK + "extern unsigned long linux64_hook;\n"
     "static inline int\nlinux64_msr_write_ok(uint32_t msr)\n{\n\treturn !linux64_hook || msr == 0xc0000100 || msr == 0xc0000101 || msr == 0xc0000102 || (msr >= 0xc0000081 && msr <= 0xc0000084);\n}\n\n"
     "#define wrmsr(msr, lo, hi) \\\n\tdo { \\\n\t\tif (linux64_msr_write_ok(msr)) { \\\n\t\t\t__asm__ volatile(\"wrmsr\" : : \"c\" (msr), \"a\" (lo), \"d\" (hi)); \\\n\t\t} \\\n\t} while (0)\n")

# ------------------------------------------------------------------- memdev.c: host-file md disk
# xnu.ko hostdisk=FILE (hostdisk_rw=1 for writes) serves LINUX64_CALL_RAMDISK_SIZE/_RW on a Linux file. Here that file becomes
# the next free mdN (md0 when no RAM disk is passed): an md device whose blocks are not memory but host I/O, so the root (rd=md0)
# can be a writable, persistent, any-size HFS+ image instead of a copy in RAM. Strategy and raw I/O call the host synchronously;
# the hook reads/writes the XNU buffer directly (the hook runs on XNU's page tables). md's sizes are uint32 pages shifted in
# 32-bit arithmetic, so the image must stay under 4 GiB.
edit("bsd/dev/memdev.c",
     "#define mdPhys          0x04    /* This device is in physical memory */\n",
     "#define mdPhys          0x04    /* This device is in physical memory */\n"
     + MARK +
     "#define mdHost          0x08    /* hosted: blocks are the host's hostdisk file (LINUX64_CALL_RAMDISK_RW) */\n"
     "#include <linux64/linux64.h>\n"
     "#include <kern/kalloc.h>\n"
     "\n"
     "static long\n"
     "mdev_host_rw(int write, void *buf, uint64_t len, uint64_t off)\n"
     "{\n"
     "\tstruct linux64_rw_req q = { .write = (uint64_t)write, .off = off, .len = len, .buf = buf, .result = -5 };\n"
     "\n"
     "\t/* blocks for the host's I/O: out of the TLB-shootdown set meanwhile (seen: CPU 1 64 s in a disk read while CPU 0 spun\n\t * in pmap_flush_tlbs for its ack with Linux interrupts off on its CPU, \"IPI timeout ... @pmap.c:3123\") */\n\textern unsigned long linux64_x86_call_away(enum linux64_call call, unsigned long a1, unsigned long a2);\n\t(void)linux64_x86_call_away(LINUX64_CALL_RAMDISK_RW, (unsigned long)&q, 0);\n"
     "\treturn (long)q.result;\n"
     "}\n"
     "\n"
     "/* XNU's writes reach the host file through the host's page cache: flush it to stable storage on sync(2) and\n"
     " * DKIOCSYNCHRONIZE, or a host crash (or a killed VM) loses metadata the guest believes is on disk */\n"
     "void mdev_host_sync(void);\n"
     "void\n"
     "mdev_host_sync(void)\n"
     "{\n"
     "\tif (linux64_hook) {\n"
     "\t\textern unsigned long linux64_x86_call_away(enum linux64_call call, unsigned long a1, unsigned long a2);\n"
     "\t\t(void)linux64_x86_call_away(LINUX64_CALL_RAMDISK_SYNC, 0, 0);\n"
     "\t}\n"
     "}\n")

edit("bsd/dev/memdev.c",
     "\tmdata = ((addr64_t)mdev[devid].mdBase << 12) + uio->uio_offset; /* Point to the area in \"file\" */\n",
     MARK +
     "\tif (mdev[devid].mdFlags & mdHost) {\n"
     "\t\tuint64_t end = (uint64_t)mdev[devid].mdSize << 12;\n"
     "\t\tuint32_t chunk = 64 * 1024;\n"
     "\t\tchar *kb;\n"
     "\n"
     "\t\tstatus = 0;\n"
     "\t\tkb = kalloc_data(chunk, Z_WAITOK);\n"
     "\t\tif (!kb) {\n"
     "\t\t\treturn ENOMEM;\n"
     "\t\t}\n"
     "\t\twhile (uio_resid(uio) > 0 && (uint64_t)uio->uio_offset < end) {\n"
     "\t\t\tuint64_t n = MIN((uint64_t)uio_resid(uio), MIN((uint64_t)chunk, end - (uint64_t)uio->uio_offset));\n"
     "\t\t\tuint64_t off = (uint64_t)uio->uio_offset;\n"
     "\n"
     "\t\t\tif (uio_rw(uio) == UIO_READ) {\n"
     "\t\t\t\tif (mdev_host_rw(0, kb, n, off) != (long)n) {\n"
     "\t\t\t\t\tstatus = EIO;\n"
     "\t\t\t\t\tbreak;\n"
     "\t\t\t\t}\n"
     "\t\t\t\tstatus = uiomove(kb, (int)n, uio);\n"
     "\t\t\t} else {\n"
     "\t\t\t\tstatus = uiomove(kb, (int)n, uio);\n"
     "\t\t\t\tif (!status && mdev_host_rw(1, kb, n, off) != (long)n) {\n"
     "\t\t\t\t\tstatus = EIO;\n"
     "\t\t\t\t}\n"
     "\t\t\t}\n"
     "\t\t\tif (status) {\n"
     "\t\t\t\tbreak;\n"
     "\t\t\t}\n"
     "\t\t}\n"
     "\t\tkfree_data(kb, chunk);\n"
     "\t\treturn status;\n"
     "\t}\n"
     "\tmdata = ((addr64_t)mdev[devid].mdBase << 12) + uio->uio_offset; /* Point to the area in \"file\" */\n")

edit("bsd/dev/memdev.c",
     "\tif (buf_map(bp, (caddr_t *)&vaddr)) {\n\t\tpanic(\"ramstrategy: buf_map failed\");\n\t}\n",
     "\tif (buf_map(bp, (caddr_t *)&vaddr)) {\n\t\tpanic(\"ramstrategy: buf_map failed\");\n\t}\n"
     + MARK +
     "\tif (mdev[devid].mdFlags & mdHost) {\n"
     "\t\tuint64_t n = buf_count(bp);\n"
     "\t\tlong r = mdev_host_rw((buf_flags(bp) & B_READ) ? 0 : 1, (void *)vaddr, n, blkoff);\n"
     "\n"
     "\t\tbuf_unmap(bp);\n"
     "\t\tif (r != (long)n) {\n"
     "\t\t\tprintf(\"md%d: host %s of %llu at %llu -> %ld\\n\", devid, (buf_flags(bp) & B_READ) ? \"read\" : \"write\",\n"
     "\t\t\t    n, (uint64_t)blkoff, r);\n"
     "\t\t\tbuf_seterror(bp, r == -30 ? EROFS : EIO);\n"
     "\t\t} else {\n"
     "\t\t\tbuf_setresid(bp, 0);\n"
     "\t\t}\n"
     "\t\tbuf_biodone(bp);\n"
     "\t\treturn;\n"
     "\t}\n")

edit("bsd/dev/memdev.c",
     "\ndev_t\nmdevlookup(int devid)\n{\n",
     "\n" + MARK +
     "/* The host's hostdisk file as the next free mdN, once (IOFindBSDRoot may run several times). */\n"
     "void mdevadd_host(void);\n"
     "void\n"
     "mdevadd_host(void)\n"
     "{\n"
     "\tstatic int done;\n"
     "\tuint64_t size = 0;\n"
     "\tdev_t dev;\n"
     "\tint i;\n"
     "\n"
     "\tif (!linux64_hook || done) {\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tdone = 1;\n"
     "\tlinux64_call(LINUX64_CALL_RAMDISK_SIZE, &size);\n"
     "\tsize &= ~0xfffULL;\n"
     "\tif (!size) {\n"
     "\t\treturn;\n"
     "\t}\n"
     "\t/* a base page that overlaps no memory md: page 1 (host devices never use mdBase) */\n"
     "\tdev = mdevadd(-1, 1, (unsigned int)(size >> 12), 0);\n"
     "\tif ((int)dev == -1) {\n"
     "\t\treturn;\n"
     "\t}\n"
     "\ti = minor(dev);\n"
     "\tmdev[i].mdFlags |= mdHost;\n"
     "\tprintf(\"linux64: host disk is md%d, %llu bytes\\n\", i, size);\n"
     "}\n"
     "\ndev_t\nmdevlookup(int devid)\n{\n")

edit("iokit/bsddev/IOKitBSDInit.cpp",
     "//\n//\tNow check if we are trying to root on a memory device\n//\n",
     MARK +
     "\t{\n"
     "\t\textern void mdevadd_host(void);\n"
     "\t\tmdevadd_host();\t\t/* hosted: xnu.ko's hostdisk file as an md device (no-op otherwise) */\n"
     "\t}\n"
     "//\n//\tNow check if we are trying to root on a memory device\n//\n")

# ------------------------------------------------------------------- vfs_subr.c: writable hosted root
# A hosted root on xnu.ko's hostdisk (hostdisk_rw=1) can be mounted read-write from the start: boot-arg l64rootrw=1 clears
# MNT_RDONLY before the file system's mountroot. Apple's recovery keeps its root read-only and makes /System/Volumes/Data a
# separate writable volume (apfs_boot_util, which skips a non-APFS root); on one writable HFS+ volume nothing else would be
# writable (launchd's log, kernelmanagerd's temporary directory -> it exits and the System KC is never loaded).
edit("bsd/vfs/vfs_subr.c", "#include <linux64/linux64.h>\n",
     "#include <linux64/linux64.h>\n#include <pexpert/pexpert.h>\t/* PE_parse_boot_argn: l64rootrw */\n")
edit("bsd/vfs/vfs_subr.c",
     "\t\tmp = vfs_rootmountalloc_internal(vfsp, \"root_device\");\n\t\tmp->mnt_devvp = rootvp;\n",
     "\t\tmp = vfs_rootmountalloc_internal(vfsp, \"root_device\");\n\t\tmp->mnt_devvp = rootvp;\n"
     + MARK +
     "\t\tif (linux64_hook) {\n"
     "\t\t\tint l64rw = 0;\n"
     "\n"
     "\t\t\t/* not for APFS: an image-booted APFS root (rp0=file:///IMG) is mounted read-only and goes writable through\n"
     "\t\t\t * mount-phase-1's mount -uw; APFS refuses a writable initial root mount */\n"
     "\t\t\tif (PE_parse_boot_argn(\"l64rootrw\", &l64rw, sizeof(l64rw)) && l64rw && strcmp(vfsp->vfc_name, \"apfs\")) {\n"
     "\t\t\t\tmp->mnt_flag &= ~MNT_RDONLY;\n"
     "\t\t\t}\n"
     "\t\t}\n")

# ------------------------------------------------------------------- IOPlatformExpert.cpp: NVRAM, and the boot display as a "display" nub
edit("iokit/Kernel/IOPlatformExpert.cpp", "#include <linux64/linux64.h>\n",
     "#include <linux64/linux64.h>\n#include <IOKit/IODeviceMemory.h>\t/* the display nub's range */\n")

# ------------------------------------------------------------------- IONVRAM.cpp: a NULL key reads nothing
# AppleImage4 (x86 chip, _darwin_cpl0_query_property_bool) reads property 0x20 with a NULL key on purpose; on a Mac the node is
# AppleEFINVRAM. The hosted platform's /options is plain IODTNVRAM, whose copyProperty(const char *) passed NULL to
# OSSymbol::withCString -> strnlen(NULL) page fault at mac_policy_initmach.
edit("iokit/Kernel/IONVRAM.cpp",
     "IODTNVRAM::copyProperty(const char *aKey) const\n{\n\tOSSharedPtr<const OSSymbol> keySymbol;\n\tOSSharedPtr<OSObject>       theObject;\n\n",
     "IODTNVRAM::copyProperty(const char *aKey) const\n{\n\tOSSharedPtr<const OSSymbol> keySymbol;\n\tOSSharedPtr<OSObject>       theObject;\n\n"
     + MARK +
     "\tif (aKey == nullptr) {\n"
     "\t\treturn nullptr;\n"
     "\t}\n")

# ------------------------------------------------------------------- IONVRAMCHRPHandler.cpp: an empty in-memory NVRAM
# The hosted /options IODTNVRAM has no nvram-proxy-data (no firmware NVRAM): the CHRP handler then had no image, no partition
# offsets and no variable dictionary, and unserializeVariables() read through a NULL image. Give it a zeroed bank whose
# common partition is empty: variables live in memory for the run (no NVRAM controller, so nothing is written anywhere).
edit("iokit/Kernel/IONVRAMCHRPHandler.cpp",
     "\tif ((image != nullptr) && (length != 0)) {\n\t\tif (handler->unserializeImage(image, length) != kIOReturnSuccess) {\n\t\t\tDEBUG_ALWAYS(\"Unable to unserialize image, len=%#x\\n\", (unsigned int)length);\n\t\t}\n\t}\n",
     "\tif ((image != nullptr) && (length != 0)) {\n\t\tif (handler->unserializeImage(image, length) != kIOReturnSuccess) {\n\t\t\tDEBUG_ALWAYS(\"Unable to unserialize image, len=%#x\\n\", (unsigned int)length);\n\t\t}\n\t}\n"
     + MARK +
     "\telse if (length > sizeof(chrp_nvram_header_t)) {\n"
     "\t\thandler->_nvramImage = IONewData(uint8_t, length);\n"
     "\t\trequire(handler->_nvramImage != nullptr, exit);\n"
     "\t\tbzero(handler->_nvramImage, length);\n"
     "\t\thandler->_commonPartitionOffset = sizeof(chrp_nvram_header_t);\n"
     "\t\thandler->_commonPartitionSize = (uint32_t)length - sizeof(chrp_nvram_header_t);\n"
     "\t\thandler->_systemPartitionOffset = 0xFFFFFFFF;\n"
     "\t\thandler->_systemPartitionSize = 0;\n"
     "\t\thandler->_varDict = OSDictionary::withCapacity(1);\n"
     "\t}\n")

# ------------------------------------------------------------------- kern_newsysctl.c: name the colliding sysctl
edit("bsd/kern/kern_newsysctl.c",
     "\t\t\t\tpanic(\"attempting to register a sysctl at previously registered slot : %d\",\n\t\t\t\t    oidp->oid_number);\n",
     "\t\t\t\t" + "/* LINUX64-X86 */ " + "panic(\"attempting to register a sysctl at previously registered slot : %d (%s, parent has %s)\",\n\t\t\t\t    oidp->oid_number, oidp->oid_name ? oidp->oid_name : \"?\", p->oid_name ? p->oid_name : \"?\");\n")

# ------------------------------------------------------------------- vfs_subr.c: is a file system of this name registered?
edit("bsd/vfs/vfs_subr.c",
     "extern int (*mountroot)(void);\n",
     MARK +
     "/* linux64_rematch_bsd (IOKitBSDInit.cpp) direct-starts hfs only when IOKit matching has not registered it */\n"
     "int linux64_vfs_registered(const char *name);\n"
     "int\n"
     "linux64_vfs_registered(const char *name)\n"
     "{\n"
     "\tstruct vfstable *v;\n"
     "\tint found = 0;\n"
     "\n"
     "\tmount_list_lock();\n"
     "\tfor (v = vfsconf; v; v = v->vfc_next) {\n"
     "\t\tif (strncmp(v->vfc_name, name, MFSNAMELEN) == 0) {\n"
     "\t\t\tfound = 1;\n"
     "\t\t\tbreak;\n"
     "\t\t}\n"
     "\t}\n"
     "\tmount_list_unlock();\n"
     "\treturn found;\n"
     "}\n\n"
     "extern int (*mountroot)(void);\n")

# ------------------------------------------------------------------- input for the GUI: kern.l64_input + l64hid's HID entitlements
# tools/x86/userland/l64hid (a root daemon of the hosted macOS) makes a keyboard and a tablet with IOHIDUserDevice and feeds
# them the host's evdev records. It reads them with sysctl kern.l64_input (LINUX64_CALL_INPUT_READ: xnu.ko's input_in file).
edit("bsd/kern/kern_sysctl.c",
     "SYSCTL_PROC(_kern, OID_AUTO, sched_stats, CTLFLAG_LOCKED, 0, 0, sysctl_sched_stats, \"-\", \"\");\n",
     "SYSCTL_PROC(_kern, OID_AUTO, sched_stats, CTLFLAG_LOCKED, 0, 0, sysctl_sched_stats, \"-\", \"\");\n"
     + MARK +
     "#include <linux64/linux64.h>\n"
     "/* the hosted kernel's input events (whole 8-byte Linux evdev records), for l64hid; root only */\n"
     "static int\n"
     "sysctl_l64_input SYSCTL_HANDLER_ARGS\n"
     "{\n"
     "#pragma unused(oidp, arg1, arg2)\n"
     "\tchar buf[512];\n"
     "\n"
     "\tif (!linux64_hook) {\n"
     "\t\treturn ENOENT;\n"
     "\t}\n"
     "\tif (req->newptr != USER_ADDR_NULL || !kauth_cred_issuser(kauth_cred_get())) {\n"
     "\t\treturn EPERM;\n"
     "\t}\n"
     "\tif (req->oldptr == USER_ADDR_NULL) {\n"
     "\t\treturn SYSCTL_OUT(req, NULL, sizeof(buf));\n"
     "\t}\n"
     "\tstruct linux64_buf_req q = { .buf = buf, .len = MIN(sizeof(buf), req->oldlen) & ~7ULL, .result = 0 };\n"
     "\tif (q.len) {\n"
     "\t\tlinux64_call(LINUX64_CALL_INPUT_READ, &q);\n"
     "\t}\n"
     "\treturn SYSCTL_OUT(req, buf, q.result > 0 ? (size_t)q.result : 0);\n"
     "}\n"
     "SYSCTL_PROC(_kern, OID_AUTO, l64_input, CTLTYPE_OPAQUE | CTLFLAG_RD | CTLFLAG_LOCKED | CTLFLAG_MASKED, 0, 0,\n"
     "    sysctl_l64_input, \"S\", \"hosted input events\");\n")

# IOHIDFamily's IOHIDResourceDeviceUserClient wants com.apple.developer.hid.virtual.device (and the user-access-device one);
# there is no Apple signing here, so the hosted kernel grants exactly those two to a root process named l64hid.
edit("iokit/bsddev/IOKitBSDInit.cpp",
     "extern \"C\" boolean_t\nIOTaskHasEntitlement(task_t task, const char *entitlement)\n{\n",
     MARK +
     "#include <linux64/linux64.h>\n"
     "extern \"C\" int proc_getpid(proc_t);\n"
     "extern \"C\" int proc_suser(proc_t);\n"
     "extern \"C\" boolean_t linux64_hid_grant(proc_t proc, const char *entitlement);\n"
     "extern \"C\" boolean_t\n"
     "linux64_hid_grant(proc_t proc, const char *entitlement)\n"
     "{\n"
     "\tchar name[32];\n"
     "\n"
     "\tif (!linux64_hook || proc == NULL || entitlement == NULL) {\n"
     "\t\treturn false;\n"
     "\t}\n"
     "\tif (strcmp(entitlement, \"com.apple.developer.hid.virtual.device\") != 0 &&\n"
     "\t    strcmp(entitlement, \"com.apple.hid.manager.user-access-device\") != 0) {\n"
     "\t\treturn false;\n"
     "\t}\n"
     "\tproc_name(proc_getpid(proc), name, sizeof(name));\n"
     "\treturn strcmp(name, \"l64hid\") == 0 && proc_suser(proc) == 0;\n"
     "}\n\n"
     "extern \"C\" boolean_t\nIOTaskHasEntitlement(task_t task, const char *entitlement)\n{\n")
edit("iokit/bsddev/IOKitBSDInit.cpp",
     "\tkern_return_t ret = amfi->OSEntitlements.queryEntitlementBooleanWithProc(\n\t\tproc,\n\t\tentitlement);\n\n\tif (ret == KERN_SUCCESS) {\n\t\treturn true;\n\t}\n\n\treturn false;\n}\n",
     "\tkern_return_t ret = amfi->OSEntitlements.queryEntitlementBooleanWithProc(\n\t\tproc,\n\t\tentitlement);\n\n\tif (ret == KERN_SUCCESS) {\n\t\treturn true;\n\t}\n\n"
     "\t" + "/* LINUX64-X86 */ " + "return linux64_hid_grant(proc, entitlement);\n}\n")
edit("iokit/bsddev/IOKitBSDInit.cpp",
     "\tkern_return_t ret = amfi->OSEntitlements.queryEntitlementBooleanWithProc(\n\t\tproc,\n\t\tentitlement);\n\tif (ret == KERN_SUCCESS) {\n\t\treturn true;\n\t}\n\n\t/* Check for the presence of an object */\n",
     "\tkern_return_t ret = amfi->OSEntitlements.queryEntitlementBooleanWithProc(\n\t\tproc,\n\t\tentitlement);\n\tif (ret == KERN_SUCCESS) {\n\t\treturn true;\n\t}\n"
     "\t" + "/* LINUX64-X86 */ " + "if (linux64_hid_grant(proc, entitlement)) {\n\t\treturn true;\n\t}\n\n\t/* Check for the presence of an object */\n")
edit("iokit/Kernel/IOUserClient.cpp",
     "\tkern_return_t ret = amfi->OSEntitlements.copyEntitlementAsOSObjectWithProc(\n\t\tproc,\n\t\tentitlement,\n\t\t&entitlement_object);\n\n\tif (ret != KERN_SUCCESS) {\n\t\treturn NULL;\n\t}\n\tassert(entitlement_object != NULL);\n",
     "\tkern_return_t ret = amfi->OSEntitlements.copyEntitlementAsOSObjectWithProc(\n\t\tproc,\n\t\tentitlement,\n\t\t&entitlement_object);\n\n"
     "\t" + "/* LINUX64-X86 */ " + "if (ret != KERN_SUCCESS) {\n"
     "\t\treturn linux64_hid_grant(proc, entitlement) ? (OSObject *)kOSBooleanTrue : NULL;\n"
     "\t}\n\tassert(entitlement_object != NULL);\n")

edit("iokit/Kernel/IOUserClient.cpp",
     "OSObject *\nIOUserClient::copyClientEntitlement( task_t task,\n",
     MARK + "extern \"C\" boolean_t linux64_hid_grant(proc_t proc, const char *entitlement);\t/* IOKitBSDInit.cpp */\n\n"
     "OSObject *\nIOUserClient::copyClientEntitlement( task_t task,\n")

# ------------------------------------------------------------------- SMP: secondary CPUs and IPIs
# A secondary CPU is a kernel thread xnu.ko made on Linux CPU n before XNU ran. start_cpu() asks the host to start it
# (LINUX64_CALL_CPU_START, a1 = the CPU's "LAPIC id" = its Linux cpu, a2 = its cpu_data) instead of INIT/SIPI; the thread
# enters linux64_cpu_entry -> vstart's AP path -> i386_init_slave. An IPI is a flag in the target's slot plus
# LINUX64_CALL_IPI, which kicks that Linux CPU out of idle (or interrupts its user code: the vector reaches interrupt() as a
# host interrupt). The target runs cpu_signal_handler() where its interrupts come back on (ml_set_interrupts_enabled) and
# after a host interrupt from user mode. Spin waits in XNU poll their cross-calls themselves (cpu_signal_handler(NULL)).
edit("osfmk/i386/i386_init.c",
     "\t\t/* Find our logical cpu number */\n\t\tcpu = lapic_to_cpu[lapic_safe_apicid()];\n",
     "\t\t/* Find our logical cpu number */\n"
     "\t\t" + "/* LINUX64-X86 */ " + "cpu = linux64_hook ? linux64_ap_cpu[linux64_cpu_slot()] : lapic_to_cpu[lapic_safe_apicid()];\n")
edit("osfmk/i386/mp.c",
     "#include <i386/mp.h>\n",
     "#include <i386/mp.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("osfmk/i386/mp.c",
     "\ti386_start_cpu(psip->target_lapic, psip->target_cpu);\n",
     MARK +
     "\tif (linux64_hook) {\n"
     "\t\tlinux64_call2(LINUX64_CALL_CPU_START, (unsigned long)psip->target_lapic,\n"
     "\t\t    (unsigned long)cpu_datap(psip->target_cpu));\n"
     "\t\t/* wait for it with host yields, not mp_wait_for_cpu_up's delay() spin with this Linux CPU's interrupts off: the\n"
     "\t\t * new CPU's host thread can need this CPU meanwhile (a kernel TLB-flush IPI), and then it never started\n"
     "\t\t * (\\\"Failed to start CPU 01\\\", 3 of 20 soak boots) */\n"
     "\t\tuint64_t l64_deadline = mach_absolute_time() + 10ULL * NSEC_PER_SEC;\n"
     "\t\twhile (!cpu_datap(psip->target_cpu)->cpu_running && mach_absolute_time() < l64_deadline) {\n"
     "\t\t\t(void)linux64_call2(LINUX64_CALL_IDLE, 0, (unsigned long)&linux64_ipi_pending[linux64_cpu_slot()]);\n"
     "\t\t}\n"
     "\t} else {\n"
     "\t\ti386_start_cpu(psip->target_lapic, psip->target_cpu);\n"
     "\t}\n")
edit("osfmk/i386/mp.c",
     "long\nNMI_pte_corruption_callback(",
     MARK +
     "/* hosted: this CPU's pending IPI (linux64_ipi_pending), taken with interrupts (virtually) off */\n"
     "static x86_saved_state_t linux64_ipi_regs[MAX_CPUS];\n"
     "void linux64_x86_ipi_take(x86_saved_state_t *regs);\n"
     "void\n"
     "linux64_x86_ipi_take(x86_saved_state_t *regs)\n"
     "{\n"
     "\tunsigned int s = linux64_cpu_slot();\n"
     "\n"
     "\tif (!linux64_ipi_pending[s]) {\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tlinux64_ipi_pending[s] = 0;\n"
     "\t/* non-NULL: the whole signal set (ASTs too); the state is only read by the debugger's MP_KDP */\n"
     "\tcpu_signal_handler(regs ? regs : &linux64_ipi_regs[cpu_number()]);\n"
     "}\n\n"
     "long\nNMI_pte_corruption_callback(")
edit("osfmk/i386/lapic_native.c",
     "\tif (vector < lapic_interrupt_base) {\n\t\tvector += lapic_interrupt_base;\n\t}\n\n\tstate = ml_set_interrupts_enabled(FALSE);\n",
     MARK +
     "\tif (linux64_hook) {\t/* the target's flag, then the host kicks its Linux CPU */\n"
     "\t\t(void)vector;\n"
     "\t\t(void)state;\n"
     "\t\tos_atomic_store(&linux64_ipi_pending[LINUX64_CPU_SLOT(cpu_to_lapic[cpu])], 1, release);\n"
     "\t\tlinux64_call2(LINUX64_CALL_IPI, (unsigned long)cpu_to_lapic[cpu], 0);\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tif (vector < lapic_interrupt_base) {\n\t\tvector += lapic_interrupt_base;\n\t}\n\n\tstate = ml_set_interrupts_enabled(FALSE);\n")

# ------------------------------------------------------------------- IORegistryEntry.cpp: a NULL key reads nothing
# AppleImage4's x86 property query passes a NULL key (on a Mac the entry is AppleEFINVRAM, which handles it). IODTNVRAM got
# the same guard above; with two CPUs the read reached plain IORegistryEntry::getProperty(const char *) -> strnlen(NULL).
edit("iokit/Kernel/IORegistryEntry.cpp",
     "OSObject *\nIORegistryEntry::getProperty( const char * aKey) const\n{\n\tconst OSSymbol * tmpKey = OSSymbol::withCString( aKey );\n",
     "OSObject *\nIORegistryEntry::getProperty( const char * aKey) const\n{\n"
     + MARK +
     "\tif (aKey == NULL) {\n\t\treturn NULL;\n\t}\n"
     "\tconst OSSymbol * tmpKey = OSSymbol::withCString( aKey );\n")

# ------------------------------------------------------------------- cpu_topology.c: a hosted XNU has some of the CPUs
# x86_validate_topology() wants every logical CPU CPUID reports per package registered (the MADT's); hosted, XNU gets
# Linux CPUs 0..cpus-1 and Linux keeps the rest.
edit("osfmk/i386/cpu_topology.c",
     "#include <i386/cpu_topology.h>\n",
     "#include <i386/cpu_topology.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("osfmk/i386/cpu_topology.c",
     "\tx86_validate_topology();\n",
     "\t" + "/* LINUX64-X86 */ " + "if (!linux64_hook) {\n\t\tx86_validate_topology();\n\t}\n")

# The secondary CPUs are registered and started before lockdown (processor_count and the like are SECURITY_READ_ONLY_LATE:
# IOLinux64Platform::start runs after it and faulted writing them), where AppleACPICPU does it on a Mac (during PE_init_iokit).
edit("osfmk/i386/machine_routines.c",
     "boolean_t\nml_get_interrupts_enabled(void)\n",
     MARK +
     "#include <pexpert/device_tree.h>\n"
     "/* hosted: register every CPU (xnu.ko's /chosen linux64-cpus; XNU CPU n = Linux CPU n, its \"LAPIC id\"), set the count,\n"
     " * then start each, the boot CPU first: AppleACPICPU's order */\n"
     "static uint32_t linux64_ncpu = 1;\n"
     "void linux64_x86_register_cpus(void);\n"
     "void linux64_x86_start_cpus(void);\n"
     "/* before vm_commpage_init(): registering raises machine_info's logical/physical CPU counts, which the commpage records */\n"
     "void\n"
     "linux64_x86_register_cpus(void)\n"
     "{\n"
     "\tDTEntry chosen;\n"
     "\tvoid const *prop;\n"
     "\tunsigned int size;\n"
     "\tprocessor_t processor;\n"
     "\n"
     "\tif (SecureDTLookupEntry(NULL, \"/chosen\", &chosen) == kSuccess &&\n"
     "\t    SecureDTGetProperty(chosen, \"linux64-cpus\", &prop, &size) == kSuccess && size == sizeof(uint32_t) &&\n"
     "\t    *(uint32_t const *)prop >= 1) {\n"
     "\t\tlinux64_ncpu = *(uint32_t const *)prop;\n"
     "\t}\n"
     "\tif (linux64_ncpu <= 1) {\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tfor (uint32_t c = 0; c < linux64_ncpu; c++) {\n"
     "\t\tml_processor_register((cpu_id_t)(uintptr_t)(c + 1), c, &processor, c == 0, FALSE);\n"
     "\t}\n"
     "\tml_set_max_cpus(linux64_ncpu);\n"
     "}\n"
     "\n"
     "/* after the commpage is mapped (a started CPU updates it on its first context switch), before lockdown (starting writes\n"
     " * SECURITY_READ_ONLY_LATE data such as processor_count) */\n"
     "void\n"
     "linux64_x86_start_cpus(void)\n"
     "{\n"
     "\tprocessor_t processor;\n"
     "\n"
     "\tif (linux64_ncpu <= 1) {\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tfor (uint32_t c = 0; c < linux64_ncpu; c++) {\n"
     "\t\tml_processor_register((cpu_id_t)(uintptr_t)(c + 1), c, &processor, c == 0, TRUE);\n"
     "\t}\n"
     "\tprintf(\"linux64: %u CPUs\\n\", linux64_ncpu);\n"
     "}\n"
     "\n"
     "void linux64_x86_ipi_poll(void);\n"
     "void\n"
     "linux64_x86_ipi_poll(void)\n"
     "{\n"
     "\tif (!linux64_hook) {\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tunsigned int s = linux64_cpu_slot();\n"
     "\tif (linux64_vint[s] && linux64_ipi_pending[s]) {\n"
     "\t\textern void linux64_x86_ipi_take(x86_saved_state_t *regs);\n"
     "\t\tlinux64_vint[s] = 0;\n"
     "\t\tlinux64_x86_ipi_take(NULL);\n"
     "\t\tlinux64_vint[s] = 1;\n"
     "\t}\n"
     "\t/* a long wait (a TLB-flush or cross-call wait, a spinlock) keeps this Linux CPU's interrupts off: now and then let Linux\n"
     "\t * take them, or a host operation another CPU waits in (its disk read) can need this CPU and both wait forever */\n"
     "\tstatic unsigned int linux64_poll_turns[LINUX64_CPU_SLOTS];\n"
     "\tif ((++linux64_poll_turns[s] & 0x3ff) == 0) {\n"
     "\t\t(void)linux64_call2(LINUX64_CALL_IDLE, 0, (unsigned long)&linux64_ipi_pending[s]);\n"
     "\t}\n"
     "}\n"
     "\n"
     "/* A host call that can block (disk I/O): no XNU code runs on this CPU meanwhile, so leave the TLB-shootdown set as an idle\n"
     " * CPU does (MARK_CPU_ACTIVE catches up on return) instead of making other CPUs wait for the host operation. */\n"
     "unsigned long linux64_x86_call_away(enum linux64_call call, unsigned long a1, unsigned long a2);\n"
     "unsigned long\n"
     "linux64_x86_call_away(enum linux64_call call, unsigned long a1, unsigned long a2)\n"
     "{\n"
     "\tboolean_t istate = ml_set_interrupts_enabled(FALSE);\n"
     "\tdisable_preemption();\n"
     "\tint cnum = cpu_number();\n"
     "\tMARK_CPU_IDLE(cnum);\n"
     "\tunsigned long r = linux64_call2(call, a1, a2);\n"
     "\tMARK_CPU_ACTIVE(cnum);\n"
     "\tenable_preemption();\n"
     "\t(void)ml_set_interrupts_enabled(istate);\n"
     "\treturn r;\n"
     "}\n"
     "\n"
     "boolean_t\nml_get_interrupts_enabled(void)\n")
# ...and before vm_commpage_init(), as on a Mac (AppleACPICPU registers them in PE_init_iokit): commpage_populate() records
# machine_info.logical_cpu_max/physical_cpu_max, which ml_processor_register raises. Registered after it, the commpage said
# 1 logical CPU while kNumCPUs said 2: libmalloc sized its per-CPU blocks for one CPU and every process on CPU 1 faulted.
edit("osfmk/kern/startup.c",
     "\t/*\n\t *\tInitialize the shared region module.\n\t */\n\tvm_commpage_init();\n",
     MARK +
     "#if defined(__x86_64__)\n"
     "\tif (linux64_hook) {\n"
     "\t\textern void linux64_x86_register_cpus(void);\n"
     "\t\tlinux64_x86_register_cpus();\n"
     "\t}\n"
     "#endif\n"
     "\t/*\n\t *\tInitialize the shared region module.\n\t */\n\tvm_commpage_init();\n")
edit("osfmk/kern/startup.c",
     "\tkernel_startup_initialize_upto(STARTUP_SUB_LOCKDOWN);\n\n\t/*\n\t * Get rid of segments used to bootstrap kext loading.",
     MARK +
     "#if defined(__x86_64__)\n"
     "\tif (linux64_hook) {\n"
     "\t\textern void linux64_x86_start_cpus(void);\n"
     "\t\tlinux64_x86_start_cpus();\n"
     "\t}\n"
     "#endif\n"
     "\tkernel_startup_initialize_upto(STARTUP_SUB_LOCKDOWN);\n\n\t/*\n\t * Get rid of segments used to bootstrap kext loading.")

# cpu_machine_init() hands cpu_id to the platform's IOCPU (PE_cpu_machine_init); a hosted machine has no IOCPU (the ids
# linux64_x86_start_cpus() registers are plain numbers), so skip that callback.
edit("osfmk/i386/cpu.c",
     "#include <i386/machine_routines.h>\n",
     "#include <i386/machine_routines.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("osfmk/i386/cpu.c",
     "\tPE_cpu_machine_init(cdp->cpu_id, !cdp->cpu_boot_complete);\n\tcdp->cpu_boot_complete = TRUE;\n",
     "\t" + "/* LINUX64-X86 */ " + "if (!linux64_hook) {\n\t\tPE_cpu_machine_init(cdp->cpu_id, !cdp->cpu_boot_complete);\n\t}\n\tcdp->cpu_boot_complete = TRUE;\n")

edit("osfmk/i386/acpi.c",
     "#include <console/serial_protos.h>\n",
     "#include <console/serial_protos.h>\n" + MARK + "#include <pexpert/device_tree.h>\t/* /chosen linux64-cpus */\n")

# A secondary CPU's first entry runs on Linux's selectors (CS 0x10, Linux's kernel code). Once cpu_desc_load() has XNU's GDT
# in, CS 0x10 is XNU's data segment: the first trap's iretq (an #NM from lazy FPU, before this CPU's first upcall resets the
# selectors) loaded it and faulted, cascading in ks_64bit_return. Load XNU's: CS = KERNEL64_CS (far return), null data/stack.
edit("osfmk/i386/i386_init.c",
     "\t\tcpu_desc_load(cpu_datap(cpu));\n#if DEBUG\n\t\tDBG(\"CPU: %d, GSBASE initial value: 0x%llx\\n\", cpu, (unsigned long long)gsbase);\n#endif\n",
     "\t\tcpu_desc_load(cpu_datap(cpu));\n"
     + MARK +
     "\t\tif (linux64_hook) {\n"
     "\t\t\t__asm__ volatile (\n"
     "\t\t\t\t\"pushq %[cs]\\n\\t\"\n"
     "\t\t\t\t\"leaq 1f(%%rip), %%rax\\n\\t\"\n"
     "\t\t\t\t\"pushq %%rax\\n\\t\"\n"
     "\t\t\t\t\"lretq\\n\"\n"
     "\t\t\t\t\"1:\\n\\t\"\n"
     "\t\t\t\t\"xorl %%eax, %%eax\\n\\t\"\n"
     "\t\t\t\t\"movl %%eax, %%ss\\n\\t\"\n"
     "\t\t\t\t\"movl %%eax, %%ds\\n\\t\"\n"
     "\t\t\t\t\"movl %%eax, %%es\\n\\t\"\n"
     "\t\t\t\t: : [cs] \"i\" (KERNEL64_CS) : \"rax\", \"memory\");\n"
     "\t\t}\n"
     "#if DEBUG\n\t\tDBG(\"CPU: %d, GSBASE initial value: 0x%llx\\n\", cpu, (unsigned long long)gsbase);\n#endif\n")

# user_trap() turns interrupts on with a raw `sti` (pal_sti) before handling the fault. Hosted, the hardware IF must stay
# clear in kernel mode: with it on, the kernel ran every user fault with real interrupts enabled, and a host interrupt there
# took this CPU's pending IPI in the middle of thread_dispatch with the thread's lock held (2 CPUs: "hwlock: thread ... is
# trying to lock ... recursively" from ast_check). The virtual flag instead.
edit("osfmk/i386/trap.c",
     "\tif (type == T_PAGE_FAULT) {\n\t\tthread_reset_pcs_will_fault(thread);\n\t}\n\n\tpal_sti();\n",
     "\tif (type == T_PAGE_FAULT) {\n\t\tthread_reset_pcs_will_fault(thread);\n\t}\n\n"
     + MARK +
     "\tif (linux64_hook) {\n"
     "\t\t(void)ml_set_interrupts_enabled(TRUE);\n"
     "\t} else {\n"
     "\t\tpal_sti();\n"
     "\t}\n")

# A wait loop that runs with interrupts (virtually) on counts on an interrupt to service other CPUs' requests meanwhile.
# Hosted, the hardware IF stays clear in the kernel, so the host's kick is held until interrupts are toggled or the CPU calls
# the host: two CPUs each waiting on the other deadlocked (CPU 0 in mp_cpus_call_wait for a DTrace cross-call to CPU 1,
# CPU 1 in pmap_flush_tlbs for CPU 0's TLB ack; "IPI timeout ... @pmap.c:3118"). linux64_x86_ipi_poll() takes this CPU's
# pending IPI as the interrupt would (virtual interrupts off around the handler); the wait loops call it.
edit("osfmk/i386/mp.c",
     "\t\t\tcpu_signal_handler(NULL);\n\t\t}\n\t\tif (mp_spin_timeout(tsc_spin_start)) {\n\t\t\tcpumask_t       cpus_unresponsive;\n",
     "\t\t\tcpu_signal_handler(NULL);\n\t\t}\n"
     + MARK +
     "\t\telse {\n"
     "\t\t\textern void linux64_x86_ipi_poll(void);\n"
     "\t\t\tlinux64_x86_ipi_poll();\n"
     "\t\t}\n"
     "\t\tif (mp_spin_timeout(tsc_spin_start)) {\n\t\t\tcpumask_t       cpus_unresponsive;\n")
edit("osfmk/x86_64/pmap.c",
     "pmap_tlbi_response(uint32_t lcpu, uint32_t rcpu, bool ngflush)\n{\n\tbool responded = false;\n",
     "pmap_tlbi_response(uint32_t lcpu, uint32_t rcpu, bool ngflush)\n{\n\tbool responded = false;\n"
     + MARK +
     "\t{\n"
     "\t\textern void linux64_x86_ipi_poll(void);\n"
     "\t\tlinux64_x86_ipi_poll();\t/* called on every turn of the TLB-flush wait loops */\n"
     "\t}\n")
edit("osfmk/kern/locks.c",
     "#if __x86_64__\n\tif (!to.hwst_interruptible) {\n\t\thandle_pending_TLB_flushes();\n\t}\n#endif /* __x86_64__ */\n",
     "#if __x86_64__\n\tif (!to.hwst_interruptible) {\n\t\thandle_pending_TLB_flushes();\n\t}\n"
     + MARK +
     "\telse {\n"
     "\t\textern void linux64_x86_ipi_poll(void);\n"
     "\t\tlinux64_x86_ipi_poll();\n"
     "\t}\n"
     "#endif /* __x86_64__ */\n")

# Paravirtual ticket locks: XNU turns them on when CPUID shows KVM with PV_UNHALT (the test VM, Linux's KVM guest features).
# A waiter then halts with `sti; hlt` (real interrupts on, in the middle of the scheduler: a timer interrupt in thread_select
# re-took the pset lock, "lck_ticket ... invalid" panic) and is kicked with a KVM hypercall aimed at Linux's APIC ids. Hosted
# XNU is not the guest kernel: plain spinning ticket locks.
edit("osfmk/i386/locks_i386.c",
     "#include <i386/mp.h>\n",
     "#include <i386/mp.h>\n" + MARK + "#include <linux64/linux64.h>\n")
edit("osfmk/i386/locks_i386.c",
     "\thas_lock_pv = cpuid_vmm_present() &&\n",
     MARK +
     "\tif (linux64_hook) {\n"
     "\t\treturn;\n"
     "\t}\n"
     "\thas_lock_pv = cpuid_vmm_present() &&\n")


# md sizes in 64 bits: mdSize (4 KiB pages) was uint32_t and every `mdSize << 12` was 32-bit arithmetic, so a disk of 4 GiB
# or more wrapped (the host disk used to be capped at 4 GiB for that). A full-system work disk needs more.
edit("bsd/dev/memdev.c",
     "\tuint32_t        mdSize;         /* size in pages (pages are assumed to be 4K). Multiply by 4096 to find actual size. */\n",
     MARK + "\tuint64_t        mdSize;         /* size in pages (pages are assumed to be 4K). Multiply by 4096 to find actual size. */\n")

# flush the host disk on DKIOCSYNCHRONIZE (F_FULLFSYNC, unmount) and sync(2): mdev_host_sync (memdev edit above)
edit("bsd/dev/memdev.c",
     "\tcase DKIOCGETBLOCKSIZE:\n",
     MARK +
     "\tcase DKIOCSYNCHRONIZE:\n"
     "\tcase DKIOCSYNCHRONIZECACHE:\n"
     "\t\tif (!(mdev[devid].mdFlags & mdHost)) {\n"
     "\t\t\treturn ENOTTY;\n"
     "\t\t}\n"
     "\t\tmdev_host_sync();\n"
     "\t\treturn 0;\n"
     "\n"
     "\tcase DKIOCGETBLOCKSIZE:\n")
edit("bsd/vfs/vfs_syscalls.c",
     "\tvfs_iterate(LK_NOWAIT, sync_callback, NULL);\n\n\tif (print_vmpage_stat) {\n",
     MARK +
     "\tvfs_iterate(LK_NOWAIT, sync_callback, NULL);\n"
     "#if defined(__x86_64__)\n"
     "\t{\n"
     "\t\textern void mdev_host_sync(void);\t/* hosted: the host disk file to stable storage */\n"
     "\t\tmdev_host_sync();\n"
     "\t}\n"
     "#endif\n"
     "\n\tif (print_vmpage_stat) {\n")

# ---------------------------------------------------------------- the kernel firehose buffer (os_log)
# The link used a stub libfirehose_kernel (build-firehose-stub.sh) whose __firehose_buffer_create returns a 0-byte buffer.
# The full system's logd maps the kernel's buffer and stops on that ("BUG IN LIBDISPATCH: Unexpected kernel buffer size",
# ud2), three times, and launchd's death of logd panics XNU. Build Apple's own kernel side instead: libdispatch's
# src/firehose/firehose_buffer.c under KERNEL (libdispatch-1542.100.32, APSL), into libkern. The kernel then defines
# every symbol the stub archive has, so the archive's member is never pulled in.
for _f in ("firehose_buffer.c", "firehose_buffer_internal.h", "firehose_inline_internal.h"):
    put("libkern/firehose/" + _f)
# the real kernel declarations (the earlier stand-in fixed the chunk count and lacked the hooks the buffer calls)
put("EXTERNAL_HEADERS/os/firehose_buffer_private.h")
edit("libkern/conf/files",
     "libkern/gen/OSAtomicOperations.c\t\t\tstandard\n",
     MARK.replace("/*", "#").replace(" */", "") + "libkern/firehose/firehose_buffer.c\t\t\tstandard\n"
     "libkern/gen/OSAtomicOperations.c\t\t\tstandard\n")

# imageboot of a local disk image (rp0=file:///IMG) from the hosted outer root: the outer root comes from rootdev=md0, but
# APFS's mountroot reads rootdev=/rd= as well and then takes the image's container from the outer md device as a ramdisk
# boot (a second container on the same image: "SIP recorded the same protected device with different entitlements"
# panic). Hide them once the image is attached, so APFS roots from the IOKit disk the image became.
edit("bsd/kern/imageboot.c",
     "\t\trootdev = dev;\n\t\tmountroot = NULL;\n\t\tprintf(\"%s: root device 0x%x\\n\", __FUNCTION__, rootdev);\n",
     "\t\trootdev = dev;\n\t\tmountroot = NULL;\n\t\tprintf(\"%s: root device 0x%x\\n\", __FUNCTION__, rootdev);\n"
     + MARK +
     "#if defined(__x86_64__)\n"
     "\t\t{\n"
     "\t\t\textern uintptr_t linux64_hook;\n"
     "\t\t\tchar *l64ba = linux64_hook ? PE_boot_args() : NULL;\n"
     "\t\t\tfor (char *l64p = l64ba; l64p && *l64p; l64p++) {\n"
     "\t\t\t\tif ((l64p == l64ba || l64p[-1] == ' ') && (!strncmp(l64p, \"rootdev=\", 8) || !strncmp(l64p, \"rd=\", 3))) {\n"
     "\t\t\t\t\tl64p[0] = 'x';\t/* \"xootdev=\", \"xd=\": no longer the root for anyone */\n"
     "\t\t\t\t}\n"
     "\t\t\t}\n"
     "\t\t}\n"
     "#endif\n")

# ------------------------------------------------------------------- machine_cpu.h: spin loops hear IPIs
# Hosted XNU kernel code always runs with the real IF off (interrupts are virtual): another CPU's IPI (linux64_ipi_pending)
# is noticed only at a host call or where linux64_x86_ipi_poll() is called. On a Mac a spin loop with interrupts on takes
# IPIs as they come; hosted it was deaf until its next host call. Seen on 2 CPUs (full macOS, ~1 in 10 boots, GUI): XNU CPU 0
# sent an IPI, then made no host call for 64 s while CPU 1 waited in pmap_flush_tlbs for its TLB-flush response ("IPI
# timeout, unresponsive CPU bitmap: 0x1" @pmap.c:3123). Nearly every XNU spin loop calls cpu_pause() (lock_wait_for_event,
# the rw-lock and mp.c wait loops): hosted, it also answers a pending TLB-flush request (handle_pending_TLB_flushes, what
# native spin loops with interrupts off already call; it only acts on this CPU's MP_TLB_FLUSH bit). It must NOT take the whole
# IPI there (linux64_x86_ipi_poll): some code masks interrupts with a raw cli that the virtual flag does not see, and taking
# the IPI handler inside such a region re-took a held thread lock ("hwlock ... recursively", 3 of 6 boots).
edit("osfmk/i386/machine_cpu.h",
     "static inline void\ncpu_pause(void)\n{\n\t__builtin_ia32_pause();\n}\n",
     MARK +
     "__BEGIN_DECLS\nextern unsigned long linux64_hook;\nextern unsigned int real_ncpus;\n__END_DECLS\n\n"
     "static inline void\ncpu_pause(void)\n{\n\t__builtin_ia32_pause();\n"
     "\t/* LINUX64-X86: hosted spin loops answer TLB shootdowns (no IPI reaches them). Only once a second CPU is registered:\n"
     "\t * early boot spins before this CPU's cpu_data exists (testing linux64_hook alone hung every boot at kernel entry). */\n"
     "\tif (linux64_hook && real_ncpus > 1) {\n"
     "\t\thandle_pending_TLB_flushes();\n\t}\n}\n")

# ------------------------------------------------------------ pmap_internal.h: PV bit locks spin through cpu_pause()
# bit_lock() (bit_routines.h) is a bare btl/jb spin that never calls cpu_pause(), so the TLB-flush answer above never runs
# in it. pmap holds a PV-head bit lock while it waits in pmap_flush_tlbs for the other CPUs; a CPU spinning on that same lock
# then never answers, and both wait forever. Seen on 2 CPUs at the login screen: XNU CPU 1 stuck in
# pmap_remove_range_options at the inlined LOCK_PVH spin (bt/jb, found by an RCU-stall NMI reporting its RIP), CPU 0 in
# pmap_flush_tlbs, then "IPI timeout, unresponsive CPU bitmap: 0x2" @pmap.c:3123. On a Mac the spinning CPU still takes the
# flush IPI (interrupts are on there). Hosted, the PV and PV-hash locks spin with cpu_pause() between attempts.
edit("osfmk/i386/pmap_internal.h",
     "#define lock_pvh_pai(pai)       bit_lock(pai, (void *)pv_lock_table)\n",
     MARK +
     "#include <i386/machine_cpu.h>\n"
     "static inline void\nlinux64_bit_lock(int bit, void *l)\n{\n"
     "\tfor (;;) {\n"
     "\t\tunsigned char was;\n"
     "\t\t__asm__ volatile (\"lock btsl %2, %1\\n\\tsetc %0\" : \"=q\" (was), \"+m\" (*(volatile int *)l) : \"r\" (bit) : \"memory\", \"cc\");\n"
     "\t\tif (!was) {\n\t\t\treturn;\n\t\t}\n"
     "\t\tcpu_pause();\t/* hosted: answers a pending TLB flush while we wait */\n"
     "\t}\n}\n"
     "#define lock_pvh_pai(pai)       linux64_bit_lock(pai, (void *)pv_lock_table)\n")
edit("osfmk/i386/pmap_internal.h",
     "#define lock_hash_hash(hash)    bit_lock(hash, (void *)pv_hash_lock_table)\n",
     "#define lock_hash_hash(hash)    linux64_bit_lock(hash, (void *)pv_hash_lock_table)\n")

# ------------------------------------------------- machine_routines.c: kernel_preempt_check is a hosted preemption point
# A kernel loop that polls under a mutex (lock, check, unlock, retry) is preempted on a Mac: the other CPU's wakeup IPI sets
# AST_URGENT, and the next enable_preemption -> kernel_preempt_check() traps (T_PREEMPT) because IF is set. Hosted, IF is
# always clear in XNU's kernel, so kernel_preempt_check never preempted and the IPI was never taken: DiskImages'
# IOHDIXHDDriveInKernel::getCommandFromWaitingQueue spun (barrier flag set, nothing outstanding) on XNU CPU 1 for a minute
# after a GUI login, CPU 0 waited for its TLB-flush ack ("IPI timeout ... bitmap 0x2" @pmap.c:3123; found from the RCU-stall
# NMI's caller chain). Hosted: take a pending IPI here (linux64_x86_ipi_poll checks the virtual IF, and every 1024 turns lets
# Linux run): CPU 0's TLB flush gets its ack, and the thread that ends the spin can run there.
edit("osfmk/i386/machine_routines.c",
     "\tassert(get_preemption_level() == 0);\n\n\tif (__improbable(*ast_pending() & AST_URGENT)) {\n"
     "\t\t/*\n\t\t * can handle interrupts and preemptions\n\t\t * at this point\n\t\t */\n"
     "\t\t__asm__ volatile (\"pushf; pop\t%0\"  :  \"=r\" (flags));\n\n\t\tintr = ((flags & EFL_IF) != 0);\n",
     "\tassert(get_preemption_level() == 0);\n\n"
     + MARK +
     "\tif (linux64_hook) {\n"
     "\t\tif (real_ncpus > 1) {\n"
     "\t\t\tlinux64_x86_ipi_poll();\t/* hosted: the wakeup/TLB IPIs a Mac would take here */\n"
     "\t\t}\n"
     "\t\t/*\n"
     "\t\t * Hosted kernel preemption. The native path below traps (int $T_PREEMPT) only if the real IF is set, which it\n"
     "\t\t * never is hosted, so kernel threads were never preempted here. Preempt as the hosted ml_set_interrupts_enabled\n"
     "\t\t * does: ast_taken_kernel() with the virtual IF off (an interrupt gate's state), only where a Mac could take the\n"
     "\t\t * trap: virtual IF on, no interrupt context, not the idle thread, on this thread's own kernel stack.\n"
     "\t\t */\n"
     "\t\tif (LINUX64_VINT && get_interrupt_level() == 0 &&\n"
     "\t\t    mach_absolute_time() >= current_cpu_datap()->rtclock_timer.deadline) {\n"
     "\t\t\t/* XNU's timer is due: take it here as its interrupt would (quantum expiry sets AST_URGENT) */\n"
     "\t\t\textern int rtclock_intr(x86_saved_state_t *);\n"
     "\t\t\tdisable_preemption();\n"
     "\t\t\tLINUX64_VINT = 0;\n"
     "\t\t\trtclock_intr(NULL);\n"
     "\t\t\tLINUX64_VINT = 1;\n"
     "\t\t\tenable_preemption_no_check();\n"
     "\t\t}\n"
     "\t\tif ((*ast_pending() & AST_URGENT) && LINUX64_VINT && get_interrupt_level() == 0 &&\n"
     "\t\t    !(current_thread()->state & TH_IDLE) &&\n"
     "\t\t    ((((uintptr_t)__builtin_frame_address(0)) ^ current_cpu_datap()->cpu_kernel_stack) & kernel_stack_mask) == 0) {\n"
     "\t\t\tstatic unsigned long linux64_kpreempts;\n"
     "\t\t\tif (linux64_kpreempts++ == 0) {\n"
     "\t\t\t\t(void)linux64_call2(LINUX64_CALL_KPRINTF, (unsigned long)\"linux64: first hosted kernel preemption\", 0);\n"
     "\t\t\t}\n"
     "\t\t\tLINUX64_VINT = 0;\n"
     "\t\t\tast_taken_kernel();\n"
     "\t\t\tLINUX64_VINT = 1;\n"
     "\t\t}\n"
     "\t\treturn;\n"
     "\t}\n"
     "\tif (__improbable(*ast_pending() & AST_URGENT)) {\n"
     "\t\t/*\n\t\t * can handle interrupts and preemptions\n\t\t * at this point\n\t\t */\n"
     "\t\t__asm__ volatile (\"pushf; pop\t%0\"  :  \"=r\" (flags));\n\n\t\tintr = ((flags & EFL_IF) != 0);\n")
# Not done: also trapping T_PREEMPT on the virtual IF. With it, the first login boot panicked in WKdm_compress_new on a
# non-XNU address (CR2 0xffffffff8100010c), i.e. the hosted T_PREEMPT path (never exercised before) is not safe yet.

# ------------------------------------------------------------------- pmap.c: kernel_map stays out of Linux's kernel range
# IdlePDPT[510]/[511] (0xffffffff80000000 and up: Linux's kernel text and modules) are Linux's page tables, grafted in at
# boot (see above), but kernel_map ran to VM_MAX_KERNEL_ADDRESS, and kmem_range_init places its shuffled claims up to the
# map's end. On some boots a claim (the compressor's c_buffers in the one seen) landed there: XNU made page tables inside
# Linux's PD pages, and the first write to Linux's read-only text faulted ("Kernel trap ... page fault" in
# WKdm_compress_new, R12 = dest_buf = 0xffffffff81000000 = Linux _text, CR2 = _text + 0x10c). pmap_virtual_space() hands
# virtual_end to kmem_init, so end the kernel's VA space below Linux's.
edit("osfmk/x86_64/pmap.c",
     "\tvirtual_end = (vm_offset_t)(VM_MAX_KERNEL_ADDRESS);\n",
     "\tvirtual_end = (vm_offset_t)(VM_MAX_KERNEL_ADDRESS);\n"
     + MARK +
     "\tif (linux64_hook) {\n"
     "\t\tvirtual_end = (vm_offset_t)0xFFFFFFFF7FFFEFFFUL;\t/* below IdlePDPT[510] (Linux's kernel text, modules) */\n"
     "\t}\n")

print("x86 LINUX64 machine layer applied")
