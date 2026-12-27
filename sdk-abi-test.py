#!/usr/bin/env python3
"""Tests of sdk-abi.py: what it says of two records."""
import pathlib, subprocess, sys, tempfile

SCRIPT = pathlib.Path(__file__).resolve().parent / "sdk-abi.py"
OLD = """number 2
class x::A: 16 | 0 (A vtable pointer) | 8 int a_
class x::B: 4 | 0 int b
virtual x::A: ~ | ~ | draw() | =0
call _ZN1x1A3runEi x::A::run(int)
"""


def says(new, status, *parts, old=OLD):
    with tempfile.TemporaryDirectory() as d:
        a, b = pathlib.Path(d, "old"), pathlib.Path(d, "new")
        a.write_text(old), b.write_text(new)
        p = subprocess.run([sys.executable, str(SCRIPT), "--compare", str(a), str(b)], capture_output=True, text=True)
    assert p.returncode == status, f"{p.returncode}, not {status}: {p.stdout}{p.stderr}"
    for part in parts: assert part in p.stdout, f"{part!r} not in {p.stdout}"


def but(a, b):
    assert a in OLD, a
    return OLD.replace(a, b)


says(OLD, 0, "ok", "2 classes, 1 functions")
says(OLD + "class x::C: 1\ncall _ZN1x1CC1Ev x::C::C()\n", 0, "ok")                       # new things break nothing
says(but("16 | 0 (A vtable pointer) | 8 int a_", "24 | 0 (A vtable pointer) | 8 int a_ | 16 long c_"), 1, "x::A: 16 bytes, now 24 (c_ added)", "raise soversion")
says(but("0 int b", "0 float b"), 1, "b has another type")
says(but("8 int a_", "12 int a_"), 1, "a_ moved")
says(but("class x::B: 4 | 0 int b\n", ""), 1, "x::B: gone")
says(but("draw() | =0", "draw() | size() | =0"), 1, "x::A: its virtual functions changed, from size() on")
says(but("draw() | =0", "draw() | size()"), 0, "ok")                                      # one that was to be written, written
says(but("_ZN1x1A3runEi x::A::run(int)", "_ZN1x1A3runEl x::A::run(long)"), 1, "x::A::run(int): gone")
says(but("0 int b", "0 float b").replace("number 2", "number 3"), 0, "the number is raised: 2 to 3")
print("ok")
