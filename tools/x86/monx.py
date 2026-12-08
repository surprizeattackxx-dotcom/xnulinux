#!/usr/bin/env python3
"""monx.py CMD...: run QEMU monitor commands on vmtest/mon.sock and print their output (escape noise stripped)."""
import re
import socket
import sys
import time

s = socket.socket(socket.AF_UNIX)
s.connect('/home/deck/xnulinux-build/vmtest/mon.sock')
s.settimeout(1.0)


def cmd(c):
    s.sendall((c + '\n').encode())
    time.sleep(0.4)
    out = b''
    try:
        while True:
            d = s.recv(65536)
            if not d:
                break
            out += d
    except Exception:
        pass
    t = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', out.decode(errors='replace')).replace('\r', '')
    return '\n'.join(l for l in t.split('\n') if l.strip() and not l.startswith('(qemu)') and c not in l)


cmd('')
for c in sys.argv[1:]:
    print('>>', c)
    print(cmd(c))
