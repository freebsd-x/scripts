"""Finds the tests, gives each a fresh desktop, and keeps what it showed."""

import importlib.util
import os
import platform
import shutil
import subprocess
import tempfile
import time
import traceback

from . import report
from .target import SCRIPTS, Failed, Target, e2e

SUITES = os.path.join(SCRIPTS, "remote-test", "suites")
_found = []


def test(fn=None, *, only=None, each=None):
    """@test: a function given a Test. only: targets it's for. each: run per item."""
    def add(f):
        _found.append((f, only, each))
        return f
    return add(fn) if fn else add


class Skip(Exception):
    pass


class Test:
    """What a test gets: the desktop (`t.d`) and a place for what it finds."""

    def __init__(self, desktop, result, folder):
        self.d, self.r, self.folder = desktop, result, folder

    def shot(self, label="screen"):
        pic = self.d.capture()
        name = f"{self.r.suite}-{self.r.name}-{len(self.r.shots) + 1}-{label}.png".replace("/", "_")
        pic.save(os.path.join(self.folder, name))
        self.r.shots.append(name)
        return pic

    def fact(self, text):
        """Something measured, for the report."""
        self.r.facts.append(text)


def load():
    """[(suite, name, doc, function, only)]"""
    out = []
    for fn in sorted(os.listdir(SUITES)):
        if not fn.endswith(".py"):
            continue
        _found.clear()
        spec = importlib.util.spec_from_file_location("suite_" + fn[:-3], os.path.join(SUITES, fn))
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
        for f, only, each in _found:
            doc = " ".join((f.__doc__ or "").split())
            for item in (each() if each else [None]):
                name = f.__name__ + (f"[{item}]" if item is not None else "")
                call = f if item is None else (lambda t, f=f, item=item: f(t, item))
                out.append((fn[:-3], name, doc, call, only))
    return out


def pick(wanted):
    tests = load()
    if not wanted:
        return tests
    out = [t for t in tests if any(w == t[0] or w in f"{t[0]}/{t[1]}" for w in wanted)]
    return out


def machine():
    def sh(*a):
        return subprocess.run(a, capture_output=True, text=True).stdout.strip()
    facts = [f"{platform.node()}, FreeBSD {platform.release()}, {sh('sysctl', '-n', 'hw.model')}",
             time.strftime("%Y-%m-%d %H:%M:%S %Z")]
    display = [l for l in sh("dmesg").splitlines() if l.startswith("drmn0: <")]
    if display:
        facts.append("display: " + display[-1].split(": ", 1)[1])
    return facts


def run(kind, tests, folder):
    os.makedirs(folder)
    work = tempfile.mkdtemp(prefix="fbxtest.")
    results = []
    try:
        for i, (suite, name, doc, fn, only) in enumerate(tests):
            r = report.Result(suite, name, doc)
            results.append(r)
            t0, where = time.time(), f"{i:02d}-{suite}-{name}".replace("/", "_")
            desktop = None
            try:
                if only and kind not in only:
                    raise Skip("only on " + ", ".join(only))
                with Target(kind, work, where) as desktop:
                    t = Test(desktop, r, folder)
                    try:
                        fn(t)
                    except Exception:
                        try:
                            t.shot("at-failure")
                        except Exception:
                            pass        # (the failure itself is what matters)
                        raise
                rc = desktop.s.procs[0].returncode
                e2e.check(rc == 0, f"the desktop didn't end cleanly (exit {rc}): {desktop.tail('compositor')}")
            except Skip as e:
                r.status, r.why = "skip", str(e)
            except Failed as e:
                r.status, r.why = "fail", str(e)
            except Exception as e:
                at = traceback.extract_tb(e.__traceback__)[-1]
                r.status, r.why = "fail", f"{type(e).__name__}: {e} ({os.path.basename(at.filename)}:{at.lineno})"
            r.seconds = time.time() - t0
            if r.status == "fail":
                logs = os.path.join(folder, "logs", where)
                shutil.copytree(os.path.join(work, where), logs, dirs_exist_ok=True,
                                ignore=lambda d, names: [n for n in names if not n.endswith(".log")
                                                         ]) if os.path.isdir(os.path.join(work, where)) else None
            print(f"  {r.status.upper():4}  {suite + '/' + name:44} {r.seconds:5.1f}s  {r.why}"[:400], flush=True)
            for f in r.facts:
                print(f"          {f}", flush=True)
            # Written as it goes: a machine that stops keeps what there was.
            report.write(folder, kind, machine(), results)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return results
