# gdb -q -batch -x catch-if.py [FUNCS via env IFFUNCS] : hardware breakpoints at a few XNU kernel functions; report the
# first hit where the REAL interrupt flag is on (hosted XNU keeps it off in kernel mode), the previous clean hit on the same
# vCPU, and the RBP chain of both.
import gdb, bisect, os

SLIDE = 0x10000000
syms = []
for l in open('/tmp/ksyms.txt'):
    p = l.split()
    if len(p) == 3 and p[1] in 'Tt':
        syms.append((int(p[0], 16), p[2]))
syms.sort()
keys = [a for a, _ in syms]
byname = {n: a for a, n in syms}


def sym(v):
    u = v - SLIDE
    if not (0xffffff8000000000 <= u < 0xffffff8002000000):
        return hex(v)
    i = bisect.bisect_right(keys, u) - 1
    return '%s+%x' % (syms[i][1], u - syms[i][0])


def q(a):
    return int(gdb.parse_and_eval('*(unsigned long *)%d' % a)) & (2**64 - 1)


def reg(r):
    return int(gdb.parse_and_eval('$' + r)) & (2**64 - 1)


def chain():
    out = [sym(reg('rip')), 'ret ' + sym(q(reg('rsp')))]
    rbp = reg('rbp')
    for i in range(16):
        try:
            out.append(sym(q(rbp + 8)))
            rbp = q(rbp)
        except gdb.error:
            break
        if not rbp:
            break
    return ' <- '.join(out)


funcs = os.environ.get('IFFUNCS', '_thread_invoke,_Thread_continue,_machine_idle,_thread_dispatch').split(',')
addrs = {}
gdb.execute('set pagination off')
gdb.execute('set confirm off')
gdb.execute('target remote 127.0.0.1:12346')
for f in funcs:
    a = byname[f] + SLIDE
    addrs[a] = f
    gdb.execute('hbreak *%d' % a)
last = {}
n = 0
while n < 300000:
    try:
        gdb.execute('continue')
    except gdb.error as e:
        print('stop:', e)
        break
    n += 1
    rip = reg('rip')
    if rip not in addrs:
        continue
    t = gdb.selected_thread().num
    fl = reg('eflags')
    if fl & 0x200:
        print('IF ON at %s on gdb thread %d after %d hits, eflags %#x' % (addrs[rip], t, n, fl))
        print('   now :', chain())
        print('   prev clean on this vCPU:', last.get(t))
        break
    if n % 7 == 0 or t not in last:
        last[t] = chain()
gdb.execute('delete')
gdb.execute('detach')
