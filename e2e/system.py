"""Power, sleep, idle and the system's own tools."""

import array
import contextlib
import errno
import types
from unittest import mock
from . import base
from .base import *  # the plumbing, and the modules it imports
from .audits import processor_seconds
from .fakes import FakePasswords, FakePrinter


def s_sleep(work):
    """Sleep from Settings' Sleep button: it locks, a locked frame is shown,
    and only then is the suspend asked for, once (a headless run only says it
    would be). Untrusted clients can't ask at all (see gates); Settings can.
    The button is reached the way a keyboard user does, Tab by Tab, with the
    screen reader saying where focus is."""
    asked = "[Sleep] suspend (headless: not done)"
    spoken_log = os.path.join(work, "sleep.spoken")
    sess = Session(work, "sleep", config="a11y.screen_reader=1\n")
    sess.start("compositor", [os.path.join(base.OUT, "freebsdx"), "--headless"], FBX_READER_LOG=spoken_log)
    try:
        wait_for(lambda: os.path.exists(SOCK), 15, "the compositor socket")
        time.sleep(1.0)
        settings = sess.start("settings", [os.path.join(base.OUT, "settings_app"), "--open", "power"], FBX_UI_DUMP="1")
        spoken = lambda: open(spoken_log).read().splitlines() if os.path.exists(spoken_log) else []
        wait_for(lambda: "Settings, window" in spoken(), 15, "the window announcement")
        time.sleep(0.5 * base.TIME_SCALE)
        c = connect()
        def press(code):
            for state in (1, 0):
                c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, 0, 0)))
                time.sleep(0.03)
        for _ in range(150):
            press(15)                       # Tab
            time.sleep(0.12 * base.TIME_SCALE)
            if spoken() and spoken()[-1] == "Sleep, button":
                break
        check(spoken() and spoken()[-1] == "Sleep, button", f"Tab never reached Sleep: {spoken()[-3:]}")
        check(asked not in sess.read_log("compositor"), "it suspended before Sleep was pressed")
        # Focus scrolled it into view: the button is far down a long page.
        before = sess.read_log("settings").count("[ui-dump] end")
        os.kill(settings.pid, signal.SIGUSR1)
        wait_for(lambda: sess.read_log("settings").count("[ui-dump] end") > before, 5, "Settings' screen")
        shown = sess.read_log("settings").rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
        size = re.search(r"\[ui-dump\] window (\d+)x(\d+)", shown)
        ys = [int(m.group(1)) for m in re.finditer(r"^\[ui-dump\] -?\d+,(-?\d+) Sleep$", shown, re.M)]
        check(size and ys and 0 <= ys[0] < int(size.group(2)) - 20,
              f"the focused Sleep button is out of sight: y={ys}, window {size.group(0)[10:] if size else '?'}")
        press(28)                           # Enter
        c.close()
        wait_for(lambda: asked in sess.read_log("compositor"), 10, "the suspend to be asked for")
        log = sess.read_log("compositor")
        check("locked screen shown" in log, "it suspended without a locked frame shown")
        locked = log.find("[event] Screen locked (before sleep)")
        check(0 <= locked < log.find(asked), "it didn't lock before it suspended")
        # The log says so once each, in the form `xlog --events` finds (ROADMAP 4).
        check(log.count("[event] Desktop started (") == 1, "no single 'Desktop started' event")
        check(0 <= log.find("[event] Going to sleep (") < log.find(asked), "no 'Going to sleep' event before the suspend")
        wait_for(lambda: "[LockService] Lock screen registered." in sess.read_log("compositor"), 10, "the lock screen")
        time.sleep(1.0)
        check(sess.read_log("compositor").count(asked) == 1, "it asked to suspend more than once")
    finally:
        sess.__exit__(None, None, None)
    check("[event] Desktop stopped" in sess.read_log("compositor"), "no 'Desktop stopped' event at the end")


def s_power(work):
    """Settings' Restart and Shut Down ask first, and Cancel means no. (Headless:
    the compositor only says what it would have done.)"""
    with Session(work, "power") as s:
        st = AppDriver(s, "settings_app", "--open", "power")
        ptr = Pointer()
        ptr.to(960, 540)
        time.sleep(0.5)
        st.screen()
        m = re.findall(r"\[ui-dump\] pointer (\d+),(\d+)", s.read_log("settings_app"))
        ox, oy = 960 - int(m[-1][0]), 540 - int(m[-1][1])
        def find(label, bottom=700):
            # ("Shut Down" is also a choice for when the lid closes, higher up: the lowest)
            return sorted(((x, y) for x, y, t in st.screen() if t == label and 100 < y < bottom), key=lambda p: -p[1])
        def press(label):
            hits = find(label)
            check(hits, f"no {label} button in view")
            if hits:
                ptr.click(ox + hits[0][0] + 10, oy + hits[0][1] + 8)
                time.sleep(0.3)
        for _ in range(40):
            if find("Restart", 620):     # (room for the question under it)
                break
            ptr.wheel(960, 540, WHEEL_NOTCH)
        done = lambda what: s.read_log("compositor").count(f"headless: not {what}")
        for button, yes, what in (("Restart", "Restart Now", "restarting"), ("Shut Down", "Shut Down Now", "powering off")):
            press(button)
            until(lambda: find(yes), 5)
            check(find(yes), f"{button} didn't ask")
            press("Cancel")
            until(lambda: not find(yes), 5)
            check(not find(yes), "Cancel left the question there")
            check(done(what) == 0, f"{button} went ahead without a yes")
            press(button)
            until(lambda: find(yes), 5)
            press(yes)
            wait_for(lambda: done(what) == 1, 5, f"{yes} to be asked for")
        ptr.close()
        st.close()


def s_battery(work):
    """A laptop's battery, made up (FBX_TEST_BATTERY): the time left and to full are
    told; 20% and 10% are noticed, and at 10% Battery Saver goes on, then off again
    when it's plugged in; nearly empty and still unplugged, it says so and, after the
    grace (3 s here, a minute for real), locks and sleeps, once; plugged in in time,
    it stays awake. Each step is an [event] line."""
    asked = "[Sleep] suspend (headless: not done)"
    batt = os.path.join(work, "battery.txt")
    kept = data_of(os.path.join(work, "battery", "home"), "desktop", "notifications")
    def battery(on_ac, percent, bits, rate, remaining, full=33000):
        with open(batt + ".new", "w") as f:
            f.write(f"{on_ac} {percent} {bits} {rate} {remaining} {full}\n")
        os.replace(batt + ".new", batt)
    def state():
        r = call("com.freebsdx.Power", 0x01)
        check(r is not None, "no reply to GetPowerState")
        return struct.unpack("<IIIIII", r[44:68])   # on_ac, life, state, left, to full, critical
    notices = lambda: re.findall(r"^(?:title|message)=(.*)$", open(kept).read(), re.M) if os.path.exists(kept) else []
    battery(0, 15, 1, 8000, 20000)                  # 20 Wh at 8 W: 2 h 30 min
    # The person's own: Performance (0), locking after 20 minutes, the screen at 90%, and 60% on battery.
    settings = os.path.join(work, "battery", "home", ".config", "freebsd-x", "config")
    def own():
        have = dict(line.split("=", 1) for line in open(settings).read().splitlines() if "=" in line)
        return tuple(have.get(k) for k in ("power.profile", "screenlock.enabled", "screenlock.timeout", "backlight.level", "backlight.level.battery"))
    in_use = lambda: (struct.unpack("<I", call("com.freebsdx.PowerProfile", 1)[44:48])[0],
                      struct.unpack("<I", call("com.freebsdx.Lock", 5)[44:48])[0],
                      struct.unpack("<I", call("com.freebsdx.Backlight", 1)[44:48])[0])
    sess = Session(work, "battery", config="power.profile=0\nscreenlock.enabled=1\nscreenlock.timeout=1200\n"
                   "backlight.level=90\nbacklight.level.battery=60\n")
    sess.start("compositor", [os.path.join(base.OUT, "freebsdx"), "--headless"],
               FBX_TEST_BATTERY=batt, FBX_TEST_BATTERY_GRACE="3")
    try:
        wait_for(lambda: os.path.exists(SOCK), 15, "the compositor socket")
        time.sleep(1.0)
        sess.shell()
        st = state()
        check(st[:4] == (0, 15, 0, 150) and st[5] == 0, f"on battery at 15%: {st}")
        wait_for(lambda: "Battery low: 15%" in notices(), 10, "the 20% notice")
        xshell = lambda: sess.read_log("xshell")
        battery(0, 9, 1, 8000, 3000)
        wait_for(lambda: "[event] Battery Saver on: battery at 9%" in xshell(), 10, "Battery Saver on at 10%")
        wait_for(lambda: "Battery low: 9%" in notices(), 10, "the 10% notice")
        check("Battery Saver is on. Plug in soon." in notices(), f"the 10% notice: {notices()}")
        # Saving: the slow profile, locking after a minute. Not in the person's settings, which
        # the next start goes by (the battery may run out now).
        wait_for(lambda: in_use() == (2, 60, 30), 10, "Battery Saver's profile, lock time and brightness")
        time.sleep(1.0)
        check(own() == ("0", "1", "1200", "90", "60"), f"Battery Saver changed the person's own settings: {own()}")
        battery(1, 9, 2, 20000, 3000)               # charging: 30 Wh to go at 20 W, 1 h 30 min
        wait_for(lambda: "[event] Plugged in (battery 9%)" in sess.read_log("compositor"), 10, "the plug-in event")
        wait_for(lambda: "[event] Battery Saver off: plugged in" in xshell(), 10, "Battery Saver off when plugged in")
        wait_for(lambda: in_use() == (0, 1200, 90), 10, "the person's own profile, lock time and brightness again")
        check(own() == ("0", "1", "1200", "90", "60"), f"the person's own settings after Battery Saver: {own()}")
        st = state()
        check(st[:3] == (1, 9, 1) and st[4] == 90, f"charging: {st}")
        # Nearly empty, and plugged in before the grace is up: awake.
        battery(0, 4, 1, 8000, 1300)
        wait_for(lambda: "[event] [WARN] Battery nearly empty (4%): going to sleep in 3 s" in sess.read_log("compositor"), 10,
                 "the nearly-empty event")
        check(state()[5] == 1, "not told as critical")
        battery(1, 4, 2, 20000, 1300)
        time.sleep(5)
        check(asked not in sess.read_log("compositor"), "it slept though it was plugged in in time")
        # Nearly empty and left so: asleep, locked first, once.
        battery(0, 4, 5, 8000, 1300)                # discharging + the battery's own critical bit
        wait_for(lambda: asked in sess.read_log("compositor"), 15, "the sleep when nearly empty")
        log = sess.read_log("compositor")
        check("[event] [WARN] Battery nearly empty (4%), still unplugged: going to sleep" in log, "no event before it slept")
        locked = log.find("[event] Screen locked (before sleep)")
        check(0 <= locked < log.find(asked), "it didn't lock before it slept")
        check(any("goes to sleep in a minute" in n for n in notices()), f"the nearly-empty notice: {notices()}")
        time.sleep(1.0)
        check(sess.read_log("compositor").count(asked) == 1, "it asked to sleep more than once")
    finally:
        sess.__exit__(None, None, None)
    # A desktop with no battery says none, and is never "nearly empty".
    battery(1, 100, 7, 0, 0)
    sess = Session(work, "no-battery")
    sess.start("compositor", [os.path.join(base.OUT, "freebsdx"), "--headless"], FBX_TEST_BATTERY=batt)
    try:
        wait_for(lambda: os.path.exists(SOCK), 15, "the compositor socket")
        time.sleep(2.0)
        st = state()
        check(st[2] == 3 and st[5] == 0, f"no battery: {st}")
        check("Battery nearly empty" not in sess.read_log("compositor"), "a desktop was nearly empty")
    finally:
        sess.__exit__(None, None, None)


def s_disk_full(work):
    """The disk nearly full (made up: FBX_TEST_ROOM, the bytes left): told of once, before
    something can't be saved."""
    with mock.patch.dict(os.environ, FBX_TEST_ROOM=str(700 << 20)), Session(work, "disk-full") as s:
        d = MouseDriver(s, "xshell")
        wait_for(lambda: "The disk is nearly full" in d.texts(), 25, f"told of it: {d.texts()[-20:]}")
        check(any(t.startswith("700 MB is left.") for t in d.texts()), f"how much is left: {d.texts()[-20:]}")
        time.sleep(11 * base.TIME_SCALE)                          # (looked at again)
        n = s.read_log("compositor").count("MB left in the home folder")
        check(n == 1, f"said {n} times")


def s_power_each(work):
    """A laptop has its own screen-off, sleep and brightness for plugged in and on battery
    (FBX_TEST_BATTERY): the one in use follows the plug. Set never plugged in, the screen
    goes off and it sleeps only on battery; the brightness keys set the one for now, and
    each comes back with its plug. Settings shows a row for each (a desktop one)."""
    asked = "[Sleep] suspend (headless: not done)"
    batt = os.path.join(work, "power-each.txt")
    def battery(on_ac, bits=None):
        with open(batt + ".new", "w") as f:
            f.write(f"{on_ac} 60 {bits if bits is not None else (2 if on_ac else 1)} 8000 20000 33000\n")
        os.replace(batt + ".new", batt)
    def u32s(service, op, n, payload=b""):
        r = call(service, op, payload)
        check(r is not None, f"no reply from {service} {op}")
        return struct.unpack(f"<{n}I", r[44:44 + 4 * n])
    brightness = lambda: u32s("com.freebsdx.Backlight", 0x01, 1)[0]
    battery(1)
    config = ("screen.timeout_secs=0\nscreen.timeout_secs.battery=8\npower.sleep_after=0\npower.sleep_after.battery=12\n"
              "backlight.level=70\nscreenlock.enabled=0\n")
    sess = Session(work, "power-each", config=config)
    sess.start("compositor", [os.path.join(base.OUT, "freebsdx"), "--headless"], FBX_TEST_BATTERY=batt)
    try:
        wait_for(lambda: os.path.exists(SOCK), 15, "the compositor socket")
        time.sleep(1.5)
        log = lambda: sess.read_log("compositor")
        c = connect()
        def brighter(by):
            t = 28 if by > 0 else 29
            c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, t, abs(by), 0, 0, 0)))
        # Sleep: each told; plugged in, never, and the screen stays on.
        check(u32s("com.freebsdx.Power", 0x08, 4) == (0, 0, 0, 12), "the sleep settings, plugged in")
        check(brightness() == 70, f"the brightness at the start: {brightness()}")
        time.sleep(7)
        check(asked not in log() and "[event] Screen off" not in log(), "the screen went off or it slept, plugged in, set to never")
        # Unplugged: the brightness as it was.
        battery(0)
        wait_for(lambda: "[event] On battery (60%)" in log(), 10, "the unplug event")
        check(u32s("com.freebsdx.Power", 0x08, 4)[0] == 12, "sleep on battery")
        check(brightness() == 70, f"the brightness changed on the first unplug: {brightness()}")
        # The keys, on battery: that's the battery's. (A Shift first: idle counts from
        # the start, so the screen may be off by now, and then a key only wakes it.)
        for state in (1, 0):
            c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 42, state, 0, 0)))
        time.sleep(0.5)
        brighter(-40)
        wait_for(lambda: brightness() == 30, 10, "the brightness key on battery")
        # Plugged in: its own brightness back; unplugged again, the battery's.
        battery(1)
        wait_for(lambda: brightness() == 70, 10, "the plugged-in brightness back")
        check("Plugged in: brightness 70%" in log(), "not said")
        battery(0)
        wait_for(lambda: brightness() == 30, 10, "the on-battery brightness back")
        c.close()
        # Left alone on battery: the screen off (8 s), then asleep (12 s).
        wait_for(lambda: "[event] Screen off" in log() or "[event] Screen dimmed" in log(), 20, "the screen off on battery")
        wait_for(lambda: asked in log(), 20, "the sleep on battery")
        # Settings: a row for each, as set.
        st = AppDriver(sess, "settings_app", "--open", "power")
        texts = st.texts()
        for t in ("Sleep After, Plugged In", "Sleep After, On Battery"):
            check(t in texts, f"Settings' power page lacks {t!r}: {texts[:40]}")
        st.close()
    finally:
        sess.__exit__(None, None, None)
    # A desktop (no battery): one of each, named as before.
    battery(1, bits=7)
    sess = Session(work, "power-desktop", config="power.sleep_after=900\n")
    sess.start("compositor", [os.path.join(base.OUT, "freebsdx"), "--headless"], FBX_TEST_BATTERY=batt)
    try:
        wait_for(lambda: os.path.exists(SOCK), 15, "the compositor socket")
        time.sleep(1.5)
        st = AppDriver(sess, "settings_app", "--open", "power")
        wait_for(lambda: "Sleep After" in st.texts(), 10, "a desktop's Sleep After")
        texts = st.texts()
        check(not any("On Battery" in t or "Plugged In" in t for t in texts), f"a desktop shows two of each: {texts[:40]}")
        check("15 m" in texts, f"a desktop's Sleep After isn't as set: {texts[:40]}")
        st.close()
    finally:
        sess.__exit__(None, None, None)

def s_auto_sleep(work):
    """Settings > Sleep After: so long without input and the computer sleeps, once,
    not again and again until there is some. (Headless: it only says so.)"""
    asked = "[Sleep] suspend (headless: not done)"
    with Session(work, "auto-sleep", config="power.sleep_after=4\n") as s:
        s.shell()
        c = connect()
        def key():
            for state in (1, 0):
                c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 30, state, 0, 0)))
        before = s.read_log("compositor").count(asked)     # (it may have while the shell started)
        key()
        wait_for(lambda: s.read_log("compositor").count(asked) == before + 1, 20, "it to sleep")
        time.sleep(7)
        check(s.read_log("compositor").count(asked) == before + 1, "it slept again without any input")
        key()
        wait_for(lambda: s.read_log("compositor").count(asked) == before + 2, 20, "it to sleep after the next input")
        c.close()
    with Session(work, "no-sleep") as s:
        s.shell()
        time.sleep(6)
        check(asked not in s.read_log("compositor"), "it slept without being told to")


def s_microphone(work):
    """The microphone through the desktop (Audio OpenInput): an app the desktop doesn't
    know is refused it (status Denied, no stream), and can't choose which input
    everyone records from (SetDefaultSource is the user's, in Settings)."""
    A = "com.freebsdx.Audio"
    OPEN_INPUT, SET_DEFAULT_SOURCE = 0x0C, 0x0D
    DENIED = 2
    with Session(work, "microphone") as s:
        r = call(A, OPEN_INPUT, struct.pack("<II248x", 16000, 1))
        check(r is not None, "OpenInput wasn't answered")
        payload = struct.unpack(XBUS_FMT, r[:struct.calcsize(XBUS_FMT)])[4]
        status = struct.unpack_from("<I", payload)[0]
        check(status == DENIED, f"OpenInput from an unknown app: status {status}, not Denied")
        r = call(A, SET_DEFAULT_SOURCE, b"bt:000000000000".ljust(256, b"\0"))
        check(r is not None, "SetDefaultSource wasn't answered")
        # The Assistant's listen ended (no headset began it here): answered, nothing else.
        check(call(A, 0x0E) is not None, "VoiceRecognitionOff wasn't answered")


def s_sound_outputs(work):
    """Quick Settings' sound outputs are Audio's (as Settings shows them): every one, and
    one pressed becomes the output."""
    A = "com.freebsdx.Audio"
    LIST, GET = 0x03, 0x06

    def outputs():
        found, page = [], 0
        while page < 16:
            r = call(A, LIST, struct.pack("<I", page))
            check(r is not None, "ListSinks wasn't answered")
            payload = struct.unpack(XBUS_FMT, r[:struct.calcsize(XBUS_FMT)])[4]
            _, total, more, valid = struct.unpack_from("<IIII", payload)
            if not valid:
                break
            name = payload[16:56].split(b"\0")[0].decode()
            path = payload[56:72].split(b"\0")[0].decode()
            kind = struct.unpack_from("<I", payload, 80)[0]
            found.append((name, path, kind))
            if not more:
                break
            page += 1
        return found

    def sink():
        r = call(A, GET)
        payload = struct.unpack(XBUS_FMT, r[:struct.calcsize(XBUS_FMT)])[4]
        return payload[8:24].split(b"\0")[0].decode()

    # Each by what it is: its icon (audio_device_icon.h, by AudioDeviceKind), then a
    # name a person would use ("Speakers", "Headphones"), not the driver's words. (The
    # screen's text gives an icon as its emoji, icons.h.)
    VOLUME, HEADPHONES, PLUG, MONITOR, LINK = "\U0001F50A", "\U0001F3A7", "\U0001F50C", "\U0001F5A5", "\U0001F517"
    ICONS = {0: VOLUME, 1: VOLUME, 2: HEADPHONES, 3: PLUG, 4: MONITOR, 5: LINK, 6: HEADPHONES}

    with Session(work, "sound-outputs") as s:
        d = MouseDriver(s, "xshell")
        outs = outputs()
        check(outs, "Audio lists no outputs")
        for name, _, _ in outs:
            check("Analog" not in name, f"{name!r}: the driver's words, not what it is")
        labels = [f"{ICONS.get(kind, VOLUME)}  {name}" for name, _, kind in outs]
        d.press("\U0001F50A")                             # the sound icon: the outputs
        for label in labels:
            wait_for(lambda: label in d.texts(), 5, f"{label!r} in Quick Settings: {d.texts()[:40]}")
        if len(outs) > 1:
            (name, path, _), label = outs[-1], labels[-1]
            d.press(label)
            wait_for(lambda: sink() == path, 3, f"{name} pressed: the output is {sink()!r}, not {path}")


def s_volume(work):
    """The volume follows the sliders: the shell's (it sends 0xFF for "leave mute as
    it is") and Settings' (0xFFFFFFFF) both change the level, neither mutes or
    toggles; turning it up unmutes; muted, the level to come back to is kept; the
    mute key toggles."""
    A = "com.freebsdx.Audio"
    GET, SET, MUTE = 0x06, 0x07, 0x0A
    AUDIO_MUTE_KEY = 34

    def state():
        r = call(A, GET)
        check(r is not None, "GetVolume wasn't answered")
        payload = struct.unpack(XBUS_FMT, r[:struct.calcsize(XBUS_FMT)])[4]
        return struct.unpack_from("<II", payload)   # (volume, muted)

    def set_volume(level, muted):
        check(call(A, SET, struct.pack("<II248x", level, muted)) is not None, "SetVolume wasn't answered")

    def expect(want, what):
        wait_for(lambda: state() == want, 3, f"{what}: {want}, not {state()}")

    with Session(work, "volume") as s:
        LEAVE_SHELL, LEAVE_SETTINGS = 0xFF, 0xFFFFFFFF
        set_volume(40, 0)
        expect((40, 0), "set to 40")
        # The output can only be one there is: not a file, which the desktop's mixer
        # would have written the sound into.
        def sink():
            r = call(A, GET)
            payload = struct.unpack(XBUS_FMT, r[:struct.calcsize(XBUS_FMT)])[4]
            return payload[8:24].split(b"\0")[0].decode()
        before = sink()
        fd, target = tempfile.mkstemp(prefix="fs", dir="/tmp")   # (15 characters: it fits)
        os.close(fd)
        check(len(target) <= 15, f"{target} doesn't fit")
        check(call(A, 0x05, target.encode().ljust(256, b"\0")) is not None, "SetDefaultSink wasn't answered")
        time.sleep(0.5 * base.TIME_SCALE)
        check(sink() == before, f"the output became {sink()!r}")
        written = os.path.getsize(target)
        os.unlink(target)
        check(written == 0, "sound was written into a file")
        set_volume(65, LEAVE_SHELL)                          # the shell's slider
        expect((65, 0), "the shell's slider")
        set_volume(30, LEAVE_SETTINGS)                       # Settings' slider
        expect((30, 0), "Settings' slider")
        set_volume(55, LEAVE_SETTINGS)                       # again: it doesn't toggle
        expect((55, 0), "Settings' slider, twice")
        set_volume(LEAVE_SETTINGS, 1)                        # Settings' mute switch
        expect((55, 1), "muted, the level kept")
        set_volume(LEAVE_SETTINGS, LEAVE_SETTINGS)           # nothing to change
        expect((55, 1), "a request that changes nothing")
        set_volume(70, LEAVE_SHELL)                          # turned up: heard again
        expect((70, 0), "turned up while muted")
        check(call(A, MUTE, struct.pack("<II248x", 0, 0)) is not None, "Mute wasn't answered")
        expect((70, 1), "the Mute call")
        keys = connect()
        keys.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, AUDIO_MUTE_KEY, 0, 0, 0, 0)))
        expect((70, 0), "the mute key")
        keys.close()


class ExtraOutput:
    """Stands between an app and the desktop, and lists one output more than there is: chosen,
    the desktop's sound service refuses it, as it does one that was just unplugged. All else
    goes through as it is, file descriptors too."""
    NAME, PATH = "Unplugged Speakers", "/dev/dsp99"
    AUDIO, LIST = b"com.freebsdx.Audio", 0x03

    def __init__(self):
        self.path = base.SOCK + ".between"
        self.listening = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.listening.bind(self.path)
        self.listening.listen(4)
        self.ends = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                app, _ = self.listening.accept()
            except OSError:
                return
            desktop = connect()
            for end in (app, desktop):
                for buffer in (socket.SO_SNDBUF, socket.SO_RCVBUF):
                    end.setsockopt(socket.SOL_SOCKET, buffer, 1 << 20)
            self.ends += [app, desktop]
            threading.Thread(target=self._pass, args=(app, desktop, lambda d: d), daemon=True).start()
            threading.Thread(target=self._pass, args=(desktop, app, self._list), daemon=True).start()

    def _pass(self, a, b, change):
        try:
            whole, fds = b"", array.array("i")
            while True:
                # A long message can come in parts, the last one marked (MSG_EOR): passed on whole,
                # and marked again, or those sent close together run into one.
                part, extra, flags, _ = a.recvmsg(1 << 18, socket.CMSG_SPACE(16 * 4))
                if not part:
                    break
                whole += part
                for level, kind, data in extra:
                    if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                        fds.frombytes(data[:len(data) - len(data) % 4])
                if not flags & socket.MSG_EOR:
                    continue
                b.sendmsg([change(whole)], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, fds)] if fds else [], socket.MSG_EOR)
                for fd in fds:
                    os.close(fd)
                whole, fds = b"", array.array("i")
        except OSError:
            pass
        for end in (a, b):              # one gone: so is the other
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _list(self, data):
        size = struct.calcsize(XBUS_FMT)
        if len(data) != size:
            return data
        magic, tid, service, opcode, payload = struct.unpack(XBUS_FMT, data)
        if magic != XBUS_MAGIC or service.split(b"\0")[0] != self.AUDIO or opcode != self.LIST:
            return data
        page, total, more, valid = struct.unpack_from("<IIII", payload)
        if valid:
            head, rest = (page, total + 1, 1, 1), payload[16:]
        elif page == total:
            head = (page, total + 1, 0, 1)
            rest = struct.pack("<40s16sIII", self.NAME.encode(), self.PATH.encode(), 0, 2, 1)
        else:
            return data
        return struct.pack(XBUS_FMT, magic, tid, service, opcode, struct.pack("<IIII", *head) + rest)

    def close(self):
        self.listening.close()
        for end in self.ends:
            end.close()
        os.unlink(self.path)


def s_power_saver_lent(work):
    """On battery a balanced computer saves power, until it's plugged in again. Settings, open
    or opened meanwhile, shows it and leaves it at that: it sent it back, which made it the
    user's own choice, kept for good. One pressed there is, and stays."""
    batt, S = os.path.join(work, "power-saver-lent.txt"), "com.freebsdx.PowerProfile"
    def plugged(on_ac):
        with open(batt + ".new", "w") as f:
            f.write(f"{on_ac} 80 {2 if on_ac else 1} 8000 26000 33000\n")
        os.replace(batt + ".new", batt)
    def profile():
        r = call(S, 0x01)
        check(r is not None, "no reply to GetProfile")
        return ("Performance", "Balanced", "Power-Saver", "Emergency")[struct.unpack("<I", r[44:48])[0]]
    plugged(1)
    with mock.patch.dict(os.environ, FBX_TEST_BATTERY=batt), Session(work, "power-saver-lent") as s:
        check(profile() == "Balanced", f"at first it's {profile()}")
        for when in ("open", "opened on battery"):
            if when == "open":
                st = MouseDriver(s, "settings_app", "--open", "profiles")
                time.sleep(1.0 * base.TIME_SCALE)
            plugged(0)
            wait_for(lambda: profile() == "Power-Saver", 10, "it to save power on battery")
            if when != "open":
                st = MouseDriver(s, "settings_app", "--open", "profiles")
            time.sleep(1.5 * base.TIME_SCALE)
            plugged(1)
            time.sleep(3.0 * base.TIME_SCALE)
            wait_for(lambda: profile() == "Balanced", 6, f"it to be Balanced again, plugged in (Settings {when}): {profile()}")
            if when == "open":
                st.close()
        st.reveal("CPU Power Profile")
        st.press("Performance")
        wait_for(lambda: profile() == "Performance", 5, "Performance, pressed in Settings")
        plugged(0)
        time.sleep(3.0 * base.TIME_SCALE)
        check(profile() == "Performance", f"what was chosen didn't stay on battery: {profile()}")
        st.close()


def s_look_elsewhere(work):
    """Settings' Appearance page, with the look changed elsewhere while it's open (quick
    settings, a wallpaper that changes by itself): it shows it, and changing one thing leaves
    the others: the accent put the old mode back, and the fit the old picture. And a picture
    chosen in the picker is the wallpaper, or its folder the one it changes in: neither did
    anything (the answer has the desktop's number for the request, not the app's)."""
    THEME, WALL = "com.freebsdx.Theme", "com.freebsdx.Wallpaper"
    payload = lambda r: r[44:]
    with Session(work, "look-elsewhere") as s, contextlib.closing(connect()) as shell:
        shell.settimeout(5)
        shell.send(render_msg(999, SHELL_SURFACE_CREATED), socket.MSG_EOR)      # (the shell: it may)
        time.sleep(0.5)
        def tell(service, opcode, what):
            shell.send(xbus_msg(service, opcode, what.ljust(256, b"\0")), socket.MSG_EOR)
        theme = lambda: struct.unpack_from("<II", payload(call(THEME, 0x01)))
        def wallpaper():
            p = payload(call(WALL, 0x02))
            return p[:252].split(b"\0")[0].decode(), struct.unpack_from("<I", p, 252)[0]
        first, second = (os.path.join(work, f"{n}.png") for n in ("first", "second"))
        tell(THEME, 0x02, struct.pack("<II", 0, 0))
        tell(WALL, 0x01, struct.pack("<252sI", first.encode(), 1))
        wait_for(lambda: theme() == (0, 0) and wallpaper() == (first, 1), 5, "a light, blue desktop with a picture")

        st = MouseDriver(s, "settings_app", "--open", "darkmode")
        value = lambda kind, name: next((c[5] for c in controls(st) if c[4] == kind and c[6] == name), None)
        wait_for(lambda: value("Switch", "Dark Mode") == "off", 8, f"Dark Mode's switch: {controls(st)[:30]}")
        tell(THEME, 0x02, struct.pack("<II", 1, 0))
        wait_for(lambda: value("Switch", "Dark Mode") == "on", 5, "dark mode, turned on elsewhere, to show")
        st.press("Purple")
        wait_for(lambda: theme()[1] == 1, 5, f"purple: {theme()}")
        check(theme() == (1, 1), "another accent turned dark mode off")

        other = connect()                                      # (a program that hears of it: with no question's number on it)
        time.sleep(0.3 * base.TIME_SCALE)
        tell(WALL, 0x01, struct.pack("<252sI", second.encode(), 1))
        wait_for(lambda: wallpaper() == (second, 1), 5, "the next picture")
        heard = []
        other.settimeout(3 * base.TIME_SCALE)
        while not heard:
            try:
                data = other.recv(65536)
            except OSError:
                break
            if len(data) == struct.calcsize(base.XBUS_FMT) and struct.unpack(base.XBUS_FMT, data)[2].rstrip(b"\0") == WALL.encode():
                heard.append(struct.unpack(base.XBUS_FMT, data)[1])
        other.close()
        check(heard == [0], f"the news of the wallpaper had the number {heard}")
        time.sleep(0.5 * base.TIME_SCALE)
        st.reveal("Wallpaper")
        x, y, w, h = next((c[:4] for c in controls(st) if c[4] == "Dropdown" and c[5] in ("Contain", "Cover")), None) or check(False, f"no menu for the fit: {controls(st)}")
        st.ptr.click(st.ox + x + 20, st.oy + y + h // 2)
        st.press("Stretch")
        wait_for(lambda: wallpaper()[1] == 2, 5, f"the picture to be stretched: {wallpaper()}")
        check(wallpaper()[0] == second, f"another fit put {wallpaper()[0]} back")

        st.press("Choose…")
        answer_picker(shell, None)
        time.sleep(0.5 * base.TIME_SCALE)
        check(wallpaper() == (second, 2), f"cancelled, the wallpaper changed: {wallpaper()}")
        st.press("Choose…")
        answer_picker(shell, first)
        wait_for(lambda: wallpaper() == (first, 2), 5, f"the picture chosen: {wallpaper()}")
        def rotates():
            with open(os.path.join(s.home, ".config", "freebsd-x", "config")) as f:
                return [l for l in f.read().splitlines() if l.startswith("shell.rotate=")]
        st.reveal("Choose a Folder…")
        st.press("Choose a Folder…")
        answer_picker(shell, second)
        wait_for(lambda: rotates() == [f"shell.rotate=1|1800|{work}"], 5, f"the folder chosen: {rotates()}")
        st.close()


def s_settings_live(work):
    """Settings left open: the battery and the clock go on (they stood still), a list changed
    twice in a moment has each row once, and a text too long to keep is said to be, not
    cut short."""
    batt, SHORT = os.path.join(work, "settings-live.txt"), "com.freebsdx.KeyboardShortcuts"
    def battery(on_ac, percent):
        with open(batt + ".new", "w") as f:
            f.write(f"{on_ac} {percent} {2 if on_ac else 1} 8000 26000 33000\n")
        os.replace(batt + ".new", batt)
    battery(0, 80)
    with mock.patch.dict(os.environ, FBX_TEST_BATTERY=batt), Session(work, "settings-live") as s, contextlib.closing(connect()) as shell:
        shell.send(render_msg(999, SHELL_SURFACE_CREATED), socket.MSG_EOR)
        times = lambda d: [t for t in d.texts() if re.fullmatch(r"\d{1,2}:\d\d( [AP]M)?", t.strip())]
        st = MouseDriver(s, "settings_app", "--open", "battery")
        wait_for(lambda: any(t.startswith("80%") and "On battery" in t for t in st.texts()), 8, f"80%: {st.texts()[:30]}")
        battery(0, 79)
        wait_for(lambda: any(t.startswith("79%") for t in st.texts()), 6, "79%, while Settings is open")
        battery(1, 79)
        wait_for(lambda: any(t.startswith("79%") and "Plugged in" in t for t in st.texts()), 6, "that it's plugged in")
        st.close()

        st = MouseDriver(s, "settings_app", "--open", "shortcuts")
        def page(n):                                 # (only the shell and Settings may ask)
            shell.settimeout(3)
            shell.send(xbus_msg(SHORT, 0x01, struct.pack("<I", n), 4300 + n), socket.MSG_EOR)
            while True:
                d = shell.recv(1 << 16)
                if len(d) >= 300 and struct.unpack_from("<I", d, 4)[0] == 4300 + n:
                    return d[44:]
        names = [page(n)[16:64].split(b"\0")[0].decode() for n in range(struct.unpack_from("<I", page(0), 4)[0])]
        check(len(names) > 3, f"too few shortcuts to tell: {names}")
        wait_for(lambda: names[0] in st.texts(), 8, f"{names[0]} in {st.texts()[:40]}")
        for k in range(8):
            shell.send(xbus_msg(SHORT, 0x02, (names[0].encode().ljust(48, b"\0") + struct.pack("<I", k % 2)).ljust(256, b"\0")), socket.MSG_EOR)
        time.sleep(2.0 * base.TIME_SCALE)
        shown = [t for t in st.texts() if t in names]
        check(len(shown) > 1 and len(shown) == len(set(shown)), f"changed quickly, a row is there twice: {shown}")
        st.close()

        st = MouseDriver(s, "settings_app", "--open", "replace")
        st.reveal("Typed, as “omw”")
        def fill(what, text):
            x, y, w, h = next(c[:4] for c in controls(st) if c[6] == what)
            st.ptr.click(st.ox + x + 20, st.oy + y + h // 2)
            time.sleep(0.3 * base.TIME_SCALE)
            st.type(text)
        fill("Typed, as “omw”", "zz")
        fill("Becomes, as “on my way”", "word " * 30)
        st.press("Add")
        wait_for(lambda: "That's too long" in st.texts(), 5, "that it's too long to be said")
        st.press("OK")
        time.sleep(0.5 * base.TIME_SCALE)
        check("None yet." in st.texts(), f"it was kept, cut short: {st.texts()}")
        st.close()

        # The clock: open over the turn of a minute.
        clock = MouseDriver(s, "settings_app", "--open", "timezone")
        wait_for(lambda: times(clock), 8, "the time")
        now = times(clock)
        wait_for(lambda: times(clock) and times(clock) != now, 65, f"the minute after {now}")
        clock.close()


def s_refresh_rate(work):
    """Settings' refresh rate: only where the screen can go faster than 60 Hz. A new one goes back by
    itself unless it's kept; kept, it's there at the next start; no other app may change it."""
    row, RATE = "Refresh rate", "com.freebsdx.RefreshRate"
    def chosen(d):                                                             # (its drop-down: "60 Hz   ▾")
        return next((t for _, _, t in d.screen() if re.fullmatch(r"\d+ Hz\s*▾", t.strip())), "")
    shown = lambda d: chosen(d).replace("▾", "").strip()
    def pick(d, hz):
        d.press(chosen(d))
        time.sleep(0.4 * base.TIME_SCALE)
        d.press(f"{hz} Hz")
    asks = lambda d: any(t.startswith("Keep ") and "goes back to 60 Hz" in t for t in d.texts())

    with mock.patch.dict(os.environ, FBX_TEST_REFRESH="50 60"), Session(work, "refresh-rate-60") as s:
        d = MouseDriver(s, "settings_app", "--open", "display")
        wait_for(lambda: "Night Shift" in d.texts(), 8, "the Display page")
        time.sleep(1.0 * base.TIME_SCALE)
        check(row not in d.texts(), "a choice of rates on a screen of 60 Hz at most")
        d.close()

    with mock.patch.dict(os.environ, FBX_TEST_REFRESH="60 144 165"), Session(work, "refresh-rate") as s:
        d = MouseDriver(s, "settings_app", "--open", "refresh")
        wait_for(lambda: row in d.texts() and shown(d) == "60 Hz", 8, f"the row, at 60 Hz: {d.texts()}")
        pick(d, 144)
        wait_for(lambda: asks(d), 5, "to be asked whether to keep it")
        wait_for(lambda: not asks(d) and shown(d) == "60 Hz", 25, "it to go back when nobody answers")
        pick(d, 165)
        wait_for(lambda: asks(d), 5, "to be asked again")
        d.press("Go back")
        wait_for(lambda: not asks(d) and shown(d) == "60 Hz", 5, "60 Hz, at once")
        pick(d, 144)
        wait_for(lambda: asks(d), 5, "to be asked once more")
        d.press("Keep")
        wait_for(lambda: not asks(d) and shown(d) == "144 Hz", 5, "144 Hz, kept")
        with contextlib.closing(connect()) as app:                             # (not Settings)
            app.send(xbus_msg(RATE, 0x02, struct.pack("<I", 165).ljust(256, b"\0"), 77), socket.MSG_EOR)
        time.sleep(17 * base.TIME_SCALE)
        check(shown(d) == "144 Hz" and not asks(d), f"it didn't stay: {d.texts()}")
        with open(os.path.join(s.home, ".config/freebsd-x/config")) as f:
            check(re.search(r"^display\.refresh_hz\s*=\s*144$", f.read(), re.M), "it isn't saved")
        d.close()


def s_screens(work):
    """Settings' Screens: nothing of them without a monitor; with one, both screens or one, the same
    on both, which is the main one and which side. What turns a screen off goes back unless it's
    kept. Each monitor keeps its own choice; the lid shut, the monitor is all there is."""
    SCREENS, GET, SET = "com.freebsdx.Screens", 0x01, 0x02
    told = os.path.join(work, "screens-told")
    def tell(*lines):
        with open(told + ".new", "w") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(told + ".new", told)
    def sizes():                                                               # the desktop's screens: [(x, w, h)]
        d = call("com.freebsdx.Display", 0x01)
        p = struct.unpack(XBUS_FMT, d[:struct.calcsize(XBUS_FMT)])[4]
        n, out = struct.unpack("<I", p[:4])[0], []
        for i in range(n):
            _, w, h, _, x = struct.unpack("<IIIIf", p[4 + 48 * i:][:20])
            out.append((round(x), w, h))
        return out
    def picture(output):
        c = connect()
        try:
            c.settimeout(5 * base.TIME_SCALE)
            c.send(xbus_msg("com.freebsdx.Headless", 0x02, struct.pack("<I", output), 91))
            while True:
                d, fds, _, _ = socket.recv_fds(c, 4096, 4)                    # (room for one is too little on FreeBSD)
                if len(d) >= 300 and struct.unpack("<I", d[4:8])[0] == 91:
                    break
            check(fds, f"no picture of output {output}")
            w, h, stride, _ = struct.unpack("<IIII", struct.unpack(XBUS_FMT, d[:struct.calcsize(XBUS_FMT)])[4][:16])
            with os.fdopen(fds[0], "rb") as f:
                return w, h, os.pread(f.fileno(), stride * h, 0)
        finally:
            c.close()
    L, M = (1920, 1080), (2560, 1440)
    tell("lid open")
    with mock.patch.dict(os.environ, FBX_TEST_SCREENS=told), Session(work, "screens") as s:
        s.shell()
        d = MouseDriver(s, "settings_app", "--open", "display")
        wait_for(lambda: "Night Shift" in d.texts(), 8, "the Display page")
        check("Main screen" not in d.texts() and sizes() == [(0, *L)], f"screens to choose from, without a monitor: {d.texts()}")

        tell("monitor 2560x1440 TV-A")
        wait_for(lambda: sizes() == [(0, *L), (1920, *M)], 5, f"the monitor at the right: {sizes()}")
        wait_for(lambda: {"Main screen", "Where the monitor stands", "Both screens"} <= {t.replace("▾", "").strip() for t in d.texts()}, 5, f"the choices: {d.texts()}")
        first, second = picture(0), picture(1)
        check(first[:2] == L and second[:2] == M, f"pictures of {first[:2]} and {second[:2]}")

        # Which side: chosen, then dragged back in the picture.
        d.reveal("Left")
        d.press("Left")
        wait_for(lambda: sizes() == [(0, *L), (-2560, *M)], 5, f"the monitor at the left: {sizes()}")
        d.ox += 2560                                                           # (the pointer is counted from the leftmost edge)
        at = {c[6]: c[:4] for c in controls(d)}                                # (the picture is above "Left", as wide as the page)
        middle, y = at["Brightness"][0] + at["Brightness"][2] // 2, at["Left"][1] - 83
        d.ptr.drag(d.ox + middle - 130, d.oy + y, 260, 0)
        wait_for(lambda: sizes() == [(0, *L), (1920, *M)], 5, f"it dragged to the right: {sizes()}")
        d.ox -= 2560

        # The main one: the window stays where it is, on the laptop's.
        d.reveal("Main screen")
        d.press("Monitor")
        wait_for(lambda: sizes() == [(0, *M), (-1920, *L)], 5, f"the monitor as the main one: {sizes()}")
        time.sleep(0.5 * base.TIME_SCALE)
        d.press("Laptop")
        wait_for(lambda: sizes() == [(0, *L), (1920, *M)], 5, f"the laptop's again: {sizes()}")

        # The same on both: kept only if it's said.
        def choose(what):
            now = next(t for t in d.texts() if t.endswith("▾") and any(n in t for n in ("Both", "same", "only")))
            d.press(now)
            time.sleep(0.4 * base.TIME_SCALE)
            d.press(what)
        asks = lambda: any(t.startswith("Keep it so?") for t in d.texts())
        d.reveal("Screens")
        choose("The same on both")
        wait_for(asks, 5, "to be asked whether to keep it")
        check(sizes() == [(0, *L)], f"it's one screen to the desktop: {sizes()}")
        time.sleep(1.0 * base.TIME_SCALE)
        a, b = picture(0), picture(1)
        check(a[:2] == b[:2] == L and a[2] == b[2], "the two don't show the same")
        wait_for(lambda: not asks() and len(sizes()) == 2, 25, "it to go back when nobody answers")
        choose("The monitor only")
        wait_for(asks, 5, "to be asked again")
        check(sizes() == [(0, *M)], f"the monitor alone: {sizes()}")
        d.locate((960, 540))
        d.press("Keep")
        wait_for(lambda: not asks(), 5, "it to be kept")

        tell("monitor 1920x1200 TV-B")
        wait_for(lambda: sizes() == [(0, *L), (1920, 1920, 1200)], 5, f"another monitor, used beside: {sizes()}")
        tell("monitor 2560x1440 TV-A")
        wait_for(lambda: sizes() == [(0, *M)], 5, f"the first one as it was kept: {sizes()}")
        tell("lid open")
        wait_for(lambda: sizes() == [(0, *L)], 5, f"the laptop's, once it's pulled out: {sizes()}")
        tell("monitor 1920x1200 TV-B", "lid shut")
        wait_for(lambda: sizes() == [(0, 1920, 1200)], 5, f"the monitor alone with the lid shut: {sizes()}")
        wait_for(lambda: any("lid is shut" in t for t in d.texts()), 5, "that said")
        tell("monitor 1920x1200 TV-B")
        wait_for(lambda: len(sizes()) == 2, 5, "both with it open")

        with contextlib.closing(connect()) as app:                             # (not Settings)
            app.send(xbus_msg(SCREENS, SET, struct.pack("<III", 2, 0, 0).ljust(256, b"\0"), 77), socket.MSG_EOR)
        time.sleep(1.0 * base.TIME_SCALE)
        check(len(sizes()) == 2, "another program turned a screen off")
        d.close()



def s_monitor_mode(work):
    """The monitor's resolution, in Settings > Display: what it offers, the one it prefers marked.
    Chosen, the monitor is that large at once, and it goes back unless it's kept; kept, it's that
    large whenever it's plugged in again. Only Settings may choose it."""
    SCREENS, SET_MODE = "com.freebsdx.Screens", 0x07
    told = os.path.join(work, "screens-told")
    def tell(*lines):
        with open(told + ".new", "w") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(told + ".new", told)
    def sizes():
        d = call("com.freebsdx.Display", 0x01)
        p = struct.unpack(XBUS_FMT, d[:struct.calcsize(XBUS_FMT)])[4]
        n, out = struct.unpack("<I", p[:4])[0], []
        for i in range(n):
            _, w, h, _, x = struct.unpack("<IIIIf", p[4 + 48 * i:][:20])
            out.append((round(x), w, h))
        return out
    L, TV = (1920, 1080), "monitor 1920x1080 LG-TV"
    MODES = "modes 3840x2160@30 3840x2160@24 2560x1440@60 1280x720@60"
    tell("lid open")
    with mock.patch.dict(os.environ, FBX_TEST_SCREENS=told), Session(work, "monitor-mode") as s:
        s.shell()
        d = MouseDriver(s, "settings_app", "--open", "display")
        wait_for(lambda: "Night Shift" in d.texts(), 8, "the Display page")
        check("Resolution of the monitor" not in d.texts(), "a resolution to choose, without a monitor")
        tell(TV, MODES)
        wait_for(lambda: sizes() == [(0, *L), (1920, *L)], 5, f"the monitor beside: {sizes()}")
        flat = lambda: [t.replace("▾", "").strip() for t in d.texts()]
        wait_for(lambda: "Resolution of the monitor" in flat(), 5, f"its resolution to choose: {d.texts()}")
        now = lambda: next((t for t in d.texts() if "×" in t and t.endswith("▾")), "")
        check(now().startswith("1920 × 1080, 60 Hz (recommended)"), f"the one it prefers, marked: {now()!r}")

        def choose(what):
            d.reveal("Resolution of the monitor")
            d.press(now())
            time.sleep(0.4 * base.TIME_SCALE)
            d.press(what)
        asks = lambda: any(t.startswith("Keep it so?") for t in d.texts())
        choose("3840 × 2160, 30 Hz")
        wait_for(lambda: sizes() == [(0, *L), (1920, 3840, 2160)], 5, f"the monitor at 4K: {sizes()}")
        wait_for(asks, 5, "to be asked whether to keep it")
        check(any("At 30 Hz" in t for t in d.texts()), f"told it's less smooth: {d.texts()}")
        wait_for(lambda: not asks() and sizes() == [(0, *L), (1920, *L)], 25, f"it to go back when nobody answers: {sizes()}")

        choose("3840 × 2160, 30 Hz")
        wait_for(asks, 5, "to be asked again")
        d.locate((960, 540))
        d.press("Keep")
        wait_for(lambda: not asks(), 5, "it to be kept")
        time.sleep(1.0 * base.TIME_SCALE)
        check(sizes() == [(0, *L), (1920, 3840, 2160)], f"kept at 4K: {sizes()}")

        tell("lid open")
        wait_for(lambda: sizes() == [(0, *L)], 5, f"pulled out: {sizes()}")
        tell(TV, MODES)
        wait_for(lambda: sizes() == [(0, *L), (1920, 3840, 2160)], 5, f"plugged in again, at 4K: {sizes()}")
        tell("monitor 2560x1440 Other", "modes 1920x1080@60")
        wait_for(lambda: sizes() == [(0, *L), (1920, 2560, 1440)], 5, f"another monitor, at its own: {sizes()}")
        tell(TV, MODES)
        wait_for(lambda: sizes() == [(0, *L), (1920, 3840, 2160)], 5, f"the TV again at 4K: {sizes()}")

        with contextlib.closing(connect()) as app:                             # (not Settings)
            app.send(xbus_msg(SCREENS, SET_MODE, struct.pack("<HHH", 1280, 720, 60).ljust(256, b"\0"), 78), socket.MSG_EOR)
        time.sleep(1.0 * base.TIME_SCALE)
        check(sizes() == [(0, *L), (1920, 3840, 2160)], f"another program chose a resolution: {sizes()}")
        d.close()


def s_tv_sound(work):
    """A TV's sound goes by its name in Quick Settings: plugged in while the outputs are
    shown, "HDMI" becomes what the TV calls itself, and "HDMI" again once it's pulled out.
    (Only on a computer with one HDMI or DisplayPort output.)"""
    with open("/dev/sndstat") as f:
        hdmi = sum(1 for line in f if line.startswith("pcm") and ("HDMI" in line or "DisplayPort" in line or "(DP" in line))
    if hdmi != 1:
        print(f"    (skipped: {hdmi} HDMI outputs here)")
        return
    told = os.path.join(work, "screens-told")
    def tell(*lines):
        with open(told + ".new", "w") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(told + ".new", told)
    MONITOR = "\U0001F5A5"
    tell("lid open")
    with mock.patch.dict(os.environ, FBX_TEST_SCREENS=told), Session(work, "tv-sound") as s:
        d = MouseDriver(s, "xshell")
        d.press("\U0001F50A")                             # the sound icon: the outputs
        wait_for(lambda: f"{MONITOR}  HDMI" in d.texts(), 5, f"HDMI among the outputs: {d.texts()[:40]}")
        tell("monitor 1920x1080 LG-TV")
        wait_for(lambda: f"{MONITOR}  LG-TV" in d.texts(), 5, f"the TV's name, while shown: {d.texts()[:40]}")
        check(f"{MONITOR}  HDMI" not in d.texts(), "HDMI as well")
        tell("lid open")
        wait_for(lambda: f"{MONITOR}  HDMI" in d.texts(), 5, f"HDMI again, pulled out: {d.texts()[:40]}")


def s_second_bar(work):
    """The taskbar on the second screen: with a monitor beside the laptop's screen it's along the
    monitor's bottom, with the Start button and the windows on that screen; a click on one brings
    it to the front or minimizes it. Turned off in Settings it goes, and comes back turned on."""
    told = os.path.join(work, "screens-told")
    def tell(*lines):
        with open(told + ".new", "w") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(told + ".new", told)
    def sizes():
        d = call("com.freebsdx.Display", 0x01)
        p = struct.unpack(XBUS_FMT, d[:struct.calcsize(XBUS_FMT)])[4]
        n, out = struct.unpack("<I", p[:4])[0], []
        for i in range(n):
            _, w, h, _, x = struct.unpack("<IIIIf", p[4 + 48 * i:][:20])
            out.append((round(x), w, h))
        return out
    def picture(output):
        c = connect()
        try:
            c.settimeout(5 * base.TIME_SCALE)
            c.send(xbus_msg("com.freebsdx.Headless", 0x02, struct.pack("<I", output), 92))
            while True:
                d, fds, _, _ = socket.recv_fds(c, 4096, 4)
                if len(d) >= 300 and struct.unpack("<I", d[4:8])[0] == 92:
                    break
            check(fds, f"no picture of output {output}")
            w, h, stride, _ = struct.unpack("<IIII", struct.unpack(XBUS_FMT, d[:struct.calcsize(XBUS_FMT)])[4][:16])
            with os.fdopen(fds[0], "rb") as f:
                return w, h, stride, os.pread(f.fileno(), stride * h, 0)
        finally:
            c.close()
    def area(pic, x0, y0, x1, y1):                                             # its average colour, (b, g, r)
        w, h, stride, px = pic
        sums, n = [0, 0, 0], 0
        for y in range(y0, y1, 3):
            for x in range(x0, x1, 3):
                o = y * stride + x * 4
                for k in range(3):
                    sums[k] += px[o + k]
                n += 1
        return tuple(v // n for v in sums)
    far = lambda a, b: sum(abs(p - q) for p, q in zip(a, b)) > 12             # (the bar's navy is near the wallpaper's)
    same = lambda a, b: max(abs(p - q) for p, q in zip(a, b)) <= 4
    made = lambda: s.read_log("compositor").count("Shell Surface CREATED (ID: 996)")
    L, M, BAR = (1920, 1080), (2560, 1440), 72

    tell("lid open")
    with mock.patch.dict(os.environ, FBX_TEST_SCREENS=told), Session(work, "second-bar") as s:
        s.shell()
        wait_for(lambda: made() == 1, 10, "the shell to start the second screen's taskbar")
        check(sizes() == [(0, *L)], f"one screen: {sizes()}")

        tell("monitor 2560x1440 TV-A")
        wait_for(lambda: sizes() == [(0, *L), (1920, *M)], 5, f"the monitor at the right: {sizes()}")
        def bar_shown():
            try:
                pic, main = picture(1), picture(0)
            except Failed:
                return False                                                   # (not drawn yet)
            strip = area(pic, 400, M[1] - BAR + 8, 2400, M[1] - 8)
            first_bar = area(main, 600, L[1] - BAR + 8, 1300, L[1] - 8)         # (the laptop's: the same colour, once it's drawn)
            return same(strip, first_bar) and far(strip, area(pic, 400, M[1] - 300, 2400, M[1] - 120))
        wait_for(bar_shown, 5, "a taskbar along the monitor's bottom")
        # Started before the monitor came, it's told the monitor's width (it was stretched).
        wait_for(lambda: f"the second screen's taskbar: {M[0]} wide" in s.read_log("compositor"), 5, "the taskbar told the monitor's width")
        empty = area(picture(1), 80, M[1] - BAR + 14, 136, M[1] - 14)        # where a window's button goes

        # A window dragged onto the monitor gets its button there.
        d = MouseDriver(s, "calculator")
        d.ptr.drag(d.ox + 120, d.oy - 14, 1900, 0)
        wait_for(lambda: "migrated to output 1" in s.read_log("compositor"), 5, "the window to go onto the monitor")
        wait_for(lambda: far(area(picture(1), 80, M[1] - BAR + 14, 136, M[1] - 14), empty), 5, "its button on the monitor's taskbar")

        # Its button: it's in use, so it's minimized; again, it's back.
        shown = lambda: area(picture(1), 400, 200, 900, 500)
        with_it = shown()
        d.ptr.click(L[0] + 108, M[1] - BAR // 2)
        wait_for(lambda: far(shown(), with_it), 5, "the window to be minimized by its button")
        d.ptr.click(L[0] + 108, M[1] - BAR // 2)
        wait_for(lambda: not far(shown(), with_it), 5, "the window back by its button")

        # Super+Q, the taskbar pressed last: it isn't a window to close.
        d.ptr.click(L[0] + 1500, M[1] - BAR // 2)
        for down in (1, 0):
            d.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 16, down, 8, 0)))
        time.sleep(1.0 * base.TIME_SCALE)
        check(bar_shown(), "Super+Q closed the second screen's taskbar")

        # Turned off in Settings (Appearance, Taskbar), it goes; turned on, it's back.
        NAME = "Show the taskbar on all screens"
        d.ptr.to(960, 540)                                                     # (a window opens on the screen the pointer's on)
        st = MouseDriver(s, "settings_app", "--open", "appearance")
        switch = lambda: next((c for c in controls(st) if c[4] == "Switch" and c[6] == NAME), None)
        wait_for(lambda: "Wallpaper" in st.texts(), 8, "the Appearance page")
        st.reveal(NAME)
        wait_for(lambda: switch() and switch()[5] == "on", 5, f"its switch, on: {controls(st)[-8:]}")
        def flip():
            x, y, w, h = switch()[:4]
            st.ptr.click(st.ox + x + w // 2, st.oy + y + h // 2)
        flip()
        wait_for(lambda: switch()[5] == "off", 5, "the switch off")
        wait_for(lambda: not bar_shown(), 5, "the monitor's taskbar to go once it's turned off")
        flip()
        wait_for(lambda: made() == 2, 10, "the shell to start it again")
        # Only one at a time: another started meanwhile ends at once.
        again = s.start("second-bar-again", [os.path.join(base.OUT, "xshell"), "--second-bar"])
        wait_for(lambda: again.poll() is not None, 10, "a second one to end")
        check("runs already" in s.read_log("second-bar-again"), f"a second one: {s.read_log('second-bar-again')[-300:]}")
        time.sleep(0.5 * base.TIME_SCALE)
        check(made() == 2, f"two taskbars on the monitor ({made()} made)")
        wait_for(bar_shown, 5, "the monitor's taskbar still there")
        wait_for(bar_shown, 5, "the monitor's taskbar back")

        # Its Start button opens Start on the main screen.
        no_start = area(picture(0), 60, 450, 600, 900)            # (at the laptop's left)
        d.ptr.click(L[0] + 14 + 8 + 24, M[1] - BAR // 2)
        wait_for(lambda: far(area(picture(0), 60, 450, 600, 900), no_start), 5, "Start opened from the monitor's taskbar")
        d.ptr.click(L[0] + 14 + 8 + 24, M[1] - BAR // 2)
        wait_for(lambda: not far(area(picture(0), 60, 450, 600, 900), no_start), 5, "Start closed by it again")

        # Pulled out: nothing of it on the laptop's screen.
        first = area(picture(0), 0, L[1] - BAR + 8, 1900, L[1] - 8)
        tell("lid open")
        wait_for(lambda: sizes() == [(0, *L)], 5, f"the laptop's alone: {sizes()}")
        time.sleep(0.5 * base.TIME_SCALE)
        check(not far(area(picture(0), 0, L[1] - BAR + 8, 1900, L[1] - 8), first), "the laptop's taskbar changed")

def s_notes_helper(work):
    """Notes are kept by a program of its own (xdata): killed, it takes nothing with it. The desktop
    goes on, Notes keeps showing its list, and the next question starts it again; it ends with the
    desktop."""
    NOTES, LIST, PIN = "com.freebsdx.Notes", 0x05, 0x07
    helper = lambda: session_pids("xdata", exact=True)
    answer = lambda d: struct.unpack(XBUS_FMT, d[:struct.calcsize(XBUS_FMT)])[4] if d else b""
    home = os.path.join(work, "notes-helper", "home")
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, ".freebsdx-notes"), "w") as f:
        f.write("# FreeBSD-X Notes v1\n3|100|200|0|2|Quokka facts|they smile\n4|100|300|0|1|Shopping|oat milk\n")
    with Session(work, "notes-helper") as s:
        d = MouseDriver(s, "notes")
        both = lambda: {"Quokka facts", "Shopping"} <= set(d.texts())
        wait_for(both, 10, f"the two notes: {d.texts()}")
        first = helper()
        check(len(first) == 1, f"one helper, not {first}")
        rss = lambda pid: int(subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout or 0) // 1024
        print(f"        (memory: helper {rss(first[0])} MB, server {rss(s.procs[0].pid)} MB)")
        killed = time.monotonic()
        kill_session("xdata", signal.SIGKILL, exact=True)
        wait_for(lambda: helper() and helper() != first, 10, "it to be started again")
        again = time.monotonic()
        for _ in range(5):
            check(both(), f"Notes lost its list: {d.texts()}")
            time.sleep(0.3 * base.TIME_SCALE)
        check(s.procs[0].poll() is None, "the desktop ended with it")
        asked = time.monotonic()
        page = answer(call(NOTES, LIST, struct.pack("<I", 0).ljust(256, b"\0"), timeout=5))
        check(page[:4] + page[8:12] == struct.pack("<II", 0, 2), f"not two notes: {page[:16]}")
        print(f"        (killed to started again: {(again - killed) * 1000:.0f} ms; "
              f"a question then: {(time.monotonic() - asked) * 1000:.0f} ms)")
        ok = answer(call(NOTES, PIN, struct.pack("<I", 3).ljust(256, b"\0"), timeout=5))
        check(ok[:4] == struct.pack("<I", 1), "it couldn't be pinned")
        with open(data_of(s.home, "com.freebsdx.notes", "notes", "3.note")) as f:     # (answered once it's on the disk)
            check(re.search(r"^pinned=1$", f.read(), re.M), "the pin isn't in the file")
        d.close()
        last = helper()
    wait_for(lambda: not any(started_at(p) != "gone" for p in last), 12, "it to end with the desktop")


def s_quick_note(work):
    """The quick note (Super+N): "Save", "New" and another "Save" while the first is still being
    written (its helper is held up) are two notes, each with its own words; saved twice at once, a
    note is one, with the words of the second time. And Notes finds one whatever the case of its letters, not only of English ones."""
    with Session(work, "quick-note") as s:
        d = MouseDriver(s, "xshell")
        c = connect()
        c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 45, 0, 0, 8, 0)))
        wait_for(lambda: "Quick Note" in d.texts(), 8, "the quick note")
        folder = data_of(s.home, "com.freebsdx.notes", "notes")
        def notes():
            out = []
            for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
                with open(os.path.join(folder, name)) as f: out.append(f.read())
            return out
        body = next((x, y) for x, y, t in d.screen() if t == "Write a note…")      # (while it's written in, it doesn't say so)
        def write(title):
            d.ptr.click(d.ox + body[0] + 20, d.oy + body[1] - 38)    # (the title's field, over it)
            time.sleep(0.4 * base.TIME_SCALE)
            d.type(title)
        call("com.freebsdx.Notes", 0x05, bytes(256), timeout=5)      # (the first question starts it)
        wait_for(lambda: session_pids("xdata", exact=True), 10, "the notes' helper")
        helper = int(session_pids("xdata", exact=True)[0])
        write("CAF\u00c9 one")
        os.kill(helper, signal.SIGSTOP)
        try:
            d.press("Save")
            d.ptr.click(d.ox + body[0] + 20, d.oy + body[1] + 6)
            time.sleep(0.4 * base.TIME_SCALE)
            d.type("added after")
            d.press("Save")                                          # (what it had now, not what the card has when it's its turn)
            d.press("New")
            write("second")
            d.press("Save")
            time.sleep(0.5 * base.TIME_SCALE)
        finally:
            os.kill(helper, signal.SIGCONT)
        wait_for(lambda: len(notes()) >= 2, 10, f"two notes: {notes()}")
        time.sleep(1.0 * base.TIME_SCALE)
        check(sum("added after" in n for n in notes()) == 1, f"what was added before the second Save is lost: {notes()}")
        check(len(notes()) == 2 and sum("CAF\u00c9 one" in n for n in notes()) == 1 and sum("second" in n for n in notes()) == 1, f"each once: {notes()}")
        c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 45, 0, 0, 8, 0)))      # (away, with the keys)
        wait_for(lambda: "Quick Note" not in d.texts(), 8, "the quick note to go")
        n = MouseDriver(s, "notes")
        wait_for(lambda: {"CAF\u00c9 one", "second"} <= set(n.texts()), 10, f"both in Notes: {n.texts()}")
        n.press(lambda t: t.startswith("Search"))
        n.type("caf\u00e9")
        wait_for(lambda: "CAF\u00c9 one" in n.texts() and "second" not in n.texts(), 8, f"the one looked for: {n.texts()}")
        n.close()
        c.close()


def s_licences(work):
    """Settings > Licences: a part that's found by name shows its licence's text on the page,
    read from inside the sandbox, and another of its licences when that's chosen."""
    root = "/usr/local/share/licenses"
    def words(part, name):
        with open(os.path.join(root, part, name), errors="replace") as f:
            return next((l.strip() for l in f if len(l.strip()) > 20), "")
    part, first, second = next(((d, *t[:2]) for d in sorted(os.listdir(root))
                                for t in [sorted(n for n in os.listdir(os.path.join(root, d)) if n not in ("LICENSE", "catalog.mk", "NA"))]
                                if len(t) == 2 and re.fullmatch(r"[a-z]{4,}-[0-9.]+", d)
                                and words(d, t[0]) and words(d, t[1]) and words(d, t[0]) != words(d, t[1])), (None,) * 3)
    check(part, "no installed part with two licences")
    name = part.rsplit("-", 1)[0]
    with Session(work, "licences") as s:
        s.shell()
        st = MouseDriver(s, "settings_app", "--open", "licences")
        def shown(what):
            wait_for(lambda: st.screen() and what in s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1], 6, f"{what!r} on the page")
        st.press("Find a part or a licence", wait=6)
        st.type(name)
        time.sleep(0.6 * base.TIME_SCALE)
        x, y = max(((x, y) for x, y, t in st.screen() if t.strip() == name), key=lambda p: p[1])
        st.ptr.double_click(st.ox + x + 5, st.oy + y + 6)
        shown(f"{name} · {first}")
        w, h = st.size()
        st.ptr.wheel(st.ox + int(w * 0.95), st.oy + h // 2, base.WHEEL_NOTCH, 40)
        shown(words(part, first)[:20])
        st.press(second)
        shown(f"{name} · {second}")
        shown(words(part, second)[:20])
        check("can't be read" not in " ".join(st.texts()), "a text couldn't be read")
        st.close()
        # A program built for FreeBSD-X isn't a package of FreeBSD's: it's in the list all the same.
        built = "/usr/local/lib/freebsdx/ffmpeg/licence"
        if os.path.isdir(built):
            with open(os.path.join(built, "COPYING.LGPLv2.1"), errors="replace") as f:
                line = next(l.strip() for l in f if len(l.strip()) > 20)
            own = "ffmpeg (FreeBSD-X's own)"
            st = MouseDriver(s, "settings_app", "--open", "licences")
            st.press("Find a part or a licence", wait=6)
            st.type("ffmpeg (")                                  # (nothing else has it: one row is left)
            wait_for(lambda: len([t for _, _, t in st.screen() if t.strip().startswith("ffmpeg")]) == 2
                     and not any(t.strip() == "FFmpeg" or t.strip().startswith("font-") for _, _, t in st.screen()), 6, "one row in the list")
            time.sleep(0.3 * base.TIME_SCALE)
            x, y = max(((x, y) for x, y, t in st.screen() if t.strip() == own), key=lambda p: p[1])
            st.ptr.double_click(st.ox + x + 5, st.oy + y + 6)
            shown(f"{own} · COPYING.LGPLv2.1")
            w, h = st.size()
            st.ptr.wheel(st.ox + int(w * 0.95), st.oy + h // 2, base.WHEEL_NOTCH, 40)
            shown(line[:20])
            st.close()


def s_reminder_helper(work):
    """A calendar reminder comes on time though the helper that keeps the calendar (xdata) was
    killed just before, and once only. Done, it's off the list, and stays off it."""
    CAL, REM = "com.freebsdx.Calendar", "com.freebsdx.Reminder"
    helper = lambda: session_pids("xdata", exact=True)
    with Session(work, "reminder-helper") as s, contextlib.closing(connect()) as shell:
        shell.send(render_msg(999, SHELL_SURFACE_CREATED), socket.MSG_EOR)
        time.sleep(0.5)
        heard = []

        def listen(seconds, tid=None):
            """What comes to the desktop in that time; the payload of the answer to `tid`, when it's there."""
            end = time.time() + seconds
            while (left := end - time.time()) > 0:
                shell.settimeout(left)
                try:
                    d = shell.recv(4096)
                except socket.timeout:
                    return None
                check(d, "the desktop is gone")
                if len(d) < struct.calcsize(XBUS_FMT):
                    continue
                _, number, _, _, payload = struct.unpack(XBUS_FMT, d[:struct.calcsize(XBUS_FMT)])
                if tid and number == tid:
                    return payload
                heard.append(payload)
            return None

        def ask(tid, service, opcode, payload):
            shell.send(xbus_msg(service, opcode, payload.ljust(256, b"\0"), tid), socket.MSG_EOR)
            r = listen(5 * base.TIME_SCALE, tid)
            check(r is not None, f"{service} didn't answer")
            return r

        rang = lambda: sum(p.find(b"Now: Tea") >= 0 for p in heard)
        # At the next whole minute, when that's not too soon for what comes before it.
        at = (int(time.time() + 12 * base.TIME_SCALE) // 60 + 1) * 60
        t = time.localtime(at)
        event = struct.pack("<IHBBBBBBHBB80s", 0, t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_hour, t.tm_min, 0, 0, 1, b"Tea")
        ok = ask(501, CAL, 0x01, event)
        check(struct.unpack_from("<I", ok, 4)[0] == 1, f"not added: {ok[:12]}")
        listen(at - time.time() - 2)
        check(not rang(), "it came too soon")
        first = helper()
        check(len(first) == 1, f"one helper, not {first}")
        kill_session("xdata", signal.SIGKILL, exact=True)
        listen(8 * base.TIME_SCALE)
        check(rang() == 1, f"the reminder came {rang()} times")
        check(helper() and helper() != first, "the helper wasn't started again")
        listed = ask(502, REM, 0x01, struct.pack("<I", 0))
        check(b"Tea" in listed, f"it isn't in the list: {listed[:80]}")
        wire = re.search(rb"ev-\d+", listed).group()
        ask(503, REM, 0x02, wire)
        with open(data_of(s.home, "com.freebsdx.calendar", "reminders-done")) as f:
            check(f.read().strip() == wire.decode()[3:], "it isn't kept as done")
        kill_session("xdata", signal.SIGKILL, exact=True)
        time.sleep(1.5 * base.TIME_SCALE)
        listed = ask(504, REM, 0x01, struct.pack("<I", 0))
        check(b"Tea" not in listed, "done, and in the list again")


class NearbyPrinters:
    """Made-up printers (mDNS, at a port of this computer's own), and a made-up root service that
    does nothing but write down what it's asked: what `says` holds is its answer."""
    def __init__(self, printers):
        self.printers, self.stop, self.asked, self.ops, self.says, self.slow = printers, False, 0, [], 0, 0
        self.port = 631
        self.removed = []
        self.u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.u.bind(("127.0.0.1", 0))
        self.u.settimeout(0.2)
        self.env = f"{self.u.getsockname()[1]},1"
        self.root = None
        self.threads = [threading.Thread(target=self._network, daemon=True)]
        self.threads[0].start()

    def serve_root(self, path):
        self.root = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.root.bind(path)
        self.root.listen(8)
        self.root.settimeout(0.2)
        self.threads.append(threading.Thread(target=self._root, daemon=True))
        self.threads[-1].start()

    def close(self):
        self.stop = True
        for t in self.threads:
            t.join()
        self.u.close()
        if self.root:
            self.root.close()

    def _network(self):
        def name(*parts):
            return b"".join(bytes([len(p.encode())]) + p.encode() for p in parts) + b"\0"
        def record(n, kind, data):
            return n + struct.pack(">HHIH", kind, 1, 10, len(data)) + data
        while not self.stop:
            try:
                q, who = self.u.recvfrom(4096)
            except socket.timeout:
                continue
            self.asked += 1
            for label, host, txt in self.printers:
                service = ("_ipp", "_tcp", "local")
                keys = b"".join(bytes([len(t.encode())]) + t.encode() for t in txt)
                a = (q[:2] + struct.pack(">HHHHH", 0x8400, 0, 3, 0, 0) + record(name(*service), 12, name(label, *service)) +
                     record(name(label, *service), 33, struct.pack(">HHH", 0, 0, self.port) + name(host, "local")) +
                     record(name(label, *service), 16, keys))
                self.u.sendto(a, who)

    def _root(self):
        while not self.stop:
            try:
                c, _ = self.root.accept()
            except socket.timeout:
                continue
            with c:
                c.settimeout(5)
                try:
                    m = c.recv(4096)
                    magic, version, op, serial, n1, n2 = struct.unpack("<IHHIII", m[:20])
                    verb, arg = m[20:20 + n1].decode(), m[20 + n1:20 + n1 + n2].decode()
                    result = 0
                    if verb == "printer.remove":
                        self.removed.append(arg)
                    if verb == "printer.add":
                        self.ops.append(arg)
                        time.sleep(self.slow)
                        result = self.says
                    c.sendmsg([struct.pack("<IHHIi", magic, version, 8, serial, result)], [], socket.MSG_EOR)
                except (OSError, struct.error):
                    pass


def s_printers(work):
    """Settings > Printers: nothing's asked of the network until the button is pressed; what
    needs a driver isn't shown; one that's added goes to the root service as it was found, and
    says how that went. Before it's added, the printer itself is asked whether it prints without
    a driver. Made-up printers (one answers IPP) and root service."""
    printer = FakePrinter(os.path.join(work, "printers-ipp"), "pwg,urf")
    desk = FakePrinter(os.path.join(work, "printers-desk"), "pdf", "--name", "Desk", "--reasons", "media-empty-error,toner-low-warning")
    listed = os.path.join(work, "printers-listed")
    with open(listed, "w") as f:
        f.write(f"Desk\t{desk.uri}\tThe desk one\tRoom 1\n")
    near = NearbyPrinters([
        ("Office Laser", "laser", ["rp=ipp/print", "ty=Example Laser 2350", "note=2nd floor", "pdl=image/urf,image/pwg-raster", "Color=F", "Duplex=T"]),
        ("거실 프린터", "photo", ["rp=ipp/print", "ty=Example Photo 90", "pdl=application/pdf", "Color=T"]),
        ("Old Printer", "old", ["rp=ipp/print", "ty=Example Old", "pdl=application/vnd.hp-PCL"])])
    try:
        for korean in (False, True):
            tag = "printers-korean" if korean else "printers"
            home = os.path.join(work, tag, "home")
            os.makedirs(home, exist_ok=True)
            near.port = printer.port
            env = {"FBX_NEARBY": near.env, "FBX_TEST_PRINTERS": listed}
            if korean:
                env["FBX_LOCALE"] = "ko_KR.UTF-8"
                with open(os.path.join(home, ".freebsdx-locale"), "w") as f:
                    f.write("ko_KR.UTF-8\n")
            near.printers = near.printers[:3]
            with mock.patch.dict(os.environ, env), Session(work, tag) as s:
                near.serve_root(os.path.join(s.runtime, "no-xsessiond"))
                s.shell()
                st = MouseDriver(s, "settings_app", "--open", "printers")
                def shows(what, wait=8):
                    wait_for(lambda: any(what in t for t in st.texts()), wait, f"{what!r} in {st.texts()[:60]}")
                def shot(name):
                    time.sleep(0.4)
                    subprocess.run([os.path.join(base.OUT, "freebsdx-headless-capture"), os.path.join(s.logs, name + ".ppm")], env=s.env(), check=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
                before = near.asked
                shows("프린터 찾기" if korean else "Look for Printers")
                shows("The desk one")
                shows("용지 없음" if korean else "Out of paper")             # (what the printer says is wrong)
                shot("1-before")
                time.sleep(1)
                check(near.asked == before, "the network was asked before the button was pressed")
                st.press("프린터 찾기" if korean else "Look for Printers")
                shows("Office Laser")
                shows("거실 프린터")
                check(not any("Old Printer" in t for t in st.texts()), "one that needs a driver is shown")
                shot("2-found")
                if korean:
                    st.close()
                    continue
                near.slow = 3
                st.press("Add")                                  # (the first: Office Laser)
                shows("Adding…")
                shot("3-adding")
                shows("Office Laser is added", 12)
                shot("4-added")
                check(near.ops == [f"Office_Laser\nipp://127.0.0.1:{printer.port}/ipp/print\nOffice Laser\n2nd floor"], f"the root service was asked {near.ops}")
                near.slow, near.says = 0, -errno.EHOSTUNREACH
                st.press("Add")                                  # (the other one)
                shows("The printer didn't answer")
                check(len(near.ops) == 2, f"asked {len(near.ops)} times")
                # By its address: the made-up printer that answers, at this computer's.
                near.says = 0
                x, y = st.where("192.168.0.9")
                st.ptr.click(x, y)
                time.sleep(0.3 * base.TIME_SCALE)
                st.type(f"127.0.0.1:{printer.port}")
                st.enter()
                shows("Made-up Printer is added", 20)
                check(near.ops[-1] == f"Made-up_Printer\nipp://127.0.0.1:{printer.port}/ipp/print\nMade-up Printer\nNext to the door", f"by its address, the root service was asked {near.ops}")
                shot("5-by-address")
                st.press("Remove")
                shows("The desk one is removed.")
                check(near.removed == ["Desk"], f"removing, the root service was asked {near.removed}")
                printer.close()                                  # no printer answers: nothing goes to root
                near.says = 0
                asked = near.asked
                st.press("Look Again")
                wait_for(lambda: near.asked > asked, 8, "the network to be asked again")
                wait_for(lambda: "Looking…" not in st.texts() and "Look Again" in st.texts(), 8, "the look to end")
                time.sleep(0.3 * base.TIME_SCALE)
                st.press("Add")                                  # (refused at once: "Asking…" is too quick to see)
                shows("The printer didn't answer", 30)
                check(len(near.ops) == 3, f"a printer that doesn't answer went to the root service: {near.ops}")
                near.printers = []
                st.press("Look Again")
                shows("No printer answered")
                shot("6-none")
                near.printers = [("Office Laser", "laser", ["rp=ipp/print", "ty=Example Laser 2350", "note=2nd floor", "pdl=image/urf", "Duplex=T"]),
                                 ("거실 프린터", "photo", ["rp=ipp/print", "ty=Example Photo 90", "pdl=application/pdf", "Color=T"])]
                near.says = 0
                st.close()
    finally:
        near.close()
        printer.close()
        desk.close()


@contextlib.contextmanager
def remote_desktop(work, name, again=False):
    """A desktop with a password for Remote Desktop, typed in Settings: a new one each time, and its
    own port, on this computer alone. (.turn(on), .status(), .visitor(), .password)
    `again`: the same desktop started once more: nothing is typed, and as it was left is looked at by the test."""
    with contextlib.closing(socket.socket()) as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    size_file = os.path.join(work, name + "-size.txt")       # (written: the screen is that size to a visitor)
    if os.path.exists(size_file):
        os.remove(size_file)
    with mock.patch.dict(os.environ, FBX_TEST_VNC_PORT=str(port), FBX_TEST_VNC_SIZE=size_file), Session(work, name) as s:
        def status():
            """(is it on, how many are connected, has it a password)"""
            r = call("com.freebsdx.RemoteDesktop", 1, timeout=4)
            check(r, "the desktop doesn't answer: it stands still")
            on, _, people, password = struct.unpack("<4I", struct.unpack(XBUS_FMT, r[:struct.calcsize(XBUS_FMT)])[4][:16])
            return on, people, password

        def visitor():
            c = socket.create_connection(("127.0.0.1", port), timeout=5)
            check(c.recv(12) == b"RFB 003.008\n", "it isn't a remote desktop that answers")
            return c

        st = MouseDriver(s, "settings_app", "--open", "remote")

        def flip(label):
            """Clicks the switch of that name on Settings' page."""
            st.screen()
            block = s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1]
            at = [(int(x) + int(w) // 2, int(y) + int(h) // 2) for x, y, w, h, l in
                  re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block) if l.split("|")[-1].startswith(label)]
            check(at, f"Settings has no switch \"{label}\"")
            st.ptr.click(st.ox + at[0][0], st.oy + at[0][1])

        def turn(on):
            flip("Remote desktop")
            wait_for(lambda: status()[0] == on, 5, f"it to be {'on' if on else 'off'}")

        password = None
        if not again:
            check(status() == (0, 0, 0), f"at first: {status()}")
            st.press("A new password")
            password = "".join(chr(97 + b % 26) for b in os.urandom(8))
            st.type(password)
            st.press("Set")
            wait_for(lambda: status()[2] == 1, 5, "the password to be set")
            time.sleep(0.5 * base.TIME_SCALE)                 # (Settings hears of it)
        yield types.SimpleNamespace(turn=turn, status=status, visitor=visitor, password=password, s=s, settings=st, size_file=size_file, flip=flip, port=port)
        st.close()


def s_remote_guard(work):
    """Remote Desktop and guessing: after five wrong passwords from an address it isn't heard for
    a while, not even with the right one; one who left without giving a password didn't give a
    wrong one; and a program that isn't Settings can't take "require encryption" off."""
    def answer(password, challenge):
        key = bytes(int(f"{c:08b}"[::-1], 2) for c in password.encode()[:8].ljust(8, b"\0")).hex()
        return subprocess.run(["openssl", "enc", "-des-ede3", "-nopad", "-K", key * 3], input=challenge, capture_output=True, check=True).stdout

    def exactly(c, n):
        got = bytearray()
        while len(got) < n:
            part = c.recv(n - len(got))
            check(part, f"it hung up after {len(got)} of {n} bytes")
            got += part
        return bytes(got)

    def sign_in(c, password):
        """Whether the password was taken."""
        c.settimeout(8)
        c.sendall(b"RFB 003.008\n")
        exactly(c, 3)
        c.sendall(b"\x02")
        c.sendall(answer(password, exactly(c, 16)))
        return True if exactly(c, 4) == b"\0\0\0\0" else None

    with remote_desktop(work, "remote-guard") as r:
        r.turn(1)
        for _ in range(6):                                # (viewers that connect, see a password is wanted, and go)
            r.visitor().close()
        with contextlib.closing(r.visitor()) as c:
            check(sign_in(c, r.password) is not None, "leaving without a password counted as wrong ones")
        for n in range(5):
            with contextlib.closing(r.visitor()) as c:
                check(sign_in(c, "nottheone") is None, "a wrong password is let in")
        until(lambda: "Too many wrong passwords" in r.s.read_log("compositor"), 5)
        check("Too many wrong passwords from 127.0.0.1" in r.s.read_log("compositor"), "five wrong passwords and nothing in the log")
        c = socket.create_connection(("127.0.0.1", r.port), timeout=5)
        with contextlib.closing(c):
            try:
                heard = c.recv(12)
            except (ConnectionResetError, socket.timeout):
                heard = b""
            check(heard == b"", f"heard after five wrong passwords: {heard!r}")
        check(r.status()[0] == 1, "it went off")

        # "Require encryption": on from Settings' page, and not to be taken off by any other program.
        def encrypted():
            reply = call("com.freebsdx.RemoteDesktop", 1, timeout=4)
            return struct.unpack(XBUS_FMT, reply[:struct.calcsize(XBUS_FMT)])[4][:24]
        before = encrypted()
        r.flip("Require encryption")
        until(lambda: encrypted() != before, 5)
        on = encrypted()
        check(on != before, "the switch in Settings does nothing")
        call("com.freebsdx.RemoteDesktop", 6, struct.pack("<I", 0), timeout=2)
        time.sleep(0.5 * base.TIME_SCALE)
        check(encrypted() == on, "a program that isn't Settings took \"require encryption\" off")
        check("DENIED: untrusted app attempted RemoteDesktop write" in r.s.read_log("compositor"), "nothing in the log of the refusal")


def s_remote_off(work):
    """Remote Desktop turned off in Settings: at once, and whoever is connected is put out. (The
    desktop stood still until somebody connected, and one who was could press one more key.)"""
    with remote_desktop(work, "remote-off") as r:
        turn, status, visitor = r.turn, r.status, r.visitor
        turn(1)
        turn(0)                                           # (nobody had connected)

        turn(1)
        with contextlib.closing(visitor()) as c, contextlib.closing(visitor()) as d:
            wait_for(lambda: status()[1] == 2, 5, "both to be counted")
            turn(0)
            for who in (c, d):
                who.settimeout(3)
                try:
                    check(who.recv(1) == b"", "it still talks to one who was connected")
                except ConnectionResetError:
                    pass
                except socket.timeout:
                    raise Failed("one who was connected still is")
        wait_for(lambda: status()[1] == 0, 5, "nobody to be counted")
        turn(1)
        visitor().close()
        turn(0)


def s_remote_see(work):
    """A visitor's picture of the desktop: the screen's own size, and what's on it. One who doesn't
    read what's sent holds up nobody else, a wrong password gets nothing, and one who says nothing
    is put out after ten seconds."""
    def answer(password, challenge):
        """As VNC asks: DES, with each of the password's bytes back to front (thrice the same is once)."""
        key = bytes(int(f"{c:08b}"[::-1], 2) for c in password.encode()[:8].ljust(8, b"\0")).hex()
        return subprocess.run(["openssl", "enc", "-des-ede3", "-nopad", "-K", key * 3], input=challenge, capture_output=True, check=True).stdout

    def exactly(c, n):
        got = bytearray()
        while len(got) < n:
            part = c.recv(min(n - len(got), 1 << 20))
            check(part, f"it hung up after {len(got)} of {n} bytes")
            got += part
        return bytes(got)

    def sign_in(c, password):
        """The screen's (width, height); None: refused."""
        c.settimeout(8)
        c.sendall(b"RFB 003.008\n")
        check(exactly(c, 3) == b"\x02\x13\x02", "it doesn't offer the encrypted sign-in and the password")
        c.sendall(b"\x02")
        c.sendall(answer(password, exactly(c, 16)))
        if exactly(c, 4) != b"\0\0\0\0":
            return None
        c.sendall(b"\x01")
        w, h = struct.unpack(">HH", exactly(c, 24)[:4])
        exactly(c, 9)                                     # (its name)
        return w, h

    ask = lambda c, size: c.sendall(struct.pack(">BBHHHH", 3, 0, 0, 0, *size))
    with remote_desktop(work, "remote-see") as r:
        on_screen(r.s, (0, 0, 0), "remote-see")
        with open(os.path.join(r.s.logs, "remote-see.ppm"), "rb") as f:
            shot = tuple(int(n) for n in f.read(40).split()[1:3])
        r.turn(1)
        with contextlib.closing(r.visitor()) as silent, contextlib.closing(r.visitor()) as wrong, \
             contextlib.closing(r.visitor()) as lazy, contextlib.closing(r.visitor()) as c:
            since = time.time()
            check(sign_in(wrong, "nottheone") is None, "a wrong password is let in")
            size = sign_in(c, r.password)
            check(size == shot, f"told the screen is {size}, not {shot}")
            check(sign_in(lazy, r.password) == size, "the second visitor is told another size")
            for _ in range(3):
                ask(lazy, size)                           # (and never reads it)
            for _ in range(4):
                t = time.time()
                ask(c, size)
                kind, _, count, x, y, w, h, coding = struct.unpack(">BBHHHHHi", exactly(c, 16))
                check((kind, count, x, y, coding) == (0, 1, 0, 0, 0) and (w, h) == size, f"an update of {w}x{h} at {x},{y}, for {size}")
                seen = exactly(c, w * h * 4)
                check(time.time() - t < 3 * base.TIME_SCALE, f"a picture took {time.time() - t:.1f} s")
            colours = {seen[i:i + 3] for i in range(0, len(seen), 4 * 997)}
            check(len(colours) > 5, f"nothing is seen: {len(colours)} colours")
            silent.settimeout(15)
            try:
                gone = silent.recv(1) == b""
            except ConnectionResetError:
                gone = True
            except socket.timeout:
                gone = False
            check(gone and time.time() - since > 5, "one who says nothing isn't put out, or at once")
            check(r.status()[0] == 1, "it's off")
        r.turn(0)


def s_remote_type(work):
    """A visitor types and clicks: its Ctrl is Ctrl (Ctrl+C typed a "c"), Return makes a line, the
    pointer is where it points though this computer's own mouse has moved, and a key it still held
    when it left is let go."""
    def exactly(c, n):
        got = b""
        while len(got) < n:
            part = c.recv(n - len(got))
            check(part, f"it hung up after {len(got)} of {n} bytes")
            got += part
        return got

    with remote_desktop(work, "remote-type") as r:
        r.turn(1)
        ed = MouseDriver(r.s, "texteditor")
        c = r.visitor()
        c.settimeout(8)
        c.sendall(b"RFB 003.008\n")
        exactly(c, 3)
        c.sendall(b"\x02")
        key = bytes(int(f"{b:08b}"[::-1], 2) for b in r.password.encode()[:8].ljust(8, b"\0")).hex()
        c.sendall(subprocess.run(["openssl", "enc", "-des-ede3", "-nopad", "-K", key * 3], input=exactly(c, 16), capture_output=True, check=True).stdout)
        check(exactly(c, 4) == b"\0\0\0\0", "the password isn't taken")
        c.sendall(b"\x01")

        def key(sym, down):
            c.sendall(struct.pack(">BBHI", 4, down, 0, sym))
            time.sleep(0.03 * base.TIME_SCALE)

        def tap(sym, *held):
            for k in held: key(k, 1)
            key(sym, 1)
            key(sym, 0)
            for k in reversed(held): key(k, 0)

        def point(x, y, buttons=0):
            c.sendall(struct.pack(">BBHH", 5, buttons, x, y))
            time.sleep(0.05 * base.TIME_SCALE)

        def pointer():
            reply = call("com.freebsdx.Headless", 4, timeout=4)
            return tuple(round(v) for v in struct.unpack("<2f", struct.unpack(XBUS_FMT, reply[:struct.calcsize(XBUS_FMT)])[4][:8]))

        w, h = ed.size()
        x, y = ed.ox + w // 2, ed.oy + h // 2
        for own, to in (((40, 50), (x + 3, y + 2)), ((700, 300), (x, y))):
            ed.ptr.to(*own)
            time.sleep(0.1 * base.TIME_SCALE)
            point(*to)
            wait_for(lambda: pointer() == to, 3, f"the pointer at {to}, not {pointer()}")
        ed.ptr.to(40, 50)
        time.sleep(0.1 * base.TIME_SCALE)
        point(x, y, 1)                                    # (a click where it was: said again)
        point(x, y, 0)
        check(pointer() == (x, y), f"it clicked at {pointer()}, not {(x, y)}")
        CTRL, SHIFT, RETURN, END = 0xFFE3, 0xFFE1, 0xFF0D, 0xFF57
        for ch in "ab": tap(ord(ch))
        tap(ord("C"), SHIFT)
        wait_for(lambda: "abC" in ed.texts(), 5, f"what it typed: {ed.texts()[-6:]}")
        tap(ord("a"), CTRL)
        tap(ord("c"), CTRL)
        tap(END)
        tap(RETURN)
        tap(ord("v"), CTRL)
        wait_for(lambda: ed.texts().count("abC") == 2, 5, f"copied and pasted on another line: {ed.texts()[-6:]}")
        # It leaves with a letter down: the letter isn't typed for ever.
        key(ord("z"), 1)
        c.close()
        wait_for(lambda: r.status()[1] == 0, 5, "nobody to be counted")
        time.sleep(0.3 * base.TIME_SCALE)
        zs = lambda: sum(t.count("z") for t in ed.texts() if t.startswith("abC"))
        first = zs()
        time.sleep(1.2 * base.TIME_SCALE)
        check(1 <= zs() == first, f"the key it held goes on being typed: {first}, then {zs()}")
        ed.close()
        r.turn(0)


def s_remote_kept(work):
    """Remote Desktop over a restart of the desktop: the password is kept (in a file its owner
    alone reads), and so is whether it was on. Left off it stays off; left on it's on again
    without anyone signing in, and the old password is the one that's taken."""
    def answer(password, challenge):
        key = bytes(int(f"{c:08b}"[::-1], 2) for c in password.encode()[:8].ljust(8, b"\0")).hex()
        return subprocess.run(["openssl", "enc", "-des-ede3", "-nopad", "-K", key * 3], input=challenge, capture_output=True, check=True).stdout

    def taken(c, password):
        c.settimeout(8)
        c.sendall(b"RFB 003.008\n")
        got = b""
        while len(got) < 3:
            got += c.recv(3 - len(got))
        c.sendall(b"\x02")
        challenge = b""
        while len(challenge) < 16:
            challenge += c.recv(16 - len(challenge))
        c.sendall(answer(password, challenge))
        result = b""
        while len(result) < 4:
            part = c.recv(4 - len(result))
            if not part:
                break
            result += part
        return result == b"\0\0\0\0"

    with remote_desktop(work, "remote-kept") as r:
        password = r.password
        r.turn(1)
        r.turn(0)
        kept = [os.path.join(d, f) for d, _, fs in os.walk(r.s.home) for f in fs if f == "remote-desktop-password"]
        check(len(kept) == 1 and os.stat(kept[0]).st_mode & 0o777 == 0o600 and open(kept[0]).read() == password, f"the password's file: {kept}")
    with remote_desktop(work, "remote-kept", again=True) as r:
        check(r.status() == (0, 0, 1), f"left off with a password, after a restart: {r.status()}")
        r.turn(1)
    with remote_desktop(work, "remote-kept", again=True) as r:
        wait_for(lambda: r.status()[0] == 1, 5, f"it to be on again as it was left: {r.status()}")
        check(r.status()[2] == 1, "on again without its password")
        with contextlib.closing(r.visitor()) as c:
            check(taken(c, password), "the password from before the restart isn't taken")
        with contextlib.closing(r.visitor()) as c:
            check(not taken(c, "x" + password[:5]), "a wrong password is taken after the restart")
        r.turn(0)


def s_remote_viewer(work):
    """A visitor that talks as real viewers do. It says how it wants its pixels (16 bits) and
    that it unpacks ZRLE: the screen comes packed, much smaller, and unpacks to what's on it.
    Asked for what's new, only the part of the screen that changed comes. One that takes
    nothing packed gets its pixels as they are, in its own byte order; one that asks for a
    colour map is put out."""
    import zlib

    def answer(password, challenge):
        key = bytes(int(f"{c:08b}"[::-1], 2) for c in password.encode()[:8].ljust(8, b"\0")).hex()
        return subprocess.run(["openssl", "enc", "-des-ede3", "-nopad", "-K", key * 3], input=challenge, capture_output=True, check=True).stdout

    def exactly(c, n):
        got = bytearray()
        while len(got) < n:
            part = c.recv(min(n - len(got), 1 << 20))
            check(part, f"it hung up after {len(got)} of {n} bytes")
            got += part
        return bytes(got)

    def sign_in(c, password):
        c.settimeout(8)
        c.sendall(b"RFB 003.008\n")
        check(exactly(c, 3) == b"\x02\x13\x02", "it doesn't offer the encrypted sign-in and the password")
        c.sendall(b"\x02")
        c.sendall(answer(password, exactly(c, 16)))
        check(exactly(c, 4) == b"\0\0\0\0", "the password isn't taken")
        c.sendall(b"\x01")
        w, h = struct.unpack(">HH", exactly(c, 24)[:4])
        exactly(c, 9)                                     # (its name)
        return w, h

    pixels = lambda c, *f: c.sendall(struct.pack(">B3xBBBBHHHBBB3x", 0, *f))
    codings = lambda c, *e: c.sendall(struct.pack(f">BxH{len(e)}i", 2, len(e), *e))
    ask = lambda c, size, new: c.sendall(struct.pack(">BBHHHH", 3, new, 0, 0, *size))
    to565 = lambda r, g, b: ((r * 31 + 127) // 255) << 11 | ((g * 63 + 127) // 255) << 5 | (b * 31 + 127) // 255

    shapes = []                                           # the pointer shapes sent: (hot x, hot y, w, h, pixels, mask)

    def update(c, unpacker):
        """An update's rectangles of the screen (a pointer's shape goes to `shapes`): (x, y, w, h, coding, its 16-bit pixels a row after another)."""
        kind, count = struct.unpack(">BxH", exactly(c, 4))
        check(kind == 0, f"not an update: message {kind}")
        rects = []
        for _ in range(count):
            x, y, w, h, coding = struct.unpack(">HHHHi", exactly(c, 12))
            if coding == -239:                            # the pointer's shape: pixels, then where it is
                shapes.append((x, y, w, h, exactly(c, w * h * 2), exactly(c, (w + 7) // 8 * h)))
                continue
            check(coding == 16, f"a rectangle that isn't packed: coding {coding}")
            packed = exactly(c, struct.unpack(">I", exactly(c, 4))[0])
            tiles, at, out = unpacker.decompress(packed), 0, [0] * (w * h)
            px = lambda i: tiles[i] | tiles[i + 1] << 8
            for ty in range(0, h, 64):
                for tx in range(0, w, 64):
                    tw, th = min(64, w - tx), min(64, h - ty)
                    sub, at = tiles[at], at + 1
                    if sub == 0:
                        for yy in range(th):
                            for xx in range(tw):
                                out[(ty + yy) * w + tx + xx] = px(at)
                                at += 2
                    elif sub == 1:
                        v, at = px(at), at + 2
                        for yy in range(th):
                            out[(ty + yy) * w + tx:(ty + yy) * w + tx + tw] = [v] * tw
                    else:
                        check(2 <= sub <= 16, f"a tile of a kind that isn't sent: {sub}")
                        palette = [px(at + 2 * i) for i in range(sub)]
                        at += 2 * sub
                        bits = 1 if sub == 2 else 2 if sub <= 4 else 4
                        row = (tw * bits + 7) // 8
                        for yy in range(th):
                            for xx in range(tw):
                                out[(ty + yy) * w + tx + xx] = palette[(tiles[at + xx * bits // 8] >> (8 - bits - xx * bits % 8)) & ((1 << bits) - 1)]
                            at += row
            check(at == len(tiles), f"{len(tiles) - at} bytes over after the last tile")
            rects.append((x, y, w, h, len(packed), out))
        return rects

    def screen(s, name):
        """The screen as the test sees it: (w, h, its RGB bytes)."""
        on_screen(s, (0, 0, 0), name)
        with open(os.path.join(s.logs, name + ".ppm"), "rb") as f:
            data = f.read()
        head = data.split(b"\n", 3)
        w, h = (int(n) for n in head[1].split())
        return w, h, head[3]

    with remote_desktop(work, "remote-viewer") as r:
        r.turn(1)
        with contextlib.closing(r.visitor()) as c, contextlib.closing(r.visitor()) as plain, contextlib.closing(r.visitor()) as mapped:
            size = sign_in(c, r.password)
            pixels(c, 16, 16, 0, 1, 31, 63, 31, 11, 5, 0)       # 16 bits: red 5, green 6, blue 5
            codings(c, 16, 5, 0, -223, -239)                      # ZRLE first, ones we don't send, and the pointer's shape
            unpacker = zlib.decompressobj()
            ask(c, size, 0)
            whole = update(c, unpacker)
            check(len(whole) == 1 and whole[0][:4] == (0, 0, *size), f"all of the screen, in one: {[w[:4] for w in whole]}")
            # With it the pointer: an arrow, white with a dark edge, pointing with its top left.
            check(len(shapes) == 1, f"the pointer's shape came {len(shapes)} times with the first picture")
            hx, hy, sw, sh, spx, mask = shapes[0]
            there = [(x, y) for y in range(sh) for x in range(sw) if mask[y * ((sw + 7) // 8) + x // 8] & 0x80 >> x % 8]
            check(40 < len(there) < sw * sh // 2, f"the pointer is {len(there)} pixels of {sw}x{sh}")
            check(hx <= min(x for x, _ in there) + 2 and hy <= min(y for _, y in there) + 2, f"an arrow that points with {hx},{hy}")
            colours = {spx[(y * sw + x) * 2] | spx[(y * sw + x) * 2 + 1] << 8 for x, y in there}
            check(0xffff in colours and min(colours) < 0x2104, f"it isn't white with a dark edge: {sorted(colours)[:6]}")
            check(whole[0][4] < size[0] * size[1] * 2 // 8, f"it's hardly packed: {whole[0][4]} bytes for {size[0] * size[1] * 2}")
            w, h, rgb = screen(r.s, "remote-viewer")
            check((w, h) == size, f"the screen is {w}x{h}, told {size}")
            seen = whole[0][5]
            spots = range(0, w * h, 997)
            same = sum(seen[i] == to565(*rgb[i * 3:i * 3 + 3]) for i in spots)
            check(same > len(spots) * 0.97, f"what unpacks isn't what's on the screen: {same} of {len(spots)} spots")

            # What's new: Settings on another page, a part of the screen and not all of it;
            # and that unpacked over the first is the screen again.
            ask(c, size, 1)
            r.settings.press("Display")
            time.sleep(1.0 * base.TIME_SCALE)
            new = update(c, unpacker)
            for _ in range(20):                                   # (until it has stopped changing)
                for x, y, nw, nh, _, out in new:
                    for row in range(nh):
                        seen[(y + row) * w + x:(y + row) * w + x + nw] = out[row * nw:(row + 1) * nw]
                ask(c, size, 1)
                c.settimeout(1.0 * base.TIME_SCALE)
                try:
                    more = update(c, unpacker)
                except socket.timeout:
                    more = None
                c.settimeout(8)
                if more is None:
                    break
                new += more
            area = sum(n[2] * n[3] for n in new)
            check(new and max(n[2] * n[3] for n in new) < size[0] * size[1] // 2, f"after Settings changed its page, {area} pixels of {size[0] * size[1]} came")
            # (Settings may change it on the way, from the arrow and back, on a busy computer.)
            check(all(a != b for a, b in zip(shapes, shapes[1:])), f"the same pointer was sent again: {[x[:4] for x in shapes]}")
            w, h, rgb = screen(r.s, "remote-viewer-new")
            same = sum(seen[i] == to565(*rgb[i * 3:i * 3 + 3]) for i in spots)
            check(same > len(spots) * 0.97, f"what's new, over what was, isn't the screen: {same} of {len(spots)} spots")
            r.settings.reveal("Remote Desktop", side=0.1)         # (below the edge: the list is longer than the window)
            r.settings.press("Remote Desktop")
            time.sleep(1.0 * base.TIME_SCALE)

            # One that unpacks nothing: its own 32 bits, the high byte first, blue highest.
            check(sign_in(plain, r.password) == size, "the second visitor is told another size")
            pixels(plain, 32, 24, 1, 1, 255, 255, 255, 0, 8, 16)
            codings(plain, 0)
            ask(plain, size, 0)                                   # (and no pointer: it didn't ask for one)
            kind, count, x, y, pw, ph, coding = struct.unpack(">BxHHHHHi", exactly(plain, 16))
            check((kind, count, x, y, pw, ph, coding) == (0, 1, 0, 0, *size, 0), f"not the whole screen as it is: {(kind, count, x, y, pw, ph, coding)}")
            raw = exactly(plain, pw * ph * 4)
            w, h, rgb = screen(r.s, "remote-viewer-plain")
            same = sum(raw[i * 4:i * 4 + 4] == bytes((0, rgb[i * 3 + 2], rgb[i * 3 + 1], rgb[i * 3])) for i in spots)
            check(same > len(spots) * 0.97, f"its pixels aren't the screen's in its order: {same} of {len(spots)} spots")

            # A colour map can't be sent: that one is put out, the others stay.
            sign_in(mapped, r.password)
            pixels(mapped, 8, 8, 0, 0, 7, 7, 3, 0, 3, 6)
            mapped.settimeout(5)
            try:
                gone = mapped.recv(1) == b""
            except ConnectionResetError:
                gone = True
            check(gone, "one that asks for a colour map isn't put out")
            ask(plain, size, 0)
            check(exactly(plain, 16)[:4] == b"\0\0\0\x01", "the others were put out with it")
            exactly(plain, size[0] * size[1] * 4)

            # The clipboard, both ways. `plain` knows the protocol's own cut text (ISO 8859-1);
            # `wide` the Extended Clipboard, which carries Korean.
            TEXT, CAPS, REQUEST, PEEK, NOTIFY, PROVIDE = 1, 1 << 24, 1 << 25, 1 << 26, 1 << 27, 1 << 28

            def cut(v):
                """A cut-text message from the desktop: its text, or (flags, what's with them)."""
                kind, length = struct.unpack(">B3xi", exactly(v, 8))
                check(kind == 3, f"not cut text: message {kind}")
                body = exactly(v, abs(length))
                return body if length >= 0 else (struct.unpack(">I", body[:4])[0], body[4:])

            send = lambda v, flags, more=b"": v.sendall(struct.pack(">B3xiI", 6, -(4 + len(more)), flags) + more)
            pack = lambda text: zlib.compress(struct.pack(">I", len(text) + 1) + text + b"\0")

            with contextlib.closing(r.visitor()) as wide, contextlib.closing(r.visitor()) as other:
                for v in (wide, other):
                    sign_in(v, r.password)
                    codings(v, 0, 0xc0a1e5ce - (1 << 32))
                    check(cut(v) == (CAPS | TEXT | REQUEST | PEEK | NOTIFY | PROVIDE, struct.pack(">I", 8 << 20)), "it doesn't say what it takes of the clipboard")
                time.sleep(0.5)                                   # (all are in their loops)

                # What one visitor copies is on the desktop's clipboard: the others are told,
                # and given it when they paste.
                plain.sendall(struct.pack(">B3xI", 6, 7) + b"caf\xe9\r\nx")
                for v in (wide, other):
                    check(cut(v) == (NOTIFY | TEXT, b""), "another visitor isn't told there's text")
                send(wide, REQUEST | TEXT)
                flags, packed = cut(wide)
                check(flags == PROVIDE | TEXT and zlib.decompress(packed) == struct.pack(">I", 9) + "caf\u00e9\r\nx\0".encode(), f"what it's given to paste: {zlib.decompress(packed)}")

                # Korean: asked for when the visitor says it has copied, whole for one that
                # knows UTF-8, question marks for one that doesn't, and not sent back to its own.
                korean = "\ud55c\uae00\r\n\ub458".encode()
                send(wide, NOTIFY | TEXT)
                check(cut(wide) == (REQUEST | TEXT, b""), "told a visitor has copied, it doesn't ask for it")
                send(wide, PROVIDE | TEXT, pack(korean))
                check(cut(other) == (NOTIFY | TEXT, b""), "another visitor isn't told of the Korean")
                send(other, REQUEST | TEXT)
                flags, packed = cut(other)
                check(flags == PROVIDE | TEXT and zlib.decompress(packed) == struct.pack(">I", len(korean) + 1) + korean + b"\0", f"the Korean, pasted: {zlib.decompress(packed)}")
                check(cut(plain) == b"??\n?", "one that knows only 8859-1 isn't sent it as that")
                send(wide, PEEK)                                  # (its own didn't come back: this is next)
                check(cut(wide) == (NOTIFY | TEXT, b""), "its own text came back to it, or a peek isn't answered")

                # More than is taken: that one is put out.
                wide.sendall(struct.pack(">B3xI", 6, 64 << 20))
                wide.settimeout(5)
                try:
                    gone = wide.recv(1) == b""
                except ConnectionResetError:
                    gone = True
                check(gone, "one that says it has 64 MB of text isn't put out")

            # The encrypted sign-in (VeNCrypt's X509Vnc): the connection is in TLS before the
            # password is asked for, with the certificate the desktop says it has, and all
            # that follows is in it. The key is in a file only its owner reads.
            import hashlib, ssl
            with contextlib.closing(r.visitor()) as bare:
                bare.settimeout(8)
                bare.sendall(b"RFB 003.008\n")
                check(exactly(bare, 3) == b"\x02\x13\x02", "the encrypted sign-in isn't offered first")
                bare.sendall(b"\x13")
                check(exactly(bare, 2) == b"\0\x02", "not VeNCrypt 0.2")
                bare.sendall(b"\0\x02")
                check(exactly(bare, 6) == b"\0\x01" + struct.pack(">I", 261), "its version isn't taken, or the way isn't X509Vnc alone")
                bare.sendall(struct.pack(">I", 261))
                check(exactly(bare, 1) == b"\x01", "it doesn't say to go on")
                trust = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                trust.check_hostname = False
                trust.verify_mode = ssl.CERT_NONE                 # (signed by itself: checked by its sum, below)
                with trust.wrap_socket(bare) as enc:
                    check(enc.version() in ("TLSv1.2", "TLSv1.3"), f"an old TLS: {enc.version()}")
                    shown = hashlib.sha256(enc.getpeercert(True)).hexdigest().upper()
                    said = re.findall(r"certificate SHA-256 ([0-9A-F:]+)", r.s.read_log("compositor"))
                    check(said and said[-1].replace(":", "") == shown, f"the certificate isn't the one the desktop says: {said} / {shown}")
                    enc.sendall(answer(r.password, exactly(enc, 16)))
                    check(exactly(enc, 4) == b"\0\0\0\0", "the password isn't taken in TLS")
                    enc.sendall(b"\x01")
                    check(struct.unpack(">HH", exactly(enc, 24)[:4]) == size, "told another size in TLS")
                    exactly(enc, 9)
                    codings(enc, 0)
                    ask(enc, size, 0)
                    check(struct.unpack(">BxHHHHHi", exactly(enc, 16)) == (0, 1, 0, 0, *size, 0), "not the whole screen in TLS")
                    raw = exactly(enc, size[0] * size[1] * 4)
                    w, h, rgb = screen(r.s, "remote-viewer-tls")
                    same = sum(raw[i * 4:i * 4 + 3] == rgb[i * 3:i * 3 + 3][::-1] for i in spots)
                    check(same > len(spots) * 0.97, f"the picture in TLS isn't the screen: {same} of {len(spots)} spots")
            # A wrong password in TLS is refused as it is without.
            with contextlib.closing(r.visitor()) as bare:
                bare.settimeout(8)
                bare.sendall(b"RFB 003.008\n")
                exactly(bare, 3)
                bare.sendall(b"\x13\0\x02")
                exactly(bare, 8)
                bare.sendall(struct.pack(">I", 261))
                exactly(bare, 1)
                with trust.wrap_socket(bare) as enc:
                    enc.sendall(answer("wrong" + r.password[:3], exactly(enc, 16)))
                    check(exactly(enc, 4) == b"\0\0\0\x01", "a wrong password is taken in TLS")
            keys = [os.path.join(d, f) for d, _, fs in os.walk(r.s.home) for f in fs if f == "remote-desktop.pem"]
            check(len(keys) == 1 and os.stat(keys[0]).st_mode & 0o777 == 0o600, f"the key's file: {[(k, oct(os.stat(k).st_mode)) for k in keys]}")
            # One that asks for a way we don't speak (TLSNone: no password) is put out.
            with contextlib.closing(r.visitor()) as bare:
                bare.settimeout(8)
                bare.sendall(b"RFB 003.008\n")
                exactly(bare, 3)
                bare.sendall(b"\x13\0\x02")
                exactly(bare, 8)
                bare.sendall(struct.pack(">I", 257))
                try:
                    gone = bare.recv(1) == b""
                except ConnectionResetError:
                    gone = True
                check(gone, "asked for TLS without a password, it goes on")

            # "Require encryption" in Settings: those connected are put out, the encrypted
            # sign-in is the one way in, and one that picks the plain way anyway is put out.
            # It's kept for the next start. Settings shows the certificate's sum.
            def whole():
                reply = call("com.freebsdx.RemoteDesktop", 1, timeout=4)
                check(reply, "the desktop doesn't answer: it stands still")
                p = struct.unpack(XBUS_FMT, reply[:struct.calcsize(XBUS_FMT)])[4]
                return struct.unpack("<5I", p[:20]) + (p[20:120].split(b"\0")[0].decode(),)

            check(whole()[4] == 0 and whole()[5].replace(":", "") == shown, f"at first not required, with the certificate's sum: {whole()}")
            r.flip("Require encryption")
            wait_for(lambda: whole()[4] == 1 and whole()[0] == 1, 8, f"encryption to be required, and it on again: {whole()}")
            plain.settimeout(5)
            try:
                left = b"x"
                while left:
                    left = plain.recv(1 << 16)
            except (ConnectionResetError, socket.timeout) as e:
                check(not isinstance(e, socket.timeout), "one who was connected unencrypted stays")
            with contextlib.closing(r.visitor()) as bare:
                bare.settimeout(8)
                bare.sendall(b"RFB 003.008\n")
                check(exactly(bare, 2) == b"\x01\x13", "another way in than the encrypted is offered")
                bare.sendall(b"\x02")
                try:
                    gone = bare.recv(1) == b""
                except ConnectionResetError:
                    gone = True
                check(gone, "one that takes the plain way anyway is let go on")
            with contextlib.closing(r.visitor()) as bare:
                bare.settimeout(8)
                bare.sendall(b"RFB 003.008\n")
                exactly(bare, 2)
                bare.sendall(b"\x13\0\x02")
                exactly(bare, 8)
                bare.sendall(struct.pack(">I", 261))
                exactly(bare, 1)
                with trust.wrap_socket(bare) as enc:
                    check(hashlib.sha256(enc.getpeercert(True)).hexdigest().upper() == shown, "another certificate after it was turned off and on")
                    enc.sendall(answer(r.password, exactly(enc, 16)))
                    check(exactly(enc, 4) == b"\0\0\0\0", "the encrypted sign-in isn't taken when it's required")
            kept = [os.path.join(d, f) for d, _, fs in os.walk(r.s.home) for f in fs if f == "remote-desktop-encrypted"]
            check(len(kept) == 1 and open(kept[0]).read().split() == ["1"], f"it isn't kept for the next start: {kept}")
            pairs = [shown[i:i + 2] for i in range(0, 64, 2)]
            texts = [t for _, _, t in r.settings.screen()]
            check(":".join(pairs[:16]) in texts and ":".join(pairs[16:]) in texts, f"Settings doesn't show the certificate's sum: {texts[-6:]}")
            r.flip("Require encryption")
            wait_for(lambda: whole()[4] == 0, 5, "encryption not to be required again")
            plain = r.visitor()                                   # (for what follows: one that knows the plain way)
            check(sign_in(plain, r.password) == size, "the plain way isn't back")
            pixels(plain, 32, 24, 1, 1, 255, 255, 255, 0, 8, 16)
            codings(plain, 0)

            # The screen becomes another size (as when another monitor is plugged in). A
            # visitor that can be told is, in an update of that alone, and then gets all of
            # the new screen; one that can't gets what fits; one who comes now is told the new.
            with contextlib.closing(r.visitor()) as sized, contextlib.closing(r.visitor()) as late:
                check(sign_in(sized, r.password) == size, "told another size before it changed")
                codings(sized, 0, -223)
                ask(sized, size, 0)
                check(struct.unpack(">BxHHHHHi", exactly(sized, 16)) == (0, 1, 0, 0, *size, 0), "not the whole screen at first")
                exactly(sized, size[0] * size[1] * 4)
                small = (800, 600)
                with open(r.size_file + ".new", "w") as f:
                    f.write("%d %d\n" % small)
                os.replace(r.size_file + ".new", r.size_file)
                ask(sized, size, 1)
                r.settings.press("Display")                       # (drawn again, as a screen of a new size is)
                check(struct.unpack(">BxHHHHHi", exactly(sized, 16)) == (0, 1, 0, 0, *small, -223), "it isn't told the screen's new size")
                ask(sized, small, 1)                              # (what's new: all of it, as it has none of it)
                check(struct.unpack(">BxHHHHHi", exactly(sized, 16)) == (0, 1, 0, 0, *small, 0), "after the new size, not all of the new screen")
                raw = exactly(sized, small[0] * small[1] * 4)
                w, h, rgb = screen(r.s, "remote-viewer-small")
                at = [(x, y) for y in range(3, small[1], 41) for x in range(5, small[0], 37)]
                same = sum(raw[(y * small[0] + x) * 4:(y * small[0] + x) * 4 + 3] == rgb[(y * w + x) * 3:(y * w + x) * 3 + 3][::-1] for x, y in at)
                check(same > len(at) * 0.97, f"the new screen's picture isn't its top left: {same} of {len(at)} spots")
                ask(plain, size, 0)
                check(struct.unpack(">BxHHHHHi", exactly(plain, 16)) == (0, 1, 0, 0, *small, 0), "one that can't be told isn't sent what fits")
                exactly(plain, small[0] * small[1] * 4)
                check(sign_in(late, r.password) == small, "one who comes after isn't told the new size")
            plain.close()

            # A still screen, with a visitor waiting for what's new: no pictures of it are
            # taken meanwhile (they were, twenty a second). And what then changes comes.
            with contextlib.closing(r.visitor()) as still:
                now = sign_in(still, r.password)
                codings(still, 0)
                ask(still, now, 0)
                check(struct.unpack(">BxHHHHHi", exactly(still, 16)) == (0, 1, 0, 0, *now, 0), "not the whole screen for the one who waits")
                exactly(still, now[0] * now[1] * 4)
                ask(still, now, 1)
                taken = lambda: r.s.read_log("compositor").count("captureToShm:")
                time.sleep(1.5)
                before = taken()
                time.sleep(3.0)
                check(taken() - before <= 12, f"{taken() - before} pictures of a still screen were taken in three seconds")
                r.settings.press("Remote Desktop")
                kind, count = struct.unpack(">BxH", exactly(still, 4))
                check(kind == 0 and count >= 1, "after a still while, what changes doesn't come")
        r.turn(0)


def s_settings_korean(work):
    """Settings on a Korean desktop: what it puts together itself (the battery's line, the day,
    the question before a restart, what's wrong with a new account) is in Korean too."""
    batt, home = os.path.join(work, "settings-korean.txt"), os.path.join(work, "settings-korean", "home")
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, ".freebsdx-locale"), "w") as f:
        f.write("ko_KR.UTF-8\n")
    with open(batt, "w") as f:
        f.write("0 80 1 8000 26000 33000\n")
    with mock.patch.dict(os.environ, FBX_TEST_BATTERY=batt, FBX_LOCALE="ko_KR.UTF-8"), Session(work, "settings-korean") as s:
        def shows(st, what):
            wait_for(lambda: any(re.search(what, t) for t in st.texts()), 8, f"{what} in {st.texts()[:50]}")
        st = MouseDriver(s, "settings_app", "--open", "battery")
        shows(st, r"^80% — 3시간 15분 남음  \(배터리 사용 중\)$")
        st.press("다시 시작")
        shows(st, r"^컴퓨터를 다시 시작할까요\?")
        shows(st, "^지금 다시 시작$")
        st.press("취소")
        st.close()
        st = MouseDriver(s, "settings_app", "--open", "timezone")
        shows(st, r"\d+년 \d+월 \d+일 .요일")
        st.close()
        # And each page: no sentence of its own in English (names are; Accounts has the people's).
        names = {"WireGuard VPN", "Adobe RGB"}
        for page in ("wifi", "resolution", "darkmode", "multitasking", "outputs", "notifications", "autolock", "speed", "allowed", "disks",
                     "contrast", "remotedesktop", "about", "services"):
            st = MouseDriver(s, "settings_app", "--open", page)
            time.sleep(0.4 * base.TIME_SCALE)
            left = [t.strip() for x, _, t in st.screen() if x > 270 and re.search(r"[A-Za-z]{3,} [A-Za-z]{2,}", t) and not re.search("[가-힣]", t)]
            check(set(left) <= names, f"{page}: in English: {left}")
            st.close()


def wifi_name(t):
    """A network's name, as Settings lists it: after its signal (bars, no letters), and before
    its lock."""
    parts = t.strip().split("  ")
    return parts[1] if len(parts) > 1 and not any(c.isalnum() for c in parts[0]) else parts[0]


def s_wifi_all(work):
    """Settings lists every network the scan found, each once: it showed the first alone. The
    arrows go through them, and Tab goes past them.
    Against a fake wpa_supplicant (FBX_TEST_WPA), as in quick-wifi."""
    names = ["Harbour", "Library", "Meadow", "Station"]
    found = "bssid / frequency / signal level / flags / ssid\n" + "".join(
        f"02:00:00:00:00:0{i}\t2412\t-{40 + 10 * i}\t[WPA2-PSK-CCMP][ESS]\t{n}\n" for i, n in enumerate(names))
    fake, stop = tempfile.mkdtemp(prefix="fbx-wpa."), threading.Event()
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(os.path.join(fake, "wlan0"))
    srv.settimeout(0.2)
    def serve():
        while not stop.is_set():
            try: cmd, who = srv.recvfrom(4096)
            except OSError: continue
            say = {b"STATUS": b"wpa_state=DISCONNECTED\n", b"SCAN_RESULTS": found.encode()}.get(cmd, b"OK\n")
            try: srv.sendto(say, who)
            except OSError: pass
    threading.Thread(target=serve, daemon=True).start()
    try:
        with mock.patch.dict(os.environ, FBX_TEST_WPA=fake), Session(work, "wifi-all") as s:
            st = MouseDriver(s, "settings_app", "--open", "network")
            listed = lambda: [n for t in st.texts() for n in names if wifi_name(t) == n]
            st.press("Scan")
            wait_for(lambda: listed(), 15, f"a network to be listed: {st.texts()[:40]}")
            wait_for(lambda: sorted(listed()) == names, 5, f"all of {names}, not {listed()}")
            st.press("Scan")                            # (and again: each once still)
            time.sleep(4.0 * base.TIME_SCALE)
            wait_for(lambda: sorted(listed()) == names, 5, f"each once after another scan, not {listed()}")
            # One stop for Tab, with the arrows in it.
            order, on, seen = listed(), lambda: wifi_name(keyboard_on(st) or ""), []
            while len(seen) < 60 and not (seen and seen[-1].startswith(tuple(names))):
                st.key(15)
                seen.append(on())
            check(seen[-1].startswith(order[0]), f"Tab doesn't come to {order[0]}: {seen}")
            st.key(108); st.key(108); st.key(103)       # Down, Down, Up
            wait_for(lambda: on().startswith(order[1]), 5, f"the keyboard on {order[1]}, by the arrows, not {on()!r}")
            st.key(15)
            wait_for(lambda: on() and not on().startswith(tuple(names)), 5, f"Tab to leave the networks, not {on()!r}")
            st.close()
    finally:
        stop.set()
        srv.close()
        shutil.rmtree(fake, ignore_errors=True)


def s_wifi_deaf(work):
    """A Wi-Fi card that didn't start right hears nothing for ever ("iwm_init_hw failed" at the
    start, 2026-12-29): looking for networks stops and starts it, once. And joining one in
    Settings: the networks come without "Scan", choosing one asks for its password, which can't
    be read, and Enter joins. A wrong password is said to be, and that network isn't kept (it was
    listed as saved, and joined with the wrong password from then on); one that takes some seconds
    to be joined is waited for (it was given up after three). Against a fake wpa_supplicant and root helper, as in quick-wifi."""
    heard, started, fake, stop = [], [False], tempfile.mkdtemp(prefix="fbx-wpa."), threading.Event()
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(os.path.join(fake, "wlan0"))
    srv.settimeout(0.2)
    root = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    root.settimeout(0.2)
    joins, asked = [None], [0.0]             # what comes of joining: nothing, "wrong", "slow"
    HEAD = "bssid / frequency / signal level / flags / ssid\n"
    def serve():
        while not stop.is_set():
            try: cmd, who = srv.recvfrom(4096)
            except OSError: continue
            cmd = cmd.decode()
            heard.append(cmd)
            found = HEAD + ("02:00:00:00:00:01\t2412\t-50\t[WPA2-PSK-CCMP][ESS]\tHarbour\n" if started[0] else "")
            say = {"STATUS": "wpa_state=DISCONNECTED\n", "SCAN_RESULTS": found}.get(cmd, "OK\n")
            if joins[0]:
                if cmd == "SELECT_NETWORK 7": asked[0] = time.monotonic()
                if cmd == "ADD_NETWORK": say = "7\n"
                if cmd == "LIST_NETWORKS":
                    say = "network id / ssid / bssid / flags\n1\tAttic\tany\t\n"
                    if asked[0]: say += "7\tHarbour\tany\t" + ("[TEMP-DISABLED]" if joins[0] == "wrong" else "") + "\n"
                if cmd == "STATUS" and joins[0] == "slow" and asked[0] and time.monotonic() - asked[0] > 7:
                    say = "id=7\nssid=Harbour\nwpa_state=COMPLETED\n"
            try: srv.sendto(say.encode(), who)
            except OSError: pass
    def helper():
        while not stop.is_set():
            try: c, _ = root.accept()
            except OSError: continue
            with c:
                c.settimeout(2)
                try:
                    m = c.recv(4096)
                    magic, ver, _, serial, a, b = struct.unpack("=IHHIII", m[:20])
                    what = m[20:20 + a].decode() + " " + m[20 + a:20 + a + b].decode()
                    heard.append("root " + what)
                    if what == "net.wlan wlan0:1": started[0] = True
                    c.send(struct.pack("=IHHIi", magic, ver, 8, serial, 0))
                except (OSError, struct.error): pass
    threading.Thread(target=serve, daemon=True).start()
    try:
        with mock.patch.dict(os.environ, FBX_TEST_WPA=fake), Session(work, "wifi-deaf") as s:
            root.bind(os.path.join(s.runtime, "no-xsessiond"))
            root.listen(4)
            threading.Thread(target=helper, daemon=True).start()
            st = MouseDriver(s, "settings_app", "--open", "network")
            has = lambda what: any(what in t for t in st.texts())
            wait_for(lambda: has("Harbour"), 20, f"the network, with the card started again: {heard}")
            power = lambda: [h for h in heard if h.startswith("root net.wlan")]
            check(power() == ["root net.wlan wlan0:0", "root net.wlan wlan0:1"], f"off and on again, not {power()}")
            check("RECONNECT" in heard, f"the saved networks weren't tried again: {heard}")
            check(not has("Connect to:"), "a password asked for before a network was chosen")

            st.press(next(t for t in st.texts() if wifi_name(t) == "Harbour"))
            wait_for(lambda: has("Connect to: Harbour"), 5, f"which network the password is for: {st.texts()}")
            time.sleep(0.5 * base.TIME_SCALE)
            st.type("open sesame")
            time.sleep(0.5 * base.TIME_SCALE)
            check(not has("sesame"), "the password can be read")
            check("ADD_NETWORK" not in heard, "joined before it was asked to")
            st.enter()
            wait_for(lambda: "ADD_NETWORK" in heard, 8, f"Enter to join: {heard}")
            # (The fake takes no new network: that's said, and nothing goes on as if it did.)
            wait_for(lambda: not has("Connecting to") and not has("Connect to:"), 8, f"an end to connecting: {st.texts()}")
            def join(how):
                joins[0], asked[0] = how, 0.0
                del heard[:]
                st.press(next(t for t in st.texts() if wifi_name(t) == "Harbour"))
                wait_for(lambda: has("Connect to: Harbour"), 5, f"to be asked for the password again: {st.texts()}")
                time.sleep(0.5 * base.TIME_SCALE)
                st.type("open sesame")
                time.sleep(0.5 * base.TIME_SCALE)
                st.enter()
                wait_for(lambda: "SELECT_NETWORK 7" in heard, 8, f"it to be tried: {heard}")
            join("wrong")
            wait_for(lambda: "REMOVE_NETWORK 7" in heard, 15, f"what couldn't be joined not to be kept: {heard}")
            wait_for(lambda: "REASSOCIATE" in heard, 5, f"back to the saved ones: {heard}")
            check("SET_NETWORK 1 disabled 0" in heard, f"the saved one is left off: {heard}")
            wait_for(lambda: not has("Connecting to"), 8, f"an end to connecting: {st.texts()}")
            join("slow")
            wait_for(lambda: "SET_NETWORK 1 disabled 0" in heard, 25, f"an end to joining: {heard}")
            time.sleep(1.0 * base.TIME_SCALE)
            check("REMOVE_NETWORK 7" not in heard, "one that took seven seconds to join was given up")
            joins[0] = None
            wait_for(lambda: not has("Connecting to"), 8, f"an end to connecting: {st.texts()}")
            started[0] = False                              # heard nothing again, at once: left alone
            st.press("Scan")
            wait_for(lambda: has("Nothing found"), 10, f"that there's none: {st.texts()}")
            check(not power(), f"off and on time after time: {power()}")     # (`heard` was emptied at each join)
            st.close()
    finally:
        stop.set()
        srv.close()
        root.close()
        shutil.rmtree(fake, ignore_errors=True)


def s_wifi_not_heard(work):
    """On one network, another chosen that isn't heard now (an iwm card that had stopped hearing
    2.4 GHz, 2026-12-31): it isn't joined, and the network it's on isn't left (it was, for twenty
    seconds of looking each time, offline). A fresh look first, as the list may be old. Against a
    fake wpa_supplicant, as in settings-networks."""
    heard, fake, stop = [], tempfile.mkdtemp(prefix="fbx-wpa."), threading.Event()
    far = [True]                                     # the 2.4 GHz one heard
    HEAD = "bssid / frequency / signal level / flags / ssid\n"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(os.path.join(fake, "wlan0"))
    srv.settimeout(0.2)
    def serve():
        while not stop.is_set():
            try: cmd, who = srv.recvfrom(4096)
            except OSError: continue
            cmd = cmd.decode(errors="replace")
            heard.append(cmd)
            found = HEAD + "02:00:00:00:00:05\t5745\t-60\t[WPA2-PSK-CCMP][ESS]\tHome 5G\n" + (
                "02:00:00:00:00:02\t2412\t-55\t[WPA2-PSK-CCMP][ESS]\tHome\n" if far[0] else "")
            say = {"STATUS": "id=0\nssid=Home 5G\nwpa_state=COMPLETED\n", "SCAN_RESULTS": found,
                   "ADD_NETWORK": "3\n", "LIST_NETWORKS": "network id / ssid / bssid / flags\n0\tHome 5G\tany\t[CURRENT]\n"}.get(cmd, "OK\n")
            try: srv.sendto(say.encode(), who)
            except OSError: pass
    threading.Thread(target=serve, daemon=True).start()
    try:
        with mock.patch.dict(os.environ, FBX_TEST_WPA=fake), Session(work, "wifi-not-heard") as s:
            st = MouseDriver(s, "settings_app", "--open", "network")
            row = lambda: next((t for t in st.texts() if wifi_name(t) == "Home"), None)
            if not row():
                wait_for(lambda: "STATUS" in heard, 10, f"the fake to be asked: {heard}")
                st.press("Scan")
            wait_for(row, 20, f"the 2.4 GHz network in the list: {st.texts()[:60]}")
            far[0] = False                           # and then it isn't heard any more
            st.press(row())
            wait_for(lambda: any("Connect to: Home" in t for t in st.texts()), 5, f"its password asked for: {st.texts()}")
            st.type("open sesame")
            del heard[:]
            st.press("Connect")
            wait_for(lambda: "isn't heard; staying" in s.read_log("compositor"), 15, f"that it isn't heard: {heard}")
            check("SCAN" in heard, f"no fresh look before giving up: {heard}")
            for left in ("DISCONNECT", "ADD_NETWORK", "SELECT_NETWORK", "REASSOCIATE"):
                check(not any(h.startswith(left) for h in heard), f"{left}: the network it was on was left: {heard}")
            far[0] = True                            # heard again: joined as before
            del heard[:]
            st.press(row())
            wait_for(lambda: any("Connect to: Home" in t for t in st.texts()), 5, f"its password asked for again: {st.texts()}")
            st.type("open sesame")
            st.press("Connect")
            wait_for(lambda: any(h.startswith("SET_NETWORK 3 psk") for h in heard), 10, f"it to be joined when heard: {heard}")
            st.close()
    finally:
        stop.set()
        srv.close()
        shutil.rmtree(fake, ignore_errors=True)


def s_notifications_page(work):
    """Settings' Notifications page: the quiet hours keep their minutes when something else of
    them is changed here; a switch pressed with the keyboard keeps it; an app that has sent its
    first is there, once and in both lists, after the next change; Do Not Disturb turned on
    elsewhere shows; and what there's no room to keep goes back."""
    N, SCHEDULE, DND = "com.freebsdx.Notification", "com.freebsdx.NotifSchedule", "com.freebsdx.DoNotDisturb"
    POST, MUTE, SENDERS = 0x01, 0x03, 0x0D

    log = os.path.join(work, "notifications-page.spoken")
    with mock.patch.dict(os.environ, FBX_READER_LOG=log), \
         Session(work, "notifications-page", config="a11y.screen_reader=1\n") as s, contextlib.closing(connect()) as shell:
        shell.settimeout(2)                                 # (whose these are to read and change)
        shell.send(render_msg(999, SHELL_SURFACE_CREATED), socket.MSG_EOR)
        time.sleep(0.5)

        def tell(service, opcode, payload=b"", tid=0):
            shell.send(xbus_msg(service, opcode, payload.ljust(256, b"\0"), tid), socket.MSG_EOR)

        def ask(service, opcode, payload=b"", tid=[5000]):
            tid[0] += 1
            tell(service, opcode, payload, tid[0])
            until = time.time() + 3
            while time.time() < until:
                data = shell.recv(1 << 16)
                if len(data) == struct.calcsize(XBUS_FMT):
                    magic, got, _, _, answer = struct.unpack(XBUS_FMT, data)
                    if magic == XBUS_MAGIC and got == tid[0]:
                        return answer
            check(False, f"{service} {opcode:#x} wasn't answered")

        def post(app):
            check(call(N, POST, struct.pack("<II48s156s44s", 0, 1000, b"Hello", b"from " + app.encode(), app.encode())) is not None, "Post wasn't answered")

        def muted():
            """{app: muted}, as the desktop has them."""
            found, i = {}, 0
            while True:
                _, total, off, name = struct.unpack_from("<III56s", ask(N, SENDERS, struct.pack("<I", i)))
                if i >= total:
                    return found
                found[name.split(b"\0")[0].decode()] = off
                i += 1

        hours = lambda: struct.unpack_from("<8I", ask(SCHEDULE, 0x01))   # on, from h m, until h m, calls, alarms, weekends
        tell(SCHEDULE, 0x02, struct.pack("<8I", 1, 22, 30, 7, 15, 0, 1, 0))
        wait_for(lambda: hours()[:5] == (1, 22, 30, 7, 15), 5, "the quiet hours to be set")
        for app in ("Chat", "Mail"):
            post(app)
        wait_for(lambda: set(muted()) == {"Chat", "Mail"}, 5, f"two apps to have sent something, not {muted()}")

        st = MouseDriver(s, "settings_app", "--open", "notifications")
        switches = lambda name: [c for c in controls(st) if c[4] == "Switch" and c[6] == name]
        value = lambda name: next((c[5] for c in switches(name)), None)

        def press(name):
            _, bottom = st.size()
            for _ in range(60):                             # (only what's in the window is told)
                at = switches(name)
                if at and at[0][1] + at[0][3] < bottom - 30:
                    break
                st.ptr.wheel(st.ox + 700, st.oy + bottom // 2, WHEEL_NOTCH)
                time.sleep(0.1 * base.TIME_SCALE)
            check(at, f"{name} has no switch: {controls(st)[:40]}")
            x, y, w, h = at[0][:4]
            st.ptr.click(st.ox + x + w // 2, st.oy + y + h // 2)
            time.sleep(0.4 * base.TIME_SCALE)

        # Do Not Disturb, from elsewhere.
        wait_for(lambda: value("Do Not Disturb") == "off", 8, f"Do Not Disturb's switch: {controls(st)[:30]}")
        tell(DND, 0x02, struct.pack("<II", 1, 0))
        wait_for(lambda: value("Do Not Disturb") == "on", 5, "Do Not Disturb, turned on elsewhere, to show")
        tell(DND, 0x02, struct.pack("<II", 0, 0))
        wait_for(lambda: value("Do Not Disturb") == "off", 5, "and off")

        # Who may notify: off and on again with the keyboard, which stays there.
        st.reveal("Who May Notify You")
        wait_for(lambda: value("Mail") == "on", 5, f"Mail's switch: {controls(st)[:40]}")
        spoken = lambda: open(log).read().splitlines() if os.path.exists(log) else []
        for _ in range(60):
            st.key(15)                                      # Tab
            time.sleep(0.12 * base.TIME_SCALE)
            if spoken() and spoken()[-1].startswith("Mail, switch"):
                break
        check(spoken() and spoken()[-1].startswith("Mail, switch"), f"Tab never reached Mail: {spoken()[-5:]}")
        st.key(28)
        wait_for(lambda: muted()["Mail"] == 1 and value("Mail") == "off", 5, f"Mail to be muted: {muted()}")
        time.sleep(0.6 * base.TIME_SCALE)
        st.key(28)
        wait_for(lambda: muted()["Mail"] == 0 and value("Mail") == "on", 5, f"the keyboard to be on Mail's switch still: {muted()}")

        # Who has sent their first since, and who was muted elsewhere, after a change here.
        long = ["A" * 41 + f"-{i}" for i in range(3)]
        for app in ["Calendar"] + long:
            post(app)
        tell(N, MUTE, b"Chat")
        wait_for(lambda: muted() == dict.fromkeys(long + ["Calendar", "Mail"], 0) | {"Chat": 1}, 5, f"Calendar's first, and Chat muted: {muted()}")
        press("Mail")
        wait_for(lambda: value("Calendar") == "on" and value("Chat") == "off", 5, f"Calendar and Chat as they are: {controls(st)[:40]}")
        for app in ("Calendar", "Chat", "Mail"):
            check(len(switches(app)) == 1, f"{app} has {len(switches(app))} switches: {controls(st)[:40]}")

        # The quiet hours: their minutes aren't this page's to lose.
        st.reveal("On weekends only")
        press("On weekends only")
        wait_for(lambda: hours()[7] == 1, 5, f"weekends only: {hours()}")
        check(hours()[:5] == (1, 22, 30, 7, 15), f"the quiet hours became {hours()}")

        # There's room for so many names: one too many goes back, and the others stay.
        kept = lambda: ask("com.freebsdx.Configuration", 0x01, b"shell.interrupt").split(b"\0")[0].decode()
        for i, app in enumerate(long):
            press(app + " may interrupt")
            most = long[:min(i + 1, 2)]
            wait_for(lambda: kept() == ",".join(most), 5, f"{most} to be kept, not {kept()!r}")
        wait_for(lambda: [value(a + " may interrupt") for a in long] == ["on", "on", "off"], 5, f"the third to go back: {controls(st)[:40]}")
        press("Calendar may interrupt")                     # (one with a short name still fits)
        wait_for(lambda: kept() == ",".join(long[:2] + ["Calendar"]), 5, f"Calendar to be kept with them, not {kept()!r}")


def s_advanced_page(work):
    """Settings' Advanced page: its switches say what the desktop reports, from elsewhere too;
    a change that's refused goes back; remote login asks first, and Cancel leaves it off; and
    what's typed for the proxy stays until it's saved."""
    with Session(work, "advanced-page") as s, contextlib.closing(connect()) as shell:
        shell.send(render_msg(999, SHELL_SURFACE_CREATED), socket.MSG_EOR)
        time.sleep(0.5)

        def tell(service, opcode, payload=b""):
            shell.send(xbus_msg(service, opcode, payload.ljust(256, b"\0"), 0), socket.MSG_EOR)

        st = MouseDriver(s, "settings_app", "--open", "advanced")
        switches = lambda name: [c for c in controls(st) if c[4] == "Switch" and c[6] == name]
        value = lambda name: next((c[5] for c in switches(name)), None)

        def press(name):
            at = switches(name)
            check(at, f"{name} has no switch: {controls(st)[:40]}")
            x, y, w, h = at[0][:4]
            st.ptr.click(st.ox + x + w // 2, st.oy + y + h // 2)
            time.sleep(0.4 * base.TIME_SCALE)

        # The firewall: nobody here may turn it on (no root helper in a test, and /dev/pf is
        # root's), so the switch goes back.
        wait_for(lambda: value("Firewall") == "off", 8, f"the firewall's switch: {controls(st)[:30]}")
        if not os.access("/dev/pf", os.R_OK | os.W_OK):
            press("Firewall")
            wait_for(lambda: "pfctl needs root (not applied)" in s.read_log("compositor"), 8, "the firewall to be asked for")
            wait_for(lambda: value("Firewall") == "off", 5, "the switch to go back")
            says = {"Off", "It can't be told whether it's on"}   # (the second where pf is loaded)
            check(says & set(st.texts()), f"what it says: {st.texts()[:40]}")

        # Remote login asks first. (Whether this computer has it on isn't the test's to change.)
        login, off = "Remote login", "Off: nobody can log in from another computer"
        st.reveal(login)
        if value(login) == "off":
            press(login)
            wait_for(lambda: "Turn on remote login?" in st.texts(), 5, f"the question in {st.texts()[-20:]}")
            st.press("Cancel")
            wait_for(lambda: "Turn on remote login?" not in st.texts(), 5, "the question to go")
            check(value(login) == "off" and off in st.texts(), f"after Cancel: {value(login)}, {st.texts()[:60]}")

        # The name servers: what's typed stays when they're changed elsewhere. (Kept in the
        # session's home alone: /etc/resolv.conf is root's.)
        if not os.access("/etc/resolv.conf", os.W_OK):
            servers = lambda one, two: struct.pack("<64s64sI120s4x", one, two, 0, b"")
            DNS = "com.freebsdx.DnsConfig"
            here = lambda what: any(t.strip() == what for t in st.texts())
            tell(DNS, 0x02, servers(b"192.0.2.1", b"192.0.2.2"))
            st.reveal("Name servers (DNS)")
            wait_for(lambda: here("192.0.2.1") and here("192.0.2.2"), 8, f"the servers set elsewhere: {st.texts()[:60]}")
            st.press("192.0.2.1")
            st.key(30, ctrl=True)                               # Ctrl+A
            st.type("198.51.100.7")
            wait_for(lambda: here("198.51.100.7"), 5, f"what was typed: {st.texts()[:60]}")
            tell(DNS, 0x02, servers(b"192.0.2.3", b"192.0.2.4"))
            time.sleep(1.5 * base.TIME_SCALE)
            check(here("198.51.100.7") and here("192.0.2.2") and not here("192.0.2.4"), f"what was typed is gone: {st.texts()[:60]}")

        # The proxy: what's typed stays when it's changed elsewhere; what isn't being typed follows.
        proxy = lambda host, port: struct.pack("<I48s32sHH64s", 2, b"", host, port, port, b"localhost")
        PROXY = "com.freebsdx.Proxy"
        tell(PROXY, 0x02, proxy(b"first.example", 3128))
        st.reveal("Proxy")
        shown = lambda what: any(t.strip() == what for t in st.texts())
        wait_for(lambda: shown("first.example") and shown("3128"), 5, f"the proxy set elsewhere: {st.texts()[:70]}")
        st.press("first.example")
        st.key(30, ctrl=True)                                   # Ctrl+A
        st.type("mine")
        wait_for(lambda: shown("mine"), 5, f"what was typed: {st.texts()[:70]}")
        tell(PROXY, 0x02, proxy(b"second.example", 8080))
        time.sleep(1.0 * base.TIME_SCALE)
        check(shown("mine") and shown("3128") and not shown("second.example"), f"what was typed is gone: {st.texts()[:70]}")
        save = [c for c in controls(st) if c[6] == "Save the proxy"]
        check(save, f"no Save: {controls(st)[:40]}")
        x, y, w, h = save[0][:4]
        st.ptr.click(st.ox + x + w // 2, st.oy + y + h // 2)
        time.sleep(1.0 * base.TIME_SCALE)
        tell(PROXY, 0x02, proxy(b"third.example", 8081))         # saved: so it follows again
        wait_for(lambda: shown("third.example") and shown("8081"), 5, f"the next change to show: {st.texts()[:70]}")


def s_advanced_lists(work):
    """The Advanced page's lists change in place: when one goes and one comes elsewhere, the
    keyboard stays on the row it's on (what Enter then removes is that one, not the one that
    took its place); Hide takes the rows away, and Show asks again. A key for remote login is
    removed after the question, and the other one of the same name stays. And every setting the
    search knows is on some page."""
    home = os.path.join(work, "advanced-lists", "home")
    os.makedirs(os.path.join(home, ".ssh"), mode=0o700, exist_ok=True)
    allowed = os.path.join(home, ".ssh", "authorized_keys")
    with open(allowed, "w") as f:
        f.write("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFirst same@name\nssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAISecond same@name\n")
    with Session(work, "advanced-lists") as s, contextlib.closing(connect()) as shell:
        shell.send(render_msg(999, SHELL_SURFACE_CREATED), socket.MSG_EOR)
        time.sleep(0.5)
        ENV = "com.freebsdx.EnvVars"

        def tell(opcode, payload):
            shell.send(xbus_msg(ENV, opcode, payload.ljust(256, b"\0"), 0), socket.MSG_EOR)

        put = lambda key: tell(0x02, struct.pack("<64s192s", key, b"here"))
        take = lambda key: tell(0x03, struct.pack("<64s", key))
        put(b"FBX_ONE")
        put(b"FBX_TWO")
        st = MouseDriver(s, "settings_app", "--open", "advanced")
        has = lambda what: what in {t.strip() for t in st.texts()}

        # What Start's search finds in Settings is there: Settings tells its log of one it hasn't.
        st.screen()
        lost = [l for l in s.read_log("settings_app").splitlines() if "is in the list, but on no page" in l]
        check(not lost, f"the search finds settings that are nowhere: {lost}")

        def press(name):
            at = [c for c in controls(st) if c[6] == name]
            check(at, f"no {name}: {controls(st)[:60]}")
            x, y, w, h = at[0][:4]
            st.ptr.click(st.ox + x + w // 2, st.oy + y + h // 2)
            time.sleep(0.4 * base.TIME_SCALE)

        st.reveal("Environment variables")
        press("Show Environment variables")
        wait_for(lambda: has("FBX_ONE") and has("FBX_TWO"), 5, f"the variables: {st.texts()[:80]}")
        st.tab()                                                # (from what was clicked, Show: the first's Remove)
        st.tab()                                                # the second's
        take(b"FBX_ONE")
        put(b"FBX_THREE")
        wait_for(lambda: not has("FBX_ONE") and has("FBX_THREE"), 5, f"the list to follow: {st.texts()[:80]}")
        check(has("FBX_TWO"), f"the one that stayed: {st.texts()[:80]}")
        st.enter()
        wait_for(lambda: not has("FBX_TWO"), 5, f"Enter to remove the one the keyboard was on: {st.texts()[:80]}")
        check(has("FBX_THREE"), f"another was removed: {st.texts()[:80]}")
        press("Show Environment variables")
        wait_for(lambda: not has("FBX_THREE"), 5, "Hide to take them away")
        put(b"FBX_FOUR")
        time.sleep(1.0 * base.TIME_SCALE)
        check(not has("FBX_FOUR"), "a hidden list shows what came")
        press("Show Environment variables")
        wait_for(lambda: has("FBX_THREE") and has("FBX_FOUR"), 5, f"what's there now: {st.texts()[:80]}")
        press("Show Environment variables")

        # One that's refused stays in the fields; one that's set leaves them.
        shown = lambda what: any(t.strip() == what for t in st.texts())
        def type_in(name, what):
            press(name)
            st.key(30, ctrl=True)                               # Ctrl+A
            st.type(what)
        st.reveal("Set a variable")
        type_in("Name", "9lives")
        type_in("Value", "cat")
        press("Set the variable")
        wait_for(lambda: "invalid variable '9lives'" in s.read_log("compositor"), 5, "it to be refused")
        time.sleep(1.0 * base.TIME_SCALE)
        check(shown("9lives") and shown("cat"), f"what was refused is gone from the fields: {st.texts()[:80]}")
        type_in("Name", "lives")
        press("Set the variable")
        wait_for(lambda: not shown("lives") and not shown("cat"), 5, f"the fields to be empty: {st.texts()[:80]}")

        st.reveal("Keys for remote login")
        press("Show Keys for remote login")
        rows = lambda: [c for c in controls(st) if c[6] == "Remove same@name"]
        wait_for(lambda: len(rows()) == 2, 5, f"both keys: {controls(st)[:60]}")
        st.tab()                                                # (from Show: the first's Remove)
        st.enter()
        wait_for(lambda: has("Remove this key?"), 5, "the question")
        # What's behind it hears nothing: Enter isn't its Remove again, nor is anything typed there.
        st.enter()
        st.type("abc")
        check([t.strip() for t in st.texts()].count("Remove this key?") == 1, "asked twice: Enter pressed what's behind the question")
        check(not any("abc" in t for t in st.texts()), f"typed behind the question: {st.texts()[:20]}")
        check(len(rows()) == 2, "removed without an answer")
        st.tab()                                                # among its answers, not in the window behind
        st.enter()                                              # Cancel
        wait_for(lambda: not has("Remove this key?"), 5, "Cancel to close it")
        st.enter()                                              # the keyboard's where it was
        wait_for(lambda: has("Remove this key?"), 5, "the question again, by Enter alone")
        st.tab()
        st.tab()                                                # Cancel, Remove
        st.enter()
        wait_for(lambda: len(rows()) == 1, 5, f"one key left: {controls(st)[:60]}")
        left = open(allowed).read()
        check("Second" in left and "First" not in left, f"the other key was removed: {left!r}")

        # A list on another page, always open: the first goes, and the second (with no line over
        # it now) keeps the keyboard.
        def text(opcode, payload):
            shell.send(xbus_msg("com.freebsdx.TextReplacement", opcode, payload.ljust(256, b"\0"), 0), socket.MSG_EOR)

        for short in (b"aaa", b"bbb", b"ccc"):
            text(0x02, struct.pack("<32s128s", short, b"long " + short))
        kb = MouseDriver(s, "settings_app", "--open", "keyboard")
        there = lambda what: what in {t.strip() for t in kb.texts()}
        kb.reveal("Text That Becomes Another")
        wait_for(lambda: all(there(x) for x in ("aaa", "bbb", "ccc")), 5, f"the texts: {kb.texts()[:80]}")
        kb.reveal("Typed, as “omw”")
        # One that's refused stays in the fields, here too.
        def into(start, what):
            f = next((c for c in controls(kb) if c[6].startswith(start)), None)
            check(f, f"no field {start}: {controls(kb)[:60]}")
            kb.ptr.click(kb.ox + f[0] + f[2] // 2, kb.oy + f[1] + f[3] // 2)
            time.sleep(0.3 * base.TIME_SCALE)
            kb.key(30, ctrl=True)
            kb.type(what)
        into("Typed, as", "d d")
        into("Becomes, as", "nothing")
        add = next(c for c in controls(kb) if c[6] == "Add a text to replace")
        kb.ptr.click(kb.ox + add[0] + add[2] // 2, kb.oy + add[1] + add[3] // 2)
        wait_for(lambda: "invalid shortcut 'd d'" in s.read_log("compositor"), 5, "it to be refused")
        time.sleep(0.5 * base.TIME_SCALE)
        check(there("d d") and there("nothing"), f"what was refused is gone from the fields: {kb.texts()[:80]}")

        def number(short):                                      # (as the desktop numbers them: FNV-1a)
            h = 2166136261
            for c in short:
                h = (h ^ c) * 16777619 & 0xffffffff
            return h

        at = next((c for c in controls(kb) if c[6].startswith("Typed, as")), None)
        check(at, f"no field to add one: {controls(kb)[:60]}")
        kb.ptr.click(kb.ox + at[0] + at[2] // 2, kb.oy + at[1] + at[3] // 2)
        time.sleep(0.4 * base.TIME_SCALE)
        kb.tab(shift=True)
        kb.tab(shift=True)                                      # the third's Remove, the second's
        text(0x03, struct.pack("<I", number(b"aaa")))
        wait_for(lambda: not there("aaa"), 5, f"the first to go: {kb.texts()[:80]}")
        kb.enter()
        wait_for(lambda: not there("bbb"), 5, f"Enter to remove the one the keyboard was on: {kb.texts()[:80]}")
        check(there("ccc"), f"another was removed: {kb.texts()[:80]}")


def s_keyboard(work):
    """By the keyboard alone: the arrows move a slider and Enter doesn't; in the welcome, the
    arrows and Enter choose from a list, and Esc closes one that's open, and only then the
    welcome; Enter on a number's + adds to it, in Settings."""
    with Session(work, "keyboard") as s:
        cp = MouseDriver(s, "colorpicker")
        value = lambda: next((t.strip() for t in cp.texts() if t.strip().startswith("V: ")), "")
        sliders = lambda: [c for c in controls(cp) if c[4] == "Slider"]
        wait_for(lambda: len(sliders()) == 3 and value(), 10, f"the sliders: {controls(cp)}")
        x, y, w, h = sliders()[2][:4]
        cp.ptr.click(cp.ox + x + w // 2, cp.oy + y + h // 2)
        time.sleep(0.3 * base.TIME_SCALE)
        cp.tab()
        cp.tab(shift=True)                                      # on it
        number = lambda: int(re.sub(r"\D", "", value()))
        was = number()
        cp.key(107)                                             # End
        wait_for(lambda: number() == 100, 5, f"End to take it from {was} to its end: {value()}")
        cp.key(105)                                             # Left
        wait_for(lambda: number() == 95, 5, f"an arrow to move it: {value()}")
        cp.enter()
        cp.key(57)
        check(number() == 95, f"Enter moved it: {value()}")
        cp.close()

        w = MouseDriver(s, "welcome", "--open", "again")
        wait_for(lambda: any(t.strip() == "Step 1 of 7" for t in w.texts()), 10, f"the welcome: {w.texts()[:20]}")
        lists = [c for c in controls(w) if c[4] == "Dropdown"]
        check(lists, f"no list: {controls(w)}")
        x, y, cw, ch = lists[0][:4]
        before = len(w.texts())
        chosen = lambda: next(c[5] for c in controls(w) if c[4] == "Dropdown")
        was = chosen()
        w.ptr.click(w.ox + x + cw // 2, w.oy + y + ch // 2)
        wait_for(lambda: len(w.texts()) > before, 5, "the list to open")
        w.key(108)                                              # Down: the one after what's chosen
        w.enter()
        wait_for(lambda: len(w.texts()) == before and chosen() != was, 5, f"another to be chosen than {was}: {chosen()}")
        x, y, cw, ch = next(c for c in controls(w) if c[4] == "Dropdown")[:4]
        w.ptr.click(w.ox + x + cw // 2, w.oy + y + ch // 2)
        wait_for(lambda: len(w.texts()) > before, 5, "the list to open")
        w.key(1)
        wait_for(lambda: len(w.texts()) == before, 5, f"Esc to close the list: {w.texts()[:40]}")
        time.sleep(0.5 * base.TIME_SCALE)
        check(w.p.poll() is None, "Esc in a list ended the setup")
        w.key(1)
        wait_for(lambda: w.p.poll() is not None, 10, "Esc to skip the setup")

        st = MouseDriver(s, "settings_app", "--open", "mouse")
        wait_for(lambda: "Pointer Speed" in {t.strip() for t in st.texts()}, 10, f"the page: {st.texts()[:40]}")
        speed = lambda: [t.strip() for t in st.texts() if re.fullmatch(r"\d+", t.strip())][:1]   # (the page's first)
        was = speed()
        check(was, f"no speed: {st.texts()[:40]}")
        for _ in range(60):
            if keyboard_on(st) == "+":
                break
            st.tab()
        check(keyboard_on(st) == "+", f"Tab doesn't come to the +: {controls(st)}")
        st.enter()
        wait_for(lambda: speed() == [str(int(was[0]) + 1)], 5, f"Enter to add to {was}: {speed()}")
        st.tab(shift=True)                                      # the −
        st.enter()
        wait_for(lambda: speed() == was, 5, f"and to take from it: {speed()}")


def s_broadcast_numbers(work):
    """What one program tells every other has no question's number on it: a program that's waiting
    for the answer to its own question of that number took the news for it (the Installer, its
    language from what the Music Player played)."""
    with Session(work, "broadcast-numbers"):
        def heard(c, service, secs=3):
            """(number, opcode) of each message of `service` to come."""
            out, until = [], time.time() + secs * base.TIME_SCALE
            while time.time() < until:
                c.settimeout(max(0.05, until - time.time()))
                try:
                    data = c.recv(65536)
                except OSError:
                    break
                if len(data) == struct.calcsize(base.XBUS_FMT):
                    _, number, name, op, _ = struct.unpack(base.XBUS_FMT, data)
                    if name.rstrip(b"\0").decode() == service:
                        out.append((number, op))
            return out
        sender, other = connect(), connect()
        time.sleep(0.3 * base.TIME_SCALE)
        for op in (0x01, 0x08):                               # (Play, passed on as it is; and what a player says of itself)
            sender.send(xbus_msg("com.freebsdx.MediaPlayer", op, tid=4242))
            got = heard(other, "com.freebsdx.MediaPlayer")
            check(got and all(n == 0 for n, _ in got), f"the others heard {got}, not a message with no number")
        sender.close()
        other.close()


def s_shortcut_keys(work):
    """A desktop shortcut's keys do one thing: no letter of theirs is typed into the window in
    front, Super+Shift+L goes to the next window and doesn't lock, and Super+Shift+Left puts the
    window in a corner (one screen). Ctrl or Super with a key nobody uses types nothing."""
    with Session(work, "shortcut-keys") as s:
        s.shell()
        app = AppDriver(s, "texteditor")
        log = lambda: s.read_log("compositor")

        def keys(code, ch, mods):
            for state in (1, 0):
                app.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, mods, ord(ch))))
                time.sleep(0.05)

        def typed(want, why):
            wait_for(lambda: any(t.strip() == want for t in app.texts()), 8, f"{want!r} in the editor ({why}): {app.texts()[-12:]}")
        app.type("ab")
        typed("ab", "typed")
        # As the keyboard gives them: V, C, P, N, /, ., W, Z, Space, A, and K, which is nobody's.
        for code, ch in ((47, "v"), (46, "c"), (25, "p"), (49, "n"), (53, "/"), (52, "."), (17, "w"), (44, "z"), (57, " "), (30, "a"), (37, "k")):
            keys(code, ch, 8)
        keys(38, "L", 8 | 1)                                # Super+Shift+L
        keys(15, "\t", 4)                                   # Alt+Tab
        keys(37, "k", 2)                                    # Ctrl+K: nobody's here
        app.type("cd")
        typed("abcd", "after the shortcuts")
        check("Lock screen registered" not in log() and "SPAWNING lockscreen" not in log(), "Super+Shift+L locked the screen")
        before = len(session_pids("terminal", exact=True))
        keys(28, "\n", 8)                                   # Super+Enter: a Terminal, and no new line
        wait_for(lambda: len(session_pids("terminal", exact=True)) > before, 10, "the Terminal from Super+Enter")
        typed("abcd", "after Super+Enter")
        # Super+F: Files, and Super+S: Settings. Pressed again, the same window: no second one.
        # (The server's part that reads the keyboard isn't in a test: it tells the shell this.)
        # The desktop's icons are Files' as well, and no window of it.
        s.start("desktop", [os.path.join(base.OUT, "files"), "--open", "desktop:"])
        wait_for(lambda: "Surface CREATED (ID: 997)" in log(), 15, "the desktop's icons")
        icons = set(session_pids("files", exact=True))
        def opens(n, name):
            app.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 56, n, 0, 8, 0)))
            wait_for(lambda: len(set(session_pids(name, exact=True)) - icons) == 1, 15, f"{name} to open")
        for n, name in ((0, "files"), (1, "settings_app"), (0, "files")):
            opens(n, name)
            time.sleep(2.0 * base.TIME_SCALE)
        check(len(set(session_pids("files", exact=True)) - icons) == 1, "Super+F again opened a second Files")
        keys(38, "l", 8)                                    # Super+L does lock
        wait_for(lambda: "Lock screen registered" in log(), 15, "the lock screen from Super+L")


def s_keyboard_place(work):
    """The arrows go through the contacts, which Tab comes to once. A list made anew keeps the
    keyboard's place: Enter on a contact leaves it on that contact; after a row's Remove, held down, only that row goes, and Tab
    goes on from there and not from the top; pressed with the mouse, the arrows go on from it."""
    home = os.path.join(work, "keyboard-place", "home")
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, ".freebsdx-contacts"), "w") as f:
        for i, name in enumerate(("Ann", "Bob", "Cid", "Dee"), 1):
            f.write(f"{i}|{name}|Example|{name.lower()}@example.org|555 010{i}|Example|note\n")
    with Session(work, "keyboard-place") as s:
        c = MouseDriver(s, "contacts")
        names = lambda: [x[6] for x in controls(c)]
        on = lambda: keyboard_on(c) or ""

        def comes(who, why):
            """The keyboard comes to `who` (on a busy computer a key takes a moment to show)."""
            wait_for(lambda: who in on(), 4, f"{why} to go to {who}: it's on {on()!r}")
        wait_for(lambda: any("Bob" in n for n in names()), 10, f"the contacts: {names()}")

        def tab_to(part):
            for _ in range(40):
                if part in on():
                    return
                c.tab()
            check(False, f"Tab doesn't come to {part}: {names()}")
        tab_to("Ann")                                           # (the first of them)
        c.tab()
        comes("Add Contact", "Tab")
        c.tab(shift=True)
        comes("Ann", "Shift+Tab")
        for key, who in ((103, "Ann"), (107, "Dee"), (108, "Dee"), (102, "Ann"), (108, "Bob")):     # Up, End, Down, Home, Down
            c.key(key)
            comes(who, f"key {key}")
        c.enter()
        wait_for(lambda: any("555 0102" in t for t in c.texts()), 6, f"Bob's page: {c.texts()[:30]}")
        wait_for(lambda: "Bob" in on(), 3, f"the keyboard to stay on Bob: {on()!r}")
        c.key(108)
        comes("Cid", "Down after Bob")
        c.tab()
        c.tab(shift=True)
        comes("Cid", "Tab and back")

        c.press("Dee Example")
        wait_for(lambda: any("555 0104" in t for t in c.texts()), 6, f"Dee's page: {c.texts()[:30]}")
        c.key(103)
        comes("Cid", "Up after pressing Dee")

        c.press("Edit")
        for _ in range(3):
            c.press("+ Phone number")
            time.sleep(0.3 * base.TIME_SCALE)
        removes = lambda: names().count("Remove")
        n = removes()
        check(n >= 4, f"no rows to remove: {names()}")
        tab_to("Remove")
        held = lambda down: c.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 28, down, 0, 0)))
        held(1)                                                 # Enter, held long enough to repeat
        time.sleep(1.5)
        held(0)
        wait_for(lambda: removes() < n, 5, f"the row to go: {names()}")
        time.sleep(0.5 * base.TIME_SCALE)
        check(removes() == n - 1, f"Enter once removed {n - removes()} rows")
        c.tab()
        check(on() and "Search" not in on() and "Example" not in on(), f"Tab after Remove began at the top: {on()!r}")


def s_keyboard_panels(work):
    """The desktop's own panels by the keyboard: Enter on an app of the taskbar opens it; in Quick
    Settings Tab stays in the panel; a right-click menu over Start has the arrows, Enter and
    Esc, and Start stays."""
    with Session(work, "keyboard-panels", config="shell.pinned=com.freebsdx.calculator\n") as s:
        d = MouseDriver(s, "xshell")
        names = lambda: [c[6] for c in controls(d)]
        wait_for(lambda: any(n.startswith("Calculator") or n.startswith("Files") for n in names()), 15, f"the taskbar: {names()}")
        app = next(i for i, n in enumerate(names()) if n.startswith("Calculator") or n.startswith("Files"))
        name = names()[app]
        launched = lambda: s.read_log("xshell").count("Launching: ")
        n = launched()
        for _ in range(app + 1):                                # (nothing's been clicked: from the first)
            d.tab()
        d.enter()
        wait_for(lambda: launched() > n, 8, f"Enter to open {name}")
        time.sleep(1.5 * base.TIME_SCALE)

        quick_tiles(s, d)
        inside = lambda: "Choose the tiles" in names()
        seen = []
        while len(seen) < 60 and (not seen or seen[-1] != seen[0] or len(seen) == 1):      # round, back to its first
            d.tab()
            seen.append(keyboard_on(d))
        check("Choose the tiles" in seen and "Brightness" in seen, f"Tab doesn't go through Quick Settings: {seen}")
        check(len(seen) < 60 and "Start" not in seen, f"Tab left Quick Settings: {seen}")
        d.key(1)
        wait_for(lambda: not inside(), 5, "Esc to close Quick Settings")

        start = lambda: any(t.startswith("All apps") for t in d.texts())
        x, y, w, h = next(c for c in controls(d) if c[6] == "Start")[:4]
        d.ptr.click(d.ox + x + w // 2, d.oy + y + h // 2)
        wait_for(start, 8, f"Start: {d.texts()[:40]}")
        menu = lambda: any(t in ("Pin to Taskbar", "Unpin from Taskbar") for t in d.texts())

        # The arrows light an app, Tab goes on to All apps: Enter is that one's, and opens no app.
        # The arrows again take the keyboard from it.
        n = launched()
        d.key(108)
        for _ in range(20):
            if (keyboard_on(d) or "").startswith("All apps"):
                break
            d.tab()
        check((keyboard_on(d) or "").startswith("All apps"), f"Tab doesn't reach All apps: {keyboard_on(d)}")
        d.key(108)
        check(not (keyboard_on(d) or "").startswith("All apps"), "the arrows and Tab each have one lit")
        for _ in range(20):
            if (keyboard_on(d) or "").startswith("All apps"):
                break
            d.tab()
        d.enter()
        wait_for(lambda: any(t.endswith("Back") for t in d.texts()), 5, f"Enter to show all the apps: {d.texts()[:40]}")
        check(launched() == n, "Enter on All apps opened an app")
        d.press(next(t for t in d.texts() if t.endswith("Back")))
        wait_for(start, 5, "Start's first page again")

        def right():
            x, y = d.where("Calculator")
            d.ptr.to(x, y)
            d.ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT + 1, 1)
            d.ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT + 1, 0)
            wait_for(menu, 5, "the menu")

        right()
        d.key(1)
        wait_for(lambda: not menu(), 5, "Esc to close the menu")
        check(start(), "Esc closed Start with the menu")
        right()
        n = launched()
        d.key(102)                                              # Home: Open
        d.enter()
        wait_for(lambda: launched() > n, 8, "Enter to choose Open")


def s_notices_korean(work):
    """What the system couldn't do is told in the desktop's language: the firewall and the name
    servers, which nobody here may change, on a Korean desktop; whole, not cut off."""
    home = os.path.join(work, "notices-korean", "home")
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, ".freebsdx-locale"), "w") as f:
        f.write("ko_KR.UTF-8\n")
    if os.access("/dev/pf", os.W_OK) or os.access("/etc/resolv.conf", os.W_OK):
        return                                              # (this user could: nothing of the computer's is a test's to change)
    os.environ["FBX_TEST_DNS_REFUSED"] = "1"                # (else a test's desktop takes any name servers, and writes nothing)
    try: notices_korean(work)
    finally: del os.environ["FBX_TEST_DNS_REFUSED"]


def notices_korean(work):
    with Session(work, "notices-korean") as s:
        korean = {"FBX_LOCALE": "ko_KR.UTF-8"}              # (as the compositor and the shell start them)
        shell = MouseDriver(s, "xshell", env=korean)
        st = MouseDriver(s, "settings_app", "--open", "advanced", env=korean)
        said = lambda: "".join("".join(shell.texts()).split())   # (a long one is in several lines)
        why = "FreeBSD-X의 시스템 서비스(xsessiond)가 실행 중이 아닙니다."

        def told(title):
            wait_for(lambda: "".join(title.split()) in said(), 10, f"{title!r} in {shell.texts()[-20:]}")
            wait_for(lambda: "".join(why.split()) in said(), 5, f"why, whole: {shell.texts()[-20:]}")

        def press(name):
            at = [c for c in controls(st) if c[6] == name]
            check(at, f"no {name}: {controls(st)[:40]}")
            x, y, w, h = at[0][:4]
            st.ptr.click(st.ox + x + w // 2, st.oy + y + h // 2)

        wait_for(lambda: any(c[6] == "방화벽" for c in controls(st)), 10, f"the firewall's switch: {controls(st)[:40]}")
        press("방화벽")
        told("방화벽을 바꾸지 못했습니다")
        check("firewall wasn't changed" not in " ".join(shell.texts()), "it's in English")
        wait_for(lambda: "방화벽을바꾸지못했습니다" not in said(), 15, "the first to go")
        press("첫 번째 서버 (예: 9.9.9.9)")
        st.key(30, "a", ctrl=True)                          # (this computer's own is in it)
        st.type("9.9.9.9")
        press("이름 서버 저장")
        told("이름 서버를 바꾸지 못함")


def s_startup_sound(work):
    """The start-up sound: the first sign-in screen of a desktop is told to play it, and
    plays it; a sign-in screen after that isn't. Switched off (Settings > Sound), nobody is
    told. Made-up people; a test desktop's sound goes nowhere."""
    A = "com.freebsdx.Audio"
    LIST_STREAMS, GET_STARTUP, SET_STARTUP = 0x09, 0x0F, 0x10
    ASKED = "The start-up sound is asked for"

    def ask(opcode, payload=b""):
        r = call(A, opcode, payload)
        check(r is not None, f"Audio {opcode:#x} wasn't answered")
        return struct.unpack(XBUS_FMT, r[:struct.calcsize(XBUS_FMT)])[4]

    def playing():
        _, _, _, valid, _, _ = struct.unpack_from("<IIIIII", ask(LIST_STREAMS, struct.pack("<I", 0)))
        return bool(valid)

    people = os.path.join(work, "passwd")
    with open(people, "w") as f:
        f.write("sam:*:1001:1001:Sam Lee,,,:/home/sam:/bin/sh\n")
    os.environ["FBX_TEST_PASSWD"] = people
    try:
        with Session(work, "startup-sound") as s:
            asked = lambda: s.read_log("compositor").count(ASKED)
            check(struct.unpack_from("<I", ask(GET_STARTUP))[0] == 1, "the start-up sound isn't on as it comes")
            check(not playing(), "a sound is playing before the sign-in screen")
            first = MouseDriver(s, "xlogin")
            wait_for(lambda: asked() == 1, 10, "the first sign-in screen to be told to play it")
            wait_for(playing, 10, "the sign-in screen to play it")
            wait_for(lambda: not playing(), 15, "the sound to end")
            first.close()
            # Another sign-in screen, the computer not started again: quiet.
            again = MouseDriver(s, "xlogin")
            again.screen()
            time.sleep(2.0 * base.TIME_SCALE)
            check(asked() == 1, "a later sign-in screen was told to play it too")
            check(not playing(), "a later sign-in screen played a sound")
            again.close()
            # The switch is kept, and said back.
            ask(SET_STARTUP, struct.pack("<I", 0))
            check(struct.unpack_from("<I", ask(GET_STARTUP))[0] == 0, "switched off, it's still said to be on")
            ask(SET_STARTUP, struct.pack("<I", 1))
            check(struct.unpack_from("<I", ask(GET_STARTUP))[0] == 1, "switched on again, it's said to be off")
        # Switched off before the first sign-in screen: nobody is told.
        with Session(work, "startup-sound-off") as s:
            ask(SET_STARTUP, struct.pack("<I", 0))
            off = MouseDriver(s, "xlogin")
            off.screen()
            time.sleep(2.0 * base.TIME_SCALE)
            check(s.read_log("compositor").count(ASKED) == 0, "switched off, the sign-in screen was told to play it")
            check(not playing(), "switched off, a sound played")
            off.close()
    finally:
        os.environ.pop("FBX_TEST_PASSWD", None)


def s_sound_page(work):
    """Settings' Sound page says how it is: the volume and the mute changed from the taskbar,
    by the mute key or by itself (turned up, it's heard again) show there; every app that
    plays has a slider of its own, and its percentage follows it; an output that's refused
    isn't left chosen; and with the microphone blocked it says so."""
    A = "com.freebsdx.Audio"
    OPEN, CLOSE, GET, SET, SET_APP, LIST_STREAMS = 0x01, 0x02, 0x06, 0x07, 0x08, 0x09
    LEAVE_SHELL, AUDIO_MUTE_KEY = 0xFF, 34

    def ask(opcode, payload=b""):
        r = call(A, opcode, payload)
        check(r is not None, f"Audio {opcode:#x} wasn't answered")
        return struct.unpack(XBUS_FMT, r[:struct.calcsize(XBUS_FMT)])[4]

    state = lambda: struct.unpack_from("<II", ask(GET))        # (volume, muted)
    set_volume = lambda level, muted: ask(SET, struct.pack("<II248x", level, muted))

    def app_volumes():
        """{stream: volume}, as the desktop has them."""
        found, page = {}, 0
        while page < 16:
            _, _, more, valid, stream, volume = struct.unpack_from("<IIIIII", ask(LIST_STREAMS, struct.pack("<I", page)))
            if valid:
                found[stream] = volume
            if not more:
                break
            page += 1
        return found

    def value(d, kind, name):
        return next((c[5] for c in controls(d) if c[4] == kind and c[6] == name), None)

    def slide(d, c, part):
        """A press on a slider, so far along it."""
        d.ptr.click(d.ox + c[0] + int(c[2] * part), d.oy + c[1] + c[3] // 2)
        time.sleep(0.4 * base.TIME_SCALE)

    with Session(work, "sound-page") as s:
        between = ExtraOutput()
        keys = connect()
        playing = connect()                                 # three apps' sounds: open while it is
        threading.Thread(target=lambda: [None for _ in iter(lambda: _quiet_recv(playing), b"")], daemon=True).start()
        try:
            set_volume(40, 0)
            streams = {}                                     # (level: the number the desktop gave it)
            for asked, level in ((7001, 20), (7002, 50), (7003, 90)):
                with tempfile.TemporaryFile() as ring:
                    ring.truncate(65536)
                    socket.send_fds(playing, [xbus_msg(A, OPEN, struct.pack("<IIIII", 48000, 2, 16, 65536, 0), asked)], [ring.fileno()])
                new = lambda: set(app_volumes()) - set(streams.values())
                wait_for(new, 5, f"the sound of {level}% to open")
                streams[level] = new().pop()
                ask(SET_APP, struct.pack("<II248x", streams[level], level))

            st = MouseDriver(s, "settings_app", "--open", "sound", env={"XBUS_SOCKET": between.path})
            volume = lambda: value(st, "Slider", "Output Volume")
            muted = lambda: value(st, "Switch", "Mute")
            wait_for(lambda: volume() == "40%", 8, f"the volume as it is: {controls(st)[:30]}")
            check(muted() == "off", f"muted: {muted()}")

            # Changed elsewhere: by what the taskbar sends, the mute key, and being turned up.
            set_volume(65, LEAVE_SHELL)
            wait_for(lambda: volume() == "65%", 5, f"65% set from the taskbar, not {volume()}")
            keys.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, AUDIO_MUTE_KEY, 0, 0, 0, 0)))
            wait_for(lambda: muted() == "on", 5, "the mute key's mute to show")
            set_volume(70, LEAVE_SHELL)
            wait_for(lambda: (volume(), muted()) == ("70%", "off"), 5, f"heard again at 70%, not {volume()}, {muted()}")

            # Changed here: the desktop has it, and the page still says the same.
            slide(st, next(c for c in controls(st) if c[4] == "Slider" and c[6] == "Output Volume"), 0.3)
            wait_for(lambda: 20 <= state()[0] <= 40, 3, f"the slider's level, not {state()}")
            wait_for(lambda: volume() == f"{state()[0]}%", 3, f"the page to say {state()[0]}%, not {volume()}")
            x, y, w, h = next(c for c in controls(st) if c[4] == "Switch" and c[6] == "Mute")[:4]
            st.ptr.click(st.ox + x + w // 2, st.oy + y + h // 2)
            wait_for(lambda: state()[1] == 1 and muted() == "on", 5, f"muted here: {state()}, the switch {muted()}")
            set_volume(LEAVE_SHELL, 0)
            wait_for(lambda: muted() == "off", 5, "the mute taken away elsewhere to show")

            # An output that's refused: what was chosen is chosen again.
            chosen = lambda: [c[6] for c in controls(st) if c[4] == "Radio" and c[5] == "selected" and c[6] not in inputs]
            inputs = ("Automatic", "Built-in Microphone")
            wait_for(lambda: value(st, "Radio", between.NAME) == "unselected", 5, f"the extra output: {controls(st)[:30]}")
            before = chosen()
            refused = s.read_log("compositor").count(f"{between.PATH} refused")
            st.press(between.NAME)
            wait_for(lambda: s.read_log("compositor").count(f"{between.PATH} refused") > refused, 5, "it to be asked for, and refused")
            wait_for(lambda: chosen() == before, 5, f"{before} to be chosen again, not {chosen()}")
            time.sleep(0.6 * base.TIME_SCALE)
            check(chosen() == before, f"and to stay: {chosen()}")
            st.press(between.NAME)                          # it can be tried again
            wait_for(lambda: s.read_log("compositor").count(f"{between.PATH} refused") > refused + 1, 5, "it to be asked for again")

            # Every app that plays, each with a slider; its percentage follows.
            st.reveal("App Volumes")
            said = lambda: [m for t in st.texts() if (m := re.fullmatch(r"([^:]+): (\d+)%", t.strip()))]
            levels = lambda: sorted(int(m.group(2)) for m in said())
            sliders = lambda: [c for c in controls(st) if c[4] == "Slider" and c[6] in {m.group(1) for m in said()}]
            wait_for(lambda: levels() == [20, 50, 90], 5, f"the three apps' levels, not {levels()}")
            for _ in range(8):                              # (all three in view)
                if len(sliders()) == 3:
                    break
                st.ptr.wheel(st.ox + int(st.size()[0] * 0.6), st.oy + st.size()[1] // 2, WHEEL_NOTCH, 1)
                time.sleep(0.3 * base.TIME_SCALE)
            check(sorted(c[5] for c in sliders()) == ["20%", "50%", "90%"], f"their sliders: {sliders()}")
            check({m.group(1) for m in said()} == {os.path.basename(os.path.realpath(sys.executable))},
                  f"called something else than their program: {[m.group(1) for m in said()]}")
            slide(st, next(c for c in sliders() if c[5] == "90%"), 0.7)
            now = wait_for(lambda: (v := app_volumes())[streams[90]] != 90 and v, 3, "the third app's volume to change")
            check(60 <= now[streams[90]] <= 80 and (now[streams[20]], now[streams[50]]) == (20, 50), f"another app's changed: {now}")
            wait_for(lambda: levels() == sorted(now.values()), 3, f"the page to say {now}, not {levels()}")
            # (Asked for again with the volume's next change, as the page does.)
            for stream in streams.values():
                playing.send(xbus_msg(A, CLOSE, struct.pack("<I", stream)))
            wait_for(lambda: not app_volumes(), 5, "the sounds to end")
            set_volume(45, LEAVE_SHELL)
            wait_for(lambda: any(t.strip() == "No active streams" for t in st.texts()), 5, f"no app playing: {st.texts()[:60]}")

            # The microphone blocked: said, instead of a choice.
            keys.send(render_msg(999, SHELL_SURFACE_CREATED))   # (the switch is the shell's)
            time.sleep(0.5)
            keys.send(xbus_msg("com.freebsdx.Privacy", 0x03, struct.pack("<I", 1) + b"\0" * 252))
            time.sleep(0.5)
            set_volume(50, LEAVE_SHELL)
            wait_for(lambda: any(t.strip().startswith("No microphone (or") for t in st.texts()), 5, f"the microphone, blocked: {st.texts()[:60]}")
            check(value(st, "Radio", "Automatic") is None, "a blocked microphone can be chosen")
        finally:
            playing.close()
            keys.close()
            between.close()


def _quiet_recv(s):
    """The next message, or b"" once the socket is closed."""
    try:
        return s.recv(4096)
    except OSError:
        return b""


def s_chime(work):
    """A notification's chime plays once: each one used to open a stream the mixer
    went round for ever (an endless beep after login) and none was closed. Now each
    closes once it's played, so the mixer has nothing to do again. One for each (the shell
    and the compositor both played one), and none from an app that was made silent."""
    A, N = "com.freebsdx.Audio", "com.freebsdx.Notification"
    LIST_STREAMS, POST = 0x09, 1

    def streams():
        r = call(A, LIST_STREAMS, struct.pack("<I", 0))
        check(r is not None, "ListStreams wasn't answered")
        return struct.unpack_from("<II", struct.unpack(XBUS_FMT, r[:struct.calcsize(XBUS_FMT)])[4])[1]

    with Session(work, "chime", config="notifsound.apps=com.example.mute=3\n") as s:
        s.shell()
        before = streams()
        for i in range(3):
            check(call(N, POST, struct.pack("<II48s156s44s", 0, 0, f"Ping {i}".encode(), b"a chime",
                                            b"com.example.pinger")) is not None, "Post wasn't answered")
            time.sleep(1.0 * base.TIME_SCALE)
        log = lambda: s.read_log("compositor")
        wait_for(lambda: log().count(" opened by ") - log().count(" closed.") <= before + 1 and
                 log().count(" opened by ") >= 3, 5,
                 f"the chimes to be closed: {log().count(' opened by ')} opened, {log().count(' closed.')} closed")
        wait_for(lambda: streams() == before, 5, f"the last to close by itself: {streams()} open (before: {before})")
        rung = log().count(" opened by ")
        check(rung == 3, f"three notifications rang {rung} times")
        check(call(N, POST, struct.pack("<II48s156s44s", 0, 0, b"Quietly", b"no chime", b"com.example.mute")) is not None, "Post wasn't answered")
        time.sleep(1.0 * base.TIME_SCALE)
        check(log().count(" opened by ") == rung, "an app made silent was heard")


def s_sound_streams(work):
    """Two apps whose messages are at the same count each keep their sound (the second took the
    first's place); only its own app closes one; it goes with its app; and a sound to be played
    once is closed after it."""
    A = "com.freebsdx.Audio"
    OPEN, CLOSE, LIST = 0x01, 0x02, 0x09
    CLOCKED, ONCE = 1, 2

    def payload(r):
        return struct.unpack(XBUS_FMT, r[:struct.calcsize(XBUS_FMT)])[4]

    def streams():
        r = call(A, LIST, struct.pack("<I", 0))
        check(r is not None, "ListStreams wasn't answered")
        return struct.unpack_from("<II", payload(r))[1]

    def play(c, flags, size=1 << 20):
        fd = os.memfd_create("sound", 0)
        os.ftruncate(fd, size)
        socket.send_fds(c, [xbus_msg(A, OPEN, struct.pack("<IIIII", 44100, 2, 16, size, flags), 7)], [fd])
        os.close(fd)
        c.settimeout(5 * base.TIME_SCALE)
        while True:
            d = c.recv(4096)
            check(d, "the desktop hung up")
            if len(d) >= 300 and struct.unpack("<I", d[4:8])[0] == 7:
                return struct.unpack_from("<I", payload(d))[0]

    with Session(work, "sound-streams") as s:
        before = streams()
        one, two = connect(), connect()
        a, b = play(one, CLOCKED), play(two, CLOCKED)
        check(a != b, f"two apps' sounds have the same number, {a}")
        check(streams() == before + 2, f"{streams() - before} streams of two apps")
        two.send(xbus_msg(A, CLOSE, struct.pack("<I", a), 8))
        time.sleep(0.5 * base.TIME_SCALE)
        check(streams() == before + 2, "an app closed another's sound")
        one.close()
        wait_for(lambda: streams() == before + 1, 5, "the sound of an app that's gone to be closed")
        play(two, CLOCKED | ONCE, 32768)                       # (0.2 s of it)
        wait_for(lambda: streams() == before + 1, 5, "a sound played once to be closed")
        check("played, and closed" in s.read_log("compositor"), "the sound wasn't played to its end")
        two.close()
        wait_for(lambda: streams() == before, 5, "the last sound to be closed")


def s_update_notice(work):
    """The update notice says which package and what it goes to, and is shown once:
    not again at the next login (nor the next check: the shell hears it the same way).
    A newer version is news, and takes its place in the list, which has none when up to date; so is whatever comes after being up to date.
    (--headless reads what pkg would say from FBX_PKG_VERSION_OUTPUT.)"""
    line = "tailscale-1.106.4_1                <   needs updating (remote has {})\n"
    kept = data_of(os.path.join(work, "update-notice", "home"), "desktop", "notifications")
    messages = lambda: re.findall(r"^message=(.*)$", open(kept).read(), re.M) if os.path.exists(kept) else []
    saved = {k: os.environ.get(k) for k in ("FBX_PKG_VERSION_OUTPUT", "FBX_PKG_UPDATES")}

    def login(pkg_says):
        """Whether logging in, with pkg saying this, posted an update notice."""
        os.environ["FBX_PKG_VERSION_OUTPUT"] = pkg_says
        with Session(work, "update-notice") as s:
            s.shell()
            time.sleep(1.5 * base.TIME_SCALE)          # the check, and anything it posts
            return " from Updates" in s.read_log("compositor")

    try:
        os.environ.pop("FBX_PKG_UPDATES", None)
        check(login(line.format("1.106.6")), "no notice for the update")
        titles = re.findall(r"^title=(.*)$", open(kept).read(), re.M)
        check(titles == ["Update for tailscale"], f"the notices: {titles}")
        check(messages() == ["tailscale 1.106.4_1 \u2192 1.106.6. Click to update in a Terminal"], f"it said {messages()}")
        check(not login(line.format("1.106.6")), "told again at the next login")
        check(login(line.format("1.106.8")), "a newer version wasn't told")
        check(len(messages()) == 1 and "1.106.8" in messages()[0], f"a newer version, in place of the older notice: {messages()}")
        check(not login(""), "a notice with nothing to update")
        check(messages() == [], f"up to date, and still in the list: {messages()}")
        check(login(line.format("1.106.8")), "not told after being up to date")
    finally:
        for k, v in saved.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v

def s_update_daily(work):
    """Once a day the desktop looks for its own and FreeBSD's updates by itself: one notice
    for what there is, which opens Settings; nothing is installed. Not again the same day,
    nor when it's switched off, and FreeBSD-X isn't in the notice for other software.
    (A stand-in for the root updater, which writes down what it was asked.)"""
    d = os.path.join(work, "update-daily")
    os.makedirs(d, exist_ok=True)
    helper, asked, status, log = (os.path.join(d, n) for n in ("updater", "asked", "status", "log"))
    with open(helper, "w") as f:
        f.write(f"""#!/bin/sh
echo "$1" >> '{asked}'; : > '{log}'
say() {{ printf 'state=%s\\npid=%s\\nwhen=%s\\ninstalled=1.0\\navailable=\\nnote=%s\\n' "$1" $$ "$(date +%s)" "$2" > '{status}.new'; mv '{status}.new' '{status}'; }}
say checking; sleep 2; say available "Security updates for FreeBSD can be installed."
""")
    os.chmod(helper, 0o755)
    was_asked = lambda: open(asked).read().split() if os.path.exists(asked) else []
    kept = data_of(os.path.join(d, "home"), "desktop", "notifications")
    titles = lambda: re.findall(r"^title=(.*)$", open(kept).read(), re.M) if os.path.exists(kept) else []
    extra = {"FBX_UPDATE_HELPER": helper, "FBX_UPDATE_STATUS": status, "FBX_UPDATE_LOG": log, "FBX_LOOK_AFTER": "2",
             "FBX_PKG_VERSION_OUTPUT": "freebsd-x-1.0   <   needs updating (remote has 1.1)\n"}
    saved = {k: os.environ.get(k) for k in (*extra, "FBX_PKG_UPDATES")}

    def login(config=None):
        """How often the updater was asked while somebody was signed in for a while."""
        before = len(was_asked())
        with Session(work, "update-daily", config=config) as s:
            s.shell()
            time.sleep(7 * base.TIME_SCALE)
        return len(was_asked()) - before

    try:
        os.environ.pop("FBX_PKG_UPDATES", None)
        os.environ.update(extra)
        with Session(work, "update-daily") as s:
            m = MouseDriver(s, "xshell")
            wait_for(lambda: titles() == ["Security updates for FreeBSD"], 20, f"the notice: {titles()}, asked {was_asked()}")
            check(was_asked() == ["check"], f"the updater was asked {was_asked()}")
            m.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 7, 0, 0, 0, 0)))
            wait_for(lambda: any("Security updates for FreeBSD" in t for t in m.texts()), 10, f"the notice in {m.texts()[:30]}")
            def still():                                                 # (the panel slid in)
                was = m.where("Security updates for FreeBSD")
                time.sleep(0.3 * base.TIME_SCALE)
                return m.where("Security updates for FreeBSD") == was
            wait_for(still, 10, "the panel to stand still")
            m.press("Security updates for FreeBSD")
            wait_for(lambda: session_pids("settings_app", exact=True), 15, "Settings to open")
            opened = re.findall(r"Launching: [^\n\x1b]*", s.read_log("xshell"))
            check(opened[-1].endswith("--open updates"), f"not at the updates: {opened[-1:]}")
            # Opened so (by this script, which can read its window), the updates are in view.
            st = MouseDriver(s, "settings_app", "--open", "updates")
            time.sleep(3 * base.TIME_SCALE)                          # (the apps above them have come in)
            h = st.size()[1]
            seen = {t.strip(): y for _, y, t in st.screen()}
            check(0 < seen.get("Look for updates every day", -1) < h and 0 < seen.get("Install", -1) < h, f"the updates aren't in view ({h} high): {seen}")
            # Scrolled away from there, it stays where it was left.
            at = lambda: next(y for _, y, t in st.screen() if t.strip() == "Look for updates every day")
            was = at()
            st.ptr.to(st.ox + st.size()[0] * 2 // 3, st.oy + h // 2)
            st.key(104)                                              # Page Up
            wait_for(lambda: at() > was + 100, 5, "the page to scroll up")
            time.sleep(1 * base.TIME_SCALE)
            check(at() > was + 100, f"the page went back to the updates: {was}, {at()}")
        check(login() == 0, "looked again the same day")
        old = time.time() - 30 * 3600
        os.utime(log, (old, old))
        check(login("shell.updates=0\n") == 0, "looked though it's switched off")
        os.utime(log, (old, old))
        check(login() == 1, "didn't look the next day")
        check(was_asked() == ["check", "check"], f"the updater was asked {was_asked()}")
        check(titles() and set(titles()) == {"Security updates for FreeBSD"}, f"the notices: {titles()}")
    finally:
        for k, v in saved.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v


def s_update_terminal(work):
    """Clicked, the update notice opens a Terminal that runs sudo pkg upgrade, so pkg
    asks for the password and whether to go ahead; the window stays to be read. With
    a Terminal open already, it's a new tab there. (A stand-in sudo, first on PATH,
    writes down what it was asked instead.)"""
    line = "tailscale-1.106.4_1                <   needs updating (remote has {})\n"
    fake = os.path.join(work, "update-terminal", "bin")
    asked = os.path.join(work, "update-terminal", "sudo-asked")
    os.makedirs(fake, exist_ok=True)
    with open(os.path.join(fake, "sudo"), "w") as f:
        f.write(f"#!/bin/sh\necho \"$*\" >> '{asked}'\n")
    os.chmod(os.path.join(fake, "sudo"), 0o755)
    sudo_asked = lambda: open(asked).read().splitlines() if os.path.exists(asked) else []
    saved = {k: os.environ.get(k) for k in ("FBX_PKG_VERSION_OUTPUT", "FBX_PKG_UPDATES", "PATH", "SHELL")}
    try:
        os.environ.pop("FBX_PKG_UPDATES", None)
        os.environ["PATH"] = fake + ":" + os.environ["PATH"]
        os.environ["SHELL"] = "/bin/sh"
        for n, (version, open_first) in enumerate((("1.106.6", False), ("1.106.8", True))):
            os.environ["FBX_PKG_VERSION_OUTPUT"] = line.format(version)
            with Session(work, "update-terminal") as s:
                d = MouseDriver(s, "xshell")
                time.sleep(1.5 * base.TIME_SCALE)         # the check, and its notice
                script = os.path.join(s.home, ".local", "state", "freebsdx", "shell", "pkg-upgrade.sh")
                text = open(script).read()
                check(f"tailscale 1.106.4_1 \u2192 {version}" in text and "sudo pkg upgrade" in text, f"the script: {text!r}")
                check(not re.search(r"^\s*(exit|exec)\b", text, re.M), "the script ends its shell: the window would go")
                term = AppDriver(s, "terminal") if open_first else None
                d.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 7, 0, 0, 0, 0)))
                time.sleep(1.0 * base.TIME_SCALE)          # the notices
                wait_for(lambda: any("Update for tailscale" in t for t in d.texts()), 8, f"the notice in {d.texts()[:30]}")
                d.press("Update for tailscale")
                wait_for(lambda: len(sudo_asked()) == n + 1, 15,
                         f"sudo to be asked ({'a Terminal open already' if open_first else 'no Terminal open'}): {sudo_asked()}")
                check(sudo_asked()[-1] == "pkg upgrade", f"sudo was asked {sudo_asked()}")
                check(len(session_pids("terminal", exact=True)) == 1, f"terminals: {session_pids('terminal', exact=True)}")
                if term: term.close()
    finally:
        for k, v in saved.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v


def s_smoke_tools(work):
    """Every freebsdx-*-smoke tool passes against a fresh compositor."""
    tools = sorted(f for f in os.listdir(base.OUT) if f.startswith("freebsdx-") and f.endswith("-smoke"))
    check(tools, "no smoke tools are built")
    failed = []
    for t in tools:
        with Session(work, "smoke-" + t) as s:
            r = subprocess.run([os.path.join(base.OUT, t)], cwd=ROOT, env=s.env(), capture_output=True, timeout=60)
            if r.returncode != 0:
                said = (r.stdout + r.stderr).decode(errors="replace").strip().splitlines()[-3:]
                failed.append(f"{t} (exit {r.returncode}): {' / '.join(said)}")
    check(not failed, "failed: " + ", ".join(failed))


def s_sign_in_dark(work):
    """The sign-in screen on a dark display, all night maybe: it's told, so it draws nothing (its
    caret blinked for nobody) and hardly wakes; a key lights it, with everything there again."""
    people = os.path.join(work, "dark-passwd")
    with open(people, "w") as f:
        f.write("sam:*:1001:1001:Sam Lee,,,:/home/sam:/bin/sh\n")
    saved = os.environ.get("FBX_TEST_PASSWD")
    os.environ["FBX_TEST_PASSWD"] = people
    try:
        with Session(work, "sign-in-dark", config="screenlock.enabled=0\nscreen.timeout_secs=8\n") as s:
            app = s.start("xlogin", [os.path.join(base.OUT, "xlogin")])
            count = lambda text: s.read_log("compositor").count(text)
            wait_for(lambda: count("Greeter registered") == 1, 15, "the sign-in screen")
            face = (217, 110, 65)                           # (Sam's circle)
            wait_for(lambda: on_screen(s, face, "lit") > 1000, 6, "the face on the screen")
            wait_for(lambda: count("[event] Screen off") == 1, 20, "the screen to go dark")
            time.sleep(3.5)                                 # (it's told two seconds later)

            def used():
                """How often its threads have gone to sleep, and its processor seconds."""
                out = subprocess.run(["ps", "-H", "-o", "nvcsw=", "-p", str(app.pid)], capture_output=True, text=True).stdout
                return sum(int(n) for n in out.split()), processor_seconds()[str(app.pid)][1]
            (woke, secs), since = used(), time.time()
            time.sleep(5)
            (woke2, secs2), span = used(), time.time() - since
            print(f"        (dark, it woke {(woke2 - woke) / span:.1f} times a second and used {(secs2 - secs) / span * 100:.2f}% of a core)")
            check((woke2 - woke) / span < 6, f"dark, the sign-in screen wakes {(woke2 - woke) / span:.0f} times a second")
            check(on_screen(s, face, "dark") == 0, "a dark screen shows the face")
            c = connect()
            c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 42, 1, 0, 0)))      # Shift
            c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 42, 0, 0, 0)))
            wait_for(lambda: count("[event] Screen on") == 1, 5, "a key to wake it")
            wait_for(lambda: on_screen(s, face, "again") > 1000, 3, "the face again")
            # And it answers again: what's typed shows well within the second it sleeps in the dark.
            # (How often it wakes says nothing: it rests in the light too.)
            time.sleep(4)                                   # (resting)
            path = os.path.join(s.logs, "typed.ppm")
            def picture():
                subprocess.run([os.path.join(base.OUT, "freebsdx-headless-capture"), path], capture_output=True, timeout=15 * base.TIME_SCALE)
                head, size, _, pixels = open(path, "rb").read().split(b"\n", 3)
                return pixels, int(size.split()[0]) * 3
            def differ(a, b, row):
                rows = [k for k in range(0, len(a), row) if a[k:k + row] != b[k:k + row]]
                return sum(a[k:k + 3] != b[k:k + 3] for r in rows for k in range(r, r + row, 3))
            for _ in range(3):
                (before, row), dots = picture(), 0
                at = time.time()
                for state in (1, 0):
                    c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 30, state, 0, ord("a") * state)))
                while dots <= 60 and time.time() - at < 3 * base.TIME_SCALE:      # (its caret alone is fewer)
                    took = time.time() - at                 # (when this picture was asked for)
                    dots = differ(before, picture()[0], row)
                print(f"        (lit, a letter showed after {took * 1000:.0f} ms, {dots} pixels)")
                check(dots > 60 and took < 0.4 * base.TIME_SCALE, f"lit again, a letter took {took:.1f} s to show ({dots} pixels)")
                time.sleep(3.5)
            check(app.poll() is None, "the sign-in screen ended")
    finally:
        if saved is None:
            os.environ.pop("FBX_TEST_PASSWD", None)
        else:
            os.environ["FBX_TEST_PASSWD"] = saved


def s_idle_lock(work):
    """Idle locks the screen, then darkens it; a key wakes it. While it's locked, nothing
    but the lock screen is drawn or gets input (even if it dies: another starts), and
    nothing else can pass for it or try passwords. An app's hold keeps it from locking."""
    def ev(c, t, a=0, b=0, ch=0):
        c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, t, a, b, 0, ch)))
        time.sleep(0.15 * base.TIME_SCALE)

    def count(s, text):
        return s.read_log("compositor").count(text)

    LOCK, IDLE = "com.freebsdx.Lock", "com.freebsdx.Idle"
    UNLOCK, REGISTER, HOLD = 2, 7, 2
    config = "screenlock.enabled=1\nscreenlock.timeout=6\nscreen.timeout_secs=600\nidle.locked_off_secs=4\n"
    red = os.path.join(work, "red.png")
    write_png(red, 192, 192, (220, 40, 40))   # (shown at its size: #25; over 5000 of every 4th pixel)
    with Session(work, "idle-lock", strict=True, config=config) as s:
        holder = connect()
        holder.send(xbus_msg(IDLE, HOLD))
        s.shell()
        launch_with_file("com.freebsdx.imageviewer", red)
        wait_for(lambda: on_screen(s, (220, 40, 40), "before") > 5000, 15, "the picture on screen")
        time.sleep(9)
        check(count(s, "Screen locked") == 0, "locked although held off")
        holder.close()                                  # gone: its hold with it
        wait_for(lambda: count(s, "Screen locked") == 1, 15, "the idle lock")
        wait_for(lambda: count(s, "Lock screen registered") == 1, 15, "the lock screen")
        check(on_screen(s, (220, 40, 40), "locked") == 0, "the desktop shows while locked")
        wait_for(lambda: count(s, "[event] Screen off") == 1, 15, "the screen to go dark")
        time.sleep(0.5)
        check(on_screen(s, (0, 0, 0), "dark") > 50000, "a dark screen isn't black")
        c = connect()
        ev(c, INPUT_MOUSE_MOVE, 1, 0)                   # a mouse that trembles: still dark
        time.sleep(1.5)
        check(count(s, "[event] Screen on") == 0, "a pointer moving one unit woke it")
        ev(c, INPUT_MOUSE_MOVE, 40, 10)                 # one that's moved
        wait_for(lambda: count(s, "[event] Screen on") == 1, 5, "the mouse to wake it")
        check(count(s, "Screen on, woken by the pointer moving (40,10)") == 1, "it doesn't say what woke it")
        wait_for(lambda: count(s, "[event] Screen off") == 2, 15, "the screen to go dark again")
        time.sleep(3)                                   # (its timers go slowly two seconds later)
        def woken(pid):
            """How often its threads have gone to sleep and been woken."""
            out = subprocess.run(["ps", "-H", "-o", "nvcsw=", "-p", str(pid)], capture_output=True, text=True).stdout
            return sum(int(n) for n in out.split())
        locks = [pid for pid, (name, _) in processor_seconds().items() if name == "lockscreen"]
        check(len(locks) == 1, f"{len(locks)} lock screens")
        both = (s.procs[0].pid, locks[0])
        before, since = [woken(p) for p in both], time.time()
        time.sleep(3)
        a_second, its = [(woken(p) - b) / (time.time() - since) for p, b in zip(both, before)]
        check(a_second < 40, f"dark, with nothing to do, the desktop wakes {a_second:.0f} times a second")
        check(its < 8, f"dark, the lock screen wakes {its:.0f} times a second")
        ev(c, 2, 30, 1, ord("a")), ev(c, 2, 30, 0)
        wait_for(lambda: count(s, "[event] Screen on") == 2, 5, "a key to wake it")
        check(count(s, "Screen on, woken by key 30 (down)") == 1, "it doesn't say the key woke it")
        check(count(s, "Screen unlocked") == 0, "waking it unlocked it")

        # Passing for the lock screen, and guessing at the password.
        evil = connect()
        evil.send(xbus_msg(LOCK, REGISTER))
        evil.send(xbus_msg(LOCK, UNLOCK, struct.pack("64s188s4x", b"", b"guess")))
        evil.send(xbus_msg("com.freebsdx.ScreenLock", 2, struct.pack("<IIII240x", 0, 0, 1, 1)))
        evil.send(xbus_msg(LOCK, 4, struct.pack("<I252x", 0)))      # SetTimeout: never
        wait_for(lambda: count(s, "DENIED: com.freebsdx.ScreenLock op 2") == 1 and count(s, "DENIED: com.freebsdx.Lock op 4") == 1, 5, "auto-lock changes refused")
        wait_for(lambda: count(s, "DENIED: Register") == 1 and count(s, "DENIED: Unlock") == 1, 5, "both refused")
        evil.close()

        # The lock screen killed: still locked, nothing shown or typed, and another starts.
        wait_for(lambda: kill_session(re.escape(os.path.basename(base.OUT)) + "/lockscreen|^lockscreen", signal.SIGKILL) > 0, 5, "a lock screen to kill")
        ev(c, 6)                                        # Super+Space, which opens search
        check(on_screen(s, (220, 40, 40), "killed") == 0, "the desktop shows with the lock screen gone")
        wait_for(lambda: count(s, "Lock screen registered") == 2, 15, "another lock screen")
        check(on_screen(s, (220, 40, 40), "again") == 0, "the desktop shows while locked")
        check(count(s, "Screen unlocked") == 0, "killing the lock screen unlocked it")
        c.close()


def s_unlock_slow(work):
    """A password that takes three seconds to check (a made-up root service): the desktop answers
    meanwhile. One that's right opens the screen, one that's wrong doesn't; nor does a right one
    whose lock screen ended before the answer came: the one there now has been told nothing."""
    path = os.path.join(work, "passwords.sock")
    right = FakePasswords(path, "nope", 3.0)
    keys = {"n": 49, "o": 24, "p": 25, "e": 18}
    with Session(work, "unlock-slow", strict=True, xsessiond=path) as s:
        s.shell()
        c = connect()
        count = lambda text: s.read_log("compositor").count(text)

        def ev(code, ch=0, mods=0):
            for state in (1, 0):
                c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, mods, ch if state else 0)))
                time.sleep(0.1 * base.TIME_SCALE)

        def lock(n):
            ev(38, ord("l"), 8)                                 # Super+L
            wait_for(lambda: count("Lock screen registered") == n, 15, "the lock screen")
            time.sleep(1.0 * base.TIME_SCALE)

        def give(word):
            n = right.asked
            for ch in word: ev(keys[ch], ord(ch))
            ev(28, 13)
            wait_for(lambda: right.asked == n + 1, 5, "the password to be asked about")

        lock(1)
        give("nope")
        for _ in range(5):
            t = time.time()
            check(call("com.freebsdx.Weather", 1, timeout=2) is not None, "the desktop stood still while the password was checked")
            check(time.time() - t < 1.5, "the desktop was slow to answer")
        check(count("Screen unlocked") == 0, "unlocked before it was checked")
        wait_for(lambda: count("Screen unlocked") == 1, 8, "the right password to open it")

        lock(2)
        right.right = "open"
        give("nope")
        wait_for(lambda: count("Unlock refused: wrong password") == 1, 8, "the wrong one to be refused")
        check(count("Screen unlocked") == 1, "a wrong password opened it")
        time.sleep(2.5 * base.TIME_SCALE)                       # (its wait after a wrong one)
        give("open")
        wait_for(lambda: kill_session(re.escape(os.path.basename(base.OUT)) + "/lockscreen|^lockscreen", signal.SIGKILL) > 0, 5, "a lock screen to kill")
        wait_for(lambda: count("the lock screen that asked is gone") == 1, 8, "the answer")
        wait_for(lambda: count("Lock screen registered") == 3, 15, "another lock screen")
        check(count("Screen unlocked") == 1, "it opened for a lock screen that's gone")
        time.sleep(1.0 * base.TIME_SCALE)
        give("open")
        wait_for(lambda: count("Screen unlocked") == 2, 8, "the right password to open the one there now")
        c.close()
    right.close()


def s_update_badge(work):
    """Updates waiting at login show on the taskbar at once: the shell's first
    question gets the count cached before the check has run (0), and the count the
    check then finds is announced, not left for the shell's next question an hour on.
    (--headless reports FBX_PKG_UPDATES updates instead of asking pkg.)"""
    saved = os.environ.get("FBX_PKG_UPDATES")
    os.environ["FBX_PKG_UPDATES"] = "2"            # read by the compositor Session starts
    try:
        with Session(work, "update-badge") as s:
            d = MouseDriver(s, "xshell")
            shell = s.procs[-1]

            def taskbar():
                """The shell's texts on the taskbar (the bottom of the screen)."""
                before = s.read_log("xshell").count("[ui-dump] end")
                os.kill(shell.pid, signal.SIGUSR1)
                wait_for(lambda: s.read_log("xshell").count("[ui-dump] end") > before, 5, "the shell's screen")
                block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
                return [t for y, t in re.findall(r"\[ui-dump\] \d+,(\d+) (.*)$", block, re.M) if int(y) > 1000]

            wait_for(lambda: "2" in taskbar(), 8, "the update badge saying 2")
            # Pressed, it opens the update in a Terminal, as its notice does.
            x, y, w, h = next(c for c in controls(d) if c[6] == "Updates, 2")[:4]
            d.ptr.click(d.ox + x + w // 2, d.oy + y + h // 2)
            wait_for(lambda: re.search(r"Launching: \S*terminal \S* ?\S*pkg-upgrade.sh", s.read_log("xshell")), 8, "a Terminal with the update")
    finally:
        if saved is None:
            os.environ.pop("FBX_PKG_UPDATES", None)
        else:
            os.environ["FBX_PKG_UPDATES"] = saved


def s_socket_kept(work):
    """A second compositor never takes a running desktop's socket (roadmap 3): one on the
    same socket says another is running and ends before touching anything. The first goes
    on as before: its shell still answers, its socket is the same one. (Only ever this
    test's own socket: a headless run with none set isn't tried here, as with the check
    broken it would reach the live desktop's.)"""
    with Session(work, "socket-kept") as s:
        d = MouseDriver(s, "xshell")
        before = len(d.texts())
        check(before > 0, "the shell shows nothing")
        ino = os.stat(SOCK).st_ino

        def second(env):
            r = subprocess.run([os.path.join(base.OUT, "freebsdx"), "--headless"], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20, text=True)
            return r.returncode, r.stdout

        env = dict(os.environ, XBUS_SOCKET=SOCK)
        code, said = second(env)
        check(code != 0 and "Another desktop is running" in said, f"a second one on the same socket: {code} {said[-400:]}")

        check(os.path.exists(SOCK) and os.stat(SOCK).st_ino == ino, "the first one's socket was removed or replaced")
        time.sleep(1 * base.TIME_SCALE)
        check(s.procs[0].poll() is None, "the first desktop ended")
        check(call("com.freebsdx.Theme", 1) is not None, "the first desktop doesn't answer a new connection")
        check(len(d.texts()) > 0, "its shell shows nothing now")
        check("Removing" not in s.read_log("compositor"), "the first one's socket was taken as dead")


def s_frame_pace(work):
    """An app that draws again from every frame is drawn 60 times a second, not as fast as
    the compositor gives its buffers back. Each frame drawn brings a buffer back, which wakes
    the app's loop at once: the pass for that ran the app's onFrame, which asked for the next
    frame, which was drawn there and then; the template's board was drawn some 250 times a
    second on a laptop, for a third of a processor."""
    with Session(work, "frame-pace") as s:
        s.shell()
        # (Built beside xkit, not with the apps: told where the desktop's shaders are.)
        s.start("pace", [os.path.join(base.OUT, "sdk", "xkit", "xkit_frame_pace")],
                FREEBSDX_SHADER_DIR=os.path.join(base.OUT, "freebsdx.p"))
        rates = lambda: [int(n) / float(t) for n, t in re.findall(r"frame-pace: (\d+) drawn in ([\d.]+) s", s.read_log("pace"))]
        wait_for(lambda: len(rates()) >= 5, 30 * base.TIME_SCALE, "five seconds of frames")
        seen = rates()[1:5]                                  # (the first second has the start in it)
        check(all(r <= 75 for r in seen), f"drawn faster than the screen shows: {[round(r) for r in seen]} a second")
        # (Drawn by the processor on a busy machine it's 15 to 30 a second: only that it goes on.)
        check(all(r >= 3 for r in seen), f"hardly drawn: {[round(r) for r in seen]} a second")


def s_canvas_exit(work):
    """An app with a canvas on the graphics card ends as any program: 0 when its window is
    closed, 1 when the toolkit can't start (its shaders not found). Both ended with a crash:
    the canvas's device was closed from an exit handler, which unloaded the graphics driver
    while the program was still running the driver's own exit handlers."""
    with Session(work, "canvas-exit") as s:
        s.shell()
        exe = os.path.join(base.OUT, "sdk", "xkit", "xkit_card_probe")
        for shaders, want in ((os.path.join(base.OUT, "freebsdx.p"), 0), ("/nonexistent", 1)):
            p = subprocess.Popen([exe], env=s.env(FREEBSDX_SHADER_DIR=shaders), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            try:
                err = p.communicate(timeout=40 * base.TIME_SCALE)[1]
            except subprocess.TimeoutExpired:
                p.kill()
                p.communicate()
                raise Failed(f"the app didn't end (shaders in {shaders})")
            check("probe: card 1" in err, f"the canvas's device wasn't opened: {err[-300:]!r}")
            check(p.returncode == want, f"ended with {p.returncode}, not {want} (shaders in {shaders}): {err[-300:]!r}")


def s_app_keys(work):
    """An app hears every key going down and coming up again (XApplication::setOnKey), as
    a game must to know what is held: before, an app's own handler heard presses only. A
    key it takes goes no further; one it leaves is a shortcut's as ever."""
    with Session(work, "app-keys") as s:
        s.shell()
        s.start("probe", [os.path.join(base.OUT, "sdk", "xkit", "xkit_key_probe")],
                FREEBSDX_SHADER_DIR=os.path.join(base.OUT, "freebsdx.p"))
        wait_for(lambda: "key-probe: ready" in s.read_log("probe"), 20 * base.TIME_SCALE, "the app")
        time.sleep(1.5 * base.TIME_SCALE)
        keys = base.Keys()
        try:
            keys.press(30)                                   # A: the app's own
            keys.press(48, shift=True)                       # B, with Shift: left to the others
        finally:
            keys.close()
        said = lambda: [l.split("key-probe: ", 1)[1] for l in s.read_log("probe").splitlines() if "key-probe: " in l]
        wait_for(lambda: "key 48 up mods 1" in said(), 10 * base.TIME_SCALE, f"the keys: {said()}")
        got = [l for l in said() if l != "ready"]
        check(got == ["key 30 down mods 0", "key 30 up mods 0", "key 48 down mods 1", "shortcut 48", "key 48 up mods 1"],
              f"the keys, in order: {got}")

        # A key held while another window comes to the front: let go, the app that heard it
        # go down hears it come up (it went to the new window, and a game held it for ever).
        c = base.connect()
        try:
            inject = lambda state: c.send(base.xbus_msg("com.freebsdx.Headless", base.HEADLESS_INJECT, struct.pack(base.INPUT_FMT, 2, 32, state, 0, 0)))
            inject(1)
            wait_for(lambda: "key 32 down mods 0" in said(), 10 * base.TIME_SCALE, f"D going down: {said()}")
            s.start("other", [os.path.join(base.OUT, "calculator")])
            wait_for(lambda: "Painting frame" in s.read_log("other"), 20 * base.TIME_SCALE, "another window")
            time.sleep(1.5 * base.TIME_SCALE)
            # (The compositor repeats a held key: the first repeat, the new window's, lets it
            # go in the old one already. Without one, its being let go does.)
            inject(0)
            wait_for(lambda: "key 32 up mods 0" in said(), 10 * base.TIME_SCALE, f"D coming up again, in the app that had it: {said()}")
        finally:
            c.close()


def s_named_driver_missing(work):
    """The desktop starts though the one graphics driver that was named isn't there.
    VK_DRIVER_FILES (and the older VK_ICD_FILENAMES) make Vulkan's loader look at those
    files alone: with a driver that is being tried named there and gone, or unusable, not
    even software rendering was found, and the desktop didn't start. It forgets the names
    then and draws in software, and so do the apps it is the desktop of."""
    gone = os.path.join(work, "no-such-driver.json")
    for names in ({"VK_DRIVER_FILES": gone, "VK_ICD_FILENAMES": gone}, {"VK_ICD_FILENAMES": gone},
                  # Asked for software already (as after the GPU stopped), the name still there.
                  {"VK_DRIVER_FILES": gone, "VK_LOADER_DRIVERS_SELECT": "lvp_icd*"}):
        tag = "named-" + "-".join(sorted(k.split("_")[1].lower() for k in names))
        with mock.patch.dict(os.environ, names):
            with Session(work, tag) as s:
                log = s.read_log("compositor")
                check("None of the graphics drivers that were named can be used" in log,
                      f"{tag}: the compositor doesn't say that it left the named drivers: {log[-400:]!r}")
                ppm = os.path.join(s.logs, "screen.ppm")
                r = subprocess.run([os.path.join(base.OUT, "freebsdx-headless-capture"), ppm], env=s.env(), capture_output=True, timeout=30 * base.TIME_SCALE)
                check(r.returncode == 0 and os.path.exists(ppm) and os.path.getsize(ppm) > 1000, f"{tag}: nothing on the screen")
    # (An app started by the desktop inherits what it was left with; one started by the test,
    # as here, is given the test's own names, so that isn't tried here.)



def s_modem(work):
    """Mobile internet (com.freebsdx.Modem, ROADMAP "Mobile internet"), with a made-up MBIM modem
    (FBX_TEST_MODEM) and a test root service whose umbctl, ifconfig, route, dhclient and
    resolvconf are stand-ins that write down what they were given: the modem is found and told
    to every app, changes are broadcast, the SIM's PIN goes to umbctl on its input (never its
    command line, never a log), connecting gives the APN and roaming, brings it up, adds the
    default route (there was none) and the DNS servers it was given; going offline takes it down.
    All of it as a person does it: Settings' Mobile Network (the PIN, the APN, Connect), the
    taskbar's signal and Quick Settings' Mobile Data tile; an app asking itself is refused. Wi-Fi
    that has an address is the way out while the modem is online."""
    STATUS = "<BBBBBbbBBB2xii16s64s20s64sQQ56x"
    MODEM, GET, PIN, CONNECT, DISCONNECT, CHANGED = "com.freebsdx.Modem", 1, 2, 3, 4, 5

    def status(reply):
        f = struct.unpack(STATUS, reply[44:44 + 256])
        z = lambda b: b.split(b"\0", 1)[0].decode()
        return dict(present=f[0], kind=f[1], sim=f[2], reg=f[3], tech=f[4], bars=f[5], tries=f[6],
                    connected=f[7], roaming=f[8], can_connect=f[9], dbm=f[10], result=f[11],
                    iface=z(f[12]), provider=z(f[13]), address=z(f[14]), model=z(f[15]),
                    used_now=f[16], used_month=f[17])

    def get():
        r = call(MODEM, GET)
        check(r is not None, "the modem service doesn't answer")
        return status(r)

    fake = os.path.join(work, "modem.txt")
    tools = os.path.join(work, "modem-tools")
    calls = os.path.join(tools, "calls.log")
    os.makedirs(tools, exist_ok=True)

    def made_up(**kv):
        with open(fake + ".new", "w") as f:
            f.write("".join(f"{k}={v}\n" for k, v in kv.items()))
        os.replace(fake + ".new", fake)

    made_up(kind="mbim", iface="umb0", sim=2, pin_tries=3, reg=2, dbm=-80, model="Test LTE modem")
    stand_in = ("#!/bin/sh\n"
                "{ echo \"$(basename \"$0\") $*\"; case \"$*\" in *-f\\ /dev/stdin*|-a\\ *) sed 's/^/  < /';; esac; } >> '%s'\n"
                "case \"$(basename \"$0\") $*\" in 'route -n -q get default') exit 1;;\n"
                "  'route -n get default') cat '%s/default.way' 2>/dev/null; exit 0;; esac\n"
                "exit 0\n") % (calls, tools)
    for tool in ("umbctl", "ifconfig", "route", "dhclient", "resolvconf"):
        with open(os.path.join(tools, tool), "w") as f:
            f.write(stand_in)
        os.chmod(os.path.join(tools, tool), 0o755)
    with open(os.path.join(tools, "umb0.address"), "w") as f:
        f.write("10.64.20.7 10.64.20.1\n")
    with open(os.path.join(tools, "umb0.dns"), "w") as f:
        f.write("nameserver 10.64.0.53\n")
    os.environ["FBX_TEST_MODEM"] = fake
    os.environ["FBX_UI_DUMP"] = "1"                        # (what Settings shows, and where)
    try:
        with Session(work, "modem") as s:
            root = s.start("xsessiond", [os.path.join(base.OUT, "xsessiond")],
                           XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(base.OUT, "freebsdx")),
                           XSESSIOND_MODEM_TOOLS=tools, XSESSIOND_FAKE_VT=os.path.join(tools, "vt.log"),
                           XSESSIOND_DEV_PREFIX=tools + "/dev/")      # (never the real console)
            wait_for(lambda: os.path.exists(os.path.join(s.runtime, "no-xsessiond")), 10, "the test root service")

            # Found, and said as it is: the SIM wants its PIN, three tries left, four bars.
            wait_for(lambda: get()["present"] == 1, 10, "the modem to be found")
            st = get()
            check(st["kind"] == 1 and st["iface"] == "umb0" and st["model"] == "Test LTE modem", f"the modem is {st}")
            check(st["sim"] == 2 and st["tries"] == 3, f"the SIM's PIN isn't asked for: {st}")
            check(st["bars"] == 4 and st["dbm"] == -80 and st["can_connect"] == 1, f"the signal is {st}")

            # Settings > Network > Mobile Network: the SIM asks for its PIN, given there.
            stg = MouseDriver(s, "settings_app", "--open", "mobile")

            def shows(what, secs=10):
                wait_for(lambda: any(what in t for t in stg.texts()), secs, f"{what!r} in Settings: {stg.texts()[:60]}")

            def control(label):
                stg.screen()
                block = s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1]
                for x, y, w, h, rest in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block):
                    if rest.split("|")[-1] in (label, label + ", secure"):
                        return int(x) + int(w) // 2, int(y) + int(h) // 2
                raise Failed(f"no control {label}: " + str(re.findall(r"\|([^|\n]*)\n", block)[:80]))

            def press(label):
                x, y = control(label)
                stg.ptr.click(stg.ox + x, stg.oy + y)
                time.sleep(0.5 * base.TIME_SCALE)

            shows("Test LTE modem")
            shows("The SIM card is locked")
            shows("3 tries left before the SIM card is blocked.")
            # A notice says so, once (kept in the list).
            notice = lambda: s.read_log("compositor").count("from Mobile network")
            wait_for(lambda: notice() == 1, 10, "the SIM's notice")
            # A wrong one: said so, when the SIM has answered (umbctl is content before that).
            press("SIM card's PIN")
            stg.type("1111")
            press("Unlock the SIM card")
            wait_for(lambda: "  < pin=1111\n" in open(calls).read(), 15, "the wrong PIN to reach umbctl")
            made_up(kind="mbim", iface="umb0", sim=2, pin_tries=2, reg=2, dbm=-80, model="Test LTE modem")
            shows("That isn't the SIM card's PIN.")
            shows("2 tries left before the SIM card is blocked.")
            press("SIM card's PIN")
            stg.type("4071")
            press("Unlock the SIM card")
            wait_for(lambda: "  < pin=4071\n" in open(calls).read(), 15, "Settings' PIN to reach umbctl")

            # A change is told to everyone.
            listener = connect()
            listener.settimeout(0.5)
            made_up(kind="mbim", iface="umb0", sim=1, reg=3, tech=4, dbm=-101, provider="Test Net", model="Test LTE modem")
            heard, end = None, time.time() + 10 * base.TIME_SCALE
            while heard is None and time.time() < end:
                try:
                    d = listener.recv(4096)
                except socket.timeout:
                    continue
                if len(d) >= 300 and d[8:40].split(b"\0", 1)[0] == MODEM.encode() and struct.unpack("<I", d[40:44])[0] == CHANGED:
                    heard = status(d)
            listener.close()
            check(heard is not None, "no ModemChanged was broadcast")
            check(heard["sim"] == 1 and heard["provider"] == "Test Net" and heard["tech"] == 4 and heard["bars"] == 2,
                  f"the change told is {heard}")
            shows("The SIM card is unlocked.")
            shows("Test Net · LTE · Signal 2 of 4 · Not connected")

            # Online from Settings, with an APN typed there; it's kept for the next time.
            open(calls, "w").close()
            press("Access point (APN)")
            stg.type("web.test")
            press("Connect to the mobile network")
            wait_for(lambda: "  < apn=web.test\n" in open(calls).read(), 40, "Settings' APN to reach umbctl")
            wait_for(lambda: "modem.apn=web.test" in open(os.path.join(s.home, ".config", "freebsd-x", "config")).read(), 5,
                     "the APN to be kept")
            # What going online did: the APN and roaming, up, the way out and the DNS servers.
            log = open(calls).read()
            for said in ("umbctl -f /dev/stdin umb0\n  < apn=web.test\n  < -roaming\n", "ifconfig umb0 up\n",
                         "route -n -q get default\n", "route -q add default 10.64.20.1\n",
                         "resolvconf -a umb0\n  < nameserver 10.64.0.53\n"):
                check(said in log, f"{said!r} wasn't done: {log!r}")
            check(log.index("ifconfig umb0 up") < log.index("route -q add default"), "the route came before the link")
            stg.close()

            # Only Settings gives a SIM its PIN, or takes the computer online: an app can't.
            open(calls, "w").close()
            r = call(MODEM, PIN, struct.pack("<16s16s16s208x", b"umb0", b"1234", b""), timeout=3)
            check(r is None, "an app was let give the SIM a PIN")
            r = call(MODEM, CONNECT, struct.pack("<16s64s48s48sB79x", b"umb0", b"", b"", b"", 0), timeout=3)
            check(r is None, "an app was let go online")
            check(open(calls).read() == "", f"an app's request reached root: {open(calls).read()!r}")

            # Quick Settings' Mobile Data tile (there with a modem): on, with the APN Settings kept.
            open(calls, "w").close()
            d = MouseDriver(s, "xshell")
            time.sleep(1.5 * base.TIME_SCALE)
            # The taskbar's signal bars, named for the network.
            wait_for(lambda: control_at(s, d, "Mobile network: Test Net, Not connected"), 10, "the taskbar's mobile signal")
            quick_tiles(s, d)
            wait_for(lambda: control_at(s, d, "Mobile Data, off"), 5, "the Mobile Data tile, off")
            x, y = control_at(s, d, "Mobile Data, off")
            d.ptr.click(d.ox + x, d.oy + y)
            wait_for(lambda: "  < apn=web.test\n" in open(calls).read(), 40, "the tile to connect with the kept APN")
            check(control_at(s, d, "More about Mobile Data"), "the tile has no \u203a to its settings")

            # Online (as the modem says), the tile is on; pressed, it goes offline.
            online = dict(kind="mbim", iface="umb0", sim=1, reg=3, tech=4, dbm=-101, provider="Test Net", model="Test LTE modem",
                          connected=1, address="10.64.20.7")
            made_up(**online, bytes=5000000)
            wait_for(lambda: control_at(s, d, "Mobile Data, on"), 10, "the Mobile Data tile, on")

            # The data used: counted from when it connected, in whole megabytes.
            made_up(**online, bytes=30400000)
            wait_for(lambda: get()["used_now"] == 25000000, 15, f"25 MB used since connecting: {get()}")
            check(get()["used_month"] == 25000000, f"this month's isn't 25 MB: {get()}")
            open(calls, "w").close()
            x, y = control_at(s, d, "Mobile Data, on")
            d.ptr.click(d.ox + x, d.oy + y)
            wait_for(lambda: "ifconfig umb0 down\n" in open(calls).read(), 15, "the tile to go offline")
            # Offline (as the modem says), this month's total is kept.
            made_up(**{**online, "connected": 0}, bytes=30400000)
            month = time.strftime("%Y-%m")
            wait_for(lambda: f"modem.used={month} 25400000" in open(os.path.join(s.home, ".config", "freebsd-x", "config")).read(), 15,
                     "this month's data to be kept")
            check("resolvconf -d umb0\n" in open(calls).read(), f"offline was {open(calls).read()!r}")

            # Wi-Fi with an address while the modem is online: its router is the way out (FreeBSD's
            # dhclient wouldn't replace the modem's) and the modem's DNS servers go; Wi-Fi gone,
            # the modem's way and servers are back.
            way, wifi = os.path.join(tools, "default.way"), os.path.join(tools, "wifi.way")
            open(calls, "w").close()
            with open(way, "w") as f:
                f.write("   route to: default\n  interface: umb0\n")
            with open(wifi, "w") as f:
                f.write("wlan0 192.168.7.1\n")
            made_up(**online, bytes=30400000, wifi=1)
            wait_for(lambda: "route -q change default 192.168.7.1\n" in open(calls).read(), 15,
                     f"Wi-Fi to be the way out: {open(calls).read()!r}")
            check("resolvconf -d umb0\n" in open(calls).read(), f"the modem's DNS servers stayed: {open(calls).read()!r}")
            os.remove(way)
            os.remove(wifi)
            open(calls, "w").close()
            made_up(**online, bytes=30400000)
            wait_for(lambda: "route -q add default 10.64.20.1\n" in open(calls).read(), 15,
                     f"the modem to be the way out again: {open(calls).read()!r}")
            check("resolvconf -a umb0\n  < nameserver 10.64.0.53\n" in open(calls).read(),
                  f"the modem's DNS servers weren't back: {open(calls).read()!r}")
            check("the way out is wlan0's again" in s.read_log("xsessiond"), "xsessiond didn't say Wi-Fi took the way out")
            made_up(**{**online, "connected": 0}, bytes=30400000)
            d.key(1)

            check(notice() == 1, f"the SIM's notice was said {notice()} times")

            # And nothing secret in a log.
            for name in ("compositor", "xsessiond", "settings_app"):
                check("4071" not in s.read_log(name), f"the SIM's PIN is in {name}'s log")
            check("online" in s.read_log("xsessiond") and "a PIN given to umb0's SIM" in s.read_log("xsessiond"),
                  "xsessiond doesn't say what it did")
            root.terminate()
    finally:
        os.environ.pop("FBX_TEST_MODEM", None)
        os.environ.pop("FBX_UI_DUMP", None)
