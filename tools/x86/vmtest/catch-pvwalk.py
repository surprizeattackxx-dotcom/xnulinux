# gdb -q -batch -x catch-pvwalk.py : break at XNU's panic; if it is the pv-not-on-hash panic, walk both kernel VAs
# (the PTE's VA and the PV head's VA, read from the panic arguments) through the live page tables with physical reads
# (QEMU monitor xp) and print PML4E/PDPTE/PDE/PTE for each.
import gdb, re

SLIDE = 0x10000000
sy = {}
for l in open('/tmp/ksyms-all.txt'):
    p = l.split()
    if len(p) == 3:
        sy[p[2]] = int(p[0], 16)


def xp(pa):
    out = gdb.execute('monitor xp /1gx 0x%x' % pa, to_string=True)
    m = re.search(r':\s*0x([0-9a-f]+)', out)
    return int(m.group(1), 16) if m else None


def walk(cr3, va):
    res = []
    table = cr3 & 0x000ffffffffff000
    for lvl, shift in (('PML4E', 39), ('PDPTE', 30), ('PDE', 21), ('PTE', 12)):
        idx = (va >> shift) & 0x1ff
        e = xp(table + idx * 8)
        res.append('%s[%d]@%x=%s' % (lvl, idx, table + idx * 8, hex(e) if e is not None else '?'))
        if e is None or not (e & 1) and lvl != 'PTE':
            break
        if lvl == 'PDE' and e & 0x80:
            res.append('(2M page)')
            break
        table = e & 0x000ffffffffff000
    return ' '.join(res)


def q(a):
    return int(gdb.parse_and_eval('*(unsigned long *)%d' % a)) & (2**64 - 1)


gdb.execute('set pagination off')
gdb.execute('set confirm off')
gdb.execute('target remote 127.0.0.1:12346')
gdb.execute('hbreak *%d' % (sy['_panic'] + SLIDE))
gdb.execute('continue')
fmt = int(gdb.parse_and_eval('$rdi')) & (2**64 - 1)
s = gdb.execute('x/s %d' % fmt, to_string=True)
print('panic fmt:', s.strip()[:160])
cr3 = int(gdb.parse_and_eval('$cr3')) & (2**64 - 1)
regs = {r: int(gdb.parse_and_eval('$' + r)) & (2**64 - 1) for r in ('rsi', 'rdx', 'rcx', 'r8', 'r9')}
print('cr3 %x args %s' % (cr3, ' '.join('%s=%x' % kv for kv in regs.items())))
rsp = int(gdb.parse_and_eval('$rsp')) & (2**64 - 1)
stack = [q(rsp + 8 * i) for i in range(1, 12)]
print('stack args', ' '.join('%x' % v for v in stack))
cands = set()
for v in list(regs.values()) + stack:
    if 0xffffff7f00000000 <= v < 0xffffff8000000000 and (v & 0xfff) == 0:
        cands.add(v)
for va in sorted(cands):
    print('VA %x: %s' % (va, walk(cr3, va)))
kc = sy.get('_kernel_pmap')
gdb.execute('detach')
