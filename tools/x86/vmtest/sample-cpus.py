# gdb -q -batch -x sample-cpus.py : attach, then N times: stop, print every vCPU's RIP/RSP/GS base and a few stack words.
import gdb, time

gdb.execute('set pagination off')
gdb.execute('set confirm off')
gdb.execute('target remote 127.0.0.1:12346')
for rnd in range(4):
    for t in gdb.selected_inferior().threads():
        t.switch()
        f = gdb.selected_frame()
        rip = int(gdb.parse_and_eval('$rip')) & (2**64 - 1)
        rsp = int(gdb.parse_and_eval('$rsp')) & (2**64 - 1)
        gs = int(gdb.parse_and_eval('$gs_base')) & (2**64 - 1)
        words = []
        try:
            for i in range(24):
                words.append('%x' % (int(gdb.parse_and_eval('*(unsigned long *)%d' % (rsp + 8 * i))) & (2**64 - 1)))
        except gdb.error:
            pass
        print('round %d thread %d rip %x rsp %x gs %x stack %s' % (rnd, t.num, rip, rsp, gs, ' '.join(words)))
    gdb.execute('continue &')
    time.sleep(0.7)
    gdb.execute('interrupt')
    time.sleep(0.3)
gdb.execute('detach')
