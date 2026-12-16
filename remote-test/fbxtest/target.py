"""Where the desktop under test runs: hidden, or on this machine's real screen."""

import importlib.util
import mmap
import os
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(os.path.dirname(HERE))

# The headless suite's plumbing (wire format, sessions, app driving) is ours too.
_spec = importlib.util.spec_from_file_location("headless_e2e", os.path.join(SCRIPTS, "headless-e2e.py"))
e2e = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(e2e)

Failed, check, wait_for = e2e.Failed, e2e.check, e2e.wait_for
HEADLESS = "com.freebsdx.Headless"
GET_INFO, CAPTURE, _, GET_POINTER, _, UNLOCK = range(1, 7)
_plain_connect = e2e.connect


class Target:
    """A desktop started for one test, with a throwaway $HOME; ended with it.

    sim      hidden, as headless-e2e.py runs it
    virtual  what `device` runs, without a screen: the locked controls, the shell
             the compositor starts itself
    device   the real screen, through xsessiond and the display driver
    """

    def __init__(self, kind, work, name, minutes=10):
        self.kind, self.token = kind, None
        self.s = e2e.Session(work, name)
        argv = [os.path.join(e2e.OUT, "freebsdx")]
        if kind == "sim":
            argv += ["--headless"]
        else:
            self.token = secrets.token_hex(32)
            path = os.path.join(self.s.logs, "token")
            with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                f.write(self.token)
            argv += ["--no-greeter", "--remote-test=" + path] + (["--virtual"] if kind == "virtual" else [])
        # Ended by timeout(1) even if we, or the ssh session we run in, are gone by then.
        self.argv = ["timeout", "-k", "10", str(int(minutes * 60))] + argv

    def __enter__(self):
        e2e.connect = self.connect      # (what Pointer, AppDriver and call() use)
        t0 = time.time()
        try:
            self.s.start("compositor", self.argv, FBX_UI_DUMP="1")
            def up():
                check(self.s.procs[0].poll() is None, "the compositor ended: " + self.tail("compositor"))
                return os.path.exists(e2e.SOCK)
            wait_for(up, 20, "the compositor's socket")
            if self.kind == "sim":
                time.sleep(0.5)
                self.s.start("xshell", [os.path.join(e2e.OUT, "xshell")], FBX_UI_DUMP="1")
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in self.s.read_log("compositor"), 20, "the shell")
            self.started = time.time() - t0
            time.sleep(2.0)
            self.pointer = e2e.Pointer()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        try:
            if getattr(self, "pointer", None):
                self.pointer.close()
            for name in ("xshell-boot.log",):       # (the shell the compositor starts logs here)
                src = os.path.join("/tmp", name)
                if self.kind != "sim" and os.path.exists(src):
                    shutil.copy(src, os.path.join(self.s.logs, "xshell.log"))
            self.s.__exit__()
        finally:
            e2e.connect = _plain_connect
        return False

    def tail(self, name, lines=3):
        return " | ".join(self.s.read_log(name).strip().splitlines()[-lines:])

    # ── The wire ──

    @staticmethod
    def reply(s, tid, timeout=5):
        """The answer to request `tid` on s, past any broadcasts: (payload, descriptors);
        None if it doesn't come in time. (A deadline: broadcasts would restart a timeout.)"""
        end = time.time() + timeout
        while (left := end - time.time()) > 0:
            s.settimeout(left)
            try:
                # (Not recv_fds: it asks for CMSG_LEN, and here a descriptor needs CMSG_SPACE.)
                d, extra, _, _ = s.recvmsg(4096, socket.CMSG_SPACE(4))
            except TimeoutError:
                return None
            check(d, "the compositor hung up")
            fds = [struct.unpack("i", x[:4])[0] for level, kind, x in extra
                   if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS]
            if len(d) >= 300 and struct.unpack("<I", d[4:8])[0] == tid:
                return d[44:300], fds
            for fd in fds:
                os.close(fd)
        return None

    def connect(self):
        s = _plain_connect()
        if self.token:
            s.send(e2e.xbus_msg(HEADLESS, UNLOCK, self.token.encode(), 99))
            r = self.reply(s, 99)
            check(r and r[0][0] == 1, "the compositor refused our secret")
            s.settimeout(None)
        return s

    def ask(self, opcode):
        r = e2e.call(HEADLESS, opcode, timeout=3)
        check(r, f"no answer to Headless/{opcode}")
        return r[44:300]

    def info(self):
        headless, w, h, frames = struct.unpack("<4I", self.ask(GET_INFO)[:16])
        return {"headless": headless, "width": w, "height": h, "frames": frames}

    def pointer_at(self):
        return struct.unpack("<2f", self.ask(GET_POINTER)[:8])

    def compositor_pid(self):
        r = subprocess.run(["pgrep", "-P", str(self.s.procs[0].pid), "-x", "freebsdx"], capture_output=True, text=True)
        check(r.stdout.split(), "the compositor is gone")
        return int(r.stdout.split()[0])

    def capture(self):
        """What the compositor shows, as a Picture."""
        s = self.connect()
        try:
            s.send(e2e.xbus_msg(HEADLESS, CAPTURE, tid=77))
            r = self.reply(s, 77, 10)
        finally:
            s.close()
        check(r, "no answer to a capture")
        payload, fds = r
        w, h, stride = struct.unpack("<3I", payload[:12])
        check(fds and w and h, "the screen couldn't be captured")
        try:
            with mmap.mmap(fds[0], h * stride, mmap.MAP_SHARED, mmap.PROT_READ) as m:
                px = m[:]
        finally:
            os.close(fds[0])
        if stride != w * 4:
            px = b"".join(px[y * stride:y * stride + w * 4] for y in range(h))
        return Picture(w, h, px)


class Picture:
    """Pixels, as BGRX."""

    def __init__(self, w, h, px):
        self.w, self.h, self.px = w, h, px

    def at(self, x, y):
        i = (int(y) * self.w + int(x)) * 4
        return self.px[i + 2], self.px[i + 1], self.px[i]

    def colours(self):
        """How many different ones, of every 16th pixel: a blank screen has 1."""
        return len({self.px[i:i + 3] for i in range(0, len(self.px), 64)})

    def differs(self, other):
        """The share of (every 16th) pixels that aren't the same."""
        n = range(0, len(self.px), 64)
        return sum(self.px[i:i + 3] != other.px[i:i + 3] for i in n) / len(n)

    def save(self, path):
        rgb = bytearray(self.w * self.h * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = self.px[2::4], self.px[1::4], self.px[0::4]
        line = self.w * 3
        raw = b"".join(b"\0" + rgb[y * line:(y + 1) * line] for y in range(self.h))
        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0)) +
                    chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def live_desktop():
    """The pid of a desktop on the real screen, or None."""
    r = subprocess.run(["pgrep", "-ax", "freebsdx"], capture_output=True, text=True)
    for pid in r.stdout.split():
        cmd = subprocess.run(["ps", "-ww", "-o", "command=", "-p", pid], capture_output=True, text=True).stdout
        if cmd and "--headless" not in cmd and "--virtual" not in cmd:
            return int(pid)
    return None


def doctor(kind):
    """What this machine lacks for `kind`: [(what, ok, what to do)]."""
    out = [("the desktop is built", os.access(os.path.join(e2e.OUT, "freebsdx"), os.X_OK), "ninja -C out"),
           ("a Vulkan driver", os.path.isdir("/usr/local/share/vulkan/icd.d"), "sudo pkg install mesa-dri"),
           ("a font", bool(subprocess.run(["fc-list"], capture_output=True).stdout.strip()), "sudo pkg install dejavu")]
    if kind == "device":
        pid = live_desktop()
        out += [("a display driver (/dev/dri/card0)", os.path.exists("/dev/dri/card0"),
                 "load one, e.g. sudo kldload <folder>/xdrm.ko, then xdrm_radeon.ko"),
                ("xsessiond runs", os.path.exists("/var/run/xsessiond.sock"), "sudo service xsessiond start"),
                ("no desktop is in use" + (f" (pid {pid})" if pid else ""), pid is None, "stop it: fbx-stopx")]
    return out
