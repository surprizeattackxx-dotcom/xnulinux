#!/bin/bash
# Relink the RELEASE_X86_64 XNU kernel so every segment sits at the slot Apple's
# com.apple.kernel entry occupies in BootKernelExtensions.kc (see kc-relink.md).
# Reuses objects from the existing build (run `KCFG=RELEASE JOBS=12 ./build-xnu.sh` first if stale).
# Output: $OBJ/kernel.kc.unstripped and $OBJ/kernel.kc (stripped -S -x, like `kernel`).
set -eo pipefail
B=/home/deck/xnulinux-build
OBJ=$B/xnu12377/BUILD/obj/RELEASE_X86_64
export PATH=$B/user-bin:$B/macho-out/bin:$B/macho-out/toolchain/bin:$B/llvm:$B:$PATH
export PYTHONPATH=$B/macho-out/python-deps
SDK=$B/sdk
export GUNYAH_LINUX=1 GUNYAH_LINUX_CC=$B/macho-out/bin/target-clang GUNYAH_LINUX_CXX=$B/macho-out/bin/target-clang++ GUNYAH_APPLE_TARGET=x86_64-apple-macos26.1
V=0xffffff8000000000
a() { printf -- "-Wl,-segaddr,%s,0x%x " "$1" $((V + $2)); }
# Apple slots (offsets from 0xffffff8000000000), taken from the com.apple.kernel entry header
# NOTES: __LAST shares 0x146b000 with __PRELINK_INFO in Apple layout, but ld64 rejects duplicate -segaddr;
# both are 0-size so __LAST is left to ld. __LINKEDIT goes after our bigger __LINKINFO (inside KC top-level __LINKEDIT).
SEGADDRS="$(
a __HIB 0x100000;  a __TEXT 0x2e8000;  a __DATA_CONST 0x210000; a __LASTDATA_CONST 0x2e7000
a __KLD 0xce8000;  a __PRELINK_TEXT 0xcfa000; a __DATA 0x1150000; a __KLDDATA 0x142a000
a __VECTORS 0x146a000; a __PRELINK_INFO 0x146b000; a __LINKINFO 0x3404000; a __LINKEDIT 0x34a7000 )"
cd $OBJ
OUT=$OBJ/kernel.kc.unstripped
target-clang++ -nostdlib -nostdlib -fapple-kext -Wl,-e,__start -Wl,-sectalign,__TEXT,__text,0x1000 -Wl,-sectalign,__DATA,__common,0x1000 -Wl,-sectalign,__DATA,__bss,0x1000 -Wl,-sectcreate,__PRELINK_TEXT,__text,/dev/null -Wl,-segprot,__PRELINK_TEXT,r-x,r-x -Wl,-sectcreate,__PRELINK_INFO,__info,/dev/null -Wl,-pagezero_size,0x0 -Wl,-version_load_command -Wl,-function_starts -Wl,-headerpad,152 -L$SDK/usr/local/lib/kernel -L$SDK/usr/local/lib/kernel/platform -arch x86_64 \
 -Wl,-pie $SEGADDRS -Wl,-image_base,0xffffff80002e8000 \
 -Wl,-sectalign,__HIB,__bootPT,0x1000 -Wl,-sectalign,__HIB,__desc,0x1000 -Wl,-sectalign,__HIB,__data,0x1000 -Wl,-sectalign,__HIB,__text,0x1000 -Wl,-sectalign,__HIB,__const,0x1000 -Wl,-sectalign,__HIB,__bss,0x1000 -Wl,-sectalign,__HIB,__common,0x1000 -Wl,-sectalign,__HIB,__llvm_prf_cnts,0x1000 -Wl,-sectalign,__HIB,__llvm_prf_names,0x1000 -Wl,-sectalign,__HIB,__llvm_prf_data,0x1000 -Wl,-sectalign,__HIB,__textcoal_nt,0x1000 -Wl,-sectalign,__HIB,__cstring,0x1000 -Wl,-sectalign,__DATA,__percpu,0x1000 \
 -Wl,-rename_section,__DATA,__const,__DATA_CONST,__const -Wl,-segprot,__DATA_CONST,r--,r-- -Wl,-rename_section,__KLD,__const,__KLDDATA,__const -Wl,-rename_section,__KLD,__cstring,__KLDDATA,__cstring -Wl,-segprot,__KLDDATA,rw-,rw- -Wl,-segprot,__KLD,r-x,r-x -Wl,-no_zero_fill_sections \
 -mmacosx-version-min=26.1 -DXNU_TARGET_OS_OSX -Wl,-add_split_seg_info -Wl,-kernel -Wl,-alias_list,$OBJ/all-alias.exp -Wl,-sectcreate,__LINKINFO,__symbolsets,$OBJ/symbolsets.plist -Wl,-segprot,__LINKINFO,r--,r-- \
 -filelist link.filelist lastkerneldataconst.o lastkernelconstructor.o nonlto.o version.o -o $OUT $SDK/usr/local/lib/kernel/libcc_kext.a -L$SDK/usr/local/lib/kernel -L$SDK/usr/local/lib/kernel/platform -lfirehose_kernel
x86_64-apple-darwin-strip -S -x $OUT -o $OBJ/kernel.kc
ls -la $OUT $OBJ/kernel.kc
