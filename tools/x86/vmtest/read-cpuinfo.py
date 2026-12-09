# gdb -q -batch -x read-cpuinfo.py : XNU's machine_info CPU counts and the commpage CPU bytes (slide 0x10000000).
import gdb

SLIDE = 0x10000000
sy = {}
for l in open('/tmp/ksyms-all.txt'):
    p = l.split()
    if len(p) == 3:
        sy[p[2]] = int(p[0], 16) + SLIDE


def u32(a):
    return int(gdb.parse_and_eval('*(unsigned int *)%d' % a)) & 0xffffffff


def u8(a):
    return int(gdb.parse_and_eval('*(unsigned char *)%d' % a)) & 0xff


gdb.execute('set pagination off')
gdb.execute('target remote 127.0.0.1:12346')
for t in gdb.selected_inferior().threads():   # a vCPU running XNU (its page tables map XNU)
    t.switch()
    if (int(gdb.parse_and_eval('$gs_base')) & (2**64 - 1)) >> 40 == 0xffffff:
        break
mi = sy['_machine_info']
# struct machine_info: integer_t major_version, minor_version, max_cpus, avail_cpus; uint32 memory_size; uint64 max_mem
# (aligned at 24); uint32 physical_cpu, physical_cpu_max, logical_cpu, logical_cpu_max
print('machine_info max_cpus %d avail_cpus %d physical %d/%d logical %d/%d' % (
    u32(mi + 8), u32(mi + 12), u32(mi + 32), u32(mi + 36), u32(mi + 40), u32(mi + 44)))
for n in ('_real_ncpus', '_max_ncpus', '_processor_avail_count'):
    if n in sy:
        print(n, u32(sy[n]))
for n in ('_commPagePtr64', '_commPagePtr32'):
    if n in sy:
        cp = int(gdb.parse_and_eval('*(unsigned long *)%d' % sy[n])) & (2**64 - 1)
        # _COMM_PAGE_NCPUS 0x022, _COMM_PAGE_PHYSICAL_CPUS 0x035, _COMM_PAGE_LOGICAL_CPUS 0x036, ACTIVE_CPUS 0x034
        try:
            print(n, hex(cp), 'NCPUS', u8(cp + 0x22), 'ACTIVE', u8(cp + 0x34), 'PHYS', u8(cp + 0x35), 'LOGICAL', u8(cp + 0x36))
        except gdb.error as e:
            print(n, hex(cp), e)
gdb.execute('detach')
