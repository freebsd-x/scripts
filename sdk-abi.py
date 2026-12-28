#!/usr/bin/env python3
"""Whether an app built with the SDK as it was still runs with the toolkit as it is.

    sdk-abi.py BUILD                 compare with what's recorded (sdk-abi.txt beside this)
    sdk-abi.py BUILD --record        record this build: with each release, and each new number
    sdk-abi.py --compare OLD NEW     compare two records

An app has the toolkit's classes built into it: how large each is and where its members are,
the order of the virtual functions, and the names of the functions it calls. When any of
those changes, an app built before starts with an empty window, or crashes. So the library
has a number (soversion in build/meson.build, "libfbx-ui.so.2"): raised, such an app says
that it needs the older library instead of starting. This finds a change that needs it.

Looked at: what the public headers of xkit and x2d declare, but not those the toolkit is made
of (INSIDE in make-reference.py; an app that uses them is built again with each release), nor
x3d, which is built into each app. What the headers have as inline code isn't seen, nor a
function that keeps its shape and does something else.

Exit status: 0 fits (or the number was raised), 1 the number must be raised, 2 trouble.
"""
import argparse, importlib.util, json, os, pathlib, re, shlex, subprocess, sys, tempfile

HERE = pathlib.Path(__file__).resolve().parent
RECORD = HERE / "sdk-abi.txt"
spec = importlib.util.spec_from_file_location("reference", HERE / "make-reference.py")
sys.dont_write_bytecode = True
reference = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reference)


def public_names(sdk):
    """(headers, classes, functions) of the SDK's promise, by their whole names (fbx::xkit::…)."""
    includes, classes, functions = [], set(), set()
    def walk(items, within):
        for it in items:
            if isinstance(it, str): within = "fbx::" + it
            elif isinstance(it, reference.Item):
                name = f"{within}::{it.name}"
                if it.kind == "class": classes.add(name); walk(it.inside, name)
                elif it.kind == "function": functions.add(name)
    for library, _, files in reference.headers(sdk):
        if library == "x3d": continue
        for f in files:
            if f.name in reference.INSIDE: continue
            includes.append(f"{library}/{f.name}")
            walk(reference.read(f)[1], "")
    return includes, classes, functions


def run(*args, **more):
    p = subprocess.run([str(a) for a in args], capture_output=True, text=True, **more)
    if p.returncode: trouble(f"{args[0]} failed:\n{p.stderr[:2000]}")
    return p.stdout


def trouble(what):
    print("sdk-abi: " + what, file=sys.stderr)
    sys.exit(2)


def layouts(build, includes, classes):
    """{class: [size, "offset member"…]}, by the compiler, with the flags an app is built with."""
    command = next((c for c in json.loads((build / "compile_commands.json").read_text())
                    if c["file"].endswith("apps/TextEditor.xapp/src/main.cc")), None)
    if not command: trouble(f"{build} builds no Text Editor, whose flags are used")
    words = shlex.split(command["command"])
    flags = [w for i, w in enumerate(words) if w.startswith(("-I", "-D", "-std", "-isystem", "-W")) or words[i - 1] in ("-I", "-isystem")]
    with tempfile.TemporaryDirectory() as d:
        source = pathlib.Path(d) / "all.cc"
        source.write_text("".join(f'#include "{i}"\n' for i in includes))
        said = run(words[0], *flags, "-w", "-fsyntax-only", "-Xclang", "-fdump-record-layouts-complete", source, cwd=command["directory"])
    out = {}
    for block in said.split("*** Dumping AST Record Layout")[1:]:
        lines = block.strip("\n").split("\n")
        m = re.match(r"\s*0 \| (?:class|struct|union) (.*?)(?: \(empty\))?$", lines[0])
        if not m or m.group(1) not in classes: continue
        size = re.search(r"\[sizeof=(\d+)", block)
        members = []
        for l in lines[1:]:
            if (n := re.match(r"\s*([\d:-]+) \|   (?! )(.*)$", l)):                       # its own, not its members' members
                members.append(f"{n.group(1)} {re.sub(r'/[^ ]*/', '', n.group(2))}")
        out[m.group(1)] = [size.group(1) if size else "?"] + members
    return out


def library(build):
    # The one programs are linked with now. (A build folder keeps the link of the number before.)
    name = build / "libfbx-ui.so"
    if not name.is_symlink() or not re.fullmatch(r"libfbx-ui\.so\.\d+", os.readlink(name)): trouble(f"no libfbx-ui.so.N in {build}")
    return build / os.readlink(name)


def functions_and_tables(lib, classes, functions):
    """What the library has for apps to call: {mangled: whole name}, {class: [virtual functions, in order]}."""
    rows = [l.split() for l in run("nm", "-S", "--defined-only", lib).splitlines()]
    symbols = {r[-1]: (int(r[0], 16), int(r[1], 16) if len(r) == 4 else 0) for r in rows if len(r) >= 3}
    shown = {l.split()[-1] for l in run("nm", "-D", "--defined-only", lib).splitlines()}
    plain = dict(zip(symbols, run("c++filt", input="\n".join(symbols)).split("\n")))
    def whole(name):
        """fbx::xkit::A::f(int) const → fbx::xkit::A::f"""
        depth, end = 0, len(name)
        for i, c in enumerate(name):
            if c == "<": depth += 1
            elif c == ">": depth -= 1
            elif c == "(" and depth == 0 and not name[:i].endswith("operator"): end = i; break
        return re.sub(r"\[abi:\w+\]", "", name[:end])
    calls = {}
    for s in sorted(shown & symbols.keys()):
        name = whole(plain[s])
        owner, _, last = name.rpartition("::")
        if name in functions or owner in classes and last in (owner.rpartition("::")[2], "~" + owner.rpartition("::")[2]): calls[s] = plain[s]
    at = {a: s for s, (a, _) in symbols.items() if s.startswith("_ZN") or s == "__cxa_pure_virtual"}
    slots = {}
    for l in run("llvm-readelf", "-rW", lib).splitlines():
        r = l.split()
        if len(r) < 4 or not re.fullmatch(r"[0-9a-f]{12,16}", r[0]): continue
        if r[2] == "R_X86_64_RELATIVE": slots[int(r[0], 16)] = at.get(int(r[3], 16), "?")
        elif r[2] == "R_X86_64_64" and len(r) > 4: slots[int(r[0], 16)] = r[4].split("@")[0]
    tables = {}
    for s, (start, size) in symbols.items():
        name = plain[s].removeprefix("vtable for ")
        if not s.startswith("_ZTV") or name not in classes: continue
        table = []
        for a in range(start + 16, start + size, 8):                                     # (past the offset and the type's name)
            f = slots.get(a, "none")
            full = plain.get(f, f)
            table.append("~" if "::~" in full else "=0" if f == "__cxa_pure_virtual" else full[len(whole(full).rpartition("::")[0]) + 2:] if "::" in whole(full) else full)
        tables[name] = table
    return calls, tables


def record(build):
    includes, classes, functions = public_names(HERE.parent / "sdk")
    lib = library(build)
    calls, tables = functions_and_tables(lib, classes, functions)
    lines = [f"number {lib.name.rpartition('.')[2]}"]
    lines += [f"class {c}: " + " | ".join(v) for c, v in sorted(layouts(build, includes, classes).items())]
    lines += [f"virtual {c}: " + " | ".join(v) for c, v in sorted(tables.items())]
    lines += [f"call {s} {name}" for s, name in sorted(calls.items())]
    return "\n".join(lines) + "\n"


def parsed(text):
    out = {"number": "", "class": {}, "virtual": {}, "call": {}}
    for l in text.splitlines():
        kind, _, rest = l.partition(" ")
        if kind == "number": out["number"] = rest
        elif kind in ("class", "virtual"): name, _, what = rest.partition(": "); out[kind][name] = what.split(" | ")
        elif kind == "call": s, _, name = rest.partition(" "); out[kind][s] = name
    return out


def differences(old, new):
    """What an app built with `old` would trip over, a line each."""
    out = []
    for c, was in old["class"].items():
        now = new["class"].get(c)
        if now is None: out.append(f"{c}: gone"); continue
        if now == was: continue
        members = lambda v: {m.partition(" ")[2]: m.partition(" ")[0] for m in v[1:]}
        a, b = members(was), members(now)
        came, went = ([m.split()[-1] for m in x if m not in y] for x, y in ((b, a), (a, b)))
        what = [f"{m} {'has another type' if m in went else 'added'}" for m in came] + [f"{m} taken out" for m in went if m not in came]
        what += [f"{m.split()[-1]} moved" for m in a if m in b and a[m] != b[m]][:3] if not what else []
        out.append(f"{c}: {was[0]} bytes, now {now[0]}" + (f" ({', '.join(what[:6])})" if what else ""))
    for c, was in old["virtual"].items():
        now = new["virtual"].get(c)
        if now is None or now == was: continue
        same = lambda x, y: x == y or "=0" in (x, y)
        if len(now) != len(was) or not all(map(same, was, now)):
            first = next((i for i, (x, y) in enumerate(zip(was, now)) if x != y), min(len(was), len(now)))
            out.append(f"{c}: its virtual functions changed, from {now[first] if first < len(now) else was[first]} on")
    now = set(new["call"].values())
    out += [f"{name}: gone from the library" + ("" if name not in now else " under that name") for s, name in old["call"].items() if s not in new["call"]]
    return out


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("build", type=pathlib.Path, nargs="?")
    a.add_argument("--record", action="store_true")
    a.add_argument("--compare", type=pathlib.Path, nargs=2)
    a = a.parse_args()
    if a.compare: old, new = (p.read_text() for p in a.compare)
    elif not a.build: trouble("which build folder?")
    else:
        new = record(a.build.resolve())
        if a.record:
            RECORD.write_text(new)
            n = parsed(new)
            return print(f"{RECORD}: number {n['number']}, {len(n['class'])} classes, {len(n['virtual'])} with virtual functions, {len(n['call'])} functions")
        if not RECORD.exists(): return print("sdk-abi: nothing recorded yet (--record, with the first release)")
        old = RECORD.read_text()
    old, new = parsed(old), parsed(new)
    changed = differences(old, new)
    if not changed: return print(f"ok: an app built with number {old['number']} fits ({len(old['class'])} classes, {len(old['call'])} functions)")
    print("\n".join(changed))
    if new["number"] != old["number"]:
        return print(f"ok: {len(changed)} changes, and the number is raised: {old['number']} to {new['number']} (record it: --record)")
    print(f"sdk-abi: {len(changed)} changes break apps built before: raise soversion in build/meson.build (it's {new['number']}), then --record")
    sys.exit(1)


if __name__ == "__main__":
    main()
