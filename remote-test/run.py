#!/usr/bin/env python3
"""Tests the FreeBSD-X desktop from afar: hidden, or on the machine's real screen.

    run.py doctor --target device       is this machine ready?
    run.py list                         the tests
    run.py run                          all of them, hidden (--target sim)
    run.py run --target device smoke    one suite, on the real screen
    run.py run typing_shows opens[mail] by name
    run.py run --host imac --target device    there, over ssh; the report comes here

Exit status: 0 if all passed, 1 if some failed, 2 if it couldn't run.
"""

import argparse
import os
import shlex
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

RESULTS = os.path.join("~", "freebsdx-test-results")


def remote(args, rest):
    """The same command on another machine, then its report fetched."""
    ssh = shlex.split(os.environ.get("FBXTEST_SSH", "ssh")) + [args.host]
    here = os.path.join(args.workspace, "scripts", "remote-test", "run.py")
    p = subprocess.Popen(ssh + ["python3 " + here + " " + shlex.join(rest)], stdout=subprocess.PIPE, text=True)
    folder = None
    for line in p.stdout:
        print(line, end="", flush=True)
        if line.startswith("report: "):
            folder = os.path.dirname(line[8:].strip())
    rc = p.wait()
    if folder:
        into = os.path.expanduser(args.results)
        os.makedirs(into, exist_ok=True)
        tar = subprocess.Popen(ssh + [shlex.join(["tar", "-C", os.path.dirname(folder), "-cf", "-", os.path.basename(folder)])],
                               stdout=subprocess.PIPE)
        got = subprocess.run(["tar", "-C", into, "-xf", "-"], stdin=tar.stdout).returncode
        if tar.wait() or got:
            print("the report couldn't be fetched", file=sys.stderr)
            return rc or 2
        print("here:   " + os.path.join(into, os.path.basename(folder), "index.html"))
    return rc


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("run", "list", "doctor"))
    ap.add_argument("tests", nargs="*", help="suites, or parts of test names (default: all)")
    ap.add_argument("--target", choices=("sim", "virtual", "device"), default="sim")
    ap.add_argument("--results", default=RESULTS, metavar="DIR", help=f"where reports go (default: {RESULTS})")
    ap.add_argument("--host", help="run on this machine, over ssh")
    ap.add_argument("--workspace", default="~/freebsd-x", help="with --host: the workspace there")
    args = ap.parse_args()
    if args.host:
        return remote(args, [args.command, "--target", args.target, *args.tests])

    from fbxtest import runner, target
    if args.command == "list":
        for suite, name, doc, _, only in runner.pick(args.tests):
            print(f"{suite + '/' + name:36} {doc}" + (f" [{', '.join(only)}]" if only else ""))
        return 0
    lacks = 0
    for what, ok, fix in target.doctor(args.target):
        if args.command == "doctor" or not ok:
            print(f"  {'ok' if ok else 'NO':3} {what}" + ("" if ok else f": {fix}"))
        lacks += not ok
    if lacks or args.command == "doctor":
        return 2 if lacks else 0
    tests = runner.pick(args.tests)
    if not tests:
        print("no such test (see: list)", file=sys.stderr)
        return 2
    folder = os.path.join(os.path.expanduser(args.results), time.strftime("%Y%m%d-%H%M%S-") + args.target)
    results = runner.run(args.target, tests, folder)
    bad = sum(r.status == "fail" for r in results)
    print(f"{'FAIL' if bad else 'PASS'}: {bad} of {len(results)} failed")
    print("report: " + os.path.join(folder, "index.html"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
