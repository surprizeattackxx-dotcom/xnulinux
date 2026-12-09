# gdb -q -batch -x catch-cpu1.py : the first traps XNU takes on its second CPU (gdb thread 2 = vCPU 1 = Linux CPU 1).
# Breaks at ks_dispatch (slide 0x10000000) and prints the trap frame of the first few hits on that vCPU.
import gdb

gdb.execute('set pagination off')
gdb.execute('set confirm off')
gdb.execute('target remote 127.0.0.1:12346')
gdb.execute('hbreak *0xffffff8010499950')
seen = 0
total = 0
while seen < 4 and total < 200000:
    gdb.execute('continue')
    total += 1
    t = gdb.selected_thread().num
    if t != 2:
        continue
    seen += 1
    print('=== hit %d on thread %d (after %d dispatches)' % (seen, t, total))
    gdb.execute('x/12gx $rsp')
    gdb.execute('info registers rip rsp rax rbx rcx rdx rdi rsi r15 eflags cs ss cr2 cr3 gs_base k_gs_base')
gdb.execute('delete')
gdb.execute('detach')
