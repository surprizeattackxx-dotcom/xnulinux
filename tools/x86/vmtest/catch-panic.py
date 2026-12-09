# gdb -q -batch -x catch-panic.py : break at XNU's panic (slide 0x10000000), walk the RBP chain of the panicking vCPU and
# print each vCPU's GS base / CPU number / active thread.
import gdb, bisect

SLIDE = 0x10000000
syms = []
for l in open('/tmp/ksyms.txt'):
    p = l.split()
    if len(p) == 3 and p[1] in 'Tt':
        syms.append((int(p[0], 16), p[2]))
syms.sort()
keys = [a for a, _ in syms]


def sym(v):
    u = v - SLIDE
    if not (0xffffff8000000000 <= u < 0xffffff8002000000):
        return hex(v)
    i = bisect.bisect_right(keys, u) - 1
    return '%s+%x' % (syms[i][1], u - syms[i][0])


def q(a):
    return int(gdb.parse_and_eval('*(unsigned long *)%d' % a)) & (2**64 - 1)


panic = [a for a, n in syms if n == '_panic'][0] + SLIDE
gdb.execute('set pagination off')
gdb.execute('set confirm off')
gdb.execute('target remote 127.0.0.1:12346')
gdb.execute('hbreak *%d' % panic)
gdb.execute('continue')
me = gdb.selected_thread().num
print('panic on gdb thread', me)
rbp = int(gdb.parse_and_eval('$rbp')) & (2**64 - 1)
print('  ', sym(q(int(gdb.parse_and_eval('$rsp')) & (2**64 - 1))))
for i in range(30):
    try:
        ret = q(rbp + 8)
        print('  ', sym(ret))
        rbp = q(rbp)
    except gdb.error:
        break
    if rbp == 0:
        break
lockp = int(gdb.parse_and_eval('$rsi')) & (2**64 - 1)
print('panic args rdi %x rsi %x rdx %x' % (int(gdb.parse_and_eval('$rdi')) & (2**64-1), lockp, int(gdb.parse_and_eval('$rdx')) & (2**64-1)))
for l in open('/tmp/ksyms-all.txt'):
    p = l.split()
    if len(p) == 3 and p[2] == '_cpu_data_ptr':
        cdp = int(p[0], 16) + SLIDE
for c in range(2):
    try:
        d = q(cdp + 8 * c)
        print('XNU cpu %d: cpu_data %x active_thread %x cpu_number %d' % (c, d, q(d + 0x10), q(d + 0x20) & 0xffffffff))
        st = q(d + 0x28)
        if st:
            print('   int_state %x: vector %#x rip %s cs %#x rflags %#x rsp %x' % (st, q(st + 168) & 0xffff, sym(q(st + 192)), q(st + 200), q(st + 208), q(st + 216)))
    except gdb.error as e:
        print('cpu', c, e)
for t in gdb.selected_inferior().threads():
    t.switch()
    gs = int(gdb.parse_and_eval('$gs_base')) & (2**64 - 1)
    kgs = int(gdb.parse_and_eval('$k_gs_base')) & (2**64 - 1)
    rip = int(gdb.parse_and_eval('$rip')) & (2**64 - 1)
    info = ''
    for base in (gs, kgs):
        if (base >> 40) == 0xffffff:
            try:
                # cpu_data: cpu_this at 0, cpu_active_thread at 8, cpu_number at 0x18 (x86_64 cpu_data_t layout)
                info += ' [base %x: this %x active_thread %x cpu_number %d]' % (base, q(base), q(base + 0x10), q(base + 0x20) & 0xffffffff)
            except gdb.error:
                pass
    print('thread %d rip %s gs %x kgs %x%s' % (t.num, sym(rip), gs, kgs, info))
    if (gs >> 40) == 0xffffff and t.num != me:
        rbp = int(gdb.parse_and_eval('$rbp')) & (2**64 - 1)
        ch = []
        for i in range(25):
            try:
                ch.append(sym(q(rbp + 8)))
                rbp = q(rbp)
            except gdb.error:
                break
            if not rbp:
                break
        print('    chain:', ' <- '.join(ch))
gdb.execute('detach')
