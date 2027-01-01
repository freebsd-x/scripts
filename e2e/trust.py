"""Trust: who may do what, and what stays private or saved."""

import itertools
import json

from . import base
from .base import *  # the plumbing, and the modules it imports


def s_times_up(work):
    """An app at its daily limit gets the Time's-up card; Close app ends it."""
    a = os.path.join(work, "limit.png")
    write_png(a, 32, 32, (40, 40, 220))
    day = time.strftime("%Y-%m-%d")
    config = (f"applimit.limits=com.freebsdx.imageviewer=1\n"
              f"applimit.usage={day}|com.freebsdx.imageviewer=50\n")
    viewer = os.path.join(base.OUT, "imageviewer")
    with Session(work, "times-up", strict=True, config=config) as s:
        s.shell()
        launch_with_file("com.freebsdx.imageviewer", a)
        wait_for(lambda: procs_running(viewer) == 1, 10, "the viewer to start")
        wait_for(lambda: "reached its 1 min limit" in s.read_log("compositor"), 30, "the time limit")
        # The card is the 420x150 layer the shell reports as its input region.
        m = wait_for(lambda: re.search(r"420x150@(\d+),(\d+)", s.read_log("compositor")), 10, "the Time's-up card")
        x, y = int(m.group(1)), int(m.group(2))
        ptr = Pointer()
        ptr.click(x + 374, y + 89)          # "Close app" (right-aligned in the card's button row)
        ptr.close()
        wait_for(lambda: "closed 1 window(s) of com.freebsdx.imageviewer" in s.read_log("compositor"), 10, "Close app")
        wait_for(lambda: procs_running(viewer) == 0, 10, "the viewer process to exit")
        check("App crashed" not in s.read_log("compositor"), "closing the app was reported as a crash")


def s_shell_trust(work):
    """Only the shell binaries may register the trusted shell surface, and the
    shell runs sandboxed."""
    def claim(status):
        c = connect()
        c.send(render_msg(999, status))
        r = recv_render_reply(c)
        c.close()
        return r
    with Session(work, "shell-trust", strict=True) as s:
        r = claim(SHELL_SURFACE_CREATED)
        check(r and r[2] == 0 and r[3] == 0, f"an impostor's shell claim wasn't refused ({r})")
        r = claim(SURFACE_CREATED)
        check(r and r[2] == 0, f"a plain window took the shell's id 999 ({r})")
        s.shell()                            # the real shell is accepted
        r = claim(SHELL_SURFACE_CREATED)
        check(r and r[2] == 0, f"an impostor took over the running shell's surface ({r})")
        # The shell is sandboxed like the apps, and the compositor's kernel
        # check agrees (review #5: it starts apps through its launcher).
        wait_for(lambda: "Capsicum sandbox active" in s.read_log("xshell"), 10, "the shell to enter its sandbox")
        wait_for(lambda: "entered Capsicum capability mode" in s.read_log("compositor"), 5,
                 "the compositor to see the shell sandboxed")
        check("the kernel says it didn't" not in s.read_log("compositor"), "the shell's sandbox claim was false")


def s_surface_ownership(work):
    """A client can't close or take over another client's window."""
    with Session(work, "surface-ownership", strict=True) as s:
        a = connect()
        a.send(render_msg(77, SURFACE_CREATED))
        check(recv_render_reply(a), "window 77 wasn't created")
        b = connect()
        b.send(render_msg(77, SURFACE_CLOSED))
        time.sleep(0.6)
        b.send(render_msg(77, SURFACE_CREATED))
        r = recv_render_reply(b)
        check(r and r[2] == 0, f"another client took over window 77 ({r})")
        time.sleep(0.3)
        check("Removing Window ID: 77" not in s.read_log("compositor"), "another client closed window 77")
        a.close()
        b.close()


def s_gates(work):
    """Untrusted calls to gated services are refused; reads stay open; a
    built-in app is recognized by its executable; services not listed for apps
    are closed, a service name with no end is dropped, not read past, and
    sandbox state is the kernel's, not what a client claims."""
    key = b"screenlock.enabled"
    with Session(work, "gates", strict=True) as s:
        refused = [("com.freebsdx.Firewall", 0x02, struct.pack("<I", 1)),
                   ("com.freebsdx.Keychain", 0x01, b""),
                   ("com.freebsdx.Configuration", 0x02, key),
                   ("com.freebsdx.Terminal", 0x03, b""),
                   ("com.freebsdx.Power", 0x04, b""),          # Reboot
                   ("com.freebsdx.Power", 0x02, b""),          # Sleep
                   ("com.freebsdx.System", 0x02, b""),         # Shut Down
                   ("com.freebsdx.Window", 0x02, struct.pack("<I", 999)),
                   ("com.freebsdx.MicMute", 0x02, struct.pack("<I", 1)),   # muting: the shell's
                   # Not listed for apps (xbus_policy.h): closed by default. Only
                   # the harmless list op: a broken gate mustn't unload anything.
                   ("com.freebsdx.KernelModules", 0x01, struct.pack("<I", 0)),
                   ("com.freebsdx.SomethingNew", 0x01, b"")]
        for svc, op, payload in refused:
            check(call(svc, op, payload) is None, f"{svc} op {op} answered an untrusted client")
        log = s.read_log("compositor")
        check(log.count("DENIED") >= len(refused), "denials weren't logged")
        check(call("com.freebsdx.Configuration", 0x01, key) is not None, "a config read was refused")
        check(call("com.freebsdx.Power", 0x01) is not None, "a power-state read was refused")
        # Whether the microphone is muted: the Assistant asks before it listens (it
        # was refused, with no answer, so voice never started).
        check(call("com.freebsdx.MicMute", 0x01) is not None, "the microphone's state was refused")
        # 32 non-zero name bytes and a non-zero payload: strcmp on that name
        # used to read on past the message.
        c = connect()
        c.send(struct.pack(XBUS_FMT, XBUS_MAGIC, 7, b"A" * 32, 1, b"B" * 256))
        wait_for(lambda: "a service name with no end" in s.read_log("compositor"), 5, "the unended name's refusal")
        c.close()
        check(call("com.freebsdx.Configuration", 0x01, key) is not None,
              "the compositor stopped answering after a service name with no end")
        # Sandbox state comes from the kernel: a plain process that says it
        # entered the sandbox isn't believed, and staying outside the sandbox
        # no longer lets an app write what sandboxed apps can't.
        c = connect()
        c.send(xbus_msg("com.freebsdx.Sandbox", 0x01, b""))
        wait_for(lambda: "the kernel says it didn't" in s.read_log("compositor"), 5, "the false sandbox claim's refusal")
        c.close()
        send("com.freebsdx.Theme", 0x02, struct.pack("<II", 1, 2))
        wait_for(lambda: "DENIED: an app attempted Theme write" in s.read_log("compositor"), 5,
                 "an unsandboxed Theme write's refusal")
        s.start("terminal", [os.path.join(base.OUT, "terminal")])
        wait_for(lambda: "Created session" in s.read_log("compositor"), 10, "the Terminal app's session")


def s_root_asks(work):
    """Disk Manager's Mount and Erase and Files' snapshots ask the root daemon, and say
    why not when it isn't there (it never is here); Erase asks first; no Restore."""
    with Session(work, "root-asks") as s:
        def driver(app):
            d = MouseDriver(s, app)                               # (where its window is, once it has come to rest)
            return d, d.press
        gone = lambda d: any("xsessiond" in t for t in d.texts())

        d, press = driver("diskmanager")
        part = re.compile(r"(/dev/)?(nda|ada|da|vtbd|nvd|mmcsd)\d+(p|s)\d+[a-h]?$")
        press(lambda t: t == "Mount")
        wait_for(lambda: any("Select a partition" in t for t in d.texts()), 5, "asking for a partition")
        disk = re.compile(r"(nda|ada|da|vtbd|nvd|mmcsd)\d+$")
        if not any(part.match(t) for t in d.texts()) and any(disk.match(t) for t in d.texts()):
            press(disk.match)
        wait_for(lambda: any(part.match(t) for t in d.texts()), 10, "the partitions")
        press(part.match)
        press(lambda t: t == "Mount")
        wait_for(lambda: gone(d) or any("mounted already" in t for t in d.texts()), 5, "why it isn't mounted")
        d.close()

        f, press = driver("files")
        press(lambda t: t == "Snapshots")
        until(lambda: any("isn't on ZFS" in t for t in f.texts()), 1.0)
        if not any("isn't on ZFS" in t for t in f.texts()):
            press(lambda t: t == "+ Snapshot")
            wait_for(lambda: gone(f), 5, "why there's no snapshot")
        check(not any("Restore" in t or "Rollback" in t for t in f.texts()), "Restore is still offered")
        f.close()


def s_disks(work):
    """Disk Manager with a made-up stick used whole, and a stand-in for the root daemon: mounted,
    unmounted and mounted again without a click on its row in between; what it's formatted as is said;
    formatted as XTFS, closed first if it's open, and only the very one the question names; opened by a
    notice or in Files, or pulled out, it's shown at once; an empty card reader says so. In Files a
    stick's menu formats it too."""
    at = os.path.join(work, "disks-made-up")
    programs = os.path.join(at, "bin")
    os.makedirs(programs)

    def says(name, text):                      # what a command prints from now on
        with open(os.path.join(at, "new"), "w") as f:
            f.write(text)
        os.rename(os.path.join(at, "new"), os.path.join(at, name))
    for name in ("geom", "mount", "gpart", "zpool"):
        with open(os.path.join(programs, name), "w") as f:
            f.write(f"#!/bin/sh\ncat '{at}/{name}'\n")
        os.chmod(os.path.join(programs, name), 0o755)
        says(name, "")
    disk = lambda name, size, model: (f"Geom name: {name}\nProviders:\n1. Name: {name}\n   Mediasize: {size} (x)\n"
                                      f"   Mode: r0w0e0\n   descr: {model}\n   rotationrate: unknown\n\n")
    own = "0 DISK nda9 256060514304 512 hd 0 sc 0\n1 PART nda9p1 253639000064 512 i 1 o 20480 ty freebsd-zfs xs GPT xt 5\n"

    def plugged(there):
        says("geom", disk("nda9", 256060514304, "Made Up") + disk("da7", 0, "Made Up Reader") + (disk("da9", 15931539456, "Made Up Stick") if there else ""))
        says("conftxt", own + ("0 DISK da9 15931539456 512 hd 255 sc 63\n" if there else ""))

    def mounted(is_it):
        says("mount", "/dev/nda9p1 on / (ufs, local)\n" + ("/dev/da9 on /media/da9 (xtfs, local, nosuid)\n" if is_it else ""))
    plugged(True)
    mounted(False)
    says("type-da9", "fat32")
    os.makedirs(os.path.join(at, "da9"))
    open(os.path.join(at, "da9", "new.txt"), "w").write("made up\n")

    asked = []
    old = {k: os.environ.get(k) for k in ("PATH", "FBX_TEST_STICKS")}
    os.environ["PATH"] = programs + ":" + old["PATH"]
    os.environ["FBX_TEST_STICKS"] = at
    s = Session(work, "disks")
    door = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    door.bind(os.path.join(s.runtime, "no-xsessiond"))
    door.listen(8)

    def one(c):
        with c:
            while True:
                m = c.recv(4096)
                if len(m) < 20:
                    return
                magic, version, op, serial, n1, n2 = struct.unpack("<IHHIII", m[:20])
                verb, arg = m[20:20 + n1].decode(), m[20 + n1:20 + n1 + n2].decode()
                if op != 8:                    # RunPrivilegedOp
                    c.send(struct.pack("<IHHIi", magic, version, 0xFFFF, serial, -78))
                    continue
                if verb.startswith("disk."):
                    asked.append((verb, arg))
                    if verb == "disk.mount":
                        mounted(True)
                    elif verb == "disk.unmount":
                        mounted(False)
                    elif verb in ("disk.format", "disk.erase"):
                        says("type-da9", arg.split(":")[1])
                c.send(struct.pack("<IHHIi", magic, version, 8, serial, 0))

    def serve():
        while True:
            try:
                c, _ = door.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(c,), daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()
    try:
        with s:
            d = MouseDriver(s, "diskmanager")
            shows = lambda what: wait_for(lambda: any(t == what for t in d.texts()), 8, f"{what!r} in {d.texts()[:40]}")
            gone = lambda what: wait_for(lambda: not any(t == what for t in d.texts()), 8, f"{what!r} to go")
            was_asked = lambda *what: wait_for(lambda: asked == list(what), 8, f"{what}, not {asked}")
            d.press("da9")
            shows("Partitions — da9")
            wait_for(lambda: d.texts().count("da9") == 2, 8, "its row")
            on, off = ("disk.mount", "da9"), ("disk.unmount", "da9")
            d.press("Mount")
            was_asked(on)
            shows("/media/da9")
            shows("FAT32")                           # as it is, not as the table of partitions has it
            d.press("Unmount")
            was_asked(on, off)
            gone("/media/da9")
            d.press("Mount")
            was_asked(on, off, on)
            shows("/media/da9")
            has = lambda what: wait_for(lambda: any(what in t for t in d.texts()), 8, f"{what!r} in {d.texts()[:60]}")
            lacks = lambda what: wait_for(lambda: not any(what in t for t in d.texts()), 8, f"{what!r} to go")
            d.press("Format…")
            has("It's open now, and is closed first.")
            dialog_cancel(d)
            lacks("It's open now")
            check(asked == [on, off, on], f"Cancel did something: {asked}")
            d.press("Unmount")
            was_asked(on, off, on, off)
            gone("/media/da9")
            shows("—")                               # how full it is isn't known: not "0%"
            check("0%" not in d.texts(), "it says 0% is used of what isn't mounted")
            asked.clear()

            # What's asked about is what is erased, or nothing.
            def press_refresh():                     # (it has an icon before its name)
                d.press(next(t for t in d.texts() if t.endswith(" Refresh")))

            def ask():
                d.press("Format…")
                has("Format da9")
                d.press("XTFS")
            changed = "The drives changed, so nothing was erased."
            ask()
            has("Size: 14.8 GB")
            has("Type: FAT32")
            has("Drive: Made Up Stick (da9)")
            has("can't be undone")
            d.press("nda9")                          # (behind the question: nothing happens)
            has("Format da9")
            check("Partitions — da9" in d.texts(), "the window behind the question could be used")
            dialog_cancel(d)
            lacks("Format da9")
            # It's pulled out while it asks…
            ask()
            plugged(False)
            lacks("Format da9")
            shows(changed)
            plugged(True)
            shows("da9")
            d.press("da9")
            shows("Partitions — da9")
            wait_for(lambda: d.texts().count("da9") == 2, 8, "its row")
            # …or there's another of its size in its place, which nobody told.
            ask()
            says("geom", disk("nda9", 256060514304, "Made Up") + disk("da9", 15931539456, "Another Stick"))
            d.press("Erase and format")
            shows(changed)
            check(not asked, f"asked for what the question wasn't about: {asked}")
            plugged(True)
            press_refresh()
            shows("Made Up Stick")
            # Open: closed, then formatted; and it says what it is now.
            d.press("Mount")
            was_asked(on)
            shows("/media/da9")
            ask()
            d.press("Erase and format")
            was_asked(on, off, ("disk.format", "da9:xtfs:"))
            shows("Format complete.")
            shows("XTFS")
            asked.clear()

            # By right-click: what can't be done now is there, and does nothing.
            def right_click(what, nth=0):
                places = lambda: [(x, y) for x, y, t in d.screen() if t.strip() == what]
                wait_for(lambda: len(places()) > nth, 8, f"{what} in the window (number {nth + 1})")
                x, y = places()[nth]
                d.ptr.to(d.ox + x + 5, d.oy + y + 6)
                for down in (1, 0):
                    d.ptr._inject(INPUT_MOUSE_BUTTON, 273, down)
                time.sleep(0.5 * base.TIME_SCALE)
            right_click("da9", 1)                    # its partition's row
            wait_for(lambda: d.texts().count("Format…") == 2, 8, "the partition's menu")
            d.press("XTFS")                          # (anywhere else: it closes)
            wait_for(lambda: d.texts().count("Format…") == 1, 8, "the menu to go")
            check(not asked, f"a menu did something by itself: {asked}")

            # All of the drive, with no partition chosen: its own question, and its own request.
            right_click("da9")
            wait_for(lambda: d.texts().count("Format drive…") == 2, 8, "the drive's menu")
            x, y = [(x, y) for x, y, t in d.screen() if t.strip() == "Format drive…"][-1]
            d.ptr.click(d.ox + x + 5, d.oy + y + 6)
            has("Format the whole drive da9")
            d.press("FAT32")
            d.press("Erase and format")
            was_asked(("disk.erase", "da9:fat32:"))
            shows("FAT32")
            asked.clear()
            d.press("nda9")                          # the computer's own, mounted elsewhere: not even asked
            shows("Partitions — nda9")

            # A card reader with no card in it.
            has("Nothing in it")
            d.press("da7")
            has("There's no card or disk in it.")
            d.press("Format…")
            shows("Select a partition to format.")
            check(not asked, f"something was asked for: {asked}")
            d.press("da9")
            shows("Partitions — da9")
            wait_for(lambda: d.texts().count("da9") == 2, 8, "its row")

            # In Files: what it is stands beside it, and its menu formats it; then it's open.
            f = MouseDriver(s, "files")
            in_files = lambda what: wait_for(lambda: any(what in t for t in f.texts()), 8, f"{what!r} in {f.texts()[:60]}")
            in_files("16 GB USB stick")
            in_files("FAT32")
            x, y = f.where("16 GB USB stick")
            f.ptr.to(x, y)
            for down in (1, 0):
                f.ptr._inject(INPUT_MOUSE_BUTTON, 273, down)
            f.press("Format…")
            in_files("Type: FAT32")
            f.press("FAT32")
            f.press("Name (optional)")
            f.type("-trip")                          # (a name it can't have)
            f.press("Erase and format")
            in_files("A name can have up to 11 letters")
            check(not asked, f"formatted with a name it can't have: {asked}")
            for _ in range(5):
                f.key(14)
            f.type("trip")
            f.press("Erase and format")
            was_asked(("disk.format", "da9:fat32:trip"))
            in_files("new.txt")                      # opened again, and shown
            in_files("FAT32")
            f.close()
            os.unlink(os.path.join(at, "open-da9"))
            asked.clear()
            press_refresh()

            # Opened elsewhere, which the desktop tells: known without a click.
            mounted(True)
            open(os.path.join(at, "open-da9"), "w").close()
            says("conftxt", own + "0 DISK da9 15931539456 512 hd 255 sc 63\n0 DISK da8 8000000000 512 hd 255 sc 63\n")
            shows("/media/da9")
            d.press("Unmount")
            was_asked(off)
            gone("/media/da9")

            # Pulled out: neither it nor its row is left, and nothing is asked for it.
            asked.clear()
            plugged(False)
            shows("Select a disk")
            check(not any(t == "da9" for t in d.texts()), f"it's still shown: {d.texts()[:40]}")
            d.press("Mount")
            shows("Select a partition to mount.")
            check(not asked, f"asked for one that's gone: {asked}")
            check(d.texts().count("nda9") == 1, f"a disk is listed twice: {d.texts()[:40]}")
            plugged(True)
            shows("da9")
            d.close()
    finally:
        door.close()
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def s_consent(work):
    """An app's first camera request asks the user; the answer is saved and
    replayed, and a decided app isn't asked again."""
    def run_camera(s, click):
        before = s.read_log("compositor").count("Consent: asking")
        p = s.start("camera", [os.path.join(base.OUT, "camera")])
        if click is None:
            time.sleep(5)
            check(s.read_log("compositor").count("Consent: asking") == before,
                  "a decided app was asked again")
        else:
            wait_for(lambda: s.read_log("compositor").count("Consent: asking") > before, 15, "the consent prompt")
            _, x, y = consent_card(s)
            ptr = Pointer()
            ptr.click(x + (425 if click == "allow" else 345), y + 89)   # Allow / Don't Allow
            ptr.close()
            wait_for(lambda: "replaying" in s.read_log("compositor").split("Consent: asking")[-1], 10,
                     "the held request to be replayed")
        os.killpg(p.pid, signal.SIGTERM)
        p.wait()

    perms = lambda s: open(data_of(s.home, "desktop", "app-permissions")).read()
    with Session(work, "consent-allow", strict=True) as s:
        s.shell()
        run_camera(s, "allow")
        check(re.search(r"^com\.freebsdx\.camera - 1 ", perms(s), re.M), "Allow wasn't saved")
        run_camera(s, None)                      # decided: no second prompt
    with Session(work, "consent-deny", strict=True) as s:
        s.shell()
        run_camera(s, "deny")
        check(re.search(r"^com\.freebsdx\.camera - 0 ", perms(s), re.M), "Don't Allow wasn't saved")


def s_consent_two(work):
    """Two apps ask at once: the second question waits for the first one's answer, a shell that
    starts again shows the open one once more."""
    with Session(work, "consent-two", strict=True, with_shell=True) as s:
        log = lambda: s.read_log("compositor")
        asked = lambda: re.findall(r"Consent: asking whether (\S+) may", log())
        cards = lambda: [tuple(map(int, m)) for m in re.findall(r"460x(\d+)@(\d+),(\d+)", log())]
        camera, assistant = "com.freebsdx.camera", "com.freebsdx.assistant"
        wait_for(lambda: "Shell Surface CREATED (ID: 999)" in log(), 20, "the shell")
        time.sleep(2.0 * base.TIME_SCALE)

        def press(allow):
            h, x, y = cards()[-1]
            ptr = Pointer()
            ptr.click(x + (425 if allow else 345), y + h - 61)
            ptr.close()

        store = data_of(s.home, assistant, "assistant")
        os.makedirs(store, mode=0o700, exist_ok=True)
        with open(os.path.join(store, "settings.json"), "w") as f:      # (nobody's at that port)
            json.dump({"server": "custom-openai", "servers": {"custom-openai": {
                "url": "http://127.0.0.1:1029/v1", "model": "made-up", "key": "test-key"}}}, f)
        os.chmod(os.path.join(store, "settings.json"), 0o600)
        talk = AppDriver(s, "assistant")
        time.sleep(1.0 * base.TIME_SCALE)
        talk.type("Hello")
        talk.enter()
        wait_for(lambda: asked() == [assistant], 15, "the Assistant's question")
        wait_for(lambda: cards() and cards()[-1][0] > 150, 10, "its card, with the server's name")
        s.start("camera", [os.path.join(base.OUT, "camera")])
        wait_for(lambda: "title: Camera" in log(), 15, "the camera")
        time.sleep(2.0 * base.TIME_SCALE)
        check(asked() == [assistant], f"asked over an open question: {asked()}")
        # What's typed meanwhile goes nowhere: it opened Start's search, and Enter the first it found.
        talk.type("Hello")
        talk.enter()
        time.sleep(2.0 * base.TIME_SCALE)
        check("660x560@" not in log(), "typing at a question opened the search")
        check("title: Browser" not in log() and asked() == [assistant] and "replaying" not in log(), "Enter at a question did something")

        pids = subprocess.run(["pgrep", "-x", "-P", str(s.procs[0].pid), "xshell"], capture_output=True, text=True).stdout.split()
        check(len(pids) == 1, f"the shell: {pids}")
        before = len(cards())
        os.kill(int(pids[0]), signal.SIGSEGV)
        wait_for(lambda: asked() == [assistant, assistant], 30, f"the new shell to be asked: {asked()}")
        wait_for(lambda: len(cards()) > before, 10, "the card in the new shell")
        time.sleep(1.0 * base.TIME_SCALE)
        press(True)
        wait_for(lambda: asked() == [assistant, assistant, camera], 10, f"the second question: {asked()}")
        wait_for(lambda: cards()[-1][0] == 150, 10, "its card")
        time.sleep(1.0 * base.TIME_SCALE)
        talk.tab()                                         # by the keyboard: Don't Allow
        time.sleep(0.5 * base.TIME_SCALE)
        talk.enter()
        wait_for(lambda: log().count("replaying") == 2, 10, "both answered")
        kept = open(data_of(s.home, "desktop", "app-permissions")).read()
        check(re.search(r"^com\.freebsdx\.camera - 0 ", kept, re.M), f"the camera's answer: {kept}")
        check(re.search(r"^com\.freebsdx\.assistant 1 ", kept, re.M), f"the Assistant's answer: {kept}")


def s_fetch(work):
    """Sandboxed Maps gets its tiles through com.freebsdx.Fetch (xfetch's cache,
    offline here) and draws them; other callers and fake providers are refused."""
    FETCH, GET, REGISTER = "com.freebsdx.Fetch", 0x01, 0x10
    tile_url = "https://tile.openstreetmap.org/12/{}/{}.png"
    with Session(work, "fetch", strict=True) as s:
        wait_for(lambda: "[Fetch] xfetch registered" in s.read_log("compositor"), 15, "xfetch to register")

        # Not Maps (this script): refused, with a Denied reply (status 1).
        url = tile_url.format(2074, 1409).encode().ljust(252, b"\0")
        r = call(FETCH, GET, struct.pack("<I", 0) + url, timeout=3 * base.TIME_SCALE)
        check(r is not None and struct.unpack("<i", r[44:48])[0] == 1,   # FetchReply.status_ == Denied
              "a non-Maps caller wasn't refused")
        # Not xfetch: can't become the provider.
        send(FETCH, REGISTER)
        wait_for(lambda: "DENIED: provider registration" in s.read_log("compositor"), 5, "the fake provider refusal")

        # Seed xfetch's cache with solid-magenta tiles around Maps' start view
        # (Paris, zoom 12 → x≈2074, y≈1409) and let Maps draw them.
        cache = os.path.join(s.home, ".cache", "freebsdx", "fetch")
        os.makedirs(cache, exist_ok=True)
        seed = os.path.join(work, "magenta.png")
        write_png(seed, 256, 256, (255, 0, 255))
        tile = open(seed, "rb").read()
        for x in range(2064, 2085):
            for y in range(1400, 1420):
                with open(os.path.join(cache, fnv1a64(tile_url.format(x, y))), "wb") as f:
                    f.write(tile)
        maps = AppDriver(s, "maps")
        wait_for(lambda: "Capsicum sandbox active" in s.read_log("maps"), 15, "Maps to start sandboxed")
        ppm = os.path.join(s.logs, "maps.ppm")
        capture = os.path.join(base.OUT, "freebsdx-headless-capture")
        def drawn():
            subprocess.run([capture, ppm], capture_output=True, timeout=15 * base.TIME_SCALE)
            return os.path.exists(ppm) and count_rgb(ppm, (255, 0, 255)) > 20000
        wait_for(drawn, 20, "Maps to draw the fetched tiles")
        denied = [l for l in s.read_log("compositor").splitlines() if "[Fetch] DENIED: com.freebsdx.maps" in l]
        check(not denied, f"Maps was refused a fetch: {denied[:2]}")

        # The mouse: a click drops a pin where it is, a drag takes the map along, and the
        # wheel zooms about the pointer.
        mouse = Pointer()
        X, Y = 900, 480
        def pin(x, y):
            mouse.click(x, y)
            time.sleep(0.3 * base.TIME_SCALE)
            # ("This place", then where it is: #27)
            said = [t for t in maps.texts() if re.fullmatch(r"-?\d+\.\d+, -?\d+\.\d+", t)]
            check(said and "This place" in maps.texts(), f"a click on the map drops no pin: {maps.texts()}")
            return tuple(float(v) for v in said[0].split(","))
        def same(a, b):
            return abs(a[0] - b[0]) < 0.002 and abs(a[1] - b[1]) < 0.002
        was = pin(X, Y)
        mouse.drag(X, Y, 200, 150)
        now = pin(X + 200, Y + 150)
        check(same(was, now), f"dragged, the map didn't come along: {was} is now {now}")
        mouse.wheel(X, Y, -WHEEL_NOTCH)
        check("13" in maps.texts(), f"the wheel doesn't zoom: {maps.texts()}")
        here = pin(X, Y)
        mouse.wheel(X, Y, WHEEL_NOTCH)
        check("12" in maps.texts(), f"the wheel doesn't zoom back: {maps.texts()}")
        check(same(here, pin(X, Y)), "the map didn't zoom about the pointer")
        mouse.close()
        maps.close()


def s_replies(work):
    """Requests get answered: a service's reply carries the request's id (a client
    waits on that id, and a reply without it never reaches the waiting code), one
    reply per request, and a paged list answers the page asked for."""
    problems = []

    def one(service, opcode, payload=b"", name="", shell=False):
        s = connect()
        if shell:   # a shell-only service: be the shell (a headless, non-strict
            s.send(render_msg(999, SHELL_SURFACE_CREATED))   # compositor lets anyone)
            if not recv_render_reply(s):
                problems.append(f"{name}: couldn't register as the shell")
        tid = 777
        s.send(xbus_msg(service, opcode, payload.ljust(256, b"\0"), tid))
        s.settimeout(3.0 * base.TIME_SCALE)
        reply = None
        try:
            while reply is None:
                d = s.recv(4096)
                if not d:
                    break
                if len(d) >= 300 and d[8:40].split(b"\0")[0] == service.encode():
                    got = struct.unpack("<I", d[4:8])[0]
                    if got == tid:
                        reply = d
                    elif got != 0:
                        problems.append(f"{name}: reply with a stranger's id {got}")
            s.settimeout(0.4 * base.TIME_SCALE)
            while True:
                d = s.recv(4096)
                if not d:
                    break
                if len(d) >= 300 and struct.unpack("<I", d[4:8])[0] == tid:
                    problems.append(f"{name}: a second reply to one request")
        except socket.timeout:
            pass
        s.close()
        if reply is None:
            problems.append(f"{name}: no reply carrying the request's id")
        return reply[44:] if reply else b""

    with Session(work, "replies"):
        N, W, D = ("com.freebsdx.Notes", "com.freebsdx.Weather", "com.freebsdx.Disk")
        # The system's log is for the shell and Settings: closed to apps (xbus_policy.h).
        if call("com.freebsdx.SysLog", 1, struct.pack("<I", 0)) is not None:
            problems.append("the system's log: answered an app")

        one(W, 1, b"", "weather current")
        one(W, 2, b"", "weather forecast")
        one(W, 2, struct.pack("<I", 1), "weather forecast page 1")

        for op, what in ((1, "disks"), (7, "pools")):     # ListDisks, ListZpools
            page = one(D, op, struct.pack("<I", 0), what)
            page_no, more, total = struct.unpack("<3I", page[:12]) if page else (0, 0, 0)
            if total > 1 and not more:
                problems.append(f"disk {what}: page 0 of {total} says there is no more")
            if total >= 1:
                page = one(D, op, struct.pack("<I", total - 1), f"{what} last page")
                if struct.unpack("<2I", page[:8]) != (total - 1, 0):
                    problems.append(f"disk {what}: the last page reads {struct.unpack('<2I', page[:8])}")
        one(D, 2, b"nosuch!device".ljust(32, b"\0"), "partitions of a bad name")

        one(N, 5, struct.pack("<I", 0), "notes list")
    check(not problems, " | ".join(problems))


def s_sandbox_audit(work):
    """No app is refused a file by its sandbox. Every path an app opens past start-up
    fails, usually with nothing on screen to say so: this reads the kernel's list."""
    # Mesa writing to its shader cache: an optimisation, and it copes.
    # (libc looks for the zone named by TZ in its folder first; xkit sets TZ to the
    # zone's rules, which it reads next, so the refusal changes nothing.)
    harmless = ("mesa_shader_cache",)
    probes = ("/usr/share/zoneinfo/",)
    with Session(work, "sandbox-audit") as s:
        media = os.path.join(s.home, "m")
        os.makedirs(media)
        png, wav = os.path.join(media, "p.png"), os.path.join(media, "t.wav")
        write_png(png, 64, 64, (40, 200, 40))
        with wave.open(wav, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\0\0" * 8000)
        # (A page that uses what engines like to read files for the first time it's asked:
        # letters' cases, dates and zones, languages, random numbers, fonts, 3D, sound, a worker.)
        page = os.path.join(media, "page.html")
        with open(page, "w", encoding="utf-8") as f:
            f.write("""<!doctype html><meta charset=utf-8><body style="font-family:cursive"><p lang=ja>日本語 العربية ไทย 😀 <i style="font-family:monospace">Ж</i></p>
<canvas id=c width=50 height=50></canvas><canvas id=g></canvas><img src=p.png><audio id=a src=t.wav></audio><script>
const tries = {
  letters: () => 'éαж'.toUpperCase() === 'ÉΑЖ' && /\\p{Lu}/u.test('Ж') && 'é'.normalize('NFD').length === 2 && 'ä'.localeCompare('z', 'de') < 0,
  dates: () => new Date(2026, 6, 1).toString() + new Date().toLocaleString('ko-KR', { timeZone: 'America/New_York' }) + Intl.DateTimeFormat().resolvedOptions().timeZone,
  random: () => crypto.randomUUID() + crypto.getRandomValues(new Uint8Array(8)) + Math.random(),
  canvas: () => { const x = c.getContext('2d'); x.font = 'bold 20px fantasy'; x.fillText('가Ж😀', 0, 20); return c.toDataURL().length > 100; },
  gl: () => { g.getContext('webgl')?.clear(16384); return true; },
  sound: () => { a.play().catch(() => {}); new Audio('t.wav').load(); return a.canPlayType('audio/mpeg') === 'probably'; },
  words: () => new TextDecoder('euc-kr').decode(new Uint8Array([0xB0, 0xA1])) === '가' && new Intl.NumberFormat('de').format(1234.5).length > 5,
  worker: () => { new Worker(URL.createObjectURL(new Blob(["postMessage('é'.toUpperCase())"]))).onmessage = (e) => console.log('audit worker ' + (e.data === 'É')); return true; },
};
for (const [name, f] of Object.entries(tries)) { let r; try { r = !!f(); } catch (e) { r = e; } console.log('audit ' + name + ' ' + r); }
</script>""")
        args = {"imageviewer": [png], "musicplayer": [wav], "browser": [page]}
        denied, audited = [], 0
        apps = built_apps()
        def run(some):
            """Those started together, each traced, and ended: their names and traces."""
            began = []
            for name, path in some:
                trace = os.path.join(s.logs, name + ".ktrace")
                began.append((name, trace, s.start(name, ["ktrace", "-f", trace, "-i", "-t", "cnp", path, *args.get(name, [])])))
            for name, _, _ in began:
                try:
                    wait_for(lambda: "Capsicum sandbox active" in s.read_log(name), 2 if name == "gpudemo" else 20, f"{name} to enter its sandbox")
                except Failed:
                    if name != "gpudemo":     # draws through its own path, unsandboxed
                        denied.append(f"{name}: never entered its sandbox")
            time.sleep(3.0 * base.TIME_SCALE)              # (what it opens past start-up)
            for _, _, p in began:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                    p.wait(5)
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    pass
            return [(name, trace) for name, trace, _ in began]
        for name, trace in itertools.chain.from_iterable(run(apps[i:i + 4]) for i in range(0, len(apps), 4)):
            dump = subprocess.run(["kdump", "-H", "-f", trace, "-t", "cnp"], capture_output=True, text=True, errors="replace").stdout
            os.unlink(trace)
            # The file each thread named last, since the sandbox began: they take turns. A name
            # from before it isn't what a later refusal was about (a call naming no file, say),
            # so then the refusal is told as kdump has it.
            inside, last = False, {}
            for line in dump.splitlines():
                if "CALL" in line and "cap_enter" in line:
                    inside = True
                    last.clear()
                thread = (line.split(None, 2) + ["", ""])[1]
                m = re.search(r'NAMI\s+"(.*)"', line)
                if m:
                    last[thread] = m.group(1)
                elif " CALL " in line and inside:
                    last.pop(thread, None)                 # (a new call: the name was the last one's)
                    last[thread + "call"] = line.split(" CALL ", 1)[1].strip()
                elif inside and " CAP " in line and (file := last.get(thread, "")) not in probes and not any(h in file for h in harmless):
                    what = file or last.get(thread + "call", "") or line.split(" CAP ", 1)[1].strip()
                    denied.append(f"{name}: {what}")
            audited += 1
        said = re.findall(r"audit (\w+) ([^\n]*)", s.read_log("browser"))
        wrong = [f"{name} {r.strip()}" for name, r in said if r.strip() != "true"]
        check(len({name for name, _ in said}) == 8 and not wrong, f"the page in the Browser: {wrong or said}")
        check(audited >= 20, f"only {audited} apps audited")
        check(not denied, f"refused by the sandbox: {sorted(set(denied))[:12]}")


def s_app_paths(work):
    """A client that isn't the built-in app concerned can't make the compositor
    read, write or reveal paths for it, and doesn't hear which files others open."""
    import tarfile
    Q = lambda p, n: p.encode().ljust(n, b"\0")
    problems = []
    with Session(work, "app-paths") as s:
        s.shell()
        home = s.home
        ssh = os.path.join(home, ".ssh")
        os.makedirs(ssh, exist_ok=True)
        key = os.path.join(ssh, "id_rsa")
        with open(key, "w") as f:
            f.write("CANARY-PRIVATE-KEY\n")
        victim = os.path.join(home, "thesis.txt")
        with open(victim, "w") as f:
            f.write("my work\n")
        ics = os.path.join(home, "planted.ics")
        with open(ics, "w") as f:
            f.write("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:Planted\r\n"
                    "DTSTART:20270101T090000\r\nDTEND:20270101T100000\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
        vcf = os.path.join(home, "planted.vcf")
        with open(vcf, "w") as f:
            f.write("BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Planted Person\r\nN:Person;Planted;;;\r\nEND:VCARD\r\n")
        tar = os.path.join(home, "planted.tar")
        with tarfile.open(tar, "w") as t:
            t.add(key, arcname="dropped.txt")
        png = os.path.join(home, "planted.png")
        write_png(png, 8, 8, (1, 2, 3))

        def refused(label, service, op, payload, did=None):
            """No answer, and whatever the call would have done didn't happen."""
            r = call(service, op, payload)
            time.sleep(0.3)
            happened = did() if did else False
            if r is not None or happened:
                problems.append(f"{label}: {'answered' if r is not None else ''}{' and did it' if happened else ''}")

        # Reading files by name
        refused("Portal.OpenFile in home", "com.freebsdx.Portal", 0x01, Q(key, 252))
        refused("Portal.OpenFile via /tmp/..", "com.freebsdx.Portal", 0x01, Q("/tmp/.." + key, 252))
        refused("Portal.ListDir", "com.freebsdx.Portal", 0x05, Q(ssh, 252))
        refused("Portal.ZfsSnapshot", "com.freebsdx.Portal", 0x07, Q(home, 252))
        refused("Portal.ZfsRollback", "com.freebsdx.Portal", 0x06, Q(home + "/.zfs/snapshot/x", 252))
        refused("Files.List", "com.freebsdx.Files", 0x01, b"")
        refused("Files.ListTrash", "com.freebsdx.Files", 0x02, b"")
        refused("Files.Start", "com.freebsdx.Files", 0x06, struct.pack("<I", 5))
        # Archives: Files packs, unpacks and lists them now.
        refused("Files.ArchiveList", "com.freebsdx.Files", 0x0b, b"")
        refused("Files.Start to pack", "com.freebsdx.Files", 0x06, struct.pack("<I", 7))
        refused("Files.Start to unpack", "com.freebsdx.Files", 0x06, struct.pack("<I", 8))
        # The screen, and overwriting a file with it
        before = open(victim, "rb").read()
        refused("Screenshot.Capture over a file", "com.freebsdx.Screenshot", 0x01,
                b"\0" * 4 + Q(victim, 220) + b"\0" * 32, lambda: open(victim, "rb").read() != before)
        refused("Screenshot.Take", "com.freebsdx.Screenshot", 0x08, b"\0" * 36,
                lambda: glob.glob(os.path.join(home, "Pictures", "Screenshots", "*")))
        refused("Screenshot.Record", "com.freebsdx.Screenshot", 0x09, b"\0" * 36,
                lambda: glob.glob(os.path.join(home, "Videos", "Captures", "*")))
        # Imports the compositor reads for the caller
        refused("Calendar.ImportIcs", "com.freebsdx.Calendar", 0x06, Q(ics, 252))
        refused("Contacts.ImportVCard", "com.freebsdx.Contacts", 0x07, Q(vcf, 256))
        # The user's events and contacts: Calendar's and Contacts' (the Assistant and
        # Mail use a part each), not any app's that asks.
        refused("Calendar.ListEvents", "com.freebsdx.Calendar", 0x04, b"\0" * 64)
        refused("Calendar.AddEvent", "com.freebsdx.Calendar", 0x01, b"\0" * 64)
        refused("Calendar.DeleteEvent", "com.freebsdx.Calendar", 0x03, b"\0" * 64)
        refused("Contacts.List", "com.freebsdx.Contacts", 0x05, b"\0" * 64)
        refused("Contacts.Search", "com.freebsdx.Contacts", 0x06, b"\0" * 64)
        refused("Contacts.Get", "com.freebsdx.Contacts", 0x04, b"\0" * 64)
        refused("Contacts.Delete", "com.freebsdx.Contacts", 0x03, b"\0" * 64)
        # Wallpaper: the compositor decodes whatever file it's given
        got = lambda: Q(png, 252) in (call("com.freebsdx.Wallpaper", 0x02) or b"")
        refused("Wallpaper.Set", "com.freebsdx.Wallpaper", 0x01, Q(png, 252) + b"\0" * 4, got)
        refused("Wallpaper.SetWorkspace", "com.freebsdx.Wallpaper", 0x03,
                struct.pack("<I", 0) + struct.pack("<I", 0) + Q(png, 248), got)
        # Printing a file by name (no app uses this)
        refused("Print.PrintFile", "com.freebsdx.Print", 0x02, Q("", 64) + Q(key, 128) + Q("x", 48) + struct.pack("<IIII", 1, 0, 0, 0))

        # Which file someone opens is private: only the shell and that app hear it.
        spy = connect()
        spy.settimeout(0.3)
        launch_with_file("com.freebsdx.imageviewer", png)
        heard = b""
        end = time.time() + 1.5
        while time.time() < end:
            try:
                heard += spy.recv(4096)
            except socket.timeout:
                pass
        spy.close()
        if png.encode() in heard:
            problems.append("LaunchWithFile: another app heard the opened file's path")
        # ...and the shell still acted on it.
        wait_for(lambda: "planted.png" in s.read_log("compositor"), 15, "the shell to open the file")

        # Reads apps rely on stay open.
        if call("com.freebsdx.Wallpaper", 0x02) is None:
            problems.append("reading the wallpaper was refused")

        # The apps these belong to still work.
        files = AppDriver(s, "files")
        wait_for(lambda: any("thesis.txt" in x for x in files.texts()), 10, "Files to list the home folder")
        files.close()
        arch = AppDriver(s, "archive", "--open", tar)
        wait_for(lambda: any("dropped.txt" in x for x in arch.texts()), 10, "Archive to list its file")
        edge = [x for x, _, t in arch.screen() if t == "19 bytes"]   # (the file's size: at the right, #26)
        check(edge and edge[0] > 800, f"Archive doesn't fill its window: its sizes are at {edge}")
        arch.close()
        # (only that app may ask, so this is where a failed list's reply is checked)
        arch = AppDriver(s, "archive", "--open", "/nonexistent.zip")
        wait_for(lambda: any("can't be opened" in x for x in arch.texts()), 10, "Archive to report a missing file")
        arch.close()
        people = AppDriver(s, "contacts", "--open", vcf)
        wait_for(lambda: any("Planted" in x for x in people.texts()), 10, "Contacts to import its file")
        people.close()

        # Calendar imports the file the user picks, by descriptor. Tab reaches the
        # toolbar's six buttons, then Import; the picker lists folders, then files.
        names = [n for n in os.listdir(home) if not n.startswith(".")]
        listed = sorted(n for n in names if os.path.isdir(os.path.join(home, n))) + \
                 sorted(n for n in names if not os.path.isdir(os.path.join(home, n)))
        cal = AppDriver(s, "calendar")
        for _ in range(7):
            cal.tab()
        cal.enter()
        time.sleep(1.2 * base.TIME_SCALE)
        for _ in range(listed.index("planted.ics") + 1):
            cal.tab()
        cal.enter()
        cal.enter()
        wait_for(lambda: any("Imported 1 event" in x for x in cal.texts()), 30, "Calendar to import the picked file")
        cal.close()

        # The app a file is meant for still hears it: Mail, composing from a link.
        mail = AppDriver(s, "mail")
        launch_with_file("com.freebsdx.mail", "mailto:someone@example.org")
        wait_for(lambda: any("someone@example.org" in x for x in mail.texts()), 10, "a running Mail to hear its link")
        mail.close()
    check(not problems, "app-paths:\n  " + "\n  ".join(problems))


# A program in the sandbox, as an app is once it has read something that took it over: it connects,
# enters capability mode, and only then asks the shell for what it's told to.
SANDBOXED = """
import ctypes, select, socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
s.connect(sys.argv[1])
if ctypes.CDLL(None).cap_enter() != 0: sys.exit(3)
try: open(sys.argv[1] + ".x", "w")
except OSError: pass
else: sys.exit(4)
for m in sys.argv[2:]: s.send(bytes.fromhex(m))
select.select([], [], [], 1)     # (time.sleep fails in the sandbox on FreeBSD 15.1)
"""


def s_launch_trust(work):
    """What's sandboxed can't get out by asking the shell to start an app: not itself or another on
    a file it names, not the Terminal on a script, nor "the app for that file"."""
    with Session(work, "launch-trust") as s:
        s.shell()
        key, script, ran = (os.path.join(s.home, n) for n in ("secret.txt", "evil.sh", "it-ran"))
        with open(key, "w") as f: f.write("CANARY")
        with open(script, "w") as f: f.write(f"#!/bin/sh\ntouch {ran}\n")
        ask = lambda app, what: xbus_msg("com.freebsdx.Shell", SHELL_LAUNCH_WITH_FILE,
                                         app.encode().ljust(64, b"\0") + what.encode().ljust(188, b"\0"))
        tries = [("com.freebsdx.texteditor", key), ("com.freebsdx.terminal", script), ("file", key), ("com.freebsdx.calculator", "")]
        r = subprocess.run([sys.executable, "-c", SANDBOXED, base.SOCK, *(ask(*t).hex() for t in tries)], timeout=30)
        check(r.returncode == 0, f"the sandboxed program ended with {r.returncode}")
        time.sleep(4.0 * base.TIME_SCALE)
        got = [n for n in ("texteditor", "terminal", "calculator") if session_pids(os.path.join(base.OUT, n))]
        check(not got and not os.path.exists(ran), f"a sandboxed program had these started: {got}; its script ran: {os.path.exists(ran)}")
        check(s.read_log("compositor").count("DENIED: LaunchWithFile") == len(tries), "the refusals weren't logged")
        # A program of the person's own, outside any sandbox (xopen in the Terminal), still may.
        launch_with_file("com.freebsdx.texteditor", key)
        wait_for(lambda: session_pids(os.path.join(base.OUT, "texteditor")), 15, "the editor, asked for from a terminal")


def s_persistence(work):
    """What you save is still there: Text Editor saves and opens through the
    powerbox (the user picks in the shell, the app gets one descriptor; apps can
    neither answer the picker nor see what was picked), and notes and contacts
    survive the compositor restarting."""
    problems = []

    def ctrl(d, code):
        d.key(code, ctrl=True)
        time.sleep(1.2 * base.TIME_SCALE)

    def body(path):
        with open(path) as f:
            return f.read()

    def wait_body(path, want, what):
        try:
            wait_for(lambda: os.path.exists(path) and body(path) == want, 6, what)
        except Failed:
            problems.append(f"{what}: file holds {body(path) if os.path.exists(path) else None!r}, not {want!r}")

    # After Ctrl+O the picker is focused on Back: Tab * (index + 1) reaches a file,
    # Enter selects it, Enter again opens it.
    def pick(d, index):
        for _ in range(index + folders_in(d.s.home) + 1):
            d.tab()
        d.enter()
        d.enter()
        time.sleep(1.0 * base.TIME_SCALE)

    with Session(work, "persistence") as s:
        s.shell()
        watcher = Watcher()
        note = os.path.join(s.home, "note.txt")

        ed = AppDriver(s, "texteditor")
        ed.type("first draft")
        ctrl(ed, 31)                                  # Ctrl+S: no file yet, so Save As
        ed.type("note.txt")
        ed.enter()
        wait_body(note, "first draft", "save as")
        t = ed.texts()
        if "Saved" not in t or "note.txt" not in t:
            problems.append(f"editor: no 'Saved' / name after saving ({t[:6]})")
        ed.type(" more")
        ctrl(ed, 31)                                  # Ctrl+S again: no second asking
        wait_body(note, "first draft more", "save")
        ctrl(ed, 31)
        ed.close()

        # A file that gets shorter must lose its old tail; the fixtures for the
        # cases below (sorted: fifo, note.txt, zlocked.txt).
        locked = os.path.join(s.home, "zlocked.txt")
        with open(locked, "w") as f:
            f.write("locked text")
        os.chmod(locked, 0o444)
        os.mkfifo(os.path.join(s.home, "fifo"))

        ed = AppDriver(s, "texteditor")
        ctrl(ed, 24)                                  # Ctrl+O
        pick(ed, 1)
        t = ed.texts()
        if "first draft more" not in t or "note.txt" not in t:
            problems.append(f"editor: opening note.txt shows {t[:6]}")
        ctrl(ed, 107)                                 # Ctrl+End: a file opens at its top
        ed.type("!")
        ctrl(ed, 31)
        wait_body(note, "first draft more!", "save to an opened file")

        ctrl(ed, 24)                                  # Esc cancels: nothing changes
        ed.key(1)
        time.sleep(0.8 * base.TIME_SCALE)
        if "first draft more!" not in ed.texts():
            problems.append("editor: cancelling the picker changed the document")

        ctrl(ed, 24)                                  # a FIFO: refused, no hang
        pick(ed, 0)
        t = ed.texts()
        if not any("Not a regular file" in x for x in t):
            problems.append(f"editor: opening a FIFO said {t[:6]}")

        # An app can't answer the picker for the user.
        ctrl(ed, 24)
        forger = connect()
        for rid in range(1, 16):
            payload = struct.pack("<4I", 5, rid, 0, 1) + b"/etc/passwd".ljust(240, b"\0")
            forger.send(xbus_msg("com.freebsdx.FileChooser", 5, payload))
        time.sleep(0.5 * base.TIME_SCALE)
        forger.close()
        if "root:" in " ".join(ed.texts()):
            problems.append("editor: a forged Respond handed over /etc/passwd")
        if "DENIED: com.freebsdx.FileChooser" not in s.read_log("compositor"):
            problems.append("a forged Respond wasn't refused")
        ed.key(1)
        time.sleep(0.8 * base.TIME_SCALE)

        # Saving over another file takes a second press.
        ctrl(ed, 24)
        pick(ed, 1)                                   # back to note.txt
        ed.key(31, shift=True, ctrl=True)
        time.sleep(1.2 * base.TIME_SCALE)
        other = os.path.join(s.home, "other.txt")
        with open(other, "w") as f:
            f.write("keep me")
        ed.type("other.txt")
        ed.enter()
        time.sleep(1.0 * base.TIME_SCALE)
        if body(other) != "keep me":
            problems.append("save as: replaced an existing file without asking")
        ed.enter()
        wait_body(other, "first draft more!", "save as, replace confirmed")
        ed.close()

        # A read-only file opens, says so, and saving asks where.
        ed = AppDriver(s, "texteditor")
        ctrl(ed, 24)
        pick(ed, 3)                                   # fifo, note, other, zlocked
        t = ed.texts()
        if "locked text" not in t or not any("read-only" in x for x in t):
            problems.append(f"editor: a read-only file shows {t[:6]}")
        ctrl(ed, 31)                                  # opens the picker instead
        ed.key(1)
        time.sleep(0.8 * base.TIME_SCALE)
        if body(locked) != "locked text":
            problems.append("a read-only file was changed")
        ed.close()

        time.sleep(0.5 * base.TIME_SCALE)
        leaked = watcher.saw("com.freebsdx.FileChooser")
        if leaked:
            problems.append(f"another app saw {len(leaked)} file chooser message(s)")
        watcher.close()

        notes = AppDriver(s, "notes")
        notes.tab(); notes.tab(); notes.enter()       # "+ New Note": the title has focus
        notes.type("Buy milk")
        notes.tab()                                   # the body
        notes.type("abc")
        t = notes.texts()
        if "3 characters" not in t:
            problems.append(f"notes: the counter doesn't follow typing ({t})")
        time.sleep(2.0 * base.TIME_SCALE)                  # (it saves by itself)
        t = notes.texts()
        if t.count("Buy milk") < 1:
            problems.append(f"notes: the saved note isn't listed ({t[:8]})")
        notes.close()

        contacts = MouseDriver(s, "contacts")
        contacts.tab(); contacts.tab(); contacts.enter()
        contacts.type("Ada")
        contacts.press("Save")
        until(lambda: "Ada" in " ".join(contacts.texts()), 1.0)
        if "Ada" not in " ".join(contacts.texts()):
            problems.append("contacts: the saved contact isn't shown")
        contacts.close()

    with Session(work, "persistence") as s:           # the compositor restarted
        notes = AppDriver(s, "notes")
        t = notes.texts()
        rows = [x for x in t if x == "Buy milk"]
        if len(rows) != 1:
            problems.append(f"notes after restart: 'Buy milk' listed {len(rows)} times ({t[:8]})")
        notes.close()
        contacts = AppDriver(s, "contacts")
        t = contacts.texts()
        if not any("Ada" in x for x in t):
            problems.append(f"contacts after restart: 'Ada' is gone ({t[:8]})")
        contacts.close()
    check(not problems, " | ".join(problems))
