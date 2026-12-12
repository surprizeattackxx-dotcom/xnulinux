#!/usr/bin/env python3
"""dragprobe.py X Y [N] [--addr HOST:PORT]: how fast the GUI VM moves a window being dragged (compositing speed).

Presses the left button on a window's title bar at X,Y and drags it N times (default 6) 120 px right then back, in 12 px
steps every 16 ms (a fast hand drag), then releases. For each drag it times how long until the screen stops changing
(no framebuffer update for 400 ms) after the last step: the backlog WindowServer still has to composite. The hardware
cursor does not count: it is drawn by the host over the picture, and only changes small areas; a window move changes a
big one, so the settle test ignores updates smaller than 64x64 px. Prints each drag and the median settle time.
"""
import os
import select
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from xnuview import RFB  # noqa: E402

BIG = 64 * 64


def pump_big(r, until):
    """read updates until the deadline; True if any rectangle at least BIG pixels arrived"""
    big = False
    r.request(True)
    while time.monotonic() < until:
        if select.select([r.s], [], [], 0.01)[0]:
            rects = r.read_message()
            if rects:
                if any(w * h >= BIG for (_x, _y, w, h) in rects):
                    big = True
                r.request(True)
    return big


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    addr = '127.0.0.1:5905'
    if '--addr' in sys.argv:
        addr = sys.argv[sys.argv.index('--addr') + 1]
        args = [a for a in args if a != addr]
    x0, y0 = int(args[0]), int(args[1])
    n = int(args[2]) if len(args) > 2 else 6
    r = RFB(addr)
    r.request(False)
    while r.read_message() is None:
        pass
    settle = []
    x = x0
    r.pointer(x, y0)
    pump_big(r, time.monotonic() + 1.0)
    r.pointer(x, y0, 1)
    pump_big(r, time.monotonic() + 0.3)
    for i in range(n):
        step = 12 if i % 2 == 0 else -12
        for _ in range(10):
            x += step
            r.pointer(x, y0, 1)
            pump_big(r, time.monotonic() + 0.016)
        t0 = time.monotonic()
        last = t0
        while time.monotonic() - last < 0.4 and time.monotonic() - t0 < 15:
            if pump_big(r, time.monotonic() + 0.05):
                last = time.monotonic()
        s = (last - t0) * 1000
        settle.append(s)
        print('drag %d: settled %.0f ms after the last step' % (i, s))
    r.pointer(x, y0, 0)
    settle.sort()
    print('median settle %.0f ms, max %.0f ms' % (settle[len(settle) // 2], settle[-1]))


if __name__ == '__main__':
    main()
