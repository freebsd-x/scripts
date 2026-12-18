#!/usr/bin/env python3
"""Headless end-to-end checks for the FreeBSD-X desktop.

Drives a real `out/freebsdx --headless` compositor (plus the real shell and
apps where a scenario needs them) and checks what a user would see: files
open in the right app, the Screen Time card works, the trust gates hold, every
app starts cleanly, and nothing lays out off-screen.

    python3 scripts/headless-e2e.py              # every scenario
    python3 scripts/headless-e2e.py --list       # scenario names
    python3 scripts/headless-e2e.py file-open gates
    python3 scripts/headless-e2e.py --shots /tmp/shots   # + a capture of every app

Each scenario gets a fresh compositor and a throwaway $HOME, so nothing touches
your real configuration. It refuses to run while a desktop session is up: the
compositor must never be started without --headless on a live seat.
Exit status: 0 if every scenario passed.

Standard library only. Uses netpbm (pnmtopng, pnmcut, pnmscale, pnmcat) for
--shots only.
"""

import datetime
import argparse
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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, os.environ.get("FBX_OUT", "out"))   # (another build: FBX_OUT=out-opt)
# Its own XBus socket (the compositor and everything it starts take $XBUS_SOCKET), so
# it runs beside a live desktop without touching it.
SOCK = os.environ.get("FBX_E2E_SOCK") or f"/tmp/fbx-e2e-{os.getpid()}.sock"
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


def wait_for(pred, timeout, what):
    deadline = time.time() + timeout * TIME_SCALE
    while time.time() < deadline:
        v = pred()
        if v:
            return v
        time.sleep(0.2)
    raise Failed(f"timed out waiting for {what}")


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
    compositor's accept backlog). Motion is relative; it clamps at the edges."""

    def __init__(self):
        self.s = connect()

    def _inject(self, typ, a, b):
        payload = struct.pack(INPUT_FMT, typ, a, b, 0, 0)
        self.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, payload))
        time.sleep(0.1)

    def click(self, x, y):
        self._inject(INPUT_MOUSE_MOVE, -10000, -10000)
        self._inject(INPUT_MOUSE_MOVE, x, y)
        time.sleep(0.2)
        self._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
        self._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
        time.sleep(0.3)

    def to(self, x, y):
        self._inject(INPUT_MOUSE_MOVE, -10000, -10000)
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
    """Is something already serving this run's socket? (A live desktop is on its own.)"""
    if os.path.exists(SOCK):
        return "a compositor socket exists at " + SOCK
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

    def __init__(self, workdir, name, strict=False, config=None, browser_engine="/nonexistent", with_shell=False):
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
        self.strict = strict
        self.procs = []

    def env(self, **extra):
        # FBX_NO_AUDIO: nothing here should play through the real sound card.
        e = dict(os.environ, HOME=self.home, FBX_NO_AUDIO="1", XDG_RUNTIME_DIR=self.runtime,
                 # No test talks to the real computer's root service (it can restart it).
                 XSESSIOND_SOCK=os.path.join(self.runtime, "no-xsessiond"),
                 # Starting Chromium costs seconds in every scenario that opens each
                 # app; they get the Browser's own window instead.
                 FBX_BROWSER_ENGINE=self.browser_engine,
                 FBX_BROWSER_ARGS="--disable-background-networking")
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
                   **({"FBX_UI_DUMP": "1"} if self.with_shell else {}))
        try:
            wait_for(lambda: os.path.exists(SOCK), 15, "the compositor socket")
        except BaseException:
            self.__exit__()   # a failed start must not leave a compositor behind
            raise
        time.sleep(1.0)
        return self

    def shell(self):
        self.start("xshell", [os.path.join(OUT, "xshell")])
        wait_for(lambda: "Shell Surface CREATED (ID: 999)" in self.read_log("compositor"), 20, "the shell surface")
        time.sleep(2.0)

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
        if mine in env.stdout.split() or ("Cannot allocate memory" in env.stderr and started_by_us(pid)):
            out.append(pid)
    return out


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
    subprocess.run([os.path.join(OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * TIME_SCALE)
    if not os.path.exists(ppm):
        return 0
    parts = open(ppm, "rb").read().split(b"\n", 3)
    pix, near = parts[3], 0
    for i in range(0, len(pix) - 2, 3 * 4):
        if abs(pix[i] - rgb[0]) < 12 and abs(pix[i + 1] - rgb[1]) < 12 and abs(pix[i + 2] - rgb[2]) < 12:
            near += 1
    return near


def s_file_open(work):
    """Opening a file launches its app and shows it; a second file gets a window of its own."""
    a, b = os.path.join(work, "first.png"), os.path.join(work, "second.png")
    # (128 square: the viewer shows a small picture at its size, #25, not stretched)
    write_png(a, 128, 128, (220, 40, 40))
    write_png(b, 128, 128, (40, 200, 40))
    viewer = os.path.join(OUT, "imageviewer")
    with Session(work, "file-open") as s:
        s.shell()
        launch_with_file("com.freebsdx.imageviewer", a)
        wait_for(lambda: "Image Viewer — first.png" in s.read_log("compositor"), 15, "the viewer to open first.png")
        # (Waited for, not read once: a busy machine can miss it in the
        # process list for a moment. A second viewer that stays still fails.)
        seen = []
        try:
            wait_for(lambda: seen.append(procs_running(viewer)) or seen[-1] == 1, 5, "one Image Viewer")
        except Failed:
            check(False, f"expected one Image Viewer, counted {seen[-5:]}")
        wait_for(lambda: on_screen(s, (220, 40, 40), "first") > 5000, 10, "first.png's pixels on screen")
        # A running, sandboxed viewer can't open a path it's told: its own window.
        launch_with_file("com.freebsdx.imageviewer", b)
        wait_for(lambda: "Image Viewer — second.png" in s.read_log("compositor"), 15, "second.png to open")
        wait_for(lambda: on_screen(s, (40, 200, 40), "second") > 5000, 10, "second.png's pixels on screen")


def s_times_up(work):
    """An app at its daily limit gets the Time's-up card; Close app ends it."""
    a = os.path.join(work, "limit.png")
    write_png(a, 32, 32, (40, 40, 220))
    day = time.strftime("%Y-%m-%d")
    config = (f"applimit.limits=com.freebsdx.imageviewer=1\n"
              f"applimit.usage={day}|com.freebsdx.imageviewer=50\n")
    viewer = os.path.join(OUT, "imageviewer")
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
        s.start("terminal", [os.path.join(OUT, "terminal")])
        wait_for(lambda: "Created session" in s.read_log("compositor"), 10, "the Terminal app's session")


def s_sleep(work):
    """Sleep from Settings' Sleep button: it locks, a locked frame is shown,
    and only then is the suspend asked for, once (a headless run only says it
    would be). Untrusted clients can't ask at all (see gates); Settings can.
    The button is reached the way a keyboard user does, Tab by Tab, with the
    screen reader saying where focus is."""
    asked = "[Sleep] suspend (headless: not done)"
    spoken_log = os.path.join(work, "sleep.spoken")
    sess = Session(work, "sleep", config="a11y.screen_reader=1\n")
    sess.start("compositor", [os.path.join(OUT, "freebsdx"), "--headless"], FBX_READER_LOG=spoken_log)
    try:
        wait_for(lambda: os.path.exists(SOCK), 15, "the compositor socket")
        time.sleep(1.0)
        settings = sess.start("settings", [os.path.join(OUT, "settings_app"), "--open", "power"], FBX_UI_DUMP="1")
        spoken = lambda: open(spoken_log).read().splitlines() if os.path.exists(spoken_log) else []
        wait_for(lambda: "Settings, window" in spoken(), 15, "the window announcement")
        time.sleep(0.5 * TIME_SCALE)
        c = connect()
        def press(code):
            for state in (1, 0):
                c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, 0, 0)))
                time.sleep(0.03)
        for _ in range(150):
            press(15)                       # Tab
            time.sleep(0.12 * TIME_SCALE)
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
        locked = log.find("[LockService] Screen locked.")
        check(0 <= locked < log.find(asked), "it didn't lock before it suspended")
        wait_for(lambda: "[LockService] Lock screen registered." in sess.read_log("compositor"), 10, "the lock screen")
        time.sleep(1.0)
        check(sess.read_log("compositor").count(asked) == 1, "it asked to suspend more than once")
    finally:
        sess.__exit__(None, None, None)


def s_scroll_keys(work):
    """A long page scrolls from the keyboard: End to its bottom, Home to its
    top, Page Down by a window's height (less a little kept in sight)."""
    with Session(work, "scroll-keys") as s:
        st = AppDriver(s, "settings_app", "--open", "keyboard")
        time.sleep(1 * TIME_SCALE)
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
        time.sleep(1 * TIME_SCALE)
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
        time.sleep(1 * TIME_SCALE)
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
    release: the compositor repeats it), and stops when let go."""
    with Session(work, "key-repeat") as s:
        ed = AppDriver(s, "texteditor")
        def held_x(rows):
            runs = [t for _, y, t in rows if y > 40 and t and set(t) == {"x"}]
            return len(runs[0]) if runs else 0
        ed.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 45, 1, 0, ord("x"))))
        time.sleep(1.0)                               # 0.5 s before it repeats, then ~30 a second
        ed.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 45, 0, 0, ord("x"))))
        time.sleep(0.5)
        n = held_x(ed.screen())
        check(8 <= n <= 30, f"holding x for a second typed {n} of them")
        time.sleep(0.7)
        check(held_x(ed.screen()) == n, f"it went on after the key was let go: {n} then {held_x(ed.screen())}")
        ed.close()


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
            check(find(yes), f"{button} didn't ask")
            press("Cancel")
            check(not find(yes), "Cancel left the question there")
            check(done(what) == 0, f"{button} went ahead without a yes")
            press(button)
            press(yes)
            wait_for(lambda: done(what) == 1, 5, f"{yes} to be asked for")
        ptr.close()
        st.close()


def s_tasks(work):
    """Task Manager, in its sandbox, shows how busy the computer is and what runs (apps by
    their names), ends one of ours after asking, forces one that doesn't react, and says
    why it can't end the system's."""
    with Session(work, "tasks") as s:
        victim = s.start("victim", ["/bin/sleep", "987"])
        deaf = s.start("deaf", ["/bin/sh", "-c", "trap '' TERM; while :; do sleep 1; done"])
        calc = AppDriver(s, "calculator")
        tm = MouseDriver(s, "taskmanager")

        def shows(what, why, secs=10):
            is_it = what if callable(what) else (lambda t: t == what)
            wait_for(lambda: any(is_it(t) for t in tm.texts()), secs, f"{why} in {tm.texts()[:40]}")

        def only(pid):
            """The list with that one first, chosen."""
            tm.ptr.click(*field)
            tm.key(107)                                # End
            for _ in range(8):
                tm.key(14)                             # Backspace
            tm.type(str(pid))
            shows(str(pid), f"process {pid}")
            tm.press(lambda t: t in ("Running", "Waiting", "Stopped", "Starting"))   # (its number is in the field too)
            shows(lambda t: f"PID {pid}" in t, "what was chosen")

        count = lambda: next((int(t.split()[-2]) for t in tm.texts() if re.fullmatch(r"(\d+ of )?\d+ running", t)), 0)
        wait_for(lambda: count() > 20, 10, "the processes")
        for t in ("Processor", "Memory", "Disk", "Network"):
            shows(t, "the graphs")
        shows(lambda t: t.endswith("/s"), "a speed")
        tm.press("PID")
        shows("PID ▴", "the list by number")
        pids = [int(t) for x, y, t in sorted(tm.screen(), key=lambda v: v[1]) if re.fullmatch(r"\d+", t)]
        check(len(pids) > 3 and pids == sorted(pids), f"not in order: {pids}")

        field = tm.where(lambda t: t.startswith("Filter by name"))
        only(calc.p.pid)
        check("Calculator" in tm.texts(), f"the calculator isn't called that: {tm.texts()}")
        only(victim.pid)
        tm.press("End Process")
        shows(lambda t: t.startswith("End sleep?"), "the question")
        check(victim.poll() is None, "it ended before the answer")
        tm.press("End")
        wait_for(lambda: victim.poll() == -signal.SIGTERM, 5, "it to end")
        shows("sleep has ended.", "what came of it")

        only(deaf.pid)
        tm.press("End Process")
        shows("End", "the question")
        tm.press("End")
        shows("Force", "the offer to force it", 15)
        check(deaf.poll() is None, "it was forced without asking")
        tm.press("Force")
        wait_for(lambda: deaf.poll() == -signal.SIGKILL, 5, "it to be forced")

        pid = subprocess.run(["pgrep", "-x", "-o", "devd"], capture_output=True, text=True).stdout.strip()
        if pid:
            only(pid)
            shows(lambda t: "belongs to the system" in t, "why it can't be ended")
            tm.press("End Process")
            time.sleep(1)
            check(not any(t.startswith("End devd") for t in tm.texts()), "it offers to end the system's")
        tm.close()
        calc.close()


def s_calculator(work):
    """Calculator: percent, whole numbers in all bases, units, and what was worked out is
    still there the next time."""
    with Session(work, "calculator") as s:
        c = MouseDriver(s, "calculator")

        def shows(text, what):
            wait_for(lambda: text in c.texts(), 6, f"{what} ({text!r} in {c.texts()[:40]})")

        c.type("200+10%")
        c.enter()
        shows("200+10% = 220", "the sum in the history")
        c.press("Programmer")
        c.type("255")
        shows("FF", "it in hexadecimal")
        shows("11111111", "it in binary")
        c.press("Units")
        c.type("5")
        shows("Centimetres", "the same in other units")
        time.sleep(2)                                  # (what's kept is written by now)
        c.close()
        c = MouseDriver(s, "calculator")
        shows("The same in", "the mode it was left in")
        c.press("Basic")
        shows("200+10% = 220", "the history")
        c.close()


def s_maps(work):
    """Maps: a place typed as numbers, kept under a name, and there the next time, with the
    map where it was; a distance measured by clicking. (Nothing is searched for: that would
    ask the real service.)"""
    with Session(work, "maps") as s:
        m = MouseDriver(s, "maps")

        def shows(text, what):
            wait_for(lambda: any(text in t for t in m.texts()), 8, f"{what} ({text!r} in {m.texts()[:40]})")

        shows("OpenStreetMap contributors", "whose map it is")
        m.press(lambda t: t.startswith("Search for a place"))
        m.type("37.5665, 126.978")
        m.enter()
        shows("37.56650, 126.97800", "the place")
        m.press("Name")
        m.type("City Hall")
        m.press("Save")
        wait_for(lambda: "City Hall" in m.texts(), 6, "it among the places kept")
        time.sleep(2)
        m.close()
        m = MouseDriver(s, "maps")
        shows("City Hall", "the place kept")
        m.press("Measure")
        shows("0 m", "nothing measured yet")
        m.ptr.click(m.ox + 100, m.oy + 200)
        m.ptr.click(m.ox + 400, m.oy + 260)
        wait_for(lambda: any(re.fullmatch(r"[\d.]+ k?m", t) and t != "0 m" for t in m.texts()), 6, f"the distance in {m.texts()[:40]}")
        m.press("Undo")
        shows("0 m", "the last point taken back")
        m.close()


def s_root_asks(work):
    """Disk Manager's Mount and Erase and Files' snapshots ask the root daemon, and say
    why not when it isn't there (it never is here); Erase asks first; no Restore."""
    with Session(work, "root-asks") as s:
        def driver(app):
            d = AppDriver(s, app)
            ptr = Pointer()
            ptr.to(960, 540)
            time.sleep(0.5)
            d.screen()
            m = re.findall(r"\[ui-dump\] pointer (\d+),(\d+)", s.read_log(app))
            ox, oy = 960 - int(m[-1][0]), 540 - int(m[-1][1])
            def press(what):
                hits = [(x, y) for x, y, t in d.screen() if what(t)]
                check(hits, f"{app}: what to press isn't in view: {d.texts()[:30]}")
                if hits:
                    ptr.click(ox + hits[0][0] + 5, oy + hits[0][1] + 6)
            return d, ptr, press
        gone = lambda d: any("xsessiond" in t for t in d.texts())

        d, ptr, press = driver("diskmanager")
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
        ptr.close()
        d.close()

        f, ptr, press = driver("files")
        press(lambda t: t == "Snapshots")
        time.sleep(1.0)
        if not any("isn't on ZFS" in t for t in f.texts()):
            press(lambda t: t == "+ Snapshot")
            wait_for(lambda: gone(f), 5, "why there's no snapshot")
        check(not any("Restore" in t or "Rollback" in t for t in f.texts()), "Restore is still offered")
        ptr.close()
        f.close()


def s_drop_file(work):
    """A click in Files opens the file; dragged onto Text Editor it opens there at once,
    without the picker, and can be saved."""
    with Session(work, "drop-file") as s:
        note = os.path.join(s.home, "note.txt")
        with open(note, "w") as f:
            f.write("dropped words\n")
        files = MouseDriver(s, "files")
        files.press("note.txt")
        wait_for(lambda: any(t.startswith("Opening with") or "No app can open" in t for t in files.texts()), 5,
                 "a click to open the file")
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


def s_archive(work):
    """Archive: a zip's folders are looked through, one file taken out, a taken name asked
    about, a wrong and the right password, a new archive; Files packs and unpacks."""
    home = os.path.join(work, "archive", "home")
    os.makedirs(os.path.join(home, "trip", "photos"), exist_ok=True)
    for name, text in (("trip/plan.txt", "leave at nine"), ("trip/photos/one.txt", "a picture"), ("trip/photos/two.txt", "another")):
        with open(os.path.join(home, name), "w") as f:
            f.write(text)
    import zipfile
    with zipfile.ZipFile(os.path.join(home, "Trip.zip"), "w") as z:
        for name in ("plan.txt", "photos/one.txt", "photos/two.txt"):
            z.write(os.path.join(home, "trip", name), name)
    locked = os.path.join(home, "locked.zip")
    subprocess.run(["bsdtar", "--format=zip", "--options", "zip:encryption=zipcrypt", "--passphrase", "apple", "-cf", locked, "plan.txt"],
                   cwd=os.path.join(home, "trip"), check=True, stdin=subprocess.DEVNULL)

    def read(*path):
        try:
            return open(os.path.join(home, *path)).read()
        except OSError:
            return None

    def shows(d, part, what, secs=8):
        wait_for(lambda: any(part in t for t in d.texts()), secs, f"{what} ({part!r} in {d.texts()[:40]})")

    with Session(work, "archive") as s:
        s.shell()
        a = MouseDriver(s, "archive", "--open", os.path.join(home, "Trip.zip"))
        shows(a, "photos", "the folder inside")
        check(not any("one.txt" in t for t in a.texts()), "what's in a folder shows beside it")
        a.press("photos")
        shows(a, "two.txt", "what's in the folder")
        a.press("two.txt")
        shows(a, "1 selected", "the choice")
        a.press("Extract Here")
        wait_for(lambda: any(n == "two.txt" for _, _, f in os.walk(home) for n in f if "trip" not in _), 8, "the file taken out")
        check(not any(n == "one.txt" for d, _, f in os.walk(home) if "trip" not in d for n in f), "more than what was picked was taken out")
        a.close()

        before = read("trip", "plan.txt")
        a = MouseDriver(s, "archive", "--open", locked)
        shows(a, "plan.txt", "a locked archive's list")
        a.press("Extract Here")
        shows(a, "It needs a password", "the question")
        a.type("pear")
        a.enter()
        shows(a, "That isn't its password", "the wrong password refused")
        a.type("apple")
        a.enter()
        wait_for(lambda: read("locked", "plan.txt") == "leave at nine" or read("plan.txt") == "leave at nine", 8, "the file taken out with its password")
        a.close()
        check(read("trip", "plan.txt") == before, "a file elsewhere was changed")

        a = AppDriver(s, "archive", "--open", os.path.join(home, "trip", "plan.txt"))
        shows(a, "isn't an archive", "what a text file is")
        a.close()

        f = MouseDriver(s, "files")
        shows(f, "trip", "the home folder")
        x, y = f.where("trip")
        f.ptr.to(x, y)
        time.sleep(0.2)
        for down in (1, 0):
            f.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, 273, down, 0, 0)))
            time.sleep(0.1)
        shows(f, "Compress", "the menu")
        f.press("Compress")
        wait_for(lambda: os.path.exists(os.path.join(home, "trip.zip")), 10, "the new zip")
        shows(f, "trip.zip", "the new zip in the list")
        f.close()
        with zipfile.ZipFile(os.path.join(home, "trip.zip")) as z:
            check(z.testzip() is None and "trip/photos/one.txt" in z.namelist(), f"the new zip holds {z.namelist()}")
        check(not [n for d, ds, fs in os.walk(home) for n in ds + fs if n.startswith(".fbx-")], "something half done was left behind")


def s_weather(work):
    """Weather shows the last report of a place it can't ask about now, hours, days and either
    unit. (From a made-up report on the disk: nothing is asked of the weather service.)"""
    home = os.path.join(work, "weather", "home")
    kept, settings = os.path.join(home, ".freebsdx", "weather"), os.path.join(home, ".config", "freebsd-x", "app-settings")
    for d in (kept, settings):
        os.makedirs(d, exist_ok=True)
    maker = os.path.join(ROOT, "apps", "Weather.xapp", "tests", "make_report.py")
    now = int(time.time())
    for place, hours in (("Testville", 9), ("Faraway", -5)):
        h = 1469598103934665603
        for b in place.encode():
            h = ((h ^ b) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
        report = subprocess.run([sys.executable, "-I", maker, str(now), str(hours), place], capture_output=True, text=True).stdout
        with open(os.path.join(kept, f"{h:016x}"), "w") as f:
            f.write(f"{now} {place}\n{report}")
    with open(os.path.join(settings, "com.freebsdx.weather"), "w") as f:
        f.write("places=Testville|Faraway\n")

    with Session(work, "weather") as s:
        w = MouseDriver(s, "weather")

        def shows(part, what):
            wait_for(lambda: any(part in t for t in w.texts()), 8, f"{what} ({part!r} in {w.texts()[:60]})")

        shows("Testville", "the first place")
        shows("Faraway", "the second place")
        w.press("Testville")
        shows("Feels like", "its weather")
        for part, what in (("Next hours", "the hours"), ("Sunrise", "the sun"), ("Rain", "the rain"), ("Today", "the days")):
            shows(part, what)
        shows("3°", "degrees Celsius")
        w.press("In °C")
        shows("In °F", "the other unit")
        shows("37°", "degrees Fahrenheit")
        w.press("Faraway")
        w.press("Remove")
        wait_for(lambda: "Faraway" not in w.texts(), 5, "the place gone")
        wait_for(lambda: "places=Testville" in open(os.path.join(settings, "com.freebsdx.weather")).read().splitlines(), 5, "that saved")
        w.close()


def s_clock(work):
    """Clock: a timer rings over the desktop with the app closed and is stopped there; an alarm
    is made, kept and missed while the desktop was off; one rings on the lock screen."""
    home = os.path.join(work, "clock", "home")
    os.makedirs(os.path.join(home, ".freebsdx"), exist_ok=True)
    data = os.path.join(home, ".freebsdx", "clock")

    def saved():
        try:
            return open(data).read()
        except OSError:
            return ""

    def shows(d, part, what, secs=8):
        wait_for(lambda: any(part in t for t in d.texts()), secs, f"{what} ({part!r} in {d.texts()[:40]})")

    with Session(work, "clock") as s:
        desk = MouseDriver(s, "xshell")
        c = MouseDriver(s, "clock")
        c.press("Add a city")
        c.type("lond")
        c.press("London, United Kingdom")
        shows(c, "United Kingdom  ·", "London's time")
        c.press("Alarms")
        c.press("New Alarm")
        shows(c, "Once", "the new alarm")
        c.press("Save")
        shows(c, "Once  ·  in ", "the alarm, and how long it is until then")
        c.press("Stopwatch")
        c.press("Start")
        time.sleep(1)
        c.press("Lap")
        shows(c, "Lap 1", "the lap")
        c.press("Timers")
        c.press("Minutes, or 1:30")
        c.type("0:06")
        c.press("What for (if you like)")
        c.type("Tea")
        c.enter()
        shows(c, "Tea", "the timer")
        c.close()
        wait_for(lambda: s.read_log("compositor").count("rings") == 1, 15, "the timer to ring with the app closed")
        shows(desk, "Tea", "what rings, over the desktop")
        shows(desk, "Snooze", "its buttons")
        hits = [(y, x) for x, y, t in desk.screen() if t == "Stop"]
        check(hits, f"no Stop button: {desk.texts()[:40]}")
        desk.ptr.click(desk.ox + hits[0][1] + 5, desk.oy + hits[0][0] + 6)
        wait_for(lambda: not any(t == "Stop" for t in desk.texts()), 5, "it to stop")

        # Another app can't make, read or end one.
        check(call("com.freebsdx.Clock", 1) is None, "the alarms were told to another program")
        desk.close()

    # Kept over a restart; one that was to ring while the desktop was off is said to be missed.
    now = int(time.time())
    lines = saved().splitlines()
    check(len(lines) == 3, f"an alarm and a timer should be saved: {lines}")
    with open(data, "a") as f:
        f.write(f"90 0 1 0 1 1 1 0 {now - 3600} Gone by\n")
    with Session(work, "clock") as s:
        s.shell()
        wait_for(lambda: "alarm 90 was missed" in s.read_log("compositor"), 8, "the missed alarm")
        c = MouseDriver(s, "clock")                            # (as it was left: at the timers)
        c.press("Cities")
        shows(c, "United Kingdom  ·", "the city after a restart")
        c.close()

    # On the lock screen.
    with open(data, "w") as f:
        f.write(f"clock 1\n7 0 1 0 1 1 1 0 {int(time.time()) + 22} Wake up\n")
    os.environ["FBX_UI_DUMP"] = "1"                        # (the desktop starts the lock screen)
    try:
        with Session(work, "clock", strict=True, config="screenlock.enabled=1\nscreenlock.timeout=6\n") as s:
            log = lambda: s.read_log("compositor")
            wait_for(lambda: "Lock screen registered" in log(), 20, "the lock screen")
            wait_for(lambda: "alarm 7 rings" in log(), 25, "the alarm, locked")
            time.sleep(1.5 * TIME_SCALE)

            def locked_texts():
                n = log().count("[ui-dump] end")
                kill_session(re.escape(os.path.basename(OUT)) + "/lockscreen|^lockscreen", signal.SIGUSR1)
                wait_for(lambda: log().count("[ui-dump] end") > n, 5, "what the lock screen shows")
                block = log().rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
                return {m.group(3): (int(m.group(1)), int(m.group(2))) for m in re.finditer(r"\[ui-dump\] (-?\d+),(-?\d+) (.*)", block)}

            t = locked_texts()
            check("Wake up" in t and "Stop" in t, f"the lock screen doesn't say what rings: {list(t)[:20]}")
            p = Pointer()
            p.click(t["Stop"][0] + 5, t["Stop"][1] + 6)
            wait_for(lambda: "Stop" not in locked_texts(), 5, "it to stop")
            check("Screen unlocked" not in log(), "stopping the alarm unlocked the screen")
            p.close()
    finally:
        del os.environ["FBX_UI_DUMP"]


def s_files_manage(work):
    """Files: new folder, rename, pick several, copy, cut, paste, a taken name, the Trash
    and back, a copy stopped halfway, a folder of thousands, names and paths of any
    length. Only in the session's own home."""
    with Session(work, "files-manage") as s:
        s.shell()
        def put(path, text):
            path = os.path.join(s.home, path)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
        def has(*path): return os.path.exists(os.path.join(s.home, *path))
        def got(*path): return open(os.path.join(s.home, *path)).read()
        for n in ("a.txt", "b.txt", "c.txt"):
            put(n, n)
        put("inbox/a.txt", "the old a")
        long_name = "아주 긴 이름 " * 8 + ".txt"
        put(long_name, "long")
        deep = "/".join(f"folder {i} in a folder in a folder" for i in range(7))
        put(f"deep/{deep}/far.txt", "far away words")
        for i in range(4000):
            put(f"many/file {i:04}", "")
        with open(os.path.join(s.home, "big"), "wb") as f:
            for _ in range(600):
                f.write(os.urandom(1 << 20))

        f = MouseDriver(s, "files")
        def shows(what, why=None):
            wait_for(lambda: any(what in t for t in f.texts()), 8, why or f"Files to show {what!r}: {f.texts()[:40]}")
        def click(what, mods=0, button=BTN_LEFT):
            x, y = f.where(what)
            f.ptr.to(x, y)
            time.sleep(0.2)
            for down in (1, 0):
                f.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT,
                                      struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, button, down, mods, 0)))
                time.sleep(0.1)
            time.sleep(0.4 * TIME_SCALE)
        CTRL, SHIFT, RIGHT = 2, 1, 273
        shows("a.txt")
        check(sum(t.startswith("아주 긴") and t.endswith(".txt") for t in f.texts()) == 1, f"the long name: {f.texts()}")

        f.press("New Folder")                             # what's typed takes the place of the name
        f.type("work")
        f.enter()
        wait_for(lambda: has("work"), 5, "the new folder")
        shows("work")
        click("c.txt", button=RIGHT)
        f.press("Rename…")
        f.type("notes")
        f.enter()
        wait_for(lambda: has("notes") and not has("c.txt"), 5, "the new name")

        click("a.txt", CTRL)                              # two of them, copied
        click("b.txt", SHIFT)
        shows("2 selected")
        f.key(46, "c", ctrl=True)
        shows("2 items copied. Paste")
        f.press("inbox")
        shows("1 item")
        f.key(47, "v", ctrl=True)
        shows("That name is taken")
        f.press("Keep Both")
        shows("2 items copied.")
        check(got("inbox/a.txt") == "the old a" and got("inbox/a (2).txt") == "a.txt" and got("inbox/b.txt") == "b.txt",
              f"pasted: {os.listdir(os.path.join(s.home, 'inbox'))}")

        click("a (2).txt", button=RIGHT)                  # cut, pasted over one that's there
        f.press("Cut")
        f.press("Home")
        shows("notes")
        f.press("Paste")
        shows("1 item moved.")
        check(has("a (2).txt") and not has("inbox/a (2).txt"), "it wasn't moved")
        click("a.txt", button=RIGHT)
        f.press("Copy")
        f.press("inbox")
        shows("b.txt")
        f.press("Paste")
        shows("That name is taken")
        f.press("Replace")
        shows("1 item copied.")
        check(got("inbox/a.txt") == "a.txt", "it wasn't replaced")

        f.press("Trash")                                  # the old one's there, and comes back
        shows("from ~/inbox")
        f.press("a.txt")
        shows("Put it back to open it")
        click("a.txt", CTRL)
        f.press("Put Back")
        shows("That name is taken")
        f.press("Keep Both")
        wait_for(lambda: has("inbox/a (2).txt"), 5, "it back in its folder")
        check(got("inbox/a (2).txt") == "the old a", "something else came back")
        shows("(nothing in the Trash)")

        f.press("Home")
        shows("notes")
        f.press("notes")                                  # (a click makes it the one the keys are on)
        f.key(111)                                        # Delete
        wait_for(lambda: not has("notes"), 5, "notes in the Trash")
        f.press("Trash")
        shows("notes")
        f.press("Empty Trash")
        shows("This can't be undone")
        f.press("Cancel")
        check(has(".local/share/Trash/files/notes"), "emptied without a yes")
        f.press("Empty Trash")
        shows("This can't be undone")
        x, y = [(x, y) for x, y, t in f.screen() if t == "Empty Trash"][-1]
        f.ptr.click(f.ox + x + 5, f.oy + y + 6)
        shows("(nothing in the Trash)")
        check(not os.listdir(os.path.join(s.home, ".local/share/Trash/files")), "the Trash isn't empty")
        check(has("a.txt") and has("inbox/a.txt"), "more than the Trash was deleted")

        f.press("Home")                                   # a big copy, stopped
        shows("big")
        click("big", button=RIGHT)
        f.press("Copy")
        f.press("work")
        shows("(empty)")
        f.press("Paste")
        try:
            wait_for(lambda: "Cancel" in f.texts() and any(" of " in t for t in f.texts()), 4, "how far the copy is")
        except Failed:
            check(has("work/big"), "neither a copy under way nor one done")   # (a quick disk)
        else:
            f.press("Cancel")
            shows("Stopped.")
            check(os.listdir(os.path.join(s.home, "work")) == [], f"left over: {os.listdir(os.path.join(s.home, 'work'))}")

        f.press("Home")
        shows("many")
        f.press("many")
        shows("4000 items")
        t0 = time.time()
        f.key(107)                                        # End
        shows("file 3999")
        check(time.time() - t0 < 5 * TIME_SCALE, "a long folder is slow")

        f.press("Home")
        shows("deep")
        for part in ["deep"] + deep.split("/"):
            before = f.texts()
            f.press(lambda t: t == part)
            wait_for(lambda: f.texts() != before, 5, f"the folder {part}")
        shows("far.txt")
        f.press("far.txt")
        shows("Opening with")                             # (the shell gets the whole path)
        wait_for(lambda: "far.txt" in s.read_log("xshell"), 10, "the shell to open it")
        f.close()


def s_files_view(work):
    """Files: the headings sort, the filter narrows, hidden files when asked for; all of
    it remembered; what's dragged onto a place at the side moves there, and every step
    can be undone. Only in the session's own home."""
    with Session(work, "files-view") as s:
        s.shell()
        day = 86400
        def put(name, size, age):
            path = os.path.join(s.home, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(b"x" * size)
            os.utime(path, (time.time() - age * day,) * 2)
        def has(*path): return os.path.exists(os.path.join(s.home, *path))
        trash = ".local/share/Trash/files"
        put("photo 10.jpg", 3000, 1)
        put("photo 2.jpg", 900000, 9)
        put("report.txt", 20, 5)
        put(".secret", 5, 2)
        put("Documents/old.txt", 5, 2)
        FILES = ("photo 10.jpg", "photo 2.jpg", "report.txt", ".secret")

        def order(f):
            """The files as they're listed, from the top."""
            return [t for _, t in sorted((y, t) for x, y, t in f.screen() if t in FILES)]
        def listed(f, want, why):
            wait_for(lambda: order(f) == want, 6, f"{why}: {order(f)}")
        def shows(f, what):
            wait_for(lambda: any(what in t for t in f.texts()), 8, f"Files to show {what!r}: {f.texts()[:40]}")
        def ctrl(f, code):
            f.key(code, ctrl=True)
            time.sleep(0.4 * TIME_SCALE)
        def drag(f, what, to):
            """Onto a place at the side."""
            x, y = f.where(what)
            tx, ty = f.where(lambda t: t == to)
            tx = min(p[0] for p in f.screen() if p[2] == to) + f.ox + 5     # (a folder of the list may be called so too)
            ty = [p[1] for p in f.screen() if p[2] == to and p[0] + f.ox + 5 == tx][0] + f.oy + 6
            f.ptr.drag(x, y, (tx - x) // 20 * 20, (ty - y) // 20 * 20, steps=20)

        f = MouseDriver(s, "files")
        listed(f, ["photo 2.jpg", "photo 10.jpg", "report.txt"], "by name")
        shows(f, "900 KB")
        f.press("Size")
        listed(f, ["photo 2.jpg", "photo 10.jpg", "report.txt"], "the largest first")
        f.press(lambda t: t.startswith("Size"))
        listed(f, ["report.txt", "photo 10.jpg", "photo 2.jpg"], "the smallest first")
        f.press("Modified")
        listed(f, ["photo 10.jpg", "report.txt", "photo 2.jpg"], "the latest first")

        f.type("jpg")                                     # (nothing has been clicked to type in)
        listed(f, ["photo 10.jpg", "photo 2.jpg"], "filtered")
        # (4, or 5 with the Desktop folder the desktop's icons make, #39)
        wait_for(lambda: any(re.fullmatch(r"2 of [45] items", t.strip()) for t in f.texts()), 8, f"2 of 4 items: {f.texts()[:40]}")
        f.key(1)                                          # Esc
        listed(f, ["photo 10.jpg", "report.txt", "photo 2.jpg"], "all of them again")
        ctrl(f, 35)                                       # Ctrl+H
        listed(f, ["photo 10.jpg", ".secret", "report.txt", "photo 2.jpg"], "hidden ones too")
        time.sleep(1.0 * TIME_SCALE)
        f.close()
        f = MouseDriver(s, "files")
        listed(f, ["photo 10.jpg", ".secret", "report.txt", "photo 2.jpg"], "as it was left")

        drag(f, "report.txt", "Documents")
        wait_for(lambda: has("Documents/report.txt") and not has("report.txt"), 8, "the file dropped on Documents to be there")
        shows(f, "1 item moved.")
        ctrl(f, 44)                                       # Ctrl+Z
        wait_for(lambda: has("report.txt") and not has("Documents/report.txt"), 8, "it back")
        shows(f, "Undone: 1 item moved back.")
        drag(f, "report.txt", "Trash")
        wait_for(lambda: has(trash, "report.txt"), 8, "the file dropped on the Trash")
        shows(f, "1 item moved to the Trash.")
        f.press("Undo")
        wait_for(lambda: has("report.txt") and not has(trash, "report.txt"), 8, "it back from the Trash")

        x, y = f.where("report.txt")                      # renamed, and its old name taken meanwhile
        f.ptr.to(x, y)
        for down in (1, 0):                               # (Ctrl+click picks it; a click would open it)
            f.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT,
                                  struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, BTN_LEFT, down, 2, 0)))
            time.sleep(0.1)
        time.sleep(0.4 * TIME_SCALE)
        f.key(60)                                         # F2
        f.type("words.txt")
        f.enter()
        wait_for(lambda: has("words.txt"), 5, "the new name")
        shows(f, "Renamed.")
        put("report.txt", 3, 0)
        ctrl(f, 44)
        shows(f, "Something else has that name now.")
        check(has("words.txt") and os.path.getsize(os.path.join(s.home, "report.txt")) == 3, "the one in the way was touched")
        f.press("OK")
        os.remove(os.path.join(s.home, "report.txt"))
        ctrl(f, 44)
        wait_for(lambda: has("report.txt") and not has("words.txt"), 5, "its old name")
        ctrl(f, 44)
        shows(f, "nothing to undo")
        f.close()


def s_camera(work):
    """Camera with a stand-in: the preview moves, also while recording; a photo is saved
    and shown small; switched off in Privacy, all of it ends."""
    os.environ["FBX_TEST_CAMERA"] = "1"
    try:
        granted = os.path.join(work, "camera", "home", ".freebsdx", "app-permissions")   # (asking is s_consent's)
        os.makedirs(os.path.dirname(granted), exist_ok=True)
        with open(granted, "w") as f:
            f.write("com.freebsdx.camera - 1 - - - -\n")
        with Session(work, "camera") as s:
            cam = MouseDriver(s, "camera")
            def shot(name):
                ppm = os.path.join(s.logs, name + ".ppm")
                subprocess.run([os.path.join(OUT, "freebsdx-headless-capture"), ppm], env=s.env(), check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
                return open(ppm, "rb").read()
            def moves(what):
                a = shot(what + "-1")
                time.sleep(1.2)
                b = shot(what + "-2")
                check(len(a) == len(b) and sum(x != y for x, y in zip(a[::97], b[::97])) > 50, f"{what}: the picture stands still")
            wait_for(lambda: not any("No " in t for t in cam.texts()), 10, "a camera")
            time.sleep(2.0)
            moves("preview")
            cam.press("Capture")
            photos = lambda: [f for f in os.listdir(os.path.join(s.home, "Pictures"))] if os.path.isdir(os.path.join(s.home, "Pictures")) else []
            wait_for(lambda: any(t.endswith(".jpg") for t in cam.texts()), 25, "the photo")
            check(len(photos()) == 1, f"photos: {photos()}")
            time.sleep(1.5)
            moves("after-photo")
            cam.press("Record")
            wait_for(lambda: "Stop" in cam.texts(), 10, "recording")
            time.sleep(2.0)
            moves("recording")
            cam.press("Stop")
            wait_for(lambda: any(t.endswith(".mp4") for t in cam.texts()), 15, "the recording")
            videos = os.listdir(os.path.join(s.home, "Videos"))
            check(len(videos) == 1, f"recordings: {videos}")
            secs = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                   os.path.join(s.home, "Videos", videos[0])], capture_output=True, text=True).stdout.strip()
            check(secs and float(secs) > 1.5, f"the recording is {secs or 'unreadable'}")
            running = lambda: subprocess.run(["pgrep", "-f", "testsrc=size=640x480"], capture_output=True, text=True).stdout.split()
            wait_for(lambda: running(), 5, "the preview again")
            c = connect()
            c.send(render_msg(999, SHELL_SURFACE_CREATED))   # (the switch is the shell's)
            time.sleep(0.5)
            c.send(xbus_msg("com.freebsdx.Privacy", 0x02, struct.pack("<I", 1) + b"\0" * 252))
            wait_for(lambda: "The camera stopped" in cam.texts(), 5, "Privacy to end it")
            check(not running(), "ffmpeg still has the camera")
            c.close()
            cam.close()
    finally:
        del os.environ["FBX_TEST_CAMERA"]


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
        wait_for(lambda: regions() and "@" in regions()[-1], 10, "the list of Hanja")
        time.sleep(1.0)
        # (The taskbar's band, 1892x56@14,1012, is always there.)
        check(len([r for r in regions()[-1].split() if not r.endswith("@14,1012")]) == 1, f"more than the list is open: {regions()[-1]}")
        ed.key(2)                                      # 1
        wait_for(lambda: any(re.fullmatch("[\u4e00-\u9fff]{2}", t) for t in ed.texts()), 10, "the Hanja in the text")
        wait_for(lambda: all(r.endswith("@14,1012") for r in regions()[-1].replace("(none)", "").split()), 10, "the list to go away")
        ed.close()


def s_ctrl_space(work):
    """Ctrl+Space switches the text being typed between English and Korean, as the Hangul
    key does: a, then 한 (g k s), then b again, in Text Editor."""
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
        ed.close()


def s_consent(work):
    """An app's first camera request asks the user; the answer is saved and
    replayed, and a decided app isn't asked again."""
    def run_camera(s, click):
        before = s.read_log("compositor").count("Consent: asking")
        p = s.start("camera", [os.path.join(OUT, "camera")])
        if click is None:
            time.sleep(5)
            check(s.read_log("compositor").count("Consent: asking") == before,
                  "a decided app was asked again")
        else:
            wait_for(lambda: s.read_log("compositor").count("Consent: asking") > before, 15, "the consent prompt")
            # The card is the 460x150 layer the shell reports as its input region.
            m = wait_for(lambda: re.findall(r"460x150@(\d+),(\d+)", s.read_log("compositor")), 10, "the consent card")
            x, y = map(int, m[-1])
            ptr = Pointer()
            ptr.click(x + (425 if click == "allow" else 345), y + 89)   # Allow / Don't Allow
            ptr.close()
            wait_for(lambda: "replaying" in s.read_log("compositor").split("Consent: asking")[-1], 10,
                     "the held request to be replayed")
        os.killpg(p.pid, signal.SIGTERM)
        p.wait()

    perms = lambda s: open(os.path.join(s.home, ".freebsdx", "app-permissions")).read()
    with Session(work, "consent-allow", strict=True) as s:
        s.shell()
        run_camera(s, "allow")
        check(re.search(r"^com\.freebsdx\.camera - 1 ", perms(s), re.M), "Allow wasn't saved")
        run_camera(s, None)                      # decided: no second prompt
    with Session(work, "consent-deny", strict=True) as s:
        s.shell()
        run_camera(s, "deny")
        check(re.search(r"^com\.freebsdx\.camera - 0 ", perms(s), re.M), "Don't Allow wasn't saved")


class Keys:
    """Injected key presses on one connection (KeyPress = 2; Shift = 1)."""

    def __init__(self):
        self.s = connect()

    def press(self, code, shift=False):
        for state in (1, 0):
            payload = struct.pack(INPUT_FMT, 2, code, state, 1 if shift else 0, 0)
            self.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, payload))
            time.sleep(0.15 * TIME_SCALE)
        time.sleep(0.5 * TIME_SCALE)

    def close(self):
        self.s.close()


def s_screen_reader(work):
    """With the screen reader on, Tab moves focus through Settings and each
    control is spoken by name; Enter activates it (and Settings may save it)."""
    log = os.path.join(work, "screen-reader.spoken")
    # The speech log goes in the compositor's environment, so start it here
    # rather than with Session.__enter__.
    sess = Session(work, "screen-reader", config="a11y.screen_reader=1\n")
    sess.start("compositor", [os.path.join(OUT, "freebsdx"), "--headless"], FBX_READER_LOG=log)
    try:
        wait_for(lambda: os.path.exists(SOCK), 15, "the compositor socket")
        time.sleep(1.0)
        sess.start("settings", [os.path.join(OUT, "settings_app"), "--open", "appearance"])
        spoken = lambda: open(log).read().splitlines() if os.path.exists(log) else []
        wait_for(lambda: "Settings, window" in spoken(), 15, "the window announcement")
        time.sleep(0.5 * TIME_SCALE)   # the announcement can precede the first full layout
        keys = Keys()
        for _ in range(12):       # Tab → … → Dark Mode (the search and the pages come first)
            keys.press(15)
            time.sleep(0.2 * TIME_SCALE)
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
        theme = os.path.join(sess.home, ".freebsdx-theme")
        check(os.path.exists(theme) and open(theme).read().startswith("0"),
              "Settings couldn't save the theme (a sandbox gate refused it)")
    finally:
        sess.__exit__(None, None, None)


def s_window_chrome(work):
    """Window chrome is drawn in its own colours (the solid shader once read each
    colour 8 bytes late, painting a bright green band across every title bar)."""
    with Session(work, "window-chrome") as s:
        calc = AppDriver(s, "calculator")
        ppm = os.path.join(s.logs, "chrome.ppm")
        subprocess.run([os.path.join(OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * TIME_SCALE)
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
        notes = s.start("notes", [os.path.join(OUT, "notes")])
        time.sleep(3 * TIME_SCALE)
        pictures = lambda: sorted(glob.glob(os.path.join(s.home, "Pictures", "Screenshots", "*.png")), key=os.path.getmtime)
        videos = lambda: glob.glob(os.path.join(s.home, "Videos", "Captures", "*"))

        def send(typ, a=0, b=0):
            bar.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, typ, a, b, 0, 0)))
            time.sleep(0.7 * TIME_SCALE)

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
        subprocess.run([os.path.join(OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * TIME_SCALE)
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
        wait_for(lambda: not pictures(), 8, "Delete to delete it")

        # Esc leaves; nothing is taken.
        send(35)
        shows("Take Picture")
        send(2, 1, 1); send(2, 1, 0)
        check("Take Picture" not in bar.texts() and not pictures(), "Esc didn't leave the bar")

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
        time.sleep(3 * TIME_SCALE)
        for pid in session_pids("imageviewer", exact=True):
            os.kill(int(pid), signal.SIGTERM)
        check(len(pictures()) == 2, "marking up changed the pictures there are")

        # A video: what's on the screen, until Stop in the taskbar.
        send(35)
        bar.press("Video")
        shows("Start Recording")
        bar.press("Start Recording")
        stop = lambda t: t.startswith("●") and t.endswith("Stop")
        wait_for(lambda: any(stop(t) for t in bar.texts()), 10, "the mark of a recording")
        for x in range(8):
            bar.ptr.to(600 + x * 40, 500)
            time.sleep(0.5 * TIME_SCALE)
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
        time.sleep(3 * TIME_SCALE)
        for down in (1, 0):                                   # Super+L
            bar.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 38, down, 8, 0)))
        wait_for(lambda: "Screen locked" in s.read_log("compositor"), 10, "the screen to lock")
        wait_for(lambda: not any(stop(t) or t.startswith("Saving") for t in bar.texts()), 20, "the recording to end when the screen locks")
        check(len(videos()) == 2, f"videos: {videos()}")
        send(35)
        check("Take Picture" not in bar.texts(), "the bar came while the screen is locked")
        check(len(pictures()) == 2, "a picture was taken of the locked screen")
        check(notes.poll() is None, "Notes is gone")
        bar.close()


def s_sticks(work):
    """USB sticks, made up in a folder: a notice names one that's plugged in and nothing is
    opened until it's asked for; Files shows it, opened or not, and ejects it; one in use
    stays; one that can't be read says so; one pulled out is told about, and gone from
    Files. Opened at once if Settings says so, but not while the screen is locked."""
    own = "0 DISK nda0 256060514304 512 hd 0 sc 0\n1 PART nda0p1 253639000064 512 i 1 o 20480 ty freebsd-zfs xs GPT xt 5\n"

    def stick(n, name, size=15518924800):
        return (f"0 DISK da{n} {size} 512 hd 255 sc 63\n1 PART da{n}s1 {size - 1048576} 512 i 1 o 1048576 ty fat32lba xs MBR xt 12\n"
                f"2 LABEL msdosfs/{name.replace(' ', '%20')} {size - 1048576} 512 i 0 o 0\n")

    def folder(which):
        at = os.path.join(work, which)
        for n in range(3):
            os.makedirs(os.path.join(at, f"da{n}s1"), exist_ok=True)
        open(os.path.join(at, "da0s1", "beach.txt"), "w").write("made up\n")
        os.environ["FBX_TEST_STICKS"] = at
        return at

    def plug(at, *there):
        with open(os.path.join(at, "new"), "w") as f:
            f.write(own + "".join(there))
        os.rename(os.path.join(at, "new"), os.path.join(at, "conftxt"))

    def shows(d, what, secs=8):
        wait_for(lambda: any(what in t for t in d.texts()), secs, f"{what!r} in {d.texts()[:40]}")

    def gone(d, what, secs=8):
        wait_for(lambda: not any(what in t for t in d.texts()), secs, f"{what!r} to go")

    old = os.environ.get("FBX_TEST_STICKS")
    try:
        at = folder("sticks-made-up")
        is_open = lambda dev: os.path.exists(os.path.join(at, "open-" + dev))
        old_one = stick(2, "WAS THERE")
        plug(at, old_one)
        with Session(work, "sticks") as s:
            d = MouseDriver(s, "xshell")
            time.sleep(1.5 * TIME_SCALE)
            check(not any("WAS THERE" in t for t in d.texts()), "a notice for a stick that was in before")

            # Another program isn't told what's plugged in, and can't open it.
            call("com.freebsdx.Sticks", 2, struct.pack("20s236x", b"da2s1"))
            check(not is_open("da2s1"), "another program opened a stick")

            plug(at, old_one, stick(0, "HOLIDAY"))
            shows(d, "HOLIDAY is plugged in")
            check(not is_open("da0s1"), "it was opened without being asked for")
            d.press("Open")
            wait_for(lambda: is_open("da0s1") and session_pids("files", exact=True), 15, "the stick opened, and Files")
            time.sleep(2 * TIME_SCALE)

            f = MouseDriver(s, "files", "--open", os.path.join(at, "da0s1"))
            shows(f, "beach.txt")
            shows(f, "HOLIDAY")
            shows(f, "WAS THERE")                              # not opened, there all the same
            shows(f, "free")

            # In use: it stays, and says so.
            open(os.path.join(at, "busy"), "w").close()
            f.press("⏏  Eject")
            shows(f, "still in use")
            check(is_open("da0s1"), "it was ejected while in use")
            os.unlink(os.path.join(at, "busy"))
            f.press("⏏  Eject")
            shows(f, "HOLIDAY can be taken out now")
            check(not is_open("da0s1"), "it's still open after Eject")
            gone(f, "beach.txt")
            plug(at, old_one)
            gone(f, "HOLIDAY is")
            time.sleep(1.5 * TIME_SCALE)
            check(not any("too early" in t for t in d.texts()), "ejected, and it still complains")

            # Opened from the side; pulled out: told, and gone from Files.
            f.press("WAS THERE")
            wait_for(lambda: is_open("da2s1"), 8, "the stick opened from Files' side")
            plug(at)
            shows(d, "WAS THERE was taken out too early")
            gone(f, "WAS THERE")
            shows(f, "It was taken out.")
            os.unlink(os.path.join(at, "open-da2s1"))
            f.close()

            # One nothing here can read.
            open(os.path.join(at, "unreadable-da1s1"), "w").close()
            plug(at, stick(1, "STRANGE"))
            shows(d, "STRANGE is plugged in")
            d.press("Open")
            shows(d, "STRANGE can't be opened")
            check("Nothing on it was changed" in " ".join(d.texts()), "it doesn't say that nothing was changed")
            d.press("Eject")
            shows(d, "STRANGE can be taken out now")

        at = folder("sticks-at-once")
        plug(at)
        with Session(work, "sticks-at-once", config="sticks.open=1\n") as s:
            d = MouseDriver(s, "xshell")
            plug(at, stick(0, "HOLIDAY"))
            shows(d, "HOLIDAY is ready")
            check(is_open("da0s1"), "it wasn't opened")
            for down in (1, 0):                                # Super+L
                d.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 38, down, 8, 0)))
            wait_for(lambda: "Screen locked" in s.read_log("compositor"), 10, "the screen to lock")
            time.sleep(1 * TIME_SCALE)
            plug(at, stick(0, "HOLIDAY"), stick(1, "LATER"))
            time.sleep(3 * TIME_SCALE)
            check(not is_open("da1s1"), "a stick was opened while the screen is locked")
            check(not any("LATER" in t for t in d.texts()), "a notice named it while the screen is locked")
    finally:
        os.environ.pop("FBX_TEST_STICKS", None)
        if old is not None:
            os.environ["FBX_TEST_STICKS"] = old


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
            subprocess.run([os.path.join(OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * TIME_SCALE)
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
        icon = lambda i: 112 + shift + 48 * i
        mark = lambda i: pixel(icon(i), 1055)
        front = lambda i: near(pixel(icon(i) - 7, 1055), BLUE)          # (its mark is wider)
        free = lambda i: not near(mark(i), BLUE) and not near(mark(i), GREY)

        bar = MouseDriver(s, "xshell")
        ptr = bar.ptr
        time.sleep(1.0 * TIME_SCALE)
        shift = widgets_button()
        one = s.start("calculator", [os.path.join(OUT, "calculator")])
        wait_for(lambda: front(0), 15, "the calculator's icon")
        two = s.start("notes", [os.path.join(OUT, "notes")])
        wait_for(lambda: front(1) and not front(0), 15, "the notes' icon")

        # One window: to the front, minimized, back.
        ptr.click(icon(0), 1040)
        wait_for(lambda: front(0), 10, "a click to bring the calculator to the front")
        ptr.click(icon(0), 1040)
        wait_for(lambda: front(1) and near(mark(0), GREY), 10, "another click to minimize it")
        ptr.click(icon(0), 1040)
        wait_for(lambda: front(0), 10, "the calculator back")

        # Two of the same app are under one icon, with a picture of each.
        more = s.start("notes-two", [os.path.join(OUT, "notes")])
        wait_for(lambda: front(1), 15, "the second notes")
        check(free(2), "the second window of an app got an icon of its own")
        ptr.click(icon(1), 1040)
        wait_for(lambda: bar.texts().count("✕") >= 2, 10, "the pictures of both, to close them")
        ptr.click(*bar.where("✕"))
        wait_for(lambda: (two.poll() is None) != (more.poll() is None), 10, "the one whose ✕ was pressed to close")
        ptr.to(960, 400)
        wait_for(lambda: "✕" not in bar.texts(), 10, "the pictures to go with the pointer")
        check(near(mark(1), BLUE) or near(mark(1), GREY), "the icon went with one of two windows")
        ptr.to(icon(1), 1040)
        wait_for(lambda: "✕" in bar.texts(), 10, "the picture of the window pointed at")
        ptr.to(960, 400)
        wait_for(lambda: "✕" not in bar.texts(), 10, "the picture to go")

        # Alt+Tab: the one used before; Esc: none.
        def key(typ, by=0):
            ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, typ, 0, by, 4 if by else 0, 0)))
            time.sleep(0.6 * TIME_SCALE)
        ptr.click(icon(1), 1040)
        wait_for(lambda: front(1) or front(0), 10, "a window in front")
        if not front(1):
            ptr.click(icon(1), 1040)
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
            ptr.to(icon(i), 1040)
            ptr._inject(INPUT_MOUSE_BUTTON, 273, 1)
            ptr._inject(INPUT_MOUSE_BUTTON, 273, 0)
            time.sleep(0.5 * TIME_SCALE)
        menu(0)
        bar.press("Pin to Taskbar")
        menu(0)
        check("Unpin from Taskbar" in bar.texts(), f"not pinned: {bar.texts()[:20]}")
        bar.press("Close Window")
        wait_for(lambda: one.poll() is not None, 10, "Close Window to close it")
        wait_for(lambda: free(0) and near(mark(1), BLUE), 10, "the pinned icon without its mark")

        # Dragged to the other's place.
        ptr.drag(icon(0), 1040, 48, 0, steps=8)
        wait_for(lambda: front(0) and free(1), 10, "the icons to change places")
        ptr.click(icon(1), 1040)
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
            time.sleep(2.5 * TIME_SCALE)                      # (it glides there, slower and slower)
            ed.locate(at)
            check((ed.ox, ed.oy) == want, f"{what}: its content is at {ed.ox}, {ed.oy}, not {want}")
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
        bar.ptr.click(46, 1040)
        wait_for(lambda: len(bar.texts()) > n + 10, 5, "the Apps menu, with a window under its button")
        bar.ptr.click(46, 1040)
        ed.close()
        bar.close()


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

        class Icons(MouseDriver):
            def __init__(self, session):
                self.s, self.name = session, "desktop"
                self.p = session.start("desktop", [os.path.join(OUT, "files"), "--open", "desktop:"], FBX_UI_DUMP="1")
                wait_for(lambda: "Painting frame" in session.read_log("desktop"), 15, "the desktop's icons to paint")
                time.sleep(1.0 * TIME_SCALE)
                self.c = connect()
                self.ptr = Pointer()
                self.ox = self.oy = 0

        d = Icons(s)
        check("Shell Surface CREATED (ID: 997)" in s.read_log("compositor"), "the desktop's surface wasn't made")
        def shows(what, why=None, gone=False):
            wait_for(lambda: any(what in t for t in d.texts()) != gone, 8, why or f"the desktop to {'not ' if gone else ''}show {what!r}: {d.texts()[:40]}")
        def press(x, y, button=BTN_LEFT, mods=0):
            d.ptr.to(x, y)
            time.sleep(0.2)
            for down in (1, 0):
                d.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, button, down, mods, 0)))
                time.sleep(0.1)
            time.sleep(0.4 * TIME_SCALE)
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
        time.sleep(1.0 * TIME_SCALE)
        x1, y1 = d.where("notes.txt")
        check(abs(x1 - 1200) < 120 and abs(y1 - 300) < 120, f"the dragged icon is at {x1},{y1}, not near 1200,300")
        d.key(63)                                       # F5
        time.sleep(1.0 * TIME_SCALE)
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
        wait_for(lambda: any("Open “photo.png” with" in t or "No app can open" in t for t in d.texts()), 8, f"Open with: {d.texts()}")
        d.key(1)

        # Onto a Files window showing Documents: moved there.
        f = MouseDriver(s, "files", "--open", os.path.join(s.home, "Documents"), at=(960, 540))
        time.sleep(1.0 * TIME_SCALE)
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
            subprocess.run([os.path.join(OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * TIME_SCALE)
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
            time.sleep(0.15 * TIME_SCALE)

        def key(code):
            ev(2, code, 1)
            ev(2, code, 0)
            time.sleep(0.3 * TIME_SCALE)

        ed = MouseDriver(s, "texteditor")
        notes = MouseDriver(s, "notes")
        ptr = ed.ptr

        # Pointed at, the maximize button shows the layouts; one clicked is where it goes.
        ptr.click(ed.ox + 200, ed.oy - 14)                 # (to the front)
        time.sleep(0.8 * TIME_SCALE)
        w, _ = ed.size()
        ptr.to(ed.ox + w - 69, ed.oy - 14)
        wait_for(lambda: zone(HALF_LEFT), 6, "the snap layouts under the maximize button")
        ptr.click(*zone(HALF_LEFT))
        time.sleep(2.0 * TIME_SCALE)                       # (it glides there)
        ed.locate((300, 500))
        check((ed.ox, ed.oy) == (0, 28), f"the left half: its content is at {ed.ox}, {ed.oy}")

        # Snap assist: the others, for the right half.
        wait_for(lambda: ASKS in sh.texts(), 6, "snap assist for the rest of the screen")
        offered = [(x, y, l) for x, y, l in controls() if x > 960 and 40 < y < 1000 and l]
        check(offered, f"snap assist offers nothing: {controls()[:40]}")
        ptr.click(offered[0][0], offered[0][1])
        time.sleep(2.0 * TIME_SCALE)
        notes.locate((1500, 500))
        check((notes.ox, notes.oy) == (960, 28), f"the right half: its content is at {notes.ox}, {notes.oy}")
        wait_for(lambda: ASKS not in sh.texts(), 6, "snap assist to go once the screen is full")

        # The taskbar shows the two as one; a click there brings both back.
        ptr.to(960, 500)
        looks = pixel(300, 500)
        ptr.click(960 - 115, 14)                           # the editor's minimize button
        time.sleep(1.5 * TIME_SCALE)
        check(pixel(300, 500) != looks, "the editor wasn't minimized")
        # (Its button on the taskbar: where it is, after the weather's, #40.)
        icon = [(x, y) for x, y, l in controls() if l.startswith(("Text Editor", "Notes")) and y > 1000]
        check(icon, f"no button on the taskbar: {[l for _, _, l in controls()][:40]}")
        ptr.to(*icon[0])
        wait_for(lambda: any(l.startswith("Snapped together:") for _, _, l in controls()), 6, "the snapped group's picture over the taskbar")
        at = [(x, y) for x, y, l in controls() if l.startswith("Snapped together:")][0]
        ptr.click(*at)
        time.sleep(1.5 * TIME_SCALE)
        ptr.to(960, 500)
        wait_for(lambda: pixel(300, 500) == looks, 6, "the editor back beside the notes")

        # The line between them moves for both.
        ptr.drag(960, 500, 200, 0, steps=10)
        time.sleep(2.0 * TIME_SCALE)
        ed.locate((300, 500))
        notes.locate((1700, 500))
        check(notes.ox == 1160, f"the notes' left edge didn't follow: {notes.ox}")
        check(ed.size()[0] == 1160, f"the editor isn't 1160 wide: {ed.size()}")

        # From the keyboard: Super+Z, an arrow, Enter; Esc puts snap assist away.
        ptr.click(300, 500)                                # (the editor in use)
        time.sleep(0.5 * TIME_SCALE)
        ev(50)                                             # Super+Z (SnapLayoutsToggle)
        wait_for(lambda: zone(HALF_LEFT), 6, "the snap layouts from Super+Z")
        key(106)                                           # Right: the right half
        key(28)                                            # Enter
        time.sleep(2.0 * TIME_SCALE)
        ed.locate((1700, 500))
        check((ed.ox, ed.oy) == (960, 28), f"Super+Z, Right, Enter: its content is at {ed.ox}, {ed.oy}")
        wait_for(lambda: ASKS in sh.texts(), 6, "snap assist for the left half")
        key(1)                                             # Esc
        wait_for(lambda: ASKS not in sh.texts(), 6, "Esc to put snap assist away")
        check(zone(HALF_RIGHT) is None, "the layouts stayed up")

        # Settings > Multitasking: the panel switched off.
        st = MouseDriver(s, "settings_app")
        hits = [(x, y) for x, y, t in st.screen() if t == "Multitasking" and x < 270]
        check(hits, f"Multitasking isn't at the left: {st.texts()[:40]}")
        st.ptr.click(st.ox + hits[0][0] + 20, st.oy + hits[0][1] + 8)
        time.sleep(1.0 * TIME_SCALE)
        st.screen()
        block = s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1]
        sw = [(int(x) + int(w) // 2, int(y) + int(h) // 2) for x, y, w, h, rest in
              re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block) if rest.split("|")[-1] == "Snap layouts"]
        check(sw, "no Snap layouts switch")
        st.ptr.click(st.ox + sw[0][0], st.oy + sw[0][1])
        time.sleep(1.0 * TIME_SCALE)
        st.close()
        ptr.click(1500, 500)                               # (the editor in front)
        time.sleep(0.8 * TIME_SCALE)
        ptr.to(1920 - 69, 14)
        time.sleep(1.5 * TIME_SCALE)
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
            subprocess.run([os.path.join(OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * TIME_SCALE)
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
        time.sleep(1.0 * TIME_SCALE)
        check(one.p.poll() is None, "a click on one window closed the one behind it")
        check(two.p.poll() is None, "a click in a window closed it")
        ptr.to(two.ox + 1200 - 23, top - 60 + 14)
        is_at(two.ox + 1200 - 41, top - 60 + 22, RED, "the second window still in front")

        ptr.click(two.ox + 1200 - 115, top - 60 + 14)
        ptr.to(close, top + 14)
        is_at(close - 18, top + 22, RED, "the first window's button, the second minimized")
        check(two.p.poll() is None, "minimizing a window closed it")
        ptr.click(big, top + 14)
        time.sleep(1.0 * TIME_SCALE)
        ptr.click(1919, 0)
        wait_for(lambda: one.p.poll() is not None, 10, "the close button to close the window")
        two.close()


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
        time.sleep(2.0 * TIME_SCALE)
        ed.locate((600, 600))
        check(abs(ed.ox) <= 2, f"the window is at {ed.ox}, not at the left")
        opens("a window under its button")
        check(ed.p.poll() is None, "the app ended")
        ed.close()
        bar.close()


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
                subprocess.run([os.path.join(OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * TIME_SCALE)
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
            time.sleep(1.0 * TIME_SCALE)
            check(not any("echo two" in x for x in t.texts()), "a click on the first tab didn't show it")
            t.type("echo one")
            check(any("echo one" in x for x in t.texts()), "typing didn't reach the first tab's shell")

            # The empty part moves the window; a tab doesn't.
            was = (t.ox, t.oy)
            ptr.drag(t.ox + 700, t.oy + 20, 60, 40, steps=4)
            time.sleep(1.0 * TIME_SCALE)
            t.locate((960, 540))
            check((t.ox, t.oy) == (was[0] + 60, was[1] + 40), f"dragged by its bar: at {t.ox},{t.oy}, was at {was}")
            ptr.drag(t.ox + 60, t.oy + 20, 60, 40, steps=4)
            time.sleep(1.0 * TIME_SCALE)
            t.locate((960, 540))
            check((t.ox, t.oy) == (was[0] + 60, was[1] + 40), "dragging a tab moved the window")

            for _ in range(2): ptr.click(t.ox + 700, t.oy + 20)   # (too slow for a double click)
            time.sleep(1.0 * TIME_SCALE)
            t.locate((960, 540))
            check((t.ox, t.oy) == (was[0] + 60, was[1] + 40), "two separate clicks on its bar maximized it")
            time.sleep(0.5)
            ptr.to(t.ox + 700, t.oy + 20)
            for state in (1, 0, 1, 0): ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, state)
            time.sleep(1.5 * TIME_SCALE)
            t.locate((960, 540))
            check((t.ox, t.oy) == (0, 0), f"a double click on its bar: at {t.ox},{t.oy}, not filling the screen")
            ptr.to(1919, 0)
            is_at(1920 - 41, 34, RED, "the close button under the screen's corner")

            os.kill(t.p.pid, signal.SIGSTOP)   # it hangs
            ptr.click(1920 - 69, 20)
            ptr.to(close + 60, was[1] + 60)
            is_at(close + 60 - 18, was[1] + 40 + 34, RED, "a hanging app's window back to its size")
            os.kill(t.p.pid, signal.SIGCONT)
            ptr.click(close + 60, was[1] + 60)
            wait_for(lambda: t.p.poll() is not None, 10, "the close button to close the window")
    finally:
        if saved_shell is None: os.environ.pop("SHELL", None)
        else: os.environ["SHELL"] = saved_shell


def s_taskbar(work):
    """A window has its button on the taskbar, with its title, from the time it opens; a
    minimized one comes back, usable, when that's pressed."""
    with Session(work, "taskbar") as s:
        s.start("xshell", [os.path.join(OUT, "xshell")], FBX_UI_DUMP="1")
        wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
        time.sleep(2.0 * TIME_SCALE)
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
        green = (51, 92, 168)      # its = key (blue since #27; the name stays)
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


def s_shell_crash(work):
    """The shell crashes: another starts, with the windows that are open on its taskbar, none
    opened a second time, and the keyboard back with the window. Crashing while the screen is
    locked doesn't unlock it or show anything. One that only crashes is left in the end. And
    the apps still end with the session, whichever shell started them."""
    GREEN = (51, 92, 168)     # Calculator's = key (blue since #27; the name stays)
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
            time.sleep(2.0 * TIME_SCALE)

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
                time.sleep(0.5 * TIME_SCALE)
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
        check(on_screen(s, GREEN, "after") > 1000, "the window is gone")
        check(app.p.poll() is None, "the app ended with the shell")
        check(len(session_pids("notes", exact=True)) == 1, "Session Restore opened Notes again")
        notes = int(session_pids("notes", exact=True)[0])
        check(os.getpgid(second) == os.getpgid(notes), "the new shell isn't with the apps of the one before")
        x, y = wait_for(button, 10, "the window's button on the new taskbar")
        # The keyboard: to the window again. (Let go at once: held 500 ms, a key repeats.)
        ev(2, 8, 1, ord("7"), settle=False), ev(2, 8, 0)
        wait_for(lambda: app.texts().count("7") > 1, 10, "the window to get keys")
        app.ptr.click(app.ox + 1200 - 115, app.oy - 14)
        wait_for(lambda: on_screen(s, GREEN, "minimized") < 100, 10, "the window to be minimized")
        app.ptr.click(x + 5, y + 6)
        wait_for(lambda: on_screen(s, GREEN, "back") > 1000, 10, "the new taskbar to bring it back")
        check(os.path.exists(s.log("xshell") + ".crashed"), "the crashed shell's log isn't kept")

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
    GREEN = (51, 92, 168)     # Calculator's = key (blue since #27; the name stays)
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
            time.sleep(2.0 * TIME_SCALE)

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
                time.sleep(0.5 * TIME_SCALE)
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

        time.sleep(61)                                       # (long enough ago not to count)
        ev(2, 38, 1, mods=8), ev(2, 38, 0)                   # Super+L
        wait_for(lambda: count("Lock screen registered") == 1, 15, "the lock screen")
        freeze()
        wait_for(lambda: count("froze, and was stopped") == 2, 30, "the frozen shell to be stopped while locked")
        for i in range(4):
            check(on_screen(s, GREEN, f"locked-{i}") == 0, "the desktop shows while locked")
        back(3)
        check(on_screen(s, GREEN, "locked") < 100, "the desktop shows with the new shell, though locked")
        check(count("Screen unlocked") == 0, "the freeze unlocked the screen")


def started(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return "Z" not in subprocess.run(["ps", "-o", "state=", "-p", str(pid)], capture_output=True, text=True).stdout


def s_shell_keyboard(work):
    """Super+Space search works from the keyboard over a focused app: typing
    goes into the search (not the app), the arrows and Enter open a result, Esc
    closes it."""
    def procs(name):
        return len(session_pids(name, exact=True))

    def pause(t):
        time.sleep(t * TIME_SCALE)

    def ev(c, t, a=0, b=0, ch=0):
        c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, t, a, b, 0, ch)))
        pause(0.12)

    def key(c, code, ch=""):
        ev(c, 2, code, 1, ord(ch) if ch else 0)
        ev(c, 2, code, 0)
        pause(0.25)

    with Session(work, "shell-keyboard", strict=True) as s:
        s.shell()
        s.start("calculator", [os.path.join(OUT, "calculator")])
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
        check(regions and (regions[-1].endswith("(none)") or regions[-1].split(":", 1)[1].split() == ["1892x56@14,1012"]),
              f"Esc didn't close search ({regions[-1:]})")

        # Super on its own: the launcher, and away again; in place of search if that's open.
        # (Start is 640x680 at the bottom left; only the taskbar's band is left when it's away.)
        LAUNCHER = 48
        START = "640x680@14,338"
        def region():
            return re.findall(r"\[Shell\] Input region:.*", s.read_log("compositor"))[-1]
        def bare():
            r = region().split(":", 1)[1].split()
            return r in (["(none)"], ["1892x56@14,1012"])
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


def s_apps_start(work):
    """The shell and every app start with no denied calls and no crash."""
    problems = []
    with Session(work, "apps-start", strict=True) as s:
        s.shell()
        for name, path in built_apps():
            before = s.read_log("compositor").count("DENIED")
            p = s.start(name, [path])
            time.sleep(4)
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            p.wait()
            app_log = s.read_log(name)
            if "FreeBSD-X crash" in app_log or "Terminating due to uncaught exception" in app_log:
                problems.append(f"{name} crashed")
            if s.read_log("compositor").count("DENIED") > before:
                problems.append(f"{name} was denied a call")
        if "DENIED" in s.read_log("xshell"):
            problems.append("the shell was denied a call")
    check(not problems, "; ".join(problems))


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


def s_fetch(work):
    """Sandboxed Maps gets its tiles through com.freebsdx.Fetch (xfetch's cache,
    offline here) and draws them; other callers and fake providers are refused."""
    FETCH, GET, REGISTER = "com.freebsdx.Fetch", 0x01, 0x10
    tile_url = "https://tile.openstreetmap.org/12/{}/{}.png"
    with Session(work, "fetch", strict=True) as s:
        wait_for(lambda: "[Fetch] xfetch registered" in s.read_log("compositor"), 15, "xfetch to register")

        # Not Maps (this script): refused, with a Denied reply (status 1).
        url = tile_url.format(2074, 1409).encode().ljust(252, b"\0")
        r = call(FETCH, GET, struct.pack("<I", 0) + url, timeout=3 * TIME_SCALE)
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
        capture = os.path.join(OUT, "freebsdx-headless-capture")
        def drawn():
            subprocess.run([capture, ppm], capture_output=True, timeout=15 * TIME_SCALE)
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
            time.sleep(0.3 * TIME_SCALE)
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


def audit_count(text):
    m = re.search(r"\[layout-audit\] (\d+) oversized", text)
    return int(m.group(1)) if m else None


def collapsed_count(text):
    m = re.search(r"\[layout-audit\] (\d+) collapsed", text)
    return int(m.group(1)) if m else 0


def no_margin(text):
    m = re.search(r"\[layout-audit\] (\d+) text\(s\) without margin", text)
    return int(m.group(1)) if m else None


def s_layout_audit(work):
    """No widget lays out absurdly large (the off-screen-content bug), no
    visible content is squeezed into a zero-size box (the 0 px Maps map), and
    no text touches the window's side or its button's edge."""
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

    with Session(work, "layout-audit") as s:
        s.start("xshell", [os.path.join(OUT, "xshell")], FBX_LAYOUT_AUDIT="1")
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
            p = s.start(name, [path], FBX_LAYOUT_AUDIT="1")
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
    check(not problems, " | ".join(problems))


def low_contrast(text):
    m = re.search(r"\[layout-audit\] (\d+) low-contrast", text)
    return int(m.group(1)) if m else 0


THEME_SET = 0x02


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
            targets = [("xshell", os.path.join(OUT, "xshell"))] + built_apps()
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
        time.sleep(1.0 * TIME_SCALE)
        self.c = connect()

    def key(self, code, ch="", shift=False, ctrl=False):
        mods = (1 if shift else 0) | (2 if ctrl else 0)
        for state in (1, 0):
            payload = struct.pack(INPUT_FMT, 2, code, state, mods, ord(ch) if ch else 0)
            self.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, payload))
            time.sleep(0.06 * TIME_SCALE)

    def type(self, text):
        for ch in text:
            self.key(self.KEYCODE.get(ch.lower(), 30 if ch.isalpha() else 57), ch, shift=ch in "+*^")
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
        self.ptr = Pointer()
        # (The shell's is found on its taskbar: the bare desktop is the desktop icons', #39.)
        self.locate(at or ((1200, 1040) if name == "xshell" else (960, 540)))

    def locate(self, at):
        """Where the window is, from where it says a pointer at `at` (over it) is."""
        self.ptr.to(*at)
        time.sleep(0.5 * TIME_SCALE)
        self.screen()
        m = re.findall(r"\[ui-dump\] pointer (\d+),(\d+)", self.s.read_log(self.name))
        self.ox, self.oy = at[0] - int(m[-1][0]), at[1] - int(m[-1][1])

    def reveal(self, what, side=0.6):
        """Turns the wheel until `what` is in the window, away from its edges."""
        _, h = self.size()
        for _ in range(60):
            if any(t.strip() == what and 80 < y < h - 60 for _, y, t in self.screen()):
                return
            w, _ = self.size()
            self.ptr.wheel(self.ox + int(w * side), self.oy + h // 2, WHEEL_NOTCH)
            time.sleep(0.1 * TIME_SCALE)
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

    def press(self, what):
        self.ptr.click(*self.where(what))

    def move_by(self, dx):
        """Drag the window sideways by its title bar."""
        x, y = self.ox + 200, self.oy - 12
        self.ptr.drag(x, y, dx, 0)
        self.locate((960 + dx, 540))

    def close(self):
        self.ptr.close()
        super().close()


def s_editor_tabs(work):
    """Text Editor's tabs: each file keeps its own text, undo and colours; closing a
    changed one asks, and so does closing the window, about each. Korean half typed
    stays in the tab it was typed in. The switches for wrapping and numbers work."""
    with Session(work, "editor-tabs") as s:
        s.shell()
        ed = MouseDriver(s, "texteditor")

        def ctrl(code, **mods):
            ed.key(code, ctrl=True, **mods)
            time.sleep(0.8 * TIME_SCALE)

        def shows(text, what):
            wait_for(lambda: text in ed.texts(), 6, f"{what} ({text!r} in {ed.texts()[:25]})")

        code = os.path.join(s.home, "one.c")
        ed.type("int one;")
        ctrl(31)                                      # Ctrl+S: Save As, the first time
        ed.type("one.c")
        ed.enter()
        wait_for(lambda: os.path.exists(code) and open(code).read() == "int one;", 6, "one.c saved")
        shows("C/C++", "its language")
        ctrl(49)                                      # Ctrl+N: a second tab
        shows("Plain text", "a new tab")
        check("int one;" not in ed.texts(), "the new tab shows the old text")
        ed.type("two")
        shows("* Untitled", "the second tab marked as changed")

        ctrl(15)                                      # Ctrl+Tab: the first again
        shows("int one;", "the first tab")
        ed.type("x")                                  # (its caret is where it was: the end)
        shows("int one;x", "typing in the first tab")
        ctrl(44)                                      # Ctrl+Z
        shows("int one;", "undo in the first tab")
        check("* one.c" not in ed.texts(), "undone back to what's saved, it's still marked as changed")
        ctrl(15)
        shows("two", "the second tab's text after undo in the first")

        ed.key(122)                                   # the Hangul key
        for c, ch in ((34, "g"), (37, "k"), (31, "s")):
            ed.key(c, ch)
        time.sleep(0.5 * TIME_SCALE)
        ctrl(15)                                      # half a word, then away
        check(not any("한" in x for x in ed.texts()), f"the syllable came along: {ed.texts()}")
        ctrl(15)
        shows("two한", "the syllable in its own tab")
        check(open(code).read() == "int one;", "one.c changed on disk")
        ed.key(122)

        ed.press("Word wrap: on")
        shows("Word wrap: off", "the wrap switch")
        ed.press("Line numbers: on")
        shows("Line numbers: off", "the numbers switch")

        ctrl(17)                                      # Ctrl+W, changed: it asks
        shows("Save changes to Untitled?", "the question before closing a tab")
        ed.press("Cancel")
        time.sleep(0.5 * TIME_SCALE)
        shows("two한", "the tab after Cancel")

        red = (ed.ox + 1200 - 23, ed.oy - 14)                # the window's close button
        ed.ptr.click(*red)
        shows("Save changes to Untitled?", "the question before closing the window")
        ed.press("Cancel")
        time.sleep(0.5 * TIME_SCALE)
        shows("two한", "the window after Cancel")
        ctrl(17)
        ed.press("Don't Save")
        shows("int one;", "the tab left after closing the other")
        check("two한" not in ed.texts(), "the closed tab's text is still there")
        ed.close()


def s_printing(work):
    """Print in the four apps that have it: the desktop's window comes up, and only what's
    answered there is printed (stand-ins for CUPS's lp and lpstat take it). Save as PDF goes
    through the file picker; Esc prints nothing; with no print system it says so."""
    tools = os.path.join(work, "print-tools")
    os.makedirs(tools, exist_ok=True)
    args, doc = os.path.join(tools, "args"), os.path.join(tools, "doc")

    def tool(name, body):
        with open(os.path.join(tools, name), "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(os.path.join(tools, name), 0o755)
    tool("lpstat", "case \"$1\" in -r) echo 'scheduler is running';; -d) echo 'system default destination: Desk';;\n"
                   "-p) printf 'printer Desk is idle.  enabled since today\\n\\tDescription: The desk one\\n';; esac")
    tool("lp", f"for f; do :; done; cp \"$f\" {doc}; printf '%s\\n' \"$@\" > {args}.new; mv {args}.new {args}; echo 'request id is Desk-7 (1 file(s))'")
    old_path = os.environ["PATH"]
    os.environ["PATH"] = tools + ":" + old_path
    try:
        with Session(work, "printing") as s:
            d = MouseDriver(s, "xshell")
            memo = os.path.join(s.home, "memo.txt")
            with open(memo, "w") as f:
                f.write("첫째 줄\nsecond line\n" * 80)

            def shows(what):
                wait_for(lambda: any(what in t for t in d.texts()), 8, f"the print window to say {what!r}: {d.texts()[:40]}")
            def gone(what):
                wait_for(lambda: not any(what in t for t in d.texts()), 8, f"{what!r} to go")
            def button(what):
                """(The window's title is "Print" too: the lowest is the button.)"""
                hits = [(y, x) for x, y, t in d.screen() if t == what]
                check(hits, f"no {what} button: {d.texts()[:40]}")
                y, x = max(hits)
                d.ptr.click(d.ox + x + 5, d.oy + y + 6)
            def printed():
                wait_for(lambda: os.path.exists(args), 10, "lp to be run")
                said = open(args).read()
                os.remove(args)
                data = open(doc, "rb").read()
                check(data.startswith(b"%PDF-"), f"not a PDF: {data[:20]}")
                return said, data
            def ctrl_p(app):
                app.key(25, ctrl=True)

            ed = AppDriver(s, "texteditor", "--open", memo)
            ctrl_p(ed)
            shows("memo.txt · from Text Editor")
            shows("The desk one")
            d.press("Both sides")
            d.press("Grey")
            d.press("Only some")
            time.sleep(0.5 * TIME_SCALE)
            button("Print")                                   # with no pages said
            shows("Which pages?")
            d.press("All")
            time.sleep(0.5 * TIME_SCALE)
            button("Print")
            said, data = printed()
            for want in ("-d\nDesk\n", "-t\nmemo.txt\n", "media=A4\n", "sides=two-sided-long-edge\n", "print-color-mode=monochrome\n"):
                check(want in said, f"lp wasn't told {want!r}: {said}")
            check(data.count(b"/Type/Page/") >= 3, "160 lines should be three pages or more")
            gone("from Text Editor")

            ctrl_p(ed)
            shows("from Text Editor")
            d.key(1)                                          # Esc
            gone("from Text Editor")
            time.sleep(1.0 * TIME_SCALE)
            check(not os.path.exists(args), "Esc printed it")

            ctrl_p(ed)
            shows("The desk one")
            d.press("Save as PDF")
            time.sleep(0.5 * TIME_SCALE)
            button("Save…")
            shows("memo.pdf")                                 # the name the picker suggests
            button("Save")
            pdf = os.path.join(s.home, "memo.pdf")
            wait_for(lambda: os.path.exists(pdf) and open(pdf, "rb").read().endswith(b"%%EOF\n"), 8, "memo.pdf saved")
            check(not os.path.exists(args), "saving it printed it")
            ed.close()

            def prints(name, shown, *argv, before=None):
                app = AppDriver(s, name, *argv)
                if before:
                    before(app)
                ctrl_p(app)
                shows(shown)
                shows("The desk one")
                d.press("Desk")                               # (it was Save as PDF the last time)
                time.sleep(0.5 * TIME_SCALE)
                button("Print")
                said, data = printed()
                gone(shown)
                app.close()
                return said, data
            said, data = prints("pdfviewer", "from PDF Viewer", "--open", pdf)
            check(data == open(pdf, "rb").read(), "the PDF printed isn't the file")
            red = os.path.join(s.home, "red.png")
            write_png(red, 64, 48, (0xc0, 0x20, 0x20))
            said, data = prints("imageviewer", "red.png, 1 page", "--open", red)
            check(b"/Subtype/Image" in data, "the picture isn't in its PDF")
            def note(app):
                app.tab(); app.tab()
                wait_for(lambda: "+ New Note" in app.texts(), 6, "Notes")
                x, y = next((x, y) for x, y, t in app.screen() if t == "+ New Note")
                d.ptr.to(960, 540)
                time.sleep(0.5 * TIME_SCALE)
                app.screen()
                px, py = map(int, re.findall(r"\[ui-dump\] pointer (\d+),(\d+)", s.read_log("notes"))[-1])
                d.ptr.click(960 - px + x + 5, 540 - py + y + 6)
                time.sleep(0.5 * TIME_SCALE)
                app.type("shopping")
            prints("notes", "shopping · from Notes", before=note)

            tool("lpstat", "echo 'scheduler is not running'")
            ed = AppDriver(s, "texteditor", "--open", memo)
            ctrl_p(ed)
            shows("isn't running")
            d.press("Cancel")
            gone("isn't running")
            ed.close()
            d.close()
    finally:
        os.environ["PATH"] = old_path


def s_players(work):
    """Music and Video Player read the folder each was given, and nothing else of it: songs by
    album, one after the other, playlists and the place kept over a restart; subtitles, the
    next video, full screen. Taken back in Settings, the folder is gone from a running app."""
    home = os.path.join(work, "players", "home")
    music, videos = os.path.join(home, "Music", "Tides"), os.path.join(home, "Videos")
    for d in (music, videos, os.path.join(home, ".config", "freebsd-x")):
        os.makedirs(d, exist_ok=True)

    def make(args, out):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args, out], check=True, stdin=subprocess.DEVNULL)

    for n, (title, secs) in enumerate((("First Tide", 4), ("Second Tide", 60), ("Third Tide", 60)), 1):
        make(["-f", "lavfi", "-i", f"sine=f={200 * n}:d={secs}", "-metadata", f"title={title}", "-metadata", "artist=The Shore",
              "-metadata", "album=Tides", "-metadata", f"track={n}"], os.path.join(music, f"{4 - n}.flac"))
    for n in (1, 2, 10):
        make(["-f", "lavfi", "-i", "color=c=0x2040A0:s=320x180:r=10:d=200", "-f", "lavfi", "-i", "sine=f=300:d=200", "-c:v", "libx264",
              "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest"], os.path.join(videos, f"Part {n}.mkv"))
    smi = "<SAMI><BODY><SYNC Start=0><P Class=KRCC>\ubc14\ub2e4\uac00 \ubcf4\uc5ec\uc694<SYNC Start=190000><P Class=KRCC>&nbsp;</BODY></SAMI>"
    with open(os.path.join(videos, "Part 1.smi"), "wb") as f:
        f.write(smi.encode("cp949"))
    kept = os.path.join(home, ".config", "freebsd-x", "media-folders")
    with open(kept, "w") as f:
        f.write(f"musicplayer\t{os.path.join(home, 'Music')}\nvideoplayer\t{videos}\n")

    def shows(d, part, what, secs=8):
        wait_for(lambda: any(part in t for t in d.texts()), secs, f"{what} ({part!r} in {d.texts()[:40]})")

    with Session(work, "players") as s:
        s.shell()
        m = MouseDriver(s, "musicplayer")
        shows(m, "3 songs", "the songs of the folder")
        m.press("Albums")
        shows(m, "The Shore", "the album's artist")
        m.press("Tides")
        shows(m, "1.  First Tide", "its songs, by their numbers")
        m.press("1.  First Tide")
        shows(m, "The Shore \u2014 Tides", "the song playing")
        shows(m, "\u25b6  Second Tide", "the next one, by itself", 15)
        m.key(106, ctrl=True)                                     # Ctrl+Right
        shows(m, "\u25b6  Third Tide", "the one after")
        m.press("Queue")
        shows(m, "Clear the Queue", "the queue")
        m.press("Playlists")
        m.press("+ New Playlist")
        time.sleep(0.5 * TIME_SCALE)
        m.type("Mine")
        m.enter()
        shows(m, "Mine", "the playlist")
        wait_for(lambda: "P Mine" in open(os.path.join(home, ".freebsdx-music", "playlists")).read(), 5, "the playlist saved")
        time.sleep(11 * TIME_SCALE)                               # (where it is, is kept every ten seconds)
        m.close()
        left = open(os.path.join(home, ".freebsdx-music", "queue")).readline().split()
        check(left[0] == "2" and int(left[1]) > 5000, f"the place it was at was kept: {left}")
        m = MouseDriver(s, "musicplayer")
        shows(m, "Third Tide", "the song it was at")
        check(not any(t.startswith("0:00 /") for t in m.texts()), f"and how far into it: {m.texts()}")
        check("\u25b6" in m.texts(), "it doesn't start by itself")

        v = MouseDriver(s, "videoplayer")
        shows(v, "Part 10.mkv", "the videos of the folder")
        names = [t for t in v.texts() if t.startswith("Part")]
        check(names == ["Part 1.mkv", "Part 2.mkv", "Part 10.mkv"], f"in their order: {names}")
        v.press("Part 1.mkv")
        shows(v, "\ubc14\ub2e4\uac00", "the old Korean subtitles")
        for _ in range(4):
            v.key(106)                                            # on by ten seconds
            time.sleep(0.3 * TIME_SCALE)
        wait_for(lambda: any(t.startswith("0:4") for t in v.texts()), 6, "forty seconds in")
        v.press("Full Screen")
        shows(v, "Leave", "the controls in full screen")
        x = [x for x, _, t in v.screen() if t == "Leave"][0]
        check(x > 1600, f"as wide as the screen: {x}")
        wait_for(lambda: "Leave" not in v.texts(), 10, "the controls to go by themselves")
        v.key(1)                                                  # Esc
        shows(v, "Full Screen", "the window again")
        v.key(49)                                                 # N
        shows(v, "Part 2.mkv", "the next video")
        v.key(48)                                                 # B
        shows(v, "Going on from 0:4", "the first one where it was left")

        st = MouseDriver(s, "settings_app", "--open", "folders")
        time.sleep(2 * TIME_SCALE)
        st.reveal("Take Back")
        before = open(kept).read()
        st.press("Take Back")
        wait_for(lambda: open(kept).read() != before, 6, "a folder taken back")
        gone = v if "videoplayer" not in open(kept).read() else m
        shows(gone, "taken back in Settings", "the running app without its folder")
        check(not any(t.startswith("Part 10") or t.startswith("Second") for t in gone.texts()), "and nothing of it shown")
        for d in (st, v, m):
            d.close()
        for name in ("Music/Tides", "Videos"):
            extra = [n for n in os.listdir(os.path.join(home, name)) if not re.fullmatch(r"([123]\.flac|Part \d+\.(mkv|smi))", n)]
            check(not extra, f"nothing was written to {name}: {extra}")


def s_viewers(work):
    """Image Viewer reads the folder it was given, and only reads it: a turned and cropped
    picture is saved as a copy, and one opened as a file is replaced only after a yes. PDF
    Viewer shows text in fonts the file doesn't have, finds it, and opens where it was left."""
    RED, GREEN = (200, 30, 30), (30, 160, 60)
    home = os.path.join(work, "viewers", "home")
    pictures = os.path.join(home, "Pictures")
    for d in (pictures, os.path.join(home, ".config", "freebsd-x")):
        os.makedirs(d, exist_ok=True)
    for n, colour in ((1, RED), (2, GREEN), (10, (40, 60, 200))):
        write_png(os.path.join(pictures, f"Beach {n}.png"), 160, 80, colour)
    own = os.path.join(home, "own.png")
    write_png(own, 160, 80, GREEN)
    with open(os.path.join(home, ".config", "freebsd-x", "media-folders"), "w") as f:
        f.write(f"imageviewer\t{pictures}\n")

    objects = ["<</Type/Catalog/Pages 2 0 R/Outlines 4 0 R>>", "<</Type/Pages/Count 4/Kids[6 0 R 8 0 R 10 0 R 12 0 R]>>",
               "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>", "<</Type/Outlines/First 5 0 R/Last 5 0 R/Count 1>>",
               "<</Title(The last part)/Parent 4 0 R/Dest[12 0 R/Fit]>>"]
    for n in range(1, 5):
        text = f"BT /F1 60 Tf 40 600 Td (Garden gate {n}) Tj ET"
        objects += [f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents {5 + 2 * n} 0 R/Resources<</Font<</F1 3 0 R>>>>>>",
                    f"<</Length {len(text)}>>stream\n{text}\nendstream"]
    out, at = "%PDF-1.5\n", []
    for n, o in enumerate(objects, 1):
        at.append(len(out))
        out += f"{n} 0 obj\n{o}\nendobj\n"
    end = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{a:010d} 00000 n \n" for a in at)
    out += f"trailer<</Size {len(objects) + 1}/Root 1 0 R>>\nstartxref\n{end}\n%%EOF\n"
    pdf = os.path.join(home, "garden.pdf")
    with open(pdf, "w") as f:
        f.write(out)

    def size(path):
        return subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", path],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip()

    with Session(work, "viewers") as s:
        desk = MouseDriver(s, "xshell")

        def shows(d, part, what, secs=8):
            wait_for(lambda: any(part in t for t in d.texts()), secs, f"{what} ({part!r} in {d.texts()[:40]})")

        def titled(name):
            wait_for(lambda: (re.findall(r"(?:Image|PDF) Viewer — ([^\n\"']+?\.(?:png|pdf))", s.read_log("compositor")) or [""])[-1] == name, 10, f"{name} in the title")

        before = {n: open(os.path.join(pictures, n), "rb").read() for n in os.listdir(pictures)}
        v = MouseDriver(s, "imageviewer")
        titled("Beach 1.png")
        check(on_screen(s, RED, "first") > 2500, "the folder's first picture isn't on screen")
        v.key(106)                                                # Right
        titled("Beach 2.png")
        v.key(106)
        titled("Beach 10.png")                                    # (as people count)
        v.key(105)
        titled("Beach 2.png")
        v.press("Edit")
        shows(v, "Save a Copy", "what can be done")
        v.press("⟳")
        time.sleep(0.5 * TIME_SCALE)
        v.press("Crop…")
        v.press("1:1")
        v.key(28)                                                 # Enter
        shows(v, "Brightness", "the crop done")
        v.key(31, ctrl=True)                                      # Ctrl+S: a file of the folder can't be written
        shows(desk, "Beach 2 edited.png", "the name to suggest")
        hits = [(y, x) for x, y, t in desk.screen() if t == "Save"]
        check(hits, f"no Save button: {desk.texts()[:40]}")
        desk.ptr.click(desk.ox + max(hits)[1] + 5, desk.oy + max(hits)[0] + 6)
        copy = os.path.join(pictures, "Beach 2 edited.png")
        wait_for(lambda: size(copy) == "80x80", 10, "the copy, turned and cropped")
        check({n: open(os.path.join(pictures, n), "rb").read() for n in before} == before, "a picture of the folder was changed")
        v.close()

        v = MouseDriver(s, "imageviewer", "--open", own)
        titled("own.png")
        was = open(own, "rb").read()
        v.key(19)                                                 # R
        time.sleep(0.5 * TIME_SCALE)
        v.key(31, ctrl=True)
        shows(v, "Replace own.png?", "the question")
        v.press("Cancel")
        time.sleep(0.7 * TIME_SCALE)
        check(open(own, "rb").read() == was, "replaced without a yes")
        v.key(31, ctrl=True)
        shows(v, "Replace own.png?", "the question again")
        v.press("Replace")
        wait_for(lambda: size(own) == "80x160", 10, "the picture turned")
        v.close()

        p = MouseDriver(s, "pdfviewer", "--open", pdf)
        titled("garden.pdf")
        shows(p, "1 / 4", "its pages")
        check(on_screen(s, (0, 0, 0), "letters") > 300, "no letters on the page: the fonts aren't found")
        p.key(33, ctrl=True)                                      # Ctrl+F
        time.sleep(0.3 * TIME_SCALE)
        p.type("gate 3")
        p.enter()
        shows(p, "1 / 1", "what was found")
        shows(p, "3 / 4", "its page")
        p.key(1)
        time.sleep(0.8 * TIME_SCALE)
        p.close()
        p = MouseDriver(s, "pdfviewer", "--open", pdf)
        shows(p, "from page 3", "where it was left")
        p.close()
        desk.close()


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
    kept = os.path.join(home, ".freebsdx", "notifications")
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
            time.sleep(1.0 * TIME_SCALE)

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
        d.press("Mute")
        wait_for(lambda: "muted=Testing" in saved(), 5, "the muted app to be kept")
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
        time.sleep(7 * TIME_SCALE)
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
            time.sleep(1.0 * TIME_SCALE)
            for ch in text:
                d.key(letters.get(ch, d.KEYCODE.get(ch, 57)), ch, shift=ch in "+*^")
            time.sleep(0.5 * TIME_SCALE)
        def escape():
            d.key(1)
            time.sleep(0.5 * TIME_SCALE)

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
        time.sleep(2 * TIME_SCALE)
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
        time.sleep(0.5 * TIME_SCALE)
        ed.key(letters["a"], "a")
        wait_for(lambda: "a" in ed.texts(), 8, f"the editor to be typed in: {ed.texts()}")

        def window():
            sh.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 49, 0, 0, 0, 0)))
            time.sleep(1.0 * TIME_SCALE)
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
        sh.key(1)
        time.sleep(0.5 * TIME_SCALE)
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
            time.sleep(1.0 * TIME_SCALE)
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
            time.sleep(0.6 * TIME_SCALE)
        def press_text(what):
            hits = [(x, y) for x, y, t in sh.screen() if t.strip() == what]
            check(hits, f"no {what!r} on the screen: {sh.texts()[-60:]}")
            sh.ptr.click(sh.ox + hits[-1][0] + 10, sh.oy + hits[-1][1] + 6)
            time.sleep(0.6 * TIME_SCALE)

        # Super+W: all seven, each with what its app has.
        toggle()
        has("Add widgets")
        for name in ("Weather", "Calendar", "Clock", "System", "Photos", "Notes", "Now playing"):
            has(name)
        has("Processor")
        wait_for(lambda: any(re.fullmatch(r"\d+%", t.strip()) for t in sh.texts()), 10, f"a percentage: {sh.texts()[-80:]}")
        has("sunset.png")
        has("Nothing playing")
        has("New note")
        sh.key(1)
        hasnt("Add widgets")

        # The taskbar's button opens it too.
        press("Widgets")
        has("Add widgets")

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
                time.sleep(4.0 * TIME_SCALE)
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
                f.write(f"sam:*:{uid}:\n")
            subprocess.run(["/usr/sbin/pwd_mkdb", "-d", etc, "-p", os.path.join(etc, "master.passwd")], check=True)
            s.start("xsessiond", [os.path.join(OUT, "xsessiond")],
                    XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(OUT, "freebsdx")),
                    XSESSIOND_ACCOUNTS=accts, XSESSIOND_FAKE_VT=os.path.join(accts, "vt.log"),
                    XSESSIOND_DEV_PREFIX=accts + "/dev/")
            wait_for(lambda: os.path.exists(os.path.join(s.runtime, "no-xsessiond")), 10, "the test root service")
            sh = MouseDriver(s, "xshell")
            check(not re.search(r"Launching: \S*/welcome\b", s.read_log("xshell")), "the welcome opened for someone who'd seen it")

            # Only the welcome may set what it does.
            send("com.freebsdx.Configuration", 0x02, b"shell.tiles".ljust(32, b"\0") + b"wifi".ljust(224, b"\0"))
            time.sleep(0.5 * TIME_SCALE)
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
                time.sleep(0.8 * TIME_SCALE)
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
            st.ptr.click(st.ox + hits[0][0] + 20, st.oy + hits[0][1] + 8)
            time.sleep(0.6 * TIME_SCALE)

        def control(label, kind="Switch"):
            """Where the control of that name is: (x, y, what it says)."""
            st.screen()
            block = s.read_log("settings_app").rsplit("[ui-dump] begin", 1)[1]
            for x, y, w, h, what, name in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in ([^|\n]*)\|([^\n]*)", block):
                if what == kind and name.split("|")[-1] == label:
                    return int(x) + int(w) // 2, int(y) + int(h) // 2, name.split("|")[0]
            raise Failed(f"no {kind} {label}: " + str(re.findall(r"control [^\n]*", block)[:40]))

        def press_control(label, kind="Switch"):
            x, y, _ = control(label, kind)
            st.ptr.click(st.ox + x, st.oy + y)
            time.sleep(0.4 * TIME_SCALE)

        # One page at a time, and back.
        page("Sound")
        shows(st, "Output Volume")
        check("Dark Mode" not in st.texts(), "two pages at once")
        page("Mouse & Touchpad")
        shows(st, "Pointer Speed")
        check("Tap to Click" not in st.texts(), "a touchpad is told of, and there's none")
        st.press("←")
        shows(st, "Output Volume")

        # Found by a word that isn't its name.
        def search(what):
            st.key(33, ctrl=True)
            time.sleep(0.3 * TIME_SCALE)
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


def s_own_data(work):
    """Notes, events and contacts: the files of earlier versions are read and left alone, long
    notes and repeating events are kept over a restart, and one of a series can be changed."""
    home = os.path.join(work, "own-data", "home")
    os.makedirs(home, exist_ok=True)
    today = time.localtime()
    month = f"{today.tm_year}|{today.tm_mon}|{today.tm_mday}"
    old = {".freebsdx-notes": "# FreeBSD-X Notes v1\n3|100|200|1|2|Old note|from before\n",
           ".freebsdx-contacts": "1|Mina|Example|m@example.org|555 0100|Example|short\n",
           ".freebsdx-calendar": f"# FreeBSD-X Calendar\n5|{month}|18|30|20|0|0|0|Old dinner|bring wine|Home\n"}
    for name, text in old.items():
        with open(os.path.join(home, name), "w") as f:
            f.write(text)
    data = os.path.join(home, ".freebsdx")

    def saved(name):
        try:
            return open(os.path.join(data, name)).read()
        except OSError:
            return ""

    def all_notes():
        d = os.path.join(data, "notes")
        return [saved("notes/" + n) for n in os.listdir(d)] if os.path.isdir(d) else []

    def shows(d, part, what):
        wait_for(lambda: any(part in t for t in d.texts()), 6, f"{what} ({part!r} in {d.texts()[:30]})")

    body = "a longer line than the old notes could take, and then some more. " * 4
    with Session(work, "own-data") as s:
        s.shell()
        n = MouseDriver(s, "notes")
        shows(n, "Old note", "the note of an earlier version")
        n.press("+ New Note")
        time.sleep(0.5 * TIME_SCALE)
        n.type("Long one")
        n.tab()
        n.type(body)
        wait_for(lambda: any("title=Long one" in t and "body=" + body in t for t in all_notes()), 8, "the note to save itself")
        n.press("Search…")
        n.type("some more")                           # (it's only far into the text)
        wait_for(lambda: not any("Old note" in t for t in n.texts()), 6, "the search")
        shows(n, "Long one", "the note found by its text")
        n.close()

        c = MouseDriver(s, "calendar")
        c.press("Day")
        shows(c, "Old dinner", "the event of an earlier version")
        c.press("+ Event")
        time.sleep(0.5 * TIME_SCALE)
        c.type("Practice")
        c.press(lambda t: t.startswith("Never"))
        shows(c, "Every week", "the ways to repeat")
        c.press("Every week")
        shows(c, "No end", "the choice of an end")
        c.press("Save")
        shows(c, "Practice", "the event")
        wait_for(lambda: "repeat=weekly" in saved("calendar"), 6, "the event saved")
        c.press("Week")
        c.press("→")
        shows(c, "Practice", "the event a week later")
        c.press("Day")
        shows(c, "Every week", "how it repeats")
        c.press("Edit")
        shows(c, "Change which?", "the question")
        c.press("Only this one")
        shows(c, "Edit Only This One", "the form")
        c.type(" moved")
        c.press("Update")
        shows(c, "Practice moved", "the one changed")
        check("skip=" in saved("calendar"), "the series still has the day that was changed")
        c.press("✕")
        shows(c, "Delete this event?", "the question before deleting")
        c.press("Delete")
        shows(c, "No events on this day", "the day without it")
        c.close()

        p = MouseDriver(s, "contacts")
        p.press("Mina Example")
        shows(p, "555 0100", "the number of an earlier version")
        p.press("Edit")
        p.press("+ Phone number")
        time.sleep(0.5 * TIME_SCALE)
        p.type("555 0199")
        p.press("Save")
        wait_for(lambda: "555 0199" in saved("contacts") and "555 0100" in saved("contacts"), 6, "both numbers saved")
        p.close()

    with Session(work, "own-data") as s:              # the desktop started again
        s.shell()
        c = MouseDriver(s, "calendar")
        c.press("Day")
        shows(c, "Practice", "the event after a restart")
        check(sum(t == "Old dinner" for t in c.texts()) == 1, "the old event was converted twice")
        c.close()
        n = MouseDriver(s, "notes")
        shows(n, "Long one", "the note after a restart")
        n.close()
    for name, text in old.items():
        check(open(os.path.join(home, name)).read() == text, f"{name} was changed")


def s_app_settings(work):
    """Apps remember their settings and where their windows were, over a restart of the
    desktop too; each only its own; and Settings can reset them all."""
    home = os.path.join(work, "app-settings", "home")
    kept = os.path.join(home, ".config", "freebsd-x", "app-settings")
    GET, SET, RESET = 1, 2, 3

    def ctrl(d, code):
        d.key(code, ctrl=True)
        time.sleep(0.5 * TIME_SCALE)

    def file_of(app):
        try:
            return dict(l.rstrip("\n").split("=", 1) for l in open(os.path.join(kept, app)))
        except OSError:
            return {}

    def place(app):
        return [int(v) for v in file_of(app).get("@window", "0 0 0 0 0").split()]

    def super_q(d, bar=-12):
        d.ptr.click(d.ox + 300, d.oy + bar)           # its title bar: in front
        for state in (1, 0):
            d.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 16, state, 8, 0)))
        wait_for(lambda: d.p.poll() is not None, 8, f"{d.name} to close")
        d.ptr.close()

    def shows(d, part, what):
        wait_for(lambda: any(part in t for t in d.texts()), 6, f"{what} ({part!r} in {d.texts()[:20]})")

    ED = "com.freebsdx.texteditor"
    with Session(work, "app-settings") as s:
        s.shell()
        ed = MouseDriver(s, "texteditor")
        shows(ed, "100%", "the zoom to start at 100%")
        first = (ed.ox, ed.oy)
        for _ in range(3):
            ctrl(ed, 13)                              # Ctrl+=
        ed.press("Word wrap: on")
        shows(ed, "Word wrap: off", "the wrap switch")
        bigger = next(t for t in ed.texts() if "%" in t).split()[-1]
        check(bigger != "100%", "Ctrl+= didn't zoom")
        ed.move_by(-120)
        wait_for(lambda: file_of(ED).get("word-wrap") == "0", 4, "the wrap switch saved")
        other = MouseDriver(s, "texteditor")          # another, while the first is open
        check((other.ox, other.oy) == first, f"a window of its own place moved: {first} {(other.ox, other.oy)}")
        third = MouseDriver(s, "texteditor")
        check((third.ox - other.ox, third.oy - other.oy) == (30, 30),
              f"the second window in a place isn't beside the first: {(other.ox, other.oy)} {(third.ox, third.oy)}")
        super_q(third)
        super_q(other)
        x, y, w, h, full = place(ED)
        check((x, y) == first, f"the last one closed was at {first}, kept {(x, y)}")
        super_q(ed)
        check(place(ED)[:2] == [first[0] - 120, first[1]], f"moved by -120 from {first}, kept {place(ED)}")

        # One that draws its own title bar comes back to its place too, each time.
        was = None
        for _ in range(3):
            tm = MouseDriver(s, "terminal", env={"SHELL": "/bin/sh"})
            now = (tm.ox, tm.oy)
            super_q(tm, 34)
            now += tuple(place("com.freebsdx.terminal"))
            check(now[4] > 0, f"no place kept for Terminal: {os.listdir(kept)}")
            check(was in (None, now), f"Terminal opened elsewhere: {was}, then {now}")
            was = now

        # A program that's no installed app has nothing, and can't reset anything.
        r = call("com.freebsdx.AppSettings", GET, b"word-wrap".ljust(256, b"\0"))
        check(r is None or struct.unpack_from("<I", r, 44 + 248)[0] == 0, "a stranger read an app's setting")
        call("com.freebsdx.AppSettings", RESET)
        check(file_of(ED).get("word-wrap") == "0", "a stranger reset the apps' settings")

        cp = MouseDriver(s, "colorpicker")
        cp.press("Copy Hex")
        wait_for(lambda: file_of("com.freebsdx.colorpicker").get("recent", "").startswith("#"), 4, "the copied colour kept")
        cp.ptr.close()                                # (open when the desktop stops)
    check(place("com.freebsdx.colorpicker")[2] > 0, "no place kept for a window open at the end")

    with Session(work, "app-settings") as s:          # the desktop again, the same user
        s.shell()
        ed = MouseDriver(s, "texteditor")
        shows(ed, bigger, "the zoom remembered")
        shows(ed, "Word wrap: off", "the wrap switch remembered")
        shows(ed, "Line numbers: on", "the numbers as they were")
        check([ed.ox, ed.oy] == [first[0] - 120, first[1]], f"reopened at {(ed.ox, ed.oy)}, not 120 left of {first}")
        super_q(ed)

        st = MouseDriver(s, "settings_app", "--open", "apps")
        time.sleep(1 * TIME_SCALE)
        st.reveal("Reset App Settings")
        st.press("Reset App Settings")
        check(file_of(ED), "it was reset before the answer")
        time.sleep(0.5 * TIME_SCALE)
        st.reveal("Reset Them")
        st.press("Reset Them")
        wait_for(lambda: not os.listdir(kept), 5, "everything reset")
        super_q(st)
        check(not os.listdir(kept), f"a window open at the reset was kept: {os.listdir(kept)}")
        ed = MouseDriver(s, "texteditor")
        shows(ed, "100%", "the zoom after the reset")
        shows(ed, "Word wrap: on", "the wrap switch after the reset")
        check((ed.ox, ed.oy) == first, "the window isn't in the middle after the reset")
        ed.close()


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
            time.sleep(0.8 * TIME_SCALE)

        def shows(what, secs=8):
            is_it = what if callable(what) else (lambda t: t.strip() == what)
            wait_for(lambda: any(is_it(t) for t in d.texts()), secs, f"{what!r} in {d.texts()[:50]}")

        # Carried over from the old panels' files, once.
        wait_for(lambda: config("shell.restore") == "1", 8, f"the old session switch carried over: {config('shell.restore')}")
        wait_for(lambda: config("shell.interrupt") == "Mail,Clock", 8, f"who may interrupt carried over: {config('shell.interrupt')}")

        # Quick Settings: the twelve tiles, the sliders, the battery.
        d.press("🔊")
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
        time.sleep(0.8 * TIME_SCALE)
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
        time.sleep(1.0 * TIME_SCALE)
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
                f.write(f"wheel:*:0:root,sam\nsam:*:{uid}:\n")
            subprocess.run(["/usr/sbin/pwd_mkdb", "-d", etc, "-p", os.path.join(etc, "master.passwd")], check=True)
            subprocess.run(["/usr/sbin/pw", "-V", etc, "usermod", "sam", "-h", "0"], input=b"old-secret\n", check=True)
            hash_of = lambda who: next((l.split(":")[1] for l in open(os.path.join(etc, "master.passwd")) if l.startswith(who + ":")), None)
            first = hash_of("sam")
            vt = os.path.join(accts, "vt.log")
            s.start("xsessiond", [os.path.join(OUT, "xsessiond")],
                    XSESSIOND_COMPOSITOR=os.path.realpath(os.path.join(OUT, "freebsdx")),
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
                for x, y, w, h, rest in re.findall(r"control (-?\d+),(-?\d+),(\d+)x(\d+) in [^|\n]*\|([^\n]*)", block):
                    if rest.split("|")[-1] in (label, label + ", secure"):   # (a password field says so)
                        return int(x) + int(w) // 2, int(y) + int(h) // 2
                raise Failed(f"no control {label}: " + str(re.findall(r"\|([^|\n]*)\n", block)[:60]))

            def press(label):
                x, y = control(label)
                st.ptr.click(st.ox + x, st.oy + y)
                time.sleep(0.5 * TIME_SCALE)

            def fill(label, what):
                press(label)
                st.type(what)
                time.sleep(0.3 * TIME_SCALE)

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
                time.sleep(0.6 * TIME_SCALE)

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
            d.close()
    finally:
        del os.environ["FBX_TEST_PASSWD"]

    # The lock screen.
    os.environ["FBX_UI_DUMP"] = "1"                        # (the desktop starts the lock screen)
    try:
        with Session(work, "sign-in-lock", strict=True, config="screenlock.enabled=1\nscreenlock.timeout=8\n") as s:
            log = lambda: s.read_log("compositor")
            r = call("com.freebsdx.Notification", 1, struct.pack("<II48s156s44s", 0, 0, b"Secret plans", b"Only for you", b"Testing"))
            wait_for(lambda: "Lock screen registered" in log(), 25, "the lock screen")
            time.sleep(1.5 * TIME_SCALE)

            def locked():
                n = log().count("[ui-dump] end")
                kill_session(re.escape(os.path.basename(OUT)) + "/lockscreen|^lockscreen", signal.SIGUSR1)
                wait_for(lambda: log().count("[ui-dump] end") > n, 5, "what the lock screen shows")
                block = log().rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
                return [m.group(3) for m in re.finditer(r"\[ui-dump\] (-?\d+),(-?\d+) (.*)", block)]

            def key(code, ch=""):
                c = connect()
                for state in (1, 0):
                    c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, 0, ord(ch) if ch else 0)))
                    time.sleep(0.1 * TIME_SCALE)
                c.close()
                time.sleep(0.6 * TIME_SCALE)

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

        d.press("🔊")
        time.sleep(1.5 * TIME_SCALE)
        x, y, before = tile()
        d.ptr.click(d.ox + x, d.oy + y)
        time.sleep(1.0 * TIME_SCALE)
        on = tile()[2]
        check(on != before, f"pressing it changed nothing ({before})")
        time.sleep(65)
        check(tile()[2] == on, "it went off by itself within a minute")
        d.close()


def s_app_tasks(work):
    """Apps do their job, driven from the keyboard and checked on screen:
    Calculator computes (typing previews, Enter commits once and chains), Text
    Editor types into the document, Notes' "+ New Note" and Contacts' "+ Add
    Contact" let you type straight away, Files opens folders, Terminal runs
    commands, gets Tab (Shift+Tab leaves it) and renames sessions, Weather's
    field holds what's typed, Calendar's grid gets the window."""
    problems = []
    # A plain shell: the user's zsh would stop at its first-run wizard in the
    # scenario's empty $HOME.
    saved_shell = os.environ.get("SHELL")
    os.environ["SHELL"] = "/bin/sh"
    with Session(work, "app-tasks") as s:
        calc = AppDriver(s, "calculator")
        calc.type("12+30")
        t = calc.texts()
        if "42" not in t:
            problems.append(f"calculator: no live result for 12+30 ({t[:6]})")
        if any("=" in x and x != "=" for x in t):
            problems.append("calculator: typing added history entries")
        calc.enter()
        t = calc.texts()
        if t.count("12+30 = 42") != 1:
            problems.append(f"calculator: history after Enter is {[x for x in t if ' = ' in x]}")
        calc.type("*2")
        calc.enter()
        t = calc.texts()
        if "42*2 = 84" not in t:
            problems.append(f"calculator: the result didn't chain into the next expression ({[x for x in t if ' = ' in x]})")
        calc.close()

        ed = AppDriver(s, "texteditor")
        ed.type("hello freebsd")
        time.sleep(1.5 * TIME_SCALE)   # the wrap fed back on itself over frames
        rows = ed.screen()
        body = [t for x, y, t in rows if y > 40]          # below the File: toolbar
        if "hello freebsd" not in body:
            problems.append(f"texteditor: typing didn't reach the document as one line ({body[:6]})")
        ed.close()

        notes = AppDriver(s, "notes")
        notes.tab(); notes.tab(); notes.enter()           # focus "+ New Note", press it
        notes.type("Buy milk")
        t = notes.texts()
        if "Buy milk" not in t or "Search…" not in t:
            problems.append(f"notes: a new note's title didn't take the typing ({t[:10]})")
        notes.close()

        contacts = AppDriver(s, "contacts")
        contacts.tab(); contacts.tab(); contacts.enter()   # "+ Add Contact"
        contacts.type("Ada")
        t = contacts.texts()
        if "Ada" not in t or "Search contacts…" not in t:
            problems.append(f"contacts: the new-contact form didn't take the typing ({t[:10]})")
        contacts.close()

        for name in ("alpha.txt", "docs/inner.txt"):
            path = os.path.join(s.home, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").write("x\n")
        files = AppDriver(s, "files")
        rows = files.screen()
        names = [(x, t.strip()) for x, _, t in rows if t.strip() in ("alpha.txt", "docs")]
        if len(names) != 2 or any(not 180 < x < 260 for x, _ in names):   # beside the places
            problems.append(f"files: names not listed next to the places ({rows[:12]})")
        files.key(108); files.enter()                      # Down: the first row, docs
        time.sleep(0.7 * TIME_SCALE)
        t = [x.strip() for x in files.texts()]
        if "inner.txt" not in t or "1 item" not in t:
            problems.append(f"files: Enter on a folder didn't open it ({t[:8]})")
        files.close()

        term = AppDriver(s, "terminal")                    # SHELL=/bin/sh: see below
        term.type("cat -t")
        term.enter()
        time.sleep(0.5 * TIME_SCALE)
        term.tab()                                         # Tab goes to the program, not to focus…
        term.type("x")
        term.enter()
        time.sleep(0.7 * TIME_SCALE)
        t = term.texts()
        if not any(l.strip() == "^Ix" for l in t):
            problems.append(f"terminal: Tab or typing didn't reach the shell ({t[-6:]})")
        term.key(32, "d", ctrl=True)                       # end cat: sessions outlive the app
        time.sleep(0.4 * TIME_SCALE)
        term.tab(shift=True)                               # …and Shift+Tab leaves the pane
        term.type("zz")                                    # (no Enter: it would press that button)
        time.sleep(0.7 * TIME_SCALE)
        t = term.texts()
        if any("zz" in l for l in t):
            problems.append("terminal: Shift+Tab didn't move focus out of the pane")
        term.close()

        term = AppDriver(s, "terminal")                    # Ctrl+Shift+R renames the session
        time.sleep(0.5 * TIME_SCALE)
        term.key(19, "R", shift=True, ctrl=True)
        time.sleep(0.4 * TIME_SCALE)
        term.type("x")
        term.enter()
        time.sleep(0.4 * TIME_SCALE)
        term.type("echo back")
        term.enter()
        time.sleep(0.7 * TIME_SCALE)
        t = [l.strip() for l in term.texts()]
        if "session-1x" not in t:
            problems.append(f"terminal: rename didn't reach the tab ({t[:6]})")
        if "back" not in t:
            problems.append(f"terminal: typing didn't return to the shell after renaming ({t[-4:]})")
        term.close()

        weather = AppDriver(s, "weather")
        weather.tab()
        weather.type("Seoul")
        t = weather.texts()
        if "Seoul" not in t:
            problems.append(f"weather: the city field reads {t[:1]} (its hint must not be its text)")
        weather.close()

        cal = AppDriver(s, "calendar")
        grid_y = [y for _, y, t in cal.screen() if t == "Sun"]
        if not grid_y or grid_y[0] > 150:
            problems.append(f"calendar: the month grid starts at y={grid_y} (toolbars took the window)")
        # The 1st under its weekday (the blank cells before it had no width: it was under Sunday).
        seen = cal.screen()
        days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
        heads = sorted((x, t) for x, _, t in seen if t in days)
        first = [x for x, y, t in seen if t == "1" and grid_y and y > grid_y[0]]
        today = datetime.date.today()
        want = days[(datetime.date(today.year, today.month, 1).weekday() + 1) % 7]
        under = [t for x, t in heads if first and x <= first[0]]
        if len(heads) != 7 or not first or not under or under[-1] != want:
            problems.append(f"calendar: the 1st is under {under[-1:] or '?'}, not {want}")
        cal.close()
    if saved_shell is None:
        del os.environ["SHELL"]
    else:
        os.environ["SHELL"] = saved_shell
    check(not problems, " | ".join(problems))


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


def s_webview(work):
    """Our own web engine draws a page in a window, inside the sandbox: layout lands
    on the exact pixels, images show, what's below the window scrolls into view."""
    with Session(work, "webview") as s:
        s.shell()
        pagedir = os.path.join(work, "webview-page")
        os.makedirs(pagedir, exist_ok=True)
        write_png(os.path.join(pagedir, "dot.png"), 64, 64, (40, 200, 40))
        with open(os.path.join(pagedir, "style.css"), "w") as f:
            f.write("#linked { width: 80px; height: 40px; background: rgb(230, 130, 20); }")
        with open(os.path.join(pagedir, "page.html"), "w") as f:
            f.write("""<!doctype html><title>t</title><link rel=stylesheet href=style.css>
<style>body{margin:0;background:rgb(240,240,240);--c:rgb(220,40,40)}
#r{width:200px;height:100px;background:var(--c);margin:30px 0 0 40px}
#b{height:60px;width:300px;background:rgb(40,40,220);margin-top:3000px}
h1{margin:20px 0;color:rgb(10,10,10)}img{display:block;margin-top:10px}</style>
<div id=r></div><img src=dot.png><div id=linked></div><h1>Heading</h1><div id=b></div>""")
        p = s.start("xwebview", [os.path.join(OUT, "xwebview"), os.path.join(pagedir, "page.html")])
        wait_for(lambda: on_screen(s, (220, 40, 40), "red") > 1000, 20, "the page's first box on screen")
        # (The page is shown before its picture is here, longer before on a busy machine.
        # Every fourth pixel's counted: 1024 of the picture's 4096.)
        wait_for(lambda: on_screen(s, (40, 200, 40), "green") >= 1000, 20, "the page's picture on screen")
        size = [0]
        def settled():
            now = on_screen(s, (220, 40, 40), "red")
            same = now == size[0]
            size[0] = now
            return same
        wait_for(settled, 10, "the window to finish opening")
        check("Capsicum sandbox active" in s.read_log("xwebview"), "the viewer isn't sandboxed")

        ppm = open(os.path.join(s.logs, "red.ppm"), "rb").read().split(b"\n", 3)
        w, h = map(int, ppm[1].split())
        def find(rgb):
            """Top-left of a colour's pixels."""
            xs, ys = [], []
            for y in range(h):
                row = ppm[3][y * w * 3:(y + 1) * w * 3]
                for x in range(0, w):
                    if all(abs(row[x * 3 + i] - rgb[i]) < 8 for i in range(3)):
                        xs.append(x)
                        ys.append(y)
            return (min(xs), min(ys), len(xs)) if xs else None
        red, green, orange = find((220, 40, 40)), find((40, 200, 40)), find((230, 130, 20))
        check(red and red[2] == 200 * 100, f"the 200x100 box covers {red}")
        check(green and green[2] == 64 * 64, f"the 64x64 image isn't whole: {green}")
        check(orange and orange[2] == 80 * 40, f"the linked stylesheet didn't apply: {orange}")
        # The window's left edge is 40px left of the box (its margin), and so everything
        # else is placed from there.
        left = red[0] - 40
        check(green[0] == left and green[1] == red[1] + 100 + 10, f"the image is at {green[:2]}, the box at {red[:2]}")
        check(orange[0] == left and orange[1] == green[1] + 64, f"the linked box is at {orange[:2]}, the image at {green[:2]}")
        check(on_screen(s, (10, 10, 10), "text") > 50, "the heading's text isn't drawn")
        check(on_screen(s, (40, 40, 220), "before") == 0, "the far box shows before scrolling")

        # A wheel brings the rest of the page into view.
        mouse = Pointer()
        mouse._inject(INPUT_MOUSE_MOVE, -10000, -10000)
        mouse._inject(INPUT_MOUSE_MOVE, left + 400, red[1] + 200)
        def scroll_on():
            mouse._inject(INPUT_MOUSE_WHEEL, 0, WHEEL_NOTCH)
            return on_screen(s, (40, 40, 220), "scrolled") > 100
        wait_for(scroll_on, 60, "the far box to scroll into view")
        mouse.close()
        p.terminate()


class FakeWebServer:
    """A small website on this machine, and a record of what was asked for."""

    def __init__(self, extra=None, delays=None, set_cookies=None, by_cookie=None):
        import http.server
        outer = self
        self.requests = []
        self.cookies = []   # (path, the Cookie header it came with)
        set_cookies = set_cookies or {}   # path -> Set-Cookie values it answers with
        by_cookie = by_cookie or {}       # path -> (cookie, page if sent, page if not)
        self.posts = []   # (path, content type, body) of each form sent
        self.redirects = {}   # path -> where a 302 sends it
        delays = delays or {}
        png = os.path.join(tempfile.mkdtemp(prefix="fbx-web."), "dot.png")
        write_png(png, 64, 64, (40, 200, 40))
        dot = open(png, "rb").read()
        box = lambda colour, h=100, more="": f"display:block;width:300px;height:{h}px;background:rgb({colour});{more}"
        pages = {
            "/first": ("text/html", f"""<!doctype html><title>First</title><link rel=stylesheet href=/s.css>
                <link rel=stylesheet href=/l.css?{'x' * 600}>
                <body style="margin:0;background:rgb(240,240,240)"><a id=go href=/second style="{box('220,40,40')}"></a>
                <div id=long></div>
                <div id=linked></div><img src=/dot.png style=display:block>""".encode()),
            "/second": ("text/html", f"""<!doctype html><title>Second</title>
                <body style="margin:0;background:rgb(240,240,240)"><a href=/moved style="{box('40,40,220')}"></a>""".encode()),
            "/third": ("text/html", f"""<!doctype html><title>Third</title>
                <body style="margin:0;background:rgb(240,240,240)"><a href=#far style="{box('140,40,180')}"></a>
                <div id=far style="{box('20,180,180', 100, 'margin-top:3000px')}"></div>""".encode()),
            "/s.css": ("text/css", f"#linked{{{box('230,130,20', 40, 'width:80px')}}}".encode()),
            "/l.css": ("text/css", f"#long{{{box('250,240,100', 30, 'width:90px')}}}".encode()),
            "/dot.png": ("image/png", dot),
            "/plain": ("text/plain", b"plain <b>text</b>"),
        }
        pages.update(extra or {})
        self.pages = pages   # more can be added once the port is known

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append(self.path)
                outer.cookies.append((self.path, self.headers.get("Cookie", "")))
                if self.path in by_cookie:
                    want, yes, no = by_cookie[self.path]
                    body = yes if want in self.headers.get("Cookie", "") else no
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path in outer.redirects:
                    self.send_response(302)
                    self.send_header("Location", outer.redirects[self.path])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                time.sleep(delays.get(self.path, 0))
                if self.path.startswith("/l.css?"):   # an address too long for a message
                    self.path = "/l.css"
                if self.path == "/moved":
                    self.send_response(302)
                    self.send_header("Location", "/third")
                    self.end_headers()
                    return
                if self.path not in pages and self.path.split("?")[0] in pages:
                    self.path = self.path.split("?")[0]   # a form's query: the page all the same
                if self.path in pages:
                    kind, body = pages[self.path]
                    self.send_response(200)
                    for c in set_cookies.get(self.path, []):
                        self.send_header("Set-Cookie", c)
                else:
                    kind, body = "text/html", f"""<!doctype html><title>Gone</title><body style=margin:0><div style="{box('200,40,160')}"></div>""".encode()
                    self.send_response(404)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_PUT(self):
                # A script's request with its own method and header: what came, echoed back
                # with a header of the reply's own.
                n = int(self.headers.get("Content-Length", "0") or 0)
                got = self.rfile.read(n).decode("utf-8", "replace")
                outer.requests.append("PUT " + self.path)
                body = f"PUT:{self.headers.get('X-Token', '')}:{got}".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("X-Reply", "yes")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                # A form sent: noted, then off to a page of thanks, as sites do.
                n = int(self.headers.get("Content-Length", "0") or 0)
                outer.posts.append((self.path, self.headers.get("Content-Type", ""), self.rfile.read(n).decode("utf-8", "replace")))
                outer.requests.append("POST " + self.path)
                self.send_response(303)
                self.send_header("Location", "/thanks")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def s_webpaint(work):
    """What a page draws besides boxes and text comes through the sandbox: gradients, SVG
    inline and as files, CSS images from a stylesheet's own folder, masks, rounded and
    dashed borders, and shadows. A box that clips its overflow clips its positioned
    children too."""
    RED, BLUE, GREEN, YELLOW = (220, 40, 40), (40, 40, 220), (20, 180, 60), (250, 200, 0)
    PURPLE, ORANGE, CYAN, PINK = (160, 40, 200), (255, 120, 0), (0, 200, 200), (230, 60, 150)
    RING, SHADOW, DASH = (0, 90, 255), (255, 0, 140), (120, 60, 0)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    svg = lambda body, size="width='20' height='20'": ("image/svg+xml", f"<svg xmlns='http://www.w3.org/2000/svg' {size}>{body}</svg>".encode())
    page = f"""<!doctype html><title>Paint</title><link rel=stylesheet href=/css/site.css>
        <style>body{{margin:0;background:rgb(240,240,240)}}div{{margin:0 0 10px 10px}}</style>
        <div style="width:300px;height:100px;background:linear-gradient(90deg,{rgb(RED)} 0 50%,{rgb(BLUE)} 50% 100%)"></div>
        <svg width=120 height=120 viewBox="0 0 10 10" style="color:{rgb(GREEN)};margin-left:10px"><circle cx=5 cy=5 r=5 fill=currentColor /></svg>
        <div style="width:200px;height:80px;background:url(/tile.svg)"></div>
        <div style="width:100px;height:100px;background:{rgb(PURPLE)};mask:url(/mask.svg) no-repeat center/contain;-webkit-mask:url(/mask.svg) no-repeat center/contain"></div>
        <img src=/logo.svg width=60 height=60 style="margin-left:10px">
        <div style="position:relative;overflow:hidden;width:100px;height:40px"><div style="position:absolute;left:-100%;top:0;width:300%;height:100%;background:{rgb(CYAN)}"></div></div>
        <div class=sheet></div>
        <div style="position:absolute;left:700px;top:20px;width:100px;height:100px;border-radius:50%;border:10px solid {rgb(RING)}"></div>
        <div style="position:absolute;left:700px;top:200px;width:60px;height:60px;background:white;box-shadow:0 0 0 10px {rgb(SHADOW)}"></div>
        <div style="position:absolute;left:700px;top:320px;width:200px;height:0;border-top:4px dashed {rgb(DASH)}"></div>""".encode()
    site = FakeWebServer(extra={
        "/paint": ("text/html", page),
        "/css/site.css": ("text/css", b".sheet{width:160px;height:60px;background:url(../img/bg.svg) 0 0/40px 30px}"),
        "/img/bg.svg": svg(f"<rect width='20' height='20' fill='{rgb(PINK)}'/>"),
        "/tile.svg": svg(f"<rect width='20' height='20' fill='{rgb(YELLOW)}'/>"),
        "/mask.svg": svg("<circle cx='10' cy='10' r='10'/>"),
        "/logo.svg": svg(f"<rect width='10' height='10' fill='{rgb(ORANGE)}'/>", "viewBox='0 0 10 10'"),
    })
    url = lambda path: f"http://127.0.0.1:{site.port}{path}"
    # on_screen samples one pixel in four.
    area = lambda w, h: w * h / 4
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webpaint") as s:
            s.shell()
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), url("/paint")])
            wait_for(lambda: on_screen(s, RED, "first") > 1000, 30, "the page")
            check("Capsicum sandbox active" in s.read_log("xwebview"), "the browser isn't sandboxed")
            # A gradient with a hard stop: half each.
            red, blue = on_screen(s, RED, "red"), on_screen(s, BLUE, "blue")
            check(abs(red - area(150, 100)) < area(150, 100) * 0.15 and abs(blue - area(150, 100)) < area(150, 100) * 0.15,
                  f"the gradient's halves: {red} red, {blue} blue, want about {area(150, 100):.0f} each")
            # Inline SVG, in the colour its element has.
            green = on_screen(s, GREEN, "green")
            circle = 3.14159 * 60 * 60 / 4
            check(abs(green - circle) < circle * 0.15, f"the inline SVG circle: {green} green, want about {circle:.0f}")
            # Files: a tiled background, a mask, an <img>, each loaded once they're seen.
            for name, colour, want in (("tile", YELLOW, area(200, 80)), ("logo", ORANGE, area(60, 60)), ("sheet", PINK, area(160, 60))):
                wait_for(lambda: abs(on_screen(s, colour, name) - want) < want * 0.15, 20, f"{name}: about {want:.0f} pixels")
            # Through a circular mask: a circle of the colour, not its square.
            disc = 3.14159 * 50 * 50 / 4
            wait_for(lambda: abs(on_screen(s, PURPLE, "mask") - disc) < disc * 0.15, 20, f"the masked colour as a disc of about {disc:.0f}")
            # Relative to the stylesheet's folder, not the page's.
            check("/img/bg.svg" in site.requests, f"the sheet's image wasn't fetched from beside it: {site.requests}")
            # A round border is a ring; a spread shadow a frame round its box; a dashed line has gaps.
            ring = 3.14159 * (60 * 60 - 50 * 50) / 4
            # (Waited for, as the files above are: a curved border is drawn once it's rasterised.)
            wait_for(lambda: abs(on_screen(s, RING, "ring") - ring) < ring * 0.2, 10, f"the round border, about {ring:.0f}")
            frame = (80 * 80 - 60 * 60) / 4
            got = on_screen(s, SHADOW, "shadow")
            check(abs(got - frame) < frame * 0.2, f"the spread shadow: {got}, want about {frame:.0f}")
            got = on_screen(s, DASH, "dash")
            check(area(200, 4) * 0.25 < got < area(200, 4) * 0.85, f"the dashed line: {got} of a solid {area(200, 4):.0f}")
            # Overflow clips the positioned child: only the parent's 100x40 shows.
            cyan = on_screen(s, CYAN, "cyan")
            check(abs(cyan - area(100, 40)) < area(100, 40) * 0.2, f"the clipped child shows {cyan}, want about {area(100, 40):.0f}")
            p.terminate()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_webform(work):
    """Forms work through the sandbox: typing into a field (Enter submits it), a label's
    click ticking its checkbox, a submit button sending the form by GET, and a POST form
    whose body reaches the site, which answers with a redirect that's followed."""
    YELLOW, CYAN, RED, BLUE, GREEN = (250, 200, 0), (0, 200, 200), (220, 40, 40), (40, 40, 220), (40, 200, 40)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    block = lambda c, h: f"display:block;width:300px;height:{h}px;margin:0 0 10px 10px;border:0;background:{rgb(c)}"
    form = f"""<!doctype html><title>Form</title><body style="margin:0;background:rgb(240,240,240)">
        <form action=/results>
          <input name=q style="{block(YELLOW, 40)};font-size:20px;color:black">
          <label style="{block(CYAN, 40)}"><input type=checkbox name=agree> agree</label>
          <select name=s><option>first<option>second</select>
          <input type=submit name=go value=Go style="{block(RED, 50)}">
        </form>
        <form action=/send method=post>
          <input name=msg style="{block(BLUE, 40)};color:white">
          <input type=submit style="{block(GREEN, 50)}">
        </form>""".encode()
    done = lambda title: f"<!doctype html><title>{title}</title><body style='margin:0;background:rgb(240,240,240)'><p>{title}</p>".encode()
    site = FakeWebServer(extra={"/form": ("text/html", form), "/results": ("text/html", done("Results")), "/thanks": ("text/html", done("Thanks"))})
    url = lambda path: f"http://127.0.0.1:{site.port}{path}"

    def centre(s, colour, tag):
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
        return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2

    keys = None
    def press(code, ch=0, mods=0):
        for state in (1, 0):
            keys.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, mods, ch)))
            time.sleep(0.05)
    def type_text(text):
        for ch in text:
            press(57 if ch == " " else 30, ord(ch))

    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webform") as s:
            s.shell()
            keys = connect()
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), url("/form")])
            wait_for(lambda: on_screen(s, RED, "form") > 1000, 30, "the form")
            mouse = Pointer()
            # Type into the field, and Enter sends the form with its first button.
            mouse.click(*centre(s, YELLOW, "field"))
            time.sleep(0.3)
            type_text("hi there")
            press(28)
            wait_for(lambda: any(r.startswith("/results?") for r in site.requests), 15, "Enter to send the form")
            sent = [r for r in site.requests if r.startswith("/results?")][-1]
            check(sent == "/results?q=hi+there&s=first&go=Go", f"the form sent {sent}")
            wait_for(lambda: on_screen(s, RED, "results") == 0, 15, "the results page")

            # Back to it, fresh: tick the box by its label, then the button sends it.
            p.terminate()
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), url("/form")])
            wait_for(lambda: on_screen(s, RED, "form-again") > 1000, 30, "the form again")
            before = len(site.requests)
            mouse.click(*centre(s, CYAN, "label"))
            time.sleep(0.3)
            mouse.click(*centre(s, RED, "button"))
            wait_for(lambda: any(r.startswith("/results?") for r in site.requests[before:]), 15, "the button to send the form")
            sent = [r for r in site.requests[before:] if r.startswith("/results?")][-1]
            check(sent == "/results?q=&agree=on&s=first&go=Go", f"the form sent {sent}")

            # A POST form: its body reaches the site, and the redirect after it is followed.
            p.terminate()
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), url("/form")])
            # Its own field too: the green alone could still be the last page going away.
            wait_for(lambda: on_screen(s, GREEN, "post-form") > 1000 and on_screen(s, BLUE, "msg") > 1000, 30, "the form a third time")
            mouse.click(*centre(s, BLUE, "msg"))
            time.sleep(0.3)
            type_text("x y&z")
            mouse.click(*centre(s, GREEN, "send"))
            wait_for(lambda: site.posts, 15, "the POST")
            path, kind, body = site.posts[-1]
            check(path == "/send" and kind == "application/x-www-form-urlencoded" and body == "msg=x+y%26z",
                  f"the POST was {site.posts[-1]}")
            wait_for(lambda: "/thanks" in site.requests, 15, "the redirect after the POST")
            check("Capsicum sandbox active" in s.read_log("xwebview"), "the browser isn't sandboxed")
            mouse.close()
            p.terminate()
    finally:
        if keys:
            keys.close()
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def centre_of(s, colour, tag):
    """Where on screen `colour` is: the middle of everything that colour."""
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
    return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2


def s_webcookies(work):
    """Cookies: a site's cookie comes back to it on the next page and with its own files,
    is kept on disk where only the user can read it, and isn't sent with a file another
    site's page loads (no third-party tracking)."""
    GREEN, RED = (40, 200, 40), (220, 40, 40)
    page = lambda colour, more="": f"<!doctype html><title>t</title><body style='margin:0;background:rgb({colour})'>{more}".encode()
    site = FakeWebServer(
        extra={"/login": ("text/html", page("40,200,40"))},
        set_cookies={"/login": ["sid=abc123; Path=/; Max-Age=3600", "temp=1; Path=/"]},
        by_cookie={"/me": ("sid=abc123", page("40,200,40", "<img src=/own.png>"), page("220,40,40"))},
    )
    local = lambda path: f"http://localhost:{site.port}{path}"
    other = lambda path: f"http://127.0.0.1:{site.port}{path}"
    # Another site (127.0.0.1 isn't localhost) whose page loads a file from the first.
    site.pages["/elsewhere"] = ("text/html", page("40,40,220", f"<img src='{local('/track.png')}'>"))
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webcookies") as s:
            s.shell()
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), local("/login")])
            wait_for(lambda: on_screen(s, GREEN, "login") > 1000, 30, "the sign-in page")
            p.terminate()
            wait_for(lambda: on_screen(s, GREEN, "login-gone") < 100, 10, "the sign-in window to close")
            # The next page on that site gets it back, and so does the page's own image.
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), local("/me")])
            wait_for(lambda: any(path == "/me" for path, _ in site.cookies), 30, "the next page to be asked for")
            wait_for(lambda: on_screen(s, GREEN, "me") > 1000 or on_screen(s, RED, "me-red") > 1000, 30, "the next page")
            check(on_screen(s, GREEN, "me-check") > 1000, f"the cookie didn't come back: {site.cookies}")
            wait_for(lambda: any(path == "/own.png" for path, _ in site.cookies), 15, "the page's own image")
            own = [c for path, c in site.cookies if path == "/own.png"][-1]
            check("sid=abc123" in own and "temp=1" in own, f"the site's own image went without its cookies: {own!r}")
            p.terminate()
            # Another site's page loading a file from it: no cookie goes along.
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), other("/elsewhere")])
            wait_for(lambda: any(path == "/track.png" for path, _ in site.cookies), 30, "the other site's page to load the file")
            tracked = [c for path, c in site.cookies if path == "/track.png"][-1]
            check("sid" not in tracked, f"a cookie went to a third party: {tracked!r}")
            p.terminate()
            # A redirect within the site keeps its cookies (xfetch follows those itself).
            site.redirects["/home"] = "/me"
            asked = len(site.cookies)
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), local("/home")])
            wait_for(lambda: any(path == "/me" for path, _ in site.cookies[asked:]), 30, "the redirect to be followed")
            sent = [c for path, c in site.cookies[asked:] if path == "/me"][-1]
            check("sid=abc123" in sent, f"a redirect within the site lost its cookies: {sent!r}")
            p.terminate()
            # One from another site doesn't: that process is the other site's, and what the
            # first site shows its user mustn't come back to it.
            site.redirects["/hop"] = local("/me")
            asked = len(site.cookies)
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), other("/hop")])
            wait_for(lambda: any(path == "/me" for path, _ in site.cookies[asked:]), 30, "the other site's redirect to be followed")
            sent = [c for path, c in site.cookies[asked:] if path == "/me"][0]
            check("sid" not in sent, f"another site's redirect carried this site's cookie: {sent!r}")
            # ...and the page goes on in a process of the site's own, in the same window,
            # which does send them; the first process ends.
            wait_for(lambda: any(path == "/me" and "sid=abc123" in c for path, c in site.cookies[asked:]), 30,
                     "the site's own process to ask for its page")
            wait_for(lambda: p.poll() is not None, 15, "the first process to end")
            wait_for(lambda: on_screen(s, GREEN, "handed-off") > 1000, 30, "the signed-in page in the new process")
            # A link to another site, the same way: 127.0.0.1's page in a new process.
            YELLOW, BLUE = (230, 200, 40), (40, 40, 220)
            site.pages["/to-other"] = ("text/html", page("240,240,240", f"<a href='{other('/elsewhere')}' style='display:block;width:300px;height:200px;background:rgb(230,200,40)'></a>"))
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), local("/to-other")])
            wait_for(lambda: on_screen(s, YELLOW, "link") > 1000, 30, "the page with the link")
            Pointer().click(*centre_of(s, YELLOW, "link-at"))
            wait_for(lambda: p.poll() is not None, 30, "the first process to hand the link on and end")
            wait_for(lambda: on_screen(s, BLUE, "other-site") > 1000, 30, "the other site's page in its own process")
            # Kept on disk, for the user alone.
            jar = os.path.join(s.home, ".local", "share", "freebsdx", "cookies.txt")
            wait_for(lambda: os.path.exists(jar) and "abc123" in open(jar).read(), 15, "the cookie to be written down")
            check(oct(os.stat(jar).st_mode & 0o777) == "0o600", f"the cookie file is {oct(os.stat(jar).st_mode & 0o777)}")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_webscript(work):
    """A page's own JavaScript runs on our engine, sandboxed: a module (through an import
    map, with an async generator and await) builds part of the page as a custom element
    drawn in its shadow root, a click listener
    recolours a button, a timer fires and fetches JSON whose date a Date reads (and PUTs
    with a header of its own, reading the reply's headers back), typing
    raises input events that regular expressions check, and a submit listener cancels
    the form's sending."""
    RED, GREEN, BLUE, PURPLE, YELLOW, ORANGE, CYAN = (220, 40, 40), (40, 200, 40), (40, 40, 220), (160, 40, 200), (250, 200, 0), (255, 120, 0), (0, 200, 200)
    TEAL, LIME = (0, 90, 100), (160, 255, 30)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    page = f"""<!doctype html><title>Script</title><body style="margin:0;background:rgb(240,240,240)">
        <div id=made></div>
        <button id=b style="display:block;width:300px;height:60px;border:0;margin:10px;background:{rgb(RED)}"></button>
        <div id=later style="width:300px;height:50px;margin:10px;background:rgb(240,240,240)"></div>
        <form id=f action=/never><input name=q id=q style="display:block;width:300px;height:40px;border:0;margin:10px;background:{rgb(YELLOW)}"></form>
        <script type=importmap>{{"imports": {{"blocks": "/blocks.js"}}}}</script>
        <script type=module>
            import {{ block }} from 'blocks';
            async function* colours() {{ yield await new Promise(r => setTimeout(() => r('{rgb(GREEN)}'), 50)); }}
            for await (const c of colours()) document.getElementById('made').appendChild(block(c));
        </script>
        <script src=/app.js></script>""".encode()
    blocks = b"""
        // A custom element that draws itself in a shadow root, styled from inside it.
        class ColourBlock extends HTMLElement {
            static observedAttributes = ['colour'];
            constructor() { super(); this.attachShadow({mode: 'open'}); }
            attributeChangedCallback() { this.render(); }
            connectedCallback() { this.render(); }
            render() {
                this.shadowRoot.innerHTML = '<style>:host { display: block } div { width: 300px; height: 60px; margin: 10px; background: ' +
                    this.getAttribute('colour') + ' }</style><div></div>';
            }
        }
        customElements.define('colour-block', ColourBlock);
        export function block(colour) {
            const b = document.createElement('colour-block');
            b.setAttribute('colour', colour);
            return b;
        }
    """
    app = f"""
        document.getElementById('b').addEventListener('click', e => {{ e.target.style.background = '{rgb(BLUE)}'; }});
        setTimeout(async () => {{
            const data = await (await fetch('/data.json')).json();
            const put = await fetch('/echo', {{method: 'PUT', headers: {{'X-Token': 'tk'}}, body: 'hi'}});
            const echoed = await put.text();
            if (new Date(data.when).getUTCFullYear() === 2026 && new Uint8Array(data.bytes).reduce((a, b) => a + b) === 6 &&
                echoed === 'PUT:tk:hi' && put.headers.get('X-Reply') === 'yes')
                document.getElementById('later').style.background = '{rgb(PURPLE)}';
        }}, 300);
        document.getElementById('q').addEventListener('input', e => {{
            // Checked with regular expressions, as pages check what's typed.
            const v = e.target.value;
            if (/^h[aeiou]$/i.test(v) && v.replace(/(h)(\\w)/, '$2$1') === 'ih' && 'a-b_c'.split(/[-_]/).length === 3)
                document.getElementById('later').style.background = '{rgb(ORANGE)}';
        }});
        document.getElementById('f').addEventListener('submit', e => {{
            e.preventDefault();
            document.body.style.background = '{rgb(CYAN)}';
        }});
    """.encode()
    data = b'{"when": "2026-11-08T12:00:00Z", "bytes": [1, 2, 3]}'
    site = FakeWebServer(extra={"/script": ("text/html", page), "/app.js": ("text/javascript", app), "/blocks.js": ("text/javascript", blocks),
                                "/data.json": ("application/json", data)}, delays={"/ad.js": 8})
    url = lambda path: f"http://127.0.0.1:{site.port}{path}"

    def centre(s, colour, tag):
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
        return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2

    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webscript") as s:
            s.shell()
            keys = connect()
            def press(code, ch=0):
                for state in (1, 0):
                    keys.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, 0, ch)))
                    time.sleep(0.05)
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), url("/script")])
            # The module built a block of its own.
            wait_for(lambda: on_screen(s, GREEN, "made") > 1000, 30, "the block the module made")
            check("/blocks.js" in site.requests, "the module's import (through the import map) wasn't fetched")
            check("Capsicum sandbox active" in s.read_log("xwebview"), "the browser isn't sandboxed")
            check("/app.js" in site.requests, "the external script wasn't fetched")
            # Its timer fires, fetches the JSON, and reads it.
            wait_for(lambda: on_screen(s, PURPLE, "timer") > 1000, 15, "the colour the timer's fetch sets")
            check("/data.json" in site.requests, "the script's fetch didn't reach the server")
            check("PUT /echo" in site.requests, "the script's PUT with its own header didn't reach the server")
            # A click reaches its listener.
            mouse = Pointer()
            mouse.click(*centre(s, RED, "button"))
            wait_for(lambda: on_screen(s, BLUE, "clicked") > 1000 and on_screen(s, RED, "clicked-red") < 100, 10, "the click listener's colour")
            # Typing raises input events.
            mouse.click(*centre(s, YELLOW, "field"))
            time.sleep(0.3)
            press(30, ord("h"))
            press(30, ord("i"))
            wait_for(lambda: on_screen(s, ORANGE, "typed") > 1000, 10, "the input listener's colour")
            # Enter submits; the listener cancels it, so nothing is sent.
            press(28)
            wait_for(lambda: on_screen(s, CYAN, "submit") > 10000, 10, "the submit listener's colour")
            time.sleep(1)
            check(not any(r.startswith("/never") for r in site.requests), f"a cancelled form was sent: {site.requests}")
            mouse.close()
            keys.close()
            p.terminate()
            # A picture a script names is fetched while the script runs on, not after.
            site.pages["/busy"] = ("text/html", b"""<!doctype html><title>Busy</title><body><script>
                const img = document.createElement('img'); img.src = '/dot.png?early'; document.body.append(img);
                const until = Date.now() + 2000; while (Date.now() < until);
                fetch('/data.json?after');</script>""")
            s.start("busy", [os.path.join(OUT, "xwebview"), url("/busy")])
            wait_for(lambda: "/data.json?after" in site.requests, 30, "the busy page's fetch")
            check("/dot.png?early" in site.requests[:site.requests.index("/data.json?after")], "a picture waited for the script that named it")
            # An async script that's slow to come holds nothing up, and runs when it's here.
            site.pages["/ads"] = ("text/html", f"""<!doctype html><title>Ads</title><body style="margin:0"><script async src=/ad.js></script>
                <div style="height:300px;background:{rgb(TEAL)}"></div><script>fetch('/data.json?own');</script>""".encode())
            site.pages["/ad.js"] = ("text/javascript", f"document.body.style.background = '{rgb(LIME)}';".encode())
            s.start("ads", [os.path.join(OUT, "xwebview"), url("/ads")])
            wait_for(lambda: on_screen(s, TEAL, "ads") > 1000, 30, "the page with a slow async script")
            wait_for(lambda: "/data.json?own" in site.requests, 10, "its own script")
            check(on_screen(s, LIME, "ads-early") < 100, "the page waited for an async script")
            wait_for(lambda: on_screen(s, LIME, "ads-late") > 1000, 20, "what the async script does")
            # Its own scripts run in order as they come: a slow one holds up only what follows.
            site.pages["/turns"] = ("text/html", f"""<!doctype html><title>Turns</title><body style="margin:0">
                <script>document.body.style.background = '{rgb(TEAL)}';</script><script defer src=/ad.js></script>
                <script defer src=/last.js></script><script>fetch('/data.json?first');</script>""".encode())
            site.pages["/last.js"] = ("text/javascript", f"if (document.body.style.background.includes('{LIME[0]}')) fetch('/data.json?last');".encode())
            s.start("turns", [os.path.join(OUT, "xwebview"), url("/turns")])
            wait_for(lambda: "/data.json?first" in site.requests, 30, "the script before the slow one")
            check("/data.json?last" not in site.requests, "a script didn't wait its turn")
            wait_for(lambda: "/data.json?last" in site.requests, 20, "the script after the slow one, in its turn")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_webfont(work):
    """A page's own fonts come through the sandbox: text shows at once in another font, then
    takes the web font's shape when it arrives. Only what the text needs is fetched, a bad
    source falls through to the next, and a page doesn't get another page's fonts."""
    RED, BLUE, TEAL = (220, 40, 40), (40, 40, 220), (20, 180, 180)
    fonts = os.path.join(work, "webfonts")
    subprocess.run([sys.executable, "-I", os.path.join(ROOT, "sdk/xweb/tests/make_webfonts.py"), fonts], check=True)
    read = lambda name: open(os.path.join(fonts, name), "rb").read()
    inline = base64.b64encode(read("serif.woff")).decode()
    rules = """@font-face{font-family:Web;src:url(/broken.woff2) format("woff2"),url(/mono.woff) format("woff")}
        @font-face{font-family:Web;src:url(/hangul.woff);unicode-range:U+AC00-D7A3}
        @font-face{font-family:Hidden;src:url(/hidden.woff)}
        @font-face{font-family:Unused;src:url(/unused.woff)}
        @font-face{font-family:Inline;src:url(data:font/woff;base64,%s)}""" % inline
    style = "body{margin:0;background:rgb(240,240,240);font:40px sans-serif}div{display:block;width:max-content;color:white}"
    page = lambda link: f"""<!doctype html><title>Fonts</title><style>{rules}{style}</style>
        <div id=a style="background:rgb(220,40,40);font-family:Web,sans-serif">MMMMMMMM</div>
        <div id=b style="background:rgb(40,40,220);font-family:Inline,sans-serif">MMMMMMMM</div>
        <div style="display:none;font-family:Hidden">not shown</div>
        <a href={link} style="display:block;width:300px;height:80px;background:rgb(20,180,180)"></a>""".encode()
    plain = f"""<!doctype html><title>Plain</title><style>{style}</style>
        <div style="background:rgb(220,40,40);font-family:Web,sans-serif">MMMMMMMM</div>""".encode()
    site = FakeWebServer(
        extra={
            "/fonts": ("text/html", page("/again")),
            "/again": ("text/html", page("/plain-page")),
            "/plain-page": ("text/html", plain),
            "/broken.woff2": ("font/woff2", b"this is not a font at all"),
            "/mono.woff": ("font/woff", read("mono-bold.woff")),
        },
        delays={"/mono.woff": 4 * TIME_SCALE},
    )
    url = lambda path: f"http://127.0.0.1:{site.port}{path}"

    # What layout says those lines should measure, with the fonts as plain files.
    probe = os.path.join(fonts, "probe.html")
    with open(probe, "w") as f:
        f.write(f"""<!doctype html><style>@font-face{{font-family:Web;src:url(mono-bold.woff)}}
            @font-face{{font-family:Inline;src:url(serif.woff)}}{style}</style>
            <div style="font-family:Web">MMMMMMMM</div><div style="font-family:Inline">MMMMMMMM</div>""")
    tool = subprocess.run([os.path.join(OUT, "sdk/xweb/xweb_layout"), probe, "800", "600"], capture_output=True, text=True, check=True).stdout
    widths = [float(line.split()[3]) for line in tool.splitlines() if line.startswith("div ")]
    check(len(widths) == 2 and abs(widths[0] - widths[1]) > 20, f"the two test fonts aren't different enough: {widths}")
    want_mono, want_serif = widths
    # Eight letters of a font whose every letter is 0.6em: a fallback wouldn't come to this.
    check(abs(want_mono - 8 * 0.6 * 40) < 2, f"the font didn't load: {want_mono} wide")

    def extent(s, rgb, tag):
        """How wide a colour runs on screen, and how many pixels inside it aren't that colour."""
        on_screen(s, rgb, tag)
        parts = open(os.path.join(s.logs, tag + ".ppm"), "rb").read().split(b"\n", 3)
        w, h = map(int, parts[1].split())
        data = parts[3]
        near = lambda x, y, c: all(abs(data[(y * w + x) * 3 + i] - c[i]) < 8 for i in range(3))
        xs, ys = [], []
        for y in range(0, h, 2):
            for x in range(0, w):
                if near(x, y, rgb):
                    xs.append(x)
                    ys.append(y)
        if not xs:
            return 0, 0
        lit = 0
        for y in range(min(ys), max(ys) + 1):
            for x in range(min(xs), max(xs) + 1):
                if all(data[(y * w + x) * 3 + i] > 200 for i in range(3)):
                    lit += 1
        return max(xs) - min(xs) + 1, lit

    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webfont") as s:
            s.shell()
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), url("/fonts")])
            wait_for(lambda: on_screen(s, RED, "first") > 1000, 30, "the page")
            check("Capsicum sandbox active" in s.read_log("xwebview"), "the browser isn't sandboxed")

            # The font is still on its way: the text is up in another one.
            early, early_lit = extent(s, RED, "early")
            check(abs(early - want_mono) > 10, f"the line is already {early} wide with the font still on its way")
            check(early_lit > 200, f"no text showing while the font loads ({early_lit} pixels)")
            # The one in the stylesheet itself is decoded at once, and it isn't the fallback.
            wait_for(lambda: abs(extent(s, BLUE, "inline")[0] - want_serif) < 4, 15, f"the inline font: want {want_serif} wide")
            # Then it arrives, and the page reflows and draws with it.
            wait_for(lambda: abs(extent(s, RED, "swap")[0] - want_mono) < 4, 30, f"the font to arrive: want {want_mono} wide")
            late_lit = extent(s, RED, "late")[1]
            check(late_lit > 200, f"the web font drew nothing ({late_lit} pixels)")
            check(late_lit != early_lit, "the text looks the same in both fonts")

            check("/broken.woff2" in site.requests, f"the first source wasn't tried: {site.requests}")
            check(site.requests.index("/broken.woff2") < site.requests.index("/mono.woff"), f"sources out of order: {site.requests}")
            for name in ("/hangul.woff", "/hidden.woff", "/unused.woff"):
                check(name not in site.requests, f"{name} was fetched with no text needing it")

            # The next page using it doesn't fetch it again, and has it from its first frame.
            def aim():
                on_screen(s, TEAL, "aim")
                parts = open(os.path.join(s.logs, "aim.ppm"), "rb").read().split(b"\n", 3)
                w, h = map(int, parts[1].split())
                xs, ys = [], []
                for y in range(0, h, 2):
                    row = parts[3][y * w * 3:(y + 1) * w * 3]
                    for x in range(0, w, 2):
                        if all(abs(row[x * 3 + i] - TEAL[i]) < 8 for i in range(3)):
                            xs.append(x)
                            ys.append(y)
                check(xs, "no link to click")
                return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2

            mouse = Pointer()
            time.sleep(0.5)
            mouse.click(*aim())
            wait_for(lambda: "/again" in site.requests, 15, "the link to the second page")
            wait_for(lambda: abs(extent(s, RED, "again")[0] - want_mono) < 4 and on_screen(s, TEAL, "again-teal") > 1000, 15, "the second page in the font")
            check(site.requests.count("/mono.woff") == 1, f"a font was fetched twice: {site.requests}")

            # A page that didn't ask for it doesn't get it, whatever it calls its fonts.
            time.sleep(0.5)
            mouse.click(*aim())
            wait_for(lambda: "/plain-page" in site.requests, 15, "the link to the third page")
            wait_for(lambda: on_screen(s, TEAL, "gone-teal") == 0 and on_screen(s, RED, "plain") > 1000, 15, "the third page")
            plain_w = extent(s, RED, "plain-w")[0]
            check(abs(plain_w - want_mono) > 10, f"a page got another page's font: {plain_w} wide")
            check(abs(plain_w - early) < 4, f"the third page's fallback is {plain_w} wide, not {early}")
            mouse.close()
            p.terminate()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_webnav(work):
    """Our web engine browses: pages, stylesheets and images come through the sandbox's
    broker, links and redirects are followed, history and the address bar work. Nothing
    can reach this machine's own services unless a test asks, and nobody else may browse."""
    RED, BLUE, GREEN, ORANGE = (220, 40, 40), (40, 40, 220), (40, 200, 40), (230, 130, 20)
    PURPLE, TEAL, PINK = (140, 40, 180), (20, 180, 180), (200, 40, 160)
    site = FakeWebServer()
    url = lambda path: f"http://127.0.0.1:{site.port}{path}"
    SCAN = dict(zip("abcdefghijklmnopqrstuvwxyz", [30, 48, 46, 32, 18, 33, 34, 35, 23, 36, 37, 38, 50, 49, 24, 25, 16, 19, 31, 20, 22, 47, 17, 45, 21, 44]))
    try:
        # Unless told otherwise, a page can't reach this machine.
        with Session(work, "webnav-private") as s:
            s.shell()
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), url("/first")])
            wait_for(lambda: "Capsicum sandbox active" in s.read_log("xwebview"), 20, "the browser to enter its sandbox")
            time.sleep(4 * TIME_SCALE)
            check(on_screen(s, RED, "private") == 0, "a page was fetched from this machine")
            check(not site.requests, f"the local server was reached: {site.requests}")
            # And nobody but the browser may ask for the web at all.
            payload = struct.pack("<I", 1) + url("/first").encode().ljust(252, b"\0")
            reply = call("com.freebsdx.Fetch", 0x01, payload)
            check(reply is not None and struct.unpack("<i", reply[44:48])[0] == 1, "another client was allowed to browse")
            payload = struct.pack("<I", 0) + url("/first").encode().ljust(252, b"\0")
            reply = call("com.freebsdx.Fetch", 0x01, payload)
            check(reply is not None and struct.unpack("<i", reply[44:48])[0] == 1, "another client fetched an unlisted host")
            check(not site.requests, f"the local server was reached by a client: {site.requests}")
            p.terminate()

        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webnav") as s:
            s.shell()
            p = s.start("xwebview", [os.path.join(OUT, "xwebview"), url("/first")])
            wait_for(lambda: on_screen(s, RED, "first") > 1000, 30, "the first page")
            wait_for(lambda: on_screen(s, GREEN, "image") > 500, 20, "its image")
            check(on_screen(s, ORANGE, "linked") > 500, "its stylesheet didn't apply")
            check(on_screen(s, (250, 240, 100), "long") > 300, "the stylesheet with a long address didn't apply")
            check(site.requests[:1] == ["/first"], f"odd requests: {site.requests}")
            check("Capsicum sandbox active" in s.read_log("xwebview"), "the browser isn't sandboxed")

            keys = connect()
            def press(code, ch=0, mods=0):
                for state in (1, 0):
                    keys.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, mods, ch)))
                    time.sleep(0.06)

            def spot(rgb, tag):
                """Somewhere in the middle of a colour's pixels."""
                on_screen(s, rgb, tag)
                parts = open(os.path.join(s.logs, tag + ".ppm"), "rb").read().split(b"\n", 3)
                w, h = map(int, parts[1].split())
                xs, ys = [], []
                for y in range(0, h, 2):
                    row = parts[3][y * w * 3:(y + 1) * w * 3]
                    for x in range(0, w, 2):
                        if all(abs(row[x * 3 + i] - rgb[i]) < 8 for i in range(3)):
                            xs.append(x)
                            ys.append(y)
                check(xs, f"no {rgb} on screen to click")
                return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2

            # A link. Clicking it has to find the right place on the page, settled.
            time.sleep(0.5)
            mouse = Pointer()
            mouse.click(*spot(RED, "aim"))
            wait_for(lambda: on_screen(s, BLUE, "second") > 1000, 15, "the link to the second page")
            check(on_screen(s, RED, "second-red") == 0, "the old page is still showing")

            # History, by keyboard
            press(105, 0, 4)   # Alt+Left
            wait_for(lambda: on_screen(s, RED, "back") > 1000, 15, "Back to the first page")
            press(106, 0, 4)   # Alt+Right
            wait_for(lambda: on_screen(s, BLUE, "forward") > 1000, 15, "Forward to the second page")

            # A redirect, then a link within the page.
            mouse.click(*spot(BLUE, "aim2"))
            wait_for(lambda: on_screen(s, PURPLE, "third") > 1000, 15, "the redirect to the third page")
            check("/moved" in site.requests and "/third" in site.requests, f"odd requests: {site.requests}")
            check(on_screen(s, TEAL, "not-yet") == 0, "the far box shows before following #far")
            before = len(site.requests)
            mouse.click(*spot(PURPLE, "aim3"))
            wait_for(lambda: on_screen(s, TEAL, "fragment") > 1000, 15, "the in-page link to scroll")
            check(len(site.requests) == before, "an in-page link fetched something")
            mouse.close()

            # A page that isn't there still shows what the site sent, and typing an address
            # takes us there: Ctrl+L selects what's in the field, so typing replaces it.
            press(SCAN["l"], ord("l"), 2)
            time.sleep(0.2)
            for c in url("/nothing"):
                press(SCAN.get(c, 2), ord(c))
            press(28, 13)
            wait_for(lambda: on_screen(s, PINK, "notfound") > 1000, 15, "the typed address's 404 page")
            check("/nothing" in site.requests, f"odd requests: {site.requests}")

            keys.close()
            p.terminate()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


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
        s.settimeout(3.0 * TIME_SCALE)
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
            s.settimeout(0.4 * TIME_SCALE)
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
        B, N, W, D = ("com.freebsdx.Bookmarks", "com.freebsdx.Notes", "com.freebsdx.Weather", "com.freebsdx.Disk")
        for title, url in ((b"One", b"http://one/"), (b"Two", b"http://two/")):
            one(B, 1, title.ljust(60, b"\0") + url, "bookmarks add", shell=True)
        p0 = one(B, 3, struct.pack("<I", 0), "bookmarks list", shell=True)
        p1 = one(B, 3, struct.pack("<I", 1), "bookmarks list page 1", shell=True)
        p2 = one(B, 3, struct.pack("<I", 2), "bookmarks list past the end", shell=True)
        # Only the shell uses Bookmarks: closed to apps (xbus_policy.h).
        if call(B, 3, struct.pack("<I", 0)) is not None:
            problems.append("bookmarks: answered an app")
        def bm(p):
            return struct.unpack("<4I", p[:16]) + (p[16:76].split(b"\0")[0],)
        if bm(p0) != (0, 2, 1, 1, b"One") or bm(p1) != (1, 2, 1, 0, b"Two") or bm(p2)[2] != 0:
            problems.append(f"bookmarks: pages read {bm(p0)} {bm(p1)} {bm(p2)}")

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


def folders_in(path):
    """How many folders the picker lists before the files (folders first; not the hidden ones)."""
    return sum(1 for n in os.listdir(path) if not n.startswith(".") and os.path.isdir(os.path.join(path, n)))


def s_media(work):
    """What the media apps open really shows and plays, opened at launch and,
    inside the sandbox, through the picker: right colours, moving time, readable
    errors."""
    problems = []
    RED, GREEN = (224, 32, 32), (40, 200, 40)

    def pick(d, index, again=False):
        # Open… is first in the tab order (and keeps the focus after a pick); in the
        # picker, Tab * (index + 1) reaches a file, Enter selects it, Enter opens it.
        if not again:
            d.tab()
        d.enter()
        time.sleep(1.2 * TIME_SCALE)
        for _ in range(index + folders_in(d.s.home) + 1):   # (the Desktop folder, #39)
            d.tab()
        d.enter()
        d.enter()
        time.sleep(1.2 * TIME_SCALE)

    def clock(d):
        # "m:ss" values on screen, each as seconds.
        return [int(m) * 60 + int(ss) for t in d.texts() for m, ss in re.findall(r"(\d+):(\d\d)", t)]

    def advancing(d, what, longest):
        # Its position, the shortest time shown once a total is on screen, moves on.
        start = min(clock(d), default=None)
        time.sleep(3.0 * TIME_SCALE)
        now = min(clock(d), default=None)
        if start is None or now is None or now <= start or now >= longest:
            problems.append(f"{what}: the time doesn't advance ({start} then {now}): {d.texts()[:10]}")

    with Session(work, "media") as s:
        s.shell()
        home = s.home
        def fixture(name):
            return os.path.join(home, name)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0xE02020:s=320x240:d=0.1",
                        "-frames:v", "1", fixture("a_red.jpg")], check=True)
        write_png(fixture("b_green.png"), 160, 160, GREEN)   # (shown at its size, #25; every 4th pixel counted)
        with open(fixture("c_junk.jpg"), "wb") as f:
            f.write(b"this is not a picture")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=60:size=160x120:rate=5",
                        "-pix_fmt", "yuv420p", fixture("clip.mp4")], check=True)
        with open(fixture("doc.pdf"), "wb") as f:
            f.write(b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
                    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 400 300]>>endobj\ntrailer<</Root 1 0 R>>\n")
        with wave.open(fixture("tone.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\0\0" * 8000 * 60)

        def titled():
            return (re.findall(r"(?:Image|PDF) Viewer — ([^\n\"']+?\.(?:png|jpg|pdf))", s.read_log("compositor")) or [""])[-1]

        # Image Viewer, started on a JPEG: the picture, then its folder through
        # what it was allowed to keep.
        d = AppDriver(s, "imageviewer", "--open", fixture("a_red.jpg"))
        if on_screen(s, RED, "jpeg") < 5000:
            problems.append("viewer: a red JPEG isn't red on screen")
        if on_screen(s, (RED[2], RED[1], RED[0]), "jpeg") > 500:
            problems.append("viewer: red and blue are swapped")
        d.key(106)                  # Right: the next one in the folder
        time.sleep(1.0 * TIME_SCALE)
        if titled() != "b_green.png" or on_screen(s, GREEN, "next") < 5000:
            problems.append(f"viewer: next file in the folder doesn't show: {d.texts()[:6]}")
        d.key(106)
        time.sleep(1.0 * TIME_SCALE)
        if not any("Can't show c_junk.jpg" in t for t in d.texts()):
            problems.append(f"viewer: a damaged file gives no message: {d.texts()[:12]}")
        d.close()

        # The wheel zooms, about the pointer; the mouse drags what doesn't fit.
        two = os.path.join(work, "zoom", "two.png")      # (alone: the strip below shows its folder, #25)
        os.makedirs(os.path.dirname(two), exist_ok=True)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0xE02020:s=160x240:d=0.1",
                        "-f", "lavfi", "-i", "color=c=0x28C828:s=160x240:d=0.1", "-filter_complex", "hstack", "-frames:v", "1", two], check=True)
        d = AppDriver(s, "imageviewer", "--open", two)
        seen = lambda tag: (on_screen(s, RED, tag + "-r"), on_screen(s, GREEN, tag + "-g"))
        r0, g0 = seen("two")
        mouse = Pointer()
        mouse.wheel(960, 520, -WHEEL_NOTCH, 4)
        r1, g1 = seen("zoomed")
        if not (r1 > r0 * 1.1 and g1 > g0 * 1.1 and abs(r1 - g1) < r1 * 0.1):
            problems.append(f"viewer: the wheel doesn't zoom: {r0},{g0} then {r1},{g1}")
        mouse.drag(960, 520, 200, 0)
        r2, g2 = seen("dragged")
        if not (r2 > r1 * 1.2 and g2 < g1 * 0.8):
            problems.append(f"viewer: a picture can't be dragged: {r1},{g1} then {r2},{g2}")
        mouse.wheel(960, 520, WHEEL_NOTCH, 12)
        r3, g3 = seen("small")
        if not (r3 < r0 / 2 and abs(r3 - g3) < r3 * 0.2):
            problems.append(f"viewer: zoomed out, it isn't small and in the middle: {r3},{g3}")
        mouse.close()
        d.close()

        # Started empty: only the picker can give it anything.
        d = AppDriver(s, "imageviewer")
        pick(d, 1)
        if titled() != "b_green.png" or on_screen(s, GREEN, "picked") < 5000:
            problems.append(f"viewer: a picked PNG doesn't show: {d.texts()[:6]}")
        pick(d, 0, again=True)
        if titled() != "a_red.jpg" or on_screen(s, RED, "picked2") < 5000:
            problems.append(f"viewer: a picked JPEG doesn't show: {d.texts()[:6]}")
        d.close()

        # Music: from the command line and added in the sandbox.
        d = AppDriver(s, "musicplayer", "--open", fixture("tone.wav"))
        advancing(d, "music from the command line", 60)
        d.close()
        d = AppDriver(s, "musicplayer")
        d.key(24, ctrl=True)                 # Ctrl+O: the picker (#24)
        time.sleep(1.2 * TIME_SCALE)
        for _ in range(5 + folders_in(s.home) + 1):
            d.tab()
        d.enter()
        d.enter()
        time.sleep(1.2 * TIME_SCALE)
        if "tone" not in d.texts():                  # (its name, playing: #24)
            problems.append(f"music: Add Files didn't add: {d.texts()[:8]}")
        advancing(d, "music added through the picker", 60)
        d.close()

        # Video.
        d = AppDriver(s, "videoplayer", "--open", fixture("clip.mp4"))
        advancing(d, "video from the command line", 60)
        d.close()
        d = MouseDriver(s, "videoplayer")
        d.press("Open…")                     # (no longer first in the tab order: #24)
        time.sleep(1.2 * TIME_SCALE)
        for _ in range(3 + folders_in(s.home) + 1):
            d.tab()
        d.enter()
        d.enter()
        time.sleep(1.2 * TIME_SCALE)
        if "clip.mp4" not in d.texts():
            problems.append(f"video: a picked file doesn't open: {d.texts()[:6]}")
        advancing(d, "video opened through the picker", 60)
        d.close()

        # PDF: opened in the sandbox. A blank page, drawn white, in a window of grey.
        def pick_by_mouse(d, index):           # (Open… isn't first in the tab order now: #25)
            d.press("Open…")
            time.sleep(1.2 * TIME_SCALE)
            for _ in range(index + folders_in(s.home) + 1):
                d.tab()
            d.enter()
            d.enter()
            time.sleep(1.2 * TIME_SCALE)
        d = MouseDriver(s, "pdfviewer")
        pick_by_mouse(d, 4)
        if titled() != "doc.pdf" or "1 / 1" not in d.texts():
            problems.append(f"pdf: a picked file doesn't open: {d.texts()[:6]}")
        if on_screen(s, (255, 255, 255), "pdf") < 3000:
            problems.append("pdf: no page on screen")
        pick_by_mouse(d, 2)
        if not any("isn't a readable PDF" in t for t in d.texts()) or "1 / 1" not in d.texts():
            problems.append(f"pdf: a bad file gives no message, or takes the good one away: {d.texts()[:6]}")
        d.close()

    check(not problems, "; ".join(problems))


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
        args = {"imageviewer": [png], "musicplayer": [wav]}
        denied, audited = [], 0
        for name, path in built_apps():
            trace = os.path.join(s.logs, name + ".ktrace")
            p = s.start(name, ["ktrace", "-f", trace, "-i", "-t", "cnp", path, *args.get(name, [])])
            try:
                wait_for(lambda: "Capsicum sandbox active" in s.read_log(name), 15, f"{name} to enter its sandbox")
            except Failed:
                if name != "gpudemo":     # draws through its own path, unsandboxed
                    denied.append(f"{name}: never entered its sandbox")
            time.sleep(2.0 * TIME_SCALE)
            try:
                os.killpg(p.pid, signal.SIGTERM)
                p.wait(5)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
            dump = subprocess.run(["kdump", "-f", trace, "-t", "cnp"], capture_output=True, text=True, errors="replace").stdout
            os.unlink(trace)
            inside, last = False, ""
            for line in dump.splitlines():
                if "CALL" in line and "cap_enter" in line:
                    inside = True
                m = re.search(r'NAMI\s+"(.*)"', line)
                if m:
                    last = m.group(1)
                elif inside and " CAP " in line and last not in probes and not any(h in last for h in harmless):
                    denied.append(f"{name}: {last or line.strip()}")
            audited += 1
        check(audited >= 20, f"only {audited} apps audited")
        check(not denied, f"refused by the sandbox: {sorted(set(denied))[:12]}")


class FakeMailServer:
    """Enough IMAP and SMTP for Mail: folders that keep what is done to them, one thread
    per connection, and a record of what it was told. With `tls`, wrapped in that
    certificate. `folders`: name -> [[uid, {flags}, message]]."""
    IMAP_PORT, IMAPS_PORT, SMTP_PORT = 11143, 11993, 11025
    USES = {"Sent Messages": "\\Sent", "Drafts": "\\Drafts", "Deleted Messages": "\\Trash", "Junk": "\\Junk"}

    def __init__(self, cert=None, inbox=None):
        self.logins, self.sent, self.told, self.socks, self.cert = [], [], [], [], cert
        self.lock = threading.Lock()
        self.folders = {name: [] for name in ("INBOX", "Sent Messages", "Drafts", "Deleted Messages", "Junk", "&vPStXA-")}
        for message in inbox if inbox is not None else [self.hello()]:
            self.put("INBOX", message)
        self.refuse_sending = False
        self.listen(self.IMAP_PORT, self.imap)
        self.listen(self.SMTP_PORT, self.smtp)
        if cert:
            self.listen(self.IMAPS_PORT, self.imap, tls=True)

    @staticmethod
    def hello():
        return (b"Date: Thu, 5 Nov 2026 01:00:00 +0900\r\nFrom: Ann <ann@example.com>\r\nTo: Me <me@example.com>\r\n"
                b"Subject: =?utf-8?B?7JWI64WV?= Hello from IMAP\r\nMessage-ID: <1@x>\r\n\r\nThe body of the message.\r\n")

    def put(self, folder, message, flags=()):
        box = self.folders[folder]
        uid = max([m[0] for m in box], default=6) + 1
        box.append([uid, set(flags), message])
        return uid

    def listen(self, port, handler, tls=False):
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(8)
        self.socks.append(srv)
        threading.Thread(target=self.accept, args=(srv, handler, tls), daemon=True).start()

    def accept(self, srv, handler, tls):
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(conn, handler, tls), daemon=True).start()

    def serve(self, conn, handler, tls):
        try:
            if tls:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(self.cert)
                conn = ctx.wrap_socket(conn, server_side=True)
            self.socks.append(conn)
            handler(conn, conn.makefile("rb"))
        except (OSError, ssl.SSLError, ValueError):
            pass
        finally:
            conn.close()

    @staticmethod
    def wanted(box, which, by_uid=True):
        """The messages "3:7,9" or "1:*" names."""
        out = []
        for part in which.split(","):
            lo, _, hi = part.partition(":")
            hi = hi or lo
            for at, m in enumerate(box):
                n = m[0] if by_uid else at + 1
                if int(lo) <= n and (hi == "*" or n <= int(hi)) and m not in out:
                    out.append(m)
        return out

    def imap(self, conn, lines):
        conn.sendall(b"* OK ready\r\n")
        name = None
        while True:
            raw = lines.readline()
            if not raw:
                return
            literals = []
            while (ask := re.search(rb"\{(\d+)\}\r\n$", raw)):
                conn.sendall(b"+ go on\r\n")
                literals.append(lines.read(int(ask[1])))
                raw = raw[:ask.start()] + b"\x00" + lines.readline()
            tag, _, rest = raw.decode("utf-8").strip().partition(" ")
            cmd = rest.split(" ")[0].upper()
            names = [a or b for a, b in re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', rest)]
            answer, how = [], "OK done"
            with self.lock:
                box = self.folders.get(name, [])
                if cmd not in ("CAPABILITY", "LOGIN", "NOOP"):
                    self.told.append(rest)
                if cmd == "CAPABILITY":
                    answer = ["* CAPABILITY IMAP4rev1 MOVE UIDPLUS SPECIAL-USE"]
                elif cmd == "LOGIN":
                    self.logins.append(rest)
                elif cmd == "NOOP":
                    pass
                elif cmd == "LIST":
                    answer = [f'* LIST ({self.USES.get(n, "")}) "/" "{n}"' for n in self.folders]
                elif cmd in ("SELECT", "STATUS", "CREATE", "APPEND") and cmd != "CREATE" and names[1] not in self.folders:
                    how = "NO [TRYCREATE] no such folder"
                elif cmd == "SELECT":
                    name = names[1]
                    answer = [f"* {len(self.folders[name])} EXISTS", "* OK [UIDVALIDITY 5] valid"]
                elif cmd == "STATUS":
                    n = sum("\\Seen" not in m[1] for m in self.folders[names[1]])
                    answer = [f'* STATUS "{names[1]}" (UNSEEN {n})']
                elif cmd == "CREATE":
                    self.folders.setdefault(names[1], [])
                elif cmd == "APPEND":
                    self.put(names[1], literals[0], {"\\Seen"} if "\\Seen" in rest else ())
                elif cmd == "STORE" or cmd == "UID" and names[1] == "STORE":
                    uid = cmd == "UID"
                    flag = re.search(r"\((.*)\)", rest)[1]
                    for m in self.wanted(box, names[2 if uid else 1], uid):
                        (m[1].add if "+FLAGS" in rest else m[1].discard)(flag)
                elif cmd == "EXPUNGE":
                    box[:] = [m for m in box if "\\Deleted" not in m[1]]
                elif cmd == "UID" and names[1] == "MOVE":
                    if names[3] not in self.folders:
                        how = "NO [TRYCREATE] no such folder"
                    else:
                        for m in self.wanted(box, names[2]):
                            box.remove(m)
                            self.put(names[3], m[2], m[1])
                elif cmd == "UID" and names[1] == "SEARCH":
                    found = [m for m in box if "\\Deleted" not in m[1]]
                    if "TEXT" in rest:
                        word = (literals[0].decode() if literals else names[-1]).lower()
                        found = [m for m in found if word in self.words(m[2])]
                    answer = ["* SEARCH" + "".join(f" {m[0]}" for m in found)]
                elif cmd == "UID" and names[1] == "FETCH":
                    out = b""
                    for m in self.wanted(box, names[2]):
                        out += f"* {box.index(m) + 1} FETCH (UID {m[0]} FLAGS ({' '.join(sorted(m[1]))})".encode()
                        if "BODYSTRUCTURE" in rest:
                            out += b' BODYSTRUCTURE (("TEXT" "PLAIN")' + (b'("IMAGE" "PNG" ("ATTACHMENT" NIL))' if b"attachment" in m[2] else b"") + b' "MIXED")'
                        if "HEADER.FIELDS" in rest:
                            head = m[2].split(b"\r\n\r\n")[0] + b"\r\n\r\n"
                            out += b" BODY[HEADER.FIELDS (DATE FROM)] {%d}\r\n" % len(head) + head
                        elif "BODY.PEEK[]" in rest:
                            out += b" BODY[] {%d}\r\n" % len(m[2]) + m[2]
                        out += b")\r\n"
                    conn.sendall(out)
                elif cmd == "LOGOUT":
                    conn.sendall(f"* BYE\r\n{tag} OK bye\r\n".encode())
                    return
                else:
                    how = "BAD no"
            conn.sendall("".join(line + "\r\n" for line in answer + [f"{tag} {how}"]).encode())

    @staticmethod
    def words(raw):
        message = email.message_from_bytes(raw, policy=email.policy.default)
        body = message.get_body(("plain", "html"))
        return f"{message['subject']} {message['from']} {body.get_content() if body else ''}".lower()

    def smtp(self, conn, lines):
        conn.sendall(b"220 ready\r\n")
        for raw in lines:
            cmd = raw.decode("latin-1").strip().upper()
            if cmd.startswith(("EHLO", "HELO")):
                conn.sendall(b"250 ok\r\n")
            elif cmd == "DATA":
                if self.refuse_sending:
                    conn.sendall(b"554 not today\r\n")
                    continue
                conn.sendall(b"354 go\r\n")
                body = b""
                for part in lines:
                    if part in (b".\r\n", b".\n"):
                        break
                    body += part
                self.sent.append(body.decode("latin-1"))
                conn.sendall(b"250 queued\r\n")
            elif cmd.startswith("QUIT"):
                conn.sendall(b"221 bye\r\n")
                return
            else:
                conn.sendall(b"250 ok\r\n")

    def close(self):
        for srv in self.socks:
            try:
                srv.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            srv.close()


def s_mail(work):
    """Mail works inside its sandbox: fetches and sends through the compositor's
    connections, verifies certificates, keeps accounts and messages, and says when
    it can't reach a server."""
    problems = []
    os.environ["FBX_TEST_CONNECT_PORTS"] = f"{FakeMailServer.IMAP_PORT},{FakeMailServer.IMAPS_PORT},{FakeMailServer.SMTP_PORT}"
    cert = os.path.join(work, "mail-cert.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost", "-keyout", cert, "-out", cert],
                   check=True, capture_output=True)

    def seed(s, imap_port, ssl_on=False):
        store = os.path.join(s.home, ".freebsdx-mail")
        os.makedirs(store, exist_ok=True)
        with open(os.path.join(store, "accounts"), "w") as f:
            f.write("\t".join(["me", "Me", "me@example.com", "localhost", str(imap_port), "1" if ssl_on else "0",
                               "localhost", str(FakeMailServer.SMTP_PORT), "0", "me", "secret"]) + "\n")
        return store

    def status(d):
        return " | ".join(d.texts())

    def wait_text(d, want, what):
        try:
            wait_for(lambda: want in status(d), 10, what)
        except Failed:
            problems.append(f"{what}: {status(d)[:300]}")

    try:
        with Session(work, "mail") as s:
            s.shell()
            server = FakeMailServer(cert)
            store = seed(s, FakeMailServer.IMAP_PORT)

            # Fetching: it starts with a sync.
            server.put("INBOX", b"Date: Fri, 6 Nov 2026 01:00:00 +0900\r\nFrom: Bora <bora@example.com>\r\nTo: me@example.com\r\nCc: dana@example.com\r\n"
                       b"Subject: A file\r\nMessage-ID: <2@x>\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=q\r\n\r\n--q\r\n"
                       b"Content-Type: text/html; charset=euc-kr\r\n\r\n<p>" + "토요일".encode("euc-kr") + b" <a href='https://example.org/x'>here</a></p>\r\n--q\r\n"
                       b"Content-Type: text/plain\r\nContent-Disposition: attachment; filename=\"notes.txt\"\r\n\r\nfrom the mail\r\n--q--\r\n")
            d = MouseDriver(s, "mail")
            wait_text(d, "안녕 Hello from IMAP", "a message from the server to be listed, its subject decoded")
            wait_text(d, "2 messages", "the count")
            wait_text(d, "Trash", "the server's folders")
            if not any("me" in login and "secret" in login for login in server.logins):
                problems.append(f"the server saw no login: {server.logins}")

            def box(name):
                with server.lock:
                    return {m[0]: set(m[1]) for m in server.folders[name]}

            def wait_server(what, is_so):
                try:
                    wait_for(is_so, 10, what)
                except Failed:
                    problems.append(f"{what}: {dict((n, box(n)) for n in server.folders)} {server.told[-4:]} {status(d)[:200]}")

            # Opened, it's read, here and there.
            d.press("안녕 Hello from IMAP")
            wait_text(d, "The body of the message.", "a clicked message to open")
            wait_server("the opened message to be marked read on the server", lambda: "\\Seen" in box("INBOX")[7])
            d.press("Mark unread")
            wait_server("it to be marked unread again", lambda: "\\Seen" not in box("INBOX")[7])
            kept = glob.glob(os.path.join(store, "me", "kept", "INBOX-*", "7.eml"))
            if not kept:
                problems.append("the message wasn't kept on disk")

            # A web page of a message, in an old Korean encoding, with a file.
            d.press("A file")
            wait_text(d, "토요일 here", "formatted mail to be shown as text")
            d.press("Open")
            wait_server("its file to be opened in an app", lambda: "[ui-dump]" in s.read_log("texteditor") or any("notes.txt" in line for line in s.read_log("compositor").splitlines()) or bool(glob.glob(os.path.join(store, "opened", "notes.txt"))))

            # Away and back: to the Trash, and emptied after asking.
            d.close()
            d = MouseDriver(s, "mail")
            wait_text(d, "A file", "the list")
            d.press("A file")
            wait_text(d, "토요일 here", "it to open from what was kept")
            d.press("Delete")
            wait_server("a deleted message to be in the Trash", lambda: list(box("INBOX")) == [7] and len(box("Deleted Messages")) == 1)
            d.press("Trash")
            wait_text(d, "Empty Trash", "the Trash")
            d.press("Empty Trash")
            wait_text(d, "gone for good", "the question before emptying")
            if len(box("Deleted Messages")) != 1:
                problems.append("the Trash was emptied before the answer")
            d.ptr.click(*[(d.ox + x + 5, d.oy + y + 6) for x, y, t in d.screen() if t == "Empty Trash"][-1])
            wait_server("the Trash to be emptied", lambda: not box("Deleted Messages"))
            d.close()

            # With the server gone: what it kept is there, and it says why it's stale.
            server.close()
            d = AppDriver(s, "mail")
            wait_text(d, "Sync failed", "a failed sync to say so")
            if "Hello from IMAP" not in status(d):
                problems.append(f"a failed sync hid the kept messages: {status(d)[:300]}")
            d.close()

            # Sending, with attachments picked in the sandbox. Refused, it's kept as a draft.
            server = FakeMailServer(cert)
            server.refuse_sending = True
            with open(os.path.join(s.home, "att.bin"), "wb") as f:
                f.write(b"attached bytes!")     # 15 bytes: base64 has no padding...
            with open(os.path.join(s.home, "att2.bin"), "wb") as f:
                f.write(b"attached bytes")      # ...and 14 has "="
            d = MouseDriver(s, "mail", "--open", "mailto:bob@example.com?subject=Greetings&attach=/etc/passwd")
            wait_text(d, "Hello from IMAP", "the sync behind the compose form")
            for index in (0, 1):
                d.press("Attach…")
                time.sleep(1.2 * TIME_SCALE)
                for _ in range(index + folders_in(s.home) + 1):
                    d.tab()
                d.enter()
                d.enter()
                time.sleep(1.2 * TIME_SCALE)
            if not ("att.bin  (15 bytes)" in d.texts() and "att2.bin  (14 bytes)" in d.texts()):
                problems.append(f"attachments weren't taken: {status(d)[:300]}")
            d.type("Hi Bob")
            wait_text(d, "Draft saved", "what's typed to be kept")
            d.press("Send ➤")
            wait_text(d, "Not sent", "a refused message to say so")
            d.close()
            server.refuse_sending = False
            d = MouseDriver(s, "mail")
            wait_text(d, "Hello from IMAP", "the sync")
            d.press("Drafts")
            wait_text(d, "Draft to bob@example.com", "the unsent message among the drafts")
            d.press("Draft to bob@example.com")
            wait_text(d, "att2.bin", "the draft to open with its files")
            d.press("Send ➤")
            wait_server("the message to be sent, with a copy in Sent", lambda: server.sent and len(box("Sent Messages")) == 1)
            mail = "".join(server.sent)
            for want in ("To: bob@example.com", "Subject: Greetings", "Message-ID: <", "Hi Bob",
                         'filename="att.bin"', "YXR0YWNoZWQgYnl0ZXMh", 'filename="att2.bin"', "YXR0YWNoZWQgYnl0ZXM="):
                if want not in mail:
                    problems.append(f"the server didn't get {want!r}: {mail[:400]!r}")
            if "root:" in mail or "passwd" in mail:
                problems.append("a link attached a file")
            if glob.glob(os.path.join(store, "me", "drafts", "*")):
                problems.append("the sent message is still a draft")
            d.close()
            server.close()

            # Certificates: a server this machine trusts, then one it doesn't.
            server = FakeMailServer(cert)
            shutil.rmtree(os.path.join(store, "me"))
            seed(s, FakeMailServer.IMAPS_PORT, ssl_on=True)
            os.environ["CURL_CA_BUNDLE"] = cert
            d = AppDriver(s, "mail")
            wait_text(d, "Hello from IMAP", "fetching over TLS from a trusted server")
            d.close()
            del os.environ["CURL_CA_BUNDLE"]
            d = AppDriver(s, "mail")
            wait_text(d, "Sync failed", "refusing a server with an untrusted certificate")
            d.close()
            server.close()

            # A port that isn't for mail: refused by the compositor, and it says so.
            seed(s, 8080)
            d = AppDriver(s, "mail")
            wait_text(d, "that port isn't allowed", "a port outside the mail ports to be refused")
            d.close()
            denied = [l for l in s.read_log("compositor").splitlines() if "DENIED: com.freebsdx.mail connecting" in l]
            if not denied:
                problems.append("the compositor logged no refusal")

            # Only Mail may ask at all.
            r = call("com.freebsdx.Fetch", 2, struct.pack("<HH252s", FakeMailServer.IMAP_PORT, 0, b"localhost"))
            if r is None or struct.unpack("<i", r[-256:-252])[0] != 1:
                problems.append("a client that isn't Mail wasn't refused a connection")

            # Set up by hand: written down, for next time, privately.
            shutil.rmtree(store)
            d = MouseDriver(s, "mail")
            d.press("+ Add Account")
            time.sleep(0.8 * TIME_SCALE)          # "Your name" has the keyboard
            for i, value in enumerate(("Me", "typed@example.com", "pw", "imap.example.com", "", "smtp.example.com", "", "typed")):
                if i:
                    d.tab()
                d.type(value)
            d.press("Add Account")
            time.sleep(1.0 * TIME_SCALE)
            accounts = os.path.join(store, "accounts")
            if not os.path.exists(accounts) or "typed@example.com" not in open(accounts).read():
                problems.append(f"the account wasn't saved: {status(d)[:300]}")
            elif os.stat(accounts).st_mode & 0o077:
                problems.append("the account file (it holds the password) is readable by others")
            d.close()
            d = AppDriver(s, "mail")
            if "typed@example.com" not in status(d):
                problems.append(f"the account was gone next time: {status(d)[:300]}")
            d.close()
    finally:
        os.environ.pop("FBX_TEST_CONNECT_PORTS", None)

    check(not problems, "; ".join(problems))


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
        # Wallpaper: the compositor decodes whatever file it's given
        got = lambda: Q(png, 252) in (call("com.freebsdx.Wallpaper", 0x02) or b"")
        refused("Wallpaper.Set", "com.freebsdx.Wallpaper", 0x01, Q(png, 252) + b"\0" * 4, got)
        refused("Wallpaper.SetWorkspace", "com.freebsdx.Wallpaper", 0x03,
                struct.pack("<I", 0) + struct.pack("<I", 0) + Q(png, 248), got)
        # Sizes of any directory
        refused("DiskUsage.Scan", "com.freebsdx.DiskUsage", 0x01, Q(ssh, 64) + b"\0" * 192)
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
        time.sleep(1.2 * TIME_SCALE)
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


def s_browser(work):
    """The Browser opens pages in our own engine, and hands one to Chromium when asked.
    Chromium is real, through the Wayland bridge on this compositor: it shows a page,
    the page gets the mouse and keyboard and keeps drawing, it fits the screen, and it
    asks only for what it was told to open."""
    engine = "/usr/local/bin/chrome"
    if not os.access(engine, os.X_OK):
        print("  (chromium isn't installed: only the missing-engine message is checked)")
    RED, GREEN, BLUE = (220, 40, 40), (40, 200, 40), (40, 40, 220)
    with Session(work, "browser", browser_engine=engine) as s:
        s.shell()
        # No engine: it says so, in a window.
        none = AppDriver(s, "browser", "chromium:/nonexistent.html", env={"FBX_BROWSER_ENGINE": "/nonexistent"})
        wait_for(lambda: any("isn't installed" in x for x in none.texts()), 10, "the missing-engine message")
        none.close()
        if not os.access(engine, os.X_OK):
            return

        page = os.path.join(s.home, "page.html")
        with open(page, "w") as f:
            f.write("""<!doctype html><title>Colour test</title>
<body style="margin:0;height:100vh;background:rgb(220,40,40)"><script>
addEventListener("mousedown", () => document.body.style.background = "rgb(40,200,40)");
addEventListener("keydown",   () => document.body.style.background = "rgb(40,40,220)");
</script>""")
        launch_with_file("com.freebsdx.browser", "chromium:" + page)
        wait_for(lambda: on_screen(s, RED, "page") > 5000, 60, "the page's pixels on screen")
        # A new profile leaves the window's buttons to the desktop.
        with open(os.path.join(s.home, ".config/chromium/Default/Preferences")) as f:
            check(re.search(r'"custom_chrome_frame":\s*false', f.read()), "Chromium draws its own close button")
        # The clicks below aim by this capture, so it has to show the window at rest,
        # not still animating open.
        size = [0]
        def settled():
            now = on_screen(s, RED, "page")
            same = now == size[0]
            size[0] = now
            return same
        wait_for(settled, 10, "the window to finish opening")

        # Frame timing goes to the bridge alone: anyone else would be woken every
        # frame, and could watch when other apps draw. (28 bytes is PresentFeedback.)
        spy = connect()
        spy.settimeout(0.2)
        heard, end = 0, time.time() + 1.5
        while time.time() < end:
            try:
                heard += len(spy.recv(4096)) == 28
            except socket.timeout:
                pass
        spy.close()
        check(not heard, f"an ordinary client was sent {heard} frame timings")

        # It fits: nothing of the window is lost below the screen's bottom edge.
        ppm = os.path.join(s.logs, "page.ppm")
        parts = open(ppm, "rb").read().split(b"\n", 3)
        w, h = map(int, parts[1].split())
        red_rows = [y for y in range(h) if any(
            abs(parts[3][(y * w + x) * 3] - 220) < 12 and abs(parts[3][(y * w + x) * 3 + 1] - 40) < 12
            for x in range(0, w, 16))]
        check(red_rows, "no page rows found")
        check(max(red_rows) < h - 40, f"the window runs under the taskbar (page reaches row {max(red_rows)} of {h})")
        cols = [x for x in range(w) if abs(parts[3][(red_rows[0] * w + x) * 3] - 220) < 12]
        mid_x, mid_y = (cols[0] + cols[-1]) // 2, (red_rows[0] + red_rows[-1]) // 2

        # The mouse and the keyboard reach the page, and it redraws for them.
        mouse = Pointer()
        mouse.click(mid_x, mid_y)
        mouse.close()
        wait_for(lambda: on_screen(s, GREEN, "clicked") > 5000, 15, "a click to reach the page")
        c = connect()
        for state in (1, 0):
            c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 30, state, 0, ord("a"))))
            time.sleep(0.1)
        c.close()
        wait_for(lambda: on_screen(s, BLUE, "typed") > 5000, 15, "a key to reach the page")

        # Its menu opens at its button, not across the window, and closing it (a popup
        # going away, which used to kill the bridge and every window with it) is safe.
        def blue_at(tag, x, y):
            on_screen(s, BLUE, tag)
            p = open(os.path.join(s.logs, tag + ".ppm"), "rb").read().split(b"\n", 3)
            r, g, b = p[3][(y * w + x) * 3:(y * w + x) * 3 + 3]
            return abs(r - 40) < 12 and abs(g - 40) < 12 and abs(b - 220) < 12
        left, right = (cols[0] + 60, red_rows[0] + 200), (cols[-1] - 60, red_rows[0] + 200)
        check(blue_at("before-menu", *right), "the page isn't where it was before the menu")
        mouse = Pointer()
        mouse.click(cols[-1] - 24, red_rows[0] - 26)      # the ⋮ button, at the toolbar's right end
        mouse.close()
        wait_for(lambda: not blue_at("menu", *right), 10, "the menu to open at its button")
        check(blue_at("menu", *left), "the menu opened at the window's left edge, away from its button")
        keys = connect()
        def press(code, ch=0, mods=0):
            for state in (1, 0):
                keys.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, mods, ch)))
                time.sleep(0.06)
        press(1, 27)                                      # Esc
        wait_for(lambda: blue_at("menu-closed", *right), 10, "the menu to close")
        # (A dead bridge takes the windows with it, and the steps below need them.)
        check(blue_at("menu-closed", *left), "closing the menu took the window away")

        # An item in the menu works: "New tab" covers the page, and Ctrl+W brings it back.
        mouse = Pointer()
        mouse.click(cols[-1] - 24, red_rows[0] - 26)
        wait_for(lambda: not blue_at("menu-again", *right), 10, "the menu to open again")
        mouse.click(cols[-1] - 300, red_rows[0] + 22)
        mouse.close()
        wait_for(lambda: on_screen(s, BLUE, "new-tab") < 1000, 10, "the menu's New tab to open one")
        check(on_screen(s, GREEN, "new-tab") < 1000, "the menu had closed: its item's click went through to the page")
        press(17, ord("w"), 2)
        wait_for(lambda: on_screen(s, BLUE, "tab-closed") > 5000, 10, "Ctrl+W to close the new tab")

        # A click lands exactly under the pointer. Chromium's buffer includes its shadow,
        # and positions must count from there: every click was once 16 pixels to the left.
        coords = os.path.join(s.home, "coords.html")
        with open(coords, "w") as f:
            f.write("""<!doctype html><title>Coordinates</title><body style="margin:0;height:100vh;background:rgb(1,2,3)"><script>
addEventListener("mousedown", e => document.body.style.background =
    `rgb(${e.clientX >> 8},${e.clientX & 255},${e.clientY & 255})`);
</script>""")
        launch_with_file("com.freebsdx.browser", "chromium:" + coords)
        wait_for(lambda: on_screen(s, (1, 2, 3), "coords") > 5000, 30, "the coordinates page")
        at_x, at_y = cols[0] + 300, red_rows[0] + 150
        mouse = Pointer()
        mouse.click(at_x, at_y)
        mouse.close()
        expected = ((300 >> 8), 300 & 255, 150)
        wait_for(lambda: on_screen(s, expected, "coords-hit") > 5000, 10,
                 f"a click to report exactly {expected}")
        press(17, ord("w"), 2)                            # back to the page before it

        second = os.path.join(s.home, "second.html")
        with open(second, "w") as f:
            f.write("""<!doctype html><title>Second page</title><body style="margin:0;height:100vh;background:rgb(200,40,200)">
<input autofocus oninput="if (this.value == 'abc') document.body.style.background = 'rgb(40,200,200)'">
<script>addEventListener("keydown", e => { if (e.ctrlKey && e.key == "b") document.body.style.background = "rgb(230,180,30)"; });</script>""")
        launch_with_file("com.freebsdx.browser", "chromium:" + second)
        wait_for(lambda: on_screen(s, (200, 40, 200), "second") > 5000, 30, "the second page")
        time.sleep(1)
        for code, ch in ((30, "a"), (48, "b"), (46, "c")):
            press(code, ord(ch))
        wait_for(lambda: on_screen(s, (40, 200, 200), "typed-text") > 5000, 10, "typed text to reach a field")
        press(48, ord("b"), 2)                            # Ctrl+B: read with its modifier, not the next key's
        wait_for(lambda: on_screen(s, (230, 180, 30), "shortcut") > 5000, 10, "a Ctrl shortcut to reach the page")
        keys.close()
        check(len(session_pids("type=renderer")) >= 1,
              "no page process running")

        # The window's close button closes it: the browser goes away.
        chrome = lambda: session_pids("ozone-platform=wayland")
        check(chrome(), "the browser isn't running before closing")
        mouse = Pointer()
        mouse.click(cols[-1] - 22, window_top(ppm, cols[0], red_rows[0]))
        mouse.close()
        wait_for(lambda: not chrome(), 20, "the close button to end the browser")
        wait_for(lambda: on_screen(s, (230, 180, 30), "closed") < 100, 5, "the closed window to leave the screen")

        # A page opens in our engine, not Chromium; its button hands the page over.
        ORANGE = (230, 120, 20)
        ours = os.path.join(s.home, "ours.html")
        with open(ours, "w") as f:
            f.write('<!doctype html><title>Ours</title><body style="margin:0;height:100vh;background:rgb(230,120,20)">')
        # Sandboxed, like the other built-in apps (it asks the shell for Chromium; it can't start it).
        direct = AppDriver(s, "browser", ours)
        wait_for(lambda: on_screen(s, ORANGE, "direct") > 5000, 30, "the page in our engine")
        check("Capsicum sandbox active" in s.read_log("browser"), "the Browser isn't sandboxed")
        direct.close()
        wait_for(lambda: on_screen(s, ORANGE, "direct-gone") < 100, 10, "that window to close")
        launch_with_file("com.freebsdx.browser", ours)
        wait_for(lambda: on_screen(s, ORANGE, "ours") > 5000, 30, "the page in our engine")
        check(not chrome(), "Chromium started for a page our engine can show")
        # (The window closed before may still be on its way out: one Browser, in a while.)
        wait_for(lambda: procs_running(os.path.join(OUT, "browser")) == 1, 10, "the Browser alone to show the page")
        o = open(os.path.join(s.logs, "ours.ppm"), "rb").read().split(b"\n", 3)
        ow, oh = map(int, o[1].split())
        near = lambda x, y: all(abs(o[3][(y * ow + x) * 3 + i] - ORANGE[i]) < 12 for i in range(3))
        rows = [y for y in range(0, oh, 2) if any(near(x, y) for x in range(0, ow, 16))]
        top = min(rows)
        xs = [x for x in range(ow) if near(x, top + 4)]
        mouse = Pointer()
        mouse.click(max(xs) - 74, top - 22)                 # "Open in Chromium", at the toolbar's right end (the window's buttons are in the tab row above)
        mouse.close()
        wait_for(lambda: chrome(), 60, "Open in Chromium to start Chromium")
        # Ours closed, the page still shows: Chromium has it.
        kill_session("(^|/)" + re.escape(os.path.basename(OUT)) + "/browser( |$)")
        wait_for(lambda: procs_running(os.path.join(OUT, "browser")) == 0, 10, "our engine's window to close")
        wait_for(lambda: on_screen(s, ORANGE, "in-chromium") > 5000, 60, "the page in Chromium")
        # All of it at once, as logging out does (the session's process group).
        # A GPU process that dies first can be restarted by the browser while
        # it shuts down; the new one, never signalled, would linger ~15 s on
        # its own. So whatever turns up meanwhile is signalled too.
        signalled = set()
        def chrome_ended():
            left = chrome()
            for pid in left:
                if pid not in signalled:
                    signalled.add(pid)
                    try:
                        os.kill(int(pid), signal.SIGTERM)
                    except ProcessLookupError:
                        pass
            return not left
        wait_for(chrome_ended, 20, "Chromium to end")

    # The compositor is gone, so the bridge has nothing to serve. (It used to stay,
    # using a whole CPU core, until someone noticed.)
    wait_for(lambda: not session_pids("xwayland-bridge", exact=True),
             5, "the Wayland bridge to exit with the compositor")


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
        subprocess.run([os.path.join(OUT, "freebsdx-headless-capture"), ppm], capture_output=True, timeout=15 * TIME_SCALE)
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
                s.start(f"chromium-{percent}", [os.path.join(OUT, "browser"), "chromium:" + page])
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


def s_persistence(work):
    """What you save is still there: Text Editor saves and opens through the
    powerbox (the user picks in the shell, the app gets one descriptor; apps can
    neither answer the picker nor see what was picked), and notes and contacts
    survive the compositor restarting."""
    problems = []

    def ctrl(d, code):
        d.key(code, ctrl=True)
        time.sleep(1.2 * TIME_SCALE)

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
        time.sleep(1.0 * TIME_SCALE)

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
        time.sleep(0.8 * TIME_SCALE)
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
        time.sleep(0.5 * TIME_SCALE)
        forger.close()
        if "root:" in " ".join(ed.texts()):
            problems.append("editor: a forged Respond handed over /etc/passwd")
        if "DENIED: com.freebsdx.FileChooser" not in s.read_log("compositor"):
            problems.append("a forged Respond wasn't refused")
        ed.key(1)
        time.sleep(0.8 * TIME_SCALE)

        # Saving over another file takes a second press.
        ctrl(ed, 24)
        pick(ed, 1)                                   # back to note.txt
        ed.key(31, shift=True, ctrl=True)
        time.sleep(1.2 * TIME_SCALE)
        other = os.path.join(s.home, "other.txt")
        with open(other, "w") as f:
            f.write("keep me")
        ed.type("other.txt")
        ed.enter()
        time.sleep(1.0 * TIME_SCALE)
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
        time.sleep(0.8 * TIME_SCALE)
        if body(locked) != "locked text":
            problems.append("a read-only file was changed")
        ed.close()

        time.sleep(0.5 * TIME_SCALE)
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
        time.sleep(2.0 * TIME_SCALE)                  # (it saves by itself)
        t = notes.texts()
        if t.count("Buy milk") < 1:
            problems.append(f"notes: the saved note isn't listed ({t[:8]})")
        notes.close()

        contacts = MouseDriver(s, "contacts")
        contacts.tab(); contacts.tab(); contacts.enter()
        contacts.type("Ada")
        contacts.press("Save")
        time.sleep(1.0 * TIME_SCALE)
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


def s_smoke_tools(work):
    """Every freebsdx-*-smoke tool passes against a fresh compositor."""
    tools = sorted(f for f in os.listdir(OUT) if f.startswith("freebsdx-") and f.endswith("-smoke"))
    check(tools, "no smoke tools are built")
    failed = []
    for t in tools:
        with Session(work, "smoke-" + t) as s:
            r = subprocess.run([os.path.join(OUT, t)], cwd=ROOT, env=s.env(), capture_output=True, timeout=60)
            if r.returncode != 0:
                said = (r.stdout + r.stderr).decode(errors="replace").strip().splitlines()[-3:]
                failed.append(f"{t} (exit {r.returncode}): {' / '.join(said)}")
    check(not failed, "failed: " + ", ".join(failed))


def s_idle_lock(work):
    """Idle locks the screen, then darkens it; a key wakes it. While it's locked, nothing
    but the lock screen is drawn or gets input (even if it dies: another starts), and
    nothing else can pass for it or try passwords. An app's hold keeps it from locking."""
    def ev(c, t, a=0, b=0, ch=0):
        c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, t, a, b, 0, ch)))
        time.sleep(0.15 * TIME_SCALE)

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
        wait_for(lambda: count(s, "[Idle] Screen off") == 1, 15, "the screen to go dark")
        time.sleep(0.5)
        check(on_screen(s, (0, 0, 0), "dark") > 50000, "a dark screen isn't black")
        c = connect()
        ev(c, INPUT_MOUSE_MOVE, 1, 0)                   # a mouse that trembles: still dark
        time.sleep(1.5)
        check(count(s, "[Idle] Screen on") == 0, "a pointer moving one unit woke it")
        ev(c, INPUT_MOUSE_MOVE, 40, 10)                 # one that's moved
        wait_for(lambda: count(s, "[Idle] Screen on") == 1, 5, "the mouse to wake it")
        check(count(s, "[Idle] Woken by the pointer moving (40,10)") == 1, "it doesn't say what woke it")
        wait_for(lambda: count(s, "[Idle] Screen off") == 2, 15, "the screen to go dark again")
        ev(c, 2, 30, 1, ord("a")), ev(c, 2, 30, 0)
        wait_for(lambda: count(s, "[Idle] Screen on") == 2, 5, "a key to wake it")
        check(count(s, "[Idle] Woken by key 30 (down)") == 1, "it doesn't say the key woke it")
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
        wait_for(lambda: kill_session(re.escape(os.path.basename(OUT)) + "/lockscreen|^lockscreen", signal.SIGKILL) > 0, 5, "a lock screen to kill")
        ev(c, 6)                                        # Super+Space, which opens search
        check(on_screen(s, (220, 40, 40), "killed") == 0, "the desktop shows with the lock screen gone")
        wait_for(lambda: count(s, "Lock screen registered") == 2, 15, "another lock screen")
        check(on_screen(s, (220, 40, 40), "again") == 0, "the desktop shows while locked")
        check(count(s, "Screen unlocked") == 0, "killing the lock screen unlocked it")
        c.close()


def s_webhover(work):
    """The pointer and the keyboard show on a page: a menu only :hover opens, :active and
    :focus-within, and the events scripts hear, in order."""
    GREEN, BLUE, RED, GREY = (40, 200, 40), (40, 40, 220), (220, 40, 40), (200, 190, 180)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    path = os.path.join(work, "hover.html")
    with open(path, "w") as f:
        f.write(f"""<!doctype html><title>Hover</title><style>
            body {{ margin: 0 }} div {{ box-sizing: border-box }}
            #menu {{ position: absolute; left: 100px; top: 50px; width: 200px; height: 60px; background: {rgb(GREY)} }}
            #sub {{ display: none; position: absolute; left: 0; top: 60px; width: 400px; height: 100px; background: {rgb(GREEN)} }}
            #menu:hover #sub {{ display: block }}
            #btn {{ position: absolute; left: 600px; top: 50px; width: 200px; height: 100px; background: {rgb(GREY)} }}
            #btn:active {{ background: {rgb(RED)} }}
            #form {{ position: absolute; left: 100px; top: 400px; width: 400px; height: 120px; background: {rgb(GREY)} }}
            #form:focus-within {{ background: {rgb(BLUE)} }}
            #q {{ margin: 40px; width: 100px }}
            </style><div id=menu><div id=sub></div></div><div id=btn></div><div id=form><input id=q></div><script>
            const log = [];
            for (const [id, types] of [['menu', 'mouseenter mouseleave mouseover'], ['sub', 'mouseenter mouseover'], ['btn', 'pointerdown mousedown mouseup click'], ['q', 'focus blur']])
                for (const t of types.split(' ')) document.getElementById(id).addEventListener(t, e => {{ log.push(t + '@' + e.target.id); console.log(log.join(' ') + ';'); }});
            </script>""")
    with Session(work, "webhover") as s:
        s.shell()
        s.start("browser", [os.path.join(OUT, "browser"), "file://" + path])
        wait_for(lambda: on_screen(s, GREY, "hover0") > 2000, 20, "the page")
        ptr, OX, OY = Pointer(), 360, 186        # where a window's page is (under its tab row and toolbar)
        def move(x, y):
            ptr._inject(INPUT_MOUSE_MOVE, -10000, -10000)
            ptr._inject(INPUT_MOUSE_MOVE, OX + x, OY + y)
        def said(text):
            return text in s.read_log("browser")
        check(on_screen(s, GREEN, "hover1") == 0, "the menu is open before the pointer's on it")
        move(200, 80)
        wait_for(lambda: on_screen(s, GREEN, "hover2") > 2000, 10, "the menu to open")
        move(300, 150)                           # into the open menu, outside its parent's box
        time.sleep(0.5)
        check(on_screen(s, GREEN, "hover3") > 2000, "the menu closed with the pointer in it")
        move(900, 700)
        wait_for(lambda: on_screen(s, GREEN, "hover4") == 0, 10, "the menu to close")
        check(said("mouseenter@menu") and said("mouseenter@sub") and said("mouseleave@menu"), "mouseenter and mouseleave")
        move(700, 100)
        ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
        wait_for(lambda: on_screen(s, RED, "hover5") > 500, 10, ":active while pressed")
        check(not said("click@btn"), "click before it's let go")
        ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
        wait_for(lambda: said("pointerdown@btn mousedown@btn mouseup@btn click@btn"), 10, "a press's events, in order")
        wait_for(lambda: on_screen(s, RED, "hover6") == 0, 10, ":active to go")
        ptr.click(OX + 180, OY + 455)
        wait_for(lambda: on_screen(s, BLUE, "hover7") > 500, 10, ":focus-within")
        check(said("focus@q"), "focus")
        ptr.close()


def s_webbusy(work):
    """A page whose script is busy still scrolls, and its clicks wait their turn."""
    GREEN, BLUE = (40, 180, 60), (40, 40, 220)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    path = os.path.join(work, "busy.html")
    with open(path, "w") as f:
        f.write(f"""<!doctype html><title>Busy</title><style>body {{ margin: 0 }}
            #top {{ height: 900px; background: {rgb(GREEN)} }} #low {{ height: 6000px; background: {rgb(BLUE)} }}</style>
            <div id=top></div><div id=low></div><script>
            document.addEventListener('click', e => console.log('clicked ' + e.target.id + ';'));
            setTimeout(() => {{ console.log('busy;'); const end = Date.now() + 4500; let n = 0; while (Date.now() < end) n += [3, 1, 2].sort().length; console.log('free ' + (n > 0) + ';'); }}, 1500);
            </script>""")
    with Session(work, "webbusy") as s:
        s.shell()
        s.start("browser", [os.path.join(OUT, "browser"), "file://" + path])
        said = lambda text: text in s.read_log("browser")
        wait_for(lambda: on_screen(s, GREEN, "busy0") > 2000, 20, "the page")
        ptr, OX, OY = Pointer(), 360, 186
        ptr._inject(INPUT_MOUSE_MOVE, -10000, -10000)
        ptr._inject(INPUT_MOUSE_MOVE, OX + 300, OY + 300)
        wait_for(lambda: said("busy;"), 10, "the script to start")
        time.sleep(0.3)
        for _ in range(8):                                # 8 notches, ~960 px: the click below lands in #low
            ptr._inject(INPUT_MOUSE_WHEEL, 0, WHEEL_NOTCH)
            time.sleep(0.05)
        wait_for(lambda: on_screen(s, BLUE, "busy1") > 2000, 5, "it to scroll while its script runs")
        check(not said("free"), "the script was still running")
        ptr.click(OX + 300, OY + 400)
        time.sleep(0.5)
        check(not said("clicked"), "a click's handlers ran in the middle of a script")
        wait_for(lambda: said("free true;"), 15, "the script to end")
        wait_for(lambda: said("clicked low;"), 10, "the click, after it, where it was scrolled to")
        ptr.close()


def s_tabs(work):
    """The Browser's tabs, a process each, are one window: a Ctrl+click opens a link in a tab
    behind this one, the taskbar has one button for them all (one window: "Web Browser,
    open", not "2 windows"), Ctrl+2 brings the second to the front in the same place, and Ctrl+W closes it,
    the first coming back. Ctrl+T opens a blank tab, where an address typed opens."""
    GREEN, BLUE = (40, 180, 60), (40, 40, 220)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    one = (f"<!doctype html><title>Tab One</title><style>body {{ margin: 0 }}</style>"
           f"<a href=/two style='display:block;height:600px;background:{rgb(GREEN)}'>two</a>").encode()
    two = f"<!doctype html><title>Tab Two</title><body style='margin:0;background:{rgb(BLUE)}'>".encode()
    site = FakeWebServer(extra={"/one": ("text/html", one), "/two": ("text/html", two)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "tabs") as s:
            s.start("xshell", [os.path.join(OUT, "xshell")], FBX_UI_DUMP="1")
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * TIME_SCALE)
            shell = s.procs[-1]

            def bar():
                """What the taskbar's buttons say."""
                before = s.read_log("xshell").count("[ui-dump] end")
                os.kill(shell.pid, signal.SIGUSR1)
                wait_for(lambda: s.read_log("xshell").count("[ui-dump] end") > before, 5, "the shell's screen")
                block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
                return [m[2] for m in re.findall(r"\[ui-dump\] control (\d+),(\d+),\S+ in Button\|[^|]*\|(.*)$", block, re.M) if int(m[1]) > 1000]
            ONE = "Web Browser, open"
            one = lambda: (lambda t: t.count(ONE) == 1 and not any(x.startswith("Web Browser, ") and x != ONE for x in t))(bar())

            b = AppDriver(s, "browser", f"http://127.0.0.1:{site.port}/one")
            wait_for(lambda: on_screen(s, GREEN, "tabs0") > 20000, 20, "the first page")
            wait_for(one, 10, "its button on the taskbar")
            ptr = Pointer()
            ptr.to(360 + 300, 186 + 200)
            time.sleep(0.2)
            for down in (1, 0):   # Ctrl+click
                ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, BTN_LEFT, down, 2, 0)))
                time.sleep(0.1)
            wait_for(lambda: "/two" in site.requests, 15, "the link's page to be asked for")
            time.sleep(3.0 * TIME_SCALE)
            check(on_screen(s, GREEN, "tabs1") > 20000 and on_screen(s, BLUE, "tabs1b") < 1000, "the first tab stays in front")
            check(one(), f"one button, one window: {bar()}")
            b.key(3, ctrl=True)   # Ctrl+2
            wait_for(lambda: on_screen(s, BLUE, "tabs2") > 20000, 10, "the second tab in front")
            check(one(), f"still one button, one window: {bar()}")
            b.key(17, ctrl=True)  # Ctrl+W: in the second tab's own process now, which has the keys
            wait_for(lambda: on_screen(s, GREEN, "tabs3") > 20000, 10, "the first tab back when the second closes")
            wait_for(one, 10, "the one button again")
            # Ctrl+T: a blank new tab in front, its address field empty and taking what's typed.
            b.key(20, ctrl=True)
            wait_for(lambda: on_screen(s, GREEN, "tabs4") < 1000, 15, "the new tab, blank, in front")
            check(on_screen(s, BLUE, "tabs4b") < 1000, "the new tab isn't blank")
            check(one(), f"one button with the new tab too: {bar()}")
            b.type(f"http://127.0.0.1:{site.port}/two")
            b.enter()
            wait_for(lambda: on_screen(s, BLUE, "tabs5") > 20000, 15, "the address typed in the new tab to open there")
            ptr.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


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
        time.sleep(1.5 * TIME_SCALE)   # (the window's move there ends)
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
            s.start("xwebview", [os.path.join(OUT, "xwebview"), f"http://127.0.0.1:{site.port}/resize"])
            wait_for(lambda: said("start"), 30, "the page")
            first = said("start")[-1]
            check(first == laid_out(1200, 804), f"the page began at {first}")
            mouse = Pointer()
            snap = lambda what: mouse._inject(15, what, 0)
            snap(0)
            is_now(s, 1920, 964, "maximized")
            check(said("wide") == ["true"], f"matchMedia said {said('wide')}")
            snap(2)
            is_now(s, 1200, 804, "restored")
            check(said("wide") == ["true", "false"], f"matchMedia said {said('wide')}")
            snap(1)
            is_now(s, 960, 964, "snapped")
            # Its right edge, dragged out and back in: many sizes, the last the one it has.
            mouse._inject(INPUT_MOUSE_MOVE, -10000, -10000)
            mouse._inject(INPUT_MOUSE_MOVE, 960, 600)
            mouse._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
            for step in [40] * 10 + [-30] * 5:
                mouse._inject(INPUT_MOUSE_MOVE, step, 0)
            mouse._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
            is_now(s, 960 + 250, 964, "dragged")
            # The button in its title bar.
            mouse.click(960 + 250 - 46 - 23, 14)
            is_now(s, 1920, 964, "button")
            check("Capsicum sandbox active" in s.read_log("xwebview"), "the browser isn't sandboxed")
            check("resized buffer" not in s.read_log("compositor"), "the compositor couldn't import a resized window's buffer")
    finally:
        if mouse:
            mouse.close()
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_assistant_chat(work):
    """The Assistant talks to a server the user chose (a fake OpenAI-style one on
    this machine): the desktop asks before the first connection; with Allow the
    question goes out, the server's tool call (the time) is answered, and the reply
    is shown; the server is remembered. With Don't Allow nothing reaches it and the
    app says how to turn the network back on."""
    import http.server
    import json

    class FakeServer:
        """Answers /v1/chat/completions: first with a call to get_current_time, then
        (once that result comes back) with words the test looks for."""

        def __init__(self):
            self.requests = []          # (headers, body) of each POST
            outer = self

            class Handler(http.server.BaseHTTPRequestHandler):
                def do_POST(self):
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                    outer.requests.append((dict((k.lower(), v) for k, v in self.headers.items()), body, self.path))
                    last = (body.get("messages") or [{}])[-1]
                    if last.get("role") == "tool":
                        msg = {"role": "assistant", "content": "FAKE-REPLY: it is " + last.get("content", "")[:40]}
                        reply = {"choices": [{"finish_reason": "stop", "message": msg}]}
                    else:
                        call = {"id": "call_1", "type": "function",
                                "function": {"name": "get_current_time", "arguments": "{}"}}
                        reply = {"choices": [{"finish_reason": "tool_calls",
                                              "message": {"role": "assistant", "content": None, "tool_calls": [call]}}]}
                    data = json.dumps(reply).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

                def log_message(self, *a):
                    pass

            self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)   # a free port
            self.port = self.httpd.server_address[1]
            threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

        def close(self):
            self.httpd.shutdown()
            self.httpd.server_close()

    def set_up(s, server):
        store = os.path.join(s.home, ".freebsdx-assistant")
        os.makedirs(store, mode=0o700, exist_ok=True)
        settings = {"server": "custom-openai", "servers": {"custom-openai": {
            "url": f"http://127.0.0.1:{server.port}/v1", "model": "fake-model", "key": "test-key"}}}
        with open(os.path.join(store, "settings.json"), "w") as f:
            json.dump(settings, f)
        os.chmod(os.path.join(store, "settings.json"), 0o600)

    def ask(app, question):
        app.type(question)
        app.enter()

    def answer_card(s, allow, asked_before):
        wait_for(lambda: s.read_log("compositor").count("Consent: asking") > asked_before, 20, "the network consent prompt")
        # The card is a 460-wide layer of the shell's input region; this one is taller
        # than s_consent's by the line naming the server, so its buttons are placed
        # from its bottom edge.
        m = wait_for(lambda: re.findall(r"460x(\d+)@(\d+),(\d+)", s.read_log("compositor")), 10, "the consent card")
        h, x, y = map(int, m[-1])
        ptr = Pointer()
        ptr.click(x + (425 if allow else 345), y + h - 61)             # Allow / Don't Allow
        ptr.close()

    def shown(app, text, what):
        wait_for(lambda: any(text in t for t in app.texts()), 20, f"{what} ({text!r} in {app.texts()[:20]})")

    # app-permissions: "app net cam mic fs gpu"; the servers agreed to are in the config.
    net = lambda s: re.search(r"^com\.freebsdx\.assistant (\S)",
                              open(os.path.join(s.home, ".freebsdx", "app-permissions")).read(), re.M)
    def config(s):
        path = os.path.join(s.home, ".config", "freebsd-x", "config")
        return open(path).read() if os.path.exists(path) else ""   # nothing saved yet

    with Session(work, "assistant-allow", strict=True) as s:
        server = FakeServer()
        try:
            set_up(s, server)
            s.shell()
            app = AppDriver(s, "assistant")
            asked = s.read_log("compositor").count("Consent: asking")
            ask(app, "what time is it")
            answer_card(s, True, asked)
            shown(app, "FAKE-REPLY: it is ", "the server's reply in the conversation")
            check(len(server.requests) == 2, f"expected 2 requests (question, tool result), got {len(server.requests)}")
            headers, first, path = server.requests[0]
            check(path == "/v1/chat/completions", f"posted to {path}")
            check(headers.get("authorization") == "Bearer test-key", f"key header: {headers.get('authorization')!r}")
            check(first.get("model") == "fake-model", f"model: {first.get('model')!r}")
            check(first["messages"][0]["role"] == "system", "no system message first")
            check(first["messages"][-1] == {"role": "user", "content": "what time is it"},
                  f"the question went as {first['messages'][-1]!r}")
            check(any(t["function"]["name"] == "get_current_time" for t in first.get("tools", [])), "tools not offered")
            _, second, _ = server.requests[1]
            tool = second["messages"][-1]
            check(tool.get("role") == "tool" and tool.get("tool_call_id") == "call_1" and
                  re.search(r"\d\d:\d\d", tool.get("content", "")), f"the tool's answer went as {tool!r}")
            check(second["messages"][-2].get("tool_calls", [{}])[0].get("id") == "call_1",
                  "the tool call wasn't kept in the history")
            check("You: what time is it" in "\n".join(app.texts()), "the question isn't in the conversation")
            check(net(s) and net(s).group(1) == "1", "Allow wasn't saved")
            check(f"network.servers.com.freebsdx.assistant=127.0.0.1:{server.port}" in config(s),
                  "the server agreed to wasn't saved")

            # Agreed to: the next question goes straight out, without asking again.
            asked = s.read_log("compositor").count("Consent: asking")
            ask(app, "and now")
            wait_for(lambda: len(server.requests) == 4, 20, "the second question to reach the server")
            time.sleep(1.0 * TIME_SCALE)
            check(s.read_log("compositor").count("Consent: asking") == asked, "asked again for a server agreed to")
            app.close()
        finally:
            server.close()

    with Session(work, "assistant-deny", strict=True) as s:
        server = FakeServer()
        try:
            set_up(s, server)
            s.shell()
            app = AppDriver(s, "assistant")
            asked = s.read_log("compositor").count("Consent: asking")
            ask(app, "what time is it")
            answer_card(s, False, asked)
            shown(app, "Settings, Privacy", "how to turn the network back on")
            check(not server.requests, f"the server was reached {len(server.requests)} time(s) after Don't Allow")
            check(net(s) and net(s).group(1) == "0", "Don't Allow wasn't saved")
            check("network.servers.com.freebsdx.assistant" not in config(s), "a refused server was saved")
            app.close()
        finally:
            server.close()


def s_update_badge(work):
    """Updates waiting at login show on the taskbar at once: the shell's first
    question gets the count cached before the check has run (0), and the count the
    check then finds is announced, not left for the shell's next question an hour on.
    (--headless reports FBX_PKG_UPDATES updates instead of asking pkg.)"""
    saved = os.environ.get("FBX_PKG_UPDATES")
    os.environ["FBX_PKG_UPDATES"] = "2"            # read by the compositor Session starts
    try:
        with Session(work, "update-badge") as s:
            s.start("xshell", [os.path.join(OUT, "xshell")], FBX_UI_DUMP="1")
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            shell = s.procs[-1]

            def taskbar():
                """The shell's texts on the taskbar (the bottom of the screen)."""
                before = s.read_log("xshell").count("[ui-dump] end")
                os.kill(shell.pid, signal.SIGUSR1)
                wait_for(lambda: s.read_log("xshell").count("[ui-dump] end") > before, 5, "the shell's screen")
                block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
                return [t for y, t in re.findall(r"\[ui-dump\] \d+,(\d+) (.*)$", block, re.M) if int(y) > 1000]

            wait_for(lambda: "2" in taskbar(), 8, "the update badge saying 2")
    finally:
        if saved is None:
            os.environ.pop("FBX_PKG_UPDATES", None)
        else:
            os.environ["FBX_PKG_UPDATES"] = saved


def s_assistant_stream(work):
    """The Assistant's answer shows as it's written: a fake OpenAI-style server streams
    its call for the time (in pieces), then its answer a few words at a time, and
    holds back the rest partway; by then the first words must be on screen and the
    rest not. Then the whole answer, and the call put back together in the history."""
    import http.server
    import json

    words = ["STREAMED", " one", " two", " three", " four", " five."]
    hold_at = 4                                  # "four" waits for the test

    class StreamingServer:
        def __init__(self):
            self.requests = []
            self.gate = threading.Event()        # set: the held-back words may go
            self.holding = threading.Event()     # set: the first words are sent
            outer = self

            class Handler(http.server.BaseHTTPRequestHandler):
                def do_POST(self):
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                    outer.requests.append(body)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()

                    def send(obj):
                        self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
                        self.wfile.flush()

                    def delta(d, finish=None):
                        send({"choices": [{"index": 0, "delta": d, "finish_reason": finish}]})

                    if body["messages"][-1].get("role") != "tool":
                        # The call for the time, its arguments split across pieces.
                        delta({"role": "assistant", "content": None, "tool_calls": [{"index": 0, "id": "call_s1",
                               "type": "function", "function": {"name": "get_current_time", "arguments": ""}}]})
                        delta({"tool_calls": [{"index": 0, "function": {"arguments": "{"}}]})
                        delta({"tool_calls": [{"index": 0, "function": {"arguments": "}"}}]}, "tool_calls")
                    else:
                        delta({"role": "assistant", "content": ""})
                        for i, w in enumerate(words):
                            if i == hold_at:
                                outer.holding.set()
                                outer.gate.wait(30)
                            delta({"content": w})
                            time.sleep(0.05)
                        delta({}, "stop")
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()

                def log_message(self, *a):
                    pass

            self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            self.port = self.httpd.server_address[1]
            threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

        def close(self):
            self.gate.set()
            self.httpd.shutdown()
            self.httpd.server_close()

    with Session(work, "assistant-stream", strict=True) as s:
        server = StreamingServer()
        try:
            store = os.path.join(s.home, ".freebsdx-assistant")
            os.makedirs(store, mode=0o700, exist_ok=True)
            with open(os.path.join(store, "settings.json"), "w") as f:
                json.dump({"server": "custom-openai", "servers": {"custom-openai": {
                    "url": f"http://127.0.0.1:{server.port}/v1", "model": "fake-model"}}}, f)
            s.shell()
            app = AppDriver(s, "assistant")
            asked = s.read_log("compositor").count("Consent: asking")
            app.type("what time is it")
            app.enter()
            wait_for(lambda: s.read_log("compositor").count("Consent: asking") > asked, 20, "the network consent prompt")
            h, x, y = map(int, wait_for(lambda: re.findall(r"460x(\d+)@(\d+),(\d+)", s.read_log("compositor")),
                                        10, "the consent card")[-1])
            ptr = Pointer()
            ptr.click(x + 425, y + h - 61)                         # Allow
            ptr.close()

            # Partway through: the words so far are shown, the rest isn't yet.
            wait_for(server.holding.is_set, 20, "the server to be partway through its answer")
            screen = lambda: "\n".join(app.texts())
            wait_for(lambda: "Assistant: STREAMED one two three" in screen(), 10,
                     f"the first words on screen while the answer is still coming ({app.texts()[:12]})")
            check("four" not in screen(), "words shown before the server sent them")
            server.gate.set()
            wait_for(lambda: "Assistant: STREAMED one two three four five." in screen(), 10, "the whole answer")
            check(screen().count("STREAMED") == 1, "the answer was shown twice (streamed, then again whole)")

            check(len(server.requests) == 2 and all(r.get("stream") is True for r in server.requests),
                  f"not asked for streamed answers: {[r.get('stream') for r in server.requests]}")
            call = server.requests[1]["messages"][-2]["tool_calls"][0]
            check(call["id"] == "call_s1" and call["function"] == {"name": "get_current_time", "arguments": "{}"},
                  f"the streamed call wasn't put back together: {call}")
            check(server.requests[1]["messages"][-1].get("tool_call_id") == "call_s1", "the time didn't go back to its call")
            app.close()
        finally:
            server.close()


def s_assistant_keep(work):
    """Stop, and chats kept: while an answer is coming, Stop is where Send was; pressing
    it stops the answer, and the words already shown stay in the conversation, so the
    next question carries on from them. The chat is kept (0600), still there after the
    Assistant is opened again: opened from Chats, it's back on screen and the server is
    sent all of it. Deleted, it's gone from the list and from the disk."""
    import http.server
    import json

    class Server:
        def __init__(self):
            self.requests = []
            self.gate = threading.Event()        # set: the held answer may end
            self.holding = threading.Event()     # set: its first words are sent
            outer = self

            class Handler(http.server.BaseHTTPRequestHandler):
                def do_POST(self):
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                    outer.requests.append(body)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()

                    def delta(d, finish=None):
                        self.wfile.write(b"data: " + json.dumps({"choices": [{"index": 0, "delta": d, "finish_reason": finish}]}).encode() + b"\n\n")
                        self.wfile.flush()

                    try:
                        delta({"role": "assistant", "content": ""})
                        if len(outer.requests) == 1:     # the first answer: some words, then it waits
                            for w in ["PARTIAL", " one", " two"]:
                                delta({"content": w})
                            outer.holding.set()
                            outer.gate.wait(30)
                            delta({"content": " NEVER"})
                        else:
                            delta({"content": f"ANSWER {len(outer.requests)}."})
                        delta({}, "stop")
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        pass                                  # (stopped: the Assistant hung up)

                def log_message(self, *a):
                    pass

            self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            self.port = self.httpd.server_address[1]
            threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

        def close(self):
            self.gate.set()
            self.httpd.shutdown()
            self.httpd.server_close()

    def asked(req):
        """What each side said, from a request: [(role, text)], without the instructions."""
        return [(m["role"], m.get("content") or "") for m in req["messages"] if m["role"] != "system"]

    with Session(work, "assistant-keep", strict=True) as s:
        server = Server()
        try:
            store = os.path.join(s.home, ".freebsdx-assistant")
            os.makedirs(store, mode=0o700, exist_ok=True)
            with open(os.path.join(store, "settings.json"), "w") as f:
                json.dump({"server": "custom-openai", "servers": {"custom-openai": {
                    "url": f"http://127.0.0.1:{server.port}/v1", "model": "fake-model"}}}, f)
            kept = os.path.join(store, "chats.json")
            s.shell()
            app = MouseDriver(s, "assistant")
            screen = lambda: "\n".join(app.texts())
            shown = lambda t: any(x.strip() == t for x in app.texts())
            consents = s.read_log("compositor").count("Consent: asking")
            app.type("first question")
            app.enter()
            wait_for(lambda: s.read_log("compositor").count("Consent: asking") > consents, 20, "the network consent prompt")
            h, x, y = map(int, wait_for(lambda: re.findall(r"460x(\d+)@(\d+),(\d+)", s.read_log("compositor")),
                                        10, "the consent card")[-1])
            ptr = Pointer()
            ptr.click(x + 425, y + h - 61)                         # Allow
            ptr.close()

            # While it's coming: Stop in place of Send. Stopped: Send again, the words kept.
            wait_for(server.holding.is_set, 20, "the answer to start")
            wait_for(lambda: "Assistant: PARTIAL one two" in screen(), 10, f"the first words ({app.texts()[:12]})")
            check(shown("Stop") and not shown("Send"), f"Stop isn't where Send was: {app.texts()[:20]}")
            app.press("Stop")
            wait_for(lambda: shown("Stopped."), 10, f"it to stop ({app.texts()[:20]})")
            wait_for(lambda: shown("Send") and not shown("Stop"), 5, f"Send to come back ({app.texts()[:20]})")
            server.gate.set()
            time.sleep(0.5 * TIME_SCALE)
            check("NEVER" not in screen(), "words came after Stop")

            app.type("go on")
            app.enter()
            wait_for(lambda: "Assistant: ANSWER 2." in screen(), 15, "the second answer")
            check(asked(server.requests[1]) == [("user", "first question"), ("assistant", "PARTIAL one two"), ("user", "go on")],
                  f"the stopped words weren't carried on from: {asked(server.requests[1])}")

            # Kept, privately.
            wait_for(lambda: os.path.exists(kept) and "ANSWER 2." in open(kept).read(), 5, "the chat to be kept")
            check(stat.S_IMODE(os.stat(kept).st_mode) == 0o600, "others can read the kept chats")
            check(json.load(open(kept))["chats"][0]["title"] == "first question", f"its title: {open(kept).read()[:200]}")
            app.close()

            # Opened again: from Chats, as it was, and the server is sent all of it.
            app = MouseDriver(s, "assistant")
            wait_for(lambda: shown("Chats"), 10, "the Assistant")
            check("PARTIAL" not in screen(), "an old chat was on screen at the start (it starts new)")
            app.press("Chats")
            wait_for(lambda: shown("first question"), 10, f"the chat in the list ({app.texts()[:20]})")
            app.press("first question")
            wait_for(lambda: "Assistant: ANSWER 2." in screen() and "You: first question" in screen(), 10,
                     f"the chat back on screen ({app.texts()[:20]})")
            app.type("third")
            app.enter()
            wait_for(lambda: "Assistant: ANSWER 3." in screen(), 15, "the third answer")
            check(asked(server.requests[2])[:4] == [("user", "first question"), ("assistant", "PARTIAL one two"),
                                                   ("user", "go on"), ("assistant", "ANSWER 2.")],
                  f"the chat didn't carry on where it was: {asked(server.requests[2])}")
            chats = json.load(open(kept))["chats"]
            check(len(chats) == 1, f"carrying on made another chat: {[c['title'] for c in chats]}")

            # Deleted: gone from the list, the screen and the disk.
            app.press("Chats")
            wait_for(lambda: shown("Delete"), 10, "the list")
            app.press("Delete")
            wait_for(lambda: any("No chats yet" in t for t in app.texts()), 10, f"the chat to go ({app.texts()[:20]})")
            check(json.load(open(kept))["chats"] == [], f"still on the disk: {open(kept).read()[:200]}")
            app.close()
        finally:
            server.close()


SCENARIOS = {
    "window-resize": s_window_resize,
    "sharp": s_sharp,
    "webbusy": s_webbusy,
    "webhover": s_webhover,
    "idle-lock": s_idle_lock,
    "file-open": s_file_open,
    "media": s_media,
    "mail": s_mail,
    "notices": s_notices,
    "volume": s_volume,
    "emoji": s_emoji,
    "widgets": s_widgets,
    "search": s_search,
    "sandbox-audit": s_sandbox_audit,
    "app-paths": s_app_paths,
    "browser": s_browser,
    "webview": s_webview,
    "webnav": s_webnav,
    "webfont": s_webfont,
    "webpaint": s_webpaint,
    "webform": s_webform,
    "webcookies": s_webcookies,
    "webscript": s_webscript,
    "replies": s_replies,
    "window-chrome": s_window_chrome,
    "window-buttons": s_window_buttons,
    "taskbar-clicks": s_taskbar_clicks,
    "taskbar-apps": s_taskbar_apps,
    "snap": s_snap,
    "desktop": s_desktop,
    "settings": s_settings,
    "capture": s_capture,
    "sticks": s_sticks,
    "title-bar": s_title_bar,
    "taskbar": s_taskbar,
    "shell-crash": s_shell_crash,
    "shell-freeze": s_shell_freeze,
    "persistence": s_persistence,
    "times-up": s_times_up,
    "shell-trust": s_shell_trust,
    "surface-ownership": s_surface_ownership,
    "gates": s_gates,
    "sleep": s_sleep,
    "scroll-keys": s_scroll_keys,
    "touch": s_touch,
    "key-repeat": s_key_repeat,
    "hanja": s_hanja,
    "ctrl-space": s_ctrl_space,
    "power": s_power,
    "tasks": s_tasks,
    "drop-file": s_drop_file,
    "files-manage": s_files_manage,
    "files-view": s_files_view,
    "camera": s_camera,
    "root-asks": s_root_asks,
    "auto-sleep": s_auto_sleep,
    "consent": s_consent,
    "screen-reader": s_screen_reader,
    "shell-keyboard": s_shell_keyboard,
    "fetch": s_fetch,
    "apps-start": s_apps_start,
    "layout-audit": s_layout_audit,
    "contrast": s_contrast,
    "app-tasks": s_app_tasks,
    "start-quick": s_start_quick,
    "sign-in": s_sign_in,
    "accounts": s_accounts,
    "dnd-stays": s_dnd_stays,
    "editor-tabs": s_editor_tabs,
    "app-settings": s_app_settings,
    "own-data": s_own_data,
    "players": s_players,
    "viewers": s_viewers,
    "archive": s_archive,
    "weather": s_weather,
    "clock": s_clock,
    "welcome": s_welcome,
    "calculator": s_calculator,
    "maps": s_maps,
    "printing": s_printing,
    "smoke-tools": s_smoke_tools,
    "assistant-chat": s_assistant_chat,
    "update-badge": s_update_badge,
    "tabs": s_tabs,
    "assistant-stream": s_assistant_stream,
    "assistant-keep": s_assistant_keep,
}


# ── Screenshots ───────────────────────────────────────────────────────────────

def take_shots(work, dest):
    """A capture of every app (its window region) plus a contact sheet."""
    for tool in ("pnmtopng", "pnmcut", "pnmscale", "pnmcat"):
        if not shutil.which(tool):
            raise Failed(f"--shots needs netpbm ({tool} not found)")
    os.makedirs(dest, exist_ok=True)
    capture = os.path.join(OUT, "freebsdx-headless-capture")
    thumbs = []
    with Session(work, "shots") as s:
        for name, path in built_apps():
            p = s.start(name, [path])
            time.sleep(4)
            ppm = os.path.join(s.logs, name + ".ppm")
            subprocess.run([capture, ppm], capture_output=True, timeout=15)
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            p.wait()
            if not os.path.exists(ppm):
                continue
            win = subprocess.run(["pnmcut", "360", "100", "1200", "880", ppm], capture_output=True).stdout
            with open(os.path.join(dest, name + ".png"), "wb") as f:
                f.write(subprocess.run(["pnmtopng"], input=win, capture_output=True).stdout)
            th = os.path.join(s.logs, name + ".th.ppm")
            with open(th, "wb") as f:
                f.write(subprocess.run(["pnmscale", "-xsize", "360"], input=win, capture_output=True).stdout)
            thumbs.append(th)
        rows = []
        for i in range(0, len(thumbs), 4):
            row = os.path.join(s.logs, f"row{i}.ppm")
            with open(row, "wb") as f:
                f.write(subprocess.run(["pnmcat", "-lr", "-jtop"] + thumbs[i:i + 4], capture_output=True).stdout)
            rows.append(row)
        if rows:
            sheet = subprocess.run(["pnmcat", "-tb", "-jleft"] + rows, capture_output=True).stdout
            with open(os.path.join(dest, "contact-sheet.png"), "wb") as f:
                f.write(subprocess.run(["pnmtopng"], input=sheet, capture_output=True).stdout)
    print(f"  shots: {len(thumbs)} apps → {dest} (contact-sheet.png)")


def main():
    ap = argparse.ArgumentParser(description="Headless end-to-end checks for FreeBSD-X.")
    ap.add_argument("scenarios", nargs="*", help="scenarios to run (default: all)")
    ap.add_argument("--list", action="store_true", help="list the scenarios")
    ap.add_argument("--shots", metavar="DIR", help="also capture every app into DIR")
    ap.add_argument("--keep", action="store_true", help="keep the logs and scratch homes")
    ap.add_argument("--asan", action="store_true",
                    help="run the out-asan/ (ASan+UBSan) binaries; any sanitizer report fails the scenario. "
                         "Without named scenarios it runs the sanitizer set (ASAN_DEFAULT, ~5 min), not all")
    ap.add_argument("--all", action="store_true", help="with --asan: every scenario (~14 min)")
    ap.add_argument("--out", metavar="DIR",
                    help="run the binaries of this build folder (default: out/), e.g. builddir, "
                         "so a test run doesn't need the out/ the desktop or another session uses")
    args = ap.parse_args()
    global OUT, TIME_SCALE
    if args.out:
        OUT = os.path.abspath(os.path.join(ROOT, args.out))
        if not os.path.exists(os.path.join(OUT, "freebsdx")):
            print(f"no freebsdx in {OUT}", file=sys.stderr)
            return 2
    if args.asan:
        OUT = os.path.join(ROOT, "out-asan")
        TIME_SCALE = 3
        # Shaders are only built into out/. halt_on_error=0 so one report doesn't
        # hide the next; the scenario fails on any of them.
        os.environ.update(FREEBSDX_SHADER_DIR=os.path.join(ROOT, "out", "freebsdx.p"),
                          ASAN_OPTIONS="detect_leaks=0:halt_on_error=0",
                          UBSAN_OPTIONS="print_stacktrace=1:halt_on_error=0")

    if args.list:
        for name, fn in SCENARIOS.items():
            print(f"{name:18} {fn.__doc__.splitlines()[0]}")
        return 0
    unknown = [n for n in args.scenarios if n not in SCENARIOS]
    if unknown:
        print("unknown scenario(s): " + ", ".join(unknown), file=sys.stderr)
        return 2
    busy = live_session()
    if busy:
        print(f"refusing to run: {busy} (stop the desktop session first)", file=sys.stderr)
        return 2
    if not os.access(os.path.join(OUT, "freebsdx"), os.X_OK):
        d = os.path.basename(OUT)
        print(f"{d}/freebsdx isn't built (ninja -C {d})", file=sys.stderr)
        return 2

    work = tempfile.mkdtemp(prefix="fbx-e2e.")
    scanned = set()
    failed = 0
    names = args.scenarios or (ASAN_DEFAULT if args.asan and not args.all else list(SCENARIOS))
    for name in names:
        t0 = time.time()
        try:
            SCENARIOS[name](work)
            if args.asan:
                reports = sanitizer_reports(work, scanned)
                check(not reports, f"{len(reports)} sanitizer report(s): " + "; ".join(reports[:3]))
            print(f"  PASS  {name:18} {time.time() - t0:5.1f}s")
        except Failed as e:
            failed += 1
            print(f"  FAIL  {name:18} {time.time() - t0:5.1f}s  {e}")
        except Exception as e:   # a broken scenario shouldn't hide the others
            failed += 1
            where = traceback.extract_tb(e.__traceback__)[-1]
            print(f"  ERROR {name:18} {type(e).__name__}: {e} (line {where.lineno})")
    if args.shots:
        try:
            take_shots(work, args.shots)
        except Failed as e:
            failed += 1
            print(f"  FAIL  shots: {e}")
    if args.keep or failed:
        print(f"  logs: {work}")
    else:
        shutil.rmtree(work, ignore_errors=True)
    print(f"{'PASS' if not failed else 'FAIL'}: {failed} failure(s) in {len(names)} scenario(s)"
          + (" + shots" if args.shots else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
