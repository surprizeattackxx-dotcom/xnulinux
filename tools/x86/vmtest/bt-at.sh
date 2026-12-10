#!/bin/bash
# bt-at.sh SYMBOL [HITS]: hardware breakpoint on an XNU kernel function (QEMU gdb stub on 127.0.0.1:12346, slide from
# serial.log), print a frame-pointer backtrace (symbolized with /tmp/ksyms.txt) plus rdi/rsi/rdx/rcx at each hit.
cd "$(dirname "$0")"
SYM=$1; HITS=${2:-6}
slide=$(tr -d '\r' < serial.log | grep -a -o 'image slide 0x[0-9a-f]*' | head -1 | awk '{print $3}')
[ -z "$slide" ] && slide=$(tr -d '\r' < serial.log | grep -a -o 'slide 0x[0-9a-f]*' | head -1 | awk '{print $2}')
addr=$(awk -v s="_$SYM" '$3 == s {print $1; exit}' /tmp/ksyms.txt)
[ -z "$addr" ] && { echo "no symbol $SYM"; exit 1; }
python3 -I - "$addr" "${slide:-0x10000000}" "$HITS" <<'E'
import bisect, subprocess, sys
addr, slide, hits = int(sys.argv[1], 16), int(sys.argv[2], 16), int(sys.argv[3])
bp = addr + slide
script = f'''
set pagination off
set confirm off
maint set target-async off
target remote 127.0.0.1:12346
hbreak *{bp:#x}
python
import gdb
n = 0
while n < {hits}:
    gdb.execute("continue")
    n += 1
    r = lambda x: int(gdb.parse_and_eval(x)) & (2**64-1)
    fr = [r("$pc")]
    rbp = r("$rbp")
    ret = int(gdb.parse_and_eval("*(unsigned long *)%d" % r("$rsp"))) & (2**64-1)
    fr.append(ret)
    for i in range(14):
        try:
            nxt = int(gdb.parse_and_eval("*(unsigned long *)%d" % rbp)) & (2**64-1)
            ra = int(gdb.parse_and_eval("*(unsigned long *)%d" % (rbp + 8))) & (2**64-1)
        except gdb.error:
            break
        fr.append(ra)
        if nxt <= rbp: break
        rbp = nxt
    print("HIT %d args %x %x %x %x frames %s" % (n, r("$rdi"), r("$rsi"), r("$rdx"), r("$rcx"), " ".join("%x" % f for f in fr)))
end
delete
detach
'''
open('/tmp/bt-at.gdb', 'w').write(script)
out = subprocess.run(['timeout', '120', 'gdb', '-q', '-batch', '-x', '/tmp/bt-at.gdb'], capture_output=True, text=True)
if 'HIT' not in out.stdout: print(out.stdout[-1500:], out.stderr[-1500:])
out = out.stdout
syms = []
for l in open('/tmp/ksyms.txt'):
    p = l.split()
    if len(p) == 3 and p[1] in 'tT':
        syms.append((int(p[0], 16), p[2]))
syms.sort()
def s(a):
    a -= slide
    i = bisect.bisect(syms, (a, '~')) - 1
    return '%s+%#x' % (syms[i][1], a - syms[i][0]) if i >= 0 and 0 <= a - syms[i][0] < 0x40000 else '%x' % (a + slide)
for l in out.splitlines():
    if not l.startswith('HIT'):
        continue
    head, fr = l.split(' frames ')
    print(head)
    for f in fr.split():
        print('   ', s(int(f, 16)))
E
