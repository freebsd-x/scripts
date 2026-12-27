#!/usr/bin/env python3
"""Which tests can a change touch? For a quick first round: it doesn't replace the full run.

    python3 scripts/e2e-pick.py                                # what differs from origin/main, in every repo of the tree
    python3 scripts/e2e-pick.py --since HEAD~1
    python3 scripts/e2e-pick.py --repo core/xserver=/path/to/a/worktree
    python3 scripts/e2e-pick.py --files core/xshell/src/shell_emoji.cc apps/Files.xapp/src/main.cc
    python3 scripts/e2e-pick.py --names first | xargs python3 scripts/headless-e2e.py

How it's told. A changed file is followed through the build (build.ninja, and the headers each
object was last compiled with) to the programs it's part of. A scenario uses the programs it
names, itself or in what it calls; all of them use the compositor. So:

  - a change in an app is tested by the scenarios that start that app, and the others can't see it;
  - a change in the compositor, or in a library every program has, can be seen by all: those
    are put in order, the ones that have the changed files' words in them first, then a few
    that touch a lot;
  - a changed scenario, or something it calls, is itself to be run;
  - a file the build doesn't know (a manifest, a script) counts for its app, or for everything.

The unit tests whose programs changed are named too (meson test's names). Needs a build folder
that has been built once. Reads only; standard library only.
"""
import argparse, ast, json, os, re, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SMOKE = ["apps-start", "desktop", "keyboard", "settings", "layout-audit"]     # (they touch a lot)
MANY = 30                                                                      # more than a first round is for
PROSE = (".md", ".txt", "LICENSE", ".gitignore", ".png~")
DULL = set("src include main test tests unit service services ops the xserver xkit core sdk apps xapp shared protocol common "
           "util utils impl internal daemons build meson e2e scripts resources locale lang".split())


def run(*argv, cwd=None):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout


# ── The build: file → programs ───────────────────────────────────────────────
class Build:
    def __init__(self, out):
        self.out = out
        self.uses = {}            # a file → what's made of it
        self.programs = {}        # path (from the build folder) → name
        put = {}
        def norm(p):
            if p not in put:
                put[p] = os.path.normpath(os.path.join(out, p))
            return put[p]
        word = re.compile(r"(?:\$.|[^\s$])+")
        for line in open(os.path.join(out, "build.ninja"), errors="replace"):
            if not line.startswith("build "):
                continue
            m = re.search(r"(?<!\$):\s", line)
            if not m:
                continue
            un = lambda t: re.sub(r"\$(.)", r"\1", t)
            outs = [un(t) for t in word.findall(line[6:m.start()]) if t != "|"]
            rest = [un(t) for t in word.findall(line[m.end():])]
            if not rest:
                continue
            rule, ins = rest[0], []
            for t in rest[1:]:
                if t == "||":
                    break
                if t != "|":
                    ins.append(t)
            for i in ins:
                self.uses.setdefault(norm(i), set()).update(norm(o) for o in outs)
            if rule.endswith("_LINKER") and rule != "STATIC_LINKER":
                for o in outs:
                    if not re.search(r"\.(so|a)(\.\d+)*$", o):
                        self.programs[norm(o)] = os.path.basename(o)
        made = None
        for line in run("ninja", "-C", out, "-t", "deps").splitlines():
            if line and not line.startswith(" "):
                made = norm(line.split(": #deps")[0]) if ": #deps" in line else None
            elif made and not line.startswith("    /usr/"):       # (the system's headers: not ours to change)
                self.uses.setdefault(norm(line.strip()), set()).add(made)
        self.known = set(self.uses)

    def programs_of(self, path):
        """The programs a file is part of; None if the build doesn't know the file."""
        path = os.path.normpath(path)
        if path not in self.known:
            return None
        seen, todo, found = {path}, [path], set()
        while todo:
            for o in self.uses.get(todo.pop(), ()):
                if o not in seen:
                    seen.add(o)
                    todo.append(o)
                    if o in self.programs:
                        found.add(self.programs[o])
        return found

    def unit_tests(self):
        """meson test's name → its program's name."""
        try:
            tests = json.loads(run("meson", "introspect", self.out, "--tests"))
        except ValueError:
            return {}
        return {t["name"]: os.path.basename(t["cmd"][0]) for t in tests if t.get("cmd")}


# ── The scenarios: name → what it starts, and what it's made of ──────────────
class Scenarios:
    def __init__(self, scripts, programs):
        self.defs, self.where = {}, {}          # a function or class of e2e/ → its tree; → its file
        files = sorted(f for f in os.listdir(os.path.join(scripts, "e2e")) if f.endswith(".py"))
        for f in files:
            tree = ast.parse(open(os.path.join(scripts, "e2e", f)).read())
            for n in tree.body:
                if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
                    self.defs[n.name], self.where[n.name] = n, "e2e/" + f
        self.names = {}                         # scenario → its function
        main = ast.parse(open(os.path.join(scripts, "headless-e2e.py")).read())
        for n in ast.walk(main):
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SCENARIOS" for t in n.targets) and isinstance(n.value, ast.Dict):
                for k, v in zip(n.value.keys, n.value.values):
                    if isinstance(k, ast.Constant) and isinstance(v, ast.Name):
                        self.names[k.value] = v.id
        self.programs = set(programs)
        self._made = {}

    def _read(self, part):
        """What one function or class refers to and names: read once."""
        if part not in self._made:
            refs, says, shell, every = set(), set(), False, part == "built_apps"
            for n in ast.walk(self.defs[part]):
                name = n.id if isinstance(n, ast.Name) else n.attr if isinstance(n, ast.Attribute) else None
                if name in self.defs:
                    refs.add(name)
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in self.programs:
                    says.add(n.value)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "shell" and not n.args:
                    shell = True
                if isinstance(n, ast.keyword) and n.arg == "with_shell" and not (isinstance(n.value, ast.Constant) and n.value.value is False):
                    shell = True
            if self.where.get(part) == "e2e/base.py":           # (Session can start the shell: that isn't doing it)
                says, shell = set(), False
            self._made[part] = (refs, says | ({"xshell"} if shell else set()) | ({"*"} if every else set()))
        return self._made[part]

    def made_of(self, fn):
        """Every function and class of e2e/ that `fn` can reach."""
        seen, todo = {fn}, [fn]
        while todo:
            part = todo.pop()
            for name in self._read(part)[0] if part in self.defs else ():
                if name not in seen:
                    seen.add(name)
                    todo.append(name)
        return seen

    def starts(self, scenario):
        """The programs it names; "*" if it starts every app there is."""
        out = {"freebsdx"}
        for part in self.made_of(self.names[scenario]):
            if part in self.defs:
                out |= self._read(part)[1]
        return out

    def words(self, scenario):
        d = self.defs.get(self.names[scenario])
        text = (ast.get_docstring(d) or "") if d else ""
        own = " ".join(n.value for n in ast.walk(d) if isinstance(n, ast.Constant) and isinstance(n.value, str)) if d else ""
        return scenario.lower(), (text + " " + own).lower()

    def changed_parts(self, scripts, old_of):
        """Functions and classes of e2e/ that aren't as they were (old_of(path) → the old text, or None)."""
        out, files = set(), set(self.where.values())
        for f in files:
            old = old_of(f)
            if old is None:
                continue
            try:
                was = {n.name: ast.dump(n) for n in ast.parse(old).body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
            except SyntaxError:
                was = {}
            for name, where in self.where.items():
                if where == f and was.get(name) != ast.dump(self.defs[name]):
                    out.add(name)
        return out


# ── What changed ─────────────────────────────────────────────────────────────
def repos_of(root):
    for d, dirs, files in os.walk(root):
        depth = os.path.relpath(d, root).count(os.sep)
        if ".git" in dirs or ".git" in files:
            yield os.path.relpath(d, root), d
            dirs[:] = []
        elif depth >= 2 or os.path.basename(d).startswith("out"):
            dirs[:] = []


def changed_in(where, since):
    if not run("git", "-C", where, "rev-parse", "-q", "--verify", since + "^{commit}").strip():
        return None
    names = run("git", "-C", where, "diff", "--name-only", since).split("\n")
    names += [l[3:] for l in run("git", "-C", where, "status", "--porcelain").split("\n") if l.startswith("??")]
    return [n for n in names if n]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="out", help="the build folder (default: out)")
    ap.add_argument("--since", default="origin/main", help="what to compare with (default: origin/main)")
    ap.add_argument("--repo", action="append", default=[], metavar="PATH=DIR", help="that repo's changes are read in DIR (a worktree); only those named are looked at")
    ap.add_argument("--files", nargs="*", help="the changed files themselves, from the tree's top; nothing is asked of git")
    ap.add_argument("--names", choices=["first", "then", "untouched", "unit"], help="only those names, one a line")
    ap.add_argument("--why", action="store_true", help="say for each why it's there")
    a = ap.parse_args()
    out = a.out if os.path.isabs(a.out) else os.path.join(ROOT, a.out)
    scripts = os.path.join(ROOT, "scripts")
    if not os.path.exists(os.path.join(out, "build.ninja")):
        sys.exit(f"{a.out} isn't a build folder")

    changed, old_script = [], lambda f: None
    if a.files is not None:
        changed = list(a.files)
    else:
        given = dict(r.split("=", 1) for r in a.repo)
        for path, where in (given.items() if given else repos_of(ROOT)):
            names = changed_in(where, a.since)
            if names is None:
                print(f"(no {a.since} in {path}: not looked at)", file=sys.stderr)
                continue
            changed += [os.path.join(path, n) for n in names]
            if path == "scripts":
                old_script = lambda f, where=where: run("git", "-C", where, "show", f"{a.since}:{f}") or None
                scripts = where
    changed = sorted(set(changed))

    build = Build(out)
    sc = Scenarios(scripts, build.programs.values())
    uses = {s: sc.starts(s) for s in sc.names}
    named = set().union(*uses.values())
    units = build.unit_tests()
    unit_programs = set(units.values())

    programs, everything, parts, apps_touched, tokens, notes = set(), [], set(), set(), set(), []
    for f in changed:
        base = os.path.basename(f)
        if f.startswith("scripts/"):
            if f.startswith("scripts/e2e/") and f.endswith(".py"):
                continue                                        # (told by what's in them, below)
            if base == "headless-e2e.py":
                everything.append(f)
            continue
        if base.endswith(PROSE) or base.startswith("LICENSE") or "/docs/" in f:
            continue
        for t in re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", f.replace(".xapp", "")).lower()):
            if len(t) > 2 and t not in DULL and t not in ("cc", "cpp", "json", "svg", "png"):
                tokens.add(t)
        got = build.programs_of(os.path.join(ROOT, f))
        if got is None:
            m = re.match(r"apps/([^/]+)\.xapp/", f)
            if m and base != "meson.build":
                apps_touched.add(m.group(1).lower())            # its manifest, its pictures
                notes.append(f"{f}: not in the build; counted for its app, and for the scenarios that start every app")
            else:
                everything.append(f)
                notes.append(f"{f}: not in the build, so it counts for everything")
            continue
        programs |= got
    old_parts = sc.changed_parts(scripts, old_script)
    parts |= old_parts

    # A helper nobody names (xfetch, xdata): the compositor starts it when it likes.
    helpers = {p for p in programs if p not in named and p not in unit_programs}
    wide = bool(everything) or "freebsdx" in programs or bool(helpers)

    reason, score = {}, {}
    for s in sc.names:
        why = []
        hit = (uses[s] & programs) - {"freebsdx"}
        if hit:
            why.append("starts " + ", ".join(sorted(hit)))
        if "*" in uses[s] and (programs - unit_programs - {"freebsdx"} or apps_touched):
            why.append("starts every app")
        if any(app in p for app in apps_touched for p in uses[s]):
            why.append("its app's own files")
        mine = sc.made_of(sc.names[s]) & parts
        if mine:
            why.append("the test itself: " + ", ".join(sorted(mine)[:3]))
        name, text = sc.words(s)
        # (A file named for a program, files_service.cc: the scenarios that start it are near.)
        score[s] = sum(3 * (t in name) + (t in text) + 3 * (t in uses[s]) for t in tokens)
        if why:
            reason[s] = "; ".join(why)

    # Those that can see it: all, if the compositor changed. Many: the near ones first.
    can = sorted(sc.names if wide else reason, key=lambda s: (-score[s], s))
    untouched = sorted(s for s in sc.names if s not in can)
    if len(can) <= MANY:
        first, then = can, []
    else:
        own = [s for s in can if "the test itself" in reason.get(s, "")]
        near = [s for s in can if score[s] >= 3 and s not in own][:MANY]
        smoke = [s for s in SMOKE if s in can and s not in own and s not in near]
        first = own + near + smoke
        then = [s for s in can if s not in first]
        for s in near:
            reason[s] = (reason[s] + "; " if s in reason else "") + "has the changed files' words"
        for s in smoke:
            reason.setdefault(s, "touches a lot")
    for s in can:
        reason.setdefault(s, "the compositor changed")
    unit = sorted(n for n, p in units.items() if p in programs)

    if a.names:
        print("\n".join({"first": first, "then": then, "untouched": untouched, "unit": unit}[a.names]))
        return
    print(f"{len(changed)} changed file(s); in {len(programs)} program(s)" + (": " + ", ".join(sorted(programs - unit_programs)[:12]) if programs - unit_programs else ""))
    for n in notes[:8]:
        print("  note:", n)
    if wide:
        print("The compositor, or something every program has, changed: any scenario could see it.")
    print(f"\nFirst ({len(first)}):")
    for s in first:
        print(f"  {s:22} {reason[s]}" if a.why else f"  {s}")
    if then:
        print(f"\nThen, in the full run ({len(then)}): they could see it, but nothing points at them")
    if untouched:
        print(f"\nCan't see this change ({len(untouched)}): none of their programs changed")
    print(f"\nUnit tests whose programs changed ({len(unit)} of {len(units)})" + (":" if unit else ""))
    for n in unit[:40]:
        print("  " + n)
    if len(unit) > 40:
        print(f"  … and {len(unit) - 40} more (--names unit)")


if __name__ == "__main__":
    main()
