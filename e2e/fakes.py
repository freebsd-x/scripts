"""Made-up servers: a web server, a mail server, a printer and the Bluetooth service."""

from .base import *  # the plumbing, and the modules it imports
import json


class FakeWebServer:
    """A small website on this machine, and a record of what was asked for."""

    def __init__(self, extra=None, delays=None, set_cookies=None, by_cookie=None, headers=None, trickle=None):
        import http.server
        outer = self
        self.requests = []
        self.cookies = []   # (path, the Cookie header it came with)
        self.languages = []    # and which language each asked for
        self.agents = []       # who each GET said it was
        set_cookies = set_cookies or {}   # path -> Set-Cookie values it answers with
        by_cookie = by_cookie or {}       # path -> (cookie, page if sent, page if not)
        self.posts = []   # (path, content type, body) of each form sent
        self.redirects = {}   # path -> where a 302 sends it
        self.unchanged = []   # paths answered 304: the one kept is still good (by their ETag in `headers`)
        delays = delays or {}
        headers = headers or {}   # path -> [(name, value)] more headers it's answered with
        trickle = trickle or {}   # path -> bytes sent each tenth of a second (a slow download)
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
                outer.agents.append((self.path, self.headers.get("User-Agent", "")))
                outer.languages.append((self.path, self.headers.get("Accept-Language", "")))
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
                    tag = dict(headers.get(self.path, [])).get("ETag")
                    if tag and self.headers.get("If-None-Match") == tag:
                        outer.unchanged.append(self.path)
                        self.send_response(304)
                        for name, value in headers[self.path]:
                            self.send_header(name, value)
                        self.end_headers()
                        return
                    self.send_response(200)
                    for c in set_cookies.get(self.path, []):
                        self.send_header("Set-Cookie", c)
                    for name, value in headers.get(self.path, []):
                        self.send_header(name, value)
                else:
                    kind, body = "text/html", f"""<!doctype html><title>Gone</title><body style=margin:0><div style="{box('200,40,160')}"></div>""".encode()
                    self.send_response(404)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                step = trickle.get(self.path)
                try:
                    if step:
                        for at in range(0, len(body), step):
                            self.wfile.write(body[at:at + step])
                            self.wfile.flush()
                            time.sleep(0.1)
                    else:
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass   # (the download cancelled)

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


class FakeWebSocketServer:
    """A WebSocket server on this machine (RFC 6455, enough of it): it greets each
    connection with "hello", answers text with "echo:<it>" and bytes reversed, and answers
    a close with the same. It chooses the protocol "echo" if offered. What each handshake
    came with (path, Origin, Cookie, the protocols) and each close's code and reason are kept."""

    def __init__(self):
        import hashlib
        import socket
        import struct
        self.handshakes = []   # {"path", "origin", "cookie", "protocols"}
        self.closes = []       # (code, reason)
        outer = self
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        self.listener = listener
        self.port = listener.getsockname()[1]

        def exactly(conn, n):
            data = b""
            while len(data) < n:
                more = conn.recv(n - len(data))
                if not more:
                    raise ConnectionError("closed")
                data += more
            return data

        def send(conn, opcode, payload):
            head = bytes([0x80 | opcode])
            if len(payload) < 126:
                head += bytes([len(payload)])
            elif len(payload) < 65536:
                head += bytes([126]) + struct.pack(">H", len(payload))
            else:
                head += bytes([127]) + struct.pack(">Q", len(payload))
            conn.sendall(head + payload)

        def serve(conn):
            try:
                request = b""
                while b"\r\n\r\n" not in request:
                    more = conn.recv(4096)
                    if not more:
                        return
                    request += more
                lines = request.split(b"\r\n\r\n")[0].decode("latin-1").split("\r\n")
                path = lines[0].split(" ")[1]
                headers = {}
                for line in lines[1:]:
                    name, _, value = line.partition(":")
                    headers[name.strip().lower()] = value.strip()
                offered = [p.strip() for p in headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
                outer.handshakes.append({"path": path, "origin": headers.get("origin", ""), "cookie": headers.get("cookie", ""), "protocols": offered})
                accept = base64.b64encode(hashlib.sha1((headers.get("sec-websocket-key", "") + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                reply = "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + accept + "\r\n"
                if "echo" in offered:
                    reply += "Sec-WebSocket-Protocol: echo\r\n"
                conn.sendall((reply + "\r\n").encode())
                send(conn, 1, b"hello")
                while True:
                    b0, b1 = exactly(conn, 2)
                    opcode, n = b0 & 0x0F, b1 & 0x7F
                    if n == 126:
                        n = struct.unpack(">H", exactly(conn, 2))[0]
                    elif n == 127:
                        n = struct.unpack(">Q", exactly(conn, 8))[0]
                    mask = exactly(conn, 4) if b1 & 0x80 else b"\0\0\0\0"
                    payload = bytes(c ^ mask[i % 4] for i, c in enumerate(exactly(conn, n)))
                    if opcode == 1:
                        send(conn, 1, b"echo:" + payload)
                    elif opcode == 2:
                        send(conn, 2, payload[::-1])
                    elif opcode == 9:
                        send(conn, 10, payload)
                    elif opcode == 8:
                        code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else None
                        outer.closes.append((code, payload[2:].decode("utf-8", "replace")))
                        send(conn, 8, payload[:2])
                        return
            except (ConnectionError, OSError, ValueError):
                pass
            finally:
                conn.close()

        def accept_loop():
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                threading.Thread(target=serve, args=(conn,), daemon=True).start()

        threading.Thread(target=accept_loop, daemon=True).start()

    def close(self):
        self.listener.close()


class FakePrinter:
    """A printer that needs no driver, on this computer (fake_printer.py, a program of its own).
    .uri, .next_job(timeout) → its attributes and "data", .waiting(), .close(). `takes`: what it
    takes of pdf, pwg, urf."""

    def __init__(self, folder, takes="pdf", *more):
        import shutil
        shutil.rmtree(folder, ignore_errors=True)
        os.makedirs(folder)
        self.folder, self.seen = folder, 0
        self.p = subprocess.Popen([sys.executable, "-I", os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_printer.py"),
                                   folder, "--takes", takes, *more], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port = os.path.join(folder, "port")
        wait_for(lambda: os.path.exists(port), 10, "the made-up printer to listen")
        self.port = int(open(port).read())
        self.uri = f"ipp://127.0.0.1:{self.port}/ipp/print"

    def _path(self, n, ext):
        return os.path.join(self.folder, f"job-{n}.{ext}")

    def waiting(self):
        return os.path.exists(self._path(self.seen + 1, "json"))

    def next_job(self, timeout=10):
        wait_for(self.waiting, timeout, "a job at the printer")
        self.seen += 1
        job = json.load(open(self._path(self.seen, "json")))
        job["data"] = open(self._path(self.seen, "data"), "rb").read()
        return job

    def close(self):
        self.p.kill()
        self.p.wait()


class FakeMailServer:
    """Enough IMAP and SMTP for Mail: folders that keep what is done to them, one thread
    per connection, and a record of what it was told. With `tls`, wrapped in that
    certificate. `folders`: name -> [[uid, {flags}, message]]. `ports`: (IMAP, IMAPS,
    SMTP), from free_ports(): free ones, so two runs at once don't collide (fixed ones
    did: "Address already in use"); the same for each server a scenario starts again."""
    USES = {"Sent Messages": "\\Sent", "Drafts": "\\Drafts", "Deleted Messages": "\\Trash", "Junk": "\\Junk"}

    @staticmethod
    def free_ports(n=3):
        """n ports nobody listens on now (the system's choice), for the servers to come."""
        socks = []
        for _ in range(n):
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            socks.append(s)
        ports = tuple(s.getsockname()[1] for s in socks)
        for s in socks:
            s.close()
        return ports

    def __init__(self, cert=None, inbox=None, ports=None):
        self.IMAP_PORT, self.IMAPS_PORT, self.SMTP_PORT = ports or self.free_ports()
        self.logins, self.sent, self.told, self.socks, self.cert = [], [], [], [], cert
        self.lock = threading.Lock()
        self.folders = {name: [] for name in ("INBOX", "Sent Messages", "Drafts", "Deleted Messages", "Junk", "&vPStXA-")}
        for message in inbox if inbox is not None else [self.hello()]:
            self.put("INBOX", message)
        self.refuse_sending = False
        self.slow = 0                                    # seconds before a sent message is taken
        self.slow_reading = 0                            # and before one that's opened is given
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
                            time.sleep(self.slow_reading)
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
                    time.sleep(self.slow)
                    conn.sendall(b"554 not today\r\n")
                    continue
                conn.sendall(b"354 go\r\n")
                body = b""
                for part in lines:
                    if part in (b".\r\n", b".\n"):
                        break
                    body += part
                time.sleep(self.slow)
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


class FakePasswords:
    """xsessiond's socket (xsessiond_protocol.h), for passwords alone: one is right, and each takes
    `seconds` to check. It does nothing else that's asked of the root service. `asked`: how many."""

    MAGIC, VERSION, AUTHENTICATE, AUTH_RESULT = 0x46534431, 1, 2, 2

    def __init__(self, path, right, seconds):
        self.right, self.seconds, self.asked = right, seconds, 0
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.sock.bind(path)
        self.sock.listen(4)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        with c:
            try:
                m = c.recv(4096)
                if len(m) < 20: return
                magic, version, op, serial, one, two = struct.unpack("<IHHIII", m[:20])
                if magic != self.MAGIC or op != self.AUTHENTICATE: return
                self.asked += 1
                time.sleep(self.seconds)
                ok = m[20 + one:20 + one + two].decode() == self.right
                c.sendmsg([struct.pack("<IHHIi", self.MAGIC, self.VERSION, self.AUTH_RESULT, serial, int(ok))], [], socket.MSG_EOR)
            except OSError:
                pass

    def close(self):
        self.sock.close()


class FakeBluetoothDaemon:
    """xblued's socket (xblued_protocol.h) with made-up devices and no radio: a scan
    finds one more device; Disconnect and Connect change a paired device at once;
    a device never paired doesn't answer (PairingDone -EHOSTDOWN). `asked` keeps
    each Pair, Connect, Disconnect and Forget as (opcode, address)."""

    MAGIC, VERSION = 0x58424C31, 1
    PAIRED, CONNECTED, IN_RANGE, HAS_RSSI = 1, 2, 4, 8
    FORGET, PAIR, DISCONNECT, CONNECT = 7, 8, 9, 10

    def __init__(self, path, devices, found=None, scan_seconds=2.0, answer_seconds=3.0):
        self.path = path
        self.devices = [list(d) for d in devices]   # [address, flags, rssi, class, name]
        self.found = list(found) if found else None  # what a scan finds
        self.scan_seconds = scan_seconds
        self.answer_seconds = answer_seconds   # how long one never paired takes to fail
        self.discovering = 0
        self.powered = 1
        self.asked = []
        self.clients = []
        self.lock = threading.Lock()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.sock.bind(path)
        self.sock.listen(4)
        threading.Thread(target=self._accept, daemon=True).start()

    @staticmethod
    def _addr(text):
        return bytes(int(x, 16) for x in reversed(text.split(":")))

    def _device(self, d):
        return self._addr(d[0]) + struct.pack("<Bbi", d[1], d[2], d[3]) + d[4].encode().ljust(64, b"\0")

    def _adapter(self):
        return struct.pack("<BBBB", 1, self.powered, self.discovering, 0) + bytes(6) + b"ubt0hci".ljust(64, b"\0")

    def _msg(self, kind, serial, result=0, payload=b""):
        return struct.pack("<IHHIiI", self.MAGIC, self.VERSION, kind, serial, result, len(payload)) + payload

    def _push(self, kind, result=0, payload=b""):
        with self.lock:
            for c in list(self.clients):
                try:
                    c.sendmsg([self._msg(kind, 0, result, payload)], [], socket.MSG_EOR)
                except OSError:
                    self.clients.remove(c)

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            with self.lock:
                self.clients.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def power(self, on):
        """The adapter is turned on or off, and whoever is connected hears it."""
        self.powered = 1 if on else 0
        self._push(0x81, 0, self._adapter())

    def code(self, addr, digits):
        """The keyboard being paired wants these typed on it."""
        self._push(0x86, 0, self._addr(addr) + digits.encode().ljust(10, b"\0"))

    def paired(self, addr, result=0):
        """A pairing is over, well or not."""
        self._push(0x85, result, self._addr(addr))

    def _scan_done(self):
        if self.found:
            self.devices.append(list(self.found))
            self._push(0x82, 0, self._device(self.found))
        self.discovering = 0
        self._push(0x81, 0, self._adapter())
        self._push(0x83)

    def _serve(self, c):
        while True:
            try:
                data = c.recv(4096)
            except OSError:
                return
            if len(data) < 20:
                return
            _, _, kind, serial, _, n = struct.unpack("<IHHIiI", data[:20])
            body = data[20:20 + n]

            def reply(k, result=0, payload=b""):
                with self.lock:
                    c.sendmsg([self._msg(k, serial, result, payload)], [], socket.MSG_EOR)

            if kind == 1:                                     # Hello: it can scan and pair
                reply(1, 3)
            elif kind == 2:                                   # GetState
                reply(2, 0, self._adapter())
            elif kind == 6:                                   # ListDevices
                reply(4, len(self.devices), b"".join(self._device(d) for d in self.devices))
            elif kind == 3:                                   # SetPowered
                reply(3)
                self.power(body[:1] == b"\1")
            elif kind == 4:                                   # StartDiscovery
                self.discovering = 1
                reply(3)
                self._push(0x81, 0, self._adapter())
                threading.Timer(self.scan_seconds, self._scan_done).start()
            elif kind == self.FORGET:
                addr = ":".join(f"{b:02X}" for b in reversed(body[:6]))
                self.asked.append((kind, addr))
                self.devices = [d for d in self.devices if d[0] != addr]
                reply(3)
            elif kind in (self.PAIR, self.CONNECT, self.DISCONNECT):
                addr = ":".join(f"{b:02X}" for b in reversed(body[:6]))
                self.asked.append((kind, addr))
                reply(3)
                d = next((d for d in self.devices if d[0] == addr), None)
                if d and d[1] & self.PAIRED and kind != self.PAIR:
                    d[1] = d[1] | self.CONNECTED if kind == self.CONNECT else d[1] & ~self.CONNECTED
                    self._push(0x84, 0, self._device(d))
                else:                                         # never paired: no answer
                    threading.Timer(self.answer_seconds, lambda: self._push(0x85, -64, body[:6])).start()
            else:
                reply(3)

    def close(self):
        self.sock.close()
        with self.lock:
            for c in self.clients:
                c.close()
        try:
            os.unlink(self.path)
        except OSError:
            pass
