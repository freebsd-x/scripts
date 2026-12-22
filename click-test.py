#!/usr/bin/env python3
"""Presses every control of every app, once, with the mouse, in a headless desktop with
an empty home folder, and lists the ones that do nothing, that the desktop refuses, or
that end or hang the app. "desktop" is the desktop itself: its taskbar and each panel
("desktop:search" is that one).

    scripts/click-test.py [APP ...]        all apps and the desktop, or those named
    scripts/click-test.py --expect         fail on what isn't in EXPECTED (for CI)

A press does something if what the app shows changes, or its picture does (more than it
does by itself), or it asks the desktop for something. Apps in HELD could change this
computer (its sound, network, programs, disks) even from an empty home: once they've
loaded, what they ask for is written down and not sent. So is all the desktop asks for,
and the programs it would start.
"""
import argparse, importlib.util, os, re, signal, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("e2e", os.path.join(HERE, "headless-e2e.py"))
e2e = importlib.util.module_from_spec(spec)
spec.loader.exec_module(e2e)

HELD = {"settings", "taskmanager", "appmanager", "diskmanager", "fontmanager"}
# The web's pages aren't controls of ours; the demos have none.
SKIP = {"browser", "demoapp", "gpudemo", "xweb_browser"}
# An app of many pages: each by itself, as "settings_app@power".
PAGES = {"settings": ["network", "display", "appearance", "sound", "notifications", "power", "lock", "mouse", "keyboard", "time", "apps",
                      "permissions", "storage", "accessibility", "remote", "system"]}
MAX_PRESSES, MAX_STARTS = 90, 12
MAX_SECONDS = 480          # (a list that keeps changing, as of processes, has no end)
# (app, control) that rightly does nothing here, and why.
EXPECTED = {
    ("calculator", "delete"): "nothing typed",
    ("calendar", "Month"): "it shows the month",
    ("colorpicker", "#408080"): "it's that colour",
    ("contacts", "No name"): "it's the one shown",
    ("mail", "📥, INBOX"): "it's the one open",
    ("texteditor", "New"): "it is new",
    ("texteditor", "‹"): "nothing to find",
    ("texteditor", "›"): "nothing to find",
    ("camera", "<"): "one camera",
    ("camera", ">"): "one camera",
    ("imageviewer", "Actual size"): "it is",
    ("maps", "Search"): "nothing to search for",
    ("musicplayer", "Next track"): "one track",
    ("pdfviewer", "Previous page"): "no document",
    ("pdfviewer", "Next page"): "no document",
    ("pdfviewer", "Previous match"): "no document",
    ("pdfviewer", "Next match"): "no document",
    ("settings", "Connect"): "no network chosen",
    ("settings", "−"): "at its least",
    ("desktop: notifications", "Clear All"): "no notifications",
    ("desktop: notifications", "+ Add"): "nothing typed",
    ("desktop: notifications", "Clear"): "nothing there",
    ("desktop: notifications", "Reset"): "nothing counted yet",
    ("desktop: notifications", "Set"): "nothing typed",
    ("desktop: notifications", "Copy Support ID"): "no licence",
    ("desktop: notifications", "Copy"): "empty slots",
    ("desktop: notifications", "SMB"): "it's the one chosen",
    ("desktop: clipboard", "lower"): "its message shows already",
    ("desktop: clipboard", "Title"): "its message shows already",
    ("desktop: quick note", "New"): "it is new",
    ("desktop: quick settings", "120"): "not this screen's",
    ("desktop: quick settings", "144"): "not this screen's",
    ("desktop: quick settings", "240"): "not this screen's",
    ("desktop: quick settings", "Work"): "it's the one chosen",
}

# The desktop's panels: how each is opened (an InputEventType, or the taskbar control).
PANELS = {"taskbar": None, "search": 6, "notifications": 7, "clipboard": 37, "colour picker": 38,
          "shortcuts": 44, "quick note": 45, "quick settings": "🔊", "launcher": 0, "calendar": -1, "keyboard": "⌨"}
MAX_PANEL_PRESSES = 500

base = lambda name: name.split("@")[0].removesuffix("_app")


class Gone(Exception):
    """The app ended, or stopped answering."""


class Driven:
    """One start of an app, read through its [ui-dump]."""
    moving = frozenset()     # places whose text changes by itself

    def __init__(self, s, name, path, prepare):
        self.s, self.name = s, name
        self.p = s.start(name, [path] + prepare(s, name), FBX_UI_DUMP="1", FBX_UI_HOLD="1")
        e2e.wait_for(lambda: "Painting frame" in s.read_log(name), 15, f"{name} to paint")
        time.sleep(2.0)
        if base(name) in HELD:
            os.kill(self.p.pid, signal.SIGUSR2)
        self.ptr = e2e.Pointer()
        self.keys = e2e.Keys()
        self.ptr.to(960, 540)
        time.sleep(0.5)
        self.dump()
        m = re.findall(r"\[ui-dump\] pointer (\d+),(\d+)", s.read_log(name))
        self.ox, self.oy = 960 - int(m[-1][0]), 540 - int(m[-1][1])

    def log(self):
        return self.s.read_log(self.name)

    def path(self):
        return os.path.join(self.s.logs, self.name + ".log")

    def since(self, at):
        """What it has written from there on (the whole grows to a hundred megabytes)."""
        with open(self.path(), "rb") as f:
            f.seek(at)
            return f.read()

    told_to, told_so_far = 0, ()

    def told(self, pattern):
        """All the matches in its log so far (read once, up to the last whole line)."""
        new = self.since(self.told_to)
        new = new[:new.rfind(b"\n") + 1]
        self.told_to += len(new)
        self.told_so_far = [*self.told_so_far, *re.findall(pattern, new.decode("utf-8", "replace"))]
        return self.told_so_far

    def alive(self):
        if self.p.poll() is not None:
            raise Gone(f"ended ({self.p.returncode})")

    def dump(self):
        """What it shows: (texts, [(key, centre, visible)]); a key names a control."""
        self.alive()
        start = os.path.getsize(self.path())
        os.kill(self.p.pid, signal.SIGUSR1)
        end = time.time() + 8
        while "[ui-dump] end" not in (new := self.since(start).decode("utf-8", "replace")):
            self.alive()
            if time.time() > end:
                raise Gone("stopped answering")
            time.sleep(0.05)
        block = new.split("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
        texts, controls, seen = [], [], {}
        for line in block.splitlines():
            m = re.match(r"\[ui-dump\] control (-?\d+),(-?\d+),(\d+)x(\d+) (in|out) ([^|]*)\|([^|]*)\|(.*)", line)
            if m:
                x, y, w, h = (int(v) for v in m.groups()[:4])
                role, value, label = m.group(6), m.group(7), m.group(8)
                label = re.sub(r"\d+:\d\d( [AP]M)?", "0:00", re.sub(r"\d+%", "0%", label))   # (a clock, a battery: one control)
                n = seen[(role, label)] = seen.get((role, label), 0) + 1
                controls.append(((role, label, n), (x + w // 2, y + h // 2), m.group(5) == "in"))
                texts.append((x, y, role, value, label))
            elif "pointer" not in line:
                texts.append(line)
        return texts, controls

    def reveal(self, key, controls):
        """Bring a control that is out of view into it: where it is then, or None."""
        for _ in range(len(controls) + 1):
            self.keys.press(15)                 # Tab: brings the focused one into view
            _, controls = self.dump()
            hit = [c for c in controls if c[0] == key]
            if not hit:
                return None
            if hit[0][2]:
                return hit[0][1]
        return None

    def calls(self):
        # (Painting, the pointer's shape and titles aren't an answer to a press.)
        return [c for c in self.told(r"\[ui-call\] (\S+ 0x\w+)")
                if not c.startswith(("com.freebsdx.Window", "com.freebsdx.Accessibility", "com.freebsdx.Cursor"))]

    def picture(self):
        ppm = os.path.join(self.s.logs, "now.ppm")
        subprocess.run([os.path.join(e2e.OUT, "freebsdx-headless-capture"), ppm], env=self.s.env(),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        return open(ppm, "rb").read()[::53]

    def close(self):
        self.ptr.close()
        self.keys.close()
        if self.p.poll() is None:
            try:
                os.killpg(self.p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.p.wait()


def place(text):
    """Where a line of the dump is."""
    return text[:2] if isinstance(text, tuple) else tuple(text.split(" ", 2)[1:2])


class Desktop(Driven):
    """The shell, with one of its panels open. It fills the screen; what it asks for on
    its timers doesn't count as an answer to a press, nor does its clock."""

    def __init__(self, s):
        self.s, self.name, self.ox, self.oy, self.panel = s, "xshell", 0, 0, None
        self.p = s.start("xshell", [os.path.join(e2e.OUT, "xshell")], FBX_UI_DUMP="1", FBX_UI_HOLD="1")
        e2e.wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
        time.sleep(8.0)                      # its lists load page by page
        os.kill(self.p.pid, signal.SIGUSR2)
        self.ptr, self.keys = e2e.Pointer(), e2e.Keys()
        self.ptr.to(960, 540)
        time.sleep(0.5)
        self.moving = set()
        self.bar = {c[0] for c in self.dump()[1]}

    def settle(self, seconds):
        """Learn what changes by itself."""
        a = self.dump()[0]
        for _ in range(seconds):
            time.sleep(1)
            b = self.dump()[0]
            self.moving |= {place(x) for x in set(a) ^ set(b)}
            a = b

    def mine(self):
        """The open panel's controls (the taskbar's, if none is)."""
        return [c for c in self.dump()[1] if (c[0] in self.bar) == (self.panel == "taskbar")]

    def open(self, panel):
        """Close what is open, and open `panel`."""
        self.panel = panel
        how = PANELS[panel]
        for _ in range(4):
            if not self.still_open():
                break
            self.keys.press(1)               # Esc
            time.sleep(0.4)
        if isinstance(how, int) and how > 0:
            self.ptr._inject(how, 0, 0)
        elif how is not None:
            bar = [c for c in self.dump()[1] if c[0] in self.bar]
            hit = [c for c in bar if c[0][1] == how] if isinstance(how, str) else [sorted(bar, key=lambda c: c[1][0])[how]]
            if not hit:
                raise Gone(f"has no {how} in its taskbar")
            self.ptr.click(*hit[0][1])
        time.sleep(1.2)
        if how is not None and not self.mine():
            raise Gone(f"didn't open {panel}")

    def still_open(self):
        return any(c[0] not in self.bar for c in self.dump()[1])

    def reveal(self, key, controls):
        per, was = 600.0, None
        for tries in range(25):
            hit = [c for c in self.dump()[1] if c[0] == key]
            if not hit:
                return None
            (x, y), seen = hit[0][1], hit[0][2]
            if seen:
                return x, y
            near = [c[1] for c in self.mine() if c[2] and abs(c[1][0] - x) < 320]
            if not near or tries > 3 and y == was:
                return None
            middle = sum(p[1] for p in near) // len(near)
            was = y
            # (Down is positive. The first turns tell how far one goes.)
            turn = max(-400, min(400, round((y - middle) / per))) or (1 if y > middle else -1)
            self.ptr.wheel(x, middle, turn)
            time.sleep(0.6)                      # it glides
            now = [c[1][1] for c in self.dump()[1] if c[0] == key]
            if now and now[0] != y:
                per = max(1.0, abs((y - now[0]) / turn))
        return None

    def calls(self):
        return [c for c in self.told(r"\[ui-call\] (.+?) pressed") if not c.startswith("com.freebsdx.Shell ")]


def walk_desktop(s, panel):
    done, found, starts = {}, [], 0
    d = None
    try:
        while starts < 6 and len(done) < MAX_PANEL_PRESSES:
            try:
                if d is None:
                    starts += 1
                    d = Desktop(s)
                    d.settle(5)
                    d.open(panel)
                    d.settle(2)
                todo = [c for c in d.mine() if c[0] not in done]
                if not todo or not d.still_open():
                    d.open(panel)            # a press closed it, or opened something over it
                    todo = [c for c in d.mine() if c[0] not in done]
                    if not todo:
                        break
                key, at, visible = next((c for c in todo if c[2]), todo[0])
                if not visible:
                    at = d.reveal(key, todo)
                if not at:
                    done[key] = "OUT OF REACH"
                    continue
                done[key] = "?"
                done[key] = press(d, key, at) or "NOTHING"
                print(f"{len(done)} of {len(todo) + len(done) - 1}: {key[1]}: {done[key]:.60}", file=sys.stderr, flush=True)
                if panel == "taskbar":
                    d.open(panel)            # (shut what it opened)
            except Gone as e:
                k = next((k for k, v in done.items() if v == "?"), None)
                if k:
                    done[k] = "ENDED THE DESKTOP: " + str(e)
                else:
                    found.append(str(e))
                if d:
                    d.close()
                    if "didn't open" in str(e) or "has no" in str(e):
                        d = None
                        break
                d = None
    finally:
        if d:
            d.close()
    return done, found


def differs(a, b):
    return {i for i, (x, y) in enumerate(zip(a, b)) if x != y}


def press(d, key, at):
    """What pressing it did, or None for nothing."""
    d.ptr.to(d.ox + at[0], d.oy + at[1])       # (the pointer over it may light it up)
    time.sleep(0.5)
    texts, calls = d.dump()[0], d.calls()
    denied = d.s.read_log("compositor").count("DENIED")
    first = d.picture()
    time.sleep(0.4)
    still = d.picture()
    d.ptr.click(d.ox + at[0], d.oy + at[1])
    time.sleep(0.7)
    d.alive()
    now = d.dump()[0]
    if d.s.read_log("compositor").count("DENIED") > denied:
        return "REFUSED " + re.findall(r".*DENIED.*", d.s.read_log("compositor"))[-1].strip()
    made = d.calls()[len(calls):]
    if made:
        return "asked " + ", ".join(sorted(set(made)))
    still_there = lambda ts: [x for x in ts if place(x) not in d.moving]
    if still_there(now) != still_there(texts):
        return "changed"
    # Its picture: more than what changes by itself (a caret, a clock).
    if len(differs(still, d.picture()) - differs(first, still)) > 10:              # (a caret is 2)
        return "looks different"
    return None


def walk(s, name, path, prepare):
    done, found, starts = {}, [], 0
    d = None
    left_before = None
    until = time.time() + MAX_SECONDS
    try:
        while time.time() < until and starts < MAX_STARTS and len(done) < MAX_PRESSES:
            if d is None:
                starts += 1
                d = Driven(s, name, path, prepare)
            try:
                _, controls = d.dump()
                todo = [c for c in controls if c[0] not in done]
                if not todo:
                    # Nothing new here: what a press opened may hide the rest.
                    d.close()
                    d = None
                    if left_before == len(done):
                        break
                    left_before = len(done)
                    continue
                key, at, visible = next((c for c in todo if c[2]), todo[0])
                if not visible:
                    at = d.reveal(key, controls)
                if not at:
                    done[key] = "OUT OF REACH"
                    continue
                done[key] = "?"
                done[key] = press(d, key, at)
                if not done[key]:
                    d.keys.press(1)                  # Esc: a popup may be over it
                    time.sleep(0.4)
                    hit = [c for c in d.dump()[1] if c[0] == key and c[2]]
                    done[key] = (press(d, key, hit[0][1]) if hit else None) or "NOTHING"
            except Gone as e:
                if done and "?" in done.values():
                    k = next(k for k, v in done.items() if v == "?")
                    done[k] = "ENDED THE APP: " + str(e)
                else:
                    found.append(str(e))
                d.close()
                d = None
    finally:
        if d:
            d.close()
    return done, found


def prepare(s, name):
    """Something to work on, so that buttons have what they act on."""
    home = s.home
    note = os.path.join(home, "note.txt")
    if not os.path.exists(note):
        with open(note, "w") as f:
            f.write("one\ntwo\nthree\n")
        os.makedirs(os.path.join(home, "Documents"), exist_ok=True)
        e2e.write_png(os.path.join(home, "red.png"), 64, 48, (0xc0, 0x20, 0x20))
        e2e.write_png(os.path.join(home, "blue.png"), 64, 48, (0x20, 0x20, 0xc0))
        subprocess.run(["tar", "-cf", os.path.join(home, "things.tar"), "-C", home, "note.txt", "red.png"], check=False)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
                        "-f", "lavfi", "-i", "sine", "-t", "20", "-pix_fmt", "yuv420p", os.path.join(home, "clip.mp4")], check=False)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i", "sine", "-t", "20",
                        os.path.join(home, "tone.flac")], check=False)
    if "@" in name:
        return ["--open", name.split("@")[1]]
    return [os.path.join(home, f) for f in {"texteditor": ["note.txt"], "imageviewer": ["red.png"], "archive": ["things.tar"],
                                            "videoplayer": ["clip.mp4"], "musicplayer": ["tone.flac"]}.get(base(name), [])]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("apps", nargs="*")
    ap.add_argument("--expect", action="store_true")
    ap.add_argument("--out", metavar="DIR")
    a = ap.parse_args()
    if a.out:
        e2e.base.OUT = os.path.abspath(a.out)   # (read live by the e2e plumbing)
    if busy := e2e.live_session():
        print(f"refusing to run: {busy}", file=sys.stderr)
        return 2
    if not os.access(os.path.join(e2e.OUT, "freebsdx-headless-capture"), os.X_OK):
        print(f"{e2e.OUT} isn't built", file=sys.stderr)
        return 2
    os.environ["SHELL"] = "/bin/sh"
    os.environ["FBX_TEST_CAMERA"] = "1"
    bad = []
    with tempfile.TemporaryDirectory(prefix="fbx-click-") as work:
        def report(name, done, found, t0):
            print(f"\n== {name}: {len(done)} controls, {time.time() - t0:.0f} s")
            for (role, label, n), what in done.items():
                line = f"  {what:<14.60} {role} \"{label}\"" + (f" #{n}" if n > 1 else "")
                print(line)
                if not label and role != "TextArea":
                    print("                 (it has no name for the screen reader)")
                if what.isupper() or what.startswith(("REFUSED", "ENDED")):
                    if (base(name), label) not in EXPECTED:
                        bad.append(f"{name}: {line.strip()}")
            bad.extend(f"{name}: {f}" for f in found)
            sys.stdout.flush()
        for panel in PANELS:
            if a.apps and not {"desktop", "desktop:" + panel} & set(a.apps):
                continue
            t0 = time.time()
            with e2e.Session(work, "desktop-" + panel.replace(" ", "-")) as s:
                prepare(s, "desktop")
                done, found = walk_desktop(s, panel)
            report("desktop: " + panel, done, found, t0)
        started = [(n + p, path) for n, path in e2e.built_apps() for p in (["@" + x for x in PAGES[base(n)]] if base(n) in PAGES else [""])]
        for name, path in started:
            if base(name) in SKIP or (a.apps and base(name) not in a.apps and name not in a.apps and name.split("@")[0] not in a.apps):
                continue
            t0 = time.time()
            granted = e2e.data_of(os.path.join(work, name, "home"), "desktop", "app-permissions")
            os.makedirs(os.path.dirname(granted), exist_ok=True)
            with open(granted, "w") as f:
                f.write("com.freebsdx.camera - 1 - - - -\n")   # (there's no shell here to ask; read as it starts)
            with e2e.Session(work, name) as s:
                done, found = walk(s, name, path, prepare)
            report(name, done, found, t0)
    print(f"\n{len(bad)} to look at" + "".join("\n  " + b for b in bad))
    return 1 if bad and a.expect else 0


if __name__ == "__main__":
    sys.exit(main())
