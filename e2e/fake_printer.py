#!/usr/bin/env python3
"""A printer that needs no driver, made up for the tests: it answers IPP over HTTP as an IPP
Everywhere or AirPrint printer does, and keeps what it's sent in a folder.

    fake_printer.py FOLDER [--takes pdf,pwg,urf] [--busy N] [--port P] [--color 0|1]
                    [--name NAME] [--fail-jobs] [--no-ranges] [--reasons A,B]

It writes its port to FOLDER/port once it listens. Each job: FOLDER/job-N.data (the document as
sent), FOLDER/job-N.json (its attributes; for a raster, its pages' sizes as read back), and the
job is completed a second after it came (--fail-jobs: aborted). --busy N: the first N print jobs
are answered "busy". Our own (MIT)."""
import http.server, json, os, struct, sys, threading, time

def parse(b):
    """(version, code, request, {name: [values]}, rest) of an IPP message; values as Python ones."""
    ver, code, req = b[0:2], struct.unpack(">H", b[2:4])[0], struct.unpack(">I", b[4:8])[0]
    at, attrs, last, depth = 8, {}, None, 0
    while True:
        t = b[at]; at += 1
        if t < 0x10:
            if t == 3: break
            continue
        n = struct.unpack(">H", b[at:at + 2])[0]; name = b[at + 2:at + 2 + n].decode(); at += 2 + n
        n = struct.unpack(">H", b[at:at + 2])[0]; v = b[at + 2:at + 2 + n]; at += 2 + n
        if t == 0x34: depth += 1; continue
        if t == 0x37: depth -= 1; continue
        if depth: continue
        if t in (0x21, 0x23): v = struct.unpack(">i", v)[0]
        elif t == 0x22: v = bool(v[0])
        elif t == 0x33: v = struct.unpack(">ii", v)
        else: v = v.decode(errors="replace")
        if name: last = name; attrs.setdefault(name, [])
        attrs[last].append(v)
    return ver, code, req, attrs, b[at:]

def attr(tag, name, *values):
    out = b""
    for i, v in enumerate(values):
        if isinstance(v, bool): enc = bytes([v])
        elif isinstance(v, int): enc = struct.pack(">i", v)
        elif isinstance(v, tuple): enc = struct.pack(">iib", *v)
        else: enc = v.encode()
        nm = name.encode() if i == 0 else b""
        out += bytes([tag]) + struct.pack(">H", len(nm)) + nm + struct.pack(">H", len(enc)) + enc
    return out

def answer(req, status, *groups):
    out = b"\x02\x00" + struct.pack(">HI", status, req) + b"\x01" + attr(0x47, "attributes-charset", "utf-8") + attr(0x48, "attributes-natural-language", "en")
    for tag, body in groups:
        out += bytes([tag]) + body
    return out + b"\x03"

def raster_pages(data):
    """The pages of a PWG or URF document as (width, height, bits per pixel, dpi), each read whole."""
    pages = []
    if data[:4] == b"RaS2":
        at = 4
        while at < len(data):
            h = data[at:at + 1796]; at += 1796
            w, hh, bpp, dpi = struct.unpack(">I", h[372:376])[0], struct.unpack(">I", h[376:380])[0], struct.unpack(">I", h[388:392])[0], struct.unpack(">I", h[276:280])[0]
            at = skip(data, at, w, hh, bpp // 8)
            pages.append((w, hh, bpp, dpi))
    elif data[:8] == b"UNIRAST\0":
        count, at = struct.unpack(">I", data[8:12])[0], 12
        for _ in range(count):
            h = data[at:at + 32]; at += 32
            bpp, w, hh, dpi = h[0], *struct.unpack(">III", h[12:24])
            at = skip(data, at, w, hh, bpp // 8)
            pages.append((w, hh, bpp, dpi))
    return pages

def skip(data, at, w, h, ch):
    y = 0
    while y < h:
        y += data[at] + 1; at += 1
        x = 0
        while x < w:
            c = data[at]; at += 1
            if c < 128: x += c + 1; at += ch
            elif c > 128: n = 257 - c; x += n; at += n * ch
            else: raise ValueError("128 in a line")
        if x != w: raise ValueError(f"a line of {x} pixels, not {w}")
    if y != h: raise ValueError(f"{y} lines, not {h}")
    return at

def main():
    a = sys.argv[1:]
    folder = a[0]
    opt = lambda k, d: a[a.index(k) + 1] if k in a else d
    takes = opt("--takes", "pdf,pwg").split(",")
    busy = [int(opt("--busy", "0"))]
    color = opt("--color", "1") == "1"
    name = opt("--name", "Made-up Printer")
    fail = "--fail-jobs" in a
    ranges = "--no-ranges" not in a
    reasons = opt("--reasons", "none").split(",")
    jobs, lock = {}, threading.Lock()
    formats = (["application/pdf"] if "pdf" in takes else []) + (["image/pwg-raster"] if "pwg" in takes else []) + (["image/urf"] if "urf" in takes else []) + ["image/jpeg"]

    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *x): pass
        def body(self):
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                out = b""
                while True:
                    n = int(self.rfile.readline().strip().split(b";")[0], 16)
                    if n == 0: self.rfile.readline(); return out
                    out += self.rfile.read(n); self.rfile.readline()
            return self.rfile.read(int(self.headers.get("Content-Length", 0)))
        def do_POST(self):
            if self.headers.get("Content-Type") != "application/ipp":
                self.send_error(400); return
            _, op, req, at, rest = parse(self.body())
            if op == 0x0B:
                p = attr(0x42, "printer-name", "made-up") + attr(0x41, "printer-info", name) + attr(0x41, "printer-make-and-model", "Made-up Laser 1") \
                    + attr(0x41, "printer-location", "Next to the door") + attr(0x23, "printer-state", 3) + attr(0x22, "printer-is-accepting-jobs", True) \
                    + attr(0x44, "printer-state-reasons", *reasons) \
                    + attr(0x22, "color-supported", color) + attr(0x49, "document-format-supported", *formats) \
                    + attr(0x44, "sides-supported", "one-sided", "two-sided-long-edge", "two-sided-short-edge") \
                    + attr(0x44, "media-supported", "na_letter_8.5x11in", "iso_a4_210x297mm") \
                    + attr(0x44, "print-color-mode-supported", "monochrome", *(["color"] if color else [])) \
                    + attr(0x44, "print-scaling-supported", "auto", "fit") + attr(0x22, "page-ranges-supported", ranges) \
                    + attr(0x34, "media-col-database", "") + attr(0x4A, "", "media-size") + attr(0x34, "", "") + attr(0x37, "", "") + attr(0x37, "", "")
                if "pwg" in takes:
                    p += attr(0x32, "pwg-raster-document-resolution-supported", (150, 150, 3), (300, 300, 3)) \
                       + attr(0x44, "pwg-raster-document-type-supported", "sgray_8", *(["srgb_8"] if color else []))
                if "urf" in takes:
                    p += attr(0x44, "urf-supported", "V1.4", "CP1", "W8", *(["SRGB24"] if color else []), "RS300-600", "DM1")
                out = answer(req, 0, (0x04, p))
            elif op == 0x02:
                with lock:
                    if busy[0] > 0:
                        busy[0] -= 1
                        out = answer(req, 0x0507)
                    else:
                        n = len(jobs) + 1
                        fmt = at.get("document-format", ["application/octet-stream"])[0]
                        info = {k: v for k, v in at.items() if k not in ("attributes-charset", "attributes-natural-language")}
                        if fmt in ("image/pwg-raster", "image/urf"):
                            try: info["pages"] = raster_pages(rest)
                            except Exception as e: info["bad"] = str(e)
                        with open(os.path.join(folder, f"job-{n}.data"), "wb") as f: f.write(rest)
                        with open(os.path.join(folder, f"job-{n}.json"), "w") as f: json.dump(info, f)
                        jobs[n] = (time.time(), fmt)
                        out = answer(req, 0, (0x02, attr(0x21, "job-id", n) + attr(0x23, "job-state", 3)))
            elif op == 0x09:
                n = at.get("job-id", [0])[0]
                with lock: j = jobs.get(n)
                if not j: out = answer(req, 0x0406)
                else:
                    done = time.time() - j[0] > 1
                    state = (8 if fail else 9) if done else 5
                    out = answer(req, 0, (0x02, attr(0x23, "job-state", state) + attr(0x44, "job-state-reasons", "aborted-by-system" if fail and done else "none")))
            else:
                out = answer(req, 0x0501)
            self.send_response(200)
            self.send_header("Content-Type", "application/ipp")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    s = http.server.ThreadingHTTPServer(("127.0.0.1", int(opt("--port", "0"))), H)
    with open(os.path.join(folder, "port.new"), "w") as f: f.write(str(s.server_address[1]))
    os.rename(os.path.join(folder, "port.new"), os.path.join(folder, "port"))
    s.serve_forever()

if __name__ == "__main__":
    main()
