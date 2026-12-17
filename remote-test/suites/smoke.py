"""The desktop comes up, shows itself, and answers only who it should."""

import struct
import time

from fbxtest.runner import test
from fbxtest.target import CAPTURE, HEADLESS, UNLOCK, _plain_connect, check, e2e


@test
def desktop_appears(t):
    """The desktop starts and its screen isn't blank."""
    t0 = time.time()     # (2 s after the shell's window; a slow machine draws it later)
    while t.d.capture().colours() <= 20 and time.time() - t0 < 10:
        time.sleep(0.1)
    t.fact(f"first picture at most {t.d.started + 2 + time.time() - t0:.1f} s after the start")
    pic = t.shot()
    info = t.d.info()
    t.fact(f"up in {t.d.started:.2f} s, {pic.w}x{pic.h}")
    check((pic.w, pic.h) == (info["width"], info["height"]), f"captured {pic.w}x{pic.h}, the screen is {info}")
    check(pic.colours() > 20, f"the screen shows only {pic.colours()} colours")


@test
def pointer_moves(t):
    """The pointer goes where it's sent, and stops at the screen's edge."""
    t.d.pointer.to(321, 234)
    # (Injected moves are taken in at the next frame, which may take a while to draw.)
    try:
        e2e.wait_for(lambda: t.d.pointer_at() == (321.0, 234.0), 3, "the pointer")
    except e2e.Failed:
        check(False, f"the pointer is at {t.d.pointer_at()}")
    t.d.pointer.to(99999, 99999)
    time.sleep(0.5)
    x, y = t.d.pointer_at()
    info = t.d.info()
    check(x <= info["width"] and y <= info["height"], f"the pointer left the screen: {x}, {y}")


@test(only=("virtual", "device"))
def strangers_are_refused(t):
    """Without this run's secret nobody reads the screen or types: not with none, not with
    a wrong one."""
    for secret in (None, b"0" * 64):
        s = _plain_connect()
        try:
            if secret:
                s.send(e2e.xbus_msg(HEADLESS, UNLOCK, secret, 5))
                r = t.d.reply(s, 5)
                check(r and r[0][0] == 0, "a wrong secret was accepted")
            s.send(e2e.xbus_msg(HEADLESS, CAPTURE, tid=6))
            check(t.d.reply(s, 6, 1.5) is None, "a stranger got the screen")
            at = t.d.pointer_at()
            s.send(e2e.xbus_msg(HEADLESS, e2e.HEADLESS_INJECT, struct.pack(e2e.INPUT_FMT, 0, 50, 50, 0, 0)))
            time.sleep(0.3)
            check(t.d.pointer_at() == at, "a stranger moved the pointer")
        finally:
            s.close()
    log = t.d.s.read_log("compositor")
    check(log.count("[Headless] DENIED") >= 3, "the refusals weren't logged")
    check(t.d.token not in log, "the secret is in the log")
