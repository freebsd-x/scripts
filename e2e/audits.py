"""Every app laid out and readable."""

import itertools

from . import base
from .base import *  # the plumbing, and the modules it imports


# Draw their own way, without xkit's frames: nothing to audit.
UNAUDITED = ("gpudemo", "scene3d")


def audit_apps(s, problems, **env):
    """Every app started with the audit on, four at a time, and ended once it's said the last
    line of it. Gives their names, one by one; one that never says it is a problem."""
    apps = built_apps()
    for i in range(0, len(apps), 4):
        began = [(name, s.start(name, [path], FBX_LAYOUT_AUDIT="1", **env)) for name, path in apps[i:i + 4]]
        heard = []
        for name, p in began:
            try:
                wait_for(lambda: no_margin(s.read_log(name)) is not None, 3 if name in UNAUDITED else 20, f"{name}'s layout audit")
                heard.append(name)
            except Failed as e:
                if name not in UNAUDITED:
                    problems.append(str(e))
        for name, p in began:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for name, p in began:
            p.wait()
        yield from heard


def s_layout_audit(work):
    """No widget lays out absurdly large (the off-screen-content bug), no
    visible content is squeezed into a zero-size box (the 0 px Maps map), and
    no text touches the window's side or its button's edge."""
    problems = layout_problems(work, "layout-audit")
    check(not problems, " | ".join(problems))


def s_layout_audit_200(work):
    """The layout audit at 200%, in English and in Korean: there a window has half
    the room, and a sentence that didn't wrap ran off it (Mail's, Music's and
    Video's hints, 2026-12-23), as Music's last button did."""
    problems = []
    for lang, locale in (("en", "C"), ("ko", "ko_KR.UTF-8")):
        problems += [f"{lang}: {p}" for p in layout_problems(work, f"layout-audit-200-{lang}", "display.scale_pct=200\n",
                                                             FBX_LOCALE=locale)]
    check(not problems, " | ".join(problems))


def layout_problems(work, run, config=None, **env):
    """What the layout audit finds in the shell and every app: a list of lines."""
    problems = []

    def margins(name):
        # (the audit's last line, so the app is done printing by then)
        try:
            wait_for(lambda: no_margin(s.read_log(name)) is not None, 8, f"{name}'s margins")
        except Failed:
            return
        if no_margin(s.read_log(name)):
            detail = [l.split("] ", 1)[1] for l in s.read_log(name).splitlines()
                      if re.search(r"\] (spills|touches|runs) ", l)][:4]
            problems.append(f"{name}: {no_margin(s.read_log(name))} without margin ({'; '.join(detail)})")

    with Session(work, run, config=config) as s:
        s.start("xshell", [os.path.join(base.OUT, "xshell")], FBX_LAYOUT_AUDIT="1", **env)
        wait_for(lambda: audit_count(s.read_log("xshell")) is not None, 20, "the shell's layout audit")
        n = audit_count(s.read_log("xshell"))
        if n:
            problems.append(f"shell: {n} oversized")
        c = collapsed_count(s.read_log("xshell"))
        if c > COLLAPSED_ALLOW.get("xshell", 0):
            detail = [l for l in s.read_log("xshell").splitlines() if "] collapsed " in l][:3]
            problems.append(f"shell: {c} collapsed ({'; '.join(detail)})")
        margins("xshell")
        for name in audit_apps(s, problems, **env):
            margins(name)
            n = audit_count(s.read_log(name))
            if n and n > LAYOUT_ALLOW.get(name, 0):
                detail = [l for l in s.read_log(name).splitlines() if "[layout-audit]" in l][:3]
                problems.append(f"{name}: {n} oversized ({'; '.join(detail)})")
            c = collapsed_count(s.read_log(name))
            if c > COLLAPSED_ALLOW.get(name, 0):
                detail = [l for l in s.read_log(name).splitlines() if "] collapsed " in l][:3]
                problems.append(f"{name}: {c} collapsed ({'; '.join(detail)})")
    return problems


def s_contrast(work):
    """Text is readable in both themes: the layout audit's contrast check
    (WCAG ratio >= 3:1 against what is painted behind it) passes for the
    shell and every app, dark and light, and in dark with the Purple and
    Orange accents too (the accent colours selections, links and buttons)."""
    problems = []
    for theme, dark, accent in (("dark", 1, 0), ("light", 0, 0), ("dark-purple", 1, 1), ("dark-orange", 1, 2)):
        with Session(work, f"contrast-{theme}") as s:
            # Setting the theme is the shell's (and Settings'): be the shell, as a
            # headless, non-strict compositor lets a test client.
            c = connect()
            c.send(render_msg(999, SHELL_SURFACE_CREATED))
            recv_render_reply(c)
            c.send(xbus_msg("com.freebsdx.Theme", THEME_SET, struct.pack("<II", dark, accent)))
            time.sleep(0.5)
            c.close()
            s.start("xshell", [os.path.join(base.OUT, "xshell")], FBX_LAYOUT_AUDIT="1")   # (it stays up)
            wait_for(lambda: no_margin(s.read_log("xshell")) is not None, 20, "the shell's layout audit")
            for name in itertools.chain(["xshell"], audit_apps(s, problems)):
                n = low_contrast(s.read_log(name))
                if n > CONTRAST_ALLOW.get((name, theme), 0):
                    detail = [l.split("] ", 1)[1] for l in s.read_log(name).splitlines() if "] low-contrast " in l][:2]
                    problems.append(f"{name} ({theme}): {n} ({'; '.join(detail)})")
    check(not problems, " | ".join(problems))


# How much of one processor core something may use while nothing happens, in percent, where
# that isn't IDLE_LIMIT: an app that shows something moving by itself says so here, with why.
IDLE_LIMIT = 4.0
IDLE_ALLOW = {}
MOVES = ("gpudemo", "scene3d")   # these move all the time, which is what they're for


def processor_seconds():
    """{pid: (name, processor seconds used so far)} of everything this run started."""
    rows = subprocess.run(["ps", "-axww", "-o", "pid=", "-o", "ppid=", "-o", "time=", "-o", "comm="],
                          capture_output=True, text=True).stdout.splitlines()
    parent, used = {}, {}
    for r in rows:
        f = r.split(None, 3)
        if len(f) == 4:
            parts = f[2].replace(",", ".").split(":")           # minutes:seconds.hundredths
            try:
                secs = sum(float(p) * 60 ** i for i, p in enumerate(reversed(parts)))
            except ValueError:
                continue
            parent[f[0]] = f[1]
            used[f[0]] = (os.path.basename(f[3]), secs)
    mine, me = {}, str(os.getpid())
    for pid in used:
        p = pid
        for _ in range(20):
            p = parent.get(p, "")
            if p == me:
                mine[pid] = used[pid]
                break
            if not p or p == "1":
                break
    return mine


def busy_when_idle(span, names=None):
    """{name: percent of a core} over `span` seconds, of this run's processes that were there
    throughout. `names`: {pid: what to call it}, for the apps a scenario started."""
    a = processor_seconds()
    time.sleep(span)
    b = processor_seconds()
    out = {}
    for pid, (comm, secs) in b.items():
        if pid in a:
            name = (names or {}).get(pid, comm)
            out[name] = out.get(name, 0.0) + (secs - a[pid][1]) / span * 100
    return out


def s_idle_load(work):
    """Nothing happens, and the processor is left alone: the desktop with its shell, then every
    app open and untouched, a few at a time. An app that drew every frame for nothing drew 250
    a second and nobody saw (2026-12-27). Whatever is busy gets two more looks before it fails:
    starting takes a while on a loaded machine, and idle means quiet in the end."""
    limit = lambda name: IDLE_ALLOW.get(name, IDLE_LIMIT) * (3 if base.TIME_SCALE > 1 else 1)
    problems, seen = [], {}

    def quiet(what, names=None):
        over = {}
        for look in range(3):
            time.sleep(4 * base.TIME_SCALE)                  # (to settle)
            load = busy_when_idle(4.0, names)
            for n, pct in load.items():
                seen[n if n != "freebsdx" else f"freebsdx, {what}"] = pct
            over = {n: pct for n, pct in load.items() if pct > limit(n)}
            if not over:
                return
        problems.extend(f"{n} uses {pct:.0f}% of a core ({what}; at most {limit(n):.0f}%)" for n, pct in sorted(over.items()))

    with Session(work, "idle-load") as s:
        s.shell()
        quiet("the desktop alone")
        apps = [a for a in built_apps() if a[0] not in MOVES]
        for i in range(0, len(apps), 7):
            group = {}
            for name, path in apps[i:i + 7]:
                group[str(s.start(name, [path]).pid)] = name
            quiet("with " + ", ".join(group.values()), group)
            for p in s.procs[-len(group):]:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                p.wait()
        check(s.procs[0].poll() is None, "the desktop ended")
    top = sorted(seen.items(), key=lambda kv: -kv[1])[:6]
    print("        (busiest: " + ", ".join(f"{n} {pct:.1f}%" for n, pct in top) + ")")
    check(not problems, "; ".join(problems))
