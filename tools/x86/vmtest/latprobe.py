#!/usr/bin/env python3
"""latprobe.py [N] [--addr HOST:PORT]: pointer-to-screen latency of the GUI test VM (run-shell.sh GUI=1).

Moves the VNC pointer to N spots in turn (default 20; X and Y both change each time) and times how long until the pixels
at and just below-right of the new spot (the cursor arrow's tip) differ from before the move: the whole chain VNC -> QEMU
usb-tablet -> guest evdev -> xnu.ko input_in -> l64hid -> WindowServer -> XNU framebuffer -> xnu.ko fb_vga copy -> QEMU
VGA -> VNC. An unrelated screen update over the spot does not count unless it changes those pixels. Waits up to 6 s per
move. Prints each sample and the median/p90 in ms.
"""
import os
import select
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from xnuview import RFB  # noqa: E402


def patch(r, x, y, n=6):
    with r.lock:
        return b''.join(bytes(r.fb[((y + j) * r.w + x) * 4:((y + j) * r.w + x + n) * 4]) for j in range(n))


def pump(r, until):
    """read update messages until the deadline; a whole message is read once its first byte is there"""
    r.request(True)
    while time.monotonic() < until:
        if select.select([r.s], [], [], 0.02)[0]:
            if r.read_message():
                return True
    return False


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    addr = '127.0.0.1:5905'
    if '--addr' in sys.argv:
        addr = sys.argv[sys.argv.index('--addr') + 1]
        args = [a for a in args if a != addr]
    n = int(args[0]) if args else 20
    r = RFB(addr)
    r.request(False)
    while r.read_message() is None:
        pass
    spots = [(r.w // 5, r.h // 6), (4 * r.w // 5, r.h // 4), (r.w // 6, 5 * r.h // 6), (5 * r.w // 6, 4 * r.h // 5),
             (r.w // 7, r.h // 2), (6 * r.w // 7, r.h // 3)]
    lat = []
    for i in range(n + 1):
        x, y = spots[i % len(spots)]
        pump(r, time.monotonic() + 0.3)          # settle: take in whatever is still arriving
        before = patch(r, x, y)
        r.pointer(x, y)
        t0 = time.monotonic()
        got = None
        while time.monotonic() - t0 < 6.0:
            pump(r, time.monotonic() + 0.2)
            if patch(r, x, y) != before:
                got = (time.monotonic() - t0) * 1000
                break
        if i >= 1:          # the first move wakes things up
            lat.append(got)
            print('move %2d: %s' % (i, 'no redraw in 6 s' if got is None else '%.0f ms' % got))
        time.sleep(0.5)
    ok = sorted(v for v in lat if v is not None)
    if ok:
        print('median %.0f ms, p90 %.0f ms, %d/%d redrawn' % (ok[len(ok) // 2], ok[min(len(ok) - 1, int(len(ok) * 0.9))],
                                                           len(ok), len(lat)))
    else:
        print('no redraws seen')


if __name__ == '__main__':
    main()
