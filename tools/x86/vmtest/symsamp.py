#!/usr/bin/env python3
# symsamp.py SAMPLES [KSYMS]: symbolize sample-cpus.py output ("round R thread T rip X rsp Y gs Z stack W...") against
# llvm-nm -n of the unstripped kernel (slide 0x10000000). Prints per line: round, vCPU, RIP symbol, kernel symbols on the stack.
import bisect, sys

SLIDE = 0x10000000
syms = []
for l in open(sys.argv[2] if len(sys.argv) > 2 else '/tmp/ksyms.txt'):
    p = l.split()
    if len(p) == 3 and p[1] in 'Tt':
        syms.append((int(p[0], 16), p[2]))
syms.sort()
keys = [a for a, _ in syms]


def sym(v):
    u = v - SLIDE
    if not (0xffffff8000000000 <= u < 0xffffff8002000000):
        return None
    i = bisect.bisect_right(keys, u) - 1
    if i < 0 or syms[i][1].startswith('_panic_label'):
        return None
    return '%s+%x' % (syms[i][1], u - syms[i][0])


for l in open(sys.argv[1]):
    p = l.split()
    if not p or p[0] != 'round':
        continue
    rip = int(p[5], 16)
    names = [n for n in (sym(int(x, 16)) for x in p[11:]) if n]
    print('r%s cpu%s rip %s | %s' % (p[1], p[3], sym(rip) or hex(rip), ' <- '.join(names[:10])))
