"""Windows: their frames, buttons, sizes, snapping, pictures and the shell's own health."""

import types

from . import base
from .base import *  # the plumbing, and the modules it imports
from .fakes import *


def s_window_chrome(work):
    """Window chrome is drawn in its own colours (the solid shader once read each
    colour 8 bytes late, painting a bright green band across every title bar)."""
    with Session(work, "window-chrome") as s:
        calc = AppDriver(s, "calculator")
        ppm = os.path.join(s.logs, "chrome.ppm")
        subprocess.run([os.path.join(base.OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * base.TIME_SCALE)
        with open(ppm, "rb") as f:
            _, dims, _, rgb = f.read().split(b"\n", 3)
        w, h = map(int, dims.split())
        green = 0
        for i in range(0, w * h * 3, 3):
            if rgb[i + 1] > 180 and rgb[i] < 110 and rgb[i + 2] < 110:
                green += 1
        calc.close()
        check(green < 2000, f"{green} bright green pixels on screen")


def s_capture(work):
    """Print Screen: the bar, a picture of the whole screen, of a window and of an area,
    without the bar in it; deleted, or drawn on in Image Viewer; a video, stopped from the
    taskbar; no bar and no recording once the screen is locked."""
    with Session(work, "capture") as s:
        bar = MouseDriver(s, "xshell")
        notes = s.start("notes", [os.path.join(base.OUT, "notes")])
        time.sleep(3 * base.TIME_SCALE)
        pictures = lambda: sorted(glob.glob(os.path.join(s.home, "Pictures", "Screenshots", "*.png")), key=os.path.getmtime)
        videos = lambda: glob.glob(os.path.join(s.home, "Videos", "Captures", "*"))

        def send(typ, a=0, b=0):
            """What comes of it is waited for by whoever sends it."""
            bar.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, typ, a, b, 0, 0)))
            time.sleep(0.05 * base.TIME_SCALE)

        def shows(what):
            wait_for(lambda: what in bar.texts(), 8, f"{what!r} in {bar.texts()[:30]}")

        def rgb(path):
            p = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
            return p.stdout

        def size(path):
            return struct.unpack(">II", open(path, "rb").read(24)[16:24])

        def taken(n):
            wait_for(lambda: len(pictures()) == n, 10, f"picture {n}")
            shows("Picture taken")
            return pictures()[-1]

        # Enter takes the whole screen, as it was without the bar.
        ppm = os.path.join(s.logs, "before.ppm")
        subprocess.run([os.path.join(base.OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * base.TIME_SCALE)
        before = open(ppm, "rb").read().split(b"\n", 3)[3]
        send(35)
        shows("Take Picture")
        send(2, 28, 1); send(2, 28, 0)
        whole = taken(1)
        check(size(whole) == (1920, 1080), f"the picture is {size(whole)}")
        got = rgb(whole)
        row = lambda data, y: data[(y * 1920 + 600) * 3:(y * 1920 + 1300) * 3]
        check(all(row(got, y) == row(before, y) for y in range(860, 980, 20)), "the bar is in the picture")

        # Deleted from its preview.
        bar.press("Delete")
        shows("Delete this picture?")
        check(pictures(), "deleted before it was said yes to")
        dialog_cancel(bar)
        time.sleep(0.8 * base.TIME_SCALE)
        check(len(pictures()) == 1, "deleted after Cancel")
        send(35)
        bar.press("Take Picture")
        taken(2)
        bar.press("Delete")
        shows("Delete this picture?")
        bar.press("Delete")
        wait_for(lambda: len(pictures()) == 1, 8, "Delete to delete it")
        check(pictures() == [whole], "another picture than the one shown was deleted")
        os.unlink(whole)

        # Esc leaves; nothing is taken.
        send(35)
        shows("Take Picture")
        send(2, 1, 1); send(2, 1, 0)
        wait_for(lambda: "Take Picture" not in bar.texts(), 5, "Esc to leave the bar")
        check(not pictures(), "Esc took a picture")

        # An area, drawn over the windows.
        send(36)
        shows("Drag over the part you want")
        bar.ptr.drag(500, 300, 320, 200, steps=8)
        shows("320 × 200")
        bar.press("Take Picture")
        area = taken(1)
        check(size(area) == (320, 200), f"the area is {size(area)}")
        check(rgb(area)[:960] == got[(300 * 1920 + 500) * 3:(300 * 1920 + 820) * 3], "the area isn't what was there")

        # A window, by its picture.
        send(35)
        bar.press("Window")
        shows("Choose a window")
        bar.press("Take Picture")
        window = taken(2)
        w, h = size(window)
        check(200 < w < 1800 and 150 < h < 1070, f"the window's picture is {w}×{h}")

        # Drawn on: Image Viewer comes with its tools.
        bar.press("Mark Up")
        wait_for(lambda: session_pids("imageviewer", exact=True), 15, "Image Viewer to start")
        time.sleep(3 * base.TIME_SCALE)
        for pid in session_pids("imageviewer", exact=True):
            os.kill(int(pid), signal.SIGTERM)
        check(len(pictures()) == 2, "marking up changed the pictures there are")

        # A video: what's on the screen, until Stop in the taskbar.
        send(35)
        bar.press("Video")
        shows("Start Recording")
        # With the microphone (the desktop's): its switch, left of its name.
        mx, my = [(x, y) for x, y, t in bar.screen() if t.strip() == "Microphone"][0]
        bar.ptr.click(bar.ox + mx - 30, bar.oy + my + 8)
        time.sleep(0.4 * base.TIME_SCALE)
        bar.press("Start Recording")
        stop = lambda t: t.startswith("●") and t.endswith("Stop")
        wait_for(lambda: any(stop(t) for t in bar.texts()), 10, "the mark of a recording")
        check("[mic] Screen recording records from" in s.read_log("compositor"),
              "the recording didn't take the desktop's microphone")
        for x in range(8):
            bar.ptr.to(600 + x * 40, 500)
            time.sleep(0.5 * base.TIME_SCALE)
        bar.press(stop)
        wait_for(lambda: not any(stop(t) or t.startswith("Saving") for t in bar.texts()), 20, "the recording to end")
        check(len(videos()) == 1 and videos()[0].endswith(".mp4"), f"videos: {videos()}")
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration", "-of", "default=nw=1:nk=1", videos()[0]],
                               capture_output=True, stdin=subprocess.DEVNULL, text=True, timeout=30).stdout.split()
        check("video" in probe and "1920" in probe and "audio" in probe, f"the video has {probe}")
        check(float(probe[-1]) > 2.5, f"the video lasts {probe[-1]} s")

        # Locked: the recording ends by itself, and Print Screen does nothing.
        send(35)
        bar.press("Video")
        bar.press("Start Recording")
        wait_for(lambda: any(stop(t) for t in bar.texts()), 10, "the second recording")
        time.sleep(3 * base.TIME_SCALE)
        for down in (1, 0):                                   # Super+L
            bar.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 38, down, 8, 0)))
        wait_for(lambda: "Screen locked" in s.read_log("compositor"), 10, "the screen to lock")
        wait_for(lambda: not any(stop(t) or t.startswith("Saving") for t in bar.texts()), 20, "the recording to end when the screen locks")
        check(len(videos()) == 2, f"videos: {videos()}")
        send(35)
        time.sleep(0.7 * base.TIME_SCALE)                     # (what mustn't come can't be waited for)
        check("Take Picture" not in bar.texts(), "the bar came while the screen is locked")
        check(len(pictures()) == 2, "a picture was taken of the locked screen")
        check(notes.poll() is None, "Notes is gone")
        bar.close()


def s_next_window(work):
    """When the window in use is put away or ends, what's typed goes to the one that's in
    front then. (It went nowhere until that was clicked.)"""
    with Session(work, "next-window") as s:
        ed = MouseDriver(s, "texteditor")
        notes = MouseDriver(s, "notes")
        shown = lambda: "".join(ed.texts())
        w, _ = notes.size()
        notes.ptr.click(notes.ox + w - 115, notes.oy - 14)    # its minimize button
        time.sleep(1.0 * base.TIME_SCALE)
        ed.type("abc")
        wait_for(lambda: "abc" in shown(), 5, "what's typed to go to the window left in front")
        clock = AppDriver(s, "clock")
        time.sleep(1.0 * base.TIME_SCALE)
        clock.p.kill()                                        # (a window that ends with its app)
        clock.p.wait()
        time.sleep(1.0 * base.TIME_SCALE)
        ed.type("xyz")
        wait_for(lambda: "xyz" in shown(), 5, "what's typed to go to the window that's left")


def s_maximize_bar(work):
    """A maximized window reaches down to the taskbar: no stripe of the desktop's picture is
    left between its bottom edge and the bar."""
    with Session(work, "maximize-bar") as s:
        def column(x):
            ppm = os.path.join(s.logs, "maximized.ppm")
            subprocess.run([os.path.join(base.OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * base.TIME_SCALE)
            head, dims, _, rgb = open(ppm, "rb").read().split(b"\n", 3)
            w, h = (int(v) for v in dims.split())
            return h, [tuple(rgb[(y * w + x) * 3:(y * w + x) * 3 + 3]) for y in range(h)]
        sh = MouseDriver(s, "xshell")
        d = MouseDriver(s, "settings_app")
        before = d.size()
        d.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 15, 0, 0, 8, 0)))   # (SnapWindow: maximized)
        until(lambda: d.screen() and d.size()[1] > before[1], 5)
        check(d.size()[1] > before[1], f"maximized: still {d.size()}")
        time.sleep(1.0 * base.TIME_SCALE)                                     # (its animation)
        h, col = column(300)                                                  # (a column with no button in the bar)
        fill = col[h - 2]                                                     # the bar's colour
        d.locate((960, 500))                                                  # (where it is now, maximized)
        last = d.oy + d.size()[1] - 1                                         # the window's last row, as the app draws it
        top = min(y for y in range(h // 2, h) if all(max(abs(p - q) for p, q in zip(c, fill)) <= 2 for c in col[y:h - 1]))   # the bar's first (shaded, by a step or so)
        check(top <= last + 1, f"a stripe of {top - last - 1} px between the window (to row {last}) and the bar (from row {top}): "
                               + " ".join(f"{y}:{col[y][0]:02x}{col[y][1]:02x}{col[y][2]:02x}" for y in range(last, top + 1)))


def s_snap(work):
    """Snap layouts and snap assist (#38): pointing at a window's maximize button for a
    moment shows the layouts; a zone clicked puts the window there and snap assist offers
    the others for the rest; the one chosen fills it; the taskbar shows the two as one and a
    click there brings both back; the line between them moves for both; Super+Z, the arrows
    and Enter choose from the keyboard, Esc puts snap assist away; Settings > Multitasking
    switches the panel off."""
    HALF_LEFT, HALF_RIGHT = "Two halves, part 1 of 2", "Two halves, part 2 of 2"
    ASKS = "Choose a window to put here"
    with Session(work, "snap") as s:
        shots = 0

        def pixel(x, y):
            nonlocal shots
            shots += 1
            ppm = os.path.join(s.logs, f"snap-{shots:03}.ppm")
            subprocess.run([os.path.join(base.OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * base.TIME_SCALE)
            head, dims, _, rgb = open(ppm, "rb").read().split(b"\n", 3)
            w = int(dims.split()[0])
            return tuple(rgb[(y * w + x) * 3:(y * w + x) * 3 + 3])

        sh = MouseDriver(s, "xshell")

        def controls():
            sh.screen()
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
            return [(int(x) + int(w) // 2, int(y) + int(h) // 2, rest.split("|")[-1])
                    for x, y, w, h, rest in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block)]

        def zone(label):
            hits = [(x, y) for x, y, l in controls() if l == label]
            return hits[0] if hits else None

        c = connect()

        def ev(t, a=0, b=0):
            c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, t, a, b, 0, 0)))
            time.sleep(0.15 * base.TIME_SCALE)

        def key(code):
            ev(2, code, 1)
            ev(2, code, 0)
            time.sleep(0.3 * base.TIME_SCALE)

        ed = MouseDriver(s, "texteditor")
        notes = MouseDriver(s, "notes")
        ptr = ed.ptr

        # Pointed at, the maximize button shows the layouts; one clicked is where it goes.
        ptr.click(ed.ox + 200, ed.oy - 14)                 # (to the front)
        time.sleep(0.8 * base.TIME_SCALE)
        w, _ = ed.size()
        ptr.to(ed.ox + w - 69, ed.oy - 14)
        wait_for(lambda: zone(HALF_LEFT), 6, "the snap layouts under the maximize button")
        ptr.click(*zone(HALF_LEFT))
        check(ed.locate_until((300, 500), (0, 28)), f"the left half: its content is at {ed.ox}, {ed.oy}")   # (it glides there)

        # Snap assist: the others, for the right half.
        wait_for(lambda: ASKS in sh.texts(), 6, "snap assist for the rest of the screen")
        offered = [(x, y, l) for x, y, l in controls() if x > 960 and 40 < y < 1000 and l]
        check(offered, f"snap assist offers nothing: {controls()[:40]}")
        ptr.click(offered[0][0], offered[0][1])
        check(notes.locate_until((1500, 500), (960, 28)), f"the right half: its content is at {notes.ox}, {notes.oy}")
        wait_for(lambda: ASKS not in sh.texts(), 6, "snap assist to go once the screen is full")

        # The taskbar shows the two as one; a click there brings both back.
        ptr.to(960, 500)
        looks = pixel(300, 500)
        ptr.click(960 - 115, 14)                           # the editor's minimize button
        time.sleep(1.5 * base.TIME_SCALE)                  # (until it has gone down, too)
        check(pixel(300, 500) != looks, "the editor wasn't minimized")
        # (Its button on the taskbar: where it is, after the weather's, #40.)
        icon = [(x, y) for x, y, l in controls() if l.startswith(("Text Editor", "Notes")) and y > 1000]
        check(icon, f"no button on the taskbar: {[l for _, _, l in controls()][:40]}")
        ptr.to(*icon[0])
        wait_for(lambda: any(l.startswith("Snapped together:") for _, _, l in controls()), 6, "the snapped group's picture over the taskbar")
        at = [(x, y) for x, y, l in controls() if l.startswith("Snapped together:")][0]
        ptr.click(*at)
        time.sleep(1.5 * base.TIME_SCALE)
        ptr.to(960, 500)
        wait_for(lambda: pixel(300, 500) == looks, 6, "the editor back beside the notes")

        # The line between them moves for both.
        ptr.drag(960, 500, 200, 0, steps=10)
        notes.locate_until((1700, 500), (1160, 28))
        ed.locate((300, 500))
        check(notes.ox == 1160, f"the notes' left edge didn't follow: {notes.ox}")
        check(ed.size()[0] == 1160, f"the editor isn't 1160 wide: {ed.size()}")

        # From the keyboard: Super+Z, an arrow, Enter; Esc puts snap assist away.
        ptr.click(300, 500)                                # (the editor in use)
        time.sleep(0.5 * base.TIME_SCALE)
        ev(50)                                             # Super+Z (SnapLayoutsToggle)
        wait_for(lambda: zone(HALF_LEFT), 6, "the snap layouts from Super+Z")
        key(106)                                           # Right: the right half
        key(28)                                            # Enter
        check(ed.locate_until((1700, 500), (960, 28)), f"Super+Z, Right, Enter: its content is at {ed.ox}, {ed.oy}")
        wait_for(lambda: ASKS in sh.texts(), 6, "snap assist for the left half")
        key(1)                                             # Esc
        wait_for(lambda: ASKS not in sh.texts(), 6, "Esc to put snap assist away")
        check(zone(HALF_RIGHT) is None, "the layouts stayed up")

        # Settings > Multitasking: the panel switched off.
        st = MouseDriver(s, "settings_app")
        hits = [(x, y) for x, y, t in st.screen() if t == "Multitasking" and x < 270]
        check(hits, f"Multitasking isn't at the left: {st.texts()[:40]}")
        st.ptr.click(st.ox + hits[0][0] + 20, st.oy + hits[0][1] + 8)
        time.sleep(1.0 * base.TIME_SCALE)
        st.screen()
        block = s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1]
        sw = [(int(x) + int(w) // 2, int(y) + int(h) // 2) for x, y, w, h, rest in
              re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block) if rest.split("|")[-1] == "Snap layouts"]
        check(sw, "no Snap layouts switch")
        st.ptr.click(st.ox + sw[0][0], st.oy + sw[0][1])
        time.sleep(1.0 * base.TIME_SCALE)
        st.close()
        ptr.click(1500, 500)                               # (the editor in front)
        time.sleep(0.8 * base.TIME_SCALE)
        ptr.to(1920 - 69, 14)
        time.sleep(1.5 * base.TIME_SCALE)
        check(zone(HALF_LEFT) is None, "the layouts came up, switched off")
        c.close()
        notes.close()
        ed.close()
        sh.close()


def s_window_buttons(work):
    """The title bar's buttons, at its right end: lit under the pointer, they minimize,
    maximize, restore and close, a maximized window's close button reaches the screen's
    corner, and those of a window that's covered there aren't clicked through the other."""
    GREY, RED = (48, 48, 51), (196, 43, 28)
    with Session(work, "window-buttons") as s:
        shots = 0

        def pixel(x, y):
            nonlocal shots
            shots += 1
            ppm = os.path.join(s.logs, f"buttons-{shots:02}.ppm")
            subprocess.run([os.path.join(base.OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * base.TIME_SCALE)
            head, dims, _, rgb = open(ppm, "rb").read().split(b"\n", 3)
            w = int(dims.split()[0])
            return tuple(rgb[(y * w + x) * 3:(y * w + x) * 3 + 3])

        def is_at(x, y, want, what):
            near = lambda got: all(abs(a - b) <= 6 for a, b in zip(got, want))
            wait_for(lambda: near(pixel(x, y)), 10, what)

        one = MouseDriver(s, "calculator")
        ptr, right, top = one.ptr, one.ox + 1200, one.oy - 28
        close, big, small = right - 23, right - 69, right - 115
        # (A button's lower left, clear of its sign.)
        is_at(close - 18, top + 22, GREY, "the close button at rest")
        ptr.to(close, top + 14)
        is_at(close - 18, top + 22, RED, "the close button to light up red")
        ptr.to(big, top + 14)
        is_at(big - 18, top + 22, (69, 69, 71), "the maximize button to light up")
        is_at(close - 18, top + 22, GREY, "the close button to go dark again")

        ptr.click(big, top + 14)
        ptr.to(1919, 0)
        is_at(1920 - 41, 22, RED, "the close button of the maximized window under the screen's corner")
        ptr.click(1920 - 69, 14)
        ptr.to(close, top + 14)
        is_at(close - 18, top + 22, RED, "the window back where it was")
        check(one.p.poll() is None, "the app ended")

        # Another over it, 60 higher: its content covers the first one's title bar.
        two = MouseDriver(s, "texteditor")
        ptr = two.ptr
        ptr.drag(two.ox + 200, two.oy - 14, 0, (top - 60) - (two.oy - 28), steps=1)
        ptr.to(two.ox + 1200 - 23, top - 60 + 14)
        is_at(two.ox + 1200 - 41, top - 60 + 22, RED, "the second window 60 above the first")
        ptr.click(close, top + 14)
        time.sleep(1.0 * base.TIME_SCALE)
        check(one.p.poll() is None, "a click on one window closed the one behind it")
        check(two.p.poll() is None, "a click in a window closed it")
        ptr.to(two.ox + 1200 - 23, top - 60 + 14)
        is_at(two.ox + 1200 - 41, top - 60 + 22, RED, "the second window still in front")

        ptr.click(two.ox + 1200 - 115, top - 60 + 14)
        ptr.to(close, top + 14)
        is_at(close - 18, top + 22, RED, "the first window's button, the second minimized")
        check(two.p.poll() is None, "minimizing a window closed it")
        ptr.click(big, top + 14)
        ptr.to(1919, 0)
        is_at(1920 - 41, 22, RED, "the first window maximized again")   # (on a busy computer it can take over a second)
        ptr.click(1919, 0)
        wait_for(lambda: one.p.poll() is not None, 10, "the close button to close the window")
        two.close()


def s_title_bar(work):
    """An app that draws its own title bar (Terminal's tabs): its window starts with it,
    a tab and the buttons after them take clicks, the rest of the bar moves the window and
    maximizes it by a double click, the desktop's buttons are drawn over it and still
    work when the app hangs."""
    GREY, RED, BAR = (48, 48, 51), (196, 43, 28), (26, 26, 31)
    saved_shell = os.environ.get("SHELL")
    os.environ["SHELL"] = "/bin/sh"
    try:
        with Session(work, "title-bar") as s:
            shots = 0

            def pixel(x, y):
                nonlocal shots
                shots += 1
                ppm = os.path.join(s.logs, f"bar-{shots:02}.ppm")
                subprocess.run([os.path.join(base.OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * base.TIME_SCALE)
                head, dims, _, rgb = open(ppm, "rb").read().split(b"\n", 3)
                w = int(dims.split()[0])
                return tuple(rgb[(y * w + x) * 3:(y * w + x) * 3 + 3])

            def is_at(x, y, want, what):
                near = lambda got: all(abs(a - b) <= 6 for a, b in zip(got, want))
                wait_for(lambda: near(pixel(x, y)), 10, what)

            t = MouseDriver(s, "terminal")
            ptr = t.ptr
            close = t.ox + 1200 - 23
            is_at(close - 18, t.oy + 34, BAR, "the app's own bar behind the close button")
            ptr.to(close, t.oy + 20)
            is_at(close - 18, t.oy + 34, RED, "the close button to light up, as tall as the bar")

            tabs = lambda: [(x, y) for x, y, what in t.screen() if what == "×"]
            check(len(tabs()) == 1, f"one tab to start with, not {len(tabs())}")
            t.press("+ New")
            wait_for(lambda: len(tabs()) == 2, 10, "a second tab")
            t.type("echo two")
            check(any("echo two" in x for x in t.texts()), "typing didn't reach the new tab's shell")
            x, y = tabs()[0]
            ptr.click(t.ox + x - 60, t.oy + y + 4)
            until(lambda: not any("echo two" in x for x in t.texts()), 1.0)
            check(not any("echo two" in x for x in t.texts()), "a click on the first tab didn't show it")
            t.type("echo one")
            check(any("echo one" in x for x in t.texts()), "typing didn't reach the first tab's shell")

            # The empty part moves the window; a tab doesn't.
            was = (t.ox, t.oy)
            ptr.drag(t.ox + 700, t.oy + 20, 60, 40, steps=4)
            check(t.locate_until((960, 540), (was[0] + 60, was[1] + 40)), f"dragged by its bar: at {t.ox},{t.oy}, was at {was}")
            ptr.drag(t.ox + 60, t.oy + 20, 60, 40, steps=4)
            time.sleep(1.0 * base.TIME_SCALE)
            t.locate((960, 540))
            check((t.ox, t.oy) == (was[0] + 60, was[1] + 40), "dragging a tab moved the window")

            for _ in range(2):                                    # (too far apart for a double click)
                ptr.click(t.ox + 700, t.oy + 20)
                time.sleep(0.6)
            time.sleep(1.0 * base.TIME_SCALE)
            t.locate((960, 540))
            check((t.ox, t.oy) == (was[0] + 60, was[1] + 40), "two separate clicks on its bar maximized it")
            time.sleep(0.5)
            ptr.to(t.ox + 700, t.oy + 20)
            for state in (1, 0, 1, 0): ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, state)
            check(t.locate_until((960, 540), (0, 0)), f"a double click on its bar: at {t.ox},{t.oy}, not filling the screen")
            ptr.to(1919, 0)
            is_at(1920 - 41, 34, RED, "the close button under the screen's corner")

            os.kill(t.p.pid, signal.SIGSTOP)   # it hangs
            ptr.click(1920 - 69, 20)
            ptr.to(close + 60, was[1] + 60)
            # (Its last picture squeezed to that size, its buttons too: 46 wide was 1920's, not 1200's.)
            is_at(close + 60 + 3, was[1] + 40 + 6, RED, "a hanging app's window back to its size")
            os.kill(t.p.pid, signal.SIGCONT)
            ptr.click(close + 60, was[1] + 60)
            wait_for(lambda: t.p.poll() is not None, 10, "the close button to close the window")
    finally:
        if saved_shell is None: os.environ.pop("SHELL", None)
        else: os.environ["SHELL"] = saved_shell


def s_shell_crash(work):
    """The shell crashes: another starts, with the windows that are open on its taskbar, none
    opened a second time, and the keyboard back with the window. Crashing while the screen is
    locked doesn't unlock it or show anything. One that only crashes is left in the end. And
    the apps still end with the session, whichever shell started them."""
    GREEN = (0, 96, 223)      # Calculator's = key: the theme's accent fill (the name stays)
    state = os.path.join(work, "shell-crash", "home", ".local", "state", "freebsdx", "shell")
    os.makedirs(state)
    with open(os.path.join(state, "session"), "w") as f:
        f.write("1\ncom.freebsdx.notes\n")                   # Session Restore: opens Notes
    with Session(work, "shell-crash", strict=True, with_shell=True) as s:
        compositor = s.procs[0].pid

        def count(text):
            return s.read_log("compositor").count(text)

        def shell():
            """The shell itself, not the launcher it forks."""
            for pid in session_pids("xshell", exact=True):
                ppid = subprocess.run(["ps", "-o", "ppid=", "-p", pid], capture_output=True, text=True).stdout.strip()
                if ppid == str(compositor):
                    return int(pid)

        def crash(n):
            pid = wait_for(shell, 10, "a shell to crash")
            os.kill(pid, signal.SIGSEGV)
            wait_for(lambda: count("crashed: Segmentation fault") == n, 10, "the crash to be noticed")
            return pid

        def back(n):
            wait_for(lambda: count("Shell Surface CREATED (ID: 999)") == n, 30, f"shell {n}")
            time.sleep(2.0 * base.TIME_SCALE)

        def button():
            """Where the taskbar says Calculator."""
            before = s.read_log("xshell").count("[ui-dump] end")
            os.kill(shell(), signal.SIGUSR1)
            wait_for(lambda: s.read_log("xshell").count("[ui-dump] end") > before, 5, "the shell's screen")
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
            at = re.findall(r"\[ui-dump\] (\d+),(\d+) Calculator$", block, re.M)
            at = [(int(x), int(y)) for x, y in at if int(y) > 1000]
            # (An app's button may show its icon only: then it's told by its label. The
            # caller clicks 5,6 in, so that's its middle.)
            at += [(int(x) + int(w) // 2 - 5, int(y) + int(h) // 2 - 6) for x, y, w, h in
                   re.findall(r"\[ui-dump\] control (\d+),(\d+),(\d+)x(\d+) in Button\|[^|]*\|Calculator(?:,[^|\n]*)?$", block, re.M) if int(y) > 1000]
            return at and at[0]

        def ev(t, a=0, b=0, ch=0, mods=0, settle=True):
            c = connect()
            c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, t, a, b, mods, ch)))
            if settle:
                time.sleep(0.5 * base.TIME_SCALE)
            c.close()

        back(1)
        wait_for(lambda: len(session_pids("notes", exact=True)) == 1, 15, "Session Restore to open Notes")
        app = MouseDriver(s, "calculator")
        wait_for(button, 10, "the window's button on the taskbar")

        # With search open, which has the keyboard.
        ev(6)
        wait_for(lambda: not re.findall(r"\[Shell\] Input region:.*", s.read_log("compositor"))[-1].endswith("(none)"), 5, "search to open")
        first = crash(1)
        back(2)
        second = shell()
        check(second and second != first, "it's the same shell")
        shown = on_screen(s, GREEN, "after")
        check(shown > 1000, "the window is gone")
        check(app.p.poll() is None, "the app ended with the shell")
        check(len(session_pids("notes", exact=True)) == 1, "Session Restore opened Notes again")
        notes = int(session_pids("notes", exact=True)[0])
        check(os.getpgid(second) == os.getpgid(notes), "the new shell isn't with the apps of the one before")
        x, y = wait_for(button, 10, "the window's button on the new taskbar")
        # The keyboard: to the window again. (Let go at once: held 500 ms, a key repeats.)
        ev(2, 8, 1, ord("7"), settle=False), ev(2, 8, 0)
        wait_for(lambda: app.texts().count("7") > 1, 10, "the window to get keys")
        app.ptr.click(app.ox + 1200 - 115, app.oy - 14)
        # (Most of the blue goes with it: Notes, open too, has a button that colour.)
        wait_for(lambda: on_screen(s, GREEN, "minimized") < shown // 3, 10, "the window to be minimized")
        app.ptr.click(x + 5, y + 6)
        wait_for(lambda: on_screen(s, GREEN, "back") > 1000, 10, "the new taskbar to bring it back")
        check(os.path.exists(s.log("xshell") + ".crashed"), "the crashed shell's log isn't kept")
        clog = s.read_log("compositor")
        check(re.search(r"\[event\] \[ERROR\] The shell \(pid \d+\) crashed: ", clog), "no event says the shell crashed")
        check("[event] The shell started again (pid " in clog, "no event says the shell started again")

        time.sleep(61)                                       # (long enough ago not to count)
        ev(2, 38, 1, mods=8), ev(2, 38, 0)                   # Super+L
        wait_for(lambda: count("Lock screen registered") == 1, 15, "the lock screen")
        crash(2)
        for i in range(8):
            check(on_screen(s, GREEN, f"locked-{i}") == 0, "the desktop shows while locked")
        back(3)
        check(on_screen(s, GREEN, "locked") < 100, "the desktop shows with the new shell, though locked")
        check(count("Screen unlocked") == 0, "the crash unlocked the screen")

        crash(3), back(4)
        crash(4), back(5)
        crash(5)
        wait_for(lambda: count("It keeps ending: no other is started") == 1, 5, "it to be left")
        time.sleep(8)
        check(shell() is None and count("SPAWNING xshell") == 5, "a shell that keeps crashing was started again")
        check(count("Screen unlocked") == 0, "the screen was unlocked")

        os.kill(compositor, signal.SIGTERM)
        wait_for(lambda: not started(notes), 10, "the apps to end with the session")


def s_shell_freeze(work):
    """The shell freezes (its UI thread stops, as a bug might): the desktop, which asks it every
    2 s, finds out and starts another, with the windows on its taskbar and the apps still there.
    One that only answers, or that is stopped (a debugger), is left. Freezing while the screen
    is locked doesn't unlock it or show anything."""
    GREEN = (0, 96, 223)      # Calculator's = key: the theme's accent fill (the name stays)
    with Session(work, "shell-freeze", strict=True, with_shell=True) as s:
        compositor = s.procs[0].pid

        def count(text):
            return s.read_log("compositor").count(text)

        def shell():
            """The shell itself, not the launcher it forks."""
            for pid in session_pids("xshell", exact=True):
                ppid = subprocess.run(["ps", "-o", "ppid=", "-p", pid], capture_output=True, text=True).stdout.strip()
                if ppid == str(compositor):
                    return int(pid)

        def back(n):
            wait_for(lambda: count("Shell Surface CREATED (ID: 999)") == n, 30, f"shell {n}")
            time.sleep(2.0 * base.TIME_SCALE)

        def button():
            """Where the taskbar says Calculator."""
            before = s.read_log("xshell").count("[ui-dump] end")
            os.kill(shell(), signal.SIGUSR1)
            wait_for(lambda: s.read_log("xshell").count("[ui-dump] end") > before, 5, "the shell's screen")
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
            at = re.findall(r"\[ui-dump\] (\d+),(\d+) Calculator$", block, re.M)
            at = [(int(x), int(y)) for x, y in at if int(y) > 1000]
            # (An app's button may show its icon only: then it's told by its label. The
            # caller clicks 5,6 in, so that's its middle.)
            at += [(int(x) + int(w) // 2 - 5, int(y) + int(h) // 2 - 6) for x, y, w, h in
                   re.findall(r"\[ui-dump\] control (\d+),(\d+),(\d+)x(\d+) in Button\|[^|]*\|Calculator(?:,[^|\n]*)?$", block, re.M) if int(y) > 1000]
            return at and at[0]

        def ev(t, a=0, b=0, ch=0, mods=0, settle=True):
            c = connect()
            c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, t, a, b, mods, ch)))
            if settle:
                time.sleep(0.5 * base.TIME_SCALE)
            c.close()

        def freeze():
            pid = wait_for(shell, 10, "a shell to freeze")
            os.kill(pid, signal.SIGUSR2)
            wait_for(lambda: "[xshell] Frozen, for a test" in s.read_log("xshell"), 5, "the shell to freeze")
            return pid

        back(1)
        app = MouseDriver(s, "calculator")
        wait_for(button, 10, "the window's button on the taskbar")

        # Answering: left alone.
        time.sleep(15)
        check(count("hasn't answered") == 0, "a shell that answers was taken to have frozen")
        # Stopped (a debugger) for longer than a frozen one has: left alone too.
        first = shell()
        os.kill(first, signal.SIGSTOP)
        time.sleep(20)
        os.kill(first, signal.SIGCONT)
        time.sleep(4)
        check(count("hasn't answered") == 0 and shell() == first, "a stopped shell was taken to have frozen")

        frozen = freeze()
        wait_for(lambda: count("hasn't answered for 10 s: it froze") == 1, 20, "the desktop to find it frozen")
        wait_for(lambda: count("froze, and was stopped") == 1, 10, "the frozen shell to be stopped")
        back(2)
        second = shell()
        check(second and second != frozen, "it's the same shell")
        check(app.p.poll() is None, "the app ended with the frozen shell")
        check(on_screen(s, GREEN, "after") > 1000, "the window is gone")
        wait_for(button, 10, "the window's button on the new taskbar")
        check(os.path.exists(s.log("xshell") + ".crashed"), "the frozen shell's log isn't kept")

        # (The second within a minute: another is still started. The fourth is the last: s_shell_crash.)
        ev(2, 38, 1, mods=8), ev(2, 38, 0)                   # Super+L
        wait_for(lambda: count("Lock screen registered") == 1, 15, "the lock screen")
        freeze()
        wait_for(lambda: count("froze, and was stopped") == 2, 30, "the frozen shell to be stopped while locked")
        for i in range(4):
            check(on_screen(s, GREEN, f"locked-{i}") == 0, "the desktop shows while locked")
        back(3)
        check(on_screen(s, GREEN, "locked") < 100, "the desktop shows with the new shell, though locked")
        check(count("Screen unlocked") == 0, "the freeze unlocked the screen")


def s_sharp(work):
    """At a larger display scale an outside program (Chromium) draws at the screen's own
    pixels: one-pixel stripes stay black and white, and clicks land where they should.
    The same after the scale changes with its window open, also to a fraction."""
    engine = "/usr/local/bin/chrome"
    if not os.access(engine, os.X_OK):
        print("  (chromium isn't installed: nothing to check)")
        return
    # Columns of one device pixel, black and white by turns; a click paints the page with
    # where it was. The first 8 rows are red, to find the page by.
    page_text = """<!doctype html><title>Stripes</title><body style="margin:0;overflow:hidden;background:#808080">
<canvas id=c style="display:block"></canvas><script>
let drawn = "";
function draw() {
  const now = [innerWidth, innerHeight, devicePixelRatio].join();
  if (now == drawn) return;
  drawn = now;
  const r = devicePixelRatio, w = Math.round(innerWidth * r), h = Math.round(innerHeight * r);
  c.width = w; c.height = h; c.style.width = w / r + "px"; c.style.height = h / r + "px";
  const g = c.getContext("2d");
  g.fillStyle = "#fff"; g.fillRect(0, 0, w, h);
  g.fillStyle = "#000"; for (let x = 0; x < w; x += 2) g.fillRect(x, 0, 1, h);
  g.fillStyle = "#dc2828"; g.fillRect(0, 0, w, 8);
}
setInterval(draw, 100); draw();
addEventListener("mousedown", e => { c.remove();
  document.body.style.background = `rgb(${e.clientX >> 8},${e.clientX & 255},${e.clientY & 255})`; });
</script>"""

    def look(s, tag):
        """The page on screen: (left, top, width, share of neighbours that are black and white)."""
        ppm = os.path.join(s.logs, tag + ".ppm")
        subprocess.run([os.path.join(base.OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * base.TIME_SCALE)
        parts = open(ppm, "rb").read().split(b"\n", 3)
        w, h = map(int, parts[1].split())
        pix = parts[3]
        red = lambda x, y: abs(pix[(y * w + x) * 3] - 220) < 12 and abs(pix[(y * w + x) * 3 + 1] - 40) < 12 and abs(pix[(y * w + x) * 3 + 2] - 40) < 12
        rows = [y for y in range(h) if sum(red(x, y) for x in range(0, w, 8)) > w // 40]
        if len(rows) < 6:
            return None
        cols = [x for x in range(w) if red(x, rows[2])]
        left, right, y = cols[0], cols[-1], rows[-1] + 60
        line = [pix[(y * w + x) * 3 + 1] for x in range(left, right + 1)]
        crisp = sum(abs(a - b) > 200 for a, b in zip(line, line[1:]))
        return left, rows[0], right - left + 1, crisp / max(1, len(line) - 1)

    with Session(work, "sharp", config="display.scale_pct=200\n", browser_engine=engine) as s:
        page = os.path.join(s.home, "stripes.html")
        with open(page, "w") as f:
            f.write(page_text)
        c = connect()
        c.send(render_msg(999, SHELL_SURFACE_CREATED))       # (what may change the scale)
        time.sleep(0.5)

        for percent in (200, 100, 150):
            if percent != 200:
                c.send(xbus_msg("com.freebsdx.Display", 0x05, struct.pack("<If", 0, percent / 100)))
                time.sleep(1)
            if percent in (200, 150):
                # A fresh one (the click below ends the stripes), or the first.
                s.start(f"chromium-{percent}", [os.path.join(base.OUT, "browser"), "chromium:" + page])
            seen = [None]
            def crisp():
                before, seen[0] = seen[0], look(s, f"stripes-{percent}")
                return seen[0] and before == seen[0] and seen[0][3] > 0.95
            try:
                wait_for(crisp, 60 if percent != 100 else 20, "the stripes")
            except Failed:
                check(False, f"at {percent}% the page isn't sharp: {seen[0]} (left, top, width, share of crisp pixels)")
            left, top, width, share = seen[0]
            print(f"    {percent}%: {width} pixels wide, {share * 100:.1f}% crisp")
            check(left + width <= 1920, f"at {percent}% the window runs off the screen")
            if percent == 200:
                continue                                     # (kept open: the scale changes under it)
            # 300, 150 from the page's corner, in its own pixels.
            factor = percent / 100
            mouse = Pointer()
            mouse.click(round((left + 300 * factor) / factor), round((top + 150 * factor) / factor))
            mouse.close()
            # (The pointer moves in whole logical pixels: one either way.)
            near = [(x >> 8, x & 255, y) for x in (299, 300, 301) for y in (149, 150, 151)]
            wait_for(lambda: any(on_screen(s, rgb, f"hit-{percent}") > 5000 for rgb in near), 10,
                     f"a click at {percent}% to land where it was made")
        c.close()


def s_window_resize(work):
    """A window that's maximized, snapped, restored or dragged by its edge really is that
    size: its app draws at it (what's 100 pixels stays 100 pixels, not stretched), and a
    page in the Browser is laid out for it and told."""
    RED, BLUE, GREEN, ORANGE = (220, 40, 40), (40, 40, 220), (40, 200, 40), (230, 130, 20)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    page = f"""<!doctype html><title>Resize</title><style>
        body {{ margin: 0; background: rgb(240,240,240) }}
        #fixed {{ width: 100px; height: 100px; background: {rgb(RED)} }}
        #band {{ width: 100%; height: 40px; background: {rgb(BLUE)} }}
        #wide {{ width: 100px; height: 100px; background: {rgb(GREEN)} }}
        #low {{ position: fixed; bottom: 0; left: 0; width: 100px; height: 40px; background: {rgb(ORANGE)} }}
        @media (max-width: 1500px) {{ #wide {{ display: none }} }}
        </style><body><div id=fixed></div><div id=band></div><div id=wide></div><div id=low></div><script>
        let n = 0;   // (none of them answered from the cache)
        const tell = (what) => fetch('/' + what + '?' + [innerWidth, innerHeight, document.getElementById('band').offsetWidth,
            document.getElementById('low').getBoundingClientRect().bottom, getComputedStyle(document.getElementById('wide')).display].join(',') + '&' + n++);
        addEventListener('resize', () => tell('size'));
        matchMedia('(min-width: 1501px)').addEventListener('change', (e) => fetch('/wide?' + e.matches + '&' + n++));
        tell('start');
        </script>""".encode()
    ok = ("text/plain", b"ok")
    site = FakeWebServer(extra={"/resize": ("text/html", page), "/start": ok, "/size": ok, "/wide": ok})
    said = lambda what: [r.split("?")[1].split("&")[0] for r in list(site.requests) if r.startswith("/" + what + "?")]

    TABS = 40   # the Browser's tab row, in its window's title bar: the page has the rest

    def laid_out(w, h):
        h -= TABS
        return f"{w},{h},{w},{h},{'none' if w <= 1500 else 'block'}"

    def is_now(s, w, h, what):
        wait_for(lambda: said("size")[-1:] == [laid_out(w, h)], 15, f"the page to be {w}x{h - TABS} ({what}): it said {said('size')[-3:]}")
        time.sleep(1.5 * base.TIME_SCALE)   # (the window's move there ends)
        # A quarter of the pixels are looked at.
        for colour, pixels, name in ((RED, 100 * 100, "fixed"), (BLUE, w * 40, "band"), (ORANGE, 100 * 40, "low"),
                                     (GREEN, 100 * 100 if w > 1500 else 0, "wide")):
            seen = on_screen(s, colour, f"{what}-{name}") * 4
            check(abs(seen - pixels) <= max(200, pixels * 0.04), f"{what}: {name} is {seen} pixels, not {pixels}")
        check(said("size")[-1] == laid_out(w, h), f"{what}: the page went on to {said('size')[-1]}")

    mouse = None
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "window-resize") as s:
            s.shell()
            s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://127.0.0.1:{site.port}/resize"])
            wait_for(lambda: said("start"), 30, "the page")
            first = said("start")[-1]
            check(first == laid_out(1200, 804), f"the page began at {first}")
            mouse = Pointer()
            snap = lambda what: mouse._inject(15, what, 0)
            snap(0)
            is_now(s, 1920, 980, "maximized")                     # (down to the 56 px taskbar)
            check(said("wide") == ["true"], f"matchMedia said {said('wide')}")
            snap(2)
            is_now(s, 1200, 804, "restored")
            check(said("wide") == ["true", "false"], f"matchMedia said {said('wide')}")
            snap(1)
            is_now(s, 960, 980, "snapped")
            # Its right edge, dragged out and back in: many sizes, the last the one it has.
            mouse._inject(INPUT_MOUSE_MOVE, -10000, -10000)
            mouse._inject(INPUT_MOUSE_MOVE, 960, 600)
            mouse._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
            for step in [40] * 10 + [-30] * 5:
                mouse._inject(INPUT_MOUSE_MOVE, step, 0)
            mouse._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
            is_now(s, 960 + 250, 980, "dragged")
            # The button in its title bar.
            mouse.click(960 + 250 - 46 - 23, 14)
            is_now(s, 1920, 980, "button")
            check("Capsicum sandbox active" in s.read_log("xwebview"), "the browser isn't sandboxed")
            check("resized buffer" not in s.read_log("compositor"), "the compositor couldn't import a resized window's buffer")
    finally:
        if mouse:
            mouse.close()
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_unseen_apps(work):
    """An app no one can see is hardly woken: ten times a second it looked for something to
    do and laid its window out, behind another or a locked screen as in sight (2026-12-28:
    5% of a core for ten apps). In sight and unchanged for three seconds it's twice a second,
    and more as soon as something changes in it."""
    def wakes(p, secs=8.0):
        """How often this program's threads were woken, a second."""
        def count():
            out = subprocess.run(["ps", "-H", "-o", "nvcsw=", "-p", str(p.pid)], capture_output=True, text=True).stdout
            return sum(int(v) for v in out.split())
        a, t = count(), time.time()
        time.sleep(secs)
        return (count() - a) / (time.time() - t)

    with Session(work, "unseen-apps") as s:
        notes = s.start("notes", [os.path.join(base.OUT, "notes")])
        wait_for(lambda: "Painting frame" in s.read_log("notes"), 15, "Notes to paint")
        fresh = wakes(notes, 1.5)
        check(fresh > 5, f"just drawn, it looks often: {fresh:.1f} times a second")
        time.sleep(4.0 * base.TIME_SCALE)
        seen = wakes(notes)
        check(1.6 < seen < 4, f"in sight, unchanged, it looks {seen:.1f} times a second")
        over = MouseDriver(s, "calculator")
        over.ptr.click(over.ox + 1200 - 69, over.oy - 14)       # maximized, over it
        time.sleep(3.0 * base.TIME_SCALE)
        unseen = wakes(notes)
        check(unseen < 1.6, f"behind another window it's woken {unseen:.1f} times a second (in sight {seen:.1f})")
        over.p.kill()
        time.sleep(1.0 * base.TIME_SCALE)
        again = wakes(notes)
        check(again > 1.6, f"in sight again it's looked at as before: {again:.1f} times a second (behind: {unseen:.1f})")
        check(notes.poll() is None, "Notes ended")

    # A computer left at its sign-in screen: that was drawn again each second for nothing, 65 s
    # of processor time in a night (2026-12-29), and the bridge looked ten times a second.
    with Session(work, "unseen-signin") as s:
        login = s.start("xlogin", [os.path.join(base.OUT, "xlogin")])
        wait_for(lambda: "Painting frame" in s.read_log("xlogin"), 15, "the sign-in screen to paint")
        bridge = wait_for(lambda: session_pids("xwayland-bridge", exact=True), 10, "the bridge")
        time.sleep(5.0 * base.TIME_SCALE)
        for pid, what, most in ((login.pid, "the sign-in screen", 9), (int(bridge[0]), "the bridge", 7)):
            often = wakes(types.SimpleNamespace(pid=pid))
            check(often < most, f"{what}, left alone, is woken {often:.1f} times a second (at most {most})")
