#!/bin/bash
# Wait for "XNU panic" (or N seconds) in serial.log, then take ROUNDS separate gdb snapshots of every vCPU (QEMU gdb stub
# at 127.0.0.1:12346: start the VM with QGDB="-gdb tcp:127.0.0.1:12346"), symbolized with /tmp/ksyms.txt at the slide the
# panic report prints. Output: soak-logs/<tag>.cpus (raw) and the symbolized XNU frames on stdout.
cd "$(dirname "$0")"
TAG=${1:-stall}; MAXWAIT=${MAXWAIT:-600}; ROUNDS=${ROUNDS:-6}
for ((t = 0; t < MAXWAIT; t += 2)); do
	tr -d '\r' < serial.log | grep -a -q 'XNU panic' && break
	sleep 2
done
: > "soak-logs/$TAG.cpus"
for ((r = 0; r < ROUNDS; r++)); do
	timeout 30 gdb -q -batch -ex 'set pagination off' -ex 'target remote 127.0.0.1:12346' \
		-ex 'python
import gdb
for t in gdb.selected_inferior().threads():
    t.switch()
    rip = int(gdb.parse_and_eval("$rip")) & (2**64-1); rsp = int(gdb.parse_and_eval("$rsp")) & (2**64-1)
    w = []
    try:
        for i in range(48): w.append("%x" % (int(gdb.parse_and_eval("*(unsigned long *)%d" % (rsp + 8*i))) & (2**64-1)))
    except gdb.error: pass
    print("round %d thread %d rip %x rsp %x stack %s" % ('"$r"', t.num, rip, rsp, " ".join(w)))
' -ex detach 2>/dev/null | grep '^round' >> "soak-logs/$TAG.cpus"
	sleep 0.5
done
slide=$(tr -d '\r' < serial.log | grep -a -o 'image slide 0x[0-9a-f]*' | head -1 | awk '{print $3}')
python3 -I - "soak-logs/$TAG.cpus" "${slide:-0x10000000}" <<'E'
import bisect, re, sys
slide = int(sys.argv[2], 16)
syms = []
for l in open('/tmp/ksyms.txt'):
    p = l.split()
    if len(p) == 3 and p[1] in 'tT':
        syms.append((int(p[0], 16), p[2]))
syms.sort()
def s(a):
    a -= slide
    i = bisect.bisect(syms, (a, '~')) - 1
    return '%s+%#x' % (syms[i][1], a - syms[i][0]) if i >= 0 and a - syms[i][0] < 0x40000 else None
for l in open(sys.argv[1]):
    m = re.search(r'round (\d+) thread (\d+) rip (\w+) rsp \w+ stack ?(.*)', l)
    rip = int(m.group(3), 16)
    if rip < 0xffffff8000000000:
        print('r%s cpu%s %s' % (m.group(1), m.group(2), 'linux' if rip >= 0xffff800000000000 else 'user %x' % rip))
        continue
    fr = [s(rip)] + [s(int(w, 16)) for w in m.group(4).split() if w.startswith('ffffff80')]
    print('r%s cpu%s %s' % (m.group(1), m.group(2), ' <- '.join(f for f in fr if f)[:700]))
E
