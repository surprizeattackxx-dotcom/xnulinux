#!/usr/bin/env python3
"""xnuview.py - the hosted macOS's screen, keyboard and mouse: a small VNC (RFB 3.8, raw encoding) client for the test VM
started with run-shell.sh GUI=1 (QEMU VNC on 127.0.0.1:5905). Python stdlib + Tk only.

  xnuview.py [--addr HOST:PORT]                 a window: the screen, live; keys and mouse go to the VM
  xnuview.py shot OUT.png                       one full frame as a PNG
  xnuview.py click X Y [right]                  move the pointer to X,Y and click
  xnuview.py move X Y
  xnuview.py type TEXT                          type TEXT (US layout)
  xnuview.py key NAME...                        press NAMEs together, then release (e.g. key Super_L space; key Return)
"""
import queue
import socket
import struct
import sys
import threading
import time
import zlib


class RFB:
    def __init__(self, addr):
        host, port = addr.rsplit(':', 1)
        self.s = socket.create_connection((host, int(port)), timeout=10)
        self.s.settimeout(None)
        ver = self.recv(12)
        if not ver.startswith(b'RFB '):
            raise SystemExit('not a VNC server: %r' % ver)
        self.s.sendall(b'RFB 003.008\n')
        n = self.recv(1)[0]
        if n == 0:
            raise SystemExit('VNC server refused: ' + self.recv(struct.unpack('>I', self.recv(4))[0]).decode(errors='replace'))
        types = self.recv(n)
        if 1 not in types:
            raise SystemExit('VNC server wants a password (types %r)' % list(types))
        self.s.sendall(b'\x01')
        if struct.unpack('>I', self.recv(4))[0] != 0:
            raise SystemExit('VNC security handshake failed')
        self.s.sendall(b'\x01')                                  # ClientInit: shared
        self.w, self.h = struct.unpack('>HH', self.recv(4))
        self.recv(16)
        self.recv(struct.unpack('>I', self.recv(4))[0])          # name
        # 32 bpp, depth 24, little endian, true colour, R<<16 G<<8 B: bytes B G R X
        self.s.sendall(struct.pack('>BxxxBBBBHHHBBBxxx', 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0))
        self.s.sendall(struct.pack('>BxHii', 2, 2, 0, -223))      # SetEncodings: raw, DesktopSize
        self.fb = bytearray(self.w * self.h * 4)
        self.lock = threading.Lock()

    def recv(self, n):
        b = bytearray()
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c:
                raise EOFError('VNC connection closed')
            b += c
        return bytes(b)

    def request(self, incremental=True):
        self.s.sendall(struct.pack('>BBHHHH', 3, 1 if incremental else 0, 0, 0, self.w, self.h))

    def read_message(self):
        """-> list of updated rects (x, y, w, h), or None for a non-update message"""
        t = self.recv(1)[0]
        if t == 0:
            n = struct.unpack('>xH', self.recv(3))[0]
            rects = []
            for _ in range(n):
                x, y, w, h, enc = struct.unpack('>HHHHi', self.recv(12))
                if enc == 0:
                    data = self.recv(w * h * 4)
                    with self.lock:
                        for row in range(h):
                            o = ((y + row) * self.w + x) * 4
                            self.fb[o:o + w * 4] = data[row * w * 4:(row + 1) * w * 4]
                    rects.append((x, y, w, h))
                elif enc == -223:
                    with self.lock:
                        self.w, self.h = w, h
                        self.fb = bytearray(w * h * 4)
                    rects.append((0, 0, w, h))
                else:
                    raise SystemExit('unexpected encoding %d' % enc)
            return rects
        if t == 1:
            _, n = struct.unpack('>xHH', self.recv(5))
            self.recv(n * 6)
        elif t == 2:
            pass
        elif t == 3:
            self.recv(3)
            self.recv(struct.unpack('>I', self.recv(4))[0])
        else:
            raise SystemExit('unexpected VNC message %d' % t)
        return None

    def pointer(self, x, y, buttons=0):
        self.s.sendall(struct.pack('>BBHH', 5, buttons, max(0, x), max(0, y)))

    def key(self, keysym, down):
        self.s.sendall(struct.pack('>BBxxI', 4, 1 if down else 0, keysym))

    def rgb(self, x, y, w, h):
        with self.lock:
            out = bytearray(w * h * 3)
            for row in range(h):
                o = ((y + row) * self.w + x) * 4
                line = self.fb[o:o + w * 4]
                r = row * w * 3
                out[r:r + w * 3:3] = line[2::4]
                out[r + 1:r + w * 3:3] = line[1::4]
                out[r + 2:r + w * 3:3] = line[0::4]
        return bytes(out)


KEYSYM = {'Return': 0xff0d, 'Enter': 0xff0d, 'Escape': 0xff1b, 'Tab': 0xff09, 'BackSpace': 0xff08, 'Delete': 0xffff,
          'Up': 0xff52, 'Down': 0xff54, 'Left': 0xff51, 'Right': 0xff53, 'Home': 0xff50, 'End': 0xff57,
          'Shift_L': 0xffe1, 'Control_L': 0xffe3, 'Alt_L': 0xffe9, 'Super_L': 0xffeb, 'Meta_L': 0xffe7,
          'cmd': 0xffeb, 'command': 0xffeb, 'shift': 0xffe1, 'ctrl': 0xffe3, 'alt': 0xffe9, 'option': 0xffe9,
          'space': 0x20, 'return': 0xff0d, 'esc': 0xff1b, 'tab': 0xff09}
for i in range(1, 13):
    KEYSYM['F%d' % i] = 0xffbe + i - 1


def png(path, w, h, rgb):
    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    raw = b''.join(b'\0' + rgb[y * w * 3:(y + 1) * w * 3] for y in range(h))
    open(path, 'wb').write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) +
                           chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b''))


def tap(r, keysyms, hold=0.05):
    for k in keysyms:
        r.key(k, True)
        time.sleep(0.02)
    time.sleep(hold)
    for k in reversed(keysyms):
        r.key(k, False)
        time.sleep(0.02)


def type_text(r, text):
    for ch in text:
        if ch == '\n':
            tap(r, [0xff0d])
        elif ch.isupper() or ch in '~!@#$%^&*()_+{}|:"<>?':
            tap(r, [0xffe1, ord(ch)])
        else:
            tap(r, [ord(ch)])
        time.sleep(0.03)


def cli(addr, args):
    r = RFB(addr)
    cmd = args[0]
    if cmd == 'shot':
        r.request(False)
        while r.read_message() is None:
            pass
        png(args[1], r.w, r.h, r.rgb(0, 0, r.w, r.h))
        print('%s: %dx%d' % (args[1], r.w, r.h))
    elif cmd in ('click', 'move'):
        x, y = int(args[1]), int(args[2])
        r.pointer(x, y)
        time.sleep(0.1)
        if cmd == 'click':
            b = 4 if len(args) > 3 and args[3] == 'right' else 1
            r.pointer(x, y, b)
            time.sleep(0.08)
            r.pointer(x, y, 0)
    elif cmd == 'type':
        type_text(r, ' '.join(args[1:]))
    elif cmd == 'key':
        tap(r, [KEYSYM.get(a, ord(a[0]) if len(a) == 1 else 0) for a in args[1:]])
    else:
        sys.exit(__doc__)
    time.sleep(0.2)


def gui(addr):
    import tkinter as tk
    r = RFB(addr)
    root = tk.Tk()
    root.title('xnulinux - macOS (hosted XNU)')
    img = tk.PhotoImage(width=r.w, height=r.h)
    label = tk.Label(root, image=img, bd=0, highlightthickness=0, cursor='none')
    label.pack()
    q = queue.Queue()

    def net():
        r.request(False)
        try:
            while True:
                rects = r.read_message()
                if rects is not None:
                    q.put(rects)
                    r.request(True)
        except (EOFError, OSError) as e:
            q.put(e)

    threading.Thread(target=net, daemon=True).start()

    def pump():
        dirty = []
        try:
            while True:
                item = q.get_nowait()
                if isinstance(item, Exception):
                    root.title('xnulinux - disconnected (%s)' % item)
                    return
                dirty += item
        except queue.Empty:
            pass
        if dirty:
            if any(w == r.w and h == r.h for _, _, w, h in dirty) or len(dirty) > 64:
                dirty = [(0, 0, r.w, r.h)]
                if img.width() != r.w or img.height() != r.h:
                    img.configure(width=r.w, height=r.h)
            for x, y, w, h in dirty:
                if w and h:
                    tmp = tk.PhotoImage(data=b'P6 %d %d 255 ' % (w, h) + r.rgb(x, y, w, h), format='PPM')
                    img.tk.call(img, 'copy', tmp, '-to', x, y)
        root.after(15, pump)

    state = {'b': 0, 'x': 0, 'y': 0}
    bit = {1: 1, 2: 2, 3: 4}

    def motion(e):
        state['x'], state['y'] = e.x, e.y
        r.pointer(e.x, e.y, state['b'])

    def press(e):
        state['b'] |= bit.get(e.num, 0)
        motion(e)

    def release(e):
        state['b'] &= ~bit.get(e.num, 0)
        motion(e)

    def wheel(e, up=None):
        if up is None:
            up = e.delta > 0
        m = 8 if up else 16
        r.pointer(state['x'], state['y'], state['b'] | m)
        r.pointer(state['x'], state['y'], state['b'])

    def keydown(e):
        if e.keysym_num:
            r.key(e.keysym_num, True)

    def keyup(e):
        if e.keysym_num:
            r.key(e.keysym_num, False)

    label.bind('<Motion>', motion)
    label.bind('<ButtonPress>', lambda e: press(e) if e.num in (1, 2, 3) else wheel(e, e.num == 4))
    label.bind('<ButtonRelease>', lambda e: release(e) if e.num in (1, 2, 3) else None)
    label.bind('<MouseWheel>', wheel)
    root.bind('<KeyPress>', keydown)
    root.bind('<KeyRelease>', keyup)
    label.focus_set()
    root.after(15, pump)
    root.mainloop()


def main():
    a = sys.argv[1:]
    addr = '127.0.0.1:5905'
    if a[:1] == ['--addr']:
        addr, a = a[1], a[2:]
    if a and a[0] in ('-h', '--help'):
        print(__doc__)
    elif a:
        cli(addr, a)
    else:
        gui(addr)


if __name__ == '__main__':
    main()
