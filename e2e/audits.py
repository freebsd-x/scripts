"""Every app laid out and readable."""

from . import base
from .base import *  # the plumbing, and the modules it imports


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
        for name, path in built_apps():
            p = s.start(name, [path], FBX_LAYOUT_AUDIT="1", **env)
            try:
                wait_for(lambda: audit_count(s.read_log(name)) is not None, 8, f"{name}'s layout audit")
            except Failed:
                pass   # an app that paints no frames (e.g. a GPU demo) has nothing to audit
            else:
                margins(name)
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            p.wait()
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
            targets = [("xshell", os.path.join(base.OUT, "xshell"))] + built_apps()
            for name, path in targets:
                p = s.start(name, [path], FBX_LAYOUT_AUDIT="1")
                try:
                    wait_for(lambda: audit_count(s.read_log(name)) is not None, 20 if name == "xshell" else 8,
                             f"{name}'s layout audit")
                except Failed:
                    pass   # paints no frames (GPU demo): nothing to audit
                if name != "xshell":   # the shell stays up: apps' audits are of their own windows
                    try:
                        os.killpg(p.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    p.wait()
                n = low_contrast(s.read_log(name))
                if n > CONTRAST_ALLOW.get((name, theme), 0):
                    detail = [l.split("] ", 1)[1] for l in s.read_log(name).splitlines() if "] low-contrast " in l][:2]
                    problems.append(f"{name} ({theme}): {n} ({'; '.join(detail)})")
    check(not problems, " | ".join(problems))
