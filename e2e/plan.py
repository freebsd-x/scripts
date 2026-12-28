"""Which scenarios to run for what changed, and in which order.

A full run is every scenario. A short run (headless-e2e.py --changed) is those that use a
program made from a file that changed: the build folder knows which files each program is
made from (ninja), and a scenario uses the programs it names. Whatever can't be placed
runs everything: a short run may run too much, never too little.
"""

import os
import re
import subprocess

# Not built into anything and not a test: changing them needs no scenario.
QUIET = re.compile(r"(^|/)(README|LICENSE|CHANGELOG|ROADMAP)[^/]*$|\.md$|^(manifest|packaging)/|(^|/)\.git|(^|/)docs/|(^|/)tests/unit/|_test\.cc$")
# The plumbing of the scenarios themselves.
PLUMBING = ("scripts/headless-e2e.py", "scripts/e2e/base.py", "scripts/e2e/fakes.py", "scripts/e2e/plan.py", "scripts/e2e/__init__.py")
# Programs that aren't apps are started by the desktop when it needs them, whatever a scenario
# names: a change to one runs everything, but for those listed here, whose users are known.
STARTED_BY = {"xwebview": ("xwebview", "browser")}            # the Browser's pages
ASSUMED = 60.0        # seconds, for a scenario never timed
# Those that mostly wait: a worker of their own, beside the others, as they leave the processor
# alone. The first row's test time itself (a reminder in two minutes, a switch that stays on for
# one, what was long enough ago not to count) and aren't to be shortened. The others use few
# programs, one after another, and stand still for most of their time (e2e/pauses.py); as many
# of them as let this worker end when the others do. None that measures how busy a program is.
WAITING = ("assistant-reminders", "assistant-repeating", "shell-crash", "shell-freeze", "dnd-stays",
           "shares-nearby", "accounts", "persistence", "refresh-rate", "recovery", "mail", "update-daily",
           "leaving-waits", "search", "terminal-clipboard", "printing", "app-tasks", "desktop", "assistant-panel")


def repos(root):
    """The git repositories of the workspace, as paths from its root."""
    out = []
    for top in sorted(os.listdir(root)):
        p = os.path.join(root, top)
        if os.path.isdir(os.path.join(p, ".git")) or os.path.isfile(os.path.join(p, ".git")):
            out.append(top)
        elif os.path.isdir(p) and top in ("apps", "core", "sdk", "kernel", "external"):
            out += [f"{top}/{d}" for d in sorted(os.listdir(p)) if os.path.exists(os.path.join(p, d, ".git"))]
    return out


def changed_files(root, since="origin/main"):
    """Files that differ from `since` in each repository, committed or not, from the root."""
    out = set()
    for r in repos(root):
        def git(*a):
            return subprocess.run(["git", "-C", os.path.join(root, r), *a], capture_output=True, text=True)
        if git("rev-parse", "--verify", "-q", since).returncode != 0:
            out.add(r + "/")                                  # (nothing to compare with: as if all of it changed)
            continue
        base = git("merge-base", since, "HEAD").stdout.strip() or since
        names = git("diff", "--name-only", base).stdout.splitlines()
        names += [l[3:].split(" -> ")[-1] for l in git("status", "--porcelain").stdout.splitlines()]
        out.update(f"{r}/{n.strip()}" for n in names if n.strip())
    return sorted(out)


def programs(out_dir, root):
    """{program: the files it's made from, from the root}, as the build folder has it."""
    def ninja(*a):
        r = subprocess.run(["ninja", "-C", out_dir, "-t", *a], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"ninja -t {a[0]}: {r.stderr.strip() or r.stdout.strip()}"[:300])
        return r.stdout

    def from_root(p):
        p = os.path.normpath(os.path.join(out_dir, p))
        return os.path.relpath(p, root) if p.startswith(root + os.sep) else None

    headers, obj = {}, None                                   # object file: what it includes
    for line in ninja("deps").splitlines():
        if line and not line[0].isspace():
            obj = line.split(":")[0]
            headers[obj] = set()
        elif line.strip() and obj:
            f = from_root(line.strip())
            if f:
                headers[obj].add(f)
    made = {}
    for line in ninja("targets", "all").splitlines():
        target, _, rule = line.partition(": ")
        if "LINKER" not in rule or target.endswith(".a") or "/" in target:
            continue
        files = set()
        for i in ninja("inputs", target).splitlines():
            f = from_root(i)
            if f:
                files.add(f)
            files |= headers.get(i, set())
        made[target] = files
    return made


def names_of(root, program):
    """What a scenario may call a program: its file's name and, for an app, its bundle and id."""
    out = {program, program.removesuffix("_app")}
    apps = os.path.join(root, "apps")
    for bundle in os.listdir(apps) if os.path.isdir(apps) else []:
        try:
            text = open(os.path.join(apps, bundle, "manifest.json")).read()
        except OSError:
            continue
        exe = re.search(r'"executable":\s*"([^"]*)"', text)
        exe = os.path.basename(exe.group(1)).lower() if exe else bundle[:-5].lower()
        if exe in out:
            out.add(bundle)
            out.update(re.findall(r'"id":\s*"([^"]+)"', text))
    return {n for n in out if n}


def uses(sources, name):
    """The scenarios whose text names `name`, as a word of its own inside a string."""
    word = re.compile(r"""["'/. ]""" + re.escape(name) + r"""["'/. ]""")
    return {s for s, text in sources.items() if word.search(text)}


def choose(changed, made, sources, modules, every_app, root):
    """(the scenarios to run, why each choice was made).

    changed: files; made: programs(); sources: {scenario: its text, with what it calls};
    modules: {scenario: the file it's in}; every_app: scenarios that start whatever apps there are.
    """
    all_of_them, chosen, why = set(sources), set(), []

    def everything(reason):
        why.append(f"everything: {reason}")
        return all_of_them, why

    for f in changed:
        if QUIET.search(f):
            continue
        if f in PLUMBING:
            return everything(f"{f} is what every scenario runs on")
        if f.startswith("scripts/e2e/") and f.endswith(".py"):
            mine = {s for s, m in modules.items() if m == f}
            chosen |= mine
            why.append(f"{f}: its {len(mine)} scenarios")
            continue
        if f.startswith("scripts/"):
            continue                                          # (other tools: no scenario runs them)
        built = sorted(p for p, files in made.items() if f in files or (f.endswith("/") and any(x.startswith(f) for x in files)))
        if not built:
            app = re.match(r"apps/([^/]+\.xapp)/", f)         # (an app's pictures, texts, manifest)
            if not app:
                return everything(f"{f} isn't built into a program the build folder knows")
            mine = uses(sources, app.group(1)) | uses(sources, app.group(1)[:-5].lower()) | every_app
            chosen |= mine
            why.append(f"{f}: {len(mine)} scenarios with {app.group(1)}")
            continue
        programs_only = [p for p in built if not p.endswith("_test") and not p.endswith("_bench")]
        for p in programs_only:
            names = names_of(root, p)
            is_app = any(n.endswith(".xapp") for n in names)
            if not is_app and p not in STARTED_BY:
                return everything(f"{f} is in {p}, which the desktop starts by itself")
            mine = set()
            for n in STARTED_BY.get(p, names):
                mine |= uses(sources, n)
            if not mine:
                return everything(f"{f} is in {p}, which no scenario names")
            chosen |= mine | every_app                        # (and those that start whatever apps there are)
        if len(programs_only) > 12:
            why.append(f"{f}: in {len(programs_only)} programs")
        elif programs_only:
            why.append(f"{f}: in {', '.join(programs_only)}")
    return chosen, why


def read_times(*paths):
    """{scenario: seconds} from files of "name seconds" lines; later files win."""
    out = {}
    for p in paths:
        try:
            for line in open(p):
                parts = line.split()
                if len(parts) == 2:
                    out[parts[0]] = float(parts[1])
        except (OSError, ValueError):
            pass
    return out


def known_alone(path):
    """{scenario: ["day: what was seen; cause (state)", …]} of BUSY.md's table."""
    out = {}
    try:
        lines = open(path).read().splitlines()
    except OSError:
        return out
    for line in lines:
        cells = [c.strip().replace("`", "") for c in line.strip().strip("|").split(" | ")]
        if len(cells) == 6 and cells[0][:2] == "20":
            for name in cells[1].split(", "):
                out.setdefault(name, []).append(f"{cells[0]}: {cells[2]}; {cells[3]} ({cells[5]})")
    return out


def longest_first(names, times):
    """The order in which several workers finish soonest: the long ones begin first."""
    return sorted(names, key=lambda n: (-times.get(n, ASSUMED), n))


def lanes(names, jobs):
    """(those the `jobs` workers share, those for the one that waits)."""
    if jobs < 2:
        return list(names), []
    return [n for n in names if n not in WAITING], [n for n in names if n in WAITING]


def expected(names, times, jobs):
    """Seconds a run of `names` by `jobs` workers takes, by the times known."""
    busy, waiting = lanes(names, jobs)
    ends = [0.0] * max(1, jobs)
    for n in longest_first(busy, times):
        i = ends.index(min(ends))
        ends[i] += times.get(n, ASSUMED)
    return max(max(ends), sum(times.get(n, ASSUMED) for n in waiting))
