"""A small Wayland program for the tests: windows, menus and parts of one plain colour each,
and what the pointer and the keyboard say to them. It speaks the protocol itself, so nothing
has to be installed for it."""
import os, socket, struct, tempfile, threading, time


class Wayland:
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.connect(path)
        self.lock = threading.Lock()
        self.ids = 1
        self.kind = {1: "wl_display"}      # id → interface
        self.names = {}                    # wl_surface id → what the test calls it
        self.globals = {}                  # interface → (name, version)
        self.configured = set()            # xdg_surfaces that were
        self.serial = 0
        self.over = None                   # the surface pointed at, and where on it
        self.at = (0.0, 0.0)
        self.presses = []                  # (surface's name, x, y)
        self.typing = None                 # the surface with the keyboard
        self.done = []                     # popups told to go
        self.error = None
        self.ended = False
        threading.Thread(target=self._read, daemon=True).start()
        self.registry = self._new("wl_registry", 1, 1)
        need = ("wl_compositor", "wl_subcompositor", "wl_shm", "wl_seat", "xdg_wm_base")
        self._until(lambda: all(n in self.globals for n in need), "the bridge to say what it has")
        self.compositor, self.subcompositor, self.shm, self.seat, self.shell = (self._bind(n) for n in need)
        self._new("wl_pointer", self.seat, 0)
        self._new("wl_keyboard", self.seat, 1)

    def _until(self, that, what, most=15):
        end = time.time() + most
        while not that():
            if self.error or self.ended or time.time() > end:
                raise RuntimeError(f"Wayland: waiting for {what}: {self.error or ('the connection ended' if self.ended else 'nothing came')}")
            time.sleep(0.02)

    def _send(self, to, op, *args, fd=None):
        body = b""
        for a in args:
            if isinstance(a, str):
                raw = a.encode() + b"\0"
                body += struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)
            else:
                body += struct.pack("=i" if a < 0 else "=I", a)
        msg = struct.pack("=II", to, (8 + len(body)) << 16 | op) + body
        with self.lock:
            if fd is None:
                self.s.sendall(msg)
            else:
                socket.send_fds(self.s, [msg], [fd])

    def _new(self, kind, to, op, *after, before=(), fd=None):
        with self.lock:
            self.ids += 1
            n = self.ids
        self.kind[n] = kind
        self._send(to, op, *before, n, *after, fd=fd)
        return n

    def _bind(self, kind):
        name, version = self.globals[kind]
        return self._new(kind, self.registry, 0, before=(name, kind, min(version, 4 if kind == "wl_compositor" else 1)))

    def _read(self):
        data = b""
        while True:
            try:
                got, fds, _, _ = socket.recv_fds(self.s, 65536, 8)
            except OSError:
                got, fds = b"", []
            for f in fds:
                os.close(f)                # (the keyboard's layout)
            if not got:
                self.ended = True
                return
            data += got
            while len(data) >= 8:
                who, word = struct.unpack_from("=II", data)
                size = word >> 16
                if size < 8 or len(data) < size:
                    break
                self._event(self.kind.get(who), who, word & 0xFFFF, data[8:size])
                data = data[size:]

    def _event(self, kind, who, op, b):
        u = lambda i: struct.unpack_from("=I", b, i * 4)[0]
        f = lambda i: struct.unpack_from("=i", b, i * 4)[0] / 256
        if kind == "wl_display" and op == 0:
            self.error = b[12:12 + u(2)].rstrip(b"\0").decode(errors="replace")
        elif kind == "wl_registry" and op == 0:
            n = u(1)
            self.globals[b[8:8 + n - 1].decode()] = (u(0), struct.unpack_from("=I", b, 8 + (n + 3) // 4 * 4)[0])
        elif kind == "xdg_wm_base":
            self._send(who, 3, u(0))
        elif kind == "xdg_surface":
            self._send(who, 4, u(0))
            self.configured.add(who)
        elif kind == "xdg_popup" and op == 1:
            self.done.append(who)
        elif kind == "wl_pointer":
            if op == 0:
                self.serial, self.over, self.at = u(0), self.names.get(u(1)), (f(2), f(3))
            elif op == 1:
                self.over = None
            elif op == 2:
                self.at = (f(1), f(2))
            elif op == 3:
                self.serial = u(0)
                if u(3):
                    self.presses.append((self.over, *self.at))
        elif kind == "wl_keyboard" and op in (1, 2):
            self.typing = self.names.get(u(1)) if op == 1 else None

    def _paint(self, surface, w, h, rgb):
        with tempfile.TemporaryFile() as f:
            f.write(struct.pack("=I", 0xFF000000 | rgb[0] << 16 | rgb[1] << 8 | rgb[2]) * (w * h))
            f.flush()
            pool = self._new("wl_shm_pool", self.shm, 0, w * h * 4, fd=f.fileno())
            buffer = self._new("wl_buffer", pool, 0, 0, w, h, w * 4, 1)
            self._send(surface, 1, buffer, 0, 0)
            self._send(surface, 2, 0, 0, w, h)
            self._send(surface, 6)

    def _surface(self, name):
        n = self._new("wl_surface", self.compositor, 0)
        self.names[n] = name
        return n

    def window(self, name, w, h, rgb, parent=None):
        """A window of its own; `parent`: another's dialog. What it is: a dict."""
        surface = self._surface(name)
        xdg = self._new("xdg_surface", self.shell, 2, surface)
        top = self._new("xdg_toplevel", xdg, 1)
        self._send(top, 2, name)
        if parent:
            self._send(top, 1, parent["role"])
        self._send(surface, 6)
        self._until(lambda: xdg in self.configured, f"{name} to be given a size")
        self._paint(surface, w, h, rgb)
        return {"surface": surface, "xdg": xdg, "role": top}

    def menu(self, name, parent, x, y, w, h, rgb):
        """One opened from a window or from another menu, its corner at x, y of that."""
        surface = self._surface(name)
        xdg = self._new("xdg_surface", self.shell, 2, surface)
        at = self._new("xdg_positioner", self.shell, 1)
        self._send(at, 1, w, h)
        self._send(at, 2, x, y, 1, 1)
        self._send(at, 3, 5)               # from its top left…
        self._send(at, 4, 8)               # …down and to the right
        popup = self._new("xdg_popup", xdg, 2, parent["xdg"], at)
        self._send(popup, 1, self.seat, self.serial)
        self._send(surface, 6)
        self._until(lambda: xdg in self.configured, f"{name} to be given a place")
        self._paint(surface, w, h, rgb)
        return {"surface": surface, "xdg": xdg, "role": popup}

    def part(self, name, parent, x, y, w, h, rgb, through=False):
        """A part of a window. `through`: the pointer goes through it."""
        surface = self._surface(name)
        role = self._new("wl_subsurface", self.subcompositor, 1, surface, parent["surface"])
        self._send(role, 1, x, y)
        if through:
            region = self._new("wl_region", self.compositor, 1)
            self._send(surface, 5, region)
            self._send(region, 0)
        self._paint(surface, w, h, rgb)
        self._send(parent["surface"], 6)
        return {"surface": surface, "role": role}

    def move_part(self, part, parent, x, y):
        self._send(part["role"], 1, x, y)
        self._send(parent["surface"], 6)

    def close(self, it):
        self._send(it["role"], 0)
        if "xdg" in it:
            self._send(it["xdg"], 0)
        self._send(it["surface"], 0)

    def end(self):
        self.s.close()
