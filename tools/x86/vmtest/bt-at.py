# gdb -q -batch -x bt-at.py  with env BT_ADDR (absolute, slid) and BT_HITS: hardware breakpoint, print a frame-pointer
# backtrace and the first four argument registers at each hit (bt-at.sh symbolizes it).
import gdb, os

gdb.execute('set pagination off')
gdb.execute('set confirm off')
gdb.execute('maint set target-async off')
gdb.execute('target remote 127.0.0.1:12346')
gdb.execute('hbreak *%s' % os.environ['BT_ADDR'])
match = int(os.environ.get('BT_MATCH_RSI', '0'), 16)


def r(x):
    return int(gdb.parse_and_eval(x)) & (2**64 - 1)


def rd(a):
    return int(gdb.parse_and_eval('*(unsigned long *)%d' % a)) & (2**64 - 1)


n = 0
tries = 0
while n < int(os.environ.get('BT_HITS', '4')) and tries < 2000:
    gdb.execute('continue', to_string=True)
    tries += 1
    fr = [r('$pc'), rd(r('$rsp'))]
    rbp = r('$rbp')
    for i in range(16):
        try:
            nxt, ra = rd(rbp), rd(rbp + 8)
        except gdb.error:
            break
        fr.append(ra)
        if nxt <= rbp:
            break
        rbp = nxt
    n += 1
    print('HIT %d args %x %x %x %x frames %s' % (n, r('$rdi'), r('$rsi'), r('$rdx'), r('$rcx'), ' '.join('%x' % f for f in fr)))
gdb.execute('delete')
gdb.execute('detach')
