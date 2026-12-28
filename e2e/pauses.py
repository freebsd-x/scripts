"""Where a run of the scenarios stands still: every time.sleep, by the line it's on.

    FBX_E2E_PAUSES=DIR scripts/headless-e2e.py [--jobs N] ...
    python3 scripts/e2e/pauses.py DIR [LINES]

The first writes a file for each process into DIR; the second adds them up: the helpers of
base.py, and the scenarios' own lines. A pause of a fixed length that takes much is worth a
wait for the thing itself (base.wait_for, base.until); one inside those two is such a wait.
"""

import atexit
import collections
import json
import os
import sys
import threading
import time

WAITS = ("wait_for", "until", "settled")     # these look, and look again: not of a fixed length


def record(folder):
    os.makedirs(folder, exist_ok=True)
    real, here, main = time.sleep, os.path.dirname(os.path.abspath(__file__)), threading.main_thread()
    paused = collections.defaultdict(lambda: [0, 0.0])

    def sleep(seconds):
        # Who asked: base.py's function, if it was one, and the first line outside of it.
        frame, helper = sys._getframe(1), ""
        if threading.current_thread() is main:
            while frame.f_back and os.path.basename(frame.f_code.co_filename) == "base.py":
                name = frame.f_code.co_name
                if name in WAITS or not helper or helper not in WAITS and not name.startswith("<"):
                    helper = helper if helper in WAITS else name
                frame = frame.f_back
            # (Inside a scenario, its name; whatever else, its function's.)
            scenario, up = "", frame
            while up and not scenario:
                scenario = up.f_code.co_name if up.f_code.co_name.startswith("s_") else ""
                up = up.f_back
            line = f"{os.path.relpath(frame.f_code.co_filename, here)}:{frame.f_lineno}"
            got = paused[f"{helper}|{scenario or frame.f_code.co_name}|{line}"]
            got[0] += 1
            got[1] += seconds
        real(seconds)

    def write():
        with open(os.path.join(folder, f"{os.getpid()}.json"), "w") as f:
            json.dump(paused, f)

    time.sleep = sleep
    atexit.register(write)


def report(folder, most):
    total, helpers, lines, scenarios = [0, 0.0], *(collections.defaultdict(lambda: [0, 0.0]) for _ in range(3))
    for name in os.listdir(folder):
        if not name.endswith(".json"):
            continue
        for key, (n, seconds) in json.load(open(os.path.join(folder, name))).items():
            helper, scenario, line = key.split("|")
            into = [total, helpers[helper or "(the scenario's own)"]]
            if helper not in WAITS:
                into += [lines[f"{line} {scenario}{' by ' + helper if helper else ''}"], scenarios[scenario]]
            for sums in into:
                sums[0] += n
                sums[1] += seconds
    print(f"stood still {total[1]:.0f} s, {total[0]} times")
    for what, sums in (("by helper", helpers), ("fixed, by scenario", scenarios), ("fixed, by line", lines)):
        print(f"\n{what}:")
        for key, (n, seconds) in sorted(sums.items(), key=lambda i: -i[1][1])[:most]:
            print(f"  {seconds:7.1f} s {n:6} times  {key}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    report(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 25)
