"""The plumbing every scenario uses: a headless compositor session, XBus
calls, the pointer and keys, app drivers and pictures.

OUT and TIME_SCALE are changed by headless-e2e.py (--out, --asan) and by
click-test.py: read them as base.OUT and base.TIME_SCALE, never copied.
"""

import datetime
import argparse
import collections
import email
import email.policy
import glob
import base64
import wave
import ssl
import os
import re
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, os.environ.get("FBX_OUT", "out"))   # (another build: FBX_OUT=out-opt)
# Its own XBus socket (the compositor and everything it starts take $XBUS_SOCKET), so
# it runs beside a live desktop without touching it.
SOCK = os.environ.get("FBX_E2E_SOCK") or f"/tmp/fbx-e2e-{os.getpid()}.sock"
if len(os.fsencode(SOCK)) > 103:     # (sun_path's room: the compositor would listen under a name cut short)
    sys.exit(f"FBX_E2E_SOCK is too long, {len(os.fsencode(SOCK))} characters of at most 103: {SOCK}")
os.environ["XBUS_SOCKET"] = SOCK

XBUS_MAGIC = 0x58425553
XBUS_FMT = "<II32sI256s"            # magic, transaction, service[32], opcode, payload[256]
INPUT_FMT = "<IiiIi"                # type, value_a, value_b, modifiers, char_value
RENDER_MSG_SIZE = 56

# Protocol constants (include/shared/protocol.h).
SURFACE_CREATED, SURFACE_CLOSED, SHELL_SURFACE_CREATED = 0, 2, 3
INPUT_MOUSE_MOVE, INPUT_MOUSE_BUTTON, INPUT_MOUSE_WHEEL = 0, 1, 3
WHEEL_NOTCH = 15   # a notch of a mouse's wheel, as libinput says (shared::kWheelNotch)
BTN_LEFT = 272
HEADLESS_INJECT = 3
SHELL_LAUNCH_WITH_FILE = 5
NOTIFICATION_POST = 1

# Oversized-layout reports that are expected (an unbounded table header inside
# a horizontal scroller).
LAYOUT_ALLOW = {"taskmanager": 1}

# Visible content laid out into a zero-size box that is expected to be.
COLLAPSED_ALLOW = {}

# What --asan runs by default. Sanitized processes run 3-5x slower, so the full
# suite took ~14 min; these keep what a sanitizer adds: every app sanitized
# (apps-start) and the compositor paths each scenario drives. Left out: the
# layout/contrast audits (they launch the same apps again; their findings are
# about layout, which the normal run checks) and smoke-tools (~3.5 min).
# --asan --all still runs everything.
ASAN_DEFAULT = ["file-open", "persistence", "shell-trust", "gates", "consent", "shell-keyboard", "fetch", "apps-start", "app-tasks"]

# Low-contrast texts that are expected, by (app, theme).
CONTRAST_ALLOW = {}


class Failed(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise Failed(msg)


TIME_SCALE = 1        # --asan: sanitized binaries start and run several times slower

if os.environ.get("FBX_E2E_PAUSES"):     # (where the run stands still: e2e/pauses.py)
    from e2e import pauses
    pauses.record(os.environ["FBX_E2E_PAUSES"])


def data_of(home, app, *name, cache=False):
    """Where an app keeps its data, or its cache, now (include/shared/app_data.h): one
    folder each, "desktop" for the desktop's own."""
    return os.path.join(home, ".cache" if cache else os.path.join(".local", "share"), "freebsdx", app, *name)


def wait_for(pred, timeout, what):
    deadline = time.time() + timeout * TIME_SCALE
    step = 0.02                              # (most is there at once: asked often at first, then five times a second)
    while time.time() < deadline:
        v = pred()
        if v:
            return v
        time.sleep(step)
        step = min(0.2, step * 1.5)
    raise Failed(f"timed out waiting for {what}")


def until(pred, most):
    """Waits until `pred`, and `most` seconds at the longest: instead of a pause of that length,
    where what's looked at after it says itself what is wrong."""
    deadline = time.time() + most * TIME_SCALE
    while not pred() and time.time() < deadline:
        time.sleep(0.02)


def settled(path, most, quiet=0.4):
    """Waits until the log at `path` has had nothing new for `quiet` seconds (what it's of has
    drawn itself and does nothing more), and `most` seconds at the longest."""
    deadline = time.time() + most * TIME_SCALE
    size, since = -1, time.time()
    while time.time() < deadline:
        now = os.path.getsize(path) if os.path.exists(path) else 0
        if now != size:
            size, since = now, time.time()
        elif time.time() - since >= quiet * TIME_SCALE:
            return
        time.sleep(0.05)


# ── Wire helpers ──────────────────────────────────────────────────────────────

def xbus_msg(service, opcode, payload=b"", tid=1):
    return struct.pack(XBUS_FMT, XBUS_MAGIC, tid, service.encode(), opcode, payload)


def connect():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    s.connect(SOCK)
    return s


def call(service, opcode, payload=b"", timeout=1.5):
    """Send one XBus request on a fresh connection; return the reply or None."""
    s = connect()
    tid = 4242
    s.send(xbus_msg(service, opcode, payload, tid))
    end = time.time() + timeout
    try:
        while True:
            # A deadline, not just a socket timeout: broadcasts arriving would
            # restart that one for as long as they keep coming.
            left = end - time.time()
            if left <= 0:
                return None
            s.settimeout(left)
            d = s.recv(4096)
            if not d:          # the compositor is gone; never spin on a closed socket
                return None
            if len(d) >= 300 and struct.unpack("<I", d[4:8])[0] == tid:
                return d
    except socket.timeout:
        return None
    finally:
        s.close()


def send(service, opcode, payload=b""):
    s = connect()
    s.send(xbus_msg(service, opcode, payload))
    time.sleep(0.2)
    s.close()


def render_msg(surface_id, status, w=400, h=300):
    return struct.pack("<IIII", surface_id, status, w, h).ljust(RENDER_MSG_SIZE, b"\0")


def consent_card(s):
    """Where the card of the last question the desktop asked is: (height, x, y). It's a 460-wide
    layer of the shell's input region, told after the question; the card of the one before
    was at the same place, and a click there before this one is up goes to nobody."""
    def last():
        parts = s.read_log("compositor").split("Consent: asking")
        return re.findall(r"460x(\d+)@(\d+),(\d+)", parts[-1]) if len(parts) > 1 else []
    h, x, y = map(int, wait_for(last, 10, "the consent card")[-1])
    time.sleep(0.5 * TIME_SCALE)        # (a press in a card's first 0.4 s isn't an answer)
    return h, x, y


def recv_render_reply(s, timeout=2.0):
    """The next 56-byte RenderMessage on s (skipping broadcasts), or None."""
    end = time.time() + timeout
    try:
        while True:
            left = end - time.time()
            if left <= 0:
                return None
            s.settimeout(left)
            d = s.recv(4096)
            if not d:
                return None
            if len(d) == RENDER_MSG_SIZE:
                return struct.unpack("<IIII", d[:16])
    except socket.timeout:
        return None


class Pointer:
    """Injected mouse input on one connection (many short ones overflow the
    compositor's accept backlog). Motion is relative; it clamps at the edges.
    The compositor takes them in order, all there are at each frame: a pause between
    two is for what's under the pointer, to be told of the one before the next."""
    BETWEEN = 0.04

    def __init__(self):
        self.s = connect()

    def _inject(self, typ, a, b, pause=BETWEEN, mods=0):
        payload = struct.pack(INPUT_FMT, typ, a, b, mods, 0)
        self.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, payload))
        time.sleep(pause * TIME_SCALE)

    def click(self, x, y):
        self._inject(INPUT_MOUSE_MOVE, -10000, -10000, 0)
        self._inject(INPUT_MOUSE_MOVE, x, y)
        time.sleep(0.05 * TIME_SCALE)
        self._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
        self._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
        time.sleep(0.15 * TIME_SCALE)

    def double_click(self, x, y):
        self._inject(INPUT_MOUSE_MOVE, -10000, -10000, 0)
        self._inject(INPUT_MOUSE_MOVE, x, y)
        time.sleep(0.05 * TIME_SCALE)
        for down in (1, 0, 1, 0):                         # (0.45 s apart at most is a double click)
            self._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, down)
            time.sleep(0.03)                              # (two presses in one millisecond are one, to Chromium)
        time.sleep(0.15 * TIME_SCALE)

    def to(self, x, y):
        self._inject(INPUT_MOUSE_MOVE, -10000, -10000, 0)
        self._inject(INPUT_MOUSE_MOVE, x, y)

    def drag(self, x, y, dx, dy, steps=10):
        self.to(x, y)
        self._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
        for _ in range(steps):
            self._inject(INPUT_MOUSE_MOVE, dx // steps, dy // steps)
        self._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
        time.sleep(0.5 * TIME_SCALE)

    def wheel(self, x, y, amount, times=1):
        self.to(x, y)
        for _ in range(times):
            self._inject(INPUT_MOUSE_WHEEL, 0, amount)
        time.sleep(0.5 * TIME_SCALE)

    def close(self):
        self.s.close()


def launch_with_file(app_id, path):
    payload = app_id.encode().ljust(64, b"\0") + path.encode().ljust(188, b"\0")
    send("com.freebsdx.Shell", SHELL_LAUNCH_WITH_FILE, payload)


def write_png(path, w, h, rgb):
    raw = b"".join(b"\0" + bytes(rgb) * w for _ in range(h))
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(png)


# ── Processes ─────────────────────────────────────────────────────────────────

SANITIZER_RE = re.compile(r"(ERROR: AddressSanitizer: .*|\S+: runtime error: .*)")


# Services that run off the compositor's loop (xbus_dispatcher.cc's workers): one of theirs
# in a "slow XBus handler" line means it's on the loop again, holding up the desktop. (Not
# when the line says the processor was busy: others had it, and the call did next to nothing.)
OFF_LOOP_RE = re.compile(r"slow XBus handler: (com\.freebsdx\.(?:(?:Disk|Network|Bluetooth|SysLog|PkgUpdates) op \d+|Audio op 6) took \d+ ms) \(blocks")


def off_loop_reports(work, scanned):
    """Calls to an off-loop service that held up the loop, in compositor logs not yet scanned."""
    found = []
    for dirpath, _, files in os.walk(work):
        for fn in files:
            path = os.path.join(dirpath, fn)
            if fn != "compositor.log" or path in scanned:
                continue
            scanned.add(path)
            with open(path, errors="replace") as f:
                found += [m.group(1) for m in OFF_LOOP_RE.finditer(f.read())]
    return found


# What the desktop says when something's wrong, whatever a scenario looked at itself: one that
# did all it was to, with an app gone down behind it, passed.
PROBLEM_RE = re.compile(r"\[event\] \[(?:WARN|ERROR)\] .*|.*terminate called.*|.*libc\+\+abi: .*|"
                        r".*failed to load face: .*|.*The display server refused the surface.*|"
                        r".*Surface cap \(\d+\) reached.*|.*FrameReady for unknown surface.*")
# (What this ends itself, when it's done with it; and the desktop's icons, a program of their
# own that goes on when the shell starts again: the second one it starts is refused, and ends.)
OWN_DOING_RE = re.compile(r"App ended badly: .*, Terminated\)|\[desktop\] \[ERROR\] The display server refused the surface")
# And what a scenario brings about on purpose, or has no way round, by its name. It's said why.
EXPECTED = {
    # A tab's process or an app's killed, to see what's shown, or to open it again.
    "tab-crash": [r"App ended badly: browser .*, Killed\)", r"App was ended: browser "],
    "tab-keys": [r"App ended badly: browser .*, Killed\)", r"App was ended: browser "],
    "taskbar-apps": [r"App ended badly: calculator .*, Killed\)", r"App was ended: calculator "],
    # An app made to crash, to be opened again from its notice.
    "open-again": [r"App ended badly: (texteditor|calculator) .*, Segmentation fault\)"],
    "tab-close": [r"App was ended: browser "],
    "tab-session": [r"App was ended: browser "],
    "webhistory": [r"App was ended: browser "],
    "shell-crash": [r"The shell \(pid \d+\) crashed: Segmentation fault"],
    "consent-two": [r"The shell \(pid \d+\) crashed: Segmentation fault"],
    "shell-freeze": [r"The shell \(pid \d+\) froze, and was stopped"],
    "idle-lock": [r"The lock screen ended while locked"],
    "unlock-slow": [r"The lock screen ended while locked", r"Unlock refused: wrong password"],
    # Signed out of a desktop xsessiond didn't start: the sign-in screen comes while the shell,
    # told to end, is still there. (Where people sign in, the whole desktop ends instead.)
    "leaving-waits": [r"\[xshell\] \[ERROR\] The display server refused the surface"],
    "leaving-copies": [r"\[xshell\] \[ERROR\] The display server refused the surface"],
    # A battery that's nearly empty.
    "battery": [r"Battery nearly empty \(4%\)"],
    # A wrong password typed.
    "sign-in": [r"Sign-in refused for \w+: (wrong password|this desktop was started by another account)", r"Unlock refused: wrong password"],
    # Wrong PINs typed, five of them: the password is needed then.
    "pin": [r"Unlock refused: wrong PIN", r"Unlock refused: wrong password"],
}


def log_problems(work, scanned, name):
    """Distinct problem lines ("<log>: <line>") in logs not yet scanned, but for those `name` expects."""
    expected = [re.compile(e) for e in EXPECTED.get(name, [])] + [OWN_DOING_RE]
    found = []
    for dirpath, _, files in os.walk(work):
        for fn in files:
            path = os.path.join(dirpath, fn)
            if not fn.endswith(".log") or path in scanned:
                continue
            scanned.add(path)
            seen = set()
            with open(path, errors="replace") as f:
                for line in f:
                    line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
                    # (Not what's drawn on the screen, which --keep's dumps write out too.)
                    if len(line) > 600 or line.startswith("[ui-dump]") or not PROBLEM_RE.fullmatch(line):
                        continue
                    key = re.sub(r"0x[0-9a-f]+|\d+", "#", line)
                    if key in seen or any(e.search(line) for e in expected):
                        continue
                    seen.add(key)
                    found.append(f"{os.path.relpath(path, work)}: {line[:160]}")
    return found


def sanitizer_reports(work, scanned):
    """Distinct sanitizer reports ("<log>: <first line>") in logs not yet scanned."""
    found = []
    for dirpath, _, files in os.walk(work):
        for fn in files:
            path = os.path.join(dirpath, fn)
            if not fn.endswith(".log") or path in scanned:
                continue
            scanned.add(path)
            seen = set()
            for line in open(path, "rb").read().decode("utf-8", "replace").splitlines():
                m = SANITIZER_RE.search(line)
                if m:
                    # Same site reported per-call: keep one per source location.
                    key = re.sub(r"0x[0-9a-f]+", "", m.group(1))
                    if key not in seen:
                        seen.add(key)
                        found.append(f"{os.path.relpath(path, work)}: {m.group(1)[:160]}")
    return found


def live_session():
    """Is something already serving this run's socket? (A live desktop is on its own.)
    One named by this very process's number that no one answers is a killed run's, whose number
    has come round again (code-git, 2026-12-28): it's removed. One that was named to us stays,
    as a compositor that's very busy refuses as well."""
    try:
        with connect():
            return "a compositor socket exists at " + SOCK
    except FileNotFoundError:
        return None
    except OSError as e:
        left = isinstance(e, ConnectionRefusedError) and SOCK == f"/tmp/fbx-e2e-{os.getpid()}.sock"
        if not left or not stat.S_ISSOCK(os.lstat(SOCK).st_mode):
            return f"there's something at {SOCK} already ({e.strerror})"
        os.unlink(SOCK)
        return None


def built_apps():
    """(binary name, path) of every app bundle with a built binary."""
    apps = []
    apps_dir = os.path.join(ROOT, "apps")
    for bundle in sorted(os.listdir(apps_dir)):
        if not bundle.endswith(".xapp"):
            continue
        base = bundle[:-5].lower()
        try:
            m = re.search(r'"executable":\s*"([^"]*)"', open(os.path.join(apps_dir, bundle, "manifest.json")).read())
            if m:
                base = os.path.basename(m.group(1)).lower()
        except OSError:
            pass
        for cand in (base, base + "_app"):
            p = os.path.join(OUT, cand)
            if os.access(p, os.X_OK):
                apps.append((cand, p))
                break
    return apps


class Session:
    """A headless compositor with a throwaway $HOME, plus whatever a scenario
    starts in it. Everything is torn down on exit."""

    def __init__(self, workdir, name, strict=False, config=None, browser_engine="/nonexistent", with_shell=False,
                 test_mic=None, xblued=None, xsessiond=None):
        self.xsessiond = xsessiond   # the root service's socket (FakePasswords); none by default
        self.xblued = xblued   # the Bluetooth service's socket (FakeBluetoothDaemon); none by default
        self.test_mic = test_mic or []   # raw 16 kHz recordings the test microphone plays (FBX_TEST_MIC)
        self.with_shell = with_shell   # the compositor starts the shell, as after logging in
        self.browser_engine = browser_engine
        self.home = os.path.join(workdir, name, "home")
        self.logs = os.path.join(workdir, name)
        self.runtime = os.path.join(workdir, name, "runtime")   # where Wayland's socket goes
        os.makedirs(self.runtime, mode=0o700, exist_ok=True)
        os.makedirs(os.path.join(self.home, ".config", "freebsd-x"), exist_ok=True)
        # (welcome.done: not a first sign-in, or the welcome (#41) opens over every test;
        # the welcome scenario passes config=False: a new person, no settings yet.)
        if config is not False:
            with open(os.path.join(self.home, ".config", "freebsd-x", "config"), "w") as f:
                f.write("welcome.done=1\n" + (config or ""))
        # FBX_E2E_DESKTOP_FONT=x-hangul or x-hangul-all: every session with the desktop's font
        # chosen (shared/desktop_font.h), so a whole run (layout-audit, contrast) can be done in
        # it. A scenario that chose its own (x-hangul, korean-x-hangul) keeps it.
        font = os.environ.get("FBX_E2E_DESKTOP_FONT", "")
        chosen = os.path.join(self.home, ".local", "share", "freebsdx", "desktop", "desktop-font")
        if font and name != "x-hangul" and not os.path.exists(chosen):
            os.makedirs(os.path.dirname(chosen), exist_ok=True)
            with open(chosen, "w") as f:
                f.write(font + "\n")
        self.strict = strict
        self.procs = []

    def env(self, **extra):
        # FBX_NEARBY: nor does Files look round the real network for computers.
        # FBX_NO_AUDIO: nothing here should play through the real sound card.
        # FBX_NO_SYSLOG: a test's events stay out of the computer's /var/log/freebsdx.log.
        e = dict({"FBX_FIRST_START": "/nonexistent", "FBX_NEARBY": "none"} | dict(os.environ), HOME=self.home, FBX_NO_AUDIO="1", FBX_NO_SYSLOG="1", XDG_RUNTIME_DIR=self.runtime,
                 # What pages say in their consoles, which the Browser keeps to itself otherwise.
                 XWEB_PAGE_LOG=os.environ.get("XWEB_PAGE_LOG", "1"),
                 # No test talks to the real computer's root service (it can restart it).
                 XSESSIOND_SOCK=self.xsessiond or os.path.join(self.runtime, "no-xsessiond"),
                 # Nor the real Bluetooth service (a test could turn the adapter off,
                 # or connect and disconnect the person's own devices).
                 XBLUED_SOCK=self.xblued or os.path.join(self.runtime, "no-xblued"),
                 # Starting Chromium costs seconds in every scenario that opens each
                 # app; they get the Browser's own window instead.
                 FBX_BROWSER_ENGINE=self.browser_engine,
                 FBX_BROWSER_ARGS="--disable-background-networking")
        # Run from a terminal in the desktop, it says "our output is the session's log": then
        # what the compositor starts (its shell) writes there, not in the test's logs.
        e.pop("FBX_XLOGD_SESSION", None)
        e.update(extra)
        return e

    def log(self, name):
        return os.path.join(self.logs, name + ".log")

    def read_log(self, name):
        try:
            return open(self.log(name), "rb").read().decode("utf-8", "replace")
        except OSError:
            return ""

    def start(self, name, argv, **env):
        f = open(self.log(name), "wb")
        p = subprocess.Popen(argv, cwd=ROOT, env=self.env(**env), stdout=f, stderr=subprocess.STDOUT,
                             start_new_session=True)   # own group: its children die with it
        self.procs.append(p)
        return p

    def __enter__(self):
        argv = [os.path.join(OUT, "freebsdx"), "--headless"] + (["--strict-shell-trust"] if self.strict else [])
        if self.with_shell:
            argv.append("--with-shell")
        self.start("compositor", argv, FBX_SHELL_LOG=self.log("xshell"),
                   **({"FBX_UI_DUMP": "1"} if self.with_shell else {}),
                   **({"FBX_TEST_MIC": ":".join(self.test_mic)} if self.test_mic else {}))
        try:
            wait_for(lambda: os.path.exists(SOCK), 15, "the compositor socket")
        except BaseException:
            self.__exit__()   # a failed start must not leave a compositor behind
            raise
        settled(self.log("compositor"), 1.0)
        return self

    def shell(self):
        self.start("xshell", [os.path.join(OUT, "xshell")])
        wait_for(lambda: "Shell Surface CREATED (ID: 999)" in self.read_log("compositor"), 20, "the shell surface")
        settled(self.log("xshell"), 2.0, quiet=0.6)

    def __exit__(self, *exc):
        for p in reversed(self.procs):
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        deadline = time.time() + 5
        for p in self.procs:
            try:
                p.wait(max(0.1, deadline - time.time()))
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait()
                # A killed compositor can't unlink its socket.
                if p is self.procs[0] and os.path.exists(SOCK):
                    os.unlink(SOCK)
        wait_for(lambda: not os.path.exists(SOCK), 10, "the compositor socket to go away")
        return False


_seen_ours = {}   # pid → when it started, of processes session_pids() knew as this run's


def session_pids(pattern, exact=False):
    """Processes matching `pattern` that belong to this run: they carry its
    XBUS_SOCKET (everything the headless compositor starts inherits it). A live
    desktop's Browser, Chromium, bridge or lock screen is never counted, waited
    for, or killed."""
    r = subprocess.run(["pgrep", "-x" if exact else "-f", pattern], capture_output=True, text=True)
    mine = "XBUS_SOCKET=" + SOCK
    out = []
    for pid in r.stdout.split():
        env = subprocess.run(["procstat", "-e", pid], capture_output=True, text=True)
        # (For about one process in 30 the kernel says ENOMEM for as long as it runs:
        # then it's this run's if this script is what started it.)
        # Or if it was before: what started it may have ended since (the shell, crashed).
        hidden = "Cannot allocate memory" in env.stderr
        if mine in env.stdout.split() or (hidden and (started_by_us(pid) or _seen_ours.get(pid) == started_at(pid))):
            _seen_ours[pid] = started_at(pid)
            out.append(pid)
    return out


def started_at(pid):
    return subprocess.run(["ps", "-o", "lstart=", "-p", pid], capture_output=True, text=True).stdout.strip() or "gone"


def started_by_us(pid):
    rows = subprocess.run(["ps", "-ax", "-o", "pid=", "-o", "ppid="], capture_output=True, text=True).stdout.split("\n")
    parent = dict(r.split() for r in rows if r.strip())
    for _ in range(20):
        if pid == str(os.getpid()):
            return True
        pid = parent.get(pid, "")
    return False


def kill_session(pattern, sig=signal.SIGTERM, exact=False):
    """Signals this run's processes matching `pattern`; how many it reached."""
    n = 0
    for pid in session_pids(pattern, exact):
        try:
            os.kill(int(pid), sig)
            n += 1
        except ProcessLookupError:
            pass
    return n


def procs_running(binary_path):
    """How many of this run's processes run this binary: by <build folder>/<name>
    (out/imageviewer, builddir/imageviewer, bin/imageviewer), as the shell may
    launch it by a relative or an absolute path."""
    rel = os.path.basename(os.path.dirname(binary_path)) + "/" + os.path.basename(binary_path)
    return len(session_pids("(^|/)" + re.escape(rel) + "( |$)"))


# ── Scenarios ─────────────────────────────────────────────────────────────────

def on_screen(s, rgb, tag):
    """How many (sampled) pixels of the screen are this colour, give or take a little."""
    ppm = os.path.join(s.logs, tag + ".ppm")
    for _ in range(2):          # (once in some thousand there's no answer: said, and asked again)
        got = subprocess.run([os.path.join(OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * TIME_SCALE)
        if os.path.exists(ppm):
            break
        print(f"    no picture {tag}: {got.returncode} {got.stderr.decode(errors='replace').strip()}", flush=True)
    else:
        return 0
    parts = open(ppm, "rb").read().split(b"\n", 3)
    pix, near = parts[3], 0
    for i in range(0, len(pix) - 2, 3 * 4):
        if abs(pix[i] - rgb[0]) < 12 and abs(pix[i + 1] - rgb[1]) < 12 and abs(pix[i + 2] - rgb[2]) < 12:
            near += 1
    return near


class Keys:
    """Injected key presses on one connection (KeyPress = 2; Shift = 1)."""

    def __init__(self):
        self.s = connect()

    def press(self, code, shift=False):
        for state in (1, 0):
            payload = struct.pack(INPUT_FMT, 2, code, state, 1 if shift else 0, 0)
            self.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, payload))
            time.sleep(0.05 * TIME_SCALE)
        time.sleep(0.25 * TIME_SCALE)

    def close(self):
        self.s.close()


def started(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return "Z" not in subprocess.run(["ps", "-o", "state=", "-p", str(pid)], capture_output=True, text=True).stdout


def fnv1a64(text):
    h = 1469598103934665603
    for b in text.encode():
        h = ((h ^ b) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def count_rgb(ppm_path, rgb, step=4):
    """Pixels (sampling every `step`-th) of exactly colour `rgb` in a P6 capture."""
    data = open(ppm_path, "rb").read()
    parts = data.split(b"\n", 3)              # P6, "w h", maxval, pixels
    pix = memoryview(parts[3])
    want = bytes(rgb)
    return sum(1 for i in range(0, len(pix) - 2, 3 * step) if pix[i:i + 3] == want)


def audit_count(text):
    m = re.search(r"\[layout-audit\] (\d+) oversized", text)
    return int(m.group(1)) if m else None


def collapsed_count(text):
    m = re.search(r"\[layout-audit\] (\d+) collapsed", text)
    return int(m.group(1)) if m else 0


def no_margin(text):
    m = re.search(r"\[layout-audit\] (\d+) text\(s\) without margin", text)
    return int(m.group(1)) if m else None


def low_contrast(text):
    m = re.search(r"\[layout-audit\] (\d+) low-contrast", text)
    return int(m.group(1)) if m else 0


THEME_SET = 0x02


class AppDriver:
    """Drives one app the way a user would — keys on the keyboard — and reads
    back what it shows: FBX_UI_DUMP=1 makes an xkit app print its visible text
    (labels and fields, with positions) when sent SIGUSR1."""
    KEYCODE = {**{str(d): (11 if d == 0 else d + 1) for d in range(10)},
               "+": 13, "=": 13, "^": 7, "-": 12, "*": 9, "/": 53, ".": 52, " ": 57}

    def __init__(self, session, name, *args, env=None):
        self.s, self.name = session, name
        self.p = session.start(name, [os.path.join(OUT, name), *args], FBX_UI_DUMP="1", **(env or {}))
        wait_for(lambda: "Painting frame" in session.read_log(name), 15, f"{name} to paint")
        # (With the keys alone nothing tells when the window has been given them: a second.
        # A MouseDriver finds the window's real place next, which takes as long as it takes.)
        if type(self) is AppDriver:
            time.sleep(1.0 * TIME_SCALE)
        else:
            settled(session.log(name), 1.0)
        self.c = connect()

    def key(self, code, ch="", shift=False, ctrl=False, alt=False, held=0.06):
        mods = (1 if shift else 0) | (2 if ctrl else 0) | (4 if alt else 0)
        for state in (1, 0):
            payload = struct.pack(INPUT_FMT, 2, code, state, mods, ord(ch) if ch else 0)
            self.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, payload))
            time.sleep(held * TIME_SCALE)

    def type(self, text):
        for ch in text:
            self.key(self.KEYCODE.get(ch.lower(), 30 if ch.isalpha() else 57), ch, shift=ch in "+*^", held=0.02)
        time.sleep(0.3 * TIME_SCALE)

    def tab(self, shift=False): self.key(15, shift=shift)
    def enter(self): self.key(28); time.sleep(0.3 * TIME_SCALE)

    def screen(self):
        """The app's visible texts as [(x, y, text)]."""
        before = self.s.read_log(self.name).count("[ui-dump] end")
        os.kill(self.p.pid, signal.SIGUSR1)
        wait_for(lambda: self.s.read_log(self.name).count("[ui-dump] end") > before, 5, f"{self.name}'s screen")
        block = self.s.read_log(self.name).rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
        out = []
        for line in block.splitlines():
            m = re.match(r"\[ui-dump\] (-?\d+),(-?\d+) (.*)", line)
            if m:
                out.append((int(m.group(1)), int(m.group(2)), m.group(3)))
        return out

    def texts(self):
        return [t for _, _, t in self.screen()]

    def close(self):
        self.c.close()
        try:
            os.killpg(self.p.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        self.p.wait()


class MouseDriver(AppDriver):
    """An AppDriver that is used with the mouse: `press` what it shows by its text."""

    def __init__(self, session, name, *args, env=None, at=None):
        super().__init__(session, name, *args, env=env)
        # (The keys go the way the clicks do: on two connections, a desktop that was busy read
        # either first, and what was typed after a click came before it.)
        self.ptr = Pointer()
        self.c.close()
        self.c = self.ptr.s
        # (The shell's is found on its taskbar: the bare desktop is the desktop icons', #39.)
        # Until it says the same twice (a window that's still opening moves), and has been
        # told of the pointer at all: it says 0,0 before, which put the window at `at`.
        at, was, until = at or ((1200, 1040) if name == "xshell" else (960, 540)), None, time.time() + 5 * TIME_SCALE
        while True:
            self.locate(at)
            if ((self.ox, self.oy) == was and was != tuple(at)) or time.time() >= until:
                break
            was = (self.ox, self.oy)

    def locate(self, at):
        """Where the window is, from where it says a pointer at `at` (over it) is."""
        self.ptr.to(*at)
        time.sleep(0.2 * TIME_SCALE)
        self.screen()
        m = re.findall(r"\[ui-dump\] pointer (\d+),(\d+)", self.s.read_log(self.name))
        self.ox, self.oy = at[0] - int(m[-1][0]), at[1] - int(m[-1][1])

    def locate_until(self, at, want, timeout=10):
        """locate() until the window is at `want` (a move or a maximize animates, and
        under load it takes longer): True once it is, False if it isn't in time."""
        deadline = time.time() + timeout * TIME_SCALE
        while True:
            self.locate(at)
            if (self.ox, self.oy) == tuple(want):
                return True
            if time.time() >= deadline:
                return False
            time.sleep(0.3)

    def reveal(self, what, side=0.6):
        """Turns the wheel until `what` is in the window, away from its edges."""
        _, h = self.size()
        def at():
            return next((y for _, y, t in self.screen() if t.strip() == what and 80 < y < h - 60), None)
        for _ in range(60):
            y = at()
            while y is not None:             # (there: once it's come to rest)
                time.sleep(0.15 * TIME_SCALE)
                was, y = y, at()
                if y == was:
                    return
            w, _ = self.size()
            self.ptr.to(self.ox + int(w * side), self.oy + h // 2)
            self.ptr._inject(INPUT_MOUSE_WHEEL, 0, WHEEL_NOTCH)
            time.sleep(0.15 * TIME_SCALE)
        raise Failed(f"{self.name}: {what} can't be brought into view")

    def size(self):
        m = re.findall(r"\[ui-dump\] window (\d+)x(\d+)", self.s.read_log(self.name))
        return int(m[-1][0]), int(m[-1][1])

    def where(self, what):
        """The screen position of the first text that is `what` (or for which it's true)."""
        is_it = what if callable(what) else (lambda t: t.strip() == what)
        hits = [(x, y) for x, y, t in self.screen() if is_it(t)]
        if not hits:
            raise Failed(f"{self.name}: {what} isn't in view: {self.texts()[:30]}")
        return self.ox + hits[0][0] + 5, self.oy + hits[0][1] + 6

    def press(self, what, wait=3, click=None):
        """Clicks `what`, once it's shown: what a click before opened (a menu, a page)
        may not be drawn yet on a busy machine (websearch's Favourites > Settings)."""
        deadline = time.time() + wait * TIME_SCALE
        while True:
            try:
                at = self.where(what)
                break
            except Failed:
                if time.time() >= deadline:
                    raise
                time.sleep(0.2)
        (click or self.ptr.click)(*at)

    def open(self, what, wait=3):
        """Double-clicks `what`, once it's shown: a folder or a file in Files."""
        self.press(what, wait, self.ptr.double_click)

    def move_by(self, dx):
        """Drag the window sideways by its title bar."""
        x, y = self.ox + 200, self.oy - 12
        self.ptr.drag(x, y, dx, 0)
        was, deadline = None, time.time() + 5 * TIME_SCALE      # (till it's come to rest)
        while (self.locate((960 + dx, 540)), (self.ox, self.oy))[1] != was and time.time() < deadline:
            was = (self.ox, self.oy)

    def close(self):
        self.ptr.close()
        super().close()


def dialog_cancel(d):
    """Cancel in the question on top (a form under it may have a Cancel of its own)."""
    x, y = [(x, y) for x, y, t in d.screen() if t.strip() == "Cancel"][-1]
    d.ptr.click(d.ox + x + 5, d.oy + y + 6)


class Watcher:
    """A plain app-level connection that collects what it's sent, to prove what
    other apps do NOT get to see."""

    def __init__(self):
        self.s = connect()
        self.s.send(xbus_msg("com.freebsdx.Notes", 5, struct.pack("<I", 0).ljust(256, b"\0")))   # register
        self.seen = []
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        try:
            while True:
                d = self.s.recv(4096)
                if not d:
                    return
                self.seen.append(d)
        except OSError:
            return

    def saw(self, service):
        tag = service.encode()
        return [d for d in self.seen if len(d) >= 300 and d[8:40].split(b"\0")[0] == tag]

    def close(self):
        self.s.shutdown(socket.SHUT_RDWR)
        self.s.close()


def centre_of(s, colour, tag):
    """Where on screen `colour` is: the middle of everything that colour. Not of a few
    dots of it elsewhere, as an icon in the taskbar may have: rows and columns with
    hardly any of it don't count."""
    on_screen(s, colour, tag)
    parts = open(os.path.join(s.logs, tag + ".ppm"), "rb").read().split(b"\n", 3)
    w, h = map(int, parts[1].split())
    xs, ys = [], []
    for y in range(0, h, 2):
        row = parts[3][y * w * 3:(y + 1) * w * 3]
        for x in range(0, w, 2):
            if all(abs(row[x * 3 + i] - colour[i]) < 10 for i in range(3)):
                xs.append(x)
                ys.append(y)
    check(xs, f"nothing {colour} on screen ({tag})")

    def middle(of):
        counts = collections.Counter(of)
        most = max(counts.values())
        real = [at for at, n in counts.items() if n * 10 >= most]
        return (min(real) + max(real)) // 2
    return middle(xs), middle(ys)


def folders_in(path):
    """How many folders the picker lists before the files (folders first; not the hidden ones)."""
    return sum(1 for n in os.listdir(path) if not n.startswith(".") and os.path.isdir(os.path.join(path, n)))


def pick_file(d, index, home):
    """In the open picker, whose list has the keys: down past the folders to the file, and Enter."""
    for _ in range(index + folders_in(home) + 1):
        d.key(108)
    d.enter()


def window_top(ppm, x, below_y):
    """The row of a window's title bar: the dark band at the very top of its column."""
    parts = open(ppm, "rb").read().split(b"\n", 3)
    w = int(parts[1].split()[0])
    y = below_y
    while y > 0:
        r, g, b = parts[3][(y * w + x + 40) * 3:(y * w + x + 40) * 3 + 3]
        if r < 60 and g < 60 and b < 70 and abs(int(b) - int(r)) < 12:   # the title bar's grey
            return y
        y -= 1
    return below_y


# What `from .base import *` gives: everything but the two settings read live.
def control_at(s, d, label):
    """The middle of the shell's control whose label is `label` (its accessible name,
    from the ui-dump), or None."""
    d.screen()
    block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1]
    for x, y, w, h, l in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block):
        if l.split("|")[-1] == label:
            return int(x) + int(w) // 2, int(y) + int(h) // 2
    return None


def controls(d):
    """What can be pressed or typed in, in a window: [(x, y, w, h, kind, value, name)]."""
    d.screen()
    block = d.s.read_log(d.name).rsplit("[ui-dump] begin", 1)[1]
    return [(int(x), int(y), int(w), int(h), kind, value, name) for x, y, w, h, kind, value, name in
            re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in ([^|\n]*)\|([^|\n]*)\|([^\n]*)", block)]


def keyboard_on(d):
    """The control that has the keyboard in a window (its name), or None."""
    d.screen()
    block = d.s.read_log(d.name).rsplit("[ui-dump] begin", 1)[1]
    m = re.search(r"\[ui-dump\] keyboard on (.*)", block)
    return m and m.group(1).strip()


def quick_tiles(s, d):
    """Open Quick Settings on its tiles: the sound icon opens it on the sound outputs
    (with the volume), and Back goes to the tiles."""
    d.press("\U0001F50A")
    wait_for(lambda: control_at(s, d, "Back"), 5, "the sound icon to open Quick Settings on the sound outputs")
    x, y = control_at(s, d, "Back")
    d.ptr.click(d.ox + x, d.oy + y)
    wait_for(lambda: control_at(s, d, "Choose the tiles"), 5, "Back to the tiles")


def answer_picker(shell, path):
    """The file picker's answer to the app that asks, as the shell gives it; None: cancelled.
    `shell` is a connection that has said it's the shell."""
    PICK, until = "com.freebsdx.FileChooser", time.time() + 5
    while time.time() < until:
        data = shell.recv(1 << 16)
        if len(data) == struct.calcsize(XBUS_FMT) and PICK.encode() in data and struct.unpack_from("<I", data, 40)[0] == 0x04:
            rid = struct.unpack_from("<I", data, 48)[0]
            said = struct.pack("<4I", 5, rid, 0 if path else 1, 1 if path else 0) + (path or "").encode()
            return shell.send(xbus_msg(PICK, 0x05, said.ljust(256, b"\0")), socket.MSG_EOR)
    raise Failed("the picker wasn't asked for")


__all__ = [n for n in dir() if not n.startswith('_') and n not in ('OUT', 'TIME_SCALE')]
