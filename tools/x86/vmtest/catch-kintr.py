# gdb -q -batch -x catch-kintr.py : break at XNU's interrupt(state) (slide 0x10000000) and report the first ones that
# interrupted KERNEL code (hosted XNU should never take a hardware interrupt in kernel mode: real IF stays clear there).
# x86_saved_state_t: flavor + pad (16 B), then x86_saved_state64: 17 quads + 4 dwords = 152 B, then isf:
# trapno u16 @168, cpu u16 @170, trapfn @176, err @184, rip @192, cs @200, rflags @208, rsp @216.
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


intr = [a for a, n in syms if n == '_interrupt'][0] + SLIDE
gdb.execute('set pagination off')
gdb.execute('set confirm off')
gdb.execute('target remote 127.0.0.1:12346')
gdb.execute('hbreak *%d' % intr)
seen = total = 0
while seen < 6 and total < 400000:
    gdb.execute('continue')
    total += 1
    if (int(gdb.parse_and_eval('$rip')) & (2**64 - 1)) != intr:
        continue
    st = int(gdb.parse_and_eval('$rdi')) & (2**64 - 1)
    try:
        cs = q(st + 200)
    except gdb.error:
        continue
    if cs & 3:
        continue
    seen += 1
    rbp = q(st + 16 + 13 * 8)
    chain = []
    for i in range(14):
        try:
            chain.append(sym(q(rbp + 8)))
            rbp = q(rbp)
        except gdb.error:
            break
        if not rbp:
            break
    print('KERNEL interrupt #%d (of %d) on gdb thread %d: vector %#x rip %s rflags %#x' % (
        seen, total, gdb.selected_thread().num, q(st + 168) & 0xffff, sym(q(st + 192)), q(st + 208)))
    print('    ', ' <- '.join(chain))
gdb.execute('delete')
gdb.execute('detach')
