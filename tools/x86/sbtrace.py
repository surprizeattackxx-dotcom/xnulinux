# gdb -batch -x sbtrace.py : trace calls made by a function (slid address HOOK) until it returns; step into calls whose
# target is inside [LO, HI) (the kext), step over everything else and log its return value. Stops after the first traced
# invocation that returns WANT (or MAXHITS invocations).
import gdb

SLIDE = 0x10000000
HOOK = 0xffffff8003030f55 + SLIDE        # Sandbox hook_vnode_check_open
LO, HI = 0xffffff8002f23000 + SLIDE, 0xffffff8003120000 + SLIDE
WANT = 5
MAXHITS = 40
MAXSTEPS = 400000

out = open('/home/deck/xnulinux-build/vmtest/sbtrace.out', 'w')


def reg(r):
    return int(gdb.parse_and_eval('$' + r)) & 0xffffffffffffffff


gdb.execute('set pagination off')
gdb.execute('set confirm off')
gdb.execute('target remote 127.0.0.1:12345')
gdb.execute('hbreak *%#x' % HOOK)
hits = 0
while hits < MAXHITS:
    gdb.execute('continue')
    hits += 1
    rsp0 = reg('rsp')
    log = ['hit %d rsp %#x rdi %#x rsi %#x rcx %#x' % (hits, rsp0, reg('rdi'), reg('rsi'), reg('rcx'))]
    stack = []
    steps = 0
    while steps < MAXSTEPS:
        pc = reg('rip')
        ins = gdb.selected_inferior().read_memory(pc, 16).tobytes()
        insn = gdb.execute('x/i %#x' % pc, to_string=True).split(':', 1)[-1].strip()
        if insn.startswith('call'):
            gdb.execute('stepi', to_string=True)
            tgt = reg('rip')
            if LO <= tgt < HI:
                stack.append((tgt, reg('rsp')))
                log.append('  ' * len(stack) + 'call %#x' % (tgt - SLIDE))
            else:
                gdb.execute('finish', to_string=True) if False else None
                # step over: run to the return address
                ret = int.from_bytes(gdb.selected_inferior().read_memory(reg('rsp'), 8).tobytes(), 'little')
                gdb.execute('tbreak *%#x' % ret, to_string=True)
                gdb.execute('continue', to_string=True)
                log.append('  ' * (len(stack) + 1) + 'ext %#x -> %#x' % (tgt - SLIDE, reg('rax')))
        else:
            gdb.execute('stepi', to_string=True)
        steps += 1
        rsp = reg('rsp')
        while stack and rsp > stack[-1][1]:
            t, _ = stack.pop()
            log.append('  ' * (len(stack) + 1) + 'ret %#x -> %#x' % (t - SLIDE, reg('rax')))
        if rsp > rsp0:
            log.append('hook returned %#x after %d steps' % (reg('rax'), steps))
            break
    rv = reg('rax') & 0xffffffff
    out.write('\n'.join(log[:1] + log[-1:]) + '\n')
    out.flush()
    if rv == WANT:
        out.write('\n'.join(log) + '\n')
        out.flush()
        break
gdb.execute('kill')
