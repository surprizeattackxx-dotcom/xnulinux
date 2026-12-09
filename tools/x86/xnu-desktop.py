#!/usr/bin/env python3
"""xnu-desktop.py: the hosted macOS screen in a window on the Linux desktop, with keyboard and mouse.

Host run (no VM): xnu.ko copies XNU's framebuffer to a RAM file every fb_dump_ms (`fb_dump=/dev/shm/xnu-fb.raw`, raw BGRA,
fb_width x fb_height) and reads input from `input_in=/dev/shm/xnu-input` (8-byte records {u16 type, u16 code, s32 value},
Linux evdev codes; l64hid in macOS turns them into HID keyboard/tablet events). This window shows the first file and
appends the window's own key/pointer events to the second, so only what you type into this window reaches macOS.

Usage: xnu-desktop.py [--fb /dev/shm/xnu-fb.raw] [--input /dev/shm/xnu-input] [--size 1280x800] [--fps 30]
       xnu-desktop.py --shot OUT.png   (one frame to a PNG and exit)
Stdlib only (tkinter). Keys use the X11 keycode (= evdev code + 8 under X11 and XWayland).
"""
import argparse, os, struct, sys, time, zlib

EV_SYN, EV_KEY, EV_REL, EV_ABS = 0, 1, 2, 3
BTN = {1: 0x110, 3: 0x111, 2: 0x112}        # Tk button -> BTN_LEFT / BTN_RIGHT / BTN_MIDDLE
ABS_X, ABS_Y, REL_WHEEL = 0, 1, 8


def bgra_to_rgb(buf):
    rgb = bytearray(len(buf) // 4 * 3)
    rgb[0::3] = buf[2::4]
    rgb[1::3] = buf[1::4]
    rgb[2::3] = buf[0::4]
    return rgb


def png(path, w, h, rgb):
    def chunk(t, d):
        c = struct.pack('>I', len(d)) + t + d
        return c + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    raw = b''.join(b'\0' + bytes(rgb[y * w * 3:(y + 1) * w * 3]) for y in range(h))
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) +
                chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b''))


class Input:
    def __init__(self, path):
        self.f = open(path, 'ab', buffering=0) if path else None

    def send(self, *events):
        if not self.f:
            return
        data = b''.join(struct.pack('<HHi', t, c, v) for t, c, v in events) + struct.pack('<HHi', EV_SYN, 0, 0)
        self.f.write(data)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fb', default='/dev/shm/xnu-fb.raw')
    ap.add_argument('--input', default='/dev/shm/xnu-input')
    ap.add_argument('--size', default='1280x800')
    ap.add_argument('--fps', type=int, default=30)
    ap.add_argument('--shot')
    a = ap.parse_args()
    w, h = (int(v) for v in a.size.split('x'))
    frame = w * h * 4

    def read_frame():
        try:
            with open(a.fb, 'rb') as f:
                b = f.read(frame)
        except OSError:
            return None
        return b if len(b) == frame else None

    if a.shot:
        b = read_frame()
        if b is None:
            sys.exit('no frame in %s' % a.fb)
        png(a.shot, w, h, bgra_to_rgb(b))
        print('wrote', a.shot)
        return

    import tkinter as tk
    inp = Input(a.input if os.path.exists(a.input) else None)
    root = tk.Tk()
    root.title('macOS (xnulinux)')
    root.resizable(False, False)
    img = tk.PhotoImage(width=w, height=h)
    lab = tk.Label(root, image=img, borderwidth=0, highlightthickness=0, cursor='none')
    lab.pack()
    status = tk.Label(root, text='waiting for frames in %s' % a.fb, anchor='w')
    status.pack(fill='x')
    BAND = 16
    prev = [None]
    stat = {'frames': 0, 't': time.time()}

    def pump():
        b = read_frame()
        if b is not None:
            old = prev[0]
            stride = w * 4
            y = 0
            while y < h:
                n = min(BAND, h - y)
                s, e = y * stride, (y + n) * stride
                if old is None or b[s:e] != old[s:e]:
                    rows = bgra_to_rgb(b[s:e])
                    tmp = tk.PhotoImage(data=b'P6 %d %d 255 ' % (w, n) + bytes(rows), format='PPM')
                    img.tk.call(img, 'copy', tmp, '-to', 0, y)
                y += n
            prev[0] = b
            stat['frames'] += 1
            now = time.time()
            if now - stat['t'] >= 2:
                status.config(text='%s  %.0f frames/s  input %s' % (a.fb, stat['frames'] / (now - stat['t']),
                                                                    a.input if inp.f else 'off (no file)'))
                stat['frames'], stat['t'] = 0, now
        root.after(max(1, 1000 // a.fps), pump)

    def absxy(e):
        x = min(max(e.x, 0), w - 1) * 32767 // (w - 1)
        y = min(max(e.y, 0), h - 1) * 32767 // (h - 1)
        return [(EV_ABS, ABS_X, x), (EV_ABS, ABS_Y, y)]

    lab.bind('<Motion>', lambda e: inp.send(*absxy(e)))
    for n in (1, 2, 3):
        lab.bind('<ButtonPress-%d>' % n, lambda e, n=n: (lab.focus_set(), inp.send(*absxy(e), (EV_KEY, BTN[n], 1))))
        lab.bind('<ButtonRelease-%d>' % n, lambda e, n=n: inp.send(*absxy(e), (EV_KEY, BTN[n], 0)))
    lab.bind('<Button-4>', lambda e: inp.send((EV_REL, REL_WHEEL, 1)))
    lab.bind('<Button-5>', lambda e: inp.send((EV_REL, REL_WHEEL, -1)))
    lab.bind('<MouseWheel>', lambda e: inp.send((EV_REL, REL_WHEEL, 1 if e.delta > 0 else -1)))
    down = set()

    def key(e, v):
        code = e.keycode - 8
        if 0 < code < 0x100:
            if v:
                down.add(code)
            else:
                down.discard(code)
            inp.send((EV_KEY, code, v))
        return 'break'

    root.bind('<KeyPress>', lambda e: key(e, 1))
    root.bind('<KeyRelease>', lambda e: key(e, 0))

    def release_all(_e=None):           # focus lost: no stuck keys in macOS
        for code in list(down):
            inp.send((EV_KEY, code, 0))
        down.clear()
    root.bind('<FocusOut>', release_all)
    lab.focus_set()
    pump()
    root.mainloop()


if __name__ == '__main__':
    main()
