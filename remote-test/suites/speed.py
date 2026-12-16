"""How quick it is, and how quiet when nothing happens."""

import struct
import subprocess
import time

from fbxtest.runner import test
from fbxtest.target import HEADLESS, check, e2e
from fbxtest.ui import App


def cpu_seconds(pid):
    out = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    m, s = out.split(":")[-2:]
    return int(m) * 60 + float(s)


@test
def idle_is_idle(t):
    """With an app open and nothing going on, the desktop takes next to no CPU."""
    with App(t.d, "calculator") as app:
        pids = {"compositor": t.d.compositor_pid(), "calculator": app.p.pid}
        time.sleep(3)
        before = {n: cpu_seconds(p) for n, p in pids.items()}
        time.sleep(10)
        for n, p in pids.items():
            share = (cpu_seconds(p) - before[n]) / 10
            t.fact(f"{n}: {share:.1%} of a CPU")
            check(share < 0.05, f"{n} takes {share:.0%} of a CPU doing nothing")


@test
def dragging_a_window(t):
    """A window dragged for five seconds: how many frames a second get shown."""
    with App(t.d, "settings_app") as app:
        ox, oy = app.locate()
        pid, p = t.d.compositor_pid(), t.d.pointer
        p.to(ox + 300, oy - 14)
        def inject(kind, a, b):
            p.s.send(e2e.xbus_msg(HEADLESS, e2e.HEADLESS_INJECT, struct.pack(e2e.INPUT_FMT, kind, a, b, 0, 0)))
        inject(e2e.INPUT_MOUSE_BUTTON, e2e.BTN_LEFT, 1)
        frames, cpu, t0, n = t.d.info()["frames"], cpu_seconds(pid), time.time(), 0
        while time.time() - t0 < 5:
            inject(e2e.INPUT_MOUSE_MOVE, 3 if n // 60 % 2 == 0 else -3, 0)
            n += 1
            time.sleep(1 / 120)
        took = time.time() - t0
        rate, share = (t.d.info()["frames"] - frames) / took, (cpu_seconds(pid) - cpu) / took
        inject(e2e.INPUT_MOUSE_BUTTON, e2e.BTN_LEFT, 0)
        t.fact(f"{rate:.1f} frames a second, {share:.0%} of a CPU")
        t.shot()
        check(rate > 10, f"only {rate:.1f} frames a second")
