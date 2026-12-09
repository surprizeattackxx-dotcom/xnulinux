# gdb -q -batch -x catch-linuxgs.py : stop at XNU's kernel exception dispatch when GS base is still Linux's, dump the frame.
import gdb

gdb.execute('set pagination off')
gdb.execute('set confirm off')
gdb.execute('target remote 127.0.0.1:12346')
regs = [r.name for r in gdb.selected_frame().architecture().registers()]
print('has gs_base:', 'gs_base' in regs)
gdb.execute('hbreak *0xffffff80104995e0')
hits = 0
while True:
    gdb.execute('continue')
    hits += 1
    gsb = int(gdb.parse_and_eval('$gs_base')) & 0xffffffffffffffff
    if (gsb >> 40) != 0xffffff:
        print('HIT after %d dispatches: gs_base=%x' % (hits, gsb))
        gdb.execute('x/14gx $rsp')
        gdb.execute('info registers rip rsp rax rcx rdx r8 r9 r10 r12 eflags cs ss cr2 cr3 cr0 gs_base k_gs_base')
        break
    if hits % 2000 == 0:
        print('dispatches', hits, 'gs_base %x' % gsb)
gdb.execute('delete')
gdb.execute('detach')
