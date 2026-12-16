#!/usr/bin/env python3
"""Presses every control of every app, once, with the mouse, in a headless desktop with
an empty home folder, and lists the ones that do nothing, that the desktop refuses, or
that end or hang the app.

    scripts/click-test.py [APP ...]        all apps, or those named
    scripts/click-test.py --expect         fail on what isn't in EXPECTED (for CI)

A press does something if what the app shows changes, or its picture does (more than it
does by itself), or it asks the desktop for something. Apps in HELD could change this
computer (its sound, network, programs, disks) even from an empty home: once they've
loaded, what they ask for is written down and not sent.
"""
import argparse, importlib.util, os, re, signal, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("e2e", os.path.join(HERE, "headless-e2e.py"))
e2e = importlib.util.module_from_spec(spec)
spec.loader.exec_module(e2e)

HELD = {"settings", "taskmanager", "appmanager", "diskmanager", "fontmanager"}
# The web's pages aren't controls of ours; the demos have none.
SKIP = {"browser", "demoapp", "gpudemo", "xweb_browser"}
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
}

base = lambda name: name[:-4] if name.endswith("_app") else name


class Gone(Exception):
    """The app ended, or stopped answering."""


class Driven:
    """One start of an app, read through its [ui-dump]."""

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

    def alive(self):
        if self.p.poll() is not None:
            raise Gone(f"ended ({self.p.returncode})")

    def dump(self):
        """What it shows: (texts, [(key, centre, visible)]); a key names a control."""
        self.alive()
        before = self.log().count("[ui-dump] end")
        os.kill(self.p.pid, signal.SIGUSR1)
        end = time.time() + 8
        while self.log().count("[ui-dump] end") <= before:
            self.alive()
            if time.time() > end:
                raise Gone("stopped answering")
            time.sleep(0.05)
        block = self.log().rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
        texts, controls, seen = [], [], {}
        for line in block.splitlines():
            m = re.match(r"\[ui-dump\] control (-?\d+),(-?\d+),(\d+)x(\d+) (in|out) ([^|]*)\|([^|]*)\|(.*)", line)
            if m:
                x, y, w, h = (int(v) for v in m.groups()[:4])
                role, value, label = m.group(6), m.group(7), m.group(8)
                n = seen[(role, label)] = seen.get((role, label), 0) + 1
                controls.append(((role, label, n), (x + w // 2, y + h // 2), m.group(5) == "in"))
                texts.append((x, y, role, value, label))
            elif "pointer" not in line:
                texts.append(line)
        return texts, controls

    def calls(self):
        # (Painting, the pointer's shape and titles aren't an answer to a press.)
        return [c for c in re.findall(r"\[ui-call\] (\S+ 0x\w+)", self.log())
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
    if now != texts:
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
                for _ in range(len(controls) + 1):
                    if visible or time.time() > until:
                        break
                    d.keys.press(15)                 # Tab: brings the focused one into view
                    _, controls = d.dump()
                    hit = [c for c in controls if c[0] == key]
                    if not hit:
                        break
                    at, visible = hit[0][1], hit[0][2]
                if not visible:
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
    return [os.path.join(home, f) for f in {"texteditor": ["note.txt"], "imageviewer": ["red.png"], "archive": ["things.tar"],
                                            "videoplayer": ["clip.mp4"], "musicplayer": ["tone.flac"]}.get(base(name), [])]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("apps", nargs="*")
    ap.add_argument("--expect", action="store_true")
    ap.add_argument("--out", metavar="DIR")
    a = ap.parse_args()
    if a.out:
        e2e.OUT = os.path.abspath(a.out)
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
        for name, path in e2e.built_apps():
            if base(name) in SKIP or (a.apps and base(name) not in a.apps and name not in a.apps):
                continue
            t0 = time.time()
            granted = os.path.join(work, name, "home", ".freebsdx", "app-permissions")
            os.makedirs(os.path.dirname(granted), exist_ok=True)
            with open(granted, "w") as f:
                f.write("com.freebsdx.camera - 1 - - - -\n")   # (there's no shell here to ask; read as it starts)
            with e2e.Session(work, name) as s:
                done, found = walk(s, name, path, prepare)
            print(f"\n== {name}: {len(done)} controls, {time.time() - t0:.0f} s")
            for (role, label, n), what in done.items():
                line = f"  {what:<14.60} {role} \"{label}\"" + (f" #{n}" if n > 1 else "")
                print(line)
                if not label and role != "TextArea":
                    print("                 (it has no name for the screen reader)")
                if what.isupper() or what.startswith(("REFUSED", "ENDED")):
                    if (base(name), label) not in EXPECTED:
                        bad.append(f"{name}: {line.strip()}")
            bad += [f"{name}: {f}" for f in found]
            sys.stdout.flush()
    print(f"\n{len(bad)} to look at" + "".join("\n  " + b for b in bad))
    return 1 if bad and a.expect else 0


if __name__ == "__main__":
    sys.exit(main())
