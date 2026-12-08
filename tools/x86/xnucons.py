#!/usr/bin/env python3
"""xnucons.py - talk to the hosted XNU's /dev/console in the QEMU test VM.

The VM's ttyS0 is a QEMU socket chardev (vmtest/ser.sock, also logged to vmtest/serial.log). The guest init forwards
bytes from it into xnu.ko's console_in file, which XNU's serial keyboard thread reads as console input; XNU's console
output comes back as "fki: darwin console: ..." kernel log lines on the same port.

The socket must be READ continuously: QEMU's 16550 drops output bytes (in serial.log too) when a connected client
stops draining it.

  xnucons.py run [--timeout S] CMD...   wait for the shell prompt, type each command, print its output
  xnucons.py live [--all]               interactive: type lines at the "xnu:...# " prompt; Ctrl-C interrupts the
                                        running command, Ctrl-D quits (the VM keeps running). --all also shows the
                                        kernel's own log lines.
"""
import os
import re
import select
import signal
import socket
import sys
import threading
import time

VM = os.environ.get('VMTEST', '/home/deck/xnulinux-build/vmtest')
SOCK = os.path.join(VM, 'ser.sock')
CONSOLE = re.compile(r'darwin console: ?(.*?)[\s\r]*$')
PROMPT = re.compile(r'^\S*# ?$')


def connect(timeout=60):
    t0 = time.time()
    while True:
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(SOCK)
            return s
        except OSError:
            if time.time() - t0 > timeout:
                raise
            time.sleep(0.5)


class Reader(threading.Thread):
    """Drain the socket; split into lines; keep console lines (and optionally kernel lines) in a queue."""

    def __init__(self, sock, keep_all=False):
        super().__init__(daemon=True)
        self.sock, self.keep_all = sock, keep_all
        self.lines, self.cv, self.closed = [], threading.Condition(), False

    def run(self):
        part = b''
        while True:
            try:
                data = self.sock.recv(65536)
            except OSError:
                data = b''
            if not data:
                with self.cv:
                    self.closed = True
                    self.cv.notify_all()
                return
            *full, part = (part + data).split(b'\n')
            with self.cv:
                for raw in full:
                    text = raw.decode('utf-8', 'replace').rstrip('\r')
                    m = CONSOLE.search(text)
                    if m:
                        self.lines.append(('console', m.group(1)))
                    elif self.keep_all and text.strip():
                        self.lines.append(('kernel', text))
                self.cv.notify_all()

    def take(self, timeout):
        with self.cv:
            if not self.lines and not self.closed:
                self.cv.wait(timeout)
            out, self.lines = self.lines, []
            return out


def wait_prompt(rd, sock, timeout, poke=False):
    """Collect console lines until a prompt line; with poke, send a bare CR every 5 s to make the shell re-prompt."""
    t0 = last = time.time()
    seen = []
    while time.time() - t0 < timeout:
        for kind, ln in rd.take(0.5):
            if kind == 'console' and PROMPT.match(ln):
                return seen
            seen.append(ln)
        if rd.closed:
            raise ConnectionError('VM console closed')
        if poke and time.time() - last > 5:
            sock.sendall(b'\r')
            last = time.time()
    raise TimeoutError('no shell prompt within %ds' % timeout)


def sync(rd, s, timeout):
    """Get in step with the shell: type `echo __xnucons_sync_K__` (K counting up, every 5 s while the shell is not up
    yet) until the output of the LAST one sent comes back, then take the prompt after it. Lines typed before the shell
    was ready are replayed by the tty, so only the last marker proves nothing is still queued."""
    t0, k, last = time.time(), 0, 0.0
    want = None
    while time.time() - t0 < timeout:
        if want is None and time.time() - last > 5:
            k += 1
            s.sendall(b'echo __xnucons_sync_%d__\r' % k)
            last = time.time()
        for kind, ln in rd.take(0.3):
            if kind != 'console':
                continue
            if ln.strip() == '__xnucons_sync_%d__' % k:
                want = k
            elif want is not None and PROMPT.match(ln):
                return
        if rd.closed:
            raise ConnectionError('VM console closed')
    raise TimeoutError('no shell within %ds' % timeout)


def run(cmds, timeout):
    s = connect()
    rd = Reader(s)
    rd.start()
    sync(rd, s, timeout)
    for c in cmds:
        print('xnu# ' + c, flush=True)
        s.sendall(c.encode() + b'\r')
        out = wait_prompt(rd, s, timeout)
        if out and out[0].strip() == c.strip():
            out = out[1:]		# the tty's echo of the command line
        for ln in out:
            print(ln, flush=True)
    s.close()


def live(keep_all):
    s = connect()
    rd = Reader(s, keep_all)
    rd.start()
    sent = []
    signal.signal(signal.SIGINT, lambda *a: s.sendall(b'\x03'))
    print('[xnucons] connected to %s; Ctrl-C interrupts the guest command, Ctrl-D quits]' % SOCK, flush=True)
    s.sendall(b'\r')
    while True:
        for kind, ln in rd.take(0.05):
            if kind == 'console' and sent and ln.strip() == sent[0].strip():
                sent.pop(0)		# the tty's echo of what we typed
                continue
            if kind == 'console' and PROMPT.match(ln):
                sys.stdout.write(ln.rstrip() + ' ')
            else:
                sys.stdout.write(ln + '\n')
            sys.stdout.flush()
        if rd.closed:
            print('\n[xnucons] VM console closed')
            return
        try:
            r, _, _ = select.select([sys.stdin], [], [], 0.05)
        except InterruptedError:
            continue
        if r:
            line = sys.stdin.readline()
            if not line:
                print('\n[xnucons] bye (the VM keeps running)')
                return
            line = line.rstrip('\n')
            sent.append(line)
            del sent[:-8]
            s.sendall(line.encode() + b'\r')


def main(argv):
    if len(argv) < 2 or argv[1] not in ('run', 'live'):
        print(__doc__)
        return 2
    if argv[1] == 'run':
        args = argv[2:]
        timeout = 120
        if args[:1] == ['--timeout']:
            timeout = int(args[1])
            args = args[2:]
        run(args, timeout)
    else:
        live('--all' in argv)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
