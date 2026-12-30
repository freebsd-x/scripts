"""Keyboard, pointer, touch, input methods and dragging."""

from . import base
from .base import *  # the plumbing, and the modules it imports


def s_scroll_keys(work):
    """A long page scrolls from the keyboard: End to its bottom, Home to its
    top, Page Down by a window's height (less a little kept in sight)."""
    with Session(work, "scroll-keys") as s:
        st = AppDriver(s, "settings_app", "--open", "keyboard")
        time.sleep(1 * base.TIME_SCALE)
        def at(label):
            ys = [y for _, y, t in st.screen() if t == label]
            return ys[0] if ys else None
        def window_h():
            m = re.findall(r"\[ui-dump\] window (\d+)x(\d+)", s.read_log("settings_app"))
            return int(m[-1][1]) if m else 0
        top = at("Keyboard Layout")
        h = window_h()
        check(top is not None and 0 <= top < h, f"Settings didn't start at its top: Keyboard Layout at {top}, window {h}")
        rows = [r for r in st.screen() if r[0] > 280]         # (not the pages at the left)
        last_label = max(rows, key=lambda r: r[1])[2]   # the page's last text
        last = max(y for _, y, _ in rows)
        check(last > h, f"the page isn't longer than the window: its end at {last}, window {h}")
        st.key(107)                                   # End
        time.sleep(0.3)
        last_now, top_now = at(last_label), at("Keyboard Layout")
        check(last_now is not None and 0 <= last_now < h, f"End didn't reach the bottom: {last_label!r} at {last_now}")
        check(top_now is not None and top_now < 0, f"End left the top in sight: Keyboard Layout at {top_now}")
        st.key(102)                                   # Home
        time.sleep(0.3)
        check(at("Keyboard Layout") == top, f"Home didn't go back to the top: {at('Keyboard Layout')} vs {top}")
        st.key(109)                                   # Page Down
        time.sleep(0.3)
        moved = top - (at("Keyboard Layout") or top)
        check(h - 170 <= moved <= h - 40, f"Page Down moved {moved}, a window is {h}")      # (the heading stays)
        st.key(104)                                   # Page Up
        time.sleep(0.3)
        check(at("Keyboard Layout") == top, f"Page Up didn't come back: {at('Keyboard Layout')} vs {top}")
        st.close()


def s_touch(work):
    """One finger on a touchscreen: a slow drag scrolls the page with the
    finger, a flick glides on past where the finger stopped, and a tap clicks
    the button under it (Settings' Sleep)."""
    TOUCH_DOWN, TOUCH_MOVE, TOUCH_UP = 16, 17, 18
    with Session(work, "touch") as s:
        st = AppDriver(s, "settings_app", "--open", "keyboard")
        time.sleep(1 * base.TIME_SCALE)
        c = connect()
        def touch(typ, x, y):
            c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, typ, x, y, 0, 0)))
        def swipe(x, y, dy, steps, gap, hold):
            touch(TOUCH_DOWN, x, y)
            time.sleep(gap)
            for i in range(1, steps + 1):
                touch(TOUCH_MOVE, x, y + dy * i // steps)
                time.sleep(gap)
            time.sleep(hold)
            touch(TOUCH_UP, 0, 0)
            time.sleep(1.0)                          # (a glide runs down)
        def at(label):
            ys = [y for _, y, t in st.screen() if t == label]
            return ys[0] if ys else None
        # Where the window is on the screen: the pointer put at the middle of
        # the screen, where Settings is, against where the app saw it.
        ptr = Pointer()
        ptr.to(960, 540)
        time.sleep(0.5)
        st.screen()
        m = re.findall(r"\[ui-dump\] pointer (\d+),(\d+)", s.read_log("settings_app"))
        check(m, "the app didn't say where the pointer was")
        ox, oy = 960 - int(m[-1][0]), 540 - int(m[-1][1])
        top = at("Keyboard Layout")
        check(top is not None, "Settings' first section isn't on screen")
        swipe(960, 700, -300, 15, 0.03, 0.4)         # slowly, then held still: no glide
        moved = top - (at("Keyboard Layout") or top)
        check(abs(moved - 300) <= 30, f"a 300 px drag scrolled {moved}")
        st.key(102)                                   # Home
        time.sleep(0.3)
        swipe(960, 700, -150, 5, 0.02, 0.0)          # a flick
        flung = top - (at("Keyboard Layout") or top)
        check(flung > 150 + 60, f"a flick of 150 px only went {flung}: no glide")
        # A tap: Settings' Sleep button, the one beside Restart ("When Lid Closes"
        # has a Sleep too), dragged into view.
        def sleep_button():
            scr = st.screen()
            rows = [y for _, y, t in scr if t == "Restart"]
            return [(x, y) for x, y, t in scr if t == "Sleep" and y in rows and 150 < y < 700]
        st.close()
        st = AppDriver(s, "settings_app", "--open", "power")
        time.sleep(1 * base.TIME_SCALE)
        hits = sleep_button()
        for _ in range(20):
            if hits:
                break
            swipe(960, 700, -300, 8, 0.02, 0.4)
            hits = sleep_button()
        check(hits, "Settings' Sleep button can't be scrolled into view")
        if hits:
            x, y = hits[0]
            asked = "[Sleep] suspend (headless: not done)"
            touch(TOUCH_DOWN, ox + x + 10, oy + y + 8)
            time.sleep(0.1)
            touch(TOUCH_UP, 0, 0)
            wait_for(lambda: asked in s.read_log("compositor"), 10, "the tapped Sleep to be asked for")
        ptr.close()
        c.close()
        st.close()


def s_key_repeat(work):
    """A key held down types again and again (libinput only reports press and
    release: the compositor repeats it), and stops when let go. A tap
    is one letter, also when the compositor is stuck for a moment."""
    with Session(work, "key-repeat") as s:
        ed = AppDriver(s, "texteditor")
        def held_x(rows):
            runs = [t for _, y, t in rows if y > 40 and t and set(t) == {"x"}]
            return len(runs[0]) if runs else 0
        ed.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 45, 1, 0, ord("x"))))
        # 0.5 s before it repeats, then ~30 a second; fewer on a busy machine, where it isn't
        # repeated until it's sure that the key is still down.
        began = time.time()
        time.sleep(1.0)
        while held_x(ed.screen()) < 8 and time.time() - began < 6 * base.TIME_SCALE:
            time.sleep(0.1)
        ed.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 45, 0, 0, ord("x"))))
        held = time.time() - began
        time.sleep(0.5)
        n = held_x(ed.screen())
        check(8 <= n <= 30 * held, f"holding x for {held:.1f} s typed {n} of them")
        time.sleep(0.7)
        check(held_x(ed.screen()) == n, f"it went on after the key was let go: {n} then {held_x(ed.screen())}")
        # A tap whose release comes while the compositor's stuck: one letter, not two.
        for _ in range(3):
            before = held_x(ed.screen())
            ed.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 45, 1, 0, ord("x"))))
            time.sleep(0.07)
            os.kill(s.procs[0].pid, signal.SIGSTOP)
            try:
                ed.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 45, 0, 0, ord("x"))))
                time.sleep(0.7)
            finally:
                os.kill(s.procs[0].pid, signal.SIGCONT)
            time.sleep(0.4)
            now = held_x(ed.screen())
            check(now == before + 1, f"a tap during a pause typed {now - before} letters")
        ed.close()


def s_busy_window(work):
    """Text Editor is too busy to read for a while (stopped), and the mouse moves over it till
    its queue is full: what's typed then, and the size its window gets, it still hears."""
    with Session(work, "busy-window") as s:
        ed = MouseDriver(s, "texteditor")
        ed.type("a")
        wait_for(lambda: "a" in ed.texts(), 5, "the first letter")
        small = ed.size()
        x, y = ed.ox + small[0] // 2, ed.oy + small[1] // 2
        ed.ptr.to(x, y)
        send = lambda *m: ed.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, *m)))
        os.kill(ed.p.pid, signal.SIGSTOP)
        try:
            # (The kernel holds 2048 of them; the desktop takes at most 256 at a time from a test.)
            for i in range(3000):
                send(INPUT_MOUSE_MOVE, 1 if i % 2 else -1, 0, 0, 0)
                if i % 50 == 49:
                    time.sleep(0.025 * base.TIME_SCALE)
            send(15, 0, 0, 8, 0)                                     # (SnapWindow: maximized, by its keys)
            time.sleep(0.5 * base.TIME_SCALE)
            for ch in "bcdefgh":
                for state in (1, 0):
                    send(2, 30, state, 0, ord(ch))
                    time.sleep(0.02 * base.TIME_SCALE)
            time.sleep(0.5 * base.TIME_SCALE)
        finally:
            os.kill(ed.p.pid, signal.SIGCONT)
        until(lambda: "abcdefgh" in ed.texts(), 10)
        check("abcdefgh" in ed.texts(), f"typed while it was busy: {[t for t in ed.texts() if t.startswith('a')]}")
        until(lambda: ed.screen() and ed.size()[0] > small[0], 5)
        check(ed.size()[0] > small[0], f"its window was maximized, and it still draws at {ed.size()}")
        ed.close()


def s_drop_file(work):
    """A click in Files opens the file; dragged onto Text Editor it opens there at once,
    without the picker, and can be saved."""
    with Session(work, "drop-file") as s:
        note = os.path.join(s.home, "note.txt")
        with open(note, "w") as f:
            f.write("dropped words\n")
        files = MouseDriver(s, "files")
        files.press("note.txt")
        time.sleep(1.0 * base.TIME_SCALE)
        check(not any(t.startswith("Opening with") for t in files.texts()), "one click opened the file")
        files.open("note.txt")
        wait_for(lambda: any(t.startswith("Opening with") or "No app can open" in t for t in files.texts()), 5,
                 "a double click to open the file")
        files.move_by(-500)
        ed = MouseDriver(s, "texteditor")
        ed.move_by(500)
        x, y = files.where("note.txt")
        tx, ty = ed.ox + 250, ed.oy + 250
        steps = 20
        ed.ptr.drag(x, y, (tx - x) // steps * steps, (ty - y) // steps * steps, steps=steps)
        wait_for(lambda: "dropped words" in ed.texts(), 5, "the dropped file in the editor")
        check("FileChooser" not in s.read_log("compositor").split("[DnD] Drop")[-1], "the picker was asked for")
        ed.ptr.click(ed.ox + 250, ed.oy + 250)
        ed.type("x")
        ed.key(31, ctrl=True)                           # Ctrl+S
        wait_for(lambda: "x" in open(note).read(), 5, "the change saved to the file")
        files.close()
        ed.close()


def s_buttons_held(work):
    """A right click in the middle of a drag doesn't end it: the file still lands. And the
    screen locked while a window's edge is held lets go of it: the pointer moving over the
    lock screen went on sizing it."""
    with Session(work, "buttons-held") as s:
        with open(os.path.join(s.home, "note.txt"), "w") as f:
            f.write("dropped words\n")
        files = MouseDriver(s, "files")
        files.move_by(-500)
        ed = MouseDriver(s, "texteditor")
        ed.move_by(500)
        x, y = files.where("note.txt")
        tx, ty = ed.ox + 250, ed.oy + 250
        p, steps = ed.ptr, 20
        p.to(x, y)
        p._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
        for i in range(steps):
            p._inject(INPUT_MOUSE_MOVE, (tx - x) // steps, (ty - y) // steps)
            if i == 12:
                for down in (1, 0):
                    p._inject(INPUT_MOUSE_BUTTON, 273, down)       # the right one
        p._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
        wait_for(lambda: "dropped words" in ed.texts(), 5, "the file dropped, a right click on the way")
        files.close()

        width = lambda: ed.screen() and ed.size()[0]
        before = width()
        p.to(ed.ox, ed.oy + 300)                                   # its left edge
        p._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
        for _ in range(5):
            p._inject(INPUT_MOUSE_MOVE, -20, 0)
        wait_for(lambda: width() > before + 50, 5, "the window sized by its edge")
        for down in (1, 0):                                        # Super+L
            p.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 38, down, 8, 0)))
        wait_for(lambda: "Screen locked" in s.read_log("compositor"), 10, "the screen to lock")
        time.sleep(0.5 * base.TIME_SCALE)
        locked = width()
        for _ in range(5):
            p._inject(INPUT_MOUSE_MOVE, -20, 0)
        time.sleep(1.0 * base.TIME_SCALE)
        check(abs(width() - locked) <= 2, f"over the lock screen it went on being sized: {locked}, then {width()}")
        ed.close()


def locked_pdf(path, password):
    """A page of nothing that opens with `password` (the standard handler, 40-bit RC4)."""
    import hashlib
    def rc4(key, data):
        box, j, out = list(range(256)), 0, bytearray()
        for i in range(256):
            j = (j + box[i] + key[i % len(key)]) % 256
            box[i], box[j] = box[j], box[i]
        i = j = 0
        for c in data:
            i = (i + 1) % 256
            j = (j + box[i]) % 256
            box[i], box[j] = box[j], box[i]
            out.append(c ^ box[(box[i] + box[j]) % 256])
        return bytes(out)
    pad = bytes.fromhex("28BF4E5E4E758A4164004E56FFFA01082E2E00B6D0683E802F0CA9FE6453697A")
    user, ident = (password.encode() + pad)[:32], b"0123456789abcdef"
    owner = rc4(hashlib.md5(user).digest()[:5], user)
    key = hashlib.md5(user + owner + struct.pack("<i", -4) + ident).digest()[:5]
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
               b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 300]>>",
               b"<</Filter/Standard/V 1/R 2/P -4/O<" + owner.hex().encode() + b">/U<" + rc4(key, pad).hex().encode() + b">>>"]
    out, at = b"%PDF-1.4\n", []
    for n, o in enumerate(objects, 1):
        at.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, o)
    xref = len(out)
    out += b"xref\n0 5\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % a for a in at)
    out += b"trailer\n<</Size 5/Root 1 0 R/Encrypt 4 0 R/ID[<%s><%s>]>>\nstartxref\n%d\n%%%%EOF\n" % (ident.hex().encode(), ident.hex().encode(), xref)
    with open(path, "wb") as f:
        f.write(out)


def s_pdf_locked(work):
    """PDF Viewer asks for a locked document's password; another dropped on it meanwhile is
    asked about instead, once, and opens with its own."""
    with Session(work, "pdf-locked") as s:
        for name, password in (("first.pdf", "one"), ("second.pdf", "two")):
            locked_pdf(os.path.join(s.home, name), password)
        files = MouseDriver(s, "files")
        files.move_by(-500)
        pdf = MouseDriver(s, "pdfviewer", "--open", os.path.join(s.home, "first.pdf"))
        pdf.move_by(500)
        wait_for(lambda: "first.pdf is locked" in pdf.texts(), 8, f"the question: {pdf.texts()[:30]}")
        x, y = files.where("second.pdf")
        tx, ty = pdf.ox + 250, pdf.oy + 250
        files.ptr.drag(x, y, (tx - x) // 20 * 20, (ty - y) // 20 * 20, steps=20)
        wait_for(lambda: "second.pdf is locked" in pdf.texts(), 8, f"the other's question: {pdf.texts()[-20:]}")
        check("first.pdf is locked" not in pdf.texts(), "the first question is still there")
        # (The window dropped on has the keyboard now: no click.)
        pdf.type("two")
        pdf.enter()
        wait_for(lambda: "1 / 1" in pdf.texts(), 8, f"it to open: {pdf.texts()[:30]}")
        check(not any("is locked" in t for t in pdf.texts()), f"a question is left: {pdf.texts()[-12:]}")
        pdf.close()
        files.close()


def s_text_keys(work):
    """In a text: Ctrl+Backspace and the like take a word, Page Down goes on by a page, an emoji
    of several parts goes whole. A password can't be copied out of its field."""
    with Session(work, "text-keys") as s:
        s.shell()
        path = os.path.join(s.home, "keys.txt")
        rest = "".join(f"\n{n}" for n in range(200))
        with open(path, "w") as f:
            f.write("one two three family\U0001F468\u200D\U0001F469\u200D\U0001F467" + rest)
        ed = MouseDriver(s, "texteditor", "--open", path)
        time.sleep(1.0 * base.TIME_SCALE)
        def lines():
            ed.key(31, ctrl=True)                                  # Ctrl+S
            time.sleep(0.5 * base.TIME_SCALE)
            return open(path).read().split("\n")
        ed.key(102, ctrl=True)                                     # Ctrl+Home, End, Backspace: the emoji
        ed.key(107)
        ed.key(14)
        wait_for(lambda: lines()[0] == "one two three family", 6, f"the emoji gone whole: {lines()[0]!r}")
        ed.key(14, ctrl=True)                                      # Ctrl+Backspace
        wait_for(lambda: lines()[0] == "one two three ", 6, f"a word gone: {lines()[0]!r}")
        ed.key(105, ctrl=True)                                     # Ctrl+Left, Ctrl+Delete
        ed.key(111, ctrl=True)
        wait_for(lambda: lines()[0] == "one two ", 6, f"the word after gone: {lines()[0]!r}")
        ed.key(102, ctrl=True)
        ed.key(109)                                                # Page Down: some lines on, not all
        ed.type("x")
        wait_for(lambda: any("x" in l for l in lines()), 6, "a letter typed a page on")
        at = next(n for n, l in enumerate(lines()) if "x" in l)
        check(8 < at < 100, f"Page Down went {at} lines")
        # What's copied stays what it was when a password is "copied" after it.
        ed.key(102, ctrl=True)
        ed.key(106, shift=True, ctrl=True)
        ed.key(46, ctrl=True)
        locked_pdf(os.path.join(s.home, "locked.pdf"), "secret")
        pdf = MouseDriver(s, "pdfviewer", "--open", os.path.join(s.home, "locked.pdf"))
        wait_for(lambda: "locked.pdf is locked" in pdf.texts(), 8, f"the question: {pdf.texts()[:30]}")
        pdf.type("hidden")
        for code in (30, 46, 45): pdf.key(code, ctrl=True)         # all, copied, cut
        time.sleep(0.5 * base.TIME_SCALE)
        pdf.close()
        time.sleep(0.5 * base.TIME_SCALE)
        ed.key(107, ctrl=True)
        ed.key(47, ctrl=True)
        wait_for(lambda: lines()[-1] == "199one ", 6, f"what was copied before the password: {lines()[-1]!r}")
        ed.close()


def s_windows_lines(work):
    """A file with Windows' line ends, in Text Editor and in Code: a line added gets one too, and
    the others keep theirs."""
    home = os.path.join(work, "windows-lines", "home")
    project = os.path.join(home, "Win")
    os.makedirs(project, exist_ok=True)
    os.makedirs(os.path.join(home, ".config", "freebsd-x"), exist_ok=True)
    with open(os.path.join(home, ".config", "freebsd-x", "media-folders"), "w") as f: f.write(f"code\t{project}\n")
    note, code = os.path.join(home, "note.txt"), os.path.join(project, "a.c")
    for path, text in ((note, b"one\r\ntwo\r\n"), (code, b"int a;\r\nint b;\r\n")):
        with open(path, "wb") as f: f.write(text)
    on_disk = lambda path: open(path, "rb").read()
    with Session(work, "windows-lines") as s:
        s.shell()
        ed = MouseDriver(s, "texteditor", "--open", note)
        time.sleep(1.0 * base.TIME_SCALE)
        ed.key(102, ctrl=True)
        ed.key(107)
        ed.type("x")
        ed.enter()
        ed.type("new")
        ed.key(31, ctrl=True)
        wait_for(lambda: on_disk(note) == b"onex\r\nnew\r\ntwo\r\n", 6, f"the note: {on_disk(note)!r}")
        ed.close()
        d = MouseDriver(s, "code")
        wait_for(lambda: any(t.strip() == "a.c" for t in d.texts()), 8, f"the folder's files: {d.texts()[:30]}")
        d.press("a.c")
        wait_for(lambda: any("int b;" in t for t in d.texts()), 8, f"the file: {d.texts()[:40]}")
        time.sleep(0.5 * base.TIME_SCALE)
        d.key(102, ctrl=True)
        d.key(107)
        d.enter()
        d.type("c")
        d.key(108, alt=True)                                       # Alt+Down: the line moved past the last
        d.key(31, ctrl=True)
        wait_for(lambda: on_disk(code) == b"int a;\r\nint b;\r\nc\r\n", 6, f"the code: {on_disk(code)!r}")


def s_find_case(work):
    """Finding whatever the case, in letters that aren't English too: in Text Editor, with the
    right place replaced, and in Contacts, a Mac's Korean letters as well."""
    home = os.path.join(work, "find-case", "home")
    os.makedirs(home, exist_ok=True)
    text = "CAF\u00c9 one\ncaf\u00e9 two\n"
    path = os.path.join(home, "menu.txt")
    with open(path, "w") as f: f.write(text)
    with open(os.path.join(home, ".freebsdx-contacts"), "w") as f:
        f.write("1|\u00c9lodie|Example|e@example.org|555 0100|Example|\n2|\u1112\u1161\u11ab|Sample|h@example.org|555 0101|Sample|\n")
    with Session(work, "find-case") as s:
        s.shell()
        ed = MouseDriver(s, "texteditor", "--open", path)
        time.sleep(1.0 * base.TIME_SCALE)
        ed.key(35, ctrl=True)                                      # Ctrl+H: find and replace
        time.sleep(0.5 * base.TIME_SCALE)
        ed.type("caf\u00e9")
        wait_for(lambda: "2 found" in ed.texts(), 6, f"both found: {ed.texts()[-14:]}")
        ed.press("Aa")
        wait_for(lambda: "1 found" in ed.texts(), 6, f"one, with the case: {ed.texts()[-14:]}")
        ed.press("Aa")
        ed.press("Replace with")
        ed.type("tea")
        ed.press("All")
        ed.key(31, ctrl=True)
        wait_for(lambda: open(path).read() == "tea one\ntea two\n", 6, f"both replaced, and nothing beside them: {open(path).read()!r}")
        ed.close()
        c = MouseDriver(s, "contacts")
        has = lambda part: any(part in t for t in c.texts())
        wait_for(lambda: has("lodie") and has("Sample"), 8, f"both people: {c.texts()[:30]}")
        c.press(lambda t: t.startswith("Search"))
        c.type("\u00e9lo")
        wait_for(lambda: has("lodie") and not has("Sample"), 6, f"the one looked for: {c.texts()[:30]}")
        c.key(30, ctrl=True)
        c.type("\ud55c")
        wait_for(lambda: has("Sample") and not has("lodie"), 6, f"the other, by a whole syllable: {c.texts()[:30]}")


def s_hanja(work):
    """Korean typed in Text Editor turns into Hanja: F9 opens the list, and
    nothing else (rows 6 and 7 once opened the search and the notifications),
    a number picks one. Typed without a click: the text has the keyboard from
    the start, so it has the input method too."""
    with Session(work, "hanja") as s:
        s.shell()
        ed = AppDriver(s, "texteditor")
        regions = lambda: re.findall(r"\[Shell\] Input region:(.*)", s.read_log("compositor"))
        ed.key(122)                                    # the Hangul key
        for code, ch in ((34, "g"), (37, "k"), (31, "s"), (19, "r"), (49, "n"), (19, "r")):
            ed.key(code, ch)
        time.sleep(0.5)
        ed.key(67)                                     # F9
        # (The taskbar's band, 1920x56@0,1024, is always there.)
        opened = lambda: [r for r in (regions() or [""])[-1].split() if not r.endswith("@0,1024")]
        wait_for(opened, 10, "the list of Hanja")
        time.sleep(1.0)
        check(len(opened()) == 1, f"more than the list is open: {regions()[-1]}")
        ed.key(2)                                      # 1
        wait_for(lambda: any(re.fullmatch("[\u4e00-\u9fff]{2}", t) for t in ed.texts()), 10, "the Hanja in the text")
        wait_for(lambda: all(r.endswith("@0,1024") for r in regions()[-1].replace("(none)", "").split()), 10, "the list to go away")
        ed.close()


def s_ctrl_space(work):
    """Ctrl+Space switches the text being typed between English and Korean, as the Hangul
    key does: a, then 한 (g k s), then b again, in Text Editor. And 있, with Shift."""
    with Session(work, "ctrl-space") as s:
        s.shell()
        ed = AppDriver(s, "texteditor")
        ed.key(30, "a")
        ed.key(57, " ", ctrl=True)                      # to Korean
        for code, ch in ((34, "g"), (37, "k"), (31, "s")):
            ed.key(code, ch)
        ed.key(57, " ", ctrl=True)                      # back: 한 is finished first
        ed.key(48, "b")
        wait_for(lambda: any("a\ud55cb" in t for t in ed.texts()), 10, "a한b in the text")
        check(s.read_log("compositor").count("[ime] Toggled") == 2, "Ctrl+Space didn't toggle twice")
        # Shift's own press, as a keyboard sends it, doesn't end the syllable: 있, not 이ㅆ.
        ed.key(57, " ", ctrl=True)
        ed.key(32, "d")
        ed.key(38, "l")
        ed.key(42, shift=True)
        ed.key(20, "T", shift=True)
        ed.key(57, " ", ctrl=True)
        wait_for(lambda: any("b있" in t for t in ed.texts()), 10, f"있 typed with Shift: {ed.texts()[:12]}")
        ed.close()


def s_screen_reader(work):
    """With the screen reader on, Tab moves focus through Settings and each
    control is spoken by name; Enter activates it (and Settings may save it)."""
    log = os.path.join(work, "screen-reader.spoken")
    # The speech log goes in the compositor's environment, so start it here
    # rather than with Session.__enter__.
    sess = Session(work, "screen-reader", config="a11y.screen_reader=1\n")
    sess.start("compositor", [os.path.join(base.OUT, "freebsdx"), "--headless"], FBX_READER_LOG=log)
    try:
        wait_for(lambda: os.path.exists(SOCK), 15, "the compositor socket")
        time.sleep(1.0)
        sess.start("settings", [os.path.join(base.OUT, "settings_app"), "--open", "appearance"])
        spoken = lambda: open(log).read().splitlines() if os.path.exists(log) else []
        wait_for(lambda: "Settings, window" in spoken(), 15, "the window announcement")
        time.sleep(0.5 * base.TIME_SCALE)   # the announcement can precede the first full layout
        keys = Keys()
        for _ in range(12):       # Tab → … → Dark Mode (the search and the pages come first)
            keys.press(15)
            time.sleep(0.2 * base.TIME_SCALE)
            if spoken() and spoken()[-1].startswith("Dark Mode, switch"):
                break
        check(spoken()[-1].startswith("Dark Mode, switch"), f"Tab doesn't reach Dark Mode: {spoken()[-8:]}")
        keys.press(28)            # Enter → toggles it
        keys.press(15, shift=True)
        keys.press(15)            # back onto Dark Mode: its new state is spoken
        keys.close()
        time.sleep(0.5)
        said = spoken()
        check("Dark Mode, switch, on" in said, f"the switch wasn't spoken by name: {said}")
        check("Dark Mode, switch, off" in said, f"Enter didn't toggle it (or it wasn't re-read): {said}")
        check(not any(set(l.strip()) <= set("▾▸✕ ") for l in said), f"a symbol was spoken as a name: {said}")
        theme = data_of(sess.home, "desktop", "theme")
        check(os.path.exists(theme) and open(theme).read().startswith("0"),
              "Settings couldn't save the theme (a sandbox gate refused it)")
    finally:
        sess.__exit__(None, None, None)


def s_shell_keyboard(work):
    """Super+Space search works from the keyboard over a focused app: typing
    goes into the search (not the app), the arrows and Enter open a result, Esc
    closes it."""
    def procs(name):
        return len(session_pids(name, exact=True))

    def pause(t):
        time.sleep(t * base.TIME_SCALE)

    def ev(c, t, a=0, b=0, ch=0):
        c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, t, a, b, 0, ch)))
        pause(0.12)

    def key(c, code, ch=""):
        ev(c, 2, code, 1, ord(ch) if ch else 0)
        ev(c, 2, code, 0)
        pause(0.25)

    with Session(work, "shell-keyboard", strict=True) as s:
        s.shell()
        s.start("calculator", [os.path.join(base.OUT, "calculator")])
        wait_for(lambda: procs("calculator") == 1, 10, "the calculator to start")
        pause(2)
        c = connect()
        ev(c, 6)                                    # Super+Space (SearchToggle)
        pause(1.0)
        for code, ch in ((46, "c"), (30, "a"), (38, "l"), (46, "c")):
            key(c, code, ch)
        pause(1.5)
        key(c, 108)                                 # Down, and back up to the best match
        key(c, 103)
        key(c, 28)                                  # Enter → open it
        wait_for(lambda: procs("calculator") == 2, 10, "the search result to open")
        check("calc" not in s.read_log("calculator"), "the typing went to the app")
        ev(c, 6)
        pause(1.0)
        key(c, 1)                                   # Esc closes search
        pause(1.0)
        c.close()
        regions = re.findall(r"\[Shell\] Input region:.*", s.read_log("compositor"))
        # (Only the taskbar's band, which is always there.)
        check(regions and (regions[-1].endswith("(none)") or regions[-1].split(":", 1)[1].split() == ["1920x56@0,1024"]),
              f"Esc didn't close search ({regions[-1:]})")

        # Super on its own: the launcher, and away again; in place of search if that's open.
        # (Start is 640x680 at the bottom left; only the taskbar's band is left when it's away.)
        # (Its place, once it has come up into it: it used to stay 14 lower, where that begins.)
        LAUNCHER = 48
        START = "640x680@14,324"
        def region():
            return re.findall(r"\[Shell\] Input region:.*", s.read_log("compositor"))[-1]
        def bare():
            r = region().split(":", 1)[1].split()
            return r in (["(none)"], ["1920x56@0,1024"])
        c = connect()
        for how, close in (("Super", lambda: ev(c, LAUNCHER)), ("Esc", lambda: key(c, 1))):
            ev(c, LAUNCHER)
            wait_for(lambda: region().count(START) == 1, 5, "the launcher to open")
            close()
            wait_for(bare, 5, f"{how} to close the launcher")
        ev(c, 6)
        wait_for(lambda: not bare(), 5, "search to open")
        ev(c, LAUNCHER)
        wait_for(lambda: START in region() and "660x560" not in region(), 5, "the launcher in place of search")
        c.close()


def s_dnd_stays(work):
    """Do Not Disturb in Quick Settings stays on past a minute (the shell's old schedule
    turned it off when there was none)."""
    with Session(work, "dnd-stays") as s:
        d = MouseDriver(s, "xshell")

        def tile():
            d.screen()
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
            for x, y, w, h, label in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|[^|\n]*\|(Do Not Disturb[^\n]*)", block):
                return int(x) + int(w) // 2, int(y) + int(h) // 2, label
            raise Failed("there's no Do Not Disturb tile")

        quick_tiles(s, d)
        time.sleep(0.5 * base.TIME_SCALE)
        x, y, before = tile()
        d.ptr.click(d.ox + x, d.oy + y)
        time.sleep(1.0 * base.TIME_SCALE)
        on = tile()[2]
        check(on != before, f"pressing it changed nothing ({before})")
        time.sleep(65)
        check(tile()[2] == on, "it went off by itself within a minute")
        d.close()


def s_drag_ends(work):
    """Esc ends a drag. And one an app begins once the button is up already (it was slow to
    notice) isn't left on the pointer, to be dropped where the next click is."""
    def shape():
        r = call("com.freebsdx.Headless", 0x05)
        check(r is not None, "no answer to GetCursorShape")
        return struct.unpack("<I", r[44:48])[0]
    DRAGGED = (12, 13, 14)                                   # copy, move, not here
    with Session(work, "drag-ends") as s:
        s.shell()
        begin = lambda: send("com.freebsdx.DnD", 0x01, struct.pack("<I4x64s184s", 0, b"text/uri-list", b"/tmp/nothing"))
        p = Pointer()
        try:
            p.to(900, 400)
            p._inject(INPUT_MOUSE_BUTTON, 272, 1)
            begin()
            time.sleep(0.3 * base.TIME_SCALE)
            p._inject(INPUT_MOUSE_MOVE, 40, 0)
            wait_for(lambda: shape() in DRAGGED, 10, "something to be dragged")
            key = lambda state: p.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 1, state, 0, 27)))
            key(1); key(0)
            wait_for(lambda: shape() not in DRAGGED, 10, "Esc to end the drag")
            p._inject(INPUT_MOUSE_MOVE, 40, 0)
            time.sleep(0.3 * base.TIME_SCALE)
            check(shape() not in DRAGGED, "it's dragged on after Esc")
            p._inject(INPUT_MOUSE_BUTTON, 272, 0)

            begin()                                          # no button is down
            time.sleep(0.3 * base.TIME_SCALE)
            p._inject(INPUT_MOUSE_MOVE, 40, 0)
            time.sleep(0.3 * base.TIME_SCALE)
            check(shape() not in DRAGGED, "a drag that began after the button was let go stays on the pointer")
        finally:
            p.close()


def s_dnd_one(work):
    """Do Not Disturb is one thing: turned on in Quick Settings it's on in Settings too, and
    off there it's off here. Each had its own, and the one here was forgotten at a restart."""
    with Session(work, "dnd-one") as s:
        d = MouseDriver(s, "xshell")

        def tile():
            d.screen()
            block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
            for x, y, w, h, label in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|[^|\n]*\|(Do Not Disturb[^\n]*)", block):
                return int(x) + int(w) // 2, int(y) + int(h) // 2, label
            raise Failed("there's no Do Not Disturb tile")

        quick_tiles(s, d)
        time.sleep(0.5 * base.TIME_SCALE)
        x, y, label = tile()
        check("off" in label, f"it began {label}")
        d.ptr.click(d.ox + x, d.oy + y)
        wait_for(lambda: "Do Not Disturb, on" in tile()[2], 5, "the tile to be on")
        d.ptr.click(200, 300)                                   # (the panel away: it takes the first click beside it)
        wait_for(lambda: not control_at(s, d, "Choose the tiles"), 5, "Quick Settings to close")

        st = MouseDriver(s, "settings_app", "--open", "notifications")
        switches = lambda: [c for c in controls(st) if c[4] == "Switch" and c[6] == "Do Not Disturb"]
        wait_for(lambda: switches() and switches()[0][5] == "on", 8, f"Settings to show it on: {controls(st)[:30]}")
        x, y, w, h = switches()[0][:4]
        st.ptr.click(st.ox + x + w // 2, st.oy + y + h // 2)
        wait_for(lambda: switches()[0][5] == "off", 5, "it to be off in Settings")
        st.close()
        quick_tiles(s, d)
        wait_for(lambda: "Do Not Disturb, off" in tile()[2], 5, "the tile to be off again")
        d.close()


def s_cursor_owner(work):
    """Only the app under the pointer sets the cursor. An app's late answer (Image
    Viewer's + for a move from just before the pointer left it) stayed over the taskbar.
    And its shape is there again when the pointer comes back, from outside or from the
    window's own edge: the arrow stayed, as the app had asked for the I-beam already."""
    def shape():
        r = call("com.freebsdx.Headless", 0x05)
        check(r is not None, "no answer to GetCursorShape")
        return struct.unpack("<I", r[44:48])[0]
    with Session(work, "cursor-owner") as s:
        s.shell()
        ed = AppDriver(s, "texteditor")
        time.sleep(1.0)
        p = Pointer()
        try:
            p.to(960, 500)                                  # over Text Editor's text
            wait_for(lambda: shape() == 9, 10, "the I-beam over the text (its own app may set it)")
            p.to(960, 1052)                                 # over the taskbar
            wait_for(lambda: shape() == 1, 10, "the arrow over the taskbar (it is %d)" % shape())
            send("com.freebsdx.Input", 0x03, struct.pack("<I", 8))   # not the app under it: a +
            time.sleep(0.5)
            check(shape() == 1, f"another app set the cursor over the taskbar: {shape()}")
            p.to(960, 500)
            wait_for(lambda: shape() == 9, 5, "the I-beam again, back over the same text")
            # (Straight there and back: on another way it crosses what has the arrow.)
            p._inject(INPUT_MOUSE_MOVE, 0, 560)
            wait_for(lambda: shape() == 1, 5, "the arrow over the taskbar")
            p._inject(INPUT_MOUSE_MOVE, 0, -560)
            wait_for(lambda: shape() == 9, 5, "the I-beam again, straight back from the taskbar")
            p._inject(15, 1, 0)                             # snapped: its right edge is at 960
            time.sleep(1.5 * base.TIME_SCALE)
            p.to(500, 500)
            wait_for(lambda: shape() == 9, 5, "the I-beam in the snapped window")
            p._inject(INPUT_MOUSE_MOVE, 459, 0)             # straight to its edge, still inside the window
            wait_for(lambda: shape() == 18, 5, "the edge's arrows")
            p._inject(INPUT_MOUSE_MOVE, -459, 0)
            wait_for(lambda: shape() == 9, 5, "the I-beam again, back from the edge")
        finally:
            p.close()
            ed.close()


def s_vkb_korean(work):
    """The on-screen keyboard types: its keys reach a text field as a physical
    keyboard's do (they used to come as a bare release, which fields ignore), through
    the input method: its 한/영 key switches to Korean, where g k s r m f make 한글,
    and back to English."""
    KEYBOARD = "\u2328"   # (the taskbar's ⌨, as the dump has it)
    with Session(work, "vkb-korean") as s:
        sh = MouseDriver(s, "xshell")
        wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
        time.sleep(2.0 * base.TIME_SCALE)
        c = MouseDriver(s, "contacts")
        field = lambda: [t.strip() for t in c.texts()]
        c.press("Search contacts…")
        time.sleep(0.5 * base.TIME_SCALE)
        sh.press(KEYBOARD)
        wait_for(lambda: "SPACE" in [t.strip() for t in sh.texts()], 5, "the on-screen keyboard")

        def keys(*labels):
            for label in labels:
                sh.press(label)
                time.sleep(0.3 * base.TIME_SCALE)

        keys("h", "i")
        wait_for(lambda: "hi" in field(), 5, f"its keys typing hi: {field()[:12]}")
        keys("한/영", "g", "k", "s", "r", "m", "f")
        keys("한/영")                                       # (back: finishes 글)
        wait_for(lambda: "hi한글" in field(), 5, f"한/영 then gksrmf making 한글: {field()[:12]}")
        keys("x")
        wait_for(lambda: "hi한글x" in field(), 5, f"English again: {field()[:12]}")
        # Its signs: Shift for one key, !@# till it's pressed again; Caps Lock for letters alone.
        SHIFT, CAPS = "⇧", "⇪"      # (as the dump has them)
        keys(SHIFT, "Q", "w", SHIFT, "{", "!@#", "?", "&", "ABC", CAPS, "E", "7", CAPS + "ON", "r")
        wait_for(lambda: "hi한글xQw{?&E7r" in field(), 5, f"capitals and signs: {field()[:12]}")
        # A press in the app's window keeps it (it's there to type into one); one on the
        # bare desktop puts it away, as a click away from a popup closes that.
        shown = lambda: "SPACE" in [t.strip() for t in sh.texts()]
        c.ptr.click(960, 540)
        time.sleep(1.0 * base.TIME_SCALE)
        check(shown(), "a press in the app's window put the keyboard away")
        c.ptr.click(40, 40)
        wait_for(lambda: not shown(), 5, "a press on the bare desktop to put the keyboard away")
        c.close()


def s_scroll_bars(work):
    """A scroll bar is wider under the pointer and while it's held, and thin again after: a
    window's, a box's inside a page, a PDF's. And the wheel scrolls a PDF."""
    html = ('<body style="margin:0;background:#fff;height:3000px"><div style="position:absolute;left:40px;top:40px;'
            'width:300px;height:300px;overflow:auto;background:#eee"><div style="height:1500px">box</div></div>')
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Count 8/Kids[" + b" ".join(b"%d 0 R" % i for i in range(3, 11)) + b"]>>"]
    objects += [b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]>>"] * 8
    pdf, at = b"%PDF-1.4\n", []
    for n, o in enumerate(objects, 1):
        at.append(len(pdf))
        pdf += b"%d 0 obj\n%s\nendobj\n" % (n, o)
    xref = len(pdf)
    pdf += b"xref\n0 11\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % a for a in at)
    pdf += b"trailer\n<</Size 11/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % xref
    with Session(work, "scroll-bars") as s:
        many, page, doc = (os.path.join(s.home, n) for n in ("Many", "page.html", "a.pdf"))
        os.makedirs(many)
        for i in range(80):
            open(os.path.join(many, f"{i:02}.txt"), "w").close()
        with open(page, "w") as f:
            f.write(html)
        with open(doc, "wb") as f:
            f.write(pdf)

        shot = os.path.join(work, "bar.ppm")
        def picture():
            subprocess.run([os.path.join(base.OUT, "freebsdx-headless-capture"), shot], env=s.env(), check=True, timeout=30,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with open(shot, "rb") as f:
                _, size, _, px = f.read().split(b"\n", 3)
            return int(size.split()[0]), px

        def thick(edge, y):
            """How many of the 18 pixels before `edge` are the bar's (not what's behind it, nor its track):
            6 or 10, or one less where its soft edge is hard to tell."""
            w, px = picture()
            row = [px[(y * w + x) * 3] for x in range(edge - 18, edge)]
            return sum(abs(c - row[0]) > 25 for c in row)

        def comes_to(pred):
            until(pred, 5)
            return pred()

        def bar(app, what, edge, y):
            app.ptr.to(edge - 200, y + 60)
            check(comes_to(lambda: 4 <= thick(edge, y) < 8), f"{what} isn't thin: {thick(edge, y)}")
            app.ptr.to(edge - 6, y)
            check(comes_to(lambda: thick(edge, y) >= 9), f"{what} isn't wider under the pointer: {thick(edge, y)}")
            app.ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
            app.ptr._inject(INPUT_MOUSE_MOVE, -150, 0)
            time.sleep(0.4 * base.TIME_SCALE)
            check(thick(edge, y) >= 9, f"{what} got thin while it was held: {thick(edge, y)}")
            app.ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
            check(comes_to(lambda: 4 <= thick(edge, y) < 8), f"{what} stays wide: {thick(edge, y)}")

        files = MouseDriver(s, "files", "--open", many)
        bar(files, "a window's", files.ox + files.size()[0], files.oy + 152)   # (between two rows' …)
        files.close()
        web = MouseDriver(s, "browser", page)
        x, y = web.ox, web.oy + 84                        # where its page is (under its tab row and toolbar)
        wait_for(lambda: 4 <= thick(x + 340, y + 65) < 8, 15, "the page")
        bar(web, "a box's in a page", x + 340, y + 65)
        web.close()
        viewer = MouseDriver(s, "pdfviewer", "--open", doc)
        w, _ = viewer.size()
        bar(viewer, "a PDF's", viewer.ox + w, viewer.oy + 70)
        viewer.ptr.to(viewer.ox + w // 2, viewer.oy + 400)
        for _ in range(4):
            viewer.ptr._inject(INPUT_MOUSE_WHEEL, 0, WHEEL_NOTCH)
        check(comes_to(lambda: thick(viewer.ox + w, viewer.oy + 70) < 4), "the wheel doesn't scroll a PDF")
        viewer.close()
