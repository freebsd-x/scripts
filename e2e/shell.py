"""The desktop shell: taskbar, Start, Quick Settings, notices, sign-in and Settings."""

import contextlib
from . import base
from .base import *  # the plumbing, and the modules it imports


def s_swipes(work):
    """Three-finger swipes on the touchpad (as Windows 11): sideways through the apps (the
    Alt+Tab pictures while the fingers move, the one they stop at in front when they lift;
    back where they started, nothing changes); down the desktop (every window put away),
    up or down again the windows back, the one in front in front; up otherwise all the
    windows, over a dimmed screen, where a click on one brings it to the front and Esc,
    a click on nothing or three fingers down put it away. Two fingers are the app's
    (scrolling), not the desktop's."""
    BLUE = (10, 132, 255)
    with Session(work, "swipes") as s:
        shots = 0

        def pixel(x, y):
            nonlocal shots
            shots += 1
            ppm = os.path.join(s.logs, f"swipe-{shots:03}.ppm")
            subprocess.run([os.path.join(base.OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * base.TIME_SCALE)
            head, dims, _, rgb = open(ppm, "rb").read().split(b"\n", 3)
            w = int(dims.split()[0])
            return tuple(rgb[(y * w + x) * 3:(y * w + x) * 3 + 3])

        near = lambda got, want: all(abs(a - b) <= 12 for a, b in zip(got, want))
        def widgets_button():
            bar.screen()
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
            for x, y, w, h, rest in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block):
                if rest.split("|")[-1].startswith("Widgets"):
                    return int(w) + 10
            return 0
        icon = lambda i: 112 + shift + 48 * i
        mark = lambda i: pixel(icon(i), 1066)
        front = lambda i: near(pixel(icon(i) - 7, 1066), BLUE)
        # (Put away or not shows on the screen, not the taskbar: a window behind another is
        # grey there too. The headless desktop is one colour where no window is.)
        desk = lambda: on_screen(s, (10, 26, 46), f"desk-{time.monotonic_ns()}")

        bar = MouseDriver(s, "xshell")
        time.sleep(1.0 * base.TIME_SCALE)
        shift = widgets_button()
        s.start("calculator", [os.path.join(base.OUT, "calculator")])
        wait_for(lambda: front(0), 15, "the calculator's icon")
        s.start("notes", [os.path.join(base.OUT, "notes")])
        wait_for(lambda: front(1) and not front(0), 15, "the notes' icon")

        c = connect()
        def swipe(fingers, dx, dy, cancelled=False, n=20, then=None):
            send = lambda *v: c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, *v, 0, 0)))
            send(8, fingers, 0)
            for ddx, ddy in [(dx, dy)] + ([then] if then else []):
                for _ in range(n):
                    send(9, int(ddx * 100 / n), int(ddy * 100 / n))
                    time.sleep(0.01)
            send(10, 1 if cancelled else 0, 0)
            time.sleep(0.6 * base.TIME_SCALE)
        log = lambda: s.read_log("compositor")
        try:
            # Two fingers: not the desktop's.
            swipe(2, 0, 300)
            check("[wm] Swipe" not in log() and front(1), "a two-finger swipe did something on the desktop")
            # Sideways: to the one used before (as Alt+Tab), and back.
            swipe(3, 130, 0)
            wait_for(lambda: front(0), 10, "a swipe right to bring the calculator to the front")
            check("[wm] Swipe: switched to" in log(), "no switch said")
            swipe(3, -130, 0)
            wait_for(lambda: front(1), 10, "a swipe left to bring the notes back")
            # Out and back where it started, in one swipe: nothing changes.
            before = log().count("[wm] Swipe: switched to")
            swipe(3, 200, 0, then=(-200, 0))
            check(log().count("[wm] Swipe: switched to") == before and front(1), "out and back switched")
            # Down: the desktop; up: back, the one in front in front.
            shown = desk()
            same = lambda: abs(desk() - shown) < shown * 0.05
            swipe(3, 5, 200)
            wait_for(lambda: desk() > shown * 1.3, 10, "a swipe down to put both windows away")
            check("[wm] Swipe down: the desktop shown (2 windows put away)" in log(), "the desktop's swipe not said")
            swipe(4, 0, -200)
            wait_for(lambda: same() and front(1), 10, "a swipe up to bring both back, as they were")
            check("[wm] Swipe up: 2 windows back" in log(), "not both back")
            # Down twice: the second is back, as Super+D.
            swipe(3, 0, 200)
            wait_for(lambda: desk() > shown * 1.3, 10, "the desktop again")
            swipe(3, 0, 200)
            wait_for(lambda: same() and front(1), 10, "a second swipe down to bring them back")
            # Cancelled (a finger more or fewer): nothing.
            n_down = log().count("[wm] Swipe down")
            swipe(3, 0, 200, cancelled=True)
            check(log().count("[wm] Swipe down") == n_down and same(), "a cancelled swipe put the windows away")

            # Up: all the windows, over a dimmed screen; a click on one brings it to the front.
            def esc():
                for state in (1, 0):
                    c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 1, state, 0, 0)))
                    time.sleep(0.1)
                time.sleep(0.6 * base.TIME_SCALE)
            dimmed = lambda: desk() < shown * 0.5
            def picture_of(name):
                return next(((x, y) for x, y, t in bar.screen() if t.strip().startswith(name)), None)
            swipe(3, 0, -200)
            check("[wm] Swipe up: all the windows" in log(), "the swipe up for all the windows not said")
            wait_for(dimmed, 10, "all the windows over a dimmed screen")
            x, y = wait_for(lambda: picture_of("Calculator"), 10, "the calculator's picture")
            check(picture_of("Notes"), f"no picture of the notes: {bar.texts()[:30]}")
            bar.ptr.click(x + 30, y + 90)
            wait_for(lambda: front(0) and not dimmed(), 10, "a click on its picture to bring the calculator to the front")
            # (What shows of the desktop depends on which is in front: counted again.)
            shown = desk()
            # Esc puts it away, and nothing changes.
            swipe(3, 0, -200)
            wait_for(dimmed, 10, "all the windows again")
            esc()
            wait_for(lambda: same() and front(0), 10, "Esc to put all the windows away")
            # Three fingers down puts it away too (not the desktop), and so does a click on nothing.
            swipe(3, 0, -200)
            wait_for(dimmed, 10, "all the windows a third time")
            swipe(3, 0, 200)
            wait_for(lambda: same() and front(0), 10, "a swipe down to put all the windows away")
            check("[wm] Swipe down: all the windows put away" in log(), "not said")
            swipe(3, 0, -200)
            wait_for(dimmed, 10, "all the windows a fourth time")
            bar.ptr.click(960, 40)
            wait_for(lambda: same() and front(0), 10, "a click on nothing to put all the windows away")
            # And then down is the desktop again (the compositor was told it's away).
            swipe(3, 0, 200)
            wait_for(lambda: desk() > shown * 1.3, 10, "the desktop after all the windows")
            swipe(3, 0, -200)
            wait_for(same, 10, "the windows back")
        finally:
            c.close()


def s_workspaces(work):
    """Workspaces: Super+1..9 goes to one, where only its windows are; Super+Shift and the number
    takes the window in use along. The taskbar has their numbers once there are several (a click
    goes there), and an app's icon goes to where its window is. Super+D is each one's own."""
    RED = (220, 40, 40)
    red = os.path.join(work, "ws-red.png")
    write_png(red, 192, 192, RED)
    with Session(work, "workspaces", strict=True) as s:
        bar = MouseDriver(s, "xshell")
        log = lambda: s.read_log("compositor")
        launch_with_file("com.freebsdx.imageviewer", red)
        seen = lambda: on_screen(s, RED, "ws") > 5000
        wait_for(seen, 15, "the picture, on the first workspace")
        numbers = lambda: [t.strip() for t in bar.texts() if t.strip() in list("123456789")]
        check(numbers() == [], f"numbers with one workspace: {numbers()}")

        def go(n, take=False):                              # (as the keyboard's part of the server tells it)
            had = log().count(f"[wm] Workspace {n}")
            bar.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT,
                                struct.pack(INPUT_FMT, 5, -6 if take else n - 1, n - 1 if take else 0, 9 if take else 8, 0)))
            wait_for(lambda: log().count(f"[wm] Workspace {n}") == had + 1, 5, f"workspace {n}")
        go(2)
        wait_for(lambda: not seen(), 5, "the picture gone on the second")
        wait_for(lambda: numbers() == ["1", "2"], 5, f"the numbers: {numbers()}")
        calc = s.start("calculator", [os.path.join(base.OUT, "calculator")])
        wait_for(lambda: log().count("App Surface CREATED") >= 2, 15, "the calculator")
        go(1)
        wait_for(seen, 5, "the picture again on the first")

        # Super+D here leaves the other's windows as they were.
        def super_d():
            for state in (1, 0):
                bar.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 32, state, 8, 0)))
                time.sleep(0.05)
        super_d()
        wait_for(lambda: "the desktop shown (1 windows put away)" in log(), 5, "only this one's window put away")
        go(2)
        go(1)
        check(not seen(), "a window put away came back with its workspace")
        super_d()
        wait_for(seen, 5, "Super+D to bring it back")

        # Taken along to a third; the first is empty then.
        go(3, take=True)
        check(", with the window in use" in log(), "not taken along")
        wait_for(seen, 5, "the picture on the third")
        wait_for(lambda: numbers() == ["2", "3"], 5, f"the numbers with the first empty: {numbers()}")
        bar.press("2")                                      # a click on a number
        wait_for(lambda: not seen(), 5, "a click on 2 to go there")
        wait_for(lambda: numbers() == ["2", "3"], 5, "the same numbers")

        # Its icon on the taskbar goes to where the window is.
        bar.ptr.click(*control_at(s, bar, "Image Viewer, open"))
        wait_for(seen, 10, "the viewer's icon to go to its workspace")
        calc.terminate()
        wait_for(lambda: numbers() == ["3"], 8, f"the second's number to go with its window: {numbers()}")


def s_taskbar_apps(work):
    """The taskbar: an icon for each app, brought to the front, minimized and back with a
    click, its windows' pictures over it, a menu, its place by dragging; Alt+Tab goes to the
    window used last, Esc leaves it; windows dragged to the screen's edges fill a part of it."""
    BLUE, GREY = (10, 132, 255), (153, 158, 173)   # (the mark is the accent: Blue, #0A84FF)
    with Session(work, "taskbar-apps") as s:
        shots = 0

        def pixel(x, y):
            nonlocal shots
            shots += 1
            ppm = os.path.join(s.logs, f"taskbar-{shots:03}.ppm")
            subprocess.run([os.path.join(base.OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * base.TIME_SCALE)
            head, dims, _, rgb = open(ppm, "rb").read().split(b"\n", 3)
            w = int(dims.split()[0])
            return tuple(rgb[(y * w + x) * 3:(y * w + x) * 3 + 3])

        near = lambda got, want: all(abs(a - b) <= 12 for a, b in zip(got, want))
        # (Right of the widgets board's button, #40: as wide as what the weather says.)
        def widgets_button():
            bar.screen()
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
            for x, y, w, h, rest in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block):
                if rest.split("|")[-1].startswith("Widgets"):
                    return int(w) + 10
            return 0
        # (The taskbar is along the whole bottom edge: its marks are at y 1066, 12 from the bottom.)
        icon = lambda i: 112 + shift + 48 * i
        mark = lambda i: pixel(icon(i), 1066)
        front = lambda i: near(pixel(icon(i) - 7, 1066), BLUE)          # (its mark is wider)
        free = lambda i: not near(mark(i), BLUE) and not near(mark(i), GREY)

        bar = MouseDriver(s, "xshell")
        ptr = bar.ptr
        time.sleep(1.0 * base.TIME_SCALE)
        shift = widgets_button()
        one = s.start("calculator", [os.path.join(base.OUT, "calculator")])
        wait_for(lambda: front(0), 15, "the calculator's icon")
        two = s.start("notes", [os.path.join(base.OUT, "notes")])
        wait_for(lambda: front(1) and not front(0), 15, "the notes' icon")

        # A click raises, minimizes and brings back; Super+D shows the desktop, and again the windows.
        def with_super(code):
            for state in (1, 0):
                bar.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, 8, 0)))
                time.sleep(0.05)
        number = lambda n: ptr.click(icon(n - 1), 1052)
        number(1)
        wait_for(lambda: front(0), 10, "a click to bring the calculator to the front (1)")
        number(1)
        wait_for(lambda: front(1) and near(mark(0), GREY), 10, "a click again to minimize it")
        number(1)
        wait_for(lambda: front(0), 10, "a click to bring it back")
        with_super(32)
        wait_for(lambda: "[wm] Super+D: the desktop shown (2 windows put away)" in s.read_log("compositor"), 10, "the desktop from Super+D")
        wait_for(lambda: near(mark(0), GREY) and near(mark(1), GREY), 10, "both windows to be put away")
        with_super(32)
        wait_for(lambda: front(0) and near(mark(1), GREY), 10, "Super+D again to bring both back, the calculator in front")
        # A window brought back over the bare desktop: Super+D puts it away, not the others back.
        with_super(32)
        wait_for(lambda: near(mark(0), GREY) and near(mark(1), GREY), 10, "the desktop again")
        number(2)
        wait_for(lambda: front(1), 10, "a click to bring the notes to the front")
        with_super(32)
        wait_for(lambda: near(mark(0), GREY) and near(mark(1), GREY), 10, "Super+D to put the notes away")
        number(1)
        wait_for(lambda: front(0), 10, "a click for the calculator")
        number(2)
        wait_for(lambda: front(1), 10, "a click for the notes")

        # One window: to the front, minimized, back.
        ptr.click(icon(0), 1052)
        wait_for(lambda: front(0), 10, "a click to bring the calculator to the front")
        ptr.click(icon(0), 1052)
        wait_for(lambda: front(1) and near(mark(0), GREY), 10, "another click to minimize it")
        ptr.click(icon(0), 1052)
        wait_for(lambda: front(0), 10, "the calculator back")

        # Two of the same app are under one icon, with a picture of each.
        more = s.start("notes-two", [os.path.join(base.OUT, "notes")])
        wait_for(lambda: front(1), 15, "the second notes")
        check(free(2), "the second window of an app got an icon of its own")
        ptr.click(icon(1), 1052)
        wait_for(lambda: bar.texts().count("✕") >= 2, 10, "the pictures of both, to close them")
        ptr.click(*bar.where("✕"))
        wait_for(lambda: (two.poll() is None) != (more.poll() is None), 10, "the one whose ✕ was pressed to close")
        ptr.to(960, 400)
        wait_for(lambda: "✕" not in bar.texts(), 10, "the pictures to go with the pointer")
        check(near(mark(1), BLUE) or near(mark(1), GREY), "the icon went with one of two windows")
        ptr.to(icon(1), 1052)
        wait_for(lambda: "✕" in bar.texts(), 10, "the picture of the window pointed at")
        ptr.to(960, 400)
        wait_for(lambda: "✕" not in bar.texts(), 10, "the picture to go")

        # Alt+Tab: the one used before; Esc: none.
        def key(typ, by=0):
            ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, typ, 0, by, 4 if by else 0, 0)))
            time.sleep(0.6 * base.TIME_SCALE)
        ptr.click(icon(1), 1052)
        wait_for(lambda: front(1) or front(0), 10, "a window in front")
        if not front(1):
            ptr.click(icon(1), 1052)
        wait_for(lambda: front(1), 10, "the notes in front")
        key(13, 1)
        check(front(1), "Alt+Tab went to the other before Alt was let go")
        key(14)
        wait_for(lambda: front(0), 10, "Alt+Tab to go to the calculator")
        key(13, 1)
        key(14)
        wait_for(lambda: front(1), 10, "Alt+Tab to go back to the notes")

        # The menu: pinned, its icon stays when the app is closed.
        def menu(i):
            ptr.to(icon(i), 1052)
            ptr._inject(INPUT_MOUSE_BUTTON, 273, 1)
            ptr._inject(INPUT_MOUSE_BUTTON, 273, 0)
            time.sleep(0.5 * base.TIME_SCALE)
        menu(0)
        bar.press("Pin to Taskbar")
        menu(0)
        check("Unpin from Taskbar" in bar.texts(), f"not pinned: {bar.texts()[:20]}")
        bar.press("Close Window")
        wait_for(lambda: one.poll() is not None, 10, "Close Window to close it")
        wait_for(lambda: free(0) and near(mark(1), BLUE), 10, "the pinned icon without its mark")

        # Dragged to the other's place.
        ptr.drag(icon(0), 1052, 48, 0, steps=8)
        wait_for(lambda: front(0) and free(1), 10, "the icons to change places")
        ptr.click(icon(1), 1052)
        wait_for(lambda: front(1), 15, "the pinned app to start")
        for pid in session_pids("calculator", exact=True):
            os.kill(int(pid), signal.SIGKILL)
        wait_for(lambda: free(1), 10, "the mark to go with an app that was killed")

        # To the screen's edges, and out again. (It says itself where it is.)
        ed = MouseDriver(s, "texteditor")
        home = ed.ox, ed.oy
        def dropped(frm, to, at, want, what):
            ed.ptr.to(*frm)
            ed.ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
            for k in range(1, 9):
                ed.ptr._inject(INPUT_MOUSE_MOVE, (to[0] - frm[0]) // 8, (to[1] - frm[1]) // 8)
            ed.ptr._inject(INPUT_MOUSE_MOVE, 2000 if to[0] > 1900 else -2000 if to[0] < 10 else 0, -2000 if to[1] < 10 else 0)
            ed.ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
            # (It glides there, slower and slower: looked at until it's there.)
            check(ed.locate_until(at, want), f"{what}: its content is at {ed.ox}, {ed.oy}, not {want}")
        dropped((home[0] + 300, home[1] - 14), (0, 500), (300, 500), (0, 28), "dragged to the left edge")
        dropped((300, 14), (1919, 500), (1500, 500), (960, 28), "dragged to the right edge")
        dropped((1300, 14), (1919, 0), (1500, 300), (960, 28), "dragged to the upper right corner")
        check(not near(pixel(1500, 800), pixel(1500, 300)), "a quarter is as high as a half")
        dropped((1300, 14), (960, 0), (960, 500), (0, 28), "dragged to the top")
        ed.ptr.drag(960, 14, 0, 240, steps=8)
        ed.locate((960, 500))
        check(ed.ox > 100 and ed.oy > 200, f"not pulled out of the top: {ed.ox}, {ed.oy}")

        # A window that reaches under the taskbar: what's pressed there is the taskbar.
        ed.ptr.drag(ed.ox + 300, ed.oy - 14, -ed.ox, 0, steps=8)
        n = len(bar.texts())
        bar.ptr.click(46, 1052)
        wait_for(lambda: len(bar.texts()) > n + 10, 5, "the Apps menu, with a window under its button")
        bar.ptr.click(46, 1052)
        ed.close()
        bar.close()


def s_startup_time(work):
    """A start, as after logging in (the compositor starts the shell), reaches a drawn
    taskbar in under a second: the compositor's "Taskbar drawn N ms after the desktop
    started" line, the middle of three starts. FBX_START_LIMIT_MS sets another limit
    (a slower machine's).

    The three are someone's who has signed in before: a home's first start also builds
    its own font cache (fontconfig's) where the system's is out of date, about 1.5 s
    more, which every test's new home paid and a person's doesn't again. So one start
    first (its time said, not held to the limit: the package brings the system's cache
    up to date, fc-cache -s), and its font cache in the homes of the three."""
    limit = int(os.environ.get("FBX_START_LIMIT_MS", "1000"))

    def start(name):
        with Session(work, name, with_shell=True) as s:
            wait_for(lambda: "Taskbar drawn" in s.read_log("compositor"), 30, "the taskbar's first frame")
            return int(re.search(r"Taskbar drawn (\d+) ms", s.read_log("compositor")).group(1)), s.home

    first, home = start("startup-time-first")
    fonts = os.path.join(home, ".cache", "fontconfig")
    took = []
    for i in range(3):
        if os.path.isdir(fonts):
            shutil.copytree(fonts, os.path.join(work, f"startup-time-{i}", "home", ".cache", "fontconfig"))
        took.append(start(f"startup-time-{i}")[0])
    middle = sorted(took)[1]
    print(f"    start to a drawn taskbar: {middle} ms (each: {', '.join(map(str, took))}; limit {limit} ms);"
          f" a home's first: {first} ms")
    check(middle <= limit, f"start to a drawn taskbar took {middle} ms, over {limit} ms ({took})")


def s_own_backgrounds(work):
    """Settings > Wallpaper lists the desktop's own backgrounds (core/xserver/data/wallpapers):
    none is shown until one is chosen; a click on Glow shows it, and Clear is the plain colour
    again."""
    blue = (27, 74, 143)                     # around Glow's X
    with Session(work, "own-backgrounds") as s:
        check("[Wallpaper] loaded" not in s.read_log("compositor"), "a desktop with nothing chosen has a picture")
        st = MouseDriver(s, "settings_app", "--open", "wallpaper")
        st.reveal("Wallpaper")
        named = [c[6] for c in controls(st) if c[6].startswith("Use the ") and c[6].endswith(" background")]
        check(len(named) == 8, f"the eight backgrounds aren't listed: {named}")
        on_screen(s, (1, 2, 3), "own-backgrounds-list")       # (a picture of the page, for looking at)
        x, y, w, h = next(c[:4] for c in controls(st) if c[6] == "Use the Glow background")
        st.ptr.click(st.ox + x + w // 2, st.oy + y + h // 2)
        wait_for(lambda: "/wallpapers/glow.png" in s.read_log("compositor"), 10, "Glow to be loaded")
        st.close()
        wait_for(lambda: on_screen(s, blue, "own-backgrounds-glow"), 10, "Glow on the screen")
        st = MouseDriver(s, "settings_app", "--open", "wallpaper")
        st.reveal("Wallpaper")
        st.press("Clear")
        st.close()
        wait_for(lambda: not on_screen(s, blue, "own-backgrounds-clear"), 10, "the plain colour again")


def s_startup_list(work):
    """A start says in its log how long each stage took, and keeps the list of programs,
    libraries and fonts it used (xserver/start_up.h); the next start, with that list in its
    home, reads them ahead and says how many."""
    os.environ["FBX_TEST_START_LIST_MS"] = "300"
    try:
        with Session(work, "startup-list-first", with_shell=True) as s:
            log = lambda: s.read_log("compositor")
            wait_for(lambda: "listed for reading ahead" in log(), 30, "the list of this start's files")
            stages = re.search(r"Start-up: (graphics ready after [^\n]*)", log())
            check(stages and "running after" in stages.group(1) and "taskbar after" in stages.group(1),
                  f"the stages of the start aren't in the log: {stages and stages.group(1)}")
            check("Start-up: the desktop began" in log(), "what the system started before the desktop isn't in the log")
            check("read ahead" not in log(), "a first start read ahead, with no list")
            kept = os.path.join(s.home, ".cache", "freebsdx", "start-files")
            wait_for(lambda: os.path.exists(kept), 5, "the list's file")
            files = [l.split(" ", 1) for l in open(kept).read().splitlines()]
            check(all(len(f) == 2 and f[0] == "0" and f[1].startswith("/") for f in files), f"wrong lines in the list: {files[:3]}")
            names = [f[1] for f in files]
            check(names[0].endswith("/freebsdx"), f"the desktop's own program isn't first: {names[:3]}")
            check(any(n.endswith("/xshell") for n in names), "the shell isn't in the list")
            check(any(n.endswith(".ttf") for n in names), "no font is in the list")
            check(not any(n.startswith(s.home) and "/fontconfig/" not in n for n in names),
                  "something of the person's own is in the list")
            print(f"    {len(names)} files listed; {stages.group(1)}")
        again = os.path.join(work, "startup-list-again", "home", ".cache", "freebsdx")
        os.makedirs(again)
        shutil.copy(kept, again)
        with Session(work, "startup-list-again", with_shell=True) as s:
            wait_for(lambda: "Start-up: read ahead" in s.read_log("compositor"), 30, "the files read ahead")
            read = re.search(r"read ahead (\d+) files, (\d+) MB", s.read_log("compositor"))
            check(int(read.group(1)) >= len(names) - 2, f"{read.group(1)} of {len(names)} files were read ahead")
            wait_for(lambda: "Taskbar drawn" in s.read_log("compositor"), 30, "the taskbar's first frame")
            print(f"    read ahead: {read.group(1)} files, {read.group(2)} MB")
    finally:
        del os.environ["FBX_TEST_START_LIST_MS"]


def s_x_hangul(work):
    """Settings > Appearance's X Hangul choice (shared/desktop_font.h): the standard at first;
    Korean, saved in the desktop folder, and an app opened after draws Korean text in X Hangul
    (it says so as it starts); Korean and English, the same for all its text; the standard
    again, and an app opened then doesn't. Another app can't set it."""
    with Session(work, "x-hangul") as s:
        saved = os.path.join(s.home, ".local", "share", "freebsdx", "desktop", "desktop-font")
        read = lambda: open(saved).read().strip() if os.path.exists(saved) else ""
        st = MouseDriver(s, "settings_app", "--open", "appearance")

        def press(label):
            """The segment of that name, under X Hangul's title."""
            screen = st.screen()
            check(any(t.strip() == "X Hangul" for _, _, t in screen), f"no X Hangul on the Appearance page: {[t for _, _, t in screen][:40]}")
            block = s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1]
            at = [(int(x) + int(w) // 2, int(y) + int(h) // 2)
                  for x, y, w, h, what, name in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in ([^|\n]*)\|([^\n]*)", block)
                  if what == "Button" and name.split("|")[-1].strip() == label]
            check(at, f"no {label!r} choice on the page")
            st.ptr.click(st.ox + at[-1][0], st.oy + at[-1][1])

        wait_for(lambda: any(t.strip() == "Korean and English" for _, _, t in st.screen()), 6, "the choices")
        check(read() == "", f"something chose a font already: {read()!r}")

        press("Korean")
        wait_for(lambda: read() == "x-hangul", 6, "X Hangul for Korean saved")
        calc = AppDriver(s, "calculator")
        wait_for(lambda: "] FontManager: Korean text in X Hangul" in s.read_log("calculator"), 6, "the app to use X Hangul")
        calc.close()

        press("Korean and English")
        wait_for(lambda: read() == "x-hangul-all", 6, "X Hangul for Korean and English saved")
        calc = AppDriver(s, "calculator")
        wait_for(lambda: "Korean and English text in X Hangul" in s.read_log("calculator"), 6, "the app to use X Hangul for all")
        calc.close()

        # X Hangul's styles: kept beside the choice, and used by an app opened after.
        for label, word, file in (("Round", "x-hangul-all round", "XHangulRound-Regular"), ("Serif", "x-hangul-all serif", "XHangulSerif-Regular")):
            press(label)
            wait_for(lambda: read() == word, 6, f"{label} saved")
            calc = AppDriver(s, "calculator")
            wait_for(lambda: file in s.read_log("calculator"), 6, f"the app to use {label}")
            calc.close()
        press("Korean")   # (the other choice changed: the style stays)
        wait_for(lambda: read() == "x-hangul serif", 6, "the style kept with another choice")
        press("Korean and English")
        wait_for(lambda: read() == "x-hangul-all serif", 6, "and back")
        press("Plain")
        wait_for(lambda: read() == "x-hangul-all", 6, "the plain style saved")

        # Another app can't change it.
        c = connect()
        c.send(xbus_msg("com.freebsdx.FontManager", 0x05, struct.pack("<I", 0).ljust(256, b"\0")))
        time.sleep(1.0 * base.TIME_SCALE)
        c.close()
        check(read() == "x-hangul-all", f"an app set the desktop's font: {read()!r}")
        check("DENIED: an app attempted to set the desktop's font" in s.read_log("compositor"), "the refusal isn't logged")

        # The standard again: an app opened then doesn't use it.
        press("Standard")
        wait_for(lambda: read() == "standard", 6, "the standard saved")
        time.sleep(0.5 * base.TIME_SCALE)
        # The styles are greyed (the standard font has none): not among what can be pressed, and a click does nothing.
        x, y = next((x, y) for x, y, t in st.screen() if t.strip() == "Round")
        check("Button||Round" not in s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1], "Round isn't greyed with the standard font")
        st.ptr.click(st.ox + x + 10, st.oy + y + 6)
        time.sleep(1.0 * base.TIME_SCALE)
        check(read() == "standard", f"a style chosen for the standard font: {read()!r}")
        before = s.read_log("calculator").count("text in X Hangul")
        calc = AppDriver(s, "calculator")
        time.sleep(1.0 * base.TIME_SCALE)
        check(s.read_log("calculator").count("text in X Hangul") <= before, "an app opened after still used X Hangul")
        calc.close()
        st.close()


def s_korean_x_hangul(work):
    """The same, with X Hangul chosen for Korean text (Settings > Appearance): it changes the
    font, nothing else, and the shell and the apps use it."""
    s_korean(work, name="korean-x-hangul", x_hangul=True)


def s_korean(work, name="korean", x_hangul=False):
    """The desktop's words in Korean: a desktop started in Korean has its taskbar, clock and
    Start in Korean; Settings' Language puts it back in English, and the shell starts again
    at once in it (not as a crash), with the apps left open. Another app can't change it."""
    home = os.path.join(work, name, "home")
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, ".freebsdx-locale"), "w") as f:
        f.write("ko_KR.UTF-8\n")
    if x_hangul:
        os.makedirs(os.path.join(home, ".local", "share", "freebsdx", "desktop"), exist_ok=True)
        with open(os.path.join(home, ".local", "share", "freebsdx", "desktop", "desktop-font"), "w") as f:
            f.write("x-hangul\n")

    with Session(work, name, with_shell=True) as s:
        compositor = s.procs[0].pid
        wait_for(lambda: "Taskbar drawn" in s.read_log("compositor"), 30, "the taskbar")
        if x_hangul:
            wait_for(lambda: "Korean text in X Hangul" in s.read_log("xshell"), 10, "the shell's Korean text in X Hangul")

        def shell_pid():
            out = subprocess.run(["pgrep", "-P", str(compositor), "xshell"], capture_output=True, text=True).stdout.split()
            return int(out[-1]) if out else None

        def dump(pid):
            log = lambda: s.read_log("xshell")
            before = log().count("[ui-dump] end")
            os.kill(pid, signal.SIGUSR1)
            wait_for(lambda: log().count("[ui-dump] end") > before, 5, "the shell's screen")
            block = log().rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
            texts = [m.group(1) for m in re.finditer(r"\[ui-dump\] -?\d+,-?\d+ (.*)", block)]
            labels = [l.split("|")[-1] for l in re.findall(r"control -?\d+,-?\d+,\d+x\d+ in [^|\n]*\|([^\n]*)", block)]
            return texts, labels

        first = shell_pid()
        check(first, "the compositor started no shell")
        texts, labels = dump(first)
        check("시작" in labels and "Start" not in labels, f"the taskbar isn't in Korean: {labels[:30]}")
        clock = [t for t in texts if re.fullmatch(r"(오전|오후) \d{1,2}:\d\d|\d\d:\d\d", t.strip())]
        check(clock, f"no clock in Korean's way among {texts[:30]}")

        # Search: an app by its English name ("term" → 터미널), a setting by its Korean one.
        keys = connect()
        def inject(*fields):
            keys.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, *fields)))
            time.sleep(0.06 * base.TIME_SCALE)
        def search(text, opening=True):
            if opening:
                inject(6, 0, 0, 0, 0)                               # the search window (again: it closes)
                time.sleep(1.0 * base.TIME_SCALE)
            for _ in range(10): inject(2, 14, 1, 0, 0); inject(2, 14, 0, 0, 0)
            for ch in text: inject(2, 57, 1, 0, ord(ch)); inject(2, 57, 0, 0, ord(ch))
            time.sleep(1.0 * base.TIME_SCALE)
        search("term")
        wait_for(lambda: "터미널" in dump(first)[0], 5, f"터미널 for \"term\" in {dump(first)[0][:30]}")
        search("소리", opening=False)
        wait_for(lambda: "소리" in dump(first)[0] and "설정" in dump(first)[0], 5, f"the Sound setting for 소리 in {dump(first)[0][:30]}")
        inject(2, 1, 1, 0, 0); inject(2, 1, 0, 0, 0)                 # Esc
        keys.close()

        # Another app can't change it (only Settings).
        req = b"en_US.UTF-8".ljust(256, b"\0")
        call("com.freebsdx.Locale", 0x02, req)
        time.sleep(1.0)
        check("ko_KR" in open(data_of(home, "desktop", "locale")).read(), "a stranger changed the desktop's language")

        # Settings: English. The shell starts again in it.
        st = MouseDriver(s, "settings_app", "--open", "keyboard")
        wait_for(lambda: "English" in st.texts(), 10, f"the Language choice in {st.texts()[:40]}")
        st.press("English")
        wait_for(lambda: "en_US" in open(data_of(home, "desktop", "locale")).read(), 5, "the language to be kept")
        wait_for(lambda: shell_pid() not in (None, first), 10, "another shell")
        check("crashed" not in s.read_log("compositor") and "ended with status" not in s.read_log("compositor"),
              "the shell's new start was taken for a crash")
        wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor").rsplit("SPAWNING xshell", 1)[1], 20, "the new shell's taskbar")
        time.sleep(2.0)
        texts, labels = dump(shell_pid())
        check("Start" in labels and "시작" not in labels, f"the taskbar isn't in English again: {labels[:30]}")
        check(st.p.poll() is None, "Settings was closed with the shell")


class Icons(MouseDriver):
    """The desktop's icons, started as the shell does."""
    def __init__(self, session):
        self.s, self.name = session, "desktop"
        self.p = session.start("desktop", [os.path.join(base.OUT, "files"), "--open", "desktop:"], FBX_UI_DUMP="1")
        wait_for(lambda: "Painting frame" in session.read_log("desktop"), 15, "the desktop's icons to paint")
        time.sleep(1.0 * base.TIME_SCALE)
        self.c = connect()
        self.ptr = Pointer()
        self.ox = self.oy = 0

    def press_at(self, x, y, button=BTN_LEFT, mods=0):
        self.ptr.to(x, y)
        time.sleep(0.2)
        for down in (1, 0):
            self.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, button, down, mods, 0)))
            time.sleep(0.1)
        time.sleep(0.4 * base.TIME_SCALE)


def s_desktop(work):
    """The desktop's icons (#39): what's in ~/Desktop shows on the wallpaper under the
    windows, a photo as a small picture of it; a right-click on the bare desktop makes a
    folder, named there and then; F2 renames; an icon dragged elsewhere stays there; a box
    drawn round two picks them and Delete moves them to the Trash; the arrows and Enter go
    from icon to icon; "Open with…" lists the apps; an icon dragged onto a Files window
    moves the file into the folder it shows; its menu reaching over a window is over it and
    takes the click there; "Show desktop icons" hides and shows them."""
    with Session(work, "desktop") as s:
        desk = os.path.join(s.home, "Desktop")
        os.makedirs(os.path.join(desk, "Projects"))
        for n in ("notes.txt", "list.txt", "old.txt"):
            with open(os.path.join(desk, n), "w") as f:
                f.write(n)
        write_png(os.path.join(desk, "photo.png"), 64, 48, (230, 60, 40))
        os.makedirs(os.path.join(s.home, "Documents"))

        d = Icons(s)
        check("Shell Surface CREATED (ID: 997)" in s.read_log("compositor"), "the desktop's surface wasn't made")
        def shows(what, why=None, gone=False):
            wait_for(lambda: any(what in t for t in d.texts()) != gone, 8, why or f"the desktop to {'not ' if gone else ''}show {what!r}: {d.texts()[:40]}")
        press = d.press_at
        RIGHT = 273
        for n in ("Projects", "notes.txt", "photo.png"):
            shows(n)
        # The photo's small picture, from the Files service (the desktop can't read files):
        # no picture icon is drawn for it.
        px, py = d.where("photo.png")
        wait_for(lambda: not any(t.strip() == "\U0010F877" for t in d.texts()), 8, f"the photo shown as a picture of it: {d.texts()}")

        # A right-click on the bare desktop: New folder, named there and then.
        press(900, 500, RIGHT)
        shows("New folder", "the desktop's menu")
        check(any("Sort by name" in t for t in d.texts()) and any("Display settings" in t for t in d.texts()), f"the desktop's menu: {d.texts()}")
        d.press("New folder")
        shows("Rename", "the new folder's name to be asked for")
        d.type("plans")
        d.enter()
        wait_for(lambda: os.path.isdir(os.path.join(desk, "plans")), 8, f"the folder named: {os.listdir(desk)}")
        shows("plans")
        check(not os.path.exists(os.path.join(desk, "New folder")), "the new folder kept its first name as well")
        nx, ny = d.where("plans")
        check(abs(nx - 900) < 140 and abs(ny - 500) < 160, f"the new folder isn't where the menu was asked for: {nx},{ny}")

        # F2 renames the one picked.
        press(*d.where("list.txt"))
        d.key(60)
        shows("Rename", "F2 to ask for a new name")
        d.type("todo.txt")
        d.enter()
        wait_for(lambda: os.path.exists(os.path.join(desk, "todo.txt")), 8, f"F2's new name: {os.listdir(desk)}")

        # Dragged elsewhere, it stays there, also after a refresh.
        x0, y0 = d.where("notes.txt")
        d.ptr.drag(x0, y0, 1200 - x0, 300 - y0)
        time.sleep(1.0 * base.TIME_SCALE)
        x1, y1 = d.where("notes.txt")
        check(abs(x1 - 1200) < 120 and abs(y1 - 300) < 120, f"the dragged icon is at {x1},{y1}, not near 1200,300")
        d.key(63)                                       # F5
        time.sleep(1.0 * base.TIME_SCALE)
        check(d.where("notes.txt") == (x1, y1), "the icon didn't keep its place")
        kept = open(os.path.join(s.home, ".config/freebsd-x/desktop-places")).read()
        check("notes.txt" in kept, f"its place isn't kept: {kept!r}")

        # A box drawn round two picks them; Delete moves them to the Trash.
        ox, oy = d.where("old.txt")
        tx, ty = d.where("todo.txt")
        left, top = min(ox, tx) - 40, min(oy, ty) - 40
        d.ptr.drag(left, top, max(ox, tx) + 40 - left, max(oy, ty) + 40 - top)
        d.key(111)
        wait_for(lambda: not os.path.exists(os.path.join(desk, "old.txt")) and not os.path.exists(os.path.join(desk, "todo.txt")), 8,
                 f"the two in the box to go to the Trash: {os.listdir(desk)}")
        check(os.path.exists(os.path.join(s.home, ".local/share/Trash/files/old.txt")), "old.txt isn't in the Trash")
        check(os.path.exists(os.path.join(desk, "photo.png")), "the photo, outside the box, went as well")

        # Open with…: the apps that can open it, or that there are none.
        press(px, py, RIGHT)
        shows("Open with…", "the icon's menu")
        check(any("Properties" in t for t in d.texts()) and any("Move to Trash" in t for t in d.texts()), f"the icon's menu: {d.texts()}")
        d.press("Open with…")
        try:
            wait_for(lambda: any("Open “photo.png” with" in t or "No app can open" in t for t in d.texts()), 8, "Open with")
        except Failed:
            raise Failed(f"Open with… showed nothing: {d.texts()}") from None
        d.key(1)

        # The menu is for the file it was opened on, also when one before it goes meanwhile.
        shows("Properties", "the icon's menu to be gone", gone=True)
        early = os.path.join(desk, "early.txt")
        with open(early, "w") as f:
            f.write("early")
        shows("early.txt")
        press(*d.where("photo.png"), RIGHT)
        shows("Open with…", "the icon's menu, again")
        os.remove(early)
        shows("early.txt", "the file removed to go from the desktop", gone=True)
        d.press("Open with…")
        shows("Open “photo.png” with", "Open with, after the icons before it changed")
        d.key(1)

        # Onto a Files window showing Documents: moved there.
        f = MouseDriver(s, "files", "--open", os.path.join(s.home, "Documents"), at=(960, 540))
        time.sleep(1.0 * base.TIME_SCALE)
        fw, fh = f.size()
        x, y = d.where("photo.png")
        d.ptr.drag(x, y, f.ox + fw // 2 - x, f.oy + fh // 2 - y, steps=20)
        wait_for(lambda: os.path.exists(os.path.join(s.home, "Documents", "photo.png")), 10,
                 f"the photo dragged onto Files to move to Documents: {os.listdir(desk)}")
        # The desktop's menu reaching over a window is over it, and takes the click there.
        press(f.ox - 20, f.oy + 60, RIGHT)
        shows("New folder", "the desktop's menu beside the window")
        mx, my = d.where("New folder")
        check(f.ox + 8 < mx < f.ox + fw and f.oy < my < f.oy + fh, f"the menu's New folder isn't over the window: {mx},{my} (window {f.ox},{f.oy} {fw}x{fh})")
        d.press("New folder")
        shows("Rename", "New folder, clicked where the menu is over the window")
        d.type("over")
        d.enter()
        wait_for(lambda: os.path.isdir(os.path.join(desk, "over")), 8, f"the folder made from the menu over the window: {os.listdir(desk)}")
        # Left open, it closes when the window is clicked: it isn't left over the window used.
        press(f.ox - 20, f.oy + 260, RIGHT)                 # (below "over", where the first was)
        shows("New folder", "the desktop's menu again")
        f.ptr.click(f.ox + fw - 200, f.oy + fh - 120)
        shows("New folder", "the desktop's menu to close when the window was clicked", gone=True)
        f.close()
        shows("photo.png", "the photo to go from the desktop", gone=True)

        # "Show desktop icons" off, and on.
        press(1700, 900, RIGHT)
        d.press(next(t for t in d.texts() if "Show desktop icons" in t).strip())
        shows("Projects", "the icons to be hidden", gone=True)
        press(1700, 900, RIGHT)
        d.press(next(t for t in d.texts() if "Show desktop icons" in t).strip())
        shows("Projects", "the icons to come back")

        # The arrows and Enter: from the folder to the one below it, which Enter opens (the
        # shell is asked to open it with Files).
        press(*d.where("Projects"))
        calls = s.read_log("desktop").count("com.freebsdx.Shell 0x05")
        d.key(108)                                      # Down
        d.enter()
        wait_for(lambda: s.read_log("desktop").count("com.freebsdx.Shell 0x05") > calls, 6, "Enter to open the icon below the folder")


def s_desktop_keeps(work):
    """The desktop's icons: the order chosen in its menu is there the next time; what's
    brought from Files keeps the place it was let go at; and with the icons hidden, the
    keys do nothing to them (Ctrl+A and Delete put them all in the Trash, unseen)."""
    with Session(work, "desktop-keeps") as s:
        desk = os.path.join(s.home, "Desktop")
        docs = os.path.join(s.home, "Documents")
        os.makedirs(desk)
        os.makedirs(docs)
        for n, size in (("a.txt", 10), ("b.txt", 3000), ("c.txt", 200)):
            with open(os.path.join(desk, n), "w") as f:
                f.write("x" * size)
        with open(os.path.join(docs, "letter.txt"), "w") as f:
            f.write("dear")
        RIGHT = 273

        def order(d):
            return sorted(("a.txt", "b.txt", "c.txt"), key=lambda n: d.where(n)[1])

        def shows(d, what, gone=False):
            wait_for(lambda: any(what in t for t in d.texts()) != gone, 8, f"the desktop to {'not ' if gone else ''}show {what!r}: {d.texts()[:40]}")

        d = Icons(s)
        shows(d, "c.txt")
        check(order(d) == ["a.txt", "b.txt", "c.txt"], f"not by name at first: {order(d)}")
        d.press_at(900, 500, RIGHT)
        shows(d, "Sort by size")
        d.press("Sort by size")
        wait_for(lambda: order(d) == ["b.txt", "c.txt", "a.txt"], 8, "the largest first")

        # From a Files window to a place on the desktop.
        f = MouseDriver(s, "files", "--open", docs, at=(960, 540))
        wait_for(lambda: "letter.txt" in f.texts(), 8, "Files to show the letter")
        x, y = f.where("letter.txt")
        f.ptr.drag(x, y, 1700 - x, 900 - y, steps=20)
        wait_for(lambda: os.path.exists(os.path.join(desk, "letter.txt")), 10, f"the letter to come to the desktop: {os.listdir(desk)}")
        shows(d, "letter.txt")
        x, y = d.where("letter.txt")
        check(abs(x - 1700) < 120 and abs(y - 900) < 120, f"the letter is at {x},{y}, not where it was let go")
        f.close()

        # As at the next sign-in.
        time.sleep(1.0 * base.TIME_SCALE)
        d.p.terminate()
        d.p.wait(10)
        d = Icons(s)
        shows(d, "letter.txt")
        wait_for(lambda: order(d) == ["b.txt", "c.txt", "a.txt"], 8, f"the order chosen the last time: {order(d)}")
        x, y = d.where("letter.txt")
        check(abs(x - 1700) < 120 and abs(y - 900) < 120, f"the letter is at {x},{y} the next time, not where it was let go")

        # Hidden: Ctrl+A and Delete find nothing.
        d.press_at(900, 500, RIGHT)
        d.press(next(t for t in d.texts() if "Show desktop icons" in t).strip())
        shows(d, "a.txt", gone=True)
        d.key(30, ctrl=True)
        d.key(111)
        time.sleep(2.0 * base.TIME_SCALE)
        check(len(os.listdir(desk)) == 4, f"icons that aren't seen went to the Trash: {os.listdir(desk)}")
        d.press_at(900, 500, RIGHT)
        d.press(next(t for t in d.texts() if "Show desktop icons" in t).strip())
        shows(d, "a.txt")
        d.key(30, ctrl=True)
        d.key(111)
        wait_for(lambda: not os.listdir(desk), 8, f"those that are seen to go: {os.listdir(desk)}")


def s_taskbar_clicks(work):
    """A press on the taskbar is the taskbar's: while an app has the focus, and where a
    window reaches under it; closing what it opened gives the app its keys back."""
    with Session(work, "taskbar-clicks") as s:
        bar = MouseDriver(s, "xshell")
        plain = len(bar.texts())

        def opens(what):
            bar.ptr.click(46, 1040)
            wait_for(lambda: len(bar.texts()) > plain + 10, 8, f"the Apps menu, {what}")
            bar.ptr.click(46, 1040)
            wait_for(lambda: len(bar.texts()) <= plain + 4, 8, f"the Apps menu to go, {what}")

        ed = MouseDriver(s, "texteditor")
        opens("an app in front")
        ed.type("12")
        wait_for(lambda: any("12" in t for t in ed.texts()), 8, f"the keys to go to the app again: {ed.texts()[:20]}")
        ed.ptr.drag(ed.ox + 300, ed.oy - 14, -ed.ox, 200, steps=8)
        # (Looked at until it's there: the move animates, and under load it takes longer.)
        try:
            wait_for(lambda: (ed.locate((600, 600)), abs(ed.ox) <= 2)[1], 10, "the window at the left")
        except Failed:
            pass
        check(abs(ed.ox) <= 2, f"the window is at {ed.ox}, not at the left")
        opens("a window under its button")
        check(ed.p.poll() is None, "the app ended")
        ed.close()
        bar.close()


def s_taskbar(work):
    """A window has its button on the taskbar, with its title, from the time it opens; a
    minimized one comes back, usable, when that's pressed."""
    with Session(work, "taskbar") as s:
        s.start("xshell", [os.path.join(base.OUT, "xshell")], FBX_UI_DUMP="1")
        wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
        time.sleep(2.0 * base.TIME_SCALE)
        shell = s.procs[-1]

        def button():
            """Where the taskbar says Calculator."""
            before = s.read_log("xshell").count("[ui-dump] end")
            os.kill(shell.pid, signal.SIGUSR1)
            wait_for(lambda: s.read_log("xshell").count("[ui-dump] end") > before, 5, "the shell's screen")
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
            at = re.findall(r"\[ui-dump\] (\d+),(\d+) Calculator$", block, re.M)
            at = [(int(x), int(y)) for x, y in at if int(y) > 1000]
            # (An app's button may show its icon only: then it's told by its label. The
            # caller clicks 5,6 in, so that's its middle.)
            at += [(int(x) + int(w) // 2 - 5, int(y) + int(h) // 2 - 6) for x, y, w, h in
                   re.findall(r"\[ui-dump\] control (\d+),(\d+),(\d+)x(\d+) in Button\|[^|]*\|Calculator(?:,[^|\n]*)?$", block, re.M) if int(y) > 1000]
            return at and at[0]

        app = MouseDriver(s, "calculator")
        green = (0, 96, 223)       # its = key: the theme's accent fill (the name stays)
        x, y = wait_for(button, 10, "the window's button on the taskbar")
        wait_for(lambda: on_screen(s, green, "open") > 1000, 10, "the window on screen")
        app.ptr.click(app.ox + 1200 - 115, app.oy - 14)
        wait_for(lambda: on_screen(s, green, "minimized") < 100, 10, "the window to be minimized")
        x, y = wait_for(button, 5, "the minimized window's button on the taskbar")
        app.ptr.click(x + 5, y + 6)
        wait_for(lambda: on_screen(s, green, "back") > 1000, 10, "the window to come back")
        app.press("7")
        wait_for(lambda: app.texts().count("7") > 1, 10, "the window to take a click again")
        app.ptr.click(app.ox + 1200 - 23, app.oy - 14)
        wait_for(lambda: not button(), 10, "the closed window's button to go")

        app = MouseDriver(s, "calculator")
        wait_for(button, 10, "a new window's button")
        os.kill(app.p.pid, signal.SIGKILL)
        wait_for(lambda: not button(), 10, "the button of an app that crashed to go")


def s_open_again(work):
    """An app that crashed: its notice says which, by the name it's known by, and opens it again
    on what it was opened with, from the card's button or later from the list. Once for a press."""
    with Session(work, "open-again") as s:
        d = MouseDriver(s, "xshell")
        path = os.path.join(s.home, "memo.txt")
        with open(path, "w") as f: f.write("one")
        program = os.path.join(base.OUT, "texteditor")
        running = lambda: session_pids(program)
        args = lambda pid: subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        shows = lambda what, secs=10: wait_for(lambda: any(what in t for t in d.texts()), secs, f"{what!r} in {d.texts()[:40]}")

        def crash(what):
            wait_for(lambda: len(running()) == 1, 10, "the app to start")
            pid = int(running()[0])
            time.sleep(1.0 * base.TIME_SCALE)
            os.kill(pid, signal.SIGSEGV)
            wait_for(lambda: str(pid) not in map(str, running()), 10, "it to crash")
            return pid

        def once_on_its_file(was):
            wait_for(lambda: len(running()) == 1, 10, "it to open again")
            time.sleep(1.5 * base.TIME_SCALE)
            check(len(running()) == 1, f"opened more than once: {running()}")
            pid = int(running()[0])
            check(pid != was and args(pid).endswith("--open " + path), f"not on its file: {args(pid)!r}")

        launch_with_file("com.freebsdx.texteditor", path)
        was = crash("first")
        shows("App crashed: Text Editor")
        d.press("Open Again")
        once_on_its_file(was)
        wait_for(lambda: not any("App crashed" in t for t in d.texts()), 5, "the card to go")

        was = crash("second")
        shows("App crashed: Text Editor")
        wait_for(lambda: not any("App crashed" in t for t in d.texts()), 25, "the card to go by itself")
        check(not running(), "it opened by itself")
        d.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 7, 0, 0, 0, 0)))
        shows("App crashed: Text Editor")
        check(sum("App crashed" in t for t in d.texts()) == 1, f"the one that was opened again is still listed: {d.texts()[:60]}")
        d.press(lambda t: "App crashed: Text Editor" in t)
        once_on_its_file(was)


def s_picker_follows(work):
    """The file picker is its app's: put away while another app is in front, back as it was with
    its app, and gone when that ends."""
    with Session(work, "picker-follows") as s:
        for d in ("Apples", "Pears"): os.makedirs(os.path.join(s.home, d))
        os.makedirs(os.path.join(s.home, "Apples", "Cox"))
        shell = MouseDriver(s, "xshell")
        shows = lambda *what: all(any(w in t for t in shell.texts()) for w in what)
        pictures = MouseDriver(s, "imageviewer")
        pictures.key(24, ctrl=True)                              # Ctrl+O
        wait_for(lambda: shows("Open Picture", "Pears"), 10, f"the picker: {shell.texts()[:30]}")
        wait_for(lambda: shows("Home", "Filter"), 5, f"the places at the side: {shell.texts()[:40]}")
        shell.type("pea")                                        # typed with nothing clicked: it filters
        wait_for(lambda: shows("Pears") and not shows("Apples"), 5, f"letters typed to filter by themselves: {shell.texts()[:40]}")
        shell.key(30, ctrl=True)
        shell.key(14)                                            # all of it taken out again
        wait_for(lambda: shows("Pears", "Apples"), 5, "every folder again")
        shell.press("Apples")                                    # a click chooses; a double click goes in
        time.sleep(1.0 * base.TIME_SCALE)
        check(shows("Pears") and not shows("Cox"), "one click went into the folder")
        on_screen(s, (1, 2, 3), "picker")                        # (a picture of it, kept with the logs)
        shell.open("Apples")
        wait_for(lambda: shows("Open Picture", "Cox") and not shows("Pears"), 5, f"the folder: {shell.texts()[:30]}")
        shell.press("Home")
        wait_for(lambda: shows("Pears"), 5, "the place at the side")
        shell.press("~")                                         # the path, typed
        shell.key(30, ctrl=True)
        shell.type(os.path.join(s.home, "Apples", "Cox"))
        shell.enter()
        wait_for(lambda: shows("~/Apples/Cox", "(empty)"), 5, f"the folder typed: {shell.texts()[:40]}")
        shell.press("Home")
        wait_for(lambda: shows("Pears"), 5, "the place at the side again")
        shell.press("Filter")
        shell.type("app")
        wait_for(lambda: shows("Apples") and not shows("Pears"), 5, f"only what has that in its name: {shell.texts()[:40]}")
        shell.open("Apples")
        wait_for(lambda: shows("Cox"), 5, "the folder again")
        time.sleep(1.0 * base.TIME_SCALE)
        check(shows("Open Picture"), "the picker went away with its own app in front")

        editor = AppDriver(s, "texteditor")
        wait_for(lambda: not shows("Open Picture"), 10, "the picker to go behind with its app")
        editor.type("7 8")
        wait_for(lambda: any("7 8" in t for t in editor.texts()), 5, f"what's typed to go to the app in front: {editor.texts()[:12]}")
        editor.p.terminate()                                     # its app in front again
        wait_for(lambda: shows("Open Picture", "Cox"), 10, f"the picker back, in the folder it was in: {shell.texts()[:30]}")
        check(pictures.p.poll() is None, "Image Viewer ended")
        shell.key(1)                                             # Esc: still the picker's
        wait_for(lambda: not shows("Open Picture"), 5, "Esc to close it")
        time.sleep(1.0 * base.TIME_SCALE)
        check(not shows("Open Picture"), "it came back after Esc")

        pictures.key(24, ctrl=True)
        wait_for(lambda: shows("Open Picture"), 10, "the picker again")
        pictures.p.terminate()
        wait_for(lambda: not shows("Open Picture"), 10, "the picker to close with its app")


def s_back_where_it_was(work):
    """"Open the apps from last time" brings the documents back: every tab of the editor, the
    picture gone on to, a folder, and a video that waits. What an app never was given isn't kept,
    a file that's gone is said, and with the setting off nothing is kept at all."""
    ON = "shell.restore=1\n"
    programs = {n: os.path.join(base.OUT, n) for n in ("texteditor", "imageviewer", "videoplayer", "files")}
    args = lambda pid: subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    # (Not the desktop's icons, which are Files too.)
    started = lambda n: [a for a in map(args, session_pids(programs[n])) if "desktop:" not in a]

    with Session(work, "back", config=ON) as s:
        home, kept = s.home, data_of(s.home, "desktop", "open-files")
        docs = os.path.join(home, "Documents")
        os.makedirs(docs, exist_ok=True)
        at = {n: os.path.join(docs, n) for n in ("one.txt", "two.txt", "gone.txt", "1.png", "2.png", "clip.mkv")}
        for n in ("one.txt", "two.txt", "gone.txt"):
            with open(at[n], "w") as f: f.write(f"This is {n}")
        write_png(at["1.png"], 300, 200, (200, 40, 40))
        write_png(at["2.png"], 300, 200, (40, 70, 200))
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=60",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", at["clip.mkv"]], check=True)
        text = lambda: open(kept).read() if os.path.exists(kept) else ""
        d = MouseDriver(s, "xshell")
        launch_with_file("com.freebsdx.texteditor", at["one.txt"])
        launch_with_file("com.freebsdx.files", docs)
        launch_with_file("com.freebsdx.videoplayer", at["clip.mkv"])
        for line in (f"com.freebsdx.texteditor\t{at['one.txt']}\n", f"com.freebsdx.files\t{docs}\n", f"com.freebsdx.videoplayer\t{at['clip.mkv']}\n"):
            wait_for(lambda: line in text(), 25, f"{line!r} to be kept: {text()!r}")
        launch_with_file("com.freebsdx.imageviewer", at["1.png"])
        wait_for(lambda: at["1.png"] in text(), 25, f"the picture to be kept: {text()!r}")
        time.sleep(1.0 * base.TIME_SCALE)
        d.key(106)                                      # Right: the picture beside it
        wait_for(lambda: f"com.freebsdx.imageviewer\t{at['2.png']}\n" in text(), 10, f"the next picture instead: {text()!r}")
        check(os.stat(kept).st_mode & 0o777 == 0o600, "others can read the list")
        # A program that is no app says it has something open, and asks for the list: neither.
        send("com.freebsdx.OpenFiles", 1, struct.pack("<I", 0))
        time.sleep(0.5 * base.TIME_SCALE)
        check(text().count("\n") == 4, f"the list: {text()!r}")
    check(text().count("\n") == 4, f"after the session ended: {text()!r}")

    # As if two more had been open in the editor, one of them deleted since, and the first in front.
    os.remove(at["gone.txt"])
    with open(kept) as f: was = f.read()
    with open(kept, "w") as f:
        f.write(was.replace(at["one.txt"], "\t".join(at[n] for n in ("one.txt", "gone.txt", "two.txt", "one.txt"))))

    with Session(work, "back", config=ON) as s:
        d = MouseDriver(s, "xshell")
        for n in programs: wait_for(lambda: started(n), 30, f"{n} to open again")
        editor = f"com.freebsdx.texteditor\t{at['one.txt']}\t{at['two.txt']}\t{at['one.txt']}\n"
        wait_for(lambda: text().count("\n") == 4 and editor in text(), 30, f"each on what it had: {text()!r}")
        check(f"com.freebsdx.imageviewer\t{at['2.png']}\n" in text() and at["clip.mkv"] in text(), f"the others: {text()!r}")
        time.sleep(2.0 * base.TIME_SCALE)
        for n in programs: check(len(started(n)) == 1, f"{n} was started {len(started(n))} times")
        # Closed by the person: not there the next time. (20 seconds: see OpenFiles::kStill.)
        check(kill_session(programs["imageviewer"]) == 1, "Image Viewer's process")
        time.sleep(3.0 * base.TIME_SCALE)
        check("imageviewer" in text(), "forgotten at once: so it'd be at the end of a session")
        wait_for(lambda: "imageviewer" not in text(), 30, f"the closed one to be forgotten: {text()!r}")

    # The video by itself, as the desktop starts it: it waits. Without --again, it plays.
    with Session(work, "back", config="") as s:
        for more, plays in ((["--again"], False), ([], True)):
            v = AppDriver(s, "videoplayer", *more, "--open", at["clip.mkv"])
            shown = lambda: [t for t in v.texts() if re.fullmatch(r"\d+:\d\d(:\d\d)?", t)]
            wait_for(lambda: shown(), 10, f"the times: {v.texts()[:20]}")
            time.sleep(3.5 * base.TIME_SCALE)
            check(("0:00" not in shown() and "00:00" not in shown()) == plays, f"with {more}: {shown()}")
            v.p.terminate()
            v.p.wait(10)
            v.c.close()
        # The setting is off here: nothing is kept, and what was is gone.
        wait_for(lambda: not os.path.exists(kept), 10, f"the list to go: {text()!r}")


def s_notices(work):
    """Notifications: a card in the corner that goes by itself, and the list that keeps them,
    over a restart too; clicking one opens what it's about, and muting is remembered. Other
    programs neither see them nor touch them."""
    N = "com.freebsdx.Notification"
    POST, MUTE, LIST, CLEAR = 1, 3, 8, 9

    def post(app, title, message, ms=0):
        r = call(N, POST, struct.pack("<II48s156s44s", 0, ms, title.encode(), message.encode(), app.encode()))
        check(r is not None, "Post wasn't answered")
        return first_word(r)

    def first_word(reply):
        return struct.unpack_from("<I", struct.unpack(XBUS_FMT, reply[:struct.calcsize(XBUS_FMT)])[4])[0]

    home = os.path.join(work, "notices", "home")
    os.makedirs(home, exist_ok=True)
    today = time.localtime()
    with open(os.path.join(home, ".freebsdx-calendar"), "w") as f:
        f.write(f"# FreeBSD-X Calendar\n5|{today.tm_year}|{today.tm_mon}|{today.tm_mday}|23|58|0|0|0|0|Night walk|bring a lamp|Park\n")
    kept = data_of(home, "desktop", "notifications")
    saved = lambda: open(kept).read() if os.path.exists(kept) else ""
    long = "This one says rather more than fits on a line, so it goes on over the next ones until the very last word"

    with Session(work, "notices") as s:
        d = MouseDriver(s, "xshell")
        def shows(what, secs=8):
            wait_for(lambda: any(what in t for t in d.texts()), secs, f"{what!r} in {d.texts()[:40]}")
        def gone(what, secs=10):
            wait_for(lambda: not any(what in t for t in d.texts()), secs, f"{what!r} to go")
        def panel():
            d.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 7, 0, 0, 0, 0)))
            time.sleep(1.0 * base.TIME_SCALE)

        # Another program listening hears nothing of it, and can't clear or mute.
        other = connect()
        other.settimeout(0.3)
        post("Testing", "A first notice", long, 3000)        # (a program may take its own back; the list is the desktop's)
        shows("A first notice")
        wait_for(lambda: "until the very last word" in " ".join(t.strip() for t in d.texts()), 8, f"all of it in {d.texts()[:40]}")   # (over several lines)
        heard = b""
        try:
            while True:
                heard += other.recv(4096)
        except (socket.timeout, TimeoutError):
            pass
        check(b"A first notice" not in heard, "another program was sent the notice")
        call(N, CLEAR, struct.pack("<I44s208x", 0, b""))
        call(N, MUTE, struct.pack("44s212x", b"Testing"))
        r = call(N, LIST)
        check(r is not None and first_word(r) == 0, "another program was given the list")
        other.close()
        check("title=A first notice" in saved(), f"another program cleared it: {saved()!r}")
        check("muted=" not in saved(), "another program muted an app")

        gone("A first notice")                              # the card, by itself
        post("Others", "From elsewhere", "Second")
        panel()
        for what in ("A first notice", "From elsewhere", "Testing", "Others"):
            shows(what)
        check(stat.S_IMODE(os.stat(kept).st_mode) == 0o600, "others can read the list")

        # One choice on each: its ✕ clears it (no rows of put-off buttons).
        rows = d.screen()
        check(not any(t.strip() in ("5 min", "15 min", "1 h", "Later:") for _, _, t in rows), f"put-off buttons are back: {d.texts()[:40]}")
        y = next(y for x, y, t in rows if t == "From elsewhere")
        x, y = min(((x, yy) for x, yy, t in rows if t.strip() == "✕" and abs(yy - y) < 24), key=lambda p: abs(p[1] - y))
        d.ptr.click(d.ox + x + 5, d.oy + y + 6)
        gone("From elsewhere")
        check("title=From elsewhere" not in saved(), "clearing it wasn't kept")
        # Whoever shows the muted apps (Settings, open meanwhile) is told that they changed,
        # to ask anew: not which they are.
        listener = connect()
        listener.settimeout(0.5)
        d.press("Mute")
        wait_for(lambda: "muted=Testing" in saved(), 5, "the muted app to be kept")
        heard = b""
        try:
            while True:
                heard += listener.recv(4096)
        except (socket.timeout, TimeoutError):
            pass
        listener.close()
        check(b"com.freebsdx.Notification" in heard, "nobody but the shell hears that the muted apps changed")
        check(b"Testing" not in heard, "any program is sent the muted apps")
        check(post("Testing", "Not wanted", "") == 0, "a muted app's notice was taken")

    with Session(work, "notices") as s:
        d = MouseDriver(s, "xshell")
        panel()
        shows("A first notice")                             # after the restart
        check(post("Testing", "Not wanted", "") == 0, "muting was forgotten")
        d.press("Clear")
        gone("A first notice")
        check("title=A first notice" not in saved(), "it wasn't cleared on the disk")
        panel()

        # A file that's come down: clicked, it opens.
        downloads = os.path.join(s.home, "Downloads")
        os.makedirs(downloads, exist_ok=True)
        part = os.path.join(downloads, "letter.txt.part")
        with open(part, "w") as f:
            f.write("Dear reader\n")
        time.sleep(7 * base.TIME_SCALE)
        os.rename(part, os.path.join(downloads, "letter.txt"))
        shows("Download finished", 12)
        d.press("Download finished")
        wait_for(lambda: session_pids("texteditor", exact=True), 10, "the download to open")
        wait_for(lambda: "Download finished" not in saved(), 5, "the notice to be done with")


def s_search(work):
    """The search window finds apps, settings, notes, people, events and files anywhere in the
    home folder, works out sums and units, and opens the very thing."""
    home = os.path.join(work, "search", "home")
    deep = os.path.join(home, "one", "two", "three", "four", "five", "six", "seven")
    os.makedirs(deep, exist_ok=True)
    with open(os.path.join(deep, "zebra-crossing.txt"), "w") as f:
        f.write("stripes\n")
    today = time.localtime()
    for name, text in {".freebsdx-notes": "# FreeBSD-X Notes v1\n3|100|200|1|2|Quokka facts|they smile\n",
                       ".freebsdx-contacts": "1|Wilhelmina|Example|w@example.org|555 0199|Example|short\n",
                       ".freebsdx-calendar": f"# FreeBSD-X Calendar\n5|{today.tm_year}|{today.tm_mon}|{today.tm_mday}|18|30|20|0|0|0|Juggling practice|bring balls|Hall\n"}.items():
        with open(os.path.join(home, name), "w") as f:
            f.write(text)
    letters = dict(zip("qwertyuiopasdfghjklzxcvbnm", [*range(16, 26), *range(30, 39), *range(44, 51)]))

    with Session(work, "search") as s:
        d = MouseDriver(s, "xshell")
        def shows(what, secs=10):
            wait_for(lambda: any(what in t for t in d.texts()), secs, f"{what!r} in {d.texts()[:40]}")
        def search(text):
            d.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 6, 0, 0, 0, 0)))
            time.sleep(1.0 * base.TIME_SCALE)
            for ch in text:
                d.key(letters.get(ch, d.KEYCODE.get(ch, 57)), ch, shift=ch in "+*^")
            time.sleep(0.5 * base.TIME_SCALE)
        def escape():
            d.key(1)
            time.sleep(0.5 * base.TIME_SCALE)

        for typed, want in (("-2^2", "-2^2 = -4"), ("5 km in miles", "5 km = 3.10685596"), ("volume", "Volume"), ("555 0199", "Wilhelmina Example"),
                            ("zebra", "zebra-crossing.txt"), ("juggling", "Juggling practice"), ("smile", "Quokka facts")):
            search(typed)
            shows(want)
            escape()

        # Enter: the best match, in its app.
        search("quokka")
        shows("Quokka facts")
        d.enter()
        wait_for(lambda: session_pids("notes", exact=True), 10, "Notes to start")
        notes = re.findall(r"Launching: [^\n\x1b]*", s.read_log("xshell"))
        check(notes and notes[-1].endswith("--open note:3"), f"not the note: {notes[-1:]}")
        # The app is there already: no second one.
        search("quokka")
        shows("Quokka facts")
        d.enter()
        time.sleep(2 * base.TIME_SCALE)
        check(len(session_pids("notes", exact=True)) == 1, "another Notes was started for a note")
        search("sound")
        shows("Sound")
        d.enter()
        wait_for(lambda: session_pids("settings_app", exact=True), 10, "Settings to start")
        opened = re.findall(r"Launching: [^\n\x1b]*", s.read_log("xshell"))
        check(opened[-1].endswith("--open sound"), f"not the section: {opened[-1:]}")


def s_emoji(work):
    """Super+. : an emoji found by a word or pressed is typed into the app that was being typed
    in; where nothing takes it, it's on the clipboard and isn't remembered; and the keyboard
    goes back."""
    home = os.path.join(work, "emoji", "home")
    fonts = os.path.join(home, ".local", "share", "fonts")
    os.makedirs(fonts, exist_ok=True)
    font = os.environ.get("FBX_EMOJI_FONT", "/usr/local/share/fonts/noto/NotoColorEmoji.ttf")
    colour = os.path.exists(font)
    if colour:
        shutil.copy(font, fonts)
    letters = dict(zip("qwertyuiopasdfghjklzxcvbnm", [*range(16, 26), *range(30, 39), *range(44, 51)]))
    kept = os.path.join(home, ".local", "state", "freebsdx", "shell", "recent-emoji")

    with Session(work, "emoji") as s:
        sh = MouseDriver(s, "xshell")
        ed = MouseDriver(s, "texteditor", at=(700, 450))
        w, h = ed.size()
        ed.ptr.click(ed.ox + w // 2, ed.oy + h // 2)
        time.sleep(0.5 * base.TIME_SCALE)
        ed.key(letters["a"], "a")
        wait_for(lambda: "a" in ed.texts(), 8, f"the editor to be typed in: {ed.texts()}")

        def window():
            sh.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 49, 0, 0, 0, 0)))
            time.sleep(1.0 * base.TIME_SCALE)
        def has(what, secs=8):
            wait_for(lambda: any(what in t for t in sh.texts()), secs, f"{what!r} in {sh.texts()[-60:]}")

        window()
        has("Smileys")
        for ch in "red heart":
            sh.key(letters.get(ch, 57), ch)
        has("red heart")
        sh.enter()
        wait_for(lambda: any("a\u2764" in t for t in ed.texts()), 8, f"the heart in the editor: {ed.texts()}")
        # Pressed, in its group; several, with the window still there.
        x, y, _, _ = next((int(a), int(b), c, d) for a, b, c, d in re.findall(
            r"control (-?\d+),(-?\d+),(\d+)x\d+ in Button\|[^|]*\|(Food)\n", s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]))
        sh.ptr.click(sh.ox + x + 15, sh.oy + y + 15)
        has("\U0001F347" if colour else "Food")
        if colour:
            sh.press("\U0001F347")       # grapes
            sh.press("\U0001F349")       # watermelon
            wait_for(lambda: any("\u2764\ufe0f\U0001F347\U0001F349" in t for t in ed.texts()), 8, f"the fruit in the editor: {ed.texts()}")
        # The arrows light one, Tab goes on to a group: Enter shows the group and types nothing.
        # The arrows again: the keyboard is the field's, so Enter would be theirs.
        typed = ed.texts()
        sh.key(108)
        for _ in range(20):
            if keyboard_on(sh) == "Travel":
                break
            sh.tab()
        check(keyboard_on(sh) == "Travel", f"Tab doesn't reach the groups: {keyboard_on(sh)}")
        sh.enter()
        time.sleep(0.6 * base.TIME_SCALE)
        check(ed.texts() == typed, f"Enter on a group typed an emoji: {ed.texts()}")
        sh.key(108)
        check(keyboard_on(sh) != "Travel", "the arrows and Tab each have one lit")
        sh.key(1)
        time.sleep(0.5 * base.TIME_SCALE)
        check(not any(t.startswith("Search emoji") for t in sh.texts()), "Esc doesn't close it")
        ed.key(letters["b"], "b")
        wait_for(lambda: any(t.endswith("b") and "\u2764" in t for t in ed.texts()), 8, f"typing goes back to the editor: {ed.texts()}")
        was = open(kept, encoding="utf-8").read().split()
        check(was[-1].startswith("\u2764") and len(was) == (3 if colour else 1), f"used lately: {was}")

        # Nothing takes text in the colour picker (the calculator has a field now, #27):
        # copied instead, and not remembered.
        MouseDriver(s, "colorpicker", at=(700, 450))
        window()
        has("Used lately")
        word = "rocket" if colour else "heart"           # (one the symbols font draws: no rocket there)
        for ch in word:
            sh.key(letters[ch], ch)
        has("rocket" if colour else "Found")
        sh.enter()
        has("Copied")
        check(open(kept, encoding="utf-8").read().split() == was, "one that wasn't typed is remembered")


def s_leaving_waits(work):
    """Sign Out with something unsaved open: the apps are asked to close, and the desktop
    waits for the one that has a question. Cancel keeps it all; a second Sign Out doesn't
    begin anew; one that hangs isn't waited for; answered, or Anyway, it goes on."""
    out = "Sign out asked for"
    with Session(work, "leaving-waits") as s:
        sh = MouseDriver(s, "xshell")

        def shows(d, what, secs=8):
            wait_for(lambda: any(t.strip() == what for t in d.texts()), secs, f"{what!r} in {d.texts()[-30:]}")

        def gone(what):
            wait_for(lambda: not any(t.strip() == what for t in sh.texts()), 8, f"{what!r} still there")

        def press(label):
            sh.screen()
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
            hits = [(int(x) + int(w) // 2, int(y) + int(h) // 2) for x, y, w, h, l in
                    re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block) if l.split("|")[-1] == label]
            check(hits, f"no control {label!r}")
            sh.ptr.click(sh.ox + hits[-1][0], sh.oy + hits[-1][1])
            time.sleep(0.8 * base.TIME_SCALE)

        def sign_out():
            sh.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 53, 0, 0, 0, 0)))
            shows(sh, "Task Manager")
            press("Sign Out")
            shows(sh, "Sign out?")
            press("Sign Out")

        def left():
            return out in s.read_log("compositor")
        path = os.path.join(s.home, "memo.txt")
        with open(path, "w") as f: f.write("one")
        ed = MouseDriver(s, "texteditor", "--open", path)
        time.sleep(0.5 * base.TIME_SCALE)
        ed.type("two")
        time.sleep(0.3 * base.TIME_SCALE)
        still = "memo.txt — Text Editor is still open"

        sign_out()
        shows(ed, "Save changes to memo.txt?")
        shows(sh, still)
        check(not left(), "signed out with something unsaved")
        sign_out()                                                # again, while it waits
        time.sleep(1.0 * base.TIME_SCALE)
        check(ed.texts().count("Save changes to memo.txt?") == 1, f"asked twice: {ed.texts()}")
        press("Cancel")
        gone(still)
        sign_out()                                                # its question is still there: not a second one
        shows(sh, still)
        press("Cancel")
        gone(still)
        check(ed.texts().count("Save changes to memo.txt?") == 1, f"asked again on top: {ed.texts()}")
        ed.press("Cancel")
        time.sleep(1.5 * base.TIME_SCALE)
        check(not left() and ed.p.poll() is None and "twoone" in "".join(ed.texts()), f"Cancel didn't keep it: {ed.texts()[:12]}")

        os.kill(ed.p.pid, signal.SIGSTOP)                         # it hangs: not waited for
        sign_out()
        wait_for(left, 12, "to go on without an app that hangs")
        os.kill(ed.p.pid, signal.SIGCONT)

    for how in ("answered", "anyway"):
        with Session(work, "leaving-waits-" + how) as s:
            sh = MouseDriver(s, "xshell")
            ed = MouseDriver(s, "texteditor")
            time.sleep(0.5 * base.TIME_SCALE)
            ed.type("two")
            sign_out()
            shows(ed, "Save changes to Untitled?")
            shows(sh, "Untitled — Text Editor is still open")
            check(not left(), "signed out with something unsaved")
            if how == "answered": ed.press("Don't Save")
            else: press("Sign Out Anyway")
            wait_for(left, 10, f"to go on once it's {how}")


def s_leaving_programs(work):
    """Restarting waits for a program that runs in a Terminal, also with its window closed,
    and Settings' Restart and Shut Down wait as the Start menu's do. A shell that waits for
    a command, or one started in it, isn't anything to wait for."""
    # (The Terminal's shell is the desktop's $SHELL: zsh would stop at its first questions.)
    saved = os.environ.get("SHELL")
    os.environ["SHELL"] = "/bin/sh"
    try:
        leaving_programs(work)
    finally:
        if saved is None: del os.environ["SHELL"]
        else: os.environ["SHELL"] = saved


def leaving_programs(work):
    with Session(work, "leaving-programs") as s:
        sh = MouseDriver(s, "xshell")
        LEAVE, SESSION = 7, "com.freebsdx.Session"
        done = lambda what: s.read_log("compositor").count(f"headless: not {what}")

        def shows(what, secs=8):
            wait_for(lambda: any(t.strip() == what for t in sh.texts()), secs, f"{what!r} in {sh.texts()[-30:]}")

        def press(label):
            sh.screen()
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
            hits = [(int(x) + int(w) // 2, int(y) + int(h) // 2) for x, y, w, h, l in
                    re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block) if l.split("|")[-1] == label]
            check(hits, f"no control {label!r}")
            sh.ptr.click(sh.ox + hits[-1][0], sh.oy + hits[-1][1])
            time.sleep(0.8 * base.TIME_SCALE)

        def settings(button, yes):
            st = MouseDriver(s, "settings_app", "--open", "power")
            low = lambda label, most=700: sorted((y, x) for x, y, t in st.screen() if t == label and 100 < y < most)
            for _ in range(40):
                if low("Restart", 620): break
                st.ptr.wheel(960, 540, WHEEL_NOTCH)
            for label in (button, yes):
                y, x = low(label)[-1]
                st.ptr.click(st.ox + x + 10, st.oy + y + 8)
                time.sleep(0.4 * base.TIME_SCALE)
            return st
        running = "sleep is still running in Terminal"

        tm = MouseDriver(s, "terminal")
        time.sleep(1.0 * base.TIME_SCALE)
        tm.type("sleep 600")
        tm.key(28)
        time.sleep(0.5 * base.TIME_SCALE)
        tm.close()                                                # its window; the program goes on
        st = settings("Restart", "Restart Now")
        shows(running)
        check(done("restarting") == 0, "restarted with a program running")
        press("Cancel")
        wait_for(lambda: running not in [t.strip() for t in sh.texts()], 8, "Cancel to put it away")
        st.close()

        tm = MouseDriver(s, "terminal")                           # the same one again: ended, a shell in the shell
        time.sleep(1.0 * base.TIME_SCALE)
        tm.key(46, "c", ctrl=True)                                       # Ctrl+C
        tm.type("sh")
        tm.key(28)
        time.sleep(0.5 * base.TIME_SCALE)
        st = settings("Shut Down", "Shut Down Now")
        wait_for(lambda: done("powering off") == 1, 8, f"idle shells not to be waited for: {sh.texts()[-12:]}")
        st.close()

        tm.type("sleep 4")
        tm.key(28)
        time.sleep(0.4 * base.TIME_SCALE)
        st = settings("Restart", "Restart Now")
        wait_for(lambda: done("restarting") == 1, 15, "it to go on once the program has finished")


def s_leaving_copies(work):
    """Signing out waits for a copy to the desktop, here one with a question still open, and
    goes on once that's answered."""
    out = "Sign out asked for"
    with Session(work, "leaving-copies") as s:
        desk = os.path.join(s.home, "Desktop")
        os.makedirs(desk)
        for path, text in ((s.home, "new"), (desk, "old")):
            with open(os.path.join(path, "memo.txt"), "w") as f: f.write(text)

        class Icons(MouseDriver):
            def __init__(self, session):
                self.s, self.name = session, "desktop"
                self.p = session.start("desktop", [os.path.join(base.OUT, "files"), "--open", "desktop:"], FBX_UI_DUMP="1")
                wait_for(lambda: "Painting frame" in session.read_log("desktop"), 15, "the desktop's icons to paint")
                time.sleep(1.0 * base.TIME_SCALE)
                self.c = connect()
                self.ptr = Pointer()
                self.ox = self.oy = 0

        def shows(d, what, secs=8):
            wait_for(lambda: any(what in t for t in d.texts()), secs, f"{what!r} in {d.texts()[-30:]}")
        d = Icons(s)
        sh = MouseDriver(s, "xshell")
        f = MouseDriver(s, "files")
        shows(f, "memo.txt")
        f.press("memo.txt")
        f.key(46, "c", ctrl=True)
        shows(f, "Paste to put a copy somewhere")
        f.close()
        d.ptr.click(900, 500)
        d.key(47, "v", ctrl=True)
        shows(d, "That name is taken")
        d.ptr.click(400, 800)                                     # beside it: it isn't answered, and stays
        time.sleep(0.6 * base.TIME_SCALE)
        shows(d, "Keep Both")

        def press(label):
            sh.screen()
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
            hits = [(int(x) + int(w) // 2, int(y) + int(h) // 2) for x, y, w, h, l in
                    re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block) if l.split("|")[-1] == label]
            check(hits, f"no control {label!r}")
            sh.ptr.click(sh.ox + hits[-1][0], sh.oy + hits[-1][1])
            time.sleep(0.8 * base.TIME_SCALE)
        MouseDriver(s, "clock")                                   # a window over it
        time.sleep(1.0 * base.TIME_SCALE)
        sh.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 53, 0, 0, 0, 0)))
        shows(sh, "Task Manager")
        press("Sign Out")
        shows(sh, "Sign out?")
        press("Sign Out")
        shows(sh, "Copying or moving files needs an answer")          # and the question's over the window
        check(out not in s.read_log("compositor"), "signed out in the middle of a copy")
        d.press("Keep Both")
        wait_for(lambda: out in s.read_log("compositor"), 10, "it to go on once the copy is done")
        with open(os.path.join(desk, "memo (2).txt")) as g: check(g.read() == "new", "the copy isn't whole")
        with open(os.path.join(desk, "memo.txt")) as g: check(g.read() == "old", "the one there was changed")


def s_secure_keys(work):
    """Ctrl+Alt+Del and Ctrl+Alt+Esc (as the compositor gives them, SecureMenu): over the whole
    screen, Lock / Sign Out / Task Manager (Switch user only where there's desktop mode);
    Esc puts it away; Task Manager opens it; Sign Out asks first. Ctrl+Alt+Esc asks whether
    to force quit: Cancel keeps the desktop, Force quit ends it."""
    with Session(work, "secure-keys") as s:
        sh = MouseDriver(s, "xshell")

        def menu(what):
            sh.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 53, what, 0, 0, 0)))
            time.sleep(0.8 * base.TIME_SCALE)
        def shows(what, secs=8):
            wait_for(lambda: any(t.strip() == what for t in sh.texts()), secs, f"{what!r} in {sh.texts()[-40:]}")
        def gone(what):
            wait_for(lambda: not any(t.strip() == what for t in sh.texts()), 8, f"{what!r} still there")
        def press(label):
            sh.screen()
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
            hits = [(int(x) + int(w) // 2, int(y) + int(h) // 2) for x, y, w, h, l in
                    re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block) if l.split("|")[-1] == label]
            check(hits, f"no control {label!r}")
            sh.ptr.click(sh.ox + hits[-1][0], sh.oy + hits[-1][1])
            time.sleep(0.8 * base.TIME_SCALE)

        menu(0)
        for w in ("Lock", "Sign Out", "Task Manager", "Cancel"):
            shows(w)
        check(not any(t.strip() == "Switch user" for t in sh.texts()), "Switch user without desktop mode")
        sh.key(1)                                          # Esc
        gone("Task Manager")

        menu(0)
        press("Sign Out")
        shows("Sign out?")
        press("Cancel")
        gone("Sign out?")
        check(s.procs[0].poll() is None, "Cancel signed out")

        menu(0)
        press("Task Manager")
        gone("Sign Out")
        wait_for(lambda: session_pids("taskmanager"), 15, "Task Manager to start")

        menu(1)
        shows("Force quit your desktop?")
        press("Cancel")
        gone("Force quit your desktop?")
        time.sleep(1.0 * base.TIME_SCALE)
        check(s.procs[0].poll() is None, "Cancel ended the desktop")

        menu(1)
        shows("Force quit your desktop?")
        try:
            press("Force quit")
        except (BrokenPipeError, ConnectionResetError):
            pass                                           # (it ended as the button was let go)
        wait_for(lambda: s.procs[0].poll() is not None, 15, "the desktop to end after Force quit")
        check("Desktop stop asked for" in s.read_log("compositor"), "ended some other way")


def s_widgets(work):
    """Super+W, or the taskbar's button: the widgets board, each widget showing what its app
    has; Esc puts it away; from the keyboard a widget's menu removes it, and that's kept;
    "Add widgets" puts it back."""
    home = os.path.join(work, "widgets", "home")
    pictures = os.path.join(home, "Pictures")
    os.makedirs(pictures, exist_ok=True)
    write_png(os.path.join(pictures, "sunset.png"), 64, 48, (230, 120, 40))

    with Session(work, "widgets") as s:
        sh = MouseDriver(s, "xshell")

        def toggle():
            sh.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 51, 0, 0, 0, 0)))
            time.sleep(1.0 * base.TIME_SCALE)
        def has(what, secs=10):
            wait_for(lambda: any(what in t for t in sh.texts()), secs, f"{what!r} in {sh.texts()[-80:]}")
        def hasnt(what, secs=6):
            wait_for(lambda: not any(what in t for t in sh.texts()), secs, f"{what!r} still in {sh.texts()[-80:]}")
        def count(what):
            return sum(1 for t in sh.texts() if t.strip() == what)
        def control(starts):
            sh.screen()
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
            for x, y, w, h, rest in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block):
                if rest.split("|")[-1].startswith(starts):
                    return int(x) + int(w) // 2, int(y) + int(h) // 2
            raise Failed(f"no control {starts}: " + str(re.findall(r"\|([^|\n]*)\n", block)[:80]))
        def press(starts):
            x, y = control(starts)
            sh.ptr.click(sh.ox + x, sh.oy + y)
            time.sleep(0.6 * base.TIME_SCALE)
        def press_text(what):
            hits = [(x, y) for x, y, t in sh.screen() if t.strip() == what]
            check(hits, f"no {what!r} on the screen: {sh.texts()[-60:]}")
            sh.ptr.click(sh.ox + hits[-1][0] + 10, sh.oy + hits[-1][1] + 6)
            time.sleep(0.6 * base.TIME_SCALE)

        # Super+W: all seven, each with what its app has.
        toggle()
        has("Add widgets")
        for name in ("Weather", "Calendar", "Clock", "System", "Photos", "Notes", "Now playing"):
            has(name)
        has("Processor")
        wait_for(lambda: any(re.fullmatch(r"\d+%", t.strip()) for t in sh.texts()), 10, f"a percentage: {sh.texts()[-80:]}")
        # Each of the computer's readings, the disk's too: a dash is one that isn't known.
        hasnt("\u2014")
        has("sunset.png")
        has("Nothing playing")
        has("New note")
        sh.key(1)
        hasnt("Add widgets")

        # The taskbar's button opens it too.
        press("Widgets")
        has("Add widgets")

        # Down picks one; Tab goes on to a button, and the picked one isn't any more: one thing
        # is lit, and the Menu key has nothing to open.
        sh.key(108)
        sh.tab()
        wait_for(lambda: keyboard_on(sh), 5, "Tab to reach a button")
        sh.key(127)
        time.sleep(0.6 * base.TIME_SCALE)
        hasnt("Remove widget")

        # From the keyboard: Down picks the first (Weather), Menu its menu: removed, and kept.
        weathers = count("Weather")
        sh.key(108)
        sh.key(127)
        has("Remove widget")
        press_text("Remove widget")
        wait_for(lambda: count("Weather") < weathers, 6, f"Weather still there: {sh.texts()[-80:]}")
        sh.key(1)
        hasnt("Add widgets")
        toggle()
        has("Add widgets")
        check(count("Weather") < weathers, "the removed widget is back after opening again")

        # Add widgets: put it back.
        press("Add widgets")
        has("Choose the widgets on the board")
        press("Add Weather")
        wait_for(lambda: any(t.strip() == "Remove" for t in sh.texts()), 6, f"no Remove: {sh.texts()[-60:]}")
        press("Done adding widgets")
        wait_for(lambda: count("Weather") >= weathers, 6, f"Weather isn't back: {sh.texts()[-80:]}")
        sh.key(1)
        hasnt("Add widgets")

        # "New note" twice: the second one is written in the Notes that's there.
        for again in (False, True):
            toggle()
            has("New note")
            x, y = next((x, y) for x, y, t in sh.screen() if t.strip().endswith("New note"))
            sh.ptr.click(sh.ox + x + 10, sh.oy + y + 6)
            hasnt("Add widgets")
            wait_for(lambda: session_pids("notes", exact=True), 10, "Notes to start")
            time.sleep(2 * base.TIME_SCALE)
        check(len(session_pids("notes", exact=True)) == 1, "another Notes was started for the second note")

        # While something plays its player says where it is each second: what Tab is on stays
        # on (the cards were made anew each time). Another song is shown at once.
        player, at = connect(), 0
        def plays(title):
            nonlocal at
            at += 1000
            player.send(xbus_msg("com.freebsdx.MediaPlayer", 8, struct.pack("<80s60s40sIIIBBBB60x", title.encode(), b"The Band", b"", at, 200000, 50, 1, 0, 0, 0)))
            time.sleep(0.4 * base.TIME_SCALE)
        try:
            toggle()
            has("Add widgets")
            plays("First Song")
            has("First Song")
            for _ in range(30):
                sh.tab()
                if keyboard_on(sh) == "Pause":
                    break
            check(keyboard_on(sh) == "Pause", f"Tab to the board's Pause: {keyboard_on(sh)}")
            for _ in range(3):
                plays("First Song")
            check(keyboard_on(sh) == "Pause", f"the keyboard left Pause while the song went on: {keyboard_on(sh)}")
            plays("Second Song")
            has("Second Song")
        finally:
            player.close()


def s_start_korean(work):
    """The Start menu in Korean: what it asks before signing out, restarting and shutting
    down is in Korean too (it was in English). Each is asked and cancelled."""
    home = os.path.join(work, "start-korean", "home")
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, ".freebsdx-locale"), "w") as f:     # (the desktop's, which it tells each app)
        f.write("ko_KR.UTF-8\n")
    with Session(work, "start-korean") as s:
        sh = MouseDriver(s, "xshell", env={"FBX_LOCALE": "ko_KR.UTF-8"})
        sh.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 48, 0, 0, 0, 0)))
        time.sleep(1.0 * base.TIME_SCALE)
        def press(what):
            wait_for(lambda: control_at(s, sh, what), 8, f"{what!r}: {sh.texts()[-40:]}")
            x, y = control_at(s, sh, what)
            sh.ptr.click(sh.ox + x, sh.oy + y)
            time.sleep(0.6 * base.TIME_SCALE)
        for way, asks in (("로그아웃", "로그아웃할까요?"), ("다시 시작", "컴퓨터를 다시 시작할까요?"), ("시스템 종료", "컴퓨터를 종료할까요?")):
            press(way)
            wait_for(lambda: any(t.strip().startswith(asks) for t in sh.texts()), 6, f"{asks!r}: {sh.texts()[-20:]}")
            press("취소")


def s_own_desktop(work):
    """Each person's own desktop (xsessiond_desktop, design §17): xsessiond starts the sign-in
    screen itself, as xgreeter; a wrong password there starts nothing, a right one hands over:
    the sign-in screen ends and xsessiond starts that person's desktop with their own home,
    environment and socket, and nothing of its own. Signing out ends it and the sign-in screen
    comes back, where a PIN may be used now (a wrong one refused); stopping xsessiond ends the
    sign-in screen. Made-up accounts, headless; in its
    test mode xsessiond changes nobody's uid (everything runs as us)."""
    accts = os.path.join(work, "own-accts")
    run = os.path.join(work, "own-run")
    etc = os.path.join(accts, "etc")
    home, greeter_home = os.path.join(accts, "home", "sam"), os.path.join(accts, "greeter")
    for d in (etc, os.path.join(accts, "dev"), os.path.join(home, ".config", "freebsd-x"), greeter_home, run):
        os.makedirs(d, exist_ok=True)
    with open(os.path.join(home, ".config", "freebsd-x", "config"), "w") as f:
        f.write("welcome.done=1\n")
    uid = os.getuid()
    hash_ = subprocess.run(["openssl", "passwd", "-6", "-salt", "fbxe2e00", "sampass"],
                           capture_output=True, text=True, check=True).stdout.strip()
    with open(os.path.join(etc, "master.passwd"), "w") as f:
        f.write("root:*:0:0::0:0:Charlie &:/root:/bin/sh\n"
                f"sam:{hash_}:{uid}:{uid}::0:0:Sam Lee:{home}:/bin/sh\n"
                f"xgreeter:*:{uid}:{uid}::0:0:FreeBSD-X sign-in screen:{greeter_home}:/usr/sbin/nologin\n")
    os.chmod(os.path.join(etc, "master.passwd"), 0o600)
    with open(os.path.join(etc, "group"), "w") as f:
        f.write(f"video:*:44:\nsam:*:{uid}:\n")
    subprocess.run(["/usr/sbin/pwd_mkdb", "-d", etc, "-p", os.path.join(etc, "master.passwd")], check=True)
    greeter_sock = os.path.join(run, "xdg", "xgreeter", "freebsdx.sock")
    desk_sock = os.path.join(run, "xdg", "sam", "freebsdx.sock")
    s = Session(work, "own-desktop")
    xs = lambda: s.read_log("xsessiond")
    saved_sock = base.SOCK
    try:
        s.start("xsessiond", [os.path.join(base.OUT, "xsessiond")],
                XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(base.OUT, "freebsdx")),
                XSESSIOND_ACCOUNTS=accts, XSESSIOND_FAKE_VT=os.path.join(accts, "vt.log"),
                XSESSIOND_DEV_PREFIX=accts + "/dev/", XSESSIOND_DESKTOP_TEST=run,
                XSESSIOND_SESSION_SCRIPT=os.path.join(ROOT, "core", "xserver", "session", "freebsdx-session"),
                FBX_TEST_PASSWD=os.path.join(etc, "passwd"))
        wait_for(lambda: "the sign-in screen started" in xs(), 10, "xsessiond to start the sign-in screen")
        wait_for(lambda: os.path.exists(greeter_sock), 20, "the sign-in screen's socket")
        time.sleep(1.0 * base.TIME_SCALE)
        greeter_log = os.path.join(greeter_home, ".local", "state", "freebsdx", "freebsdx.log")
        check(os.path.exists(greeter_log), "the sign-in screen's log isn't in its own home")

        # The sign-in screen's app, on the sign-in screen's socket.
        base.SOCK = greeter_sock
        d = MouseDriver(s, "xlogin", env={"XBUS_SOCKET": greeter_sock})
        def controls():
            d.screen()
            block = s.read_log("xlogin").rsplit("[ui-dump] begin", 1)[1]
            return [(int(x) + int(w) // 2, int(y) + int(h) // 2, rest.split("|")[-1])
                    for x, y, w, h, rest in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block)]
        wait_for(lambda: any(t.strip() == "Sam Lee" for t in d.texts()), 10, f"Sam Lee in {d.texts()[:30]}")
        check(not any("sign-in screen" in t for t in d.texts()), "xgreeter is offered as a person")
        hits = [(x, y) for x, y, l in controls() if l == "sam" or l.startswith("sam,")]
        if hits:
            d.ptr.click(d.ox + hits[0][0], d.oy + hits[0][1])
            time.sleep(0.6 * base.TIME_SCALE)

        # Wrong: nothing started, still signing in.
        d.type("nope")
        d.enter()
        wait_for(lambda: any("That password isn't right" in t for t in d.texts()), 10, "the wrong password refused")
        check("signed in:" not in xs() and "desktop started" not in xs(), "a wrong password started a desktop")
        time.sleep(3.0 * base.TIME_SCALE)                 # (the wait after a wrong one)

        # Right: handed over.
        d.type("sampass")
        try:
            d.enter()
        except OSError:
            pass                                          # (it ends at the key press: the release finds it gone)
        wait_for(lambda: "signed in: sam" in xs(), 15, "xsessiond to take the sign-in")
        wait_for(lambda: "sam's desktop started" in xs(), 15, "sam's desktop")
        wait_for(lambda: os.path.exists(desk_sock), 20, "sam's desktop's socket")
        check(xs().count("the sign-in screen started") == 1, "the sign-in screen came back at once")
        check("Signed in: sam (their own desktop)" in open(greeter_log, errors="replace").read(),
              "the sign-in screen didn't say it handed over")
        try:
            d.close()
        except Exception:
            pass

        # Their desktop: their home, their socket, nothing of xsessiond's.
        leader = int(re.findall(r"sam's desktop started \(pid (\d+)\)", xs())[-1])
        kids = subprocess.run(["pgrep", "-P", str(leader)], capture_output=True, text=True).stdout.split()
        prog = lambda k: (subprocess.run(["ps", "-o", "command=", "-p", k], capture_output=True, text=True).stdout.split() or [""])[0]
        comp = [k for k in kids if os.path.basename(prog(k)) == "freebsdx"]
        check(comp, f"no compositor under {leader}: {kids}")
        env = ""
        def told():
            # For about one program in 30 the kernel never tells (session_pids): then what it started
            # says it, which has the same.
            nonlocal env
            below = subprocess.run(["pgrep", "-P", comp[0]], capture_output=True, text=True).stdout.split()
            for pid in [comp[0], *below]:
                env = subprocess.run(["procstat", "-e", pid], capture_output=True, text=True).stdout
                if "HOME=" in env: return True
            return False
        wait_for(told, 10, "sam's desktop's environment")
        for want in (f"HOME={home}", "USER=sam", "LOGNAME=sam", f"XBUS_SOCKET={desk_sock}",
                     f"XDG_RUNTIME_DIR={os.path.dirname(desk_sock)}"):
            check(want in env, f"sam's desktop lacks {want}: {env[:600]}")
        for leak in ("XSESSIOND_COMPOSITOR", "XSESSIOND_ACCOUNTS", "XSESSIOND_DESKTOP_TEST"):
            check(leak not in env, f"xsessiond's own {leak} reached sam's desktop")
        args = subprocess.run(["ps", "-o", "command=", "-p", comp[0]], capture_output=True, text=True).stdout
        check("--session" in args, f"not started as a person's desktop: {args}")
        check(os.path.exists(os.path.join(home, ".local", "state", "freebsdx", "freebsdx.log")), "sam's log isn't in sam's home")

        # Signing out: the desktop ends, the sign-in screen comes back.
        # (From outside it, as from a console: found by XDG_RUNTIME_DIR alone.)
        outside = {k: v for k, v in os.environ.items() if k != "XBUS_SOCKET"}
        outside["XDG_RUNTIME_DIR"] = os.path.dirname(desk_sock)
        out = subprocess.run([os.path.join(base.OUT, "xsession"), "sign-out"], env=outside,
                             capture_output=True, text=True, timeout=10)
        check(out.returncode == 0, f"xsession sign-out: {out.stdout} {out.stderr}")
        wait_for(lambda: "sam's desktop ended" in xs(), 15, "sam's desktop to end")
        wait_for(lambda: xs().count("the sign-in screen started") == 2, 15, "the sign-in screen again")
        check("not starting it again" not in xs(), "xsessiond gave up")
        check(subprocess.run(["pgrep", "-P", str(leader)], capture_output=True).returncode != 0, "sam's desktop left processes")

        # A PIN (pin.h), kept as Settings keeps it (a crypt(3) SHA-512 hash, the digits beside):
        # the sign-in screen that came back asks for it (the password was given since xsessiond
        # started), a wrong one starts nothing, the right one starts the desktop, no Enter.
        pin_hash = subprocess.run(["openssl", "passwd", "-6", "-salt", "fbxpin00", "2580"],
                                  capture_output=True, text=True, check=True).stdout.strip()
        with open(os.path.join(accts, "pins"), "w") as f:
            f.write(f"sam:4:{pin_hash}\n")
        os.chmod(os.path.join(accts, "pins"), 0o600)
        wait_for(lambda: os.path.exists(greeter_sock), 20, "the sign-in screen's socket again")
        time.sleep(1.0 * base.TIME_SCALE)
        d = MouseDriver(s, "xlogin", env={"XBUS_SOCKET": greeter_sock})
        wait_for(lambda: any(t.strip() == "Sam Lee" for t in d.texts()), 10, f"Sam Lee in {d.texts()[:30]}")
        hits = [(x, y) for x, y, l in controls() if l == "sam" or l.startswith("sam,")]
        if hits:
            d.ptr.click(d.ox + hits[0][0], d.oy + hits[0][1])
            time.sleep(0.6 * base.TIME_SCALE)
        wait_for(lambda: any(l == "Use my password instead" for *_, l in controls()), 10, "the PIN to be asked for")
        d.type("1111")                                    # (tried at the fourth digit)
        wait_for(lambda: any("That PIN isn't right" in t for t in d.texts()), 10, "the wrong PIN refused")
        check(xs().count("signed in: sam") == 1, "a wrong PIN started a desktop")
        check("a wrong PIN for sam (1 in a row)" in xs(), "xsessiond doesn't count the wrong PIN")
        time.sleep(1.5 * base.TIME_SCALE)                 # (a second's wait after it)
        try:
            d.type("2580")
        except OSError:
            pass                                          # (it ends at the last digit)
        wait_for(lambda: xs().count("signed in: sam") == 2, 15, "the right PIN to sign in")
        wait_for(lambda: xs().count("sam's desktop started") == 2, 15, "sam's desktop, by PIN")
        check("2580" not in xs() + open(greeter_log, errors="replace").read(), "the PIN is in a log")
        try:
            d.close()
        except Exception:
            pass
        wait_for(lambda: os.path.exists(desk_sock), 20, "sam's desktop's socket again")
        time.sleep(1.0 * base.TIME_SCALE)
        out = subprocess.run([os.path.join(base.OUT, "xsession"), "sign-out"], env=outside,
                             capture_output=True, text=True, timeout=10)
        check(out.returncode == 0, f"xsession sign-out again: {out.stdout} {out.stderr}")
        wait_for(lambda: xs().count("the sign-in screen started") == 3, 15, "the sign-in screen a third time")
        again = int(re.findall(r"the sign-in screen started \(pid (\d+)\)", xs())[-1])
    finally:
        base.SOCK = saved_sock
        s.__exit__(None, None, None)
    # xsessiond stopped: the sign-in screen with it.
    wait_for(lambda: subprocess.run(["pgrep", "-s", str(again)], capture_output=True).returncode != 0, 10,
             "the sign-in screen to end with xsessiond")


def s_autologin(work):
    """A live USB stick (xsessiond_autologin): that person's desktop at once, with no sign-in
    screen before it, and the sign-in screen once they sign out. Root's desktop is never
    started that way, nor one of somebody else, nor anybody's on a system that isn't the
    live stick: the sign-in screen instead.
    Made-up accounts, headless, as in own-desktop."""
    accts = os.path.join(work, "au-accts")
    etc = os.path.join(accts, "etc")
    home, greeter_home = os.path.join(accts, "home", "live"), os.path.join(accts, "greeter")
    for d in (etc, os.path.join(accts, "dev"), os.path.join(home, ".config", "freebsd-x"), greeter_home):
        os.makedirs(d, exist_ok=True)
    with open(os.path.join(home, ".config", "freebsd-x", "config"), "w") as f:
        f.write("welcome.done=1\n")
    uid = os.getuid()
    with open(os.path.join(etc, "master.passwd"), "w") as f:
        f.write("root:*:0:0::0:0:Charlie &:/root:/bin/sh\n"
                f"live:*:{uid}:{uid}::0:0:Live:{home}:/bin/sh\n"
                f"sam:*:{uid}:{uid}::0:0:Sam:{home}:/bin/sh\n"
                f"xgreeter:*:{uid}:{uid}::0:0:FreeBSD-X sign-in screen:{greeter_home}:/usr/sbin/nologin\n")
    os.chmod(os.path.join(etc, "master.passwd"), 0o600)
    with open(os.path.join(etc, "group"), "w") as f:
        f.write(f"video:*:44:\nlive:*:{uid}:\n")
    mark = os.path.join(accts, "freebsdx-live")
    open(mark, "w").close()
    subprocess.run(["/usr/sbin/pwd_mkdb", "-d", etc, "-p", os.path.join(etc, "master.passwd")], check=True)

    for who, stick in (("live", True), ("live", False), ("sam", True), ("root", True), ("nobody-here", True)):
        name = who[:4] + ("" if stick else "2")
        run = os.path.join(work, "au-" + name)
        os.makedirs(run, exist_ok=True)
        s = Session(work, "autologin-" + name)
        xs = lambda: s.read_log("xsessiond")
        try:
            s.start("xsessiond", [os.path.join(base.OUT, "xsessiond")],
                    XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(base.OUT, "freebsdx")),
                    XSESSIOND_ACCOUNTS=accts, XSESSIOND_FAKE_VT=os.path.join(accts, "vt.log"),
                    XSESSIOND_DEV_PREFIX=accts + "/dev/", XSESSIOND_DESKTOP_TEST=run,
                    XSESSIOND_SESSION_SCRIPT=os.path.join(ROOT, "core", "xserver", "session", "freebsdx-session"),
                    XSESSIOND_AUTOLOGIN=who, XSESSIOND_LIVE_MARK=mark if stick else mark + "-no", FBX_TEST_PASSWD=os.path.join(etc, "passwd"))
            if who != "live" or not stick:
                wait_for(lambda: "the sign-in screen started" in xs(), 10, f"the sign-in screen, not {who}'s desktop")
                check((f'no desktop for "{who}"' if stick else "this isn't the live stick") in xs() and "desktop started" not in xs(), f"{who}: {xs()}")
                continue
            sock = os.path.join(run, "xdg", "live", "freebsdx.sock")
            wait_for(lambda: "live's desktop started" in xs(), 10, "live's desktop")
            wait_for(lambda: os.path.exists(sock), 20, "live's desktop's socket")
            check("the sign-in screen started" not in xs(), "a sign-in screen came first")
            time.sleep(1.0 * base.TIME_SCALE)
            env = {k: v for k, v in os.environ.items() if k != "XBUS_SOCKET"}
            env["XDG_RUNTIME_DIR"] = os.path.dirname(sock)
            out = subprocess.run([os.path.join(base.OUT, "xsession"), "sign-out"], env=env,
                                 capture_output=True, text=True, timeout=10)
            check(out.returncode == 0, f"xsession sign-out: {out.stdout} {out.stderr}")
            wait_for(lambda: "live's desktop ended" in xs(), 15, "live's desktop to end")
            wait_for(lambda: "the sign-in screen started" in xs(), 15, "the sign-in screen after signing out")
            check(xs().count("live's desktop started") == 1, "signed in again by itself")
        finally:
            s.__exit__(None, None, None)


def s_switch_user(work):
    """Switching user without signing out (design §17 step 5), headless with made-up people
    and xsessiond's test seat: `xsession switch-user` sends Sam's desktop behind, still running,
    and the sign-in screen comes, marking Sam "Signed in" (behind, Sam's goes quiet); Alex signs
    in to a desktop of their own, and `xsession who` counts the others signed in. A wrong password for Sam brings nothing back; past the limit (two here) Kim is told
    so; Sam's right one ends the sign-in screen and brings Sam's desktop back, unlocked.
    Signing out ends only that one desktop; the other stays."""
    accts = os.path.join(work, "sw-accts")
    run = os.path.join(work, "sw-run")
    etc = os.path.join(accts, "etc")
    greeter_home = os.path.join(accts, "greeter")
    people = {"sam": ("Sam Lee", "sampass"), "alex": ("Alex Kim", "alexpass"), "kim": ("Kim Park", "kimpass")}
    homes = {u: os.path.join(accts, "home", u) for u in people}
    for d in (etc, os.path.join(accts, "dev"), greeter_home, run, *[os.path.join(h, ".config", "freebsd-x") for h in homes.values()]):
        os.makedirs(d, exist_ok=True)
    for h in homes.values():
        with open(os.path.join(h, ".config", "freebsd-x", "config"), "w") as f:
            f.write("welcome.done=1\n")
    seat_dev = os.path.join(accts, "dev", "seat")
    open(seat_dev, "w").close()
    uid = os.getuid()
    lines = ["root:*:0:0::0:0:Charlie &:/root:/bin/sh\n"]
    for u, (name, pw) in people.items():
        h = subprocess.run(["openssl", "passwd", "-6", "-salt", "fbxe2e00", pw], capture_output=True, text=True, check=True).stdout.strip()
        lines.append(f"{u}:{h}:{uid}:{uid}::0:0:{name}:{homes[u]}:/bin/sh\n")
    lines.append(f"xgreeter:*:{uid}:{uid}::0:0:FreeBSD-X sign-in screen:{greeter_home}:/usr/sbin/nologin\n")
    with open(os.path.join(etc, "master.passwd"), "w") as f:
        f.writelines(lines)
    os.chmod(os.path.join(etc, "master.passwd"), 0o600)
    with open(os.path.join(etc, "group"), "w") as f:
        f.write(f"video:*:44:\nsam:*:{uid}:\n")
    subprocess.run(["/usr/sbin/pwd_mkdb", "-d", etc, "-p", os.path.join(etc, "master.passwd")], check=True)
    greeter_sock = os.path.join(run, "xdg", "xgreeter", "freebsdx.sock")
    sock_of = lambda u: os.path.join(run, "xdg", u, "freebsdx.sock")
    s = Session(work, "switch-user")
    xs = lambda: s.read_log("xsessiond")
    greeters = lambda: xs().count("the sign-in screen started")
    desk_log = lambda u: open(os.path.join(homes[u], ".local", "state", "freebsdx", "freebsdx.log"), errors="replace").read()
    leader = lambda u: int(re.findall(rf"{u}'s desktop started \(pid (\d+)\)", xs())[-1])
    alive = lambda u: subprocess.run(["pgrep", "-s", str(leader(u))], capture_output=True).returncode == 0
    saved_sock = base.SOCK

    def at_sign_in(n):
        """The n-th sign-in screen, up: a driver on it."""
        wait_for(lambda: greeters() >= n, 15, f"sign-in screen #{n}")
        wait_for(lambda: os.path.exists(greeter_sock), 20, f"sign-in screen #{n}'s socket")
        time.sleep(1.0 * base.TIME_SCALE)
        base.SOCK = greeter_sock
        return MouseDriver(s, "xlogin", env={"XBUS_SOCKET": greeter_sock})

    def choose(d, u):
        name = people[u][0]
        wait_for(lambda: any(t.strip() == name for t in d.texts()), 10, f"{name} on the sign-in screen")
        d.screen()
        block = s.read_log("xlogin").rsplit("[ui-dump] begin", 1)[1]
        for x, y, w, h, rest in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block):
            label = rest.split("|")[-1]
            if label == name or label.startswith(name + ","):
                d.ptr.click(d.ox + int(x) + int(w) // 2, d.oy + int(y) + int(h) // 2)
                time.sleep(0.6 * base.TIME_SCALE)
                return
        check(False, f"no {name} to choose in {block[-1500:]}")

    def enter(d, pw):
        d.type(pw)
        try:
            d.enter()
        except OSError:
            pass                                          # (it ends at the key press)

    def done(d):
        try:
            d.close()
        except Exception:
            pass

    def who(u):
        """`xsession who` on u's desktop: (can switch, others signed in)."""
        outside = {k: v for k, v in os.environ.items() if k != "XBUS_SOCKET"}
        outside["XDG_RUNTIME_DIR"] = os.path.dirname(sock_of(u))
        out = subprocess.run([os.path.join(base.OUT, "xsession"), "who"], env=outside, capture_output=True, text=True, timeout=10)
        check(out.returncode == 0, f"xsession who ({u}): {out.stdout} {out.stderr}")
        m = re.search(r"Switch user: (yes|no)\nOthers signed in: (\d+)", out.stdout)
        check(m is not None, f"xsession who ({u}) said {out.stdout!r}")
        return m.group(1) == "yes", int(m.group(2))

    def switch_user(u):
        outside = {k: v for k, v in os.environ.items() if k != "XBUS_SOCKET"}
        outside["XDG_RUNTIME_DIR"] = os.path.dirname(sock_of(u))
        out = subprocess.run([os.path.join(base.OUT, "xsession"), "switch-user"], env=outside,
                             capture_output=True, text=True, timeout=10)
        check(out.returncode == 0, f"xsession switch-user ({u}): {out.stdout} {out.stderr}")
        wait_for(lambda: f"{u}'s desktop went behind" in xs(), 15, f"{u}'s desktop to go behind")

    try:
        s.start("xsessiond", [os.path.join(base.OUT, "xsessiond")],
                XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(base.OUT, "freebsdx")),
                XSESSIOND_ACCOUNTS=accts, XSESSIOND_FAKE_VT=os.path.join(accts, "vt.log"),
                XSESSIOND_DEV_PREFIX=accts + "/dev/", XSESSIOND_DESKTOP_TEST=run, XSESSIOND_DESKTOPS="2",
                XSESSIOND_SESSION_SCRIPT=os.path.join(ROOT, "core", "xserver", "session", "freebsdx-session"),
                FBX_TEST_PASSWD=os.path.join(etc, "passwd"), FBX_TEST_SEAT=seat_dev)

        # Sam signs in, then switches user: still running, behind.
        d = at_sign_in(1)
        choose(d, "sam")
        enter(d, "sampass")
        wait_for(lambda: "sam's desktop started" in xs(), 15, "sam's desktop")
        done(d)
        wait_for(lambda: os.path.exists(sock_of("sam")), 20, "sam's desktop's socket")
        wait_for(lambda: "a test seat from xsessiond" in desk_log("sam"), 15, "sam's desktop to take the test seat")
        time.sleep(2.0 * base.TIME_SCALE)
        check(who("sam") == (True, 0), f"sam alone: {who('sam')}")
        switch_user("sam")
        check(alive("sam"), "sam's desktop ended when it went behind")
        wait_for(lambda: "Switched user: this desktop is open behind" in desk_log("sam"), 10, "sam's desktop to say it's behind")
        wait_for(lambda: "Behind: sound off, players paused" in desk_log("sam"), 10, "sam's desktop to go quiet behind")

        # The sign-in screen marks Sam; Alex signs in to their own.
        d = at_sign_in(2)
        wait_for(lambda: "Signed in" in [t.strip() for t in d.texts()], 10, f"Sam marked signed in: {d.texts()[:30]}")
        choose(d, "alex")
        enter(d, "alexpass")
        wait_for(lambda: "alex's desktop started" in xs(), 15, "alex's desktop")
        done(d)
        check(alive("sam"), "sam's desktop ended when alex signed in")
        wait_for(lambda: os.path.exists(sock_of("alex")), 20, "alex's desktop's socket")
        wait_for(lambda: "a test seat from xsessiond" in desk_log("alex"), 15, "alex's desktop to take the test seat")
        time.sleep(2.0 * base.TIME_SCALE)
        check(who("alex") == (True, 1), f"alex with sam behind: {who('alex')}")
        switch_user("alex")

        # Wrong for Sam: nothing comes back. Kim: past the limit. Sam, right: Sam's back.
        d = at_sign_in(3)
        choose(d, "sam")
        enter(d, "nope")
        wait_for(lambda: any("That password isn't right" in t for t in d.texts()), 10, "the wrong password refused")
        check("switching to sam's desktop" not in xs(), "a wrong password brought sam's desktop back")
        time.sleep(3.0 * base.TIME_SCALE)                 # (the wait after a wrong one)
        choose(d, "kim")
        enter(d, "kimpass")
        wait_for(lambda: any("As many people are signed in" in t for t in d.texts()), 10, "kim told there are too many")
        check("kim's desktop started" not in xs(), "a third desktop started past the limit")
        choose(d, "sam")
        enter(d, "sampass")
        wait_for(lambda: "switching to sam's desktop" in xs(), 15, "xsessiond to switch to sam's")
        wait_for(lambda: "sam's desktop came back in front" in xs(), 15, "sam's desktop in front again")
        done(d)
        wait_for(lambda: "Back in front: signed in again" in desk_log("sam"), 10, "sam's desktop to unlock")
        check(who("sam") == (True, 1), f"sam back, alex behind: {who('sam')}")
        check(greeters() == 3, f"a sign-in screen started after switching back ({greeters()})")
        check("sam's desktop started" in xs() and xs().count("sam's desktop started") == 1, "a second desktop for sam")
        check(alive("alex"), "alex's desktop ended when sam came back")

        # Sam signs out: only Sam's ends; Alex's comes back from the sign-in screen.
        outside = {k: v for k, v in os.environ.items() if k != "XBUS_SOCKET"}
        outside["XDG_RUNTIME_DIR"] = os.path.dirname(sock_of("sam"))
        out = subprocess.run([os.path.join(base.OUT, "xsession"), "sign-out"], env=outside, capture_output=True, text=True, timeout=10)
        check(out.returncode == 0, f"xsession sign-out: {out.stdout} {out.stderr}")
        wait_for(lambda: "sam's desktop ended" in xs(), 15, "sam's desktop to end")
        check(alive("alex"), "alex's desktop ended when sam signed out")
        d = at_sign_in(4)
        check("Signed in" in [t.strip() for t in d.texts()], "alex isn't marked signed in")
        choose(d, "alex")
        enter(d, "alexpass")
        wait_for(lambda: "alex's desktop came back in front" in xs(), 15, "alex's desktop in front again")
        done(d)
        check("not starting it again" not in xs(), "xsessiond gave up")
    finally:
        base.SOCK = saved_sock
        s.__exit__(None, None, None)


def s_welcome(work):
    """The welcome (#41). A new person's first sign-in opens it, once: it's marked seen, and
    the next sign-in doesn't. Run again (as from Settings) its pages set the name (through
    a test copy of the root service, as for accounts), light or dark, the taskbar's pins
    (the taskbar follows at once); a page can be skipped; "Get going" closes it. Nothing it
    asks is denied, and another program can't set what it may."""
    # A first sign-in: no settings yet.
    for again in (False, True):
        with Session(work, "welcome-first", config=False) as s:
            s.shell()
            cfg = os.path.join(s.home, ".config", "freebsd-x", "config")
            launched = lambda: re.search(r"Launching: \S*/welcome\b", s.read_log("xshell"))
            if not again:
                wait_for(launched, 15, "the welcome to be opened")
                wait_for(lambda: os.path.exists(cfg) and "welcome.done=1" in open(cfg).read(), 15, "welcome.done to be set")
            else:
                time.sleep(4.0 * base.TIME_SCALE)
                check(not launched(), "the welcome opened again on the next sign-in")

    accts = os.path.join(work, "welcome-accounts")
    etc = os.path.join(accts, "etc")
    os.makedirs(etc, exist_ok=True)
    os.makedirs(os.path.join(accts, "dev"), exist_ok=True)
    os.environ["FBX_ACCOUNTS_ETC"] = etc
    try:
        with Session(work, "welcome") as s:
            uid = os.getuid()
            with open(os.path.join(etc, "master.passwd"), "w") as f:
                f.write("root:*:0:0::0:0:Charlie &:/root:/bin/sh\n"
                        f"sam:*:{uid}:{uid}::0:0:Sam Lee:{s.home}:/bin/sh\n")
            os.chmod(os.path.join(etc, "master.passwd"), 0o600)
            with open(os.path.join(etc, "group"), "w") as f:
                f.write(f"video:*:44:\nsam:*:{uid}:\n")      # (everyone added is put in video: the GPU)
            subprocess.run(["/usr/sbin/pwd_mkdb", "-d", etc, "-p", os.path.join(etc, "master.passwd")], check=True)
            s.start("xsessiond", [os.path.join(base.OUT, "xsessiond")],
                    XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(base.OUT, "freebsdx")),
                    XSESSIOND_ACCOUNTS=accts, XSESSIOND_FAKE_VT=os.path.join(accts, "vt.log"),
                    XSESSIOND_DEV_PREFIX=accts + "/dev/")
            wait_for(lambda: os.path.exists(os.path.join(s.runtime, "no-xsessiond")), 10, "the test root service")
            sh = MouseDriver(s, "xshell")
            check(not re.search(r"Launching: \S*/welcome\b", s.read_log("xshell")), "the welcome opened for someone who'd seen it")

            # Only the welcome may set what it does.
            send("com.freebsdx.Configuration", 0x02, b"shell.tiles".ljust(32, b"\0") + b"wifi".ljust(224, b"\0"))
            time.sleep(0.5 * base.TIME_SCALE)
            check("shell.tiles=wifi\n" not in open(os.path.join(s.home, ".config", "freebsd-x", "config")).read(),
                  "another program set the Quick Settings tiles")

            denied = lambda: re.findall(r"[^\n]*DENIED[^\n]*", s.read_log("compositor"))
            before = len(denied())                         # (that one, refused as it should be)
            w = MouseDriver(s, "welcome", "--open", "again")

            def shows(what, secs=8):
                wait_for(lambda: any(t.strip() == what for t in w.texts()), secs, f"{what!r} in {w.texts()[:60]}")
            def control(starts, who=None):
                who = who or w
                who.screen()
                block = s.read_log(who.name).rsplit("[ui-dump] begin", 1)[1]
                found = [(int(x) + int(cw) // 2, int(y) + int(ch) // 2, rest.split("|")[-1])
                         for x, y, cw, ch, rest in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block)
                         if rest.split("|")[-1].startswith(starts)]
                found.sort(key=lambda f: f[2] != starts)      # ("Skip", not "Skip setup")
                return found[0][:2] if found else None
            def press(starts):
                at = control(starts)
                check(at, f"no {starts!r} control: {w.texts()[:60]}")
                w.ptr.click(w.ox + at[0], w.oy + at[1])
                time.sleep(0.8 * base.TIME_SCALE)
            gecos = lambda: next((l.split(":")[7] for l in open(os.path.join(etc, "master.passwd")) if l.startswith("sam:")), None)

            # 1: Hello — the name it has, changed.
            shows("Step 1 of 7")
            shows("Welcome")
            wait_for(lambda: any("Sam Lee" in t for t in w.texts()), 8, f"the name in {w.texts()[:40]}")
            for _ in range(10):
                w.key(14)
            w.type("Alex Doe")
            press("Next")
            shows("Step 2 of 7")
            wait_for(lambda: gecos() == "Alex Doe", 10, f"the new name (it's {gecos()!r})")

            # 2: Wi-Fi, skipped. 3: light, then on.
            press("Skip")
            shows("Make it yours")
            press("Light")
            wait_for(lambda: (r := call("com.freebsdx.Theme", 1)) is not None and struct.unpack_from("<I", r, 44)[0] == 0,
                     8, "the light theme")
            wait_for(lambda: any(t.strip() == "✓ Light" for t in w.texts()), 8, f"Light chosen: {w.texts()[:40]}")
            press("Next")
            shows("Your picture")
            press("Skip")
            shows("Your privacy")
            press("Next")

            # 6: Notes pinned; the taskbar follows.
            shows("Your taskbar")
            check(control("Notes", sh) is None, "Notes is on the taskbar to start with")
            press("Pin Notes")
            press("Next")
            shows("You're all set")
            cfg = lambda: open(os.path.join(s.home, ".config", "freebsd-x", "config")).read()
            wait_for(lambda: "shell.pinned=com.freebsdx.notes\n" in cfg(), 8, "the pins kept")
            wait_for(lambda: control("Notes", sh), 8, "Notes on the taskbar")
            shows("Super+W")

            # Get going: closed.
            press("Get going")
            wait_for(lambda: w.p.poll() is not None, 8, "the welcome to close")
            check(len(denied()) == before, f"something the welcome asked was denied: {denied()[before:][:5]}")
    finally:
        del os.environ["FBX_ACCOUNTS_ETC"]


def s_settings(work):
    """Settings: a page at a time, found by searching and gone back from; what was moved in
    from the shell's panels works and is remembered; and no other app can do the same."""
    with Session(work, "settings") as s:
        s.shell()
        st = MouseDriver(s, "settings_app")
        check("on no page" not in s.read_log("settings_app"), "the list names what isn't there")

        def shows(st, what, why=""):
            is_it = what if callable(what) else (lambda t: t == what)
            wait_for(lambda: any(is_it(t) for t in st.texts()), 8, f"{why or what!r} in {st.texts()[:60]}")

        def config(key):
            for p in subprocess.run(["grep", "-rhs", "^" + key + "=", s.home], capture_output=True, text=True).stdout.splitlines():
                return p.split("=", 1)[1]
            return None

        def page(name):
            """Presses it at the left."""
            hits = [(x, y) for x, y, t in st.screen() if t == name and x < 270]
            check(hits, f"{name} isn't at the left: {st.texts()[:40]}")
            before = st.texts()
            st.ptr.click(st.ox + hits[0][0] + 20, st.oy + hits[0][1] + 8)
            until(lambda: st.texts() != before, 0.6)

        def control(label, kind="Switch"):
            """Where the control of that name is: (x, y, what it says)."""
            st.screen()
            block = s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1]
            for x, y, w, h, what, name in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in ([^|\n]*)\|([^\n]*)", block):
                if what == kind and name.split("|")[-1] == label:
                    return int(x) + int(w) // 2, int(y) + int(h) // 2, name.split("|")[0]
            raise Failed(f"no {kind} {label}: " + str(re.findall(r"control [^\n]*", block)[:40]))

        def press_control(label, kind="Switch"):
            def says():                                       # (None: not shown, yet or any more)
                try: return control(label, kind)[2]
                except Failed: return None
            until(says, 3)
            x, y, said = control(label, kind)
            st.ptr.click(st.ox + x, st.oy + y)
            until(lambda: says() != said, 0.4)

        # One page at a time, and back.
        page("Sound")
        shows(st, "Output Volume")
        check("Dark Mode" not in st.texts(), "two pages at once")
        # The Microphone row: automatic, selected; the built-in one chosen, selected
        # instead (Settings may choose it, with no microphone prompt); automatic again.
        # The outputs are a choice of the same kind, one selected.
        shows(st, "Microphone")
        selected = lambda name: control(name, "Radio")[2] == "selected"
        wait_for(lambda: selected("Automatic"), 6, "Automatic, selected")
        check(not selected("Built-in Microphone"), "two inputs selected")
        shows(st, "Output Device")
        def outs():                                            # (the page is there before the desktop has said which)
            st.screen()
            block = s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1]
            return [n for v, n in re.findall(r"control [^ ]+ in Radio\|([^|\n]*)\|([^\n]*)", block)
                    if v == "selected" and n not in ("Automatic", "Built-in Microphone")]
        until(lambda: len(outs()) == 1, 6)
        check(len(outs()) == 1, f"not one output selected: {outs()}")
        # Test: a short sound on the output chosen, through the desktop's sound service (a stream
        # of Settings', opened, then closed once it's over: not left among the apps playing).
        chosen = outs()[0]
        opened = lambda: len(re.findall(r"\[AudioService\] Stream \d+ opened by \S*settings", s.read_log("compositor"), re.I))
        before = opened()
        x, y, _ = control(f"Test the sound on {chosen}", "Button")
        st.ptr.click(st.ox + x, st.oy + y)
        wait_for(lambda: opened() == before + 1, 6, "Test to open a sound stream")
        sid = re.findall(r"\[AudioService\] Stream (\d+) opened by \S*settings", s.read_log("compositor"), re.I)[-1]
        ended = lambda: any(f"[AudioService] Stream {sid} {how}" in s.read_log("compositor") for how in ("played, and closed.", "closed."))
        wait_for(ended, 8, "the Test sound's stream to close when it's over")
        # Its name chooses it, not only the circle.
        hits = [(x, y) for x, y, t in st.screen() if t == "Built-in Microphone"]
        check(hits, f"Built-in Microphone isn't shown: {st.texts()[:60]}")
        st.ptr.click(st.ox + hits[0][0] + 40, st.oy + hits[0][1] + 8)
        wait_for(lambda: selected("Built-in Microphone"), 6, "Built-in Microphone, selected by its name")
        check(not selected("Automatic"), "two inputs selected")
        press_control("Automatic", "Radio")
        wait_for(lambda: selected("Automatic"), 6, "Automatic, selected again")
        page("Mouse & Touchpad")
        shows(st, "Pointer Speed")
        check("Tap to Click" not in st.texts(), "a touchpad is told of, and there's none")
        st.press("←")
        shows(st, "Output Volume")

        # Found by a word that isn't its name.
        def search(what):
            st.key(33, ctrl=True)
            time.sleep(0.3 * base.TIME_SCALE)
            for _ in range(20):
                st.key(14)
            st.type(what)
        search("hangul")
        shows(st, "Input Language")
        st.press("Input Language")
        shows(st, "What the letters you type become")
        search("zzzz")
        shows(st, "Nothing is called that.")
        st.key(1)                                                 # Esc
        shows(st, "Keyboard Layout")

        # Pointer, scrolling, languages, key repeat.
        page("Mouse & Touchpad")
        st.press("+")
        wait_for(lambda: config("pointer.speed") == "6", 5, f"the pointer's speed kept: {config('pointer.speed')}")
        press_control("Move the page with your fingers")
        scrolling = control("Move the page with your fingers")[2]
        page("Keyboard & Languages")
        st.press("Korean")
        wait_for(lambda: config("ime.default") == "3", 5, f"the language kept: {config('ime.default')}")
        st.press("As on the keys")
        st.press("Fast")
        wait_for(lambda: config("keyboard.repeat_interval") == "20", 5, "the repeat kept")
        st.press("Long")
        wait_for(lambda: config("keyboard.repeat_delay") == "800", 5, "the wait kept")
        st.press(lambda t: t.startswith("English (US)"))                                  # the list of layouts
        shows(st, "German")
        st.press("German")
        wait_for(lambda: config("keymap.layout") == "de", 5, "the layout kept")
        st.reveal("Lock screen")
        press_control("Lock screen")
        wait_for(lambda: config("shortcuts.disabled") not in (None, "0"), 5, "a shortcut switched off")

        # The clock: 24 hours, and another city; the taskbar follows.
        page("Date & Time")
        st.press("24 hours (15:05)")
        wait_for(lambda: config("clock.hour12") == "0", 5, "the clock's hours kept")
        st.press("Find a city")
        st.type("tokyo")
        shows(st, "Tokyo")
        st.press("Tokyo")
        wait_for(lambda: config("timezone") == "Asia/Tokyo", 5, "the zone kept")
        shows(st, lambda t: "Tokyo" in t and "JST" in t, "the zone told")

        # Quiet, and who may notify.
        page("Notifications")
        press_control("Do Not Disturb")
        quiet = control("Do Not Disturb")[2]

        # Startup, default apps.
        page("Apps")
        shows(st, "Web Browser")
        st.reveal("Start With the Desktop")              # (past Installed Apps, which has a Calculator too)
        st.reveal("Calculator")
        press_control("Calculator")

        def starts():
            return [f for d, _, fs in os.walk(s.home) if d.endswith("autostart") for f in fs if "alculator" in f]
        wait_for(starts, 5, "Calculator to start with the desktop")
        press_control("Calculator")
        wait_for(lambda: not starts(), 5, "and not to")

        # What apps may do.
        page("App Permissions")
        press_control("Camera")
        wait_for(lambda: config("privacy.camera_blocked") == "1", 5, "the camera blocked")
        page("Storage")
        shows(st, lambda t: " free of " in t, "how full it is")

        # No other app may (this is one).
        before = s.read_log("compositor").count("DENIED")
        c = connect()
        for service, op in (("Pointer", 2), ("Keymap", 1), ("LoginItems", 2), ("DefaultApps", 5), ("AppSandbox", 2), ("Privacy", 2),
                            ("Timezone", 2), ("Timezone", 4), ("DoNotDisturb", 2), ("InputMethod", 2), ("KeyboardShortcuts", 2), ("MIME", 2)):
            c.send(xbus_msg("com.freebsdx." + service, op, b"\x01" * 16))
        wait_for(lambda: s.read_log("compositor").count("DENIED") >= before + 12, 5, "twelve refusals")
        c.close()
        check(config("pointer.speed") == "6" and config("timezone") == "Asia/Tokyo", "another program changed a setting")

        st.close()

        # As it was left, the next time; opened at a place.
        st = MouseDriver(s, "settings_app", "--open", "timezone")
        shows(st, lambda t: "Tokyo" in t and "JST" in t, "the zone, the next time")
        page("Mouse & Touchpad")
        check(control("Move the page with your fingers")[2] == scrolling == "on", f"the scrolling wasn't kept: {scrolling}")
        page("Notifications")
        check(control("Do Not Disturb")[2] == quiet == "on", f"quiet wasn't kept: {quiet}")
        st.close()


def s_start_quick(work):
    """The Start menu, the short Quick Settings and the notifications with the month: each
    opens from the taskbar, one at a time, and goes when the desktop is clicked next to it.
    Typing in Start goes on in the search; the tiles can be chosen; what was set in the old
    panels is carried over to Settings once; the Advanced page is there."""
    home = os.path.join(work, "start-quick", "home")
    state = os.path.join(home, ".local", "state", "freebsdx", "shell")
    os.makedirs(state, exist_ok=True)
    with open(os.path.join(state, "session"), "w") as f:
        f.write("1\n")
    with open(os.path.join(state, "dnd-exceptions"), "w") as f:
        f.write("Mail\nClock\n")
    today = time.localtime()
    with open(os.path.join(home, ".freebsdx-calendar"), "w") as f:
        f.write(f"# FreeBSD-X Calendar\n5|{today.tm_year}|{today.tm_mon}|{today.tm_mday}|23|58|0|0|0|0|Night walk|bring a lamp|Park\n")
    months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]

    with Session(work, "start-quick") as s:
        d = MouseDriver(s, "xshell")

        def config(key):
            for p in subprocess.run(["grep", "-rhs", "^" + key + "=", s.home], capture_output=True, text=True).stdout.splitlines():
                return p.split("=", 1)[1]
            return None

        def controls():
            d.screen()
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
            return [(int(x) + int(w) // 2, int(y) + int(h) // 2, label.split("|")[-1])
                    for x, y, w, h, label in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block)]

        def labels():
            return [l for _, _, l in controls()]

        def press(label):
            hits = [(x, y) for x, y, l in controls() if l == label or l.startswith(label + ",")]
            check(hits, f"no control {label}: {labels()[:60]}")
            d.ptr.click(d.ox + hits[0][0], d.oy + hits[0][1])
            time.sleep(0.8 * base.TIME_SCALE)

        def shows(what, secs=8):
            is_it = what if callable(what) else (lambda t: t.strip() == what)
            wait_for(lambda: any(is_it(t) for t in d.texts()), secs, f"{what!r} in {d.texts()[:50]}")

        # Carried over from the old panels' files, once.
        wait_for(lambda: config("shell.restore") == "1", 8, f"the old session switch carried over: {config('shell.restore')}")
        wait_for(lambda: config("shell.interrupt") == "Mail,Clock", 8, f"who may interrupt carried over: {config('shell.interrupt')}")

        # Quick Settings: the twelve tiles, the sliders, the battery.
        quick_tiles(s, d)
        first = ["Wi-Fi", "Bluetooth", "Airplane Mode", "Do Not Disturb", "Night Light", "Dark Mode", "Battery Saver", "Microphone",
                 "Keep Awake", "VPN", "Screen Capture", "Game Mode"]
        shown = labels()
        for name in first:
            if name == "Wi-Fi":
                continue                                   # (only when the computer has Wi-Fi)
            check(any(l.startswith(name) for l in shown), f"no {name} tile: {shown[:60]}")
        check("Brightness" in shown and "Volume" in shown, f"no sliders: {shown[:60]}")
        press("Do Not Disturb")
        wait_for(lambda: "Do Not Disturb, on" in labels(), 5, "Do Not Disturb to be on")
        press("Do Not Disturb")
        wait_for(lambda: "Do Not Disturb, off" in labels(), 5, "and off again")

        # Choosing the tiles: one less, kept.
        press("Choose the tiles")
        wait_for(lambda: "Game Mode, shown here" in labels(), 5, "the tiles to choose from")
        check(any(l.startswith("Text Size") for l in labels()), "the tiles one can add aren't offered")
        press("Game Mode")
        press("Done")
        wait_for(lambda: not any(l.startswith("Game Mode") for l in labels()), 5, "Game Mode to go")
        wait_for(lambda: "bluetooth" in (config("shell.tiles") or "") and "game" not in config("shell.tiles"), 5, f"the tiles kept: {config('shell.tiles')}")

        # The sound's way out, behind its arrow; back.
        press("What the sound comes out of")
        shows("Sound comes out of")
        press("Back")
        wait_for(lambda: "Brightness" in labels(), 5, "the tiles again")

        # Start: one at a time, and gone when the desktop is clicked.
        all_apps = lambda: any(t.startswith("All apps") for t in d.texts())   # ("All apps  ▶")
        press("Start")
        wait_for(all_apps, 8, f"All apps in {d.texts()[:40]}")
        check("Brightness" not in labels(), "Quick Settings stayed open under Start")
        shows("Calculator")
        d.ptr.click(960, 300)
        until(lambda: not all_apps(), 0.8)
        check(not all_apps(), "Start stayed after a click next to it")

        # Typing in Start goes on in the search.
        press("Start")
        wait_for(all_apps, 8, f"All apps in {d.texts()[:40]}")
        d.type("calcul")
        wait_for(lambda: not all_apps(), 5, "Start to give way to the search")
        shows("Calculator")
        d.key(1)                                           # Esc
        wait_for(lambda: "Calculator" not in d.texts(), 5, "the search to close")

        # The notifications, with the month and today's events.
        d.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 7, 0, 0, 0, 0)))
        time.sleep(1.0 * base.TIME_SCALE)
        shows(f"{months[today.tm_mon - 1]} {today.tm_year}")
        shows("Today")
        shows("Night walk")
        press("The month after")
        shows(f"{months[today.tm_mon % 12]} {today.tm_year + (today.tm_mon == 12)}")
        d.key(1)
        d.close()

        st = MouseDriver(s, "settings_app", "--open", "advanced")
        wait_for(lambda: "Looking for Problems" in st.texts() or "Firewall" in st.texts(), 8, f"the Advanced page in {st.texts()[:40]}")
        st.close()
    check("DENIED" not in s.read_log("xshell"), "the shell was denied a call")


def s_wifi_scan_once(work):
    """Opening Quick Settings' Wi-Fi list scans once: each scan's end used to be
    announced (NetworkChanged), and the shell (and Settings) answered with a new
    scan, round and round — hundreds an hour, in the live log. Now the answer to
    NetworkChanged is the last scan's results, and a scan under way isn't started
    again."""
    with Session(work, "wifi-scan-once") as s:
        d = MouseDriver(s, "xshell")
        time.sleep(1.5 * base.TIME_SCALE)
        scans = lambda: s.read_log("compositor").count("Wi-Fi scan on")
        before = scans()
        quick_tiles(s, d)                                         # Quick Settings
        d.screen()
        block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
        wifi = [(int(x) + int(w) // 2, int(y) + int(h) // 2, l.split("|")[-1])
                for x, y, w, h, l in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block)
                if "Wi-Fi" in l]
        check(wifi, "Quick Settings has no Wi-Fi control")
        more = [c for c in wifi if "More about" in c[2]] or wifi
        d.ptr.click(d.ox + more[0][0], d.oy + more[0][1])          # its list
        wait_for(lambda: scans() > before, 5 * base.TIME_SCALE, "the list to scan")
        time.sleep(15 * base.TIME_SCALE)                           # (it looped every second or two)
        n = scans() - before
        check(n <= 2, f"{n} Wi-Fi scans in 15 s after opening the list once (it scans again on each scan's end)")


def s_quick_wifi(work):
    """Quick Settings' Wi-Fi tile: its "›" (a third of the tile now) opens the list
    without turning Wi-Fi off (a thin strip at its edge made that tap turn it off); the
    tile turns it off, and on again goes back to the saved network (it did nothing:
    a network had to be chosen again). Off is the adapter off too, by the root helper
    (it only left the network, and the driver could be left jammed), and on starts it
    before joining. Against a fake wpa_supplicant (FBX_TEST_WPA):
    the computer's own Wi-Fi is never touched, and nothing is tapped until the fake
    is seen to be the one asked."""
    import socket, threading
    fake = tempfile.mkdtemp(prefix="fbx-wpa.")
    heard, stop = [], threading.Event()
    joined = [True]                          # the fake's state: on a network, or not
    # Names with spaces and Korean letters, as wpa_supplicant writes them.
    found = (b"bssid / frequency / signal level / flags / ssid\n"
             b"00:11:22:33:44:55\t2437\t-52\t[WPA2-PSK-CCMP][ESS]\tMy Home Network\n"
             b"00:11:22:33:44:56\t5180\t-60\t[WPA2-PSK-CCMP][ESS]\t\\xec\\x9a\\xb0\\xeb\\xa6\\xac \\xec\\xa7\\x91\n")
    # (more than fit, as in a block of flats)
    found += b"".join(b"00:11:22:33:55:%02x\t2437\t-%d\t[WPA2-PSK-CCMP][ESS]\tNeighbour %s\n" % (i, 61 + i, (b"with quite a long name" if i % 4 == 3 else b"net") + b" %d" % i) for i in range(13))
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(os.path.join(fake, "wlan0"))
    srv.settimeout(0.2)
    def serve():
        while not stop.is_set():
            try: cmd, who = srv.recvfrom(4096)
            except OSError: continue
            cmd = cmd.decode(errors="replace")
            heard.append(cmd)
            if cmd == "DISCONNECT": joined[0] = False
            if cmd == "RECONNECT": joined[0] = True
            say = (b"wpa_state=COMPLETED\nssid=FakeNet\n" if joined[0] else b"wpa_state=DISCONNECTED\n") if cmd == "STATUS" else found if cmd == "SCAN_RESULTS" else b"OK\n"
            try: srv.sendto(say, who)
            except OSError: pass
    def helper(sock):                        # a fake xsessiond: what root is asked for
        while not stop.is_set():
            try: c, _ = sock.accept()
            except OSError: continue
            with c:
                c.settimeout(2)
                try:
                    m = c.recv(4096)
                    magic, ver, _, serial, a, b = struct.unpack("=IHHIII", m[:20])
                    heard.append("root " + m[20:20 + a].decode() + " " + m[20 + a:20 + a + b].decode())
                    c.send(struct.pack("=IHHIi", magic, ver, 8, serial, 0))
                except (OSError, struct.error): pass
    threading.Thread(target=serve, daemon=True).start()
    root = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    root.settimeout(0.2)
    old = os.environ.get("FBX_TEST_WPA")
    os.environ["FBX_TEST_WPA"] = fake
    try:
        with Session(work, "quick-wifi") as s:
            root.bind(os.path.join(s.runtime, "no-xsessiond"))
            root.listen(4)
            threading.Thread(target=helper, args=(root,), daemon=True).start()
            d = MouseDriver(s, "xshell")
            time.sleep(1.5 * base.TIME_SCALE)
            # The Wi-Fi icon opens Quick Settings on its networks (Look Again is there).
            net = [(x, y) for x, y, t in d.screen() if y > 1000 and t.strip().startswith("\u2581")]
            if net:
                d.ptr.click(d.ox + net[0][0] + 5, d.oy + net[0][1] + 6)
                wait_for(lambda: control_at(s, d, "Look for networks again"), 5, "the Wi-Fi icon to open on the networks")
                d.key(1); time.sleep(1.0 * base.TIME_SCALE)
            quick_tiles(s, d)                                         # Quick Settings
            def control(want):
                d.screen()
                block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
                found = [(int(x), int(y), int(w), int(h), l.split("|")[-1])
                         for x, y, w, h, l in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block)
                         if want(l.split("|")[-1])]
                check(found, f"no such control in Quick Settings: {want}")
                return found[0]
            x, y, w, h, _ = control(lambda l: l == "More about Wi-Fi")
            check(w >= 30, f"the Wi-Fi tile's \u203a is {w} px wide: easy to miss")
            d.ptr.click(d.ox + x + w // 2, d.oy + y + h // 2)        # its list
            wait_for(lambda: "SCAN" in heard, 8, f"the list's scan, at the fake: {heard}")
            check("DISCONNECT" not in heard, f"opening the list turned Wi-Fi off: {heard}")
            names = lambda: [t for _, _, t in d.screen()]
            wait_for(lambda: all(any(n in t for t in names()) for n in ("My Home Network", "우리 집")), 10, "the networks' whole names in the list")

            # A name is as good as the arrow beside it (a click there put the panel away), and
            # a plain part of the panel does nothing at all.
            at = lambda name: next(((x, y) for x, y, t in d.screen() if name in t), None)
            x, y = at("Neighbour net 1")
            d.ptr.click(d.ox + x + 40, d.oy + y + 6)
            wait_for(lambda: at("Connect to: Neighbour net 1"), 5, f"the password to be asked for, its name clicked: {names()}")
            x, y = at("Connect to: Neighbour net 1")
            d.ptr.click(d.ox + x + 40, d.oy + y + 6)
            time.sleep(1.0 * base.TIME_SCALE)
            check(at("My Home Network"), "a click on plain words in the panel put it away")
            # Joining one: the password isn't shown unless asked, Enter joins, and that it
            # can't be (the fake makes no new network) is said.
            x, y, w, h, _ = control(lambda l: l == "Connect to: My Home Network")
            d.ptr.click(d.ox + x + w // 2, d.oy + y + h // 2)
            time.sleep(1.0 * base.TIME_SCALE)
            d.type("open sesame")
            time.sleep(0.6 * base.TIME_SCALE)
            check(not any("sesame" in t for t in names()), f"the password can be read: {names()}")
            x, y, w, h, _ = control(lambda l: l == "Show the password")
            d.ptr.click(d.ox + x + w // 2, d.oy + y + h // 2)
            wait_for(lambda: any("open sesame" in t for t in names()), 5, "the password, asked to be shown")
            check("ADD_NETWORK" not in heard, f"joined before it was asked to: {heard}")
            d.enter()
            wait_for(lambda: "ADD_NETWORK" in heard, 8, f"Enter to join: {heard}")
            wait_for(lambda: any("Couldn't join My Home Network" in t for t in names()), 8, "that it couldn't be joined to be said")
            check(not any("sesame" in t for t in names()), "the password is still there")
            del heard[:]
            if not any(t.strip() == "Look Again" for t in names()):
                quick_tiles(s, d)
            d.key(1)                                                  # Esc: back
            time.sleep(1.0 * base.TIME_SCALE)
            if not any(t.strip() == "More about Wi-Fi" for _, _, t in d.screen()):
                quick_tiles(s, d)
            x, y, w, h, _ = control(lambda l: l.startswith("Wi-Fi, "))  # the tile ("Wi-Fi, on")
            d.ptr.click(d.ox + x + w // 2, d.oy + y + h // 2)
            wait_for(lambda: "DISCONNECT" in heard, 5, f"the tile to turn Wi-Fi off: {heard}")
            wait_for(lambda: control(lambda l: l.startswith("Wi-Fi, "))[4] == "Wi-Fi, off", 5, "the tile to show it off")
            d.ptr.click(d.ox + x + w // 2, d.oy + y + h // 2)        # and on again
            wait_for(lambda: "RECONNECT" in heard, 5, f"on again to reconnect: {heard}")
            asked = [h for h in heard if h.startswith("root ") or h in ("DISCONNECT", "RECONNECT")]
            check(asked == ["DISCONNECT", "root net.wlan wlan0:0", "root net.wlan wlan0:1", "RECONNECT"],
                  f"off and on again asked for {asked}")
            wait_for(lambda: control(lambda l: l.startswith("Wi-Fi, "))[4] == "Wi-Fi, on", 5, "the tile to show it on")
    finally:
        stop.set()
        srv.close()
        root.close()
        if old is None: os.environ.pop("FBX_TEST_WPA", None)
        else: os.environ["FBX_TEST_WPA"] = old
        shutil.rmtree(fake, ignore_errors=True)


def s_settings_networks(work):
    """Settings > Network with more networks about than fit: the list is inside its card, what's after it
    below, and Scan by its title; and a network at its end, chosen, asks for its password there, where it can
    be typed in. Against a fake wpa_supplicant (FBX_TEST_WPA): the computer's own Wi-Fi is never touched."""
    import socket, threading
    fake = tempfile.mkdtemp(prefix="fbx-wpa.")
    heard, stop = [], threading.Event()
    found = b"bssid / frequency / signal level / flags / ssid\n" + b"".join(
        b"00:11:22:33:55:%02x\t2437\t-%d\t[WPA2-PSK-CCMP][ESS]\tNeighbour %02d\n" % (i, 45 + 3 * i, i) for i in range(1, 15))
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(os.path.join(fake, "wlan0"))
    srv.settimeout(0.2)
    def serve():
        while not stop.is_set():
            try: cmd, who = srv.recvfrom(4096)
            except OSError: continue
            cmd = cmd.decode(errors="replace")
            heard.append(cmd)
            say = b"wpa_state=COMPLETED\nssid=FakeNet\n" if cmd == "STATUS" else found if cmd == "SCAN_RESULTS" else b"0\n" if cmd == "ADD_NETWORK" else b"OK\n"
            try: srv.sendto(say, who)
            except OSError: pass
    threading.Thread(target=serve, daemon=True).start()
    old = os.environ.get("FBX_TEST_WPA")
    os.environ["FBX_TEST_WPA"] = fake
    try:
        with Session(work, "settings-networks") as s:
            s.shell()
            st = MouseDriver(s, "settings_app", "--open", "network")
            last = lambda: next(((y, t) for _, y, t in st.screen() if "Neighbour 14" in t), None)
            if not last():
                wait_for(lambda: "STATUS" in heard, 10, f"the fake to be asked: {heard}")
                st.press("Scan")
            wait_for(last, 15, f"all fourteen networks: {st.texts()[:60]}")
            time.sleep(0.5 * base.TIME_SCALE)
            on_screen(s, (0, 0, 0), "networks")                       # (a picture, to look at)
            rows = st.screen()
            y = lambda what: next(y for _, y, t in rows if t.strip() == what)
            check(y("Mobile Network") > last()[0] + 30, f"the list runs over what's after it: {last()}, Mobile Network at {y('Mobile Network')}")
            check(abs(y("Scan") - y("Networks")) < 40, f"Scan is at {y('Scan')}, its title at {y('Networks')}")
            check(not any("#" in t for _, _, t in rows), f"the signal in number signs: {[t for _, _, t in rows if '#' in t]}")
            st.reveal(last()[1].strip())
            st.press(lambda t: "Neighbour 14" in t)
            wait_for(lambda: any("Connect to: Neighbour 14" in t for t in st.texts()), 5, f"to be asked for the password: {st.texts()[-30:]}")
            st.type("open sesame")
            st.reveal("Connect")
            at = {t.strip(): y for _, y, t in reversed(st.screen())}   # (the first of each: there's another Connect below)
            check(at.get("Mobile Network", 1e9) > at["Connect"] + 20, f"the password's under what's after the list: {at}")
            on_screen(s, (0, 0, 0), "networks-password")
            check("ADD_NETWORK" not in heard, f"joined before it was asked to: {heard}")
            st.press("Connect")
            wait_for(lambda: any(h.startswith("SET_NETWORK 0 psk") for h in heard), 8, f"it to be joined with the password: {heard[-6:]}")
    finally:
        stop.set()
        srv.close()
        if old is None: os.environ.pop("FBX_TEST_WPA", None)
        else: os.environ["FBX_TEST_WPA"] = old
        shutil.rmtree(fake, ignore_errors=True)


def s_reset_settings(work):
    """Settings > System > Reset my settings: a wrong password does nothing; the right one ends
    the desktop to start again, and then what was set is as at first while files, bookmarks,
    a blocked camera and the Assistant's settings are still there; and it's all put back.
    And beside it the way to Recovery, only where the computer has one."""
    accts = os.path.join(work, "reset-accounts")
    etc = os.path.join(accts, "etc")
    os.makedirs(etc, exist_ok=True)
    os.makedirs(os.path.join(accts, "dev"), exist_ok=True)
    home = os.path.join(work, "reset-settings", "home")
    config = lambda: open(os.path.join(home, ".config/freebsd-x/config")).read().splitlines()
    app = lambda name: os.path.join(home, ".config/freebsd-x/app-settings", name)
    own = {os.path.join(home, "Documents", "letter.txt"): "dear", data_of(home, "com.freebsdx.browser", "bookmarks"): None}

    def session(config, work_on):
        with Session(work, "reset-settings", config=config) as s:
            uid = os.getuid()
            with open(os.path.join(etc, "master.passwd"), "w") as f:
                f.write(f"root:*:0:0::0:0:Charlie &:/root:/bin/sh\nsam:*:{uid}:{uid}::0:0:Sam Lee:{s.home}:/bin/sh\n")
            os.chmod(os.path.join(etc, "master.passwd"), 0o600)
            with open(os.path.join(etc, "group"), "w") as f:
                f.write(f"wheel:*:0:root,sam\nvideo:*:44:\nsam:*:{uid}:\n")
            subprocess.run(["/usr/sbin/pwd_mkdb", "-d", etc, "-p", os.path.join(etc, "master.passwd")], check=True)
            subprocess.run(["/usr/sbin/pw", "-V", etc, "usermod", "sam", "-h", "0"], input=b"old-secret\n", check=True)
            s.start("xsessiond", [os.path.join(base.OUT, "xsessiond")],
                    XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(base.OUT, "freebsdx")),
                    XSESSIOND_ACCOUNTS=accts, XSESSIOND_FAKE_VT=os.path.join(accts, "vt.log"), XSESSIOND_DEV_PREFIX=accts + "/dev/")
            wait_for(lambda: os.path.exists(os.path.join(s.runtime, "no-xsessiond")), 10, "the test root service")
            work_on(s)

    def opened(s, row):
        st = MouseDriver(s, "settings_app", "--open", row)
        time.sleep(2.5 * base.TIME_SCALE)
        return st

    def answer(st, password, yes):
        st.press(yes[0])
        st.reveal(yes[1])
        st.press("Your password") if any(t.strip() == "Your password" for t in st.texts()) else None
        st.type(password)
        st.press(yes[1])

    ended = lambda s: "Desktop restart asked for" in s.read_log("compositor")

    def ends(s, act):
        """What `act` presses ends the desktop, maybe before the button is let go."""
        try:
            act()
        except (BrokenPipeError, ConnectionResetError):
            pass
        wait_for(lambda: ended(s), 12, "the desktop to start again")
    os.environ["FBX_ACCOUNTS_ETC"] = etc
    try:
        def first(s):
            for name, what in (("com.freebsdx.browser/zoom", "150"), ("com.freebsdx.assistant/server", "mine")):
                os.makedirs(os.path.dirname(app(name)), exist_ok=True)
                open(app(name), "w").write(what)
            for name in own:
                os.makedirs(os.path.dirname(name), exist_ok=True)
                if not os.path.exists(name): open(name, "w").write("dear")
            st = opened(s, "resetsettings")
            check(not any(t.strip() == "My old settings" for t in st.texts()), "old settings are offered before any reset")
            if not os.path.exists("/dev/gpt/fbx-recovery"):
                check(not any(t.strip() == "Open Recovery…" for t in st.texts()), "Recovery is offered where there is none")
            answer(st, "wrong", ("Reset…", "Reset My Settings"))
            wait_for(lambda: any(t.strip() == "Your password isn't right." for t in st.texts()), 12, f"the wrong password refused: {st.texts()[-30:]}")
            check(not ended(s) and "dock.position=left" in config(), "a wrong password did something")
            st.type("old-secret")
            ends(s, lambda: st.press("Reset My Settings"))
        session("dock.position=left\nprivacy.camera_blocked=1\n", first)

        def second(s):
            check("dock.position=left" not in config() and "privacy.camera_blocked=1" in config(), f"the settings after it: {config()}")
            check(not os.path.exists(app("com.freebsdx.browser")), "the Browser's settings stayed")
            check(os.path.exists(app("com.freebsdx.assistant/server")), "the Assistant's settings went")
            for name in own: check(os.path.exists(name), f"{name} went")
            st = opened(s, "putback")
            check(any(t.strip().startswith("From before the reset on") for t in st.texts()), f"no old settings offered: {st.texts()[-30:]}")
            ends(s, lambda: answer(st, "old-secret", ("Put Back…", "Put Them Back")))
        session(False, second)

        def third(s):
            check("dock.position=left" in config() and "privacy.camera_blocked=1" in config(), f"the settings put back: {config()}")
            check(open(app("com.freebsdx.browser/zoom")).read() == "150", "the Browser's settings aren't back")
            for name in own: check(os.path.exists(name), f"{name} went")
            asked = lambda: "headless: not restarting into Recovery" in s.read_log("compositor")
            MouseDriver(s, "xshell")                      # (which closes the open apps first)
            st = opened(s, "recovery")
            for yes in ("Cancel", "Restart Now"):
                check(not any(t.strip() == "Restart Now" for t in st.texts()) and not asked(), "it restarts without being asked")
                st.press("Open Recovery…")
                st.reveal(yes)
                try:
                    st.press(yes)
                except (BrokenPipeError, ConnectionResetError):
                    check(yes != "Cancel", "Settings went")      # (asked to close, as every app is)
            wait_for(asked, 12, "the computer to be restarted into Recovery")
        os.environ["FBX_TEST_RECOVERY"] = "1"
        session(False, third)
    finally:
        os.environ.pop("FBX_TEST_RECOVERY", None)
        os.environ.pop("FBX_ACCOUNTS_ETC", None)


def s_accounts(work):
    """Settings > Accounts (#37) on made-up accounts, through a test copy of the root
    service (never the computer's own, nor its people): your name, a wrong and then a right
    password change, a picture of ours, a person added and removed with their files; and no
    other app may ask. The real /etc is never read for a change, nor written."""
    accts = os.path.join(work, "accounts")
    etc = os.path.join(accts, "etc")
    os.makedirs(etc, exist_ok=True)
    os.makedirs(os.path.join(accts, "dev"), exist_ok=True)
    os.environ["FBX_ACCOUNTS_ETC"] = etc
    os.environ["FBX_FACES_DIR"] = os.path.join(accts, "faces")
    try:
        with Session(work, "accounts") as s:
            uid = os.getuid()
            with open(os.path.join(etc, "master.passwd"), "w") as f:
                f.write("root:*:0:0::0:0:Charlie &:/root:/bin/sh\n"
                        f"sam:*:{uid}:{uid}::0:0:Sam Lee:{s.home}:/bin/sh\n")
            os.chmod(os.path.join(etc, "master.passwd"), 0o600)
            with open(os.path.join(etc, "group"), "w") as f:
                f.write(f"wheel:*:0:root,sam\nvideo:*:44:\nsam:*:{uid}:\n")
            subprocess.run(["/usr/sbin/pwd_mkdb", "-d", etc, "-p", os.path.join(etc, "master.passwd")], check=True)
            subprocess.run(["/usr/sbin/pw", "-V", etc, "usermod", "sam", "-h", "0"], input=b"old-secret\n", check=True)
            hash_of = lambda who: next((l.split(":")[1] for l in open(os.path.join(etc, "master.passwd")) if l.startswith(who + ":")), None)
            first = hash_of("sam")
            with open(os.path.join(accts, "disk-password"), "w") as f:
                f.write("battery staple")
            vt = os.path.join(accts, "vt.log")
            s.start("xsessiond", [os.path.join(base.OUT, "xsessiond")],
                    XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(base.OUT, "freebsdx")),
                    XSESSIOND_ACCOUNTS=accts, XSESSIOND_FAKE_VT=vt, XSESSIOND_DEV_PREFIX=accts + "/dev/")
            wait_for(lambda: os.path.exists(os.path.join(s.runtime, "no-xsessiond")), 10, "the test root service")

            # Only Settings may ask.
            check(call("com.freebsdx.Accounts", 1) is None or "DENIED" in s.read_log("compositor"),
                  "another program was answered")

            st = MouseDriver(s, "settings_app")

            def shows(what, secs=8):
                is_it = what if callable(what) else (lambda t: t.strip() == what)
                wait_for(lambda: any(is_it(t) for t in st.texts()), secs, f"{what!r} in {st.texts()[:60]}")

            def control(label):
                st.screen()
                block = s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1]
                for _ in range(12):                         # (below or above the window: scrolled to)
                    out = [int(y) for y, rest in re.findall(r"control -?\d+,(-?\d+),\d+x\d+ out [^|\n]*\|([^\n]*)", block)
                           if rest.split("|")[-1] in (label, label + ", secure")]
                    if not out or re.search(r"control [^\n]* in [^|\n]*\|(?:[^\n]*\|)?" + re.escape(label) + r"(?:, secure)?\n", block):
                        break
                    w_, h_ = st.size()
                    st.ptr.wheel(st.ox + int(w_ * 0.6), st.oy + h_ // 2, base.WHEEL_NOTCH if out[0] > 0 else -base.WHEEL_NOTCH, 3)
                    st.screen()
                    block = s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1]
                for x, y, w, h, rest in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block):
                    if rest.split("|")[-1] in (label, label + ", secure"):   # (a password field says so)
                        return int(x) + int(w) // 2, int(y) + int(h) // 2
                raise Failed(f"no control {label}: " + str(re.findall(r"\|([^|\n]*)\n", block)[:60]))

            def press(label):
                x, y = control(label)
                st.ptr.click(st.ox + x, st.oy + y)
                time.sleep(0.5 * base.TIME_SCALE)

            def fill(label, what):
                press(label)
                st.type(what)
                time.sleep(0.3 * base.TIME_SCALE)

            hits = [(x, y) for x, y, t in st.screen() if t == "Accounts" and x < 270]
            check(hits, f"Accounts isn't at the left: {st.texts()[:40]}")
            st.ptr.click(st.ox + hits[0][0] + 20, st.oy + hits[0][1] + 8)
            shows("Sam Lee")
            shows(lambda t: t.startswith("Administrator") and "sam" in t)

            # Your password: a wrong current one changes nothing; the right one does.
            fill("Current password", "wrong")
            fill("New password", "new-secret")
            fill("New password again", "new-secret")
            press("Change Password")
            shows("Your current password isn't right.", 12)
            check(hash_of("sam") == first, "a wrong current password changed it")
            fill("Current password", "old-secret")
            press("Change Password")
            shows("Your password has been changed.", 12)
            check(hash_of("sam") != first, "the password wasn't changed")

            # Your name. (After the password: not root, pw reads the hashes from passwd,
            # where they're "*", and writes them back; as root it reads master.passwd.)
            # The encrypted disk's: only the right current one, and one that can be typed at the start.
            disk = os.path.join(accts, "disk-password")
            st.reveal("Change Disk Password")
            fill("Current disk password", "wrong staple")
            fill("New disk password", "short")
            fill("New disk password again", "short")
            press("Change Disk Password")
            shows("At least 8 letters")
            fill("New disk password", "er horse")
            fill("New disk password again", "er horse")
            press("Change Disk Password")
            shows("The disk's current password isn't right.", 12)
            check(open(disk).read() == "battery staple", "a wrong password changed the disk's")
            fill("Current disk password", "battery staple")
            press("Change Disk Password")
            shows("The disk's password has been changed.", 12)
            check(open(disk).read() == "shorter horse", f"the disk's password is {open(disk).read()!r}")
            for name in ("compositor", "xsessiond", "settings_app"):
                check("staple" not in s.read_log(name) and "er horse" not in s.read_log(name), f"the disk's password is in {name}'s log")

            # The sharing password (other computers ask for it): only with the right sign-in
            # password, kept as a hash in root's own file, and taken away again.
            sharing = os.path.join(accts, "sharing-passwords")
            st.reveal("Set Sharing Password")
            shows("You have no sharing password yet.")
            fill("Your sign-in password", "wrong")
            fill("New sharing password", "share horse")
            fill("New sharing password again", "share horse")
            press("Set Sharing Password")
            shows("Your sign-in password isn't right.", 12)
            check(not os.path.exists(sharing), "a wrong sign-in password set it")
            fill("Your sign-in password", "new-secret")
            press("Set Sharing Password")
            shows("Your sharing password has been set.", 12)
            shows("You have a sharing password.")
            kept = open(sharing).read()
            check(re.fullmatch(r"sam:[0-9a-f]{32}\n", kept), f"the sharing passwords file is {kept!r}")
            check(os.stat(sharing).st_mode & 0o777 == 0o600, "others may read the sharing passwords")
            for name in ("compositor", "xsessiond", "settings_app"):
                check("share horse" not in s.read_log(name), f"the sharing password is in {name}'s log")
            fill("Your sign-in password", "new-secret")
            press("Remove your sharing password")
            shows("Your sharing password has been removed.", 12)
            shows("You have no sharing password yet.")
            check(open(sharing).read() == "", f"it's still kept: {open(sharing).read()!r}")
            w, h = st.size()
            st.ptr.wheel(st.ox + int(w * 0.6), st.oy + h // 2, -base.WHEEL_NOTCH, 40)      # (back to the top)

            fill("Your full name", " Q")
            press("Save your name")
            shows("Saved.")
            check(":Sam Lee Q:" in open(os.path.join(etc, "master.passwd")).read(), "the name wasn't kept")

            # A picture of ours: kept for the sign-in screen.
            press("Use the cat picture")
            face = os.path.join(accts, "faces", "sam")
            wait_for(lambda: os.path.exists(face), 10, "the picture kept")
            ours = os.path.join(ROOT, "core", "xserver", "data", "faces", "cat.png")
            check(open(face, "rb").read() == open(ours, "rb").read(), "it isn't the picture chosen")
            check(oct(os.stat(face).st_mode & 0o777) == "0o644", "the sign-in screen can't read it")

            # And one of your own, chosen in the picker (it did nothing: the answer has the
            # desktop's number for the request, not the app's). Cancelled, it stays.
            own = os.path.join(work, "own.png")
            shutil.copy(os.path.join(ROOT, "core", "xserver", "data", "faces", "cup.png"), own)
            with contextlib.closing(connect()) as shell:
                shell.settimeout(5)
                shell.send(render_msg(999, SHELL_SURFACE_CREATED), socket.MSG_EOR)
                time.sleep(0.5)
                press("Choose a picture of yours")
                answer_picker(shell, None)
                time.sleep(0.5 * base.TIME_SCALE)
                check(open(face, "rb").read() == open(ours, "rb").read(), "cancelled, the picture changed")
                press("Choose a picture of yours")
                answer_picker(shell, own)
                wait_for(lambda: open(face, "rb").read() == open(own, "rb").read(), 10, "the picture of one's own")

            # Another person: what's wrong is said first; then added, then removed with their files.
            st.reveal("Add Person")                  # (its last button: all of the form in view)
            fill("User name, like sam", "alex")
            fill("Full name", "Alex Kim")
            fill("Password", "alex-secret")
            fill("Password again", "alex-other")
            press("Add Person")
            shows("The two passwords aren't the same.")
            check("alex:" not in open(os.path.join(etc, "master.passwd")).read(), "added with passwords that differ")
            press("Password again")
            for _ in range(10):
                st.key(14)                                         # Backspace
            st.type("alex-secret")
            press("Add Person")
            shows("Added Alex Kim. They can sign in now.", 12)
            check("alex:" in open(os.path.join(etc, "master.passwd")).read(), "alex isn't there")
            home = os.path.join(accts, "home", "alex")
            check(os.path.isdir(home), "alex has no home folder")
            shows(lambda t: t.startswith("Alex Kim"))
            press("Remove Alex Kim")
            shows("Remove Alex Kim?")
            st.press("Delete Their Files")
            shows("Removed Alex Kim.", 12)
            check("alex:" not in open(os.path.join(etc, "master.passwd")).read(), "alex is still there")
            check(not os.path.exists(home), "their files are still there")
            check("Remove Sam Lee Q" not in str(re.findall(r"\|([^|\n]*)\n", s.read_log("settings_app"))[-80:]),
                  "one can remove oneself")
            st.close()
    finally:
        del os.environ["FBX_ACCOUNTS_ETC"]
        del os.environ["FBX_FACES_DIR"]


def s_pin(work):
    """Signing in with a PIN, step 1 (pin.h), through a test copy of the root service on
    made-up accounts: set in Settings > Accounts with the password first (a wrong one sets
    nothing), kept as a slow hash; the lock screen asks for it and unlocks once its digits are
    in, with no Enter; a wrong one says so; after xsessiond starts again the password is asked
    for, saying why, and takes over; five wrong PINs and it's the password again. The account
    has this user's own login (the lock service names the person by it), in a test folder."""
    import pwd
    me = pwd.getpwuid(os.getuid()).pw_name
    accts = os.path.join(work, "accounts")
    etc = os.path.join(accts, "etc")
    os.makedirs(etc, exist_ok=True)
    os.makedirs(os.path.join(accts, "dev"), exist_ok=True)
    os.environ["FBX_ACCOUNTS_ETC"] = etc
    os.environ["FBX_FACES_DIR"] = os.path.join(accts, "faces")
    os.environ["FBX_UI_DUMP"] = "1"                        # (what the lock screen shows)
    pins = os.path.join(accts, "pins")
    LOCK, IDLE, HOLD = "com.freebsdx.Lock", "com.freebsdx.Idle", 2
    config = "screenlock.enabled=1\nscreenlock.timeout=6\nscreen.timeout_secs=600\n"
    try:
        with Session(work, "pin", strict=True, config=config) as s:
            holder = connect()
            holder.send(xbus_msg(IDLE, HOLD))               # (no lock till Settings is done)
            uid = os.getuid()
            with open(os.path.join(etc, "master.passwd"), "w") as f:
                f.write("root:*:0:0::0:0:Charlie &:/root:/bin/sh\n"
                        f"{me}:*:{uid}:{uid}::0:0:Sam Lee:{s.home}:/bin/sh\n")
            os.chmod(os.path.join(etc, "master.passwd"), 0o600)
            with open(os.path.join(etc, "group"), "w") as f:
                f.write(f"wheel:*:0:root,{me}\n{me}:*:{uid}:\n")
            subprocess.run(["/usr/sbin/pwd_mkdb", "-d", etc, "-p", os.path.join(etc, "master.passwd")], check=True)
            subprocess.run(["/usr/sbin/pw", "-V", etc, "usermod", me, "-h", "0"], input=b"old-secret\n", check=True)
            root_env = dict(XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(base.OUT, "freebsdx")),
                            XSESSIOND_ACCOUNTS=accts, XSESSIOND_FAKE_VT=os.path.join(accts, "vt.log"),
                            XSESSIOND_DEV_PREFIX=accts + "/dev/")
            root = s.start("xsessiond", [os.path.join(base.OUT, "xsessiond")], **root_env)
            wait_for(lambda: os.path.exists(os.path.join(s.runtime, "no-xsessiond")), 10, "the test root service")
            log = lambda: s.read_log("compositor")

            # ── Settings > Accounts > PIN ──
            st = MouseDriver(s, "settings_app")

            def shows(what, secs=8):
                is_it = what if callable(what) else (lambda t: t.strip() == what)
                wait_for(lambda: any(is_it(t) for t in st.texts()), secs, f"{what!r} in {st.texts()[:60]}")

            def control(label):
                st.screen()
                block = s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1]
                for _ in range(12):                         # (below or above the window: scrolled to)
                    out = [int(y) for y, rest in re.findall(r"control -?\d+,(-?\d+),\d+x\d+ out [^|\n]*\|([^\n]*)", block)
                           if rest.split("|")[-1] in (label, label + ", secure")]
                    if not out or re.search(r"control [^\n]* in [^|\n]*\|(?:[^\n]*\|)?" + re.escape(label) + r"(?:, secure)?\n", block):
                        break
                    w_, h_ = st.size()
                    st.ptr.wheel(st.ox + int(w_ * 0.6), st.oy + h_ // 2, base.WHEEL_NOTCH if out[0] > 0 else -base.WHEEL_NOTCH, 3)
                    st.screen()
                    block = s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1]
                for x, y, w, h, rest in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block):
                    if rest.split("|")[-1] in (label, label + ", secure"):
                        return int(x) + int(w) // 2, int(y) + int(h) // 2
                raise Failed(f"no control {label}: " + str(re.findall(r"\|([^|\n]*)\n", block)[:80]))

            def press(label):
                x, y = control(label)
                st.ptr.click(st.ox + x, st.oy + y)
                time.sleep(0.5 * base.TIME_SCALE)

            def fill(label, what):
                press(label)
                st.type(what)
                time.sleep(0.3 * base.TIME_SCALE)

            hits = [(x, y) for x, y, t in st.screen() if t == "Accounts" and x < 270]
            check(hits, f"Accounts isn't at the left: {st.texts()[:40]}")
            st.ptr.click(st.ox + hits[0][0] + 20, st.oy + hits[0][1] + 8)
            shows("You have no PIN.")
            fill("Your password", "wrong")
            fill("New PIN, 4 to 12 digits", "482915")
            fill("New PIN again", "482915")
            press("Set Up PIN")
            shows("Your password isn't right.", 12)
            check(not os.path.exists(pins), "a wrong password set a PIN")
            def refill(label, what):                        # (a refused try keeps what was typed)
                press(label)
                for _ in range(14):
                    st.key(14)                              # (Backspace)
                st.type(what)
                time.sleep(0.3 * base.TIME_SCALE)
            refill("Your password", "old-secret")
            refill("New PIN, 4 to 12 digits", "48a9")
            refill("New PIN again", "48a9")
            press("Set Up PIN")
            shows("A PIN is 4 to 12 digits.")
            for label in ("New PIN, 4 to 12 digits", "New PIN again"):
                refill(label, "482915")
            press("Set Up PIN")
            shows("Your PIN has been set.", 12)
            shows("You have a PIN.")
            kept = open(pins).read()
            check(re.fullmatch(re.escape(me) + r":6:\$6\$rounds=100000\$[./0-9A-Za-z]{16}\$[./0-9A-Za-z]{86}\n", kept), f"the PIN is kept as {kept!r}")
            check(os.stat(pins).st_mode & 0o077 == 0, "others can read the PINs")
            st.close()

            # ── The lock screen ──
            def lock_now(n):
                wait_for(lambda: log().count("Lock screen registered") >= n, 20, f"lock screen {n}")
                time.sleep(1.0 * base.TIME_SCALE)

            def seen():
                n = log().count("[ui-dump] end")
                kill_session(re.escape(os.path.basename(base.OUT)) + "/lockscreen|^lockscreen", signal.SIGUSR1)
                wait_for(lambda: log().count("[ui-dump] end") > n, 5, "what the lock screen shows")
                block = log().rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
                return [m.group(3) for m in re.finditer(r"\[ui-dump\] (-?\d+),(-?\d+) (.*)", block)]

            def key(code, ch=""):
                c = connect()
                for state in (1, 0):
                    c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, 0, ord(ch) if ch else 0)))
                    time.sleep(0.08 * base.TIME_SCALE)
                c.close()
                time.sleep(0.15 * base.TIME_SCALE)

            DIGIT = {"1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10, "0": 11}

            def digits(text):
                for ch in text:
                    key(DIGIT[ch], ch)

            def text_of(word, secs=8):
                wait_for(lambda: any(word in t for t in seen()), secs, f"{word!r} on the lock screen")

            holder.close()                                  # the idle lock may come now
            lock_now(1)
            key(28)                                         # (Enter lifts it, typing nothing)
            text_of("Use my password instead")
            digits("111111")                                # wrong: tried at the sixth, no Enter
            text_of("That PIN isn't right")
            check(log().count("Screen unlocked") == 0, "a wrong PIN unlocked it")
            time.sleep(1.5 * base.TIME_SCALE)               # (the second waits a second)
            digits("482915")
            wait_for(lambda: "Screen unlocked (PIN)" in log(), 10, "the right PIN to unlock")

            # ── xsessiond starts again: the password first, saying why ──
            root.terminate()
            root.wait(10)
            os.unlink(os.path.join(s.runtime, "no-xsessiond")) if os.path.exists(os.path.join(s.runtime, "no-xsessiond")) else None
            root = s.start("xsessiond-again", [os.path.join(base.OUT, "xsessiond")], **root_env)
            wait_for(lambda: os.path.exists(os.path.join(s.runtime, "no-xsessiond")), 10, "the test root service again")
            lock_now(2)
            key(28)
            text_of("Your password is needed after a restart.")
            check(not any("Use my password instead" in t or "Use my PIN instead" in t for t in seen()), "the PIN is offered after a restart")
            for ch in "old-secret":
                code = {"o": 24, "l": 38, "d": 32, "-": 12, "s": 31, "e": 18, "c": 46, "r": 19, "t": 20}[ch]
                key(code, ch)
            key(28)
            wait_for(lambda: log().count("Screen unlocked") == 2, 15, "the password to unlock after the restart")

            # ── Five wrong ones: the password again ──
            lock_now(3)
            digits("000000")                                # typed on the curtain: its first digit lifts it
            text_of("That PIN isn't right")                 # (and isn't lost: all six were tried)
            check(any("Use my password instead" in t for t in seen()), "no PIN asked for after the password")
            time.sleep(1.8 * base.TIME_SCALE)
            for wait in (2, 4, 8, 0):
                digits("000000")
                time.sleep((wait + 0.8) * base.TIME_SCALE)
            text_of("Too many wrong PINs. Enter your password.")
            check(log().count("Screen unlocked") == 2, "a wrong PIN unlocked it")
            check("a wrong PIN for " + me + " (5 in a row)" in s.read_log("xsessiond-again"), "xsessiond doesn't count them")
            check("482915" not in s.read_log("xsessiond") + s.read_log("xsessiond-again") + log(), "the PIN is in a log")
    finally:
        for k in ("FBX_ACCOUNTS_ETC", "FBX_FACES_DIR", "FBX_UI_DUMP"):
            os.environ.pop(k, None)


def _nt_hash(password):
    """MD4 of the password's UTF-16 (RFC 1320): OpenSSL 3 left MD4 out of Python's hashlib."""
    msg = bytearray(password.encode("utf-16-le"))
    n = len(msg) * 8
    msg += b"\x80"
    while len(msg) % 64 != 56:
        msg += b"\0"
    msg += struct.pack("<Q", n)
    rol = lambda x, s: ((x << s) | (x >> (32 - s))) & 0xffffffff
    h = [0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476]
    for at in range(0, len(msg), 64):
        x = struct.unpack("<16I", msg[at:at + 64])
        a, b, c, d = h
        for i in range(16):
            k = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15][i]
            f = (b & c) | (~b & d)
            a, b, c, d = d, rol((a + f + x[k]) & 0xffffffff, [3, 7, 11, 19][i % 4]), b, c
        for i in range(16):
            k = [0, 4, 8, 12, 1, 5, 9, 13, 2, 6, 10, 14, 3, 7, 11, 15][i]
            g = (b & c) | (b & d) | (c & d)
            a, b, c, d = d, rol((a + g + x[k] + 0x5a827999) & 0xffffffff, [3, 5, 9, 13][i % 4]), b, c
        for i in range(16):
            k = [0, 8, 4, 12, 2, 10, 6, 14, 1, 9, 5, 13, 3, 11, 7, 15][i]
            e = b ^ c ^ d
            a, b, c, d = d, rol((a + e + x[k] + 0x6ed9eba1) & 0xffffffff, [3, 9, 11, 15][i % 4]), b, c
        h = [(v + w) & 0xffffffff for v, w in zip(h, (a, b, c, d))]
    return struct.pack("<4I", *h).hex()


def s_sharing(work):
    """A folder of this computer's shared with other computers (SMB): Share… in Files, the
    listener of a test copy of the root service on a port of its own, on this computer's own
    addresses, Samba's smbclient opening it with a sharing password (if installed), read only,
    then Settings > Sharing stopping it, and the port closed. Never the computer's own files."""
    check(_nt_hash("") == "31d6cfe0d16ae931b73c59d7e0c089c0", "MD4 of nothing")      # (RFC 1320's)
    accts = os.path.join(work, "sharing")
    etc = os.path.join(accts, "etc")
    os.makedirs(etc, exist_ok=True)
    os.makedirs(os.path.join(accts, "dev"), exist_ok=True)
    listed = os.path.join(accts, "sharing-list")
    passwords = os.path.join(accts, "sharing-passwords")
    os.environ["FBX_ACCOUNTS_ETC"] = etc
    os.environ["FBX_TEST_SHARING"] = listed
    try:
        with Session(work, "sharing") as s:
            uid = os.getuid()
            with open(os.path.join(etc, "master.passwd"), "w") as f:
                f.write("root:*:0:0::0:0:Charlie &:/root:/bin/sh\n"
                        f"sam:*:{uid}:{uid}::0:0:Sam Lee:{s.home}:/bin/sh\n"
                        f"alex:*:{uid + 1}:{uid + 1}::0:0:Alex Kim:/nonexistent:/bin/sh\n"
                        f"cara:*:{uid + 2}:{uid + 2}::0:0:Cara Diaz:/nonexistent:/bin/sh\n")
            os.chmod(os.path.join(etc, "master.passwd"), 0o600)
            with open(os.path.join(etc, "group"), "w") as f:
                f.write(f"wheel:*:0:root,sam\nsam:*:{uid}:\n")
            subprocess.run(["/usr/sbin/pwd_mkdb", "-d", etc, "-p", os.path.join(etc, "master.passwd")], check=True)
            with open(passwords, "w") as f:
                f.write("sam:" + _nt_hash("share horse") + "\n")
            os.chmod(passwords, 0o600)
            os.makedirs(os.path.join(s.home, "Photos"))
            with open(os.path.join(s.home, "Photos", "cat.txt"), "w") as f:
                f.write("a cat")
            with socket.socket() as probe:                  # (a port nobody has)
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            mport = port + 1                                 # (the announcer's: mDNS, then WS-Discovery, its HTTP)
            s.start("xsessiond", [os.path.join(base.OUT, "xsessiond")],
                    XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(base.OUT, "freebsdx")),
                    XSESSIOND_ACCOUNTS=accts, XSESSIOND_FAKE_VT=os.path.join(accts, "vt.log"),
                    XSESSIOND_DEV_PREFIX=accts + "/dev/", XSESSIOND_SHARING=listed,
                    XSESSIOND_SHARING_PASSWORDS=passwords, XSESSIOND_XSMBD=os.path.join(base.OUT, "xsmbd"),
                    XSESSIOND_SHARING_PORT=str(port), XSESSIOND_XANNOUNCE=os.path.join(base.OUT, "xannounce"),
                    XSESSIOND_MDNS_PORT=str(mport))
            wait_for(lambda: os.path.exists(os.path.join(s.runtime, "no-xsessiond")), 10, "the test root service")

            def answers():
                with socket.socket() as c:
                    c.settimeout(2)
                    return c.connect_ex(("127.0.0.1", port)) == 0
            check(not answers(), "the port is open with nothing shared")

            def announced():
                """Whether the announcer answers: mDNS for _smb._tcp, a WS-Discovery Probe, LLMNR for its bare name."""
                q = struct.pack(">6H", 5, 0, 1, 0, 0, 0) + b"".join(bytes([len(l)]) + l for l in (b"_smb", b"_tcp", b"local")) + b"\0" + struct.pack(">HH", 12, 1)
                probe = ('<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
                         'xmlns:wsd="http://schemas.xmlsoap.org/ws/2005/04/discovery"><soap:Header><wsa:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe'
                         '</wsa:Action><wsa:MessageID>urn:uuid:%s</wsa:MessageID></soap:Header><soap:Body><wsd:Probe><wsd:Types>wsdp:Device</wsd:Types>'
                         '</wsd:Probe></soap:Body></soap:Envelope>' % os.urandom(16).hex()).encode()
                name = socket.gethostname().split(".")[0].encode()
                bare = struct.pack(">6H", 6, 0, 1, 0, 0, 0) + bytes([len(name)]) + name + b"\0" + struct.pack(">HH", 1, 1)
                got = []
                for what, at in ((q, mport), (probe, mport + 1), (bare, mport + 3)):
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
                        u.settimeout(0.5)
                        u.sendto(what, ("127.0.0.1", at))
                        try:
                            got.append(u.recv(8192))
                        except OSError:
                            got.append(b"")
                return got
            check(announced() == [b"", b"", b""], "announced with nothing shared")

            # Files: Share… on a folder of one's own.
            f = MouseDriver(s, "files")
            wait_for(lambda: "Photos" in f.texts(), 8, f"Photos in {f.texts()[:30]}")
            def share_card():
                x, y = f.where("Photos")
                f.ptr.to(x, y)
                time.sleep(0.2)
                for down in (1, 0):
                    f.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT,
                                          struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, 273, down, 0, 0)))
                    time.sleep(0.1)
                time.sleep(0.4 * base.TIME_SCALE)
                f.press("Share…")
                wait_for(lambda: "Share “Photos”" in f.texts(), 8, f"the Share card: {f.texts()[:30]}")
            share_card()
            f.press("Share")
            wait_for(lambda: any("is shared as Photos" in t for t in f.texts()), 12, f"shared: {f.texts()[:30]}")
            got = open(listed).read()
            check(got == f"owner\t{uid}\nshare\tPhotos\tro\t{os.path.realpath(os.path.join(s.home, 'Photos'))}\n",
                  f"the sharing list is {got!r}")
            wait_for(answers, 5, "the port to be open")
            wait_for(lambda: all(announced()), 5, "the announcer to answer")
            m, w, bare = announced()
            check(b"_smb" in m and b"ProbeMatch" in w and b"pub:Computer" in w and bare.endswith(socket.inet_aton("127.0.0.1")),
                  f"what's announced: {m!r} {w[:300]!r} {bare!r}")

            # Another computer (Samba's own client) opens it with the sharing password.
            client = shutil.which("smbclient")
            if client:
                run = lambda who, what: subprocess.run([client, "-p", str(port), "//127.0.0.1/Photos", "-U", who, "-c", what],
                                                       capture_output=True, text=True, timeout=30)
                r = run("sam%share horse", "get cat.txt /dev/stdout")
                check("a cat" in r.stdout, f"smbclient read: {r.stdout!r} {r.stderr[-300:]!r}")
                r = run("sam%wrong horse", "ls")
                check("LOGON_FAILURE" in r.stdout + r.stderr, f"a wrong password: {r.stdout[-200:]!r}")
                with open(os.path.join(work, "new.txt"), "w") as nf:
                    nf.write("no")
                r = run("sam%share horse", f"put {os.path.join(work, 'new.txt')} new.txt")
                check("ACCESS_DENIED" in r.stdout + r.stderr, f"a read-only folder took a file: {r.stdout[-200:]!r}")
                check(not os.path.exists(os.path.join(s.home, "Photos", "new.txt")), "the file is there")

                # Another person with a sharing password opens it too, until it's Sam's alone.
                with open(passwords, "a") as pf:
                    pf.write("alex:" + _nt_hash("alex horse") + "\n" + "cara:" + _nt_hash("cara horse") + "\n")
                check("a cat" in run("alex%alex horse", "get cat.txt /dev/stdout").stdout, "alex can't open a folder for everyone")
                guest = lambda: subprocess.run([client, "-p", str(port), "//127.0.0.1/Photos", "-N", "-c", "get cat.txt /dev/stdout"],
                                               capture_output=True, text=True, timeout=30)
                r = guest()
                check("a cat" not in r.stdout, f"a guest opened it before guests were let in: {r.stdout[-200:]!r}")
                gs = MouseDriver(s, "settings_app")
                hits = [(x, y) for x, y, t in gs.screen() if t == "Sharing" and x < 270]
                check(hits, f"Sharing isn't at the left: {gs.texts()[:40]}")
                gs.ptr.click(gs.ox + hits[0][0] + 20, gs.oy + hits[0][1] + 8)
                wait_for(lambda: any(c[6] == "Guests can open Photos, without a password" for c in controls(gs)), 8, f"no guest switch: {controls(gs)}")
                sw = [c for c in controls(gs) if c[6] == "Guests can open Photos, without a password"][0]
                gs.ptr.click(gs.ox + sw[0] + sw[2] // 2, gs.oy + sw[1] + sw[3] // 2)
                wait_for(lambda: open(listed).read().endswith("/Photos\tguest\n"), 12, f"the sharing list is {open(listed).read()!r}")
                wait_for(lambda: any("and guests" in t for t in gs.texts()), 8, f"Settings doesn't say guests: {gs.texts()[:40]}")
                wait_for(lambda: "a cat" in guest().stdout, 8, "a guest can't read a folder open to guests")
                gs.close()
                share_card()
                box = [c for c in controls(f) if c[6] == "Only I can open it"]
                check(box, f"no 'Only I can open it' box: {controls(f)}")
                f.ptr.click(f.ox + box[0][0] + box[0][2] // 2, f.oy + box[0][1] + box[0][3] // 2)
                time.sleep(0.3 * base.TIME_SCALE)
                f.press("Save")
                wait_for(lambda: any("is shared as Photos" in t for t in f.texts()), 12, f"saved: {f.texts()[:30]}")
                got = open(listed).read()
                check(got.endswith("/Photos\tmine\n"), f"the sharing list is {got!r}")   # (and guests no more)
                r = guest()
                check("a cat" not in r.stdout, f"a guest opened Sam's own folder: {r.stdout[-200:]!r}")
                r = run("alex%alex horse", "get cat.txt /dev/stdout")
                check("a cat" not in r.stdout and "ACCESS_DENIED" in r.stdout + r.stderr, f"alex opened Sam's own folder: {r.stdout[-200:]!r} {r.stderr[-200:]!r}")
                check("a cat" in run("sam%share horse", "get cat.txt /dev/stdout").stdout, "Sam can't open their own folder")
            else:
                print("    (no smbclient: the folder isn't opened from another computer here)", flush=True)
            f.close()

            # Settings > Sharing: there, and stopped.
            st = MouseDriver(s, "settings_app")
            hits = [(x, y) for x, y, t in st.screen() if t == "Sharing" and x < 270]
            check(hits, f"Sharing isn't at the left: {st.texts()[:40]}")
            st.ptr.click(st.ox + hits[0][0] + 20, st.oy + hits[0][1] + 8)
            wait_for(lambda: "Photos" in st.texts(), 8, f"Photos in Settings: {st.texts()[:40]}")
            if client:
                check(any("Only you" in t for t in st.texts()), f"Settings doesn't say it's Sam's alone: {st.texts()[:40]}")
                # Alex chosen: Alex opens it, Cara (not chosen, with a sharing password too) doesn't.
                wait_for(lambda: any(c[6] == "Choose who can open Photos" for c in controls(st)), 8, f"no Choose People…: {controls(st)}")
                st.press("Choose People…")
                wait_for(lambda: any(c[6] == "Alex Kim (alex)" for c in controls(st)), 8, f"the people to choose: {st.texts()[:40]}")
                check(not any(c[6].startswith("Sam Lee") for c in controls(st)), "Sam is offered to choose themselves")
                box = [c for c in controls(st) if c[6] == "Alex Kim (alex)"][0]
                st.ptr.click(st.ox + box[0] + box[2] // 2, st.oy + box[1] + box[3] // 2)
                wait_for(lambda: open(listed).read().endswith("/Photos\tonly:alex\n"), 12, f"the sharing list is {open(listed).read()!r}")
                wait_for(lambda: any("You and Alex Kim" in t for t in st.texts()), 8, f"Settings doesn't name Alex: {st.texts()[:40]}")
                wait_for(lambda: "a cat" in run("alex%alex horse", "get cat.txt /dev/stdout").stdout, 8, "Alex, chosen, can't open it")
                r = run("cara%cara horse", "get cat.txt /dev/stdout")
                check("a cat" not in r.stdout and "ACCESS_DENIED" in r.stdout + r.stderr, f"Cara, not chosen, opened it: {r.stdout[-200:]!r}")
                check("a cat" in run("sam%share horse", "get cat.txt /dev/stdout").stdout, "Sam can't open their own folder with Alex chosen")
            st.press("Stop Sharing")
            wait_for(lambda: "No folders are shared" in st.texts(), 12, f"stopped: {st.texts()[:40]}")
            check(open(listed).read() == "", f"still listed: {open(listed).read()!r}")
            wait_for(lambda: not answers(), 5, "the port to be closed")
            check(announced() == [b"", b"", b""], "still announced once stopped")
            for name in ("compositor", "xsessiond", "settings_app", "files"):
                check("share horse" not in s.read_log(name), f"the sharing password is in {name}'s log")
            st.close()
    finally:
        del os.environ["FBX_ACCOUNTS_ETC"]
        del os.environ["FBX_TEST_SHARING"]


def s_sign_in(work):
    """The sign-in screen lists the people (not system accounts), shows the chosen one's
    picture and name, tells of Caps Lock, shows the password when asked, says how long to
    wait after a wrong one, and changes the layout and high contrast. The lock screen shows
    the time and how many notices there are (never what they say), a key lifts it, Esc
    lowers it, and a wrong password doesn't unlock it. Made-up people; no real password."""
    people = os.path.join(work, "passwd")
    with open(people, "w") as f:
        f.write("root:*:0:0:Charlie &:/root:/bin/csh\n"
                "sam:*:1001:1001:Sam Lee,,,:/home/sam:/bin/sh\n"
                "alex:*:1002:1002::/home/alex:/usr/local/bin/zsh\n"
                "mailer:*:1003:1003:Mail daemon:/var/mail:/usr/sbin/nologin\n"
                "nobody:*:65534:65534:Unprivileged user:/nonexistent:/usr/sbin/nologin\n")
    os.environ["FBX_TEST_PASSWD"] = people
    try:
        with Session(work, "sign-in") as s:
            d = MouseDriver(s, "xlogin")

            def controls():
                d.screen()
                block = s.read_log("xlogin").rsplit("[ui-dump] begin", 1)[1]
                return [(int(x) + int(w) // 2, int(y) + int(h) // 2, rest.split("|")[-1], rest.split("|")[0])
                        for x, y, w, h, rest in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block)]

            def press(label):
                hits = [(x, y) for x, y, l, _ in controls() if l == label or l.startswith(label + ",")]
                check(hits, f"no control {label}: {[l for *_, l, _ in controls()][:40]}")
                d.ptr.click(d.ox + hits[0][0], d.oy + hits[0][1])
                time.sleep(0.6 * base.TIME_SCALE)

            def shows(what, secs=6):
                is_it = what if callable(what) else (lambda t: t.strip() == what)
                wait_for(lambda: any(is_it(t) for t in d.texts()), secs, f"{what!r} in {d.texts()[:40]}")

            shows("Sam Lee")
            labels = [l for *_, l, _ in controls()]
            check(any(l.startswith("alex") for l in labels), f"alex isn't offered: {labels}")
            for nobody in ("Charlie", "Mail daemon", "Unprivileged user"):
                check(not any(nobody in t for t in d.texts() + labels), f"{nobody} is offered")
            press("alex")
            wait_for(lambda: sum(t.strip() == "alex" for t in d.texts()) >= 2, 5, "alex to be chosen")

            # Caps Lock: a capital without Shift says so; a small letter takes it back.
            d.type("W")
            shows(lambda t: "Caps Lock is on" in t)
            d.type("rong")
            wait_for(lambda: not any("Caps Lock is on" in t for t in d.texts()), 5, "the Caps Lock line to go")
            press("Show the password")
            shows("Wrong")
            check(any(l == "Hide the password" for *_, l, _ in controls()), "the button doesn't say it hides")
            d.enter()
            shows(lambda t: "That password isn't right" in t)
            check("Wrong" not in d.texts(), "the wrong password stayed in the field")

            # The layout, high contrast; the power menu (nothing pressed in it).
            press("Keyboard layout")
            press("German")
            shows("DE")
            wait_for(lambda: "keymap.layout=de" in open(os.path.join(s.home, ".config", "freebsd-x", "config")).read(), 5, "the layout kept")
            press("Accessibility")
            before = next(v for *_, l, v in controls() if l == "High contrast")
            press("High contrast")
            check(next(v for *_, l, v in controls() if l == "High contrast") != before, "high contrast didn't change")
            press("Power")
            for what in ("Sleep", "Restart", "Shut Down"):
                shows(what)
            d.key(1)
            wait_for(lambda: "Restart" not in d.texts(), 5, "Esc to close it")
            check("DENIED" not in s.read_log("compositor"), "the sign-in screen was refused something")
            # These people aren't who runs this desktop: whatever was typed, it isn't theirs.
            check("Sign-in refused for alex: this desktop was started by another account" in s.read_log("compositor"),
                  "another account's password was looked at")
            d.close()
        # A desktop started by hand is offered to the one who started it alone.
        os.environ["FBX_TEST_OWNER"] = "1001"
        with Session(work, "sign-in-owner") as s:
            d = MouseDriver(s, "xlogin")
            wait_for(lambda: any(t.strip() == "Sam Lee" for t in d.texts()), 6, f"Sam in {d.texts()[:40]}")
            d.screen()
            check("alex" not in s.read_log("xlogin").rsplit("[ui-dump] begin", 1)[1], "alex is offered sam's desktop")
            d.close()
    finally:
        del os.environ["FBX_TEST_PASSWD"]
        os.environ.pop("FBX_TEST_OWNER", None)

    # The lock screen.
    os.environ["FBX_UI_DUMP"] = "1"                        # (the desktop starts the lock screen)
    try:
        with Session(work, "sign-in-lock", strict=True, config="screenlock.enabled=1\nscreenlock.timeout=8\n") as s:
            log = lambda: s.read_log("compositor")
            r = call("com.freebsdx.Notification", 1, struct.pack("<II48s156s44s", 0, 0, b"Secret plans", b"Only for you", b"Testing"))
            wait_for(lambda: "Lock screen registered" in log(), 25, "the lock screen")
            time.sleep(1.5 * base.TIME_SCALE)

            def locked():
                n = log().count("[ui-dump] end")
                kill_session(re.escape(os.path.basename(base.OUT)) + "/lockscreen|^lockscreen", signal.SIGUSR1)
                wait_for(lambda: log().count("[ui-dump] end") > n, 5, "what the lock screen shows")
                block = log().rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
                return [m.group(3) for m in re.finditer(r"\[ui-dump\] (-?\d+),(-?\d+) (.*)", block)]

            def key(code, ch=""):
                c = connect()
                for state in (1, 0):
                    c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, 0, ord(ch) if ch else 0)))
                    time.sleep(0.1 * base.TIME_SCALE)
                c.close()
                time.sleep(0.6 * base.TIME_SCALE)

            t = locked()
            check(any(re.fullmatch(r"\d{1,2}:\d\d", x.strip()) for x in t), f"no time on the lock screen: {t[:20]}")
            check("Locked" not in t, f"the password shows before a key: {t[:20]}")
            check(not any("Secret" in x or "Only for you" in x for x in t), "the lock screen tells what a notice says")
            check(r is None or any(x.strip().endswith(" 1") for x in t), f"the notice isn't counted: {t[:20]}")
            key(30, "a")
            wait_for(lambda: "Locked" in locked(), 5, "a key to lift it")
            key(1)
            wait_for(lambda: "Locked" not in locked(), 5, "Esc to lower it")
            key(30, "a"); key(30, "b"); key(28)
            wait_for(lambda: any("That password isn't right" in x for x in locked()), 8, "the wrong password refused")
            check("Screen unlocked" not in log(), "a wrong password unlocked it")
    finally:
        del os.environ["FBX_UI_DUMP"]


def s_new_computer(work):
    """The first start of a computer nobody uses, as Recovery's "Remove everything" leaves one:
    in the sign-in screen's place a page asks who will, and the root service (a test copy, with
    made-up accounts) makes that person, an administrator. Then the sign-in screen, with them on
    it. The password is nowhere but as a hash in the accounts; and with somebody there, the page
    doesn't come, mark or not."""
    accts, run = os.path.join(work, "fs-accts"), os.path.join(work, "fs-run")
    etc, greeter_home = os.path.join(accts, "etc"), os.path.join(accts, "greeter")
    for d in (etc, os.path.join(accts, "dev"), os.path.join(accts, "home"), greeter_home, run):
        os.makedirs(d, exist_ok=True)
    uid = os.getuid()
    with open(os.path.join(etc, "master.passwd"), "w") as f:
        f.write("root:*:0:0::0:0:Charlie &:/root:/bin/sh\n"
                f"xgreeter:*:{uid}:{uid}::0:0:FreeBSD-X sign-in screen:{greeter_home}:/usr/sbin/nologin\n")
    os.chmod(os.path.join(etc, "master.passwd"), 0o600)
    with open(os.path.join(etc, "group"), "w") as f:
        f.write("wheel:*:0:root\nvideo:*:44:\n")
    subprocess.run(["/usr/sbin/pwd_mkdb", "-d", etc, "-p", os.path.join(etc, "master.passwd")], check=True)
    mark = os.path.join(accts, "new-computer")
    open(mark, "w").close()
    greeter_sock = os.path.join(run, "xdg", "xgreeter", "freebsdx.sock")
    saved_sock = base.SOCK
    s = Session(work, "new-computer")
    xs = lambda: s.read_log("xsessiond")

    def at(n, program, *args):
        wait_for(lambda: xs().count("the sign-in screen started") >= n, 20, f"sign-in screen #{n}: {xs()[-800:]}")
        wait_for(lambda: os.path.exists(greeter_sock), 20, f"sign-in screen #{n}'s socket")
        time.sleep(1.0 * base.TIME_SCALE)
        base.SOCK = greeter_sock
        return MouseDriver(s, program, *args, env={"XBUS_SOCKET": greeter_sock})

    try:
        s.start("xsessiond", [os.path.join(base.OUT, "xsessiond")],
                XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(base.OUT, "freebsdx")),
                XSESSIOND_ACCOUNTS=accts, XSESSIOND_FAKE_VT=os.path.join(accts, "vt.log"),
                XSESSIOND_DEV_PREFIX=accts + "/dev/", XSESSIOND_DESKTOP_TEST=run,
                XSESSIOND_SESSION_SCRIPT=os.path.join(ROOT, "core", "xserver", "session", "freebsdx-session"),
                FBX_TEST_PASSWD=os.path.join(etc, "passwd"), FBX_TEST_NEW_COMPUTER=mark)
        told = lambda: open(os.path.join(greeter_home, ".local", "state", "freebsdx", "freebsdx.log"), errors="replace").read().count("asking who will")
        a = at(1, "installer", "--new-computer")
        wait_for(lambda: told() == 1, 10, "the sign-in screen to ask who will use it")

        def shows(what, secs=10):
            wait_for(lambda: any(what in t for t in a.texts()), secs, f"{what!r} in {a.texts()[:40]}")

        shows("Welcome to FreeBSD-X")
        shows("Step 1 of 3")
        check(not any("erase" in t.lower() or "stick" in t for t in a.texts()), f"the installer's words: {a.texts()}")
        a.press("Next")
        shows("Step 2 of 3")
        check(not any("for root" in t for t in a.texts()), "root's password asked about")
        time.sleep(0.5 * base.TIME_SCALE)
        for i, t in enumerate(("Mina Kim", None, "correct horse", "correct horse")):
            if i:
                a.key(15, "\t")
            if t:
                a.type(t)
        a.press("Next")
        shows("Step 3 of 3")
        a.press("Next")
        shows("Sign in with the password you chose", 20)
        with open(os.path.join(etc, "master.passwd")) as f:
            mina = [l.split(":") for l in f if l.startswith("mina:")]
        check(len(mina) == 1 and mina[0][1].startswith("$6$") and mina[0][7] == "Mina Kim", f"the account: {[m[2:] for m in mina]}")
        with open(os.path.join(etc, "group")) as f:
            groups = f.read()
        check(all(re.search(rf"^{g}:.*[:,]mina\b", groups, re.M) for g in ("wheel", "video")), f"their groups: {groups}")
        check(not os.path.exists(mark), "the mark is still there")
        for what in ("tzsetup -s", "sysrc hostname=freebsd-x", "write /usr/local/etc/freebsdx/first-start"):
            check(what in xs(), f"{what} not done: {xs()[-1500:]}")
        check("$6$" not in xs() and "correct horse" not in xs(), "a password in the log")

        # On to the sign-in screen, where they are; the mark back, it stays that one.
        open(mark, "w").close()
        try:
            a.press("Sign in")
        except OSError:
            pass                                          # (that screen ends at the click)
        a = at(2, "xlogin")
        shows("Mina Kim")
        check(told() == 0, "asked again, with somebody there")      # (a new log, since)
    finally:
        base.SOCK = saved_sock
        s.__exit__(None, None, None)


def s_installer(work):
    """The live stick's installer, all the way but for the disk: its pages, the desktop, the
    root service (a test copy of it) and the root helper in a dry run. The answers arrive as
    they were given, with the password as a hash only and in nothing that's written; how it
    goes is followed to its end; one can be stopped; and no other program may start one."""
    accts = os.path.join(work, "inst")
    etc, said = os.path.join(accts, "etc"), os.path.join(accts, "answers")
    os.makedirs(etc, exist_ok=True)
    os.makedirs(os.path.join(accts, "dev"), exist_ok=True)
    helper = os.path.join(accts, "helper")

    def write_helper(fail="", pace=60, bios=0, serial="FBX0001"):
        # (Written beside it and moved over: the root service may be starting it.)
        with open(helper + ".new", "w") as f:
            f.write(HELPER.replace("@FAIL@", fail).replace("@PACE@", str(pace)).replace("@BIOS@", str(bios)).replace("@SERIAL@", serial))
        os.chmod(helper + ".new", 0o755)
        os.replace(helper + ".new", helper)

    HELPER = (  "#!/bin/sh\n"
                'if [ "$1" = disks ]; then\n'
                "    printf 'live\\t1\\nbios\\t@BIOS@\\nda0\\t32000000000\\tFreeBSD-X is running from this one\\tThe Stick\\n'\n"
                "    printf 'nda0\\t256060514304\\t\\tMade-up Disk 256\\t@SERIAL@\\n'\n"
                "    printf 'nda1\\t256060514304\\t\\tMade-up Disk 256\\tFBX0002\\n'\n"
                "    exit\n"
                "fi\n"
                f"umask 077; cat > {said}\n"
                f"export FBX_INSTALL_DIR={accts} FBX_INSTALL_PACE=@PACE@ FBX_INSTALL_FAIL='@FAIL@'\n"
                f"exec {os.path.join(base.OUT, 'xinstalld')} dry-run < {said}\n")
    write_helper(pace=400)                               # (the first is looked at, then stopped: not over before that)
    status = os.path.join(accts, "freebsdx-install")
    os.environ.update(FBX_ACCOUNTS_ETC=etc, FBX_INSTALL_HELPER=helper, FBX_INSTALL_STATUS=status,
                      FBX_INSTALL_LOG=os.path.join(accts, "freebsdx-install.log"))
    try:
        with Session(work, "installer") as s:
            uid = os.getuid()
            with open(os.path.join(etc, "master.passwd"), "w") as f:
                f.write(f"root:*:0:0::0:0:Charlie &:/root:/bin/sh\nlive:*:{uid}:{uid}::0:0:Live:{s.home}:/bin/sh\n")
            os.chmod(os.path.join(etc, "master.passwd"), 0o600)
            with open(os.path.join(etc, "group"), "w") as f:
                f.write(f"wheel:*:0:root,live\nvideo:*:44:\nlive:*:{uid}:\n")
            subprocess.run(["/usr/sbin/pwd_mkdb", "-d", etc, "-p", os.path.join(etc, "master.passwd")], check=True)
            s.start("xsessiond", [os.path.join(base.OUT, "xsessiond")],
                    XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(base.OUT, "freebsdx")),
                    XSESSIOND_ACCOUNTS=accts, XSESSIOND_FAKE_VT=os.path.join(accts, "vt.log"),
                    XSESSIOND_DEV_PREFIX=accts + "/dev/", XSESSIOND_INSTALL_HELPER=helper, XSESSIOND_INSTALL_STATUS=status)
            wait_for(lambda: os.path.exists(os.path.join(s.runtime, "no-xsessiond")), 10, "the test root service")

            # Not for any other program: no disks told, nothing started.
            send("com.freebsdx.Install", 0x03, b"")
            wait_for(lambda: "DENIED: com.freebsdx.Install" in s.read_log("compositor"), 8, "another program refused")

            # A computer that a BIOS started: said so, and there's no way on.
            write_helper(bios=1)
            a = MouseDriver(s, "installer")
            wait_for(lambda: any("starts with a BIOS" in t for t in a.texts()), 10, f"a BIOS said: {a.texts()[:20]}")
            a.press("Next")
            time.sleep(1.0 * base.TIME_SCALE)
            check(not any("Made-up Disk" in t for t in a.texts()), "past the first page, on a computer with a BIOS")
            s.procs[-1].terminate()
            s.procs.pop().wait(10)
            write_helper(pace=400)
            a = MouseDriver(s, "installer")
            denied = lambda: re.findall(r"[^\n]*DENIED[^\n]*", s.read_log("compositor"))
            before = len(denied())

            def shows(what, secs=10):
                wait_for(lambda: any(what in t for t in a.texts()), secs, f"{what!r} in {a.texts()[:40]}")

            def tick(what="Checkbox"):
                a.screen()
                dump = s.read_log("installer").rsplit("[ui-dump] begin", 1)[1]
                x, y, w, h = map(int, re.search(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in " + what, dump).groups())
                a.ptr.click(a.ox + x + w // 2, a.oy + y + h // 2)

            shows("Step 1 of 5")
            wait_for(lambda: "installer" and any("needs no internet" in t for t in a.texts()), 8, "the live stick known")
            a.press("Next")
            shows("Made-up Disk 256")
            shows("FreeBSD-X is running from this one")
            shows("Serial number FBX0001")               # (two alike: this tells them apart)
            shows("Serial number FBX0002")
            a.key(1)                                     # Esc: back; and forward again: nothing is lost on the way
            shows("Step 1 of 5")
            a.press("Next")
            shows("Made-up Disk 256")
            # By the keyboard, which stays on the disk that Enter chose.
            for _ in range(8):
                if "Made-up Disk 256" in (keyboard_on(a) or ""):
                    break
                a.tab()
            check("FBX0001" in (keyboard_on(a) or ""), f"Tab doesn't come to the first disk: {keyboard_on(a)}")
            a.enter()
            wait_for(lambda: "chosen" in (keyboard_on(a) or ""), 4, "the keyboard on the chosen disk")
            a.press("Next")
            shows("Step 3 of 5")
            time.sleep(0.5 * base.TIME_SCALE)
            for i, t in enumerate(("Sam Lee", None, "correct horse", "correct horse")):
                if i:
                    a.key(28, "\r")                     # (Enter, with something missing: the next field)
                    time.sleep(0.2 * base.TIME_SCALE)
                if t:
                    a.type(t)
                if i == 1:
                    # The sign-in name made of the full one can be emptied, and another typed.
                    check("sam" in a.texts(), f"no sign-in name from the full one: {a.texts()}")
                    for _ in range(4):
                        a.key(14)
                    wait_for(lambda: "sam" not in a.texts(), 4, "the sign-in name emptied")
                    time.sleep(0.5 * base.TIME_SCALE)
                    check("sam" not in a.texts(), "the emptied sign-in name came back")
                    a.type("lee7")
                    wait_for(lambda: "lee7" in a.texts(), 4, "a sign-in name of one's own")
            a.press("Next")
            shows("Step 4 of 5")
            time.sleep(0.5 * base.TIME_SCALE)
            # By its country, chosen as it's typed.
            a.type("korea")
            shows("the time in Seoul")
            a.key(28, "\r")
            shows("the time in Seoul")
            shows("own clock keeps local time")
            a.press("Next")
            shows("Ready to install")
            check(not os.path.exists(said), "something was started before it was said yes to")
            shows("Erase everything on Made-up Disk 256 (serial number FBX0001)")
            # Another of the same name, size and model in its place: told by its serial number, and chosen again.
            tick()
            write_helper(pace=400, serial="FBX0009")
            shows("Step 2 of 5")
            shows("Serial number FBX0009")
            a.press("Next")
            time.sleep(0.8 * base.TIME_SCALE)
            check(any("Step 2 of 5" in t for t in a.texts()), "on, with a disk that nobody chose")
            write_helper(pace=400)
            shows("Serial number FBX0001")
            a.press("Made-up Disk 256")
            for step in ("Step 3 of 5", "Step 4 of 5"):
                time.sleep(0.4 * base.TIME_SCALE)
                a.press("Next")
                shows(step)
            time.sleep(0.5 * base.TIME_SCALE)
            a.key(28, "\r")                             # Enter, with no city typed: on, and the zone stays
            shows("Ready to install")
            check(any(t.strip().startswith("Seoul") for t in a.texts()), f"Enter chose another time zone: {a.texts()}")
            a.press("Erase and install")                 # (the tick was for the other one)
            time.sleep(0.5 * base.TIME_SCALE)
            check(not os.path.exists(said), "started without a tick for this disk")

            # Stopped, then again to its end.
            tick()
            a.press("Erase and install")
            shows("Preparing the disk")
            a.press("Show details")                      # what it does, line by line, as it goes
            shows(" $ /")
            a.press("Hide details")
            wait_for(lambda: not any(" $ /" in t for t in a.texts()), 5, "the details away again")
            a.press("Stop")
            shows("Stop now?")
            a.press("Stop")
            shows("Stopped")
            check("state=cancelled" in open(status).read(), open(status).read())
            check(not any(" $ /" in t for t in a.texts()), "the details, unasked")
            a.press("Show details")
            shows("a dry run: nothing is done")          # (all of it now: its first line too)
            check(any("freebsdx-install.log" in t for t in a.texts()), "where all of it is")
            a.press("Hide details")

            # A step that fails: said in words, with what was done a click away; then again.
            write_helper("zpool create")
            a.press("Try again")
            for _ in range(3):
                time.sleep(0.4 * base.TIME_SCALE)
                a.press("Next")
            shows("Ready to install")
            tick()
            a.press("Erase and install")
            shows("It couldn't be installed", 20)
            shows("This went wrong:")
            check("state=failed" in open(status).read(), open(status).read())
            a.press("Show details")
            shows("made up: this step was asked to fail")
            a.press("Hide details")
            write_helper()
            a.press("Try again")
            # This time with the disk encrypted: no way on before its password is there, twice.
            shows("Step 2 of 5")
            tick("Switch")
            shows("Choose a password for the disk")
            a.press("Next")
            time.sleep(0.5 * base.TIME_SCALE)
            check(any("Step 2 of 5" in t for t in a.texts()), "on, with no password for the disk")
            a.type("battery staple")
            a.key(15, "\t")
            a.type("battery staple")
            for _ in range(3):
                time.sleep(0.4 * base.TIME_SCALE)
                a.press("Next")
            shows("Ready to install")
            shows("asked for at each start")
            tick()
            a.press("Erase and install")
            shows("Copying FreeBSD-X", 15)
            shows("FreeBSD-X is installed", 30)
            check("state=done" in open(status).read(), open(status).read())

            got = dict(l.split("=", 1) for l in open(said).read().splitlines())
            want = {"disk": "nda0", "disk_bytes": "256060514304", "disk_model": "Made-up Disk 256", "disk_serial": "FBX0001",
                    "login": "lee7", "full_name": "Sam Lee", "root_password": "0",
                    "hostname": "freebsd-x", "keyboard": "us", "locale": "en_US.UTF-8", "timezone": "Asia/Seoul", "clock_local": "0", "disk_password": "battery staple"}
            check({k: got.get(k) for k in want} == want, f"the answers: {got}")
            check(got["password_hash"].startswith("$6$") and len(got["password_hash"]) > 90, "the password's hash")
            os.unlink(said)
            for name in ("compositor", "xsessiond", "installer"):
                log = s.read_log(name)
                check("correct horse" not in log and "battery staple" not in log and "$6$" not in log, f"a password in {name}'s log")
            story = open(os.path.join(accts, "freebsdx-install.log")).read()
            check("$6$" not in story and "battery staple" not in story and "zpool create" in story, "the installer's own log")
            check("geli init" in story and "nda0p4.eli" in story, "the disk wasn't encrypted")
            before_it = open(os.path.join(accts, "freebsdx-install.log.1")).read()
            check("geli init" not in before_it, "encrypted, unasked")
            check("asked to fail" in before_it and "asked to fail" not in story, "the failed try's log, kept beside the last one's")
            check("$6$" not in before_it, "a password in the failed try's log")
            check(len(denied()) == before, f"something the installer asked was denied: {denied()[before:][:5]}")
    finally:
        for k in ("FBX_ACCOUNTS_ETC", "FBX_INSTALL_HELPER", "FBX_INSTALL_STATUS", "FBX_INSTALL_LOG"):
            os.environ.pop(k, None)


def s_first_start(work):
    """The language and keyboard the computer was set up with (the installer's first-start
    file) are the desktop's until its person chooses: the keys a password is typed with at the
    sign-in screen are the ones it was made with. A person's own choice wins; a file that says
    nonsense changes nothing."""
    said = os.path.join(work, "first-start")
    os.environ["FBX_FIRST_START"] = said
    try:
        for name, text, own, want in (("fs-set", "locale=ko_KR.UTF-8\nkeyboard=us:dvorak\n", None, ("ko_KR.UTF-8", "us", "dvorak")),
                                      ("fs-own", "locale=ko_KR.UTF-8\nkeyboard=us:dvorak\n", "keymap.layout=de\n", ("ko_KR.UTF-8", "de", "")),
                                      ("fs-odd", "locale=xx\nkeyboard=;;\n", None, ("en_US.UTF-8", "us", ""))):
            with open(said, "w") as f:
                f.write(text)
            with Session(work, name, config=own) as s:
                log = lambda: s.read_log("compositor")
                wait_for(lambda: f"LocaleService: locale = {want[0]}" in log(), 8, f"{want[0]} in {name}")
                wait_for(lambda: f"KeymapService: layout '{want[1]}' variant '{want[2]}'" in log(), 8, f"{want[1]}({want[2]}) in {name}")
    finally:
        os.environ.pop("FBX_FIRST_START", None)


def s_recovery(work):
    """Recovery, all the way but for the disk: its pages, the desktop, the root service (a test
    copy) and the root helper in its dry run. Nothing is done before an administrator's right
    password; the password is in nothing that's written; each action asks for what was chosen;
    one can be stopped; and no other program may ask for any."""
    d = os.path.join(work, "rec")
    os.makedirs(os.path.join(d, "dev"), exist_ok=True)
    hashed = subprocess.run(["/usr/bin/openssl", "passwd", "-6", "-salt", "saltsalt", "correct horse"],
                            capture_output=True, text=True, check=True).stdout.strip()
    with open(os.path.join(d, "rc.conf"), "w") as f:
        f.write('hostname="desk.home"\nkld_list="broken"\n')
    with open(os.path.join(d, "master.passwd"), "w") as f:
        f.write(f"root:*:0:0::0:0:Charlie &:/root:/bin/sh\nsam:{hashed}:1001:1001::0:0:Sam Lee:/home/sam:/bin/sh\n"
                f"mina:{hashed}:1002:1002::0:0:Mina Park:/home/mina:/bin/sh\n")
    with open(os.path.join(d, "group"), "w") as f:
        f.write("wheel:*:0:root,sam\n")
    helper, asked = os.path.join(d, "helper"), os.path.join(d, "asked")
    with open(helper, "w") as f:
        f.write(f"#!/bin/sh\nexport FBX_RECOVERY_DRY={d}\n"
                f'if [ "$1" = run ]; then umask 077; cat > {asked}; exec {os.path.join(base.OUT, "xrecoverd")} run < {asked}; fi\n'
                f'exec {os.path.join(base.OUT, "xrecoverd")} "$1"\n')
    os.chmod(helper, 0o755)
    status = os.path.join(d, "freebsdx-recovery")
    etc = os.path.join(d, "etc")
    os.makedirs(etc, exist_ok=True)
    # Sam's files, and no stick yet.
    media = os.path.join(d, "media")
    os.makedirs(os.path.join(media, "da0s1"), exist_ok=True)
    os.makedirs(os.path.join(d, "system", "home", "sam", "Pictures"), exist_ok=True)
    for name, what in (("letter.txt", "dear"), ("Pictures/sea.jpg", "blue" * 100000)):
        with open(os.path.join(d, "system", "home", "sam", name), "w") as f:
            f.write(what)
    os.chmod(os.path.join(d, "system", "home", "sam", "letter.txt"), 0o600)

    def plug(*there):
        with open(os.path.join(media, "new"), "w") as f:
            f.write("0 DISK nda0 256060514304 512 hd 0 sc 0\n" + "".join(there))
        os.rename(os.path.join(media, "new"), os.path.join(media, "conftxt"))
    plug()
    os.environ.update(FBX_ACCOUNTS_ETC=etc, FBX_RECOVERY_DIR=d, FBX_TEST_STICKS=media)
    try:
        with Session(work, "recovery-app") as s:
            uid = os.getuid()
            with open(os.path.join(etc, "master.passwd"), "w") as f:
                f.write(f"root:*:0:0::0:0:Charlie &:/root:/bin/sh\nlive:*:{uid}:{uid}::0:0:Live:{s.home}:/bin/sh\n")
            os.chmod(os.path.join(etc, "master.passwd"), 0o600)
            with open(os.path.join(etc, "group"), "w") as f:
                f.write(f"wheel:*:0:root,live\nvideo:*:44:\nlive:*:{uid}:\n")
            subprocess.run(["/usr/sbin/pwd_mkdb", "-d", etc, "-p", os.path.join(etc, "master.passwd")], check=True)
            s.start("xsessiond", [os.path.join(base.OUT, "xsessiond")],
                    XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(base.OUT, "freebsdx")),
                    XSESSIOND_ACCOUNTS=d, XSESSIOND_FAKE_VT=os.path.join(d, "vt.log"), XSESSIOND_DEV_PREFIX=d + "/dev/",
                    XSESSIOND_RECOVERY_HELPER=helper, XSESSIOND_RECOVERY_STATUS=status)
            wait_for(lambda: os.path.exists(os.path.join(s.runtime, "no-xsessiond")), 10, "the test root service")

            # Not for any other program.
            for op in (0x01, 0x04):
                send("com.freebsdx.Recovery", op, struct.pack("<I", 2))
            wait_for(lambda: s.read_log("compositor").count("DENIED: com.freebsdx.Recovery") >= 2, 8, "another program refused")
            check(not os.path.exists(status) and not os.path.exists(status + ".list"), "another program got something done")
            # Nor the helper without a password first, whoever starts it.
            r = subprocess.run([helper, "run"], input=b"what=check\n", timeout=20)
            check(r.returncode != 0 and "password comes first" in open(status).read(), "it ran with no password given")
            os.unlink(status)

            open(os.path.join(d, "locked"), "w").write("battery staple")     # the disk is encrypted
            a = MouseDriver(s, "recovery")

            def shows(what, secs=12):
                wait_for(lambda: any(what in t for t in a.texts()), secs, f"{what!r} in {a.texts()[:40]}")

            def unlock(password):
                time.sleep(0.5 * base.TIME_SCALE)
                a.type(password)
                a.key(28, "\r")

            shows("The disk is encrypted")
            unlock("wrong staple")
            shows("That password isn't right")
            check(os.path.exists(os.path.join(d, "locked")), "a wrong password opened the disk")
            unlock("battery staple")
            shows("Administrator")
            shows("Sam Lee")
            check(not any("Mina" in t for t in a.texts()), "someone who isn't an administrator is offered")
            unlock("wrong horse")
            shows("That password isn't right")
            check(not os.path.exists(status + ".open"), "a wrong password opened it")
            unlock("correct horse")
            shows("What would you like to do?")

            def ended(title, want):
                """The page says so, and that is what the helper was asked."""
                shows(title, 30)
                got = open(asked).read()
                check(got == want, f"asked for {got!r}, not {want!r}")

            a.press("Check the disk")
            shows("Checking the disk")
            ended("The disk is fine", "what=check\n")
            # Enter held on Done: that button is Restart on the page that comes, and isn't pressed there.
            for _ in range(8):
                if keyboard_on(a) == "Done":
                    break
                a.tab()
            check(keyboard_on(a) == "Done", f"Tab doesn't come to Done: {keyboard_on(a)}")
            a.key(28, held=1.5)
            shows("What would you like to do?")
            check("Reboot requested" not in s.read_log("compositor"), "Enter, held on Done, restarted the computer")
            a.press("Set a new password")
            shows("Whose password")
            time.sleep(0.5 * base.TIME_SCALE)
            a.type("battery staple")
            a.key(15, "\t")
            a.type("battery staple")
            a.press("Set password")
            shows("The password is set", 20)
            got = open(asked).read()
            check(re.fullmatch(r"what=password\nlogin=sam\npassword_hash=\$6\$[^\n]{60,}\n", got), f"asked for {got!r}")
            a.press("Done")

            # Sam's files to a stick that's put in now.
            a.press("Copy files to a USB stick")
            shows("Put in a USB stick")
            shows("the copies won't be")
            plug("0 DISK da0 15518924800 512 hd 255 sc 63\n1 PART da0s1 15517876224 512 i 1 o 1048576 ty fat32lba xs MBR xt 12\n"
                 "2 LABEL msdosfs/HOLIDAY 15517876224 512 i 0 o 0\n")
            shows("HOLIDAY")
            time.sleep(0.6 * base.TIME_SCALE)
            a.press("Copy")
            ended("The files are copied", "what=copy\nlogin=sam\nto=da0s1\n")
            shows("You can take the stick out now.")
            made = [n for n in os.listdir(os.path.join(media, "da0s1")) if n.startswith("Files of sam ")]
            check(len(made) == 1, f"on the stick: {made}")
            made = os.path.join(media, "da0s1", made[0])
            check(open(os.path.join(made, "letter.txt")).read() == "dear" and
                  os.path.getsize(os.path.join(made, "Pictures", "sea.jpg")) == 400000, "the copies aren't what was there")
            a.press("Done")
            a.press("Reinstall FreeBSD-X")
            shows("Programs you added")
            wait_for(lambda: a.press("Reinstall") or any("Reinstalling" in t for t in a.texts()), 10, "it started")
            shows("Copying FreeBSD-X")
            a.press("Stop")
            ended("Stopped", "what=reinstall\n")
            log = open(status + ".log").read()
            check("activate default" in log and "destroy" in log and "activate reinstalled" not in log, "what was half put in stayed")
            a.press("Done")
            a.press("Go back to an earlier version")
            shows("before-try")
            a.press("The version of 2026-12-24 22:10")
            a.press("Go back")
            ended("Ready to go back", "what=goback\nenv=freebsdx-1.0.0.202612242210\n")
            for name in os.listdir(d):
                p = os.path.join(d, name)
                if os.path.isfile(p) and name not in ("helper",):
                    said = open(p, errors="replace").read()
                    check("correct horse" not in said and "battery staple" not in said, f"a password is in {name}")
                    check(name in ("asked", "master.passwd") or "$6$" not in said, f"a password's hash is in {name}")
            for name in ("compositor", "xsessiond", "recovery"):
                said = s.read_log(name)
                check("$6$" not in said and "correct horse" not in said and "battery staple" not in said, f"a password is in {name}'s log")

            # The system as it was installed (another run: the page above goes on to restart).
            a.close()
            a = MouseDriver(s, "recovery")
            shows("Administrator")
            unlock("correct horse")
            shows("What would you like to do?")
            a.press("Reset this computer")
            shows("Everyone's files, accounts and networks stay")
            a.press("Remove everything…")
            shows("The next start asks who will use the computer")
            def remove():                                        # (the button: the title says the same)
                x, y = [(x, y) for x, y, t in a.screen() if t.strip() == "Remove everything"][-1]
                a.ptr.click(a.ox + x + 5, a.oy + y + 6)
                time.sleep(0.5 * base.TIME_SCALE)

            remove()                                             # (not before the box is ticked)
            check("what=erase" not in open(asked).read(), "it erased with nobody sure")
            a.press("Back")
            a.press("Reset")
            ended("This computer is reset", "what=reset\n")
            log = open(status + ".log").read()
            check("zfs clone" in log and "zroot/ROOT/default@as-installed" in log and "activate reset." in log, "the reset isn't what was run")
            # The computer's name goes along; the system's files don't (only aside, to look something up).
            check("hostname=desk.home" in log, "the computer's name isn't kept")
            check("kld_list" not in log, "a line of the old rc.conf went into the new system")
            check(all(l.rstrip().endswith("/var/backups/before-reset/") for l in log.splitlines()
                      if "/bin/cp" in l and "/etc/rc.conf" in l), "the old rc.conf was copied over the new one")

            # Everything removed: Recovery opened again (after a reset there's only the restart).
            s.procs[-1].terminate()
            s.procs.pop().wait(10)
            a = MouseDriver(s, "recovery")
            wait_for(lambda: any(w in t for t in a.texts() for w in ("Administrator", "What would you like to do?")), 15, "Recovery again")
            if any("Administrator" in t for t in a.texts()):
                unlock("correct horse")
            shows("What would you like to do?")
            a.press("Reset this computer")
            a.press("Remove everything…")
            shows("The next start asks who will use the computer")
            a.screen()
            dump = s.read_log("recovery").rsplit("[ui-dump] begin", 1)[1]
            x, y, w, h = map(int, re.search(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in Checkbox", dump).groups())
            a.ptr.click(a.ox + x + w // 2, a.oy + y + h // 2)
            time.sleep(0.5 * base.TIME_SCALE)
            remove()
            ended("Everything is removed", "what=erase\n")
            log = open(status + ".log").read()
            check("new-computer" in log and 0 < log.find("replay_disable=1") < log.find("zpool initialize"), f"the erasing isn't what was run: {log[-1500:]}")
            check(0 < log.find("zpool initialize zroot") < log.find("zpool export zroot", log.find("zpool initialize zroot")) < log.find(": 4 places, ") < log.find("zpool scrub -w"),
                  f"what the overwriting passes by isn't written over: {log[-1500:]}")
    finally:
        for k in ("FBX_ACCOUNTS_ETC", "FBX_RECOVERY_DIR", "FBX_TEST_STICKS"):
            os.environ.pop(k, None)
