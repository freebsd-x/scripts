"""The Browser and its web engine."""

from . import base
from .base import *  # the plumbing, and the modules it imports
from .fakes import *
from unittest import mock
import contextlib
import http.server
import urllib.parse
import threading
import zlib


def menu_gone(b):
    """The main menu closed, after a press in it: it has a Settings and a Favourites of its own, and
    pressing the panel's while the menu still goes would be aimed at the menu's."""
    wait_for(lambda: "Open in Chromium" not in [t.strip() for t in b.texts()], 5, "the menu to go")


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
        p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), os.path.join(pagedir, "page.html")])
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
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), url("/paint")])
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
        return centre_of(s, colour, tag)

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
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), url("/form")])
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
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), url("/form")])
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
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), url("/form")])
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


def s_websocket(work):
    """A page's WebSocket, carried by xfetch: it opens with the protocol the page offered,
    messages go both ways (the server's first one too, sent with the handshake), the page's
    site's cookie and its origin go with the handshake, and the page's close is answered."""
    GREEN = (40, 200, 40)
    sockets = FakeWebSocketServer()
    site = FakeWebServer(set_cookies={"/socket": ["sid=ws1; Path=/"]})
    script = f"""<script>
        const got = [];
        const s = new WebSocket('ws://localhost:{sockets.port}/chat?room=1', ['echo', 'other']);
        s.binaryType = 'arraybuffer';
        s.onopen = () => {{ s.send('ping'); s.send(new Uint8Array([1, 2, 3])); }};
        s.onmessage = (e) => {{
          got.push(typeof e.data === 'string' ? e.data : Array.from(new Uint8Array(e.data)).join(','));
          if (got.length < 3) return;
          const ok = got.join('|') === 'hello|echo:ping|3,2,1' && s.protocol === 'echo';
          document.getElementById('box').style.background = ok ? 'rgb(40,200,40)' : 'rgb(40,40,220)';
          s.close(1000, 'done');
        }};
        s.onclose = (e) => {{ if (e.code === 1000 && e.wasClean) document.getElementById('after').style.background = 'rgb(40,200,40)'; }};
        </script>"""
    site.pages["/socket"] = ("text/html", f"""<!doctype html><title>Socket</title><body style="margin:0;background:rgb(240,240,240)">
        <div id=box style="width:300px;height:100px;background:rgb(220,40,40)"></div>
        <div id=after style="width:300px;height:100px;background:rgb(220,40,40)"></div>{script}""".encode())
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "websocket") as s:
            s.shell()
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://localhost:{site.port}/socket"])
            # Both boxes green (on_screen samples every fourth pixel: one box alone is about 7,500).
            wait_for(lambda: on_screen(s, GREEN, "echoed") > 11000, 30, "the page's messages echoed and its close answered")
            check(len(sockets.handshakes) == 1, f"handshakes: {sockets.handshakes}")
            h = sockets.handshakes[0]
            check(h["path"] == "/chat?room=1", f"the address: {h}")
            check(h["origin"] == f"http://localhost:{site.port}", f"the origin: {h}")
            check(h["protocols"] == ["echo", "other"], f"the protocols: {h}")
            check("sid=ws1" in h["cookie"], f"the page's site's cookie didn't go with it: {h}")
            check(sockets.closes == [(1000, "done")], f"the page's close: {sockets.closes}")
            p.terminate()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()
        sockets.close()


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
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), local("/login")])
            wait_for(lambda: on_screen(s, GREEN, "login") > 1000, 30, "the sign-in page")
            p.terminate()
            wait_for(lambda: on_screen(s, GREEN, "login-gone") < 100, 10, "the sign-in window to close")
            # The next page on that site gets it back, and so does the page's own image.
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), local("/me")])
            wait_for(lambda: any(path == "/me" for path, _ in site.cookies), 30, "the next page to be asked for")
            wait_for(lambda: on_screen(s, GREEN, "me") > 1000 or on_screen(s, RED, "me-red") > 1000, 30, "the next page")
            check(on_screen(s, GREEN, "me-check") > 1000, f"the cookie didn't come back: {site.cookies}")
            wait_for(lambda: any(path == "/own.png" for path, _ in site.cookies), 15, "the page's own image")
            own = [c for path, c in site.cookies if path == "/own.png"][-1]
            check("sid=abc123" in own and "temp=1" in own, f"the site's own image went without its cookies: {own!r}")
            p.terminate()
            # Another site's page loading a file from it: no cookie goes along.
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), other("/elsewhere")])
            wait_for(lambda: any(path == "/track.png" for path, _ in site.cookies), 30, "the other site's page to load the file")
            tracked = [c for path, c in site.cookies if path == "/track.png"][-1]
            check("sid" not in tracked, f"a cookie went to a third party: {tracked!r}")
            p.terminate()
            # A redirect within the site keeps its cookies (xfetch follows those itself).
            site.redirects["/home"] = "/me"
            asked = len(site.cookies)
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), local("/home")])
            wait_for(lambda: any(path == "/me" for path, _ in site.cookies[asked:]), 30, "the redirect to be followed")
            sent = [c for path, c in site.cookies[asked:] if path == "/me"][-1]
            check("sid=abc123" in sent, f"a redirect within the site lost its cookies: {sent!r}")
            p.terminate()
            # One from another site doesn't: that process is the other site's, and what the
            # first site shows its user mustn't come back to it.
            site.redirects["/hop"] = local("/me")
            asked = len(site.cookies)
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), other("/hop")])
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
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), local("/to-other")])
            wait_for(lambda: on_screen(s, YELLOW, "link") > 1000, 30, "the page with the link")
            Pointer().click(*centre_of(s, YELLOW, "link-at"))
            wait_for(lambda: p.poll() is not None, 30, "the first process to hand the link on and end")
            wait_for(lambda: on_screen(s, BLUE, "other-site") > 1000, 30, "the other site's page in its own process")
            # Kept on disk, for the user alone.
            jar = data_of(s.home, "desktop", "cookies.txt")
            wait_for(lambda: os.path.exists(jar) and "abc123" in open(jar).read(), 15, "the cookie to be written down")
            check(oct(os.stat(jar).st_mode & 0o777) == "0o600", f"the cookie file is {oct(os.stat(jar).st_mode & 0o777)}")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_webcache(work):
    """A page's files kept between visits, as their server allows: one good for an hour
    isn't asked for again; one to be checked is, and its 304 is enough; a private one and
    the page itself come anew each time. Another site's page doesn't find them, and the
    Browser's settings clear them."""
    GREEN, BLUE = (40, 180, 90), (40, 40, 220)
    box = lambda c: f"document.body.insertAdjacentHTML('beforeend','<div style=\"width:300px;height:100px;background:rgb({c})\"></div>')".encode()
    page = b"<!doctype html><title>Kept</title><link rel=stylesheet href=/check.css><body style=margin:0><div id=c></div><script src=/hour.js></script><script src=/mine.js></script>"
    site = FakeWebServer(
        extra={"/page": ("text/html", page), "/hour.js": ("text/javascript", box("40,180,90")),
               "/check.css": ("text/css", b"#c{width:300px;height:100px;background:rgb(40,40,220)}"), "/mine.js": ("text/javascript", box("230,200,40"))},
        headers={"/page": [("Cache-Control", "max-age=3600")], "/hour.js": [("Cache-Control", "public, max-age=3600")],
                 "/check.css": [("Cache-Control", "no-cache"), ("ETag", '"v1"')], "/mine.js": [("Cache-Control", "private, max-age=3600")]})
    local = f"http://localhost:{site.port}"
    site.pages["/elsewhere"] = ("text/html", f"<!doctype html><title>Other</title><body style=margin:0><script src='{local}/hour.js'></script>".encode())
    YELLOW = (230, 200, 40)
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webcache") as s:
            s.shell()
            kept = os.path.join(s.home, ".cache", "freebsdx", "web")
            files = lambda: [f for f in os.listdir(kept) if not f.endswith(".part")] if os.path.isdir(kept) else []
            view = lambda url: s.start("xwebview", [os.path.join(base.OUT, "xwebview"), url])
            def visit(url, tag, colours):
                # What was asked for, once the page is all there; then its window closed.
                # (The tab open when the last one ended would come back behind it.)
                for f in glob.glob(s.home + "/.local/share/**/session", recursive=True):
                    os.unlink(f)
                asked = len(site.requests)
                p = view(url)
                for i, c in enumerate(colours):
                    wait_for(lambda: on_screen(s, c, f"{tag}{i}") > 1000, 30, f"{tag}: colour {c}")
                p.terminate()
                wait_for(lambda: on_screen(s, colours[0], f"{tag}-gone") < 100, 10, f"{tag}: the window to close")
                return site.requests[asked:]
            all_three = (GREEN, BLUE, YELLOW)
            first = visit(local + "/page", "first", all_three)
            check(all(first.count(p) == 1 for p in ("/page", "/hour.js", "/check.css", "/mine.js")), f"the first visit asked for {first}")
            wait_for(lambda: len(files()) == 2, 10, f"two files kept: {files()}")
            check(oct(os.stat(kept).st_mode & 0o777) == "0o700", "others can read the folder")
            again = visit(local + "/page", "again", all_three)
            check("/hour.js" not in again, f"asked for again: {again}")
            check(all(again.count(p) == 1 for p in ("/page", "/check.css", "/mine.js")), f"the second visit asked for {again}")
            check(site.unchanged == ["/check.css"], f"answered 304: {site.unchanged}")
            # Another site's page (127.0.0.1's) with the first's file: not told it's here.
            other = visit(f"http://127.0.0.1:{site.port}/elsewhere", "other", (GREEN,))
            check("/hour.js" in other, f"another site's page found the kept one: {other}")
            wait_for(lambda: len(files()) == 3, 10, f"its own copy: {files()}")

            # Cleared from the Browser's settings.
            b = MouseDriver(s, "browser", local + "/page")
            shown = lambda: [t.strip() for t in b.texts()]
            says = lambda what: wait_for(lambda: any(what in x for x in shown()), 8, f"{what!r} shown: {shown()[-24:]}")
            wait_for(lambda: on_screen(s, GREEN, "b0") > 1000, 20, "the page in the Browser")
            time.sleep(1.0 * base.TIME_SCALE)
            check(len(files()) == 3, f"before clearing: {files()}")
            b.press("⋮")  # the main menu, then its Favourites
            b.press("Favourites")
            menu_gone(b)
            says("Favourites")
            b.press("Settings")
            says("Clear saved files")
            b.press("Clear saved files")
            says("Saved files cleared")
            on_screen(s, GREEN, "settings")                     # (a picture, to look at)
            wait_for(lambda: not files(), 5, f"none left: {files()}")
            b.c.close()
            check(kill_session(os.path.join(base.OUT, "browser")) >= 1, "the Browser's process")
            wait_for(lambda: on_screen(s, GREEN, "b-gone") < 100, 15, "the Browser to close")
            check("/hour.js" in visit(local + "/page", "after", all_three), "not asked for after clearing")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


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
        return centre_of(s, colour, tag)

    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webscript") as s:
            s.shell()
            keys = connect()
            def press(code, ch=0):
                for state in (1, 0):
                    keys.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, 0, ch)))
                    time.sleep(0.05)
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), url("/script")])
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
            s.start("busy", [os.path.join(base.OUT, "xwebview"), url("/busy")])
            wait_for(lambda: "/data.json?after" in site.requests, 60, "the busy page's fetch")
            check("/dot.png?early" in site.requests[:site.requests.index("/data.json?after")], "a picture waited for the script that named it")
            # An async script that's slow to come holds nothing up, and runs when it's here.
            site.pages["/ads"] = ("text/html", f"""<!doctype html><title>Ads</title><body style="margin:0"><script async src=/ad.js></script>
                <div style="height:300px;background:{rgb(TEAL)}"></div><script>fetch('/data.json?own');</script>""".encode())
            site.pages["/ad.js"] = ("text/javascript", f"document.body.style.background = '{rgb(LIME)}';".encode())
            s.start("ads", [os.path.join(base.OUT, "xwebview"), url("/ads")])
            wait_for(lambda: on_screen(s, TEAL, "ads") > 1000, 30, "the page with a slow async script")
            wait_for(lambda: "/data.json?own" in site.requests, 10, "its own script")
            check(on_screen(s, LIME, "ads-early") < 100, "the page waited for an async script")
            wait_for(lambda: on_screen(s, LIME, "ads-late") > 1000, 20, "what the async script does")
            # Its own scripts run in order as they come: a slow one holds up only what follows.
            site.pages["/turns"] = ("text/html", f"""<!doctype html><title>Turns</title><body style="margin:0">
                <script>document.body.style.background = '{rgb(TEAL)}';</script><script defer src=/ad.js></script>
                <script defer src=/last.js></script><script>fetch('/data.json?first');</script>""".encode())
            site.pages["/last.js"] = ("text/javascript", f"if (document.body.style.background.includes('{LIME[0]}')) fetch('/data.json?last');".encode())
            s.start("turns", [os.path.join(base.OUT, "xwebview"), url("/turns")])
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
        delays={"/mono.woff": 4 * base.TIME_SCALE},
    )
    url = lambda path: f"http://127.0.0.1:{site.port}{path}"

    # What layout says those lines should measure, with the fonts as plain files.
    probe = os.path.join(fonts, "probe.html")
    with open(probe, "w") as f:
        f.write(f"""<!doctype html><style>@font-face{{font-family:Web;src:url(mono-bold.woff)}}
            @font-face{{font-family:Inline;src:url(serif.woff)}}{style}</style>
            <div style="font-family:Web">MMMMMMMM</div><div style="font-family:Inline">MMMMMMMM</div>""")
    tool = subprocess.run([os.path.join(base.OUT, "sdk/xweb/xweb_layout"), probe, "800", "600"], capture_output=True, text=True, check=True).stdout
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
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), url("/fonts")])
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
                wait_for(lambda: on_screen(s, TEAL, "aim") > 0, 15, "the link")   # (a busy machine can miss a picture)
                return centre_of(s, TEAL, "aim")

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
        # Unless told otherwise, a page can't reach this machine. (Not told by a scenario
        # run before this one.)
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        with Session(work, "webnav-private") as s:
            s.shell()
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), url("/first")])
            wait_for(lambda: "Capsicum sandbox active" in s.read_log("xwebview"), 20, "the browser to enter its sandbox")
            time.sleep(4 * base.TIME_SCALE)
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
            p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), url("/first")])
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
                return centre_of(s, rgb, tag)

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
        mouse.click(cols[-1] - 22, red_rows[0] - CHROMIUM_BUTTONS)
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
        wait_for(lambda: procs_running(os.path.join(base.OUT, "browser")) == 1, 10, "the Browser alone to show the page")
        o = open(os.path.join(s.logs, "ours.ppm"), "rb").read().split(b"\n", 3)
        ow, oh = map(int, o[1].split())
        near = lambda x, y: all(abs(o[3][(y * ow + x) * 3 + i] - ORANGE[i]) < 12 for i in range(3))
        rows = [y for y in range(0, oh, 2) if any(near(x, y) for x in range(0, ow, 16))]
        top = min(rows)
        xs = [x for x in range(ow) if near(x, top + 4)]
        mouse = Pointer()
        # "Open in Chromium": the last row of the main menu (⋮, at the toolbar's right end; the
        # window's buttons are in the tab row above). Rows of 42 with three lines between: the
        # eleventh row's middle is 455 below the page's top.
        mouse.click(max(xs) - 24, top - 22)
        time.sleep(1.0 * base.TIME_SCALE)
        mouse.click(max(xs) - 73, top + 455)
        mouse.close()
        wait_for(lambda: chrome(), 60, "Open in Chromium to start Chromium")
        # Ours closed, the page still shows: Chromium has it.
        kill_session("(^|/)" + re.escape(os.path.basename(base.OUT)) + "/browser( |$)")
        wait_for(lambda: procs_running(os.path.join(base.OUT, "browser")) == 0, 10, "our engine's window to close")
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


def s_chromium_menus(work):
    """Two windows of Chromium: once one is closed, what's typed goes to the other (it went
    nowhere till that was clicked). A menu opened at the bottom right corner is all on the
    screen, over the taskbar. And a page opened from the desktop brings Chromium's
    window, put away, back to the front."""
    engine = "/usr/local/bin/chrome"
    if not os.access(engine, os.X_OK):
        print("  (chromium isn't installed: nothing to test)")
        return
    RED, GREEN, PURPLE = (220, 40, 40), (40, 200, 40), (200, 40, 200)
    with Session(work, "chromium-menus", browser_engine=engine) as s:
        s.shell()
        pages = {}
        for name, rgb in (("one", RED), ("two", PURPLE)):
            pages[name] = os.path.join(s.home, name + ".html")
            with open(pages[name], "w") as f:
                f.write(f"""<!doctype html><title>{name}</title>
<body style="margin:0;height:100vh;background:rgb{rgb}"><script>
addEventListener("keydown", e => {{ if (e.key == "a") document.body.style.background = "rgb{GREEN}"; }});
</script>""")
        launch_with_file("com.freebsdx.browser", "chromium:" + pages["one"])
        wait_for(lambda: on_screen(s, RED, "one") > 5000, 60, "the page in Chromium")
        time.sleep(1.5 * base.TIME_SCALE)                    # (its opening animation)

        c = connect()
        def press(code, ch=0, mods=0):
            for state in (1, 0):
                c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, mods, ch)))
                time.sleep(0.06 * base.TIME_SCALE)
        titles = lambda: s.read_log("compositor").count("App Surface CREATED")
        before = titles()
        press(49, ord("n"), 2)                                # Ctrl+N: a second window, over the first
        wait_for(lambda: titles() > before, 20, "a second window")
        time.sleep(1.5 * base.TIME_SCALE)
        press(17, ord("w"), 2)                                # Ctrl+W: its only tab, so it's gone
        wait_for(lambda: on_screen(s, RED, "alone") > 20000, 15, "the second window to close")
        time.sleep(0.5 * base.TIME_SCALE)
        press(30, ord("a"))
        wait_for(lambda: on_screen(s, GREEN, "typed") > 5000, 10, "what's typed to go to the window that's left")

        def picture(tag):
            on_screen(s, GREEN, tag)
            parts = open(os.path.join(s.logs, tag + ".ppm"), "rb").read().split(b"\n", 3)
            w, h = map(int, parts[1].split())
            green = lambda x, y: all(abs(parts[3][(y * w + x) * 3 + i] - GREEN[i]) < 12 for i in range(3))
            return w, h, green
        w, h, green = picture("corner")
        rows = [y for y in range(h) if sum(green(x, y) for x in range(0, w, 32)) >= 6]
        cols = [x for x in range(w) if green(x, rows[len(rows) // 2])]
        x, y = cols[-1] - 12, rows[-1] - 12
        mouse = Pointer()
        mouse.to(x, y)
        for down in (1, 0):
            mouse._inject(INPUT_MOUSE_BUTTON, 273, down)      # the right button
        # It opens up from there (there's more room than below), or as far down as it can.
        wait_for(lambda: not picture("menu")[2](x - 60, y - 60) or not picture("menu")[2](x + 0, y - 60), 10,
                 "the menu to open on the screen")
        press(1, 27)                                          # Esc
        wait_for(lambda: picture("menu-gone")[2](x, y - 60), 10, "the menu to close")

        # Put away with the rest (Super+D), a click on the desktop, and a page opened.
        press(32, 0, 8)
        wait_for(lambda: on_screen(s, GREEN, "away") < 100, 10, "Super+D to put the window away")
        mouse.click(w // 2, h // 2)
        mouse.close()
        launch_with_file("com.freebsdx.browser", "chromium:" + pages["two"])
        wait_for(lambda: on_screen(s, PURPLE, "two") > 5000, 20, "the page opened to bring Chromium to the front")
        press(30, ord("a"))
        wait_for(lambda: on_screen(s, GREEN, "two-typed") > 5000, 10, "what's typed to go there")
        c.close()
        for pid in session_pids("ozone-platform=wayland"):
            try:
                os.kill(int(pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
        wait_for(lambda: not session_pids("ozone-platform=wayland"), 20, "Chromium to end")


def s_wayland_menus(work):
    """A Wayland program's menus, dialogs and parts: each click is told to what's drawn there,
    with its place on that. (A menu was looked for as far from the screen's corner as it is
    from its window's, a menu's own submenu wasn't drawn, and a dialog was drawn over a
    window that got its clicks.) A part that lets the pointer through does, and one moved
    without a new picture is moved."""
    from . import wl
    # (None the bytes of another from the second on: looked for in a row, that would be found.)
    RED, GREEN, BLUE = (210, 30, 50), (50, 190, 70), (30, 60, 220)
    PURPLE, YELLOW, CYAN = (180, 40, 160), (215, 200, 20), (60, 170, 185)
    with Session(work, "wayland-menus") as s:
        s.shell()
        path = os.path.join(s.runtime, "wayland-0")
        wait_for(lambda: os.path.exists(path), 15, "the Wayland bridge")

        def area(rgb, tag):
            """Where this colour is on the screen: (left, top, right, bottom), or None."""
            if on_screen(s, rgb, tag) < 200:
                return None
            head = open(os.path.join(s.logs, tag + ".ppm"), "rb").read().split(b"\n", 3)
            w, h = map(int, head[1].split())
            line = bytes(rgb)
            rows = [y for y in range(h) if head[3].find(line * 20, y * w * 3, (y + 1) * w * 3) >= 0]
            if not rows:
                return None
            row = lambda y: head[3][y * w * 3:(y + 1) * w * 3]
            left = min(row(y).find(line * 20) for y in rows) // 3
            right = max(row(y).rfind(line * 20) for y in rows) // 3 + 20
            return (left, rows[0], right, rows[-1] + 1)

        def rests(rgb, tag, what):
            last = [None]
            def there():
                now = area(rgb, tag)
                same, last[0] = now is not None and now == last[0], now
                return same
            wait_for(there, 15, what)
            return last[0]

        mouse = Pointer()
        def pressed(x, y, what):
            before = len(app.presses)
            mouse.click(x, y)
            wait_for(lambda: len(app.presses) > before, 5, "a click on " + what)
            return app.presses[-1]
        def lands(x, y, name, on_x, on_y, what):
            who, px, py = pressed(x, y, what)
            check(who == name and abs(px - on_x) <= 1.5 and abs(py - on_y) <= 1.5,
                  f"a click on {what} was told to {who} at {px:.0f}, {py:.0f}, not to {name} at {on_x}, {on_y}")

        app = wl.Wayland(path)
        try:
            main = app.window("main", 700, 500, RED)
            x, y = rests(RED, "main", "the window")[:2]
            check(x > 20 and y > 20, f"the window is in the screen's corner ({x}, {y}): nothing would be tested")
            lands(x + 30, y + 40, "main", 30, 40, "the window")

            # A menu that reaches out of the window, and its submenu.
            menu = app.menu("menu", main, 600, 100, 200, 200, BLUE)
            at = rests(BLUE, "menu", "the menu")
            check(at[:2] == (x + 600, y + 100), f"the menu is at {at[:2]}, the window at {(x, y)}")
            lands(at[0] + 150, at[1] + 50, "menu", 150, 50, "the menu, out of its window")
            lands(at[0] + 20, at[1] + 150, "menu", 20, 150, "the menu, over its window")
            check(not app.done, "a click on the menu closed it")
            sub = app.menu("submenu", menu, 190, 40, 100, 100, GREEN)
            at = rests(GREEN, "submenu", "the menu's submenu")
            check(at[:2] == (x + 790, y + 140), f"the submenu is at {at[:2]}, the window at {(x, y)}")
            lands(at[0] + 60, at[1] + 70, "submenu", 60, 70, "the submenu")
            app.close(sub)
            app.close(menu)
            wait_for(lambda: not area(BLUE, "closed"), 5, "the menu to go")

            # A part that lets the pointer through (a video on a page), and one that doesn't.
            seen = app.part("seen", main, 50, 300, 100, 100, PURPLE, through=True)
            at = rests(PURPLE, "part", "the part")
            check(at[:2] == (x + 50, y + 300), f"the part is at {at[:2]}, the window at {(x, y)}")
            lands(at[0] + 20, at[1] + 30, "main", 70, 330, "a part that lets the pointer through")
            app.move_part(seen, main, 250, 320)
            wait_for(lambda: (area(PURPLE, "moved") or (0, 0))[:2] == (x + 250, y + 320), 5, "the part to be moved")
            app.part("takes", main, 400, 300, 100, 100, CYAN)
            at = rests(CYAN, "takes", "the other part")
            lands(at[0] + 20, at[1] + 30, "takes", 20, 30, "a part that takes clicks")
            wait_for(lambda: app.typing == "main", 5, "what's typed to go to the part's window")

            # A dialog, then another window over both: what's seen there is what's clicked.
            app.window("dialog", 300, 200, YELLOW, parent=main)
            at = rests(YELLOW, "dialog", "the dialog")
            lands(at[0] + 100, at[1] + 100, "dialog", 100, 100, "the dialog")
            app.window("other", 900, 700, BLUE)
            over = rests(BLUE, "other", "the other window")
            check(not area(YELLOW, "under"), "the dialog is over another program's window")
            px, py = at[0] + 100, at[1] + 100
            lands(px, py, "other", px - over[0], py - over[1], "the window over the dialog")
            check(not app.error, f"the bridge said: {app.error}")
        finally:
            mouse.close()
            app.end()


def s_chromium_pick(work):
    """A drop-down in a window of Chromium that isn't in the corner of the screen: the choice
    clicked is the one that's taken. (It was looked for as far from the screen's corner as it
    is from the window's, so the click went to the page and only closed it.)"""
    engine = "/usr/local/bin/chrome"
    if not os.access(engine, os.X_OK):
        print("  (chromium isn't installed: nothing to test)")
        return
    RED, GREEN, BLUE, PURPLE = (220, 40, 40), (40, 200, 40), (40, 40, 220), (200, 40, 200)
    with Session(work, "chromium-pick", browser_engine=engine) as s:
        s.shell()
        page = os.path.join(s.home, "pick.html")
        with open(page, "w") as f:
            f.write(f"""<!doctype html><title>Pick</title>
<body style="margin:0;height:100vh;background:rgb{RED}">
<select style="position:absolute;left:40%;top:30%;width:200px;height:40px;font-size:24px;background:rgb{PURPLE};color:rgb{PURPLE};border:0"
 onchange="document.body.style.background = this.value">
<option value="white" style="background:rgb{PURPLE};color:rgb{PURPLE}">One</option>
<option value="rgb{GREEN}" style="background:rgb{BLUE};color:rgb{BLUE}">Two</option>
<option value="black" style="background:rgb{PURPLE};color:rgb{PURPLE}">Three</option></select>""")
        launch_with_file("com.freebsdx.browser", "chromium:" + page)

        def middle(rgb, tag, least):
            """The middle of what's this colour on the screen, or None."""
            if on_screen(s, rgb, tag) < least:
                return None
            head = open(os.path.join(s.logs, tag + ".ppm"), "rb").read().split(b"\n", 3)
            w, h = map(int, head[1].split())
            px = head[3]
            at = [(x, y) for y in range(0, h, 4) for x in range(0, w, 4)
                  if all(abs(px[(y * w + x) * 3 + i] - rgb[i]) < 12 for i in range(3))]
            return (sorted(x for x, _ in at)[len(at) // 2], sorted(y for _, y in at)[len(at) // 2]) if at else None

        wait_for(lambda: middle(RED, "page", 5000), 60, "the page in Chromium")
        time.sleep(1.5 * base.TIME_SCALE)                    # (its opening animation)
        field = middle(PURPLE, "field", 1000)
        check(field, "the drop-down isn't there")
        mouse = Pointer()
        mouse.click(*field)
        wait_for(lambda: middle(BLUE, "open", 300), 10, "the drop-down to open")
        time.sleep(0.5 * base.TIME_SCALE)
        mouse.click(*middle(BLUE, "open", 300))
        wait_for(lambda: middle(GREEN, "picked", 5000), 10, "the choice clicked to be taken")
        mouse.close()
        for pid in session_pids("ozone-platform=wayland"):
            try:
                os.kill(int(pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
        wait_for(lambda: not session_pids("ozone-platform=wayland"), 20, "Chromium to end")


def s_chromium_pointer(work):
    """A page in Chromium that takes the pointer (a game, a 3D view) hears of movement on
    past the screen's edge, and Esc gives the pointer back."""
    engine = "/usr/local/bin/chrome"
    if not os.access(engine, os.X_OK):
        print("  (chromium isn't installed: nothing to test)")
        return
    RED, GREEN, BLUE, PURPLE = (220, 40, 40), (40, 200, 40), (40, 40, 220), (200, 40, 200)
    with Session(work, "chromium-pointer", browser_engine=engine) as s:
        s.shell()
        page = os.path.join(s.home, "hold.html")
        with open(page, "w") as f:
            f.write(f"""<!doctype html><title>hold</title>
<body style="margin:0;height:100vh;background:rgb{RED}"><script>
const show = c => document.body.style.background = c;
let far = 0, had = false;
addEventListener("mousedown", () => document.body.requestPointerLock());
document.addEventListener("pointerlockchange", () => {{
  if (document.pointerLockElement) {{ had = true; far = 0; show("rgb{GREEN}"); }} else if (had) show("rgb{PURPLE}");
}});
addEventListener("mousemove", e => {{
  if (document.pointerLockElement && (far += e.movementX) > 6000) show("rgb{BLUE}");
}});
</script>""")
        launch_with_file("com.freebsdx.browser", "chromium:" + page)
        wait_for(lambda: on_screen(s, RED, "page") > 5000, 60, "the page in Chromium")
        time.sleep(1.5 * base.TIME_SCALE)                    # (its opening animation)
        parts = open(os.path.join(s.logs, "page.ppm"), "rb").read().split(b"\n", 3)
        w, h = map(int, parts[1].split())
        mouse = Pointer()
        mouse.click(w // 2, h // 2)
        wait_for(lambda: on_screen(s, GREEN, "held") > 5000, 10, "the page to get the pointer")
        for _ in range(80):                                   # 8000: several screens' width
            mouse._inject(INPUT_MOUSE_MOVE, 100, 0)
        wait_for(lambda: on_screen(s, BLUE, "far") > 5000, 10, "the page to hear of all the movement")
        c = connect()
        for state in (1, 0):
            c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 1, state, 0, 27)))   # Esc
            time.sleep(0.06 * base.TIME_SCALE)
        c.close()
        wait_for(lambda: on_screen(s, PURPLE, "given back") > 5000, 10, "Esc to give the pointer back")
        mouse.close()
        for pid in session_pids("ozone-platform=wayland"):
            try:
                os.kill(int(pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
        wait_for(lambda: not session_pids("ozone-platform=wayland"), 20, "Chromium to end")


def s_chromium_typing(work):
    """What's typed in Chromium is what the desktop's own apps would get: Hangul, Caps Lock, the
    number pad, the layout that's set (with its AltGr); and a key held down types again at the
    rate that's set, not that and Chromium's own on top."""
    engine = "/usr/local/bin/chrome"
    if not os.access(engine, os.X_OK):
        print("  (chromium isn't installed: nothing to test)")
        return
    RED = (220, 40, 40)
    with Session(work, "chromium-typing", browser_engine=engine, config="keymap.layout=de\n") as s:
        s.shell()
        page = os.path.join(s.home, "typing.html")
        with open(page, "w") as f:
            f.write(f"""<!doctype html><meta charset="utf-8"><title>empty</title>
<body style="margin:0;height:100vh;background:rgb{RED}"><input id="t" autofocus style="font-size:40px"><script>
const t = document.getElementById("t"), say = w => document.title = "[" + w + "]";
let since = 0, times = 0;
t.addEventListener("input", () => say(t.value));
addEventListener("keydown", e => {{ if (e.code == "KeyX") {{ if (!since) since = e.timeStamp; ++times; }} }});
addEventListener("keyup", e => {{ if (e.code == "KeyX") say("held " + (times - 1) + " in " + Math.round(e.timeStamp - since)); }});
</script>""")
        launch_with_file("com.freebsdx.browser", "chromium:" + page)
        wait_for(lambda: on_screen(s, RED, "page") > 5000, 60, "the page in Chromium")
        time.sleep(1.5 * base.TIME_SCALE)                    # (its opening animation)
        c = connect()
        def send(code, state, ch=0, mods=0):
            c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, code, state, mods, ch)))
            time.sleep(0.05 * base.TIME_SCALE)
        def press(code, ch=0, mods=0):
            send(code, 1, ch, mods)
            send(code, 0, 0, mods)
        titles = lambda: re.findall(r"title: \[(.*?)\]", open(base.SOCK + ".bridge.log", encoding="utf-8", errors="replace").read())
        says = lambda want: wait_for(lambda: titles()[-1:] == [want], 10, f"{want!r} in the field: {titles()[-4:]}")
        HANGUL = 122
        press(HANGUL)
        for code, ch in ((34, "g"), (37, "k"), (31, "s"), (19, "r"), (50, "m"), (33, "f")):
            press(code, ord(ch))
        press(57, 32)
        says("한글 ")
        press(34, ord("g")); press(37, ord("k"))
        press(14)                                             # Backspace: the syllable's last letter
        says("한글 ㅎ")
        press(14)
        says("한글 ")
        press(HANGUL)
        press(30, ord("A"))                                   # Caps Lock is on: turned on in another window
        press(71, ord("7"))                                   # on the number pad
        press(21, ord("z"))                                   # Y's place, on a German keyboard
        send(100, 1, 0, 4)
        press(16, ord("@"), 4)                                # AltGr+Q
        send(100, 0)
        press(30, ord("a"))
        says("한글 A7z@a")
        send(45, 1, ord("x"))
        time.sleep(1.5 * base.TIME_SCALE)
        send(45, 0)
        wait_for(lambda: titles()[-1:] and titles()[-1].startswith("held "), 10, f"the held key to be let go: {titles()[-3:]}")
        again, ms = map(int, re.findall(r"\d+", titles()[-1]))
        most = 3 + 1.3 * max(0, ms - 500) / 33                # (as the desktop is set: after 500 ms, every 33)
        assert 3 <= again <= most, f"a held key typed again {again} times in {ms} ms, not {most:.0f} at most"
        c.close()
        for pid in session_pids("ozone-platform=wayland"):
            try:
                os.kill(int(pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
        wait_for(lambda: not session_pids("ozone-platform=wayland"), 20, "Chromium to end")


def s_terminal_link(work):
    """A link clicked in the Terminal opens in the Browser, and so does what a program there
    opens (by $BROWSER)."""
    site = FakeWebServer(extra={"/clicked": ("text/html", b"<!doctype html>clicked"), "/run": ("text/html", b"<!doctype html>run")})
    saved = {k: os.environ.get(k) for k in ("SHELL", "BROWSER")}
    os.environ["SHELL"] = "/bin/sh"
    os.environ.pop("BROWSER", None)
    os.environ["FBX_TEST_WEB_LOCAL"] = "1"
    try:
        with Session(work, "terminal-link") as s:
            s.shell()
            asked = lambda path: any(path in r for r in site.requests)
            term = MouseDriver(s, "terminal")
            w, h = term.size()
            # The link on every line; then, when the Browser has come to the front, the program's.
            term.type(f"yes http://127.0.0.1:{site.port}/clicked | head -80; until test -e go; do sleep 1; done; $BROWSER http://127.0.0.1:{site.port}/run")
            term.enter()
            time.sleep(1.0 * base.TIME_SCALE)
            term.ptr.to(term.ox + 100, term.oy + h // 2)
            for down in (1, 0):
                term.ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, down, mods=2)      # (Ctrl held)
            wait_for(lambda: asked("/clicked"), 20, "the Browser to open the link")
            open(os.path.join(s.home, "go"), "w").close()
            wait_for(lambda: asked("/run"), 20, "the Browser to open what a program asked for")
            term.close()
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_chromium_open(work):
    """What Chromium asks xdg-open for (a download's Open, and Show in folder) opens in this
    desktop's own apps. The engine here is a script that asks as Chromium does."""
    engine = os.path.join(work, "asks.sh")
    with open(engine, "w") as f:
        f.write('#!/bin/sh\nxdg-open "$HOME/a letter.txt"\nxdg-open "file://$HOME/My%20Files"\nxdg-open "$HOME/none.txt" 2>"$HOME/said"\necho $? >"$HOME/done"\n')
    os.chmod(engine, 0o755)
    with Session(work, "chromium-open", browser_engine=engine) as s:
        s.shell()
        with open(os.path.join(s.home, "a letter.txt"), "w") as f:
            f.write("dear all")
        os.makedirs(os.path.join(s.home, "My Files"))
        files = set(session_pids("files", exact=True))        # (the desktop's icons are one)
        launch_with_file("com.freebsdx.browser", "chromium:https://example.invalid/")
        wait_for(lambda: session_pids("texteditor", exact=True), 15, "the file to open in Text Editor")
        wait_for(lambda: set(session_pids("files", exact=True)) - files, 15, "the folder to open in Files")
        done = os.path.join(s.home, "done")
        wait_for(lambda: os.path.exists(done) and open(done).read().strip(), 10, "xdg-open to end")
        check(open(done).read().strip() != "0", "a file that isn't there was said to be opened")


def s_chromium_drag(work):
    """Something dragged in a page in Chromium is dropped where the page takes it, and one let
    go elsewhere is over: the mouse still works after both. And a file dragged from the desktop
    onto the page is the page's. Scrolled across, as on a touchpad, it hears that too.
    And where the page has no pointer, there is none."""
    engine = "/usr/local/bin/chrome"
    if not os.access(engine, os.X_OK):
        print("  (chromium isn't installed: nothing to test)")
        return
    RED, GREEN, PURPLE, CYAN, YELLOW = (220, 40, 40), (40, 200, 40), (200, 40, 200), (40, 200, 200), (220, 220, 40)
    BOX, HOLE, BROWN = (40, 40, 220), (120, 120, 120), (130, 80, 30)
    with Session(work, "chromium-drag", browser_engine=engine) as s:
        s.shell()
        page = os.path.join(s.home, "drag.html")
        write_png(os.path.join(s.home, "pointer.png"), 24, 24, (250, 120, 0))
        with open(page, "w") as f:
            f.write(f"""<!doctype html><title>drag</title>
<style>body{{margin:0;height:100vh;background:rgb{RED}}} div{{position:absolute;top:40px;width:200px;height:200px}}
#c{{left:290px;width:100px;cursor:none}} #d{{left:290px;width:100px;top:300px;cursor:url(pointer.png) 8 4,crosshair}} #a{{left:40px;background:rgb{BOX}}} #b{{left:440px;background:rgb{HOLE}}}</style>
<div id="c"></div><div id="d"></div><div id="a" draggable="true"></div><div id="b"></div><script>
const show = c => document.body.style.background = c, a = document.getElementById("a"), b = document.getElementById("b");
let drops = 0, ends = 0;
a.addEventListener("dragstart", e => e.dataTransfer.setData("text/plain", "hello"));
a.addEventListener("dragend", () => ++ends);
b.addEventListener("dragover", e => e.preventDefault());
b.addEventListener("drop", async e => {{
  e.preventDefault();
  const file = e.dataTransfer.files[0];
  if (file) {{ if (file.name == "a letter.txt" && await file.text() == "dear all") show("rgb{YELLOW}"); }}
  else if (e.dataTransfer.getData("text/plain") == "hello") {{ ++drops; show("rgb{GREEN}"); }}
}});
addEventListener("wheel", e => {{ if (e.deltaX > 0 && e.deltaY == 0) show("rgb{BROWN}"); }});
document.addEventListener("click", () => {{
  if (ends == 1 && drops == 1) show("rgb{PURPLE}");
  if (ends == 2 && drops == 1) show("rgb{CYAN}");
}});
</script>""")
        launch_with_file("com.freebsdx.browser", "chromium:" + page)
        wait_for(lambda: on_screen(s, RED, "page") > 5000, 60, "the page in Chromium")
        time.sleep(1.5 * base.TIME_SCALE)                    # (its opening animation)
        on_screen(s, RED, "page")
        parts = open(os.path.join(s.logs, "page.ppm"), "rb").read().split(b"\n", 3)
        w, h = map(int, parts[1].split())
        def middle(rgb):
            at = [(x, y) for y in range(0, h, 4) for x in range(0, w, 4)
                  if all(abs(parts[3][(y * w + x) * 3 + i] - rgb[i]) < 8 for i in range(3))]
            assert at, f"{rgb} isn't on the screen"
            xs, ys = [p[0] for p in at], [p[1] for p in at]
            return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2
        ax, ay = middle(BOX)                                 # (the hole's grey is elsewhere on the screen too)
        bx, by = ax + 400, ay
        mouse = Pointer()

        def settle():
            """Chromium asks the page if it takes it as the pointer moves, and says so at the
            next move: a hand isn't still before it lets go either."""
            for dx in (1, -1, 1, -1):
                time.sleep(0.2 * base.TIME_SCALE)
                mouse._inject(INPUT_MOUSE_MOVE, dx, 0)
            time.sleep(0.2 * base.TIME_SCALE)

        def drag(dx, dy):
            mouse.to(ax, ay)
            mouse._inject(INPUT_MOUSE_BUTTON, 272, 1)
            for i in range(10):
                mouse._inject(INPUT_MOUSE_MOVE, dx // 10, dy // 10)
                time.sleep(0.05 * base.TIME_SCALE)
            settle()
            mouse._inject(INPUT_MOUSE_BUTTON, 272, 0)

        def shape():
            r = call("com.freebsdx.Headless", 0x05)
            return struct.unpack("<I", r[44:48])[0] if r else None

        mouse.to((ax + bx) // 2, ay)
        wait_for(lambda: shape() == 35, 10, "the pointer to be hidden where the page hides it")
        mouse.to((ax + bx) // 2, ay + 130)
        wait_for(lambda: shape() == 1, 10, "the pointer to be back beside it")
        mouse.to((ax + bx) // 2, ay + 260)                   # (36, and which picture it is above that)
        wait_for(lambda: (shape() or 0) & 0xFF == 36, 10, f"the page's own picture for a pointer (it's {shape()})")
        mouse.to((ax + bx) // 2, ay + 130)
        wait_for(lambda: shape() == 1, 10, "the arrow again, beside it")

        drag(bx - ax, 0)
        wait_for(lambda: on_screen(s, GREEN, "dropped") > 5000, 10, "the page to get what was dropped")
        time.sleep(0.5 * base.TIME_SCALE)
        mouse.click(ax, ay + 160)
        wait_for(lambda: on_screen(s, PURPLE, "clicked") > 5000, 10, "a click after the drag")
        drag(0, 160)                                          # let go where nothing takes it
        time.sleep(0.5 * base.TIME_SCALE)
        mouse.click(ax, ay + 160)
        wait_for(lambda: on_screen(s, CYAN, "clicked-again") > 5000, 10, "a click after a drag that came to nothing")

        letter = os.path.join(s.home, "가" * 70, "a letter.txt")   # (longer than fits in one message)
        os.makedirs(os.path.dirname(letter))
        with open(letter, "w") as f:
            f.write("dear all")
        mouse.to(20, by)                                      # beside the window
        mouse._inject(INPUT_MOUSE_BUTTON, 272, 1)
        hand, path = connect(), letter.encode()
        for at in range(0, len(path), 248):                   # in parts, and then the drag itself
            hand.send(xbus_msg("com.freebsdx.DnD", 0x06, struct.pack("<II248s", at, len(path), path[at:at + 248])))
        hand.send(xbus_msg("com.freebsdx.DnD", 0x01, struct.pack("<I4x64s184s", 0, b"text/uri-list", b"")))
        time.sleep(0.2 * base.TIME_SCALE)
        for i in range(10):
            mouse._inject(INPUT_MOUSE_MOVE, (bx - 20) // 10, 0)
            time.sleep(0.05 * base.TIME_SCALE)
        settle()
        mouse._inject(INPUT_MOUSE_BUTTON, 272, 0)
        wait_for(lambda: on_screen(s, YELLOW, "file") > 5000, 10, "the page to get the file")
        hand.close()
        mouse._inject(INPUT_MOUSE_WHEEL, WHEEL_NOTCH, 0)
        wait_for(lambda: on_screen(s, BROWN, "across") > 5000, 10, "the page to be turned across")
        mouse.close()
        for pid in session_pids("ozone-platform=wayland"):
            try:
                os.kill(int(pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
        wait_for(lambda: not session_pids("ozone-platform=wayland"), 20, "Chromium to end")


def s_chromium_drag_out(work):
    """What's dragged out of a page in Chromium goes into the text field it's dropped on: the
    text, or a link's address. Taken out and back, it's the page's again; let go where nothing
    takes it, or with Esc, it's over. The mouse still works in the page after each, and the page
    isn't told its text was moved away. And no page can drag out a file of its choosing."""
    engine = "/usr/local/bin/chrome"
    if not os.access(engine, os.X_OK):
        print("  (chromium isn't installed: nothing to test)")
        return
    RED, GREEN, PURPLE, CYAN = (220, 40, 40), (40, 200, 40), (200, 40, 200), (40, 200, 200)
    BOX, LINK, HOLE, FILE = (40, 40, 220), (220, 220, 40), (120, 60, 120), (130, 80, 30)
    WORDS = "from the page: 가나다"
    with Session(work, "chromium-drag-out", browser_engine=engine) as s:
        s.shell()
        ed = MouseDriver(s, "texteditor")
        small = ed.size()
        ed.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 15, 0, 0, 8, 0)))   # maximized
        wait_for(lambda: ed.screen() and ed.size()[0] > small[0], 10, "the editor to fill the screen")
        page = os.path.join(s.home, "drag.html")
        with open(page, "w") as f:
            f.write(f"""<!doctype html><title>drag</title>
<style>body{{margin:0;height:100vh;background:rgb{RED}}} div,a{{position:absolute;width:140px;height:140px;top:40px}}
#a{{left:40px;background:rgb{BOX}}} #l{{left:220px;background:rgb{LINK}}} #b{{left:400px;background:rgb{HOLE}}} #f{{left:580px;background:rgb{FILE}}}</style>
<div id="a" draggable="true"></div><a id="l" href="https://example.com/a%20page"></a><div id="b"></div><div id="f" draggable="true"></div><script>
const show = c => document.body.style.background = c, at = id => document.getElementById(id);
let effect = "none", own = false;                       // (dropped in the page itself, it may be a move)
addEventListener("dragstart", () => own = false);
at("a").addEventListener("dragstart", e => {{ e.dataTransfer.effectAllowed = "copyMove"; e.dataTransfer.setData("text/plain", "{WORDS}"); }});
at("f").addEventListener("dragstart", e => e.dataTransfer.setData("text/uri-list", "file://{s.home}/secret.txt"));
at("l").addEventListener("click", e => e.preventDefault());
addEventListener("dragend", e => {{ if (e.dataTransfer.dropEffect == "move" && !own) effect = "move"; }});
at("b").addEventListener("dragover", e => e.preventDefault());
at("b").addEventListener("drop", e => {{ e.preventDefault(); own = true; if (e.dataTransfer.getData("text/plain") == "{WORDS}") show("rgb{GREEN}"); }});
let clicks = 0;
addEventListener("click", () => show(effect == "move" ? "black" : ++clicks % 2 ? "rgb{PURPLE}" : "rgb{CYAN}"));
</script>""")
        with open(os.path.join(s.home, "secret.txt"), "w") as f:
            f.write("a secret")
        launch_with_file("com.freebsdx.browser", "chromium:" + page)
        wait_for(lambda: on_screen(s, RED, "page") > 5000, 60, "the page in Chromium")
        time.sleep(1.5 * base.TIME_SCALE)                    # (its opening animation)
        on_screen(s, RED, "page")
        parts = open(os.path.join(s.logs, "page.ppm"), "rb").read().split(b"\n", 3)
        w, h = map(int, parts[1].split())
        def middle(rgb):
            at = [(x, y) for y in range(0, h, 4) for x in range(0, w, 4)
                  if all(abs(parts[3][(y * w + x) * 3 + i] - rgb[i]) < 8 for i in range(3))]
            assert at, f"{rgb} isn't on the screen"
            xs, ys = [p[0] for p in at], [p[1] for p in at]
            return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2
        ax, ay = middle(BOX)
        out = (60, h // 2)                                   # the editor's text, beside Chromium's window
        assert ax - 70 > out[0] + 60, f"Chromium's window covers the editor: its page is at {ax}"
        mouse = ed.ptr
        body = lambda: "\n".join(ed.texts())

        def go(x, y, steps=12):
            fx, fy = mouse_at                                # (by steps: to() goes by the corner)
            for i in range(1, steps + 1):
                to = fx + (x - fx) * i // steps, fy + (y - fy) * i // steps
                mouse._inject(INPUT_MOUSE_MOVE, to[0] - mouse_at[0], to[1] - mouse_at[1])
                mouse_at[:] = to
                time.sleep(0.05 * base.TIME_SCALE)
            for dx in (1, -1, 1, -1):                        # (a hand isn't still before it lets go)
                time.sleep(0.15 * base.TIME_SCALE)
                mouse._inject(INPUT_MOUSE_MOVE, dx, 0)
            time.sleep(0.2 * base.TIME_SCALE)

        mouse_at = [0, 0]
        def drag(x, *stops, esc=False):
            mouse.to(x, ay)
            mouse_at[:] = x, ay
            time.sleep(0.2 * base.TIME_SCALE)
            mouse._inject(INPUT_MOUSE_BUTTON, 272, 1)
            for stop in stops:
                go(*stop)
            if esc:
                for state in (1, 0):
                    mouse._inject(2, 1, state)
                time.sleep(0.3 * base.TIME_SCALE)
            mouse._inject(INPUT_MOUSE_BUTTON, 272, 0)
            time.sleep(0.5 * base.TIME_SCALE)

        def back():
            """What's dropped on comes to the front, over Chromium: Alt+Tab, back to that."""
            for kind, forward in ((13, 1), (14, 0)):
                mouse._inject(kind, 0, forward)
                time.sleep(0.3 * base.TIME_SCALE)
            time.sleep(0.5 * base.TIME_SCALE)

        clicks = [0]
        def works(after):
            """A click in the page is still a click."""
            mouse.click(ax, ay + 160)
            clicks[0] += 1
            want = PURPLE if clicks[0] % 2 else CYAN
            wait_for(lambda: on_screen(s, want, "click") > 5000, 10, f"a click in the page after {after}")

        drag(ax, out)
        wait_for(lambda: WORDS in body(), 10, f"the text dragged out, in the editor ({ed.texts()[:12]})")
        back()
        works("a drag out of the window")
        drag(ax, out, (ax + 360, ay))                         # out, and back onto the page
        wait_for(lambda: on_screen(s, GREEN, "back") > 5000, 10, "the page to get what came back to it")
        works("a drag out and back")
        check(body().count(WORDS) == 1, f"the editor has it from a drag that only passed over it: {ed.texts()[:12]}")
        drag(ax, out, esc=True)
        works("a drag ended by Esc")
        check(body().count(WORDS) == 1, "the editor has what Esc ended")
        drag(ax + 540, out)
        if on_screen(s, FILE, "file") < 100:
            back()
        works("a file's address dragged out")
        # (Its address may be typed there, as any text a page writes. The file isn't opened, and
        # the desktop was never told of one.)
        check("a secret" not in body(), f"a page dragged out a file: {ed.texts()[:12]}")
        kinds = set(re.findall(r"\[DnD\] Drag started by surface \d+  mime=(\S+)", s.read_log("compositor")))
        check(kinds == {"text/plain"}, f"a page's drags were {kinds}")
        drag(ax + 180, out)
        wait_for(lambda: "https://example.com/a%20page" in body(), 10, f"the link's address in the editor ({ed.texts()[:12]})")
        back()
        works("a link dragged out")
        for pid in session_pids("ozone-platform=wayland"):
            try:
                os.kill(int(pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
        wait_for(lambda: not session_pids("ozone-platform=wayland"), 20, "Chromium to end")
        ed.p.terminate()


# From Chromium's page up to the middle of its own title bar: its toolbar, and half its tabs.
CHROMIUM_BUTTONS = 56


def s_chromium_window(work):
    """Chromium's window is as much its own as on any desktop: it draws the title bar (and we
    no second one), which moves it, maximizes it and closes it; and a page or F11
    covers the whole screen, and gives it back. All of these did nothing."""
    engine = "/usr/local/bin/chrome"
    if not os.access(engine, os.X_OK):
        print("  (chromium isn't installed: nothing to test)")
        return
    RED = (220, 40, 40)
    with Session(work, "chromium-window", browser_engine=engine) as s:
        s.shell()
        page = os.path.join(s.home, "page.html")
        with open(page, "w") as f:
            f.write("""<!doctype html><title>Whole screen</title>
<body style="margin:0;height:100vh;background:rgb(220,40,40)"><script>
addEventListener("mousedown", () => document.documentElement.requestFullscreen());
</script>""")
        launch_with_file("com.freebsdx.browser", "chromium:" + page)

        def area(tag="page"):
            """The page on the screen, as (left, top, right, bottom), and the screen's size."""
            on_screen(s, RED, tag)
            parts = open(os.path.join(s.logs, tag + ".ppm"), "rb").read().split(b"\n", 3)
            w, h = map(int, parts[1].split())
            px = parts[3]
            red = lambda x, y: all(abs(px[(y * w + x) * 3 + i] - RED[i]) < 12 for i in range(3))
            rows = [y for y in range(h) if sum(red(x, y) for x in range(0, w, 32)) >= 6]
            if not rows:
                return None, (w, h)
            middle = rows[len(rows) // 2]
            cols = [x for x in range(w) if red(x, middle)]
            return (cols[0], rows[0], cols[-1] + 1, rows[-1] + 1), (w, h)

        def rests(what, right, most=20):
            """The page where `right` says it should be, and staying there."""
            last = [None]
            def there():
                now, _ = area()
                same, last[0] = now == last[0], now
                return now is not None and same and right(now)
            try:
                wait_for(there, most, what)
            except Exception:
                print(f"    the page is at {last[0]}", flush=True)
                raise
            return last[0]

        W, H = area()[1]
        whole = (0, 0, W, H)
        first = rests("the page in Chromium", lambda a: True, 60)
        check(first != whole, "it opened over the whole screen")

        keys = Keys()
        mouse = Pointer()
        esc, f11 = 1, 87

        # A page asks for the whole screen, and Esc gives it back.
        mouse.click((first[0] + first[2]) // 2, (first[1] + first[3]) // 2)
        rests("a page to cover the whole screen", lambda a: a == whole)
        keys.press(esc)
        rests("Esc to put the window back as it was", lambda a: a == first)
        # F11 as well.
        keys.press(f11)
        rests("F11 to cover the whole screen", lambda a: a == whole)
        keys.press(f11)
        rests("F11 to put the window back", lambda a: a == first)

        # Moved by its own title bar: an empty part of its row of tabs.
        bar = first[1] - CHROMIUM_BUTTONS
        grab = first[0] + (first[2] - first[0]) * 3 // 4
        mouse.drag(grab, bar, 60, 50)
        # (Its size as it was too: read while it glides its last fraction of a pixel, it's one
        # short; a size really changed still fails, timed out.)
        size = lambda a: (a[2] - a[0], a[3] - a[1])
        moved = rests("the window to be moved by its own title bar, its size as it was", lambda a: a[0] != first[0] and size(a) == size(first))
        check(abs(moved[0] - first[0] - 60) <= 12 and abs(moved[1] - first[1] - 50) <= 12,
              f"dragged by 60, 50 it went from {first} to {moved}")
        check(moved[2] - moved[0] == first[2] - first[0] and moved[3] - moved[1] == first[3] - first[1],
              f"moving it changed its size: {first} to {moved}")

        # A double click there maximizes it, over the taskbar's top at most, and another undoes that.
        # (Where the window is now: it follows from a few pixels after the drag began.)
        mouse.double_click(moved[0] + (moved[2] - moved[0]) * 3 // 4, moved[1] - CHROMIUM_BUTTONS)
        big = rests("a double click on its title bar to maximize it", lambda a: a[0] == 0 and a[2] == W)
        check(moved[3] < big[3] < H, f"maximized, the page is at {big}")
        check(big[1] < first[1] - 28 or big[1] < 100, f"maximized, there's something above its title bar: {big}")
        # (From the whole screen it comes back maximized.)
        keys.press(f11)
        rests("F11 to cover the whole screen when maximized", lambda a: a == whole)
        keys.press(f11)
        rests("F11 to put it back maximized", lambda a: a == big)
        mouse.double_click(W * 3 // 4, big[1] - CHROMIUM_BUTTONS)
        rests("a second double click to put it back", lambda a: a == moved)

        # Its own close button ends it.
        chrome = lambda: session_pids("ozone-platform=wayland")
        check(chrome(), "Chromium isn't running before closing")
        mouse.click(moved[2] - 22, moved[1] - CHROMIUM_BUTTONS)
        wait_for(lambda: not chrome(), 20, "its own close button to end Chromium")
        mouse.close()
        keys.close()


def s_browser_long(work):
    """"Open in Chromium" hands over an address longer than a launch message holds (a
    video's page, a link with what it was followed from): whole, not cut, not refused."""
    engine = "/usr/local/bin/chrome"
    if not os.access(engine, os.X_OK):
        print("  (chromium isn't installed: nothing to hand a page to)")
        return
    ORANGE = (230, 120, 20)
    with Session(work, "browser-long", browser_engine=engine) as s:
        s.shell()
        # A local page goes as its path: 600 characters of it, in three folders.
        folder = os.path.join(s.home, "a" * 190, "b" * 190, "c" * 190)
        os.makedirs(folder)
        ours = os.path.join(folder, "ours.html")
        check(len(ours) > 600, "the test's address isn't long")
        with open(ours, "w") as f:
            f.write('<!doctype html><title>Ours</title><body style="margin:0;height:100vh;background:rgb(230,120,20)">')
        chrome = lambda: session_pids("ozone-platform=wayland")
        direct = AppDriver(s, "browser", ours)
        wait_for(lambda: on_screen(s, ORANGE, "ours") > 5000, 30, "the page in our engine")
        check(not chrome(), "Chromium started for a page our engine can show")
        o = open(os.path.join(s.logs, "ours.ppm"), "rb").read().split(b"\n", 3)
        ow, oh = map(int, o[1].split())
        near = lambda x, y: all(abs(o[3][(y * ow + x) * 3 + i] - ORANGE[i]) < 12 for i in range(3))
        top = min(y for y in range(0, oh, 2) if any(near(x, y) for x in range(0, ow, 16)))
        xs = [x for x in range(ow) if near(x, top + 4)]
        # The main menu's last row, as in s_browser.
        mouse = Pointer()
        mouse.click(max(xs) - 24, top - 22)
        time.sleep(1.0 * base.TIME_SCALE)
        mouse.click(max(xs) - 73, top + 455)
        mouse.close()
        wait_for(lambda: chrome(), 60, "Open in Chromium to start Chromium with a long address")
        check("too long" not in " ".join(direct.texts()), "the Browser says the address is too long")
        # It was told the whole address.
        args = subprocess.run(["ps", "-ww", "-o", "args=", "-p", ",".join(str(p) for p in chrome())], capture_output=True, text=True).stdout
        check(ours in args, "Chromium wasn't started with the whole address")
        # Ours closed, the page still shows: Chromium has it.
        direct.close()
        wait_for(lambda: procs_running(os.path.join(base.OUT, "browser")) == 0, 10, "our engine's window to close")
        wait_for(lambda: on_screen(s, ORANGE, "in-chromium") > 5000, 60, "the page in Chromium")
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


def s_browser_too_long(work):
    """"Open in Chromium" with an address past what can be handed over (8 KiB): the Browser
    says so on the page, for a few seconds, and starts nothing."""
    engine = "/usr/local/bin/chrome"
    if not os.access(engine, os.X_OK):
        print("  (chromium isn't installed: nothing to hand a page to)")
        return
    ORANGE = (230, 120, 20)

    # The Browser keeps far longer addresses than the 8 KiB the shell reads: a page that
    # makes its own 8190 long, past that with "chromium:" before it.
    site = FakeWebServer(extra={"/long": ("text/html",
        b'<!doctype html><title>Ours</title><body style="margin:0;height:100vh;background:rgb(230,120,20)">'
        b'<script>var a = location.origin + "/long?q="; history.replaceState(null, "", a + "a".repeat(8190 - a.length))</script>')})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"   # (a page on this computer: only fetched for a test)
        with Session(work, "browser-too-long", browser_engine=engine) as s:
            s.shell()
            url = "http://127.0.0.1:%d/long" % site.port
            chrome = lambda: session_pids("ozone-platform=wayland")
            direct = AppDriver(s, "browser", url)
            wait_for(lambda: any(len(t) == 8190 for t in direct.texts()), 30, "the page's long address in the field")
            wait_for(lambda: on_screen(s, ORANGE, "ours") > 5000, 30, "the page in our engine")
            o = open(os.path.join(s.logs, "ours.ppm"), "rb").read().split(b"\n", 3)
            ow, oh = map(int, o[1].split())
            near = lambda x, y: all(abs(o[3][(y * ow + x) * 3 + i] - ORANGE[i]) < 12 for i in range(3))
            top = min(y for y in range(0, oh, 2) if any(near(x, y) for x in range(0, ow, 16)))
            xs = [x for x in range(ow) if near(x, top + 4)]
            said = lambda: any("too long" in t for t in direct.texts())
            check(not said(), "the Browser says an address is too long before it's asked")
            # The main menu's last row, as in s_browser.
            mouse = Pointer()
            mouse.click(max(xs) - 24, top - 22)
            time.sleep(1.0 * base.TIME_SCALE)
            mouse.click(max(xs) - 73, top + 455)
            mouse.close()
            wait_for(said, 10, "the Browser to say the address is too long")
            check(on_screen(s, ORANGE, "toast") > 5000, "our page went away under the message")
            check(not chrome(), "Chromium started with an address that couldn't be handed over")
            # Said for a few seconds, then gone; and our page is still there.
            wait_for(lambda: not said(), 15, "the message to go away")
            check(on_screen(s, ORANGE, "after") > 5000, "our page went away")
            check(not chrome(), "Chromium started after the message")
            direct.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_long_address(work):
    """An address of 20000 characters is fetched, shown, and changed by its page to a longer
    one, which Reload asks for."""
    site = FakeWebServer(extra={"/long": ("text/html",
        b'<!doctype html><title>Long</title><body style="margin:0;height:100vh;background:rgb(230,120,20)">'
        b'<script>if (!location.search.startsWith("?b")) history.replaceState(null, "", "/long?b=" + "b".repeat(30000));</script>')})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "long-address") as s:
            s.shell()
            base_url = "http://127.0.0.1:%d/long" % site.port
            direct = AppDriver(s, "browser", base_url + "?a=" + "a" * 20000)
            wait_for(lambda: on_screen(s, (230, 120, 20), "long") > 5000, 30, "the page of a long address")
            wait_for(lambda: any(len(t) == len(base_url) + 3 + 30000 for t in direct.texts()), 20, "the page's own longer address in the field")
            check(any("a" * 20000 in p for p in site.requests), "the server never got the whole address")
            direct.key(63)                                      # F5: Reload
            wait_for(lambda: any("b" * 30000 in p for p in site.requests), 20, "Reload to ask for the longer address")
            direct.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_webhover(work):
    """The pointer and the keyboard show on a page: a menu only :hover opens, :active and
    :focus-within, and the events scripts hear, in order. A click where there's nothing
    (this page's body has no height; a frame's under its text) is on the root element."""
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
            #frame {{ position: absolute; left: 700px; top: 400px; width: 300px; height: 200px; border: 0 }}
            </style><div id=menu><div id=sub></div></div><div id=btn></div><div id=form><input id=q></div>
            <iframe id=frame srcdoc="<!doctype html><body style='margin:0'>text<script>
                document.addEventListener('click', e => console.log('frame click on ' + e.target.tagName + ';'));
            </script>"></iframe><script>
            document.addEventListener('click', e => {{ if (e.target === document.documentElement) console.log('click on nothing: ' + document.elementFromPoint(e.clientX, e.clientY).tagName + ';'); }});
            const log = [];
            for (const [id, types] of [['menu', 'mouseenter mouseleave mouseover'], ['sub', 'mouseenter mouseover'], ['btn', 'pointerdown mousedown mouseup click'], ['q', 'focus blur']])
                for (const t of types.split(' ')) document.getElementById(id).addEventListener(t, e => {{ log.push(t + '@' + e.target.id); console.log(log.join(' ') + ';'); }});
            </script>""")
    with Session(work, "webhover") as s:
        s.shell()
        s.start("browser", [os.path.join(base.OUT, "browser"), "file://" + path])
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
        ptr.click(OX + 60, OY + 650)
        wait_for(lambda: said("click on nothing: HTML;"), 10, "a click under the page's end, on the root element")
        ptr.click(OX + 850, OY + 550)
        wait_for(lambda: said("frame click on HTML;"), 10, "a click under a frame's end, on its root element")
        ptr.close()


def s_webvideo_sound(work):
    """A page's video is heard once the user has clicked in the page: one that starts muted
    (autoplay) and is unmuted by the page's own button gets its sound (it stayed silent when
    only a play just after a click counted), and one a script unmutes unasked stays silent."""
    clip = os.path.join(work, "clip.mp4")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=4",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=4", "-c:v", "mpeg4", "-c:a", "aac", "-shortest", clip],
                   check=True, timeout=60)
    GREY = (200, 190, 180)
    page = (f"""<!doctype html><title>Video</title><body style="margin:0">
            <video id=v src=clip.mp4 muted autoplay loop style="display:block;width:320px;height:240px" onclick="v.pause(); console.log('paused;')"></video>
            <div id=un style="width:300px;height:120px;background:rgb{GREY}" onclick="v.muted = false; console.log('unmuted;')"></div>
            <script>setTimeout(() => {{ v.volume = 0.9; v.muted = false; v.muted = true; console.log('script turned it up;'); }}, 1500);</script>""")
    site = FakeWebServer(extra={"/video": ("text/html", page.encode()), "/clip.mp4": ("video/mp4", open(clip, "rb").read())})
    os.environ["FBX_TEST_WEB_LOCAL"] = "1"   # (a page on this machine may be fetched)
    try:
        run_video_sound(work, site, GREY)
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def run_video_sound(work, site, GREY):
    with Session(work, "webvideo-sound") as s:
        s.shell()
        opened = lambda: len(re.findall(r"\[AudioService\] Stream \d+ opened by ", s.read_log("compositor")))
        before = opened()
        s.start("browser", [os.path.join(base.OUT, "browser"), f"http://127.0.0.1:{site.port}/video"])
        wait_for(lambda: on_screen(s, GREY, "video0") > 2000, 20, "the page")
        wait_for(lambda: "script turned it up;" in s.read_log("browser"), 15, "the page's script")
        time.sleep(1.5)
        check(opened() == before, "a video was heard before the user clicked in the page")
        def held():                              # does something keep the screen on
            r = call("com.freebsdx.Idle", 0x01)
            return struct.unpack("<I", r[44:48])[0] if r else None
        check(held() == 0, "a silent video in a page keeps the screen on")
        ptr, OX, OY = Pointer(), 360, 186        # where a window's page is (under its tab row and toolbar)
        ptr.click(OX + 150, OY + 300)            # the page's own unmute button, under the video
        wait_for(lambda: "unmuted;" in s.read_log("browser"), 10, "the page's unmute button")
        wait_for(lambda: opened() > before, 15, "the video's sound once unmuted from the page's button")
        wait_for(lambda: held() == 1, 10, "the screen to stay on while it's watched")
        ptr.click(OX + 150, OY + 120)            # the video itself: paused
        wait_for(lambda: "paused;" in s.read_log("browser"), 10, "the video to pause")
        wait_for(lambda: held() == 0, 15, "the screen to be let go of once it's paused")
        ptr.close()


def s_webvideo_busy(work):
    """A page's video goes on being drawn while its scripts keep the page busy, by one long task
    after another and by many short ones, as YouTube's do for some 15 s as a page of it starts
    (its video was drawn 5 times a second). A canvas a script is halfway through isn't shown so."""
    clip = os.path.join(work, "busy.mp4")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=4", "-c:v", "mpeg4", clip],
                   check=True, timeout=60)
    HALF, DONE = (250, 20, 30), (20, 200, 90)
    page = f"""<!doctype html><title>Busy</title><body style="margin:0">
            <video src=busy.mp4 muted autoplay loop style="display:block;width:320px;height:240px"></video>
            <canvas id=c width=200 height=100 style="display:block"></canvas><script>
            const g = c.getContext('2d'), fill = s => {{ g.fillStyle = s; g.fillRect(0, 0, 200, 100); }};
            let kept = 0; const one = n => n % 7, spin = ms => {{ const t = performance.now(); while (performance.now() - t < ms) for (let i = 0; i < 200; i++) kept += one(i); }};
            fill('rgb{DONE}');
            const until = (ms, run, then) => {{ const t = performance.now(), go = () => {{ if (performance.now() - t > ms) return then(); run(); setTimeout(go, 0); }}; go(); }};
            setTimeout(() => {{ console.log('long ones;');
              until(5000, () => {{ fill('rgb{HALF}'); spin(700); fill('rgb{DONE}'); }}, () => {{ console.log('short ones;');
                const shorts = () => {{ for (let i = 0; i < 100; i++) queueMicrotask(() => spin(7)); }};
                until(5000, shorts, () => console.log('at rest;')); }}); }}, 2500);
            </script>"""
    site = FakeWebServer(extra={"/busy": ("text/html", page.encode()), "/busy.mp4": ("video/mp4", open(clip, "rb").read())})
    os.environ["FBX_TEST_WEB_LOCAL"] = "1"   # (a page on this machine may be fetched)
    try:
        with Session(work, "webvideo-busy") as s:
            s.shell()
            s.start("browser", [os.path.join(base.OUT, "browser"), f"http://127.0.0.1:{site.port}/busy"], FBX_FRAME_STATS="1")
            said = lambda w: w in s.read_log("browser")
            for kind, end in (("long ones;", "short ones;"), ("short ones;", "at rest;")):
                wait_for(lambda: said(kind), 30, f"the page's {kind}")
                if kind == "long ones;":
                    seen = [on_screen(s, HALF, f"half{i}") for i in range(4)]
                    check(max(seen) < 500, f"a canvas was shown half drawn: {seen}")
                wait_for(lambda: said(end), 40, f"the page's {kind} to end")
                part = s.read_log("browser").split(kind, 1)[1].split(end, 1)[0]
                sent = [(float(t), int(n)) for t, n in re.findall(r"\[frames\] ([\d.]+) s: (\d+) frames sent", part)]
                rate = sum(n for _, n in sent) / max(0.1, sum(t for t, _ in sent))
                print(f"    {kind} the video drawn {rate:.0f} times a second")
                check(len(sent) >= 3 and rate > 10, f"the video stood still while the page's scripts ran ({kind} {rate:.1f} pictures a second: {sent})")
            check(on_screen(s, DONE, "done") > 4000, "the canvas as its script left it isn't shown")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_clearkey(work):
    """Protected video plays once its page gives the key (Encrypted Media Extensions, Clear
    Key), a file and a MediaSource's; without one, or with another's, it waits and says
    so, and shows nothing. Widevine and PlayReady are refused: they aren't here."""
    data = os.path.join(ROOT, "sdk/xkit/tests/data")
    read = lambda n: open(os.path.join(data, n), "rb").read()
    page = b"""<!doctype html><title>Keys</title><body style="margin:0;background:#36f">
        <video id=file muted width=64 height=48></video><video id=stream muted width=64 height=48></video>
        <video id=none muted width=64 height=48></video><video id=wrong muted width=64 height=48></video>
        <script>
        const say = m => console.log(m + ';'), KEY = 'ABEiM0RVZneImaq7zN3u_w', OTHER = 'AAAAAAAAAAAAAAAAAAAAAA';
        const TYPE = 'video/mp4; codecs="avc1.64000a, mp4a.40.2"', $ = i => document.getElementById(i);
        const ask = s => navigator.requestMediaKeySystemAccess(s, [{initDataTypes: ['keyids', 'cenc'], videoCapabilities: [{contentType: 'video/mp4; codecs="avc1.64000a"'}]}]);
        for (const s of ['com.widevine.alpha', 'com.microsoft.playready']) ask(s).then(() => say(s + ' had'), e => say(s + ' ' + e.name));
        async function unlock(v, given, as) {
          for (const n of ['waitingforkey', 'playing', 'error']) v.addEventListener(n, () => say(v.id + ' ' + n));
          const keys = given && await (await ask('org.w3.clearkey')).createMediaKeys();
          if (keys) await v.setMediaKeys(keys);
          v.addEventListener('encrypted', async e => {
            say(v.id + ' encrypted ' + e.initDataType);
            if (!keys) return;
            const s = keys.createSession();
            s.onmessage = m => {
              const kids = JSON.parse(new TextDecoder().decode(m.message)).kids;
              setTimeout(() => s.update(new TextEncoder().encode(JSON.stringify({keys: kids.map(kid => ({kty: 'oct', kid: as || kid, k: KEY}))}))), 400);
            };
            s.generateRequest(e.initDataType, e.initData).catch(e => say(v.id + ' ' + e));
          });
          setInterval(() => { if (v.currentTime > 0.3 && v.videoWidth && !v.told) { v.told = 1; say(v.id + ' moves'); } }, 100);
        }
        (async () => {
          await unlock($('file'), true); await unlock($('none'), false); await unlock($('wrong'), true, OTHER); await unlock($('stream'), true);
          for (const i of ['file', 'none', 'wrong']) { $(i).loop = true; $(i).src = '/locked.mp4?' + i; $(i).play().catch(() => {}); }
          const ms = new MediaSource(), v = $('stream');
          ms.onsourceopen = async () => {
            const b = ms.addSourceBuffer(TYPE);
            b.appendBuffer(await (await fetch('/frags.mp4')).arrayBuffer());
            b.onupdateend = () => { if (ms.readyState === 'open') ms.endOfStream(); };
          };
          v.src = URL.createObjectURL(ms); v.play().catch(() => {});
        })().catch(e => say('page ' + e));
        </script>"""
    locked = ("video/mp4", read("locked.mp4"))
    site = FakeWebServer(extra={"/keys": ("text/html", page), "/frags.mp4": ("video/mp4", read("locked_frags.mp4")),
                                **{f"/locked.mp4?{i}": locked for i in ("file", "none", "wrong")}, "/locked.mp4": locked})
    os.environ["FBX_TEST_WEB_LOCAL"] = "1"
    try:
        with Session(work, "web-clearkey") as s:
            s.shell()
            s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://127.0.0.1:{site.port}/keys"])
            said = lambda what: what + ";" in s.read_log("xwebview")
            for what in ("com.widevine.alpha NotSupportedError", "com.microsoft.playready NotSupportedError", "file encrypted keyids", "stream encrypted keyids",
                         "file waitingforkey", "stream waitingforkey", "none waitingforkey", "file playing", "file moves", "stream playing", "stream moves"):
                wait_for(lambda: said(what), 20, what)
            time.sleep(2.0 * base.TIME_SCALE)
            for i in ("none", "wrong"):
                check(not said(i + " playing") and not said(i + " moves"), f"'{i}' played without its key")
            check(not said("none error"), "one with no key yet has failed for good")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_camera(work):
    """A page has the camera once the user allows its site: asked once, its pictures move in a
    <video> and can be read from a canvas; a frame gets none, and there's no microphone; it's
    off with the page's stop(), and as another page is shown."""
    page = b"""<!doctype html><title>Camera page</title><body style="margin:0;background:#dcd2be">
        <video id=v autoplay playsinline style="display:block;width:640px;height:480px;margin-top:120px"></video>
        <iframe src="/framed" style="width:20px;height:20px;border:0"></iframe>
        <script>
        const say = m => console.log(m + ';'), D = navigator.mediaDevices;
        window.onmessage = e => say('frame ' + e.data);
        const look = () => { const c = document.createElement('canvas'); c.width = 64; c.height = 48; const x = c.getContext('2d');
                             x.drawImage(v, 0, 0, 64, 48); return Array.from(x.getImageData(0, 0, 64, 48).data); };
        (async () => {
          await D.getUserMedia({audio: true}).catch(e => say('sound ' + e.name));
          let s;
          try { s = await D.getUserMedia({video: {facingMode: 'user'}}); } catch (e) { return say('refused ' + e.name); }
          say('given ' + s.getTracks()[0].readyState);
          v.srcObject = s;
          v.onplaying = async () => {
            v.onplaying = null;
            say('playing ' + v.videoWidth + 'x' + v.videoHeight);
            const a = look();
            await new Promise(r => setTimeout(r, 1500));
            const b = look();
            say('lit ' + (a.filter((x, i) => i % 4 < 3 && x > 40).length > 1000) + ' moved ' + (a.filter((x, i) => Math.abs(x - b[i]) > 20).length > 10));
            const again = await D.getUserMedia({video: true});
            say('again ' + again.active);
            s.getTracks()[0].stop(); again.getTracks()[0].stop();
            say('stopped');
            const last = await D.getUserMedia({video: true});
            say('on once more');
          };
        })();
        </script>"""
    framed = b"<script>navigator.mediaDevices.getUserMedia({video: true}).then(() => parent.postMessage('had it', '*'), e => parent.postMessage(e.name, '*'))</script>"
    site = FakeWebServer(extra={"/camera": ("text/html", page), "/framed": ("text/html", framed), "/other": ("text/html", b"<title>Other</title>Nothing here")})
    here = f"127.0.0.1:{site.port}"
    os.environ["FBX_TEST_CAMERA"] = os.environ["FBX_TEST_WEB_LOCAL"] = "1"
    try:
        granted = data_of(os.path.join(work, "web-camera", "home"), "desktop", "app-permissions")   # (the desktop's own asking is s_consent's)
        os.makedirs(os.path.dirname(granted), exist_ok=True)
        with open(granted, "w") as f:
            f.write("com.freebsdx.browser - 1 - - - -\n")
        with Session(work, "web-camera") as s:
            s.shell()
            log = lambda: s.read_log("browser")
            asked = lambda: log().count("[camera] asking about ")
            def running():                                 # (one that has ended is listed till the camera's next use)
                pids = subprocess.run(["pgrep", "-P", str(s.procs[0].pid), "-x", "ffmpeg"], capture_output=True, text=True).stdout.split()
                states = subprocess.run(["ps", "-o", "state=", "-p", ",".join(pids)], capture_output=True, text=True).stdout.split() if pids else []
                return any(not state.startswith("Z") for state in states)
            b = MouseDriver(s, "browser", f"http://{here}/camera")
            wait_for(lambda: f"[camera] asking about {here}" in log(), 20, "the question, with the site's name")
            wait_for(lambda: "sound NotFoundError;" in log() and "frame NotAllowedError;" in log(), 10, "no sound, and none for the frame")
            time.sleep(1.0 * base.TIME_SCALE)
            check(not running() and "given" not in log(), "the camera was on before the user said")
            on_screen(s, (0, 0, 0), "webcam-question")     # (kept: how the question looks)
            b.press("Allow")
            wait_for(lambda: "given live;" in log(), 15, "the camera, once allowed")
            wait_for(lambda: "playing 640x480;" in log(), 10, "its pictures")
            wait_for(lambda: "lit true moved true;" in log(), 10, "pictures that move, read from a canvas")
            check(on_screen(s, (0xdc, 0xd2, 0xbe), "webcam-on") < 180000, "the page is there, but the camera's pictures aren't in it")
            wait_for(lambda: "on once more;" in log(), 15, "the camera again after it was let go of")
            check("again true;" in log() and "stopped;" in log(), "a second stream")
            check(asked() == 1, f"asked {asked()} times")
            check("Camera page" in s.read_log("compositor"), "the title")
            b.key(38, ctrl=True)                           # Ctrl+L: another page
            b.type(f"http://{here}/other")                 # (without it, https is tried)
            b.enter()
            wait_for(lambda: "/other" in site.requests, 15, "the other page")
            wait_for(lambda: not running(), 10, "the camera to go off with its page")
            b.close()
            # Allowed the last time: not asked again, in a new Browser too.
            b = AppDriver(s, "browser", f"http://{here}/camera")
            wait_for(lambda: "on once more;" in log(), 30, "the camera for a site that was allowed")
            check(asked() == 0, "asked about a site that was allowed")
            check(running(), "the camera's on")
            b.close()
    finally:
        for k in ("FBX_TEST_CAMERA", "FBX_TEST_WEB_LOCAL"):
            os.environ.pop(k, None)
        site.close()


def s_web_synth(work):
    """A page makes its own sound (Web Audio): silent till it's clicked, then heard, its clock
    moving; a file it fetched, decoded, plays to its end; the bars it draws of what it hears
    move; and closed, its sound is gone."""
    tone = os.path.join(work, "synth.mp3")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:a", "libmp3lame", tone], check=True, timeout=60)
    GREY, TAN, BAR, GO, NEXT = (200, 190, 180), (180, 160, 120), (30, 120, 220), (120, 180, 140), (90, 60, 130)
    page = (f"""<!doctype html><title>Synth</title><body style="margin:0">
            <div style="width:300px;height:120px;background:rgb{GREY}" onclick="play()"></div>
            <div style="width:300px;height:120px;background:rgb{TAN}" onclick="c.close().then(() => console.log(c.state + ';'))"></div>
            <canvas id=v width=300 height=200></canvas>
            <div style="width:300px;height:60px;background:rgb{GO}" onclick="leave()"></div>
            <script>const c = new AudioContext(), a = c.createAnalyser(), g = c.createGain(), draw = v.getContext('2d');
            a.connect(g); g.gain.value = 0.2; g.connect(c.destination); draw.fillStyle = 'rgb{BAR}';
            console.log('at first ' + c.state + ';');
            fetch('synth.mp3').then((r) => r.arrayBuffer()).then((b) => c.decodeAudioData(b)).then((b) => {{ window.file = b; console.log('file ' + b.duration.toFixed(1) + ' ' + b.numberOfChannels + ';'); }},
                (e) => console.log('FAILED ' + e + ';'));
            async function play() {{
              await c.resume(); console.log('now ' + c.state + ';');
              const s = c.createBufferSource(); s.buffer = file; s.connect(a); s.start(c.currentTime + 0.1);
              const t = c.currentTime; s.onended = () => {{ console.log('ended after ' + (c.currentTime - t).toFixed(1) + ';'); note(); }};
            }}
            function note() {{ const o = new OscillatorNode(c, {{ type: 'sawtooth', frequency: 220 }}); o.connect(a); o.start(); bars(); }}
            async function leave() {{
              const d = new AudioContext(), o = d.createOscillator(); await d.resume(); o.connect(d.destination); o.start();
              console.log('another ' + d.state + ';'); setTimeout(() => {{ location.href = '/next'; }}, 1000);
            }}
            const levels = new Uint8Array(a.frequencyBinCount);
            function bars() {{
              if (c.state !== 'running') return;
              a.getByteFrequencyData(levels); draw.clearRect(0, 0, 300, 200);
              for (let i = 0; i < 30; i++) draw.fillRect(i * 10, 200 - levels[i * 5] * 0.78, 8, 200);
              requestAnimationFrame(bars);
            }}</script>""")
    site = FakeWebServer(extra={"/synth": ("text/html", page.encode()), "/next": ("text/html", f'<!doctype html><body style="background:rgb{NEXT}">'.encode()), "/synth.mp3": ("audio/mpeg", open(tone, "rb").read())})
    os.environ["FBX_TEST_WEB_LOCAL"] = "1"
    try:
        with Session(work, "web-synth") as s:
            s.shell()
            opened = lambda: len(re.findall(r"\[AudioService\] Stream \d+ opened by ", s.read_log("compositor")))
            said = lambda text: text in s.read_log("browser")
            before = opened()
            s.start("browser", [os.path.join(base.OUT, "browser"), f"http://127.0.0.1:{site.port}/synth"])
            wait_for(lambda: on_screen(s, GREY, "synth0") > 2000, 20, "the page")
            wait_for(lambda: said("file 1.0 1;") or said("FAILED"), 20, "the file to be read")
            check(said("file 1.0 1;"), "a sound file wasn't decoded")
            check(said("at first suspended;") and opened() == before, "a page nobody has clicked is heard")
            ptr, OX, OY = Pointer(), 360, 186
            ptr.click(OX + 150, OY + 60)
            wait_for(lambda: said("now running;"), 10, "the click to let it be heard")
            wait_for(lambda: opened() > before, 10, "its sound to open")
            wait_for(lambda: said("ended after 1."), 15, "the file to play to its end")
            wait_for(lambda: on_screen(s, BAR, "synth1") > 300, 10, "the bars of what's heard")
            ptr.click(OX + 150, OY + 180)
            wait_for(lambda: said("closed;"), 10, "it to be closed")
            closed = lambda: len(re.findall(r"\[AudioService\] Stream \d+ closed", s.read_log("compositor")))
            wait_for(lambda: closed() == 1, 10, "its sound to go")
            # A page left while it's heard takes its sound with it.
            ptr.click(OX + 150, OY + 120 + 120 + 204 + 30)
            wait_for(lambda: said("another running;"), 10, "another sound")
            wait_for(lambda: on_screen(s, NEXT, "synth2") > 2000, 15, "the next page")
            wait_for(lambda: closed() == 2, 10, "the left page's sound to go")
            ptr.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_webaudio(work):
    """A page's sound with no pictures plays: an <audio> element the page's button plays is
    heard, its time moves on and it ends; and one a script makes (new Audio) is heard too.
    (Both stayed silent: the player wanted a file with pictures.)"""
    tone, song = os.path.join(work, "tone.mp3"), os.path.join(work, "song.m4a")
    for out, codec, seconds in ((tone, "libmp3lame", 2), (song, "aac", 3)):
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                        "-c:a", codec, out], check=True, timeout=60)
    GREY, TAN = (200, 190, 180), (180, 160, 120)
    page = (f"""<!doctype html><title>Sound</title><body style="margin:0">
            <audio id=a src=tone.mp3></audio>
            <div style="width:300px;height:120px;background:rgb{GREY}" onclick="a.play(); console.log('asked;')"></div>
            <div style="width:300px;height:120px;background:rgb{TAN}" onclick="made = new Audio('song.m4a');
                made.onplaying = () => console.log('made playing;'); made.onerror = () => console.log('made FAILED;'); made.play()"></div>
            <script>var made;
            a.onloadedmetadata = () => console.log('length ' + a.duration.toFixed(1) + ';');
            a.onplaying = () => console.log('playing;');
            a.ontimeupdate = () => {{ if (a.currentTime > 0.5) console.log('moved on;'); }};
            a.onended = () => console.log('ended at ' + a.currentTime.toFixed(1) + ';');
            a.onerror = () => console.log('FAILED;');</script>""")
    site = FakeWebServer(extra={"/sound": ("text/html", page.encode()), "/tone.mp3": ("audio/mpeg", open(tone, "rb").read()),
                                "/song.m4a": ("audio/mp4", open(song, "rb").read())})
    os.environ["FBX_TEST_WEB_LOCAL"] = "1"   # (a page on this machine may be fetched)
    try:
        with Session(work, "webaudio") as s:
            s.shell()
            opened = lambda: len(re.findall(r"\[AudioService\] Stream \d+ opened by ", s.read_log("compositor")))
            said = lambda text: text in s.read_log("browser")
            before = opened()
            s.start("browser", [os.path.join(base.OUT, "browser"), f"http://127.0.0.1:{site.port}/sound"])
            wait_for(lambda: on_screen(s, GREY, "audio0") > 2000, 20, "the page")
            ptr, OX, OY = Pointer(), 360, 186        # where a window's page is (under its tab row and toolbar)
            ptr.click(OX + 150, OY + 60)
            wait_for(lambda: said("asked;"), 10, "the page's play button")
            wait_for(lambda: said("playing;") or said("FAILED;"), 20, "the sound to start")
            check(not said("FAILED;"), "a file with sound alone didn't open")
            check(said("length 2.0;") or said("length 2.1;"), "how long the sound is wasn't told to the page")
            wait_for(lambda: opened() > before, 10, "the sound to be heard")
            wait_for(lambda: said("moved on;"), 10, "its time to move on")
            wait_for(lambda: said("ended at 2."), 15, "it to end, at its length")
            heard = opened()
            ptr.click(OX + 150, OY + 180)
            wait_for(lambda: said("made playing;") or said("made FAILED;"), 20, "a sound a script made (new Audio)")
            check(not said("made FAILED;"), "new Audio()'s file didn't open")
            wait_for(lambda: opened() > heard, 10, "that one to be heard")
            ptr.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_webbusy(work):
    """A page whose script is busy still scrolls, and its clicks wait their turn; so do the
    wheel's turns, for its listeners: one that's only told hears after it scrolled, and over
    one that may use the wheel itself (a map) nothing moves before it has been asked."""
    GREEN, BLUE = (40, 180, 60), (40, 40, 220)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    path = os.path.join(work, "busy.html")
    with open(path, "w") as f:
        f.write(f"""<!doctype html><title>Busy</title><style>body {{ margin: 0 }}
            #top {{ height: 900px; background: {rgb(GREEN)} }} #low {{ height: 6000px; background: {rgb(BLUE)} }}</style>
            <div id=top></div><div id=low></div><script>
            document.addEventListener('click', e => console.log('clicked ' + e.target.id + ';'));
            let working = false, maps = 0;
            const work = ms => {{ working = true; const end = Date.now() + ms; while (Date.now() < end) [3, 1, 2].sort(); working = false; }};
            document.addEventListener('wheel', () => console.log(working ? 'wheel in a script;' : 'wheel told;'));
            document.addEventListener('click', () => setTimeout(() => {{
              document.getElementById('low').addEventListener('wheel', e => {{ e.preventDefault(); console.log((working ? 'map in a script ' : 'map asked ') + ++maps + ' at ' + scrollY + ';'); }});
              console.log('again at ' + scrollY + ';'); work(2500); console.log('free again;'); }}, 300), {{once: true}});
            setTimeout(() => {{ console.log('busy;'); working = true; const end = Date.now() + 4500; let n = 0; while (Date.now() < end) n += [3, 1, 2].sort().length; working = false; console.log('free ' + (n > 0) + ';'); }}, 1500);
            </script>""")
    with Session(work, "webbusy") as s:
        s.shell()
        s.start("browser", [os.path.join(base.OUT, "browser"), "file://" + path])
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
        check(said("wheel told;"), "the wheel was told after the script")
        wait_for(lambda: said("again at "), 10, "its second script")
        at = re.search(r"again at ([\d.]+);", s.read_log("browser"))[1]
        time.sleep(0.3)
        for _ in range(3):
            ptr._inject(INPUT_MOUSE_WHEEL, 0, WHEEL_NOTCH)
            time.sleep(0.05)
        check(not said("free again;"), "the second script was still running")
        wait_for(lambda: said("free again;"), 10, "the second script to end")
        wait_for(lambda: said(f"map asked 3 at {at};"), 10, "the map to be asked of each turn, the page where it was")
        check(not said("in a script"), "a wheel's listener ran in the middle of a script")
        ptr.close()


def s_webhistory(work):
    """A single-page site's own moves (history.pushState / replaceState, as YouTube's next
    video): the address field and the title follow; Back and Forward tell the page, which
    shows the place itself, scrolled as it was, and nothing's loaded again. A page can't make
    the field show another site's address, nor put a stop between: one that only sends on
    isn't what Back goes to, though one that starts a download so stays (the file another
    site's too). Its own reload and back() work. Once the Browser's been started again the
    page those places were of is gone: Back loads. With nowhere to go, Back and Forward are
    greyed."""
    GREEN, BLUE, PINK, TEAL = (40, 180, 60), (40, 40, 220), (200, 40, 160), (0, 130, 130)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    page = (f"<!doctype html><title>Video One</title><body style='margin:0;height:3000px;background:{rgb(GREEN)}'><script>"
            "const show = (v) => { document.title = v ? 'Video Two' : 'Video One';"
            f"  document.body.style.background = v ? '{rgb(BLUE)}' : '{rgb(GREEN)}'; }};"
            "addEventListener('popstate', (e) => { show(e.state && e.state.v); console.log('POP', JSON.stringify(e.state), location.pathname); });"
            "addEventListener('scroll', () => console.log('AT', Math.round(scrollY)));"
            "const steps = [() => {"
            "  try { history.pushState({}, '', 'http://elsewhere.example/phish'); } catch (e) {}"
            "  history.pushState({v: 2}, '', '/spa/two');"
            "  history.replaceState({v: 2}, '', '/spa/two?t=5');"
            "  show(2); scrollTo(0, 0); }, () => history.back(), () => { location.href = '/hop'; }];"
            "let n = +(sessionStorage.n || 0);"
            "addEventListener('mousedown', () => { sessionStorage.n = n + 1; steps[n++](); });</script>").encode()
    hop = b"<!doctype html><title>Hop</title><script>location.href = '/landing'</script>"
    landing = f"<!doctype html><title>Landing</title><body style='margin:0;height:100vh;background:{rgb(PINK)}'>".encode()
    # (localhost: another site than 127.0.0.1.)
    auto = lambda to: ("text/html", (f"<!doctype html><title>Auto</title><body style='margin:0;height:100vh;background:{rgb(TEAL)}'>"
                                     f"<script>location.href = {to}</script>").encode())
    file = ("application/octet-stream", b"a file" * 100)
    site = FakeWebServer(extra={"/spa": ("text/html", page), "/hop": ("text/html", hop), "/landing": ("text/html", landing),
                                "/spa/two": ("text/html", page), "/near.bin": file, "/far.bin": file,
                                "/auto": auto("'/near.bin'"), "/autofar": auto("'http://localhost:' + location.port + '/far.bin'")})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webhistory") as s:
            s.shell()
            first = f"http://127.0.0.1:{site.port}/spa"
            b = MouseDriver(s, "browser", first)
            log = lambda: s.read_log("browser")
            wait_for(lambda: on_screen(s, GREEN, "spa0") > 20000, 20, "the page")
            texts = lambda: [t.strip() for t in b.texts()]
            wait_for(lambda: first in texts(), 10, f"its address: {texts()[:12]}")
            def strength(arrow):                               # of its colour against what it's on
                x, y = b.where(arrow)
                on_screen(s, GREEN, "arrow")
                head = open(os.path.join(s.logs, "arrow.ppm"), "rb").read().split(b"\n", 3)
                w = int(head[1].split()[0])
                seen = [sum(head[3][(v * w + u) * 3:][:3]) for v in range(y - 6, y + 10) for u in range(x - 6, x + 12)]
                return max(seen) - min(seen)
            grey = max(strength("←"), strength("→"))
            b.ptr.wheel(960, 600, WHEEL_NOTCH, 3)
            wait_for(lambda: "AT " in log(), 10, "the page scrolled")
            time.sleep(1)
            was = re.findall(r"AT (\d+)", log())[-1]
            b.ptr.click(960, 600)
            wait_for(lambda: on_screen(s, BLUE, "spa1") > 20000, 10, "the page's own move")
            wait_for(lambda: first + "/two?t=5" in texts(), 10, f"the field to follow pushState/replaceState: {texts()[:12]}")
            wait_for(lambda: "Video Two" in texts(), 10, f"the tab's title to follow: {texts()[:12]}")
            check(not any("elsewhere.example" in t for t in texts()), f"another site's address shown: {texts()[:12]}")
            wait_for(lambda: re.findall(r"AT (\d+)", log())[-1] == "0", 5, "the second place at its top")
            wait_for(lambda: strength("←") > 1.5 * grey and strength("→") < 1.2 * grey, 5,
                     f"Back to be lit and Forward greyed: {strength('←')}, {strength('→')}, both greyed {grey}")
            b.press("←")                                      # (one entry: the replace didn't add)
            wait_for(lambda: "POP null /spa\n" in log(), 10, "the page told of Back")
            wait_for(lambda: on_screen(s, GREEN, "spa2") > 20000, 10, "the first place again")
            wait_for(lambda: first in texts() and "Video One" in texts(), 10, f"its address and title: {texts()[:12]}")
            wait_for(lambda: re.findall(r"AT (\d+)", log())[-1] == was, 5, f"it scrolled to {was}, as it was")
            wait_for(lambda: strength("→") > 1.5 * grey and strength("←") < 1.2 * grey, 5,
                     f"Forward to be lit and Back greyed: {strength('→')}, {strength('←')}, both greyed {grey}")
            b.press("→")
            wait_for(lambda: 'POP {"v":2} /spa/two\n' in log(), 10, "the page told of Forward")
            wait_for(lambda: on_screen(s, BLUE, "spa3") > 20000 and first + "/two?t=5" in texts(), 10, "the second place again")
            b.ptr.click(960, 600)                              # (its own history.back())
            wait_for(lambda: log().count("POP null /spa\n") == 2 and on_screen(s, GREEN, "spa4") > 20000, 10, "the page's own back()")
            check(site.requests.count("/spa") == 1 and not any("two" in r for r in site.requests), f"the moves loaded something: {site.requests}")
            b.ptr.click(960, 600)                              # (to a page that sends on at once)
            wait_for(lambda: on_screen(s, PINK, "landing") > 20000, 20, "where the page between sends")
            b.press("←")  
            wait_for(lambda: site.requests.count("/spa") == 2, 15, f"Back past the page between: {site.requests}")
            wait_for(lambda: on_screen(s, GREEN, "spa5") > 20000 and first in texts(), 20, "the first page, loaded again")
            time.sleep(1)
            check(site.requests.count("/hop") == 1, f"Back went to the page that only sends on: {site.requests}")
            b.close()

            # Ended suddenly at the second place, started again and restored: Back loads the first.
            session = data_of(s.home, "com.freebsdx.browser", "browser", "session")
            kept = lambda: open(session, "rb").read() if os.path.exists(session) else b""
            wait_for(lambda: not session_pids(os.path.join(base.OUT, "browser")), 15, "the Browser's process to end")
            if os.path.exists(session):
                os.remove(session)
            b = MouseDriver(s, "browser", first)
            wait_for(lambda: on_screen(s, GREEN, "spa6") > 20000, 20, "the page, in a new Browser")
            time.sleep(1)
            b.ptr.click(960, 600)
            wait_for(lambda: b"/spa/two?t=5" in kept(), 10, f"the second place kept: {kept()[:200]!r}")
            exe = os.path.join(base.OUT, "browser")                # (ended suddenly: closed, it starts with a New tab)
            check(kill_session(exe, signal.SIGKILL) >= 1, "the Browser's process")
            wait_for(lambda: not session_pids(exe), 15, "the Browser's process to end")
            b.c.close()
            b = MouseDriver(s, "browser")
            b.press("Restore", 20)
            wait_for(lambda: "/spa/two?t=5" in site.requests, 20, f"the second place loaded: {site.requests}")
            wait_for(lambda: first + "/two?t=5" in texts(), 10, f"its address: {texts()[:12]}")
            time.sleep(1)
            loads = site.requests.count("/spa")
            b.press("←")  
            wait_for(lambda: site.requests.count("/spa") == loads + 1, 15, f"Back to load the first place: {site.requests}")
            wait_for(lambda: first in texts(), 10, f"its address: {texts()[:12]}")

            # A page that starts a download by itself: it stays, and Back goes to the one before.
            folder = os.path.join(s.home, "Downloads")
            at = lambda path: f"http://127.0.0.1:{site.port}{path}"
            def go(path):
                b.key(32, alt=True)                            # Alt+D
                b.type(at(path))
                b.enter()
            go("/auto")
            wait_for(lambda: os.path.exists(os.path.join(folder, "near.bin")), 20, f"the file: {site.requests}")
            time.sleep(1)
            check(on_screen(s, TEAL, "auto1") > 20000, "the page went away for its download")
            check(at("/auto") in texts(), f"the page's own address: {texts()[:12]}")
            b.press("←")  
            wait_for(lambda: site.requests.count("/spa") == loads + 2, 15, f"Back to the page before: {site.requests}")
            wait_for(lambda: first in texts(), 10, f"its address: {texts()[:12]}")
            go("/autofar")                                     # (a new process: only what it asks for is seen)
            wait_for(lambda: os.path.exists(os.path.join(folder, "far.bin")), 20, f"the other site's file: {site.requests}")
            time.sleep(2 * base.TIME_SCALE)
            b.key(105, alt=True)                               # Alt+Left
            wait_for(lambda: site.requests.count("/autofar") == 2, 15, f"Back to the page that sent us to it: {site.requests}")
            b.c.close()
            kill_session(os.path.join(base.OUT, "browser"))
    finally:
        site.close()
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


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
            s.start("xshell", [os.path.join(base.OUT, "xshell")], FBX_UI_DUMP="1")
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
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
            time.sleep(3.0 * base.TIME_SCALE)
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


def s_find(work):
    """Find on the page: Ctrl+F opens the find box and what's typed in it is lit wherever it
    is on the page, broken over two lines too (the current match orange, the others yellow), Enter goes to the next
    match, scrolling the page to it, and Esc closes the box, the page as it was."""
    YELLOW, ORANGE = (255, 235, 59), (255, 150, 50)
    word = "<p style='font:bold 80px sans-serif;margin:20px'>zqxj</p>"
    broken = word.replace("margin", "width:160px;margin").replace("zqxj", "zq&shy;xj")   # (over two lines: "zq-", "xj")
    page = (f"<!doctype html><title>Find</title><body style='margin:0;background:#fff'>{word}{broken}"
            f"<div style='height:3000px'></div>{word}").encode()
    site = FakeWebServer(extra={"/find": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "find") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            b = AppDriver(s, "browser", f"http://127.0.0.1:{site.port}/find")
            wait_for(lambda: "/find" in site.requests, 20, "the page to be asked for")
            time.sleep(4.0 * base.TIME_SCALE)
            check(on_screen(s, ORANGE, "find0") < 200 and on_screen(s, YELLOW, "find0b") < 200, "nothing lit before Ctrl+F")
            b.key(33, ctrl=True)   # Ctrl+F
            time.sleep(1.0 * base.TIME_SCALE)
            b.type("zqxj")
            wait_for(lambda: on_screen(s, ORANGE, "find1") > 1000, 10, "the first match lit orange")
            check(on_screen(s, YELLOW, "find1b") > 1000, "the second match lit yellow")
            b.key(28)   # Enter: the second
            b.key(28)   # and the third, far down
            wait_for(lambda: on_screen(s, ORANGE, "find2") > 1000 and on_screen(s, YELLOW, "find2b") < 200, 10,
                     "the page scrolled to the third match, the first two out of sight")
            b.key(1)    # Esc
            wait_for(lambda: on_screen(s, ORANGE, "find3") < 200, 10, "nothing lit once the box is closed")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_zoom(work):
    """Zoom in the Browser: Ctrl+plus makes the page bigger (laid out anew, so a 200 px box
    is 400 at 200%), Ctrl+wheel steps it too, Ctrl+0 puts it back; a click lands on what's
    drawn there at any zoom; and the site's zoom is kept for its next page."""
    BLUE, YELLOW = (30, 120, 220), (230, 200, 40)
    page = (b"<!doctype html><title>Zoom</title><body style='margin:0;background:#fff'>"
            b"<div style='margin:40px;width:200px;height:60px;background:rgb(30,120,220)'></div>"
            b"<a href='/zoomed-click' style='display:block;margin:0 40px;width:160px;height:80px;"
            b"background:rgb(230,200,40)'></a>")
    site = FakeWebServer(extra={"/zoom": ("text/html", page), "/zoomed-click": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "zoom") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            b = AppDriver(s, "browser", f"http://127.0.0.1:{site.port}/zoom")
            wait_for(lambda: on_screen(s, BLUE, "zoom0") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            at100 = on_screen(s, BLUE, "zoom100")
            for _ in range(5):   # 110, 125, 150, 175, 200
                b.key(13, ctrl=True)
                time.sleep(0.3 * base.TIME_SCALE)
            wait_for(lambda: 3.4 * at100 < on_screen(s, BLUE, "zoom200") < 4.6 * at100, 10,
                     "the box four times the size at 200%")
            # Ctrl+wheel down a notch: 175%.
            pointer = Pointer()
            pointer.to(900, 600)
            pointer.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT,
                                    struct.pack(INPUT_FMT, INPUT_MOUSE_WHEEL, 0, WHEEL_NOTCH, 2, 0)))
            wait_for(lambda: 2.6 * at100 < on_screen(s, BLUE, "zoom175") < 3.4 * at100, 10,
                     "Ctrl+wheel down to step back to 175%")
            b.key(11, ctrl=True)   # Ctrl+0
            wait_for(lambda: 0.8 * at100 < on_screen(s, BLUE, "zoom-reset") < 1.2 * at100, 10, "Ctrl+0 back to 100%")
            for _ in range(5):
                b.key(13, ctrl=True)
                time.sleep(0.3 * base.TIME_SCALE)
            wait_for(lambda: on_screen(s, BLUE, "zoom200b") > 3.4 * at100, 10, "200% again")
            # The link, clicked where it's drawn at 200%.
            pointer.click(*centre_of(s, YELLOW, "zoom-link"))
            wait_for(lambda: "/zoomed-click" in site.requests, 10, "the click on the zoomed link to follow it")
            pointer.close()
            time.sleep(1.0 * base.TIME_SCALE)   # (the zoom kept: saved within half a second)
            b.close()
            # The site's next page, in a new Browser: at its zoom still.
            b = AppDriver(s, "browser", f"http://127.0.0.1:{site.port}/zoom")
            wait_for(lambda: on_screen(s, BLUE, "zoom-kept") > 3.4 * at100, 20, "the site's page at the 200% kept for it")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_contextmenu(work):
    """The Browser's right-click menu: a field's Cut, Paste and Select all; a link's address
    copied; an image opened in a new tab; the page's Reload; and none where the page's script
    cancels contextmenu (it shows its own)."""
    YELLOW, GREEN, PINK, PURPLE = (230, 200, 40), (40, 180, 90), (250, 200, 220), (120, 60, 160)
    RIGHT = 273
    svg = b"<svg xmlns='http://www.w3.org/2000/svg' width='160' height='80'><rect width='160' height='80' fill='rgb(40,180,90)'/></svg>"
    page = (b"<!doctype html><title>Menu</title><body style='margin:0;background:#fff'>"
            b"<form action='/cm-sent' style='margin:40px'><input name='q' value='hello field' "
            b"style='width:300px;height:40px;border:0;background:rgb(250,200,220)'></form>"
            b"<a href='/cm-link' style='display:block;margin:0 40px;width:160px;height:80px;background:rgb(230,200,40)'></a>"
            b"<img src='/cm.svg' style='display:block;margin:40px;width:160px;height:80px'>"
            b"<div id='own' style='margin:0 40px;width:160px;height:80px;background:rgb(120,60,160)'></div>"
            b"<script>document.getElementById('own').addEventListener('contextmenu', e => {"
            b" e.preventDefault(); fetch('/own-menu'); });</script>")
    site = FakeWebServer(extra={"/cm": ("text/html", page), "/cm-link": ("text/html", page),
                                "/cm.svg": ("image/svg+xml", svg)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "contextmenu") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/cm")
            wait_for(lambda: on_screen(s, GREEN, "cm0") > 1000 and on_screen(s, PURPLE, "cm0p") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)

            def right_click(at):
                b.ptr.to(*at)
                time.sleep(0.2)
                for down in (1, 0):
                    b.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT,
                                          struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, RIGHT, down, 0, 0)))
                    time.sleep(0.1)
                time.sleep(0.5 * base.TIME_SCALE)

            def menu_has(*items):
                wait_for(lambda: all(i in [t.strip() for t in b.texts()] for i in items), 5,
                         f"the menu with {items}: {b.texts()[-14:]}")

            def menu_press(item):
                # (The menu's, not the toolbar's Back or Reload: the menu's come last.)
                hits = [(x, y) for x, y, t in b.screen() if t.strip() == item]
                check(hits, f"{item} isn't in the menu: {b.texts()[-14:]}")
                b.ptr.click(b.ox + hits[-1][0] + 5, b.oy + hits[-1][1] + 6)

            field = centre_of(s, PINK, "cm-field")
            link = centre_of(s, YELLOW, "cm-link")
            image = centre_of(s, GREEN, "cm-image")
            own = centre_of(s, PURPLE, "cm-own")

            right_click(field)                                  # the field's: Select all, then Cut
            menu_has("Cut", "Copy", "Paste", "Select all")
            menu_press("Select all")
            right_click(field)
            menu_has("Cut")
            menu_press("Cut")
            time.sleep(0.5 * base.TIME_SCALE)

            right_click(link)                                   # the link's address, pasted in the field
            menu_has("Open link in new tab", "Copy link address", "Find on page")
            check("/cm-link" not in site.requests, "the right click followed the link")
            menu_press("Copy link address")
            time.sleep(0.5 * base.TIME_SCALE)
            right_click(field)
            menu_has("Paste")
            menu_press("Paste")
            time.sleep(0.5 * base.TIME_SCALE)
            b.enter()
            want = f"/cm-sent?q=http%3A%2F%2F127.0.0.1%3A{site.port}%2Fcm-link"
            wait_for(lambda: want in site.requests, 10, f"the form sent with the link's address only: {site.requests}")
            time.sleep(1.0 * base.TIME_SCALE)
            right_click((960, 700))                             # Back, from the page the form went to
            menu_has("Find on page")
            menu_press("Back")
            wait_for(lambda: on_screen(s, GREEN, "cm1") > 1000, 20, "Back to the page")
            time.sleep(1.0 * base.TIME_SCALE)
            image = centre_of(s, GREEN, "cm-image2")
            own = centre_of(s, PURPLE, "cm-own2")

            svgs = site.requests.count("/cm.svg")
            right_click(image)                                  # the image, in a tab of its own
            menu_has("Open image in new tab", "Copy image address", "Download image")
            menu_press("Open image in new tab")
            wait_for(lambda: site.requests.count("/cm.svg") > svgs, 15, "the image opened in a new tab")

            right_click(own)                                    # the page's own: no menu of ours
            wait_for(lambda: "/own-menu" in site.requests, 10, "the page's script to hear contextmenu")
            time.sleep(0.5 * base.TIME_SCALE)
            check("Find on page" not in [t.strip() for t in b.texts()], f"our menu showed over the page's own: {b.texts()[-10:]}")

            pages = site.requests.count("/cm") + sum(r.startswith("/cm-sent") for r in site.requests)
            right_click((own[0] + 400, own[1]))                 # the page's: Reload
            menu_has("Back", "Forward", "Reload", "Find on page", "Open in Chromium")
            menu_press("Reload")
            wait_for(lambda: site.requests.count("/cm") + sum(r.startswith("/cm-sent") for r in site.requests) > pages, 10,
                     "Reload to load the page again")
            b.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_bookmarks(work):
    """Favourites and History in the Browser, as in Edge: Ctrl+D (or the star) keeps a page
    and the star fills; pages shown go into History; what's typed in the address field is
    suggested from both, picked with the arrows; Ctrl+H and Ctrl+Shift+O list them, a row
    goes there and its ✕ takes it away; Clear all empties History. The compositor keeps
    them (the Browser's data folder), for the next start too, and for the Browser alone."""
    RED, BLUE = (200, 40, 40), (40, 70, 200)
    page = lambda title, c: (f"<!doctype html><title>{title}</title><body style='margin:0;background:rgb({c})'>"
                             "<div style='height:2000px'></div>").encode()
    site = FakeWebServer(extra={"/apple": ("text/html", page("Apple page", "200,40,40")),
                                "/banana": ("text/html", page("Banana page", "40,70,200"))})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "bookmarks") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            kept = lambda name: (open(data_of(s.home, "com.freebsdx.browser", "browser", name)).read()
                                 if os.path.exists(data_of(s.home, "com.freebsdx.browser", "browser", name)) else "")
            apple, banana = f"http://127.0.0.1:{site.port}/apple", f"http://127.0.0.1:{site.port}/banana"
            # (A list's rows show the address without http://: the tab's title is a page's too.)
            bare, bare_b = apple.split("://", 1)[1], banana.split("://", 1)[1]
            b = MouseDriver(s, "browser", apple)
            shown = lambda: [t.strip() for t in b.texts()]
            wait_for(lambda: on_screen(s, RED, "bm0") > 20000, 20, "the first page")
            wait_for(lambda: "☆" in shown(), 5, f"the star, empty: {shown()[:20]}")
            wait_for(lambda: apple in kept("history"), 5, f"the page in History: {kept('history')!r}")

            b.key(32, ctrl=True)                                # Ctrl+D: kept, the star filled
            wait_for(lambda: "★" in shown(), 5, f"the star filled: {shown()[:20]}")
            wait_for(lambda: apple in kept("bookmarks") and "Apple page" in kept("bookmarks"), 5,
                     f"kept as a favourite: {kept('bookmarks')!r}")

            b.key(38, ctrl=True)                                # the second page, typed
            b.type(banana)
            b.enter()
            wait_for(lambda: on_screen(s, BLUE, "bm1") > 20000, 15, "the second page")
            wait_for(lambda: banana in kept("history"), 5, f"it in History: {kept('history')!r}")
            check("☆" in shown(), f"the star empty for a page not kept: {shown()[:20]}")

            b.key(38, ctrl=True)                                # typed: suggested, the favourite first
            b.type("apple")
            wait_for(lambda: bare in shown(), 5, f"the favourite suggested: {shown()[:30]}")
            b.key(108)                                          # Down picks it, Enter goes there
            wait_for(lambda: apple in shown(), 3, f"the address field showing what's picked: {shown()[:30]}")
            b.enter()
            wait_for(lambda: on_screen(s, RED, "bm2") > 20000, 15, "the suggestion's page")
            wait_for(lambda: bare not in shown(), 3, f"the suggestions stayed: {shown()[:30]}")

            b.key(35, ctrl=True)                                # Ctrl+H: History, the newest first
            wait_for(lambda: "Search history" in shown() or "Clear all" in shown(), 5, f"History: {shown()[:30]}")
            wait_for(lambda: bare_b in shown() and bare in shown(), 5, f"its pages: {shown()[:30]}")
            t = shown()
            check(t.index(bare) < t.index(bare_b), f"the newest first: {t[:30]}")
            check("Banana page" in t, f"a row's title: {t[:30]}")
            b.press(bare_b)                                     # a row goes there
            wait_for(lambda: on_screen(s, BLUE, "bm3") > 20000, 15, "History's page")
            check("Clear all" not in shown(), "History stayed open")

            b.key(24, ctrl=True, shift=True)                    # Ctrl+Shift+O: Favourites
            wait_for(lambda: bare in shown() and bare_b not in shown(), 5, f"Favourites: {shown()[:30]}")
            b.key(1)                                            # Esc closes it
            wait_for(lambda: bare not in shown(), 5, "Esc to close Favourites")

            b.key(32, ctrl=True)                                # the second kept too, then a new start
            wait_for(lambda: banana in kept("bookmarks"), 5, f"the second kept: {kept('bookmarks')!r}")
            b.close()
            b = MouseDriver(s, "browser", banana)
            shown = lambda: [t.strip() for t in b.texts()]
            wait_for(lambda: on_screen(s, BLUE, "bm4") > 20000, 20, "the page, after a new start")
            wait_for(lambda: "★" in shown(), 5, f"the star filled after a new start: {shown()[:20]}")

            b.key(24, ctrl=True, shift=True)                    # ✕ takes one away
            wait_for(lambda: bare in shown() and bare_b in shown(), 5, f"both favourites: {shown()[:30]}")
            x, y = b.where(bare)
            ux, uy = max(((px, py) for px, py, t in b.screen() if t.strip() == "✕" and abs(b.oy + py + 6 - y) < 30),
                         default=(None, None), key=lambda p: p[0])
            check(ux is not None, f"the row's ✕: {b.screen()[:40]}")
            b.ptr.click(b.ox + ux + 5, b.oy + uy + 6)
            wait_for(lambda: apple not in kept("bookmarks") and banana in kept("bookmarks"), 5,
                     f"taken away, the other kept: {kept('bookmarks')!r}")

            b.key(35, ctrl=True)                                # Clear all
            wait_for(lambda: "Clear all" in shown(), 5, f"History: {shown()[:30]}")
            b.press("Clear all")
            wait_for(lambda: "Nothing in history" in shown(), 5, f"History emptied: {shown()[:30]}")
            wait_for(lambda: kept("history").strip() == "", 5, f"none kept: {kept('history')!r}")
            b.close()

            # Another program asks: refused (the reply says no, and nothing comes with it).
            r = call("com.freebsdx.WebData", 2, b"\0" * 256)
            check(r is None or struct.unpack("<I", r[44:48])[0] == 0, "another program got the favourites")
            wait_for(lambda: "WebData" in s.read_log("compositor") and "DENIED" in s.read_log("compositor"), 5, "it said refused")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_canvas_anim(work):
    """A canvas its page draws on frame by frame shows each drawing, without the page laid
    out for it: on its own, with a hidden element changed at the same time, given another
    size, and with something else on the page changed as well."""
    RED, BLUE, GREEN, ORANGE, PINK = (210, 40, 40), (40, 40, 220), (40, 180, 60), (240, 140, 20), (230, 60, 150)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    page = f"""<!doctype html><title>Canvas</title><body style="margin:0"><canvas id=c width=400 height=200 style="display:block"></canvas>
        <div style="display:none"><b id=clock></b></div><p id=line style="margin:0;width:100px;height:100px">text</p>
        <script>
        const c = document.getElementById("c"), x = c.getContext("2d");
        let colour = "{rgb(RED)}", also = () => {{}}, n = 0;
        const frame = () => {{ x.fillStyle = colour; x.fillRect(0, 0, c.width, c.height); x.fillStyle = "white"; x.fillRect(n++ % 100, 0, 1, 1); also(); requestAnimationFrame(frame); }};
        frame();
        const steps = [
            () => {{ colour = "{rgb(BLUE)}"; }},
            () => {{ colour = "{rgb(GREEN)}"; also = () => {{ document.getElementById("clock").textContent = n; }}; }},
            () => {{ also = () => {{}}; c.width = 600; colour = "{rgb(ORANGE)}"; }},
            () => {{ document.getElementById("line").style.background = "{rgb(PINK)}"; }}];
        addEventListener("mousedown", () => steps.shift()());
        </script>""".encode()
    site = FakeWebServer(extra={"/canvas": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "canvas-anim") as s:
            s.shell()
            s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://127.0.0.1:{site.port}/canvas"], XWEB_DEBUG_PERF="1")
            area = lambda w, h: w * h / 4                       # (on_screen samples one pixel in four)
            shows = lambda colour, w, h: abs(on_screen(s, colour, "ca") - area(w, h)) < area(w, h) * 0.1
            wait_for(lambda: shows(RED, 400, 200), 30, "the canvas")
            ptr = Pointer()
            reports = lambda: [(int(a), int(b), int(c)) for a, b, c in
                               re.findall(r"5s: (\d+) paints .*?, (\d+) layouts .*?, (\d+) hidden only", s.read_log("xwebview"))]
            def quiet(what):
                """Five seconds and more as it is: drawn all along, not laid out."""
                had = len(reports())
                wait_for(lambda: len(reports()) >= had + 2, 20, "two reports")
                paints, layouts, hidden = reports()[had + 1]    # (the first took in the change)
                check(paints >= 25 and layouts - hidden <= 3, f"{what}: {paints} drawings, {layouts} layouts ({hidden} of them nothing to do)")
            quiet("a canvas alone")
            ptr.click(660, 250)
            wait_for(lambda: shows(BLUE, 400, 200), 5, "its next colour")
            ptr.click(660, 250)
            wait_for(lambda: shows(GREEN, 400, 200), 5, "its colour with a hidden clock going")
            quiet("a canvas and a hidden clock")
            ptr.click(660, 250)
            wait_for(lambda: shows(ORANGE, 600, 200), 5, "the wider canvas")
            ptr.click(660, 250)
            wait_for(lambda: shows(PINK, 100, 100), 5, "the line's new background, the canvas still going")
            check(shows(ORANGE, 600, 200), "the canvas with it")
            ptr.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_pointer(work):
    """What a page's scripts hear of the mouse: a drag with its buttons and moves, also out of
    the window, over a frame and in one; the wheel, which scrolls unless it's taken; the right
    and middle buttons; keys by where they are."""
    frame = b"""<!doctype html><body style="margin:0;background:#cde"><script>
        for (const t of ["pointerdown", "pointerup", "wheel"]) addEventListener(t, e => { console.log("SAID", "frame", t, e.button, e.buttons, Math.round(e.deltaY || 0)); });
        addEventListener("pointermove", e => { if (e.buttons) console.log("SAID", "frame", "drag", e.clientX > innerWidth ? "outside" : "inside"); });
        </script>"""
    page = b"""<!doctype html><title>Pointer</title><body style="margin:0;height:3000px">
        <div id=map style="width:600px;height:300px;background:#dec"></div>
        <a id=under href="#under" style="position:absolute;left:620px;top:0;width:500px;height:60px;background:#eee"></a>
        <div style="position:absolute;left:620px;top:0;width:100px;height:60px;overflow:hidden">
        <a href="#card" style="display:block;width:500px;height:60px;background:#ccc"></a></div>
        <iframe src="/frame" style="width:400px;height:200px;border:0;display:block"></iframe>
        <script>
        window.say = (...a) => console.log("SAID", ...a);
        const map = document.getElementById("map");
        for (const t of ["pointerdown", "pointerup", "gotpointercapture", "lostpointercapture", "click", "auxclick", "contextmenu"])
            map.addEventListener(t, e => { say("map", t, e.button, e.buttons); if (t === "contextmenu") e.preventDefault(); });
        let moved = 0, take = true;
        map.addEventListener("pointerdown", e => { moved = 0; if (take) map.setPointerCapture(e.pointerId); });
        map.addEventListener("pointermove", e => { if (e.buttons) moved += e.movementX; });
        map.addEventListener("pointerup", () => say("map moved", moved));
        map.addEventListener("wheel", e => { say("map wheel", Math.round(e.deltaY), e.ctrlKey); if (take) e.preventDefault(); }, { passive: false });
        addEventListener("scroll", () => say("scrolled"));
        addEventListener("hashchange", () => say("went to", location.hash));
        for (const t of ["keydown", "keyup"]) addEventListener(t, e => say(t, e.code));
        addEventListener("keydown", e => { if (e.code === "KeyL") take = false; });
        </script>""".replace(b"\n        <iframe", b"<iframe")
    site = FakeWebServer(extra={"/pointer": ("text/html", page), "/frame": ("text/html", frame)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-pointer") as s:
            s.shell()
            s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://127.0.0.1:{site.port}/pointer"])
            wait_for(lambda: on_screen(s, (0xcc, 0xdd, 0xee), "wp") > 5000 and on_screen(s, (0xdd, 0xee, 0xcc), "wp") > 5000, 30, "the page and its frame")
            ptr, keys = Pointer(), Keys()
            heard = lambda: re.findall(r"SAID (.*)", s.read_log("xwebview"))
            def told(what, do):
                """What the page says after `do`, once `what` is in it."""
                had = len(heard())
                do()
                try:
                    wait_for(lambda: what in heard()[had:], 5, what)
                except Failed:
                    raise Failed(f"{what!r} isn't in {heard()[had:]}")
                return heard()[had:]

            x, y = 560, 300                      # in the map
            said = told("map lostpointercapture 0 0", lambda: ptr.drag(x, y, 200, 0))
            check(said[:2] == ["map pointerdown 0 1", "map gotpointercapture 0 1"], f"a press: {said}")
            check("map moved 200" in said and "map pointerup 0 0" in said, f"a drag: {said}")
            # Out of the window on the left, and down over the frame: the map's all the way.
            said = told("map lostpointercapture 0 0", lambda: ptr.drag(x, y, -500, 0))
            check("map moved -500" in said, f"a drag out of the window: {said}")
            said = told("map pointerup 0 0", lambda: ptr.drag(x, y, 0, 250))
            check(not any(l.startswith("frame") for l in said), f"a drag over the frame: {said}")
            # In the frame, and out of it.
            said = told("frame pointerup 0 0 0", lambda: ptr.drag(x, 550, 400, 0))
            check("frame pointerdown 0 1 0" in said and "frame drag inside" in said and "frame drag outside" in said, f"a drag in a frame: {said}")
            # A link cut off by what it's in doesn't take the click of the one that's there.
            told("went to #under", lambda: ptr.click(360 + 620 + 300, y - 90))
            told("went to #card", lambda: ptr.click(360 + 620 + 50, y - 90))
            # The other buttons.
            def button(code):
                ptr.to(x, y)
                ptr._inject(base.INPUT_MOUSE_BUTTON, code, 1)
                ptr._inject(base.INPUT_MOUSE_BUTTON, code, 0)
            said = told("map contextmenu 2 0", lambda: button(273))
            check("map pointerdown 2 2" in said and "map pointerup 2 0" in said and "map click 0 0" not in said, f"the right button: {said}")
            said = told("map auxclick 1 0", lambda: button(274))
            check("map pointerdown 1 4" in said and "map click 0 0" not in said, f"the middle button: {said}")
            # The wheel: taken, it doesn't scroll; left, it does.
            said = told("map wheel 100 false", lambda: ptr.wheel(x, y, base.WHEEL_NOTCH))
            check("scrolled" not in said, f"the wheel, taken: {said}")
            told("frame wheel 0 0 100", lambda: ptr.wheel(x, 550, base.WHEEL_NOTCH))
            told("keydown KeyL", lambda: keys.press(38))
            check("keyup KeyL" in heard(), "a key let go")
            ptr.wheel(x, 300, -base.WHEEL_NOTCH, 3)   # (back to the top)
            time.sleep(1)
            told("scrolled", lambda: ptr.wheel(x, 200, base.WHEEL_NOTCH))
            check(s.procs[-1].poll() is None, "the Browser ended")
            ptr.close()
            keys.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_web_offscreen(work):
    """A worker draws on canvases the page gave it: one by WebGL, one in 2D with text (the
    fonts are the page's), and a picture it makes comes back; the page goes on meanwhile."""
    worker = b"""onmessage = (e) => {
        const { gl: g, flat, name } = e.data;
        const gl = g.getContext('webgl2'), c = flat.getContext('2d');
        console.log('DREW', gl instanceof WebGL2RenderingContext, name);
        let n = 0;
        const frame = () => {
          gl.clearColor(...(++n < 20 ? [1, 0, 0, 1] : [0, 0.8, 0.4, 1])); gl.clear(gl.COLOR_BUFFER_BIT);
          c.fillStyle = '#336699'; c.fillRect(0, 0, 300, 200);
          c.fillStyle = '#ffffff'; c.font = 'bold 60px sans-serif'; c.fillText('Aaa', 20, 120);
          if (n < 40) requestAnimationFrame(frame);
          else { const o = new OffscreenCanvas(50, 50), x = o.getContext('2d'); x.fillStyle = '#cc00cc'; x.fillRect(0, 0, 50, 50); const b = o.transferToImageBitmap(); postMessage(b, [b]); }
        };
        requestAnimationFrame(frame);
      };"""
    page = b"""<!doctype html><title>Offscreen</title><body style="margin:0;background:#fff">
        <canvas id=a width=300 height=200></canvas><canvas id=b width=300 height=200></canvas><canvas id=c width=300 height=200></canvas><script>
        const w = new Worker('/draw.js'), gl = a.transferControlToOffscreen(), flat = b.transferControlToOffscreen();
        w.postMessage({ gl, flat, name: 'worker' }, [gl, flat]);
        w.onmessage = (e) => { c.getContext('2d').drawImage(e.data, 0, 0, 300, 200); console.log('BACK', e.data.width); };
        w.onerror = (e) => console.log('FAILED', e.message);
        </script>"""
    site = FakeWebServer(extra={"/offscreen": ("text/html", page), "/draw.js": ("text/javascript", worker)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-offscreen") as s:
            s.shell()
            s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://127.0.0.1:{site.port}/offscreen"])
            log = lambda: s.read_log("xwebview")
            wait_for(lambda: "BACK 50" in log() or "FAILED" in log(), 30, "the worker's picture")
            check("DREW true worker" in log() and "FAILED" not in log(), log()[-400:])
            area = 300 * 200 / 4   # (one pixel in four is looked at)
            wait_for(lambda: on_screen(s, (0, 204, 102), "off") > area * 0.98, 5, "what WebGL drew in the worker")
            check(on_screen(s, (0xcc, 0, 0xcc), "off") > area * 0.98, "the picture it sent isn't on the page")
            blue, white = on_screen(s, (0x33, 0x66, 0x99), "off"), on_screen(s, (255, 255, 255), "off")
            check(area * 0.75 < blue < area * 0.98, f"its 2D canvas, with text: {blue} of {area}")
            check(s.procs[-1].poll() is None, "the Browser ended")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_web_fullscreen(work):
    """A click puts one element on the whole screen, out of a box that's scaled, faded and
    clipped; without a click it's refused; Esc brings the page back, with its bars. The
    same asked by a frame the page lets, and refused to one it doesn't."""
    page = b"""<!doctype html><title>Full</title><body style="margin:0;background:#fff">
        <div style="transform:scale(.5);opacity:.5;overflow:hidden;position:relative;z-index:1;width:400px;height:200px;filter:grayscale(1)">
          <div id=box style="background:#00cc66;width:200px;height:100px"></div></div>
        <div style="position:absolute;z-index:99;left:500px;top:0;width:200px;height:100px;background:#cc00cc"></div>
        <iframe id=yes src="/inner?yes" allowfullscreen style="position:absolute;left:0;top:300px;width:300px;height:100px;border:0"></iframe>
        <iframe id=no src="/inner?no" style="position:absolute;left:400px;top:300px;width:300px;height:100px;border:0"></iframe>
        <script>
        const say = (...x) => console.log(...x);
        document.addEventListener('fullscreenchange', (e) => say('CHANGE', e.target.id || e.target.localName, document.fullscreenElement && document.fullscreenElement.id, box.matches(':fullscreen')));
        addEventListener('resize', () => say('SIZE', innerWidth, innerHeight));
        box.requestFullscreen().catch((e) => say('REFUSED', e.name, document.fullscreenEnabled));
        box.onclick = () => box.requestFullscreen().then(() => { const r = box.getBoundingClientRect(), g = getComputedStyle(box), p = getComputedStyle(box.parentNode); say('GRANTED', r.x, r.y, r.width, r.height, g.position, g.zIndex, g.width, g.backgroundColor, 'in', p.transform, p.opacity, p.filter, p.zIndex, p.overflow); });
        </script>"""
    inner = b"""<!doctype html><body style="margin:0;background:#3366ff"><script>
        onclick = () => document.documentElement.requestFullscreen().then(() => console.log('FRAME GRANTED', document.fullscreenElement.localName), (e) => console.log('FRAME REFUSED', e.name));
        document.onfullscreenchange = () => console.log('FRAME CHANGE', !!document.fullscreenElement);
        </script>"""
    site = FakeWebServer(extra={"/full": ("text/html", page), "/inner?yes": ("text/html", inner), "/inner?no": ("text/html", inner)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-fullscreen") as s:
            s.shell()
            s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://127.0.0.1:{site.port}/full"])
            log = lambda: s.read_log("xwebview")
            wait_for(lambda: "REFUSED TypeError true" in log(), 30, "refused without a click")
            whole = 1920 * 1080 / 4   # (one pixel in four is looked at)
            green, blue = (0, 0xcc, 0x66), (0x33, 0x66, 0xff)
            x, y = 360, 186   # where the page starts
            ptr, keys = Pointer(), Keys()
            time.sleep(1)
            ptr.click(x + 150, y + 75)
            wait_for(lambda: "GRANTED" in log() and "CHANGE box box true" in log(), 10, "the full screen")
            wait_for(lambda: "SIZE 1920 1080" in log(), 5, "the page told its size")
            wait_for(lambda: on_screen(s, green, "full") > whole * 0.9, 5, "the box over the whole screen")
            wait_for(lambda: on_screen(s, green, "full") > whole * 0.999, 8, "what's said of Esc gone")
            keys.press(1)
            wait_for(lambda: "CHANGE box null false" in log(), 5, "the page told it's over")
            wait_for(lambda: on_screen(s, (0xcc, 0, 0xcc), "back") > 200 * 100 / 4 * 0.98 and on_screen(s, green, "back") < 100, 5, "the page as it was")
            ptr.click(x + 450, y + 350)
            wait_for(lambda: "FRAME REFUSED TypeError" in log(), 5, "a frame that may not")
            ptr.click(x + 150, y + 350)
            wait_for(lambda: "FRAME GRANTED html" in log() and "CHANGE yes yes" in log(), 8, "a frame's full screen")
            wait_for(lambda: on_screen(s, blue, "frame") > whole * 0.9, 5, "the frame over the whole screen")
            keys.press(1)
            wait_for(lambda: "FRAME CHANGE false" in log() and "CHANGE yes null" in log(), 5, "both told it's over")
            check(s.procs[-1].poll() is None, "the Browser ended")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_cursor_still(work):
    """The pointer's shape is right without it moving: a banner pushes the link from under it
    and lets it back (the hand stayed till the next move), and the wheel scrolls it away."""
    page = b"""<!doctype html><title>Still</title><body style="margin:0;background:#36f;height:3000px"><div id=b></div>
        <a href="/no" style="display:block;width:600px;height:150px;background:#fc0">link</a>
        <script>let on=false;setInterval(()=>{if(scrollY<1)b.style.height=(on=!on)?'300px':'0'},2500)</script>"""
    site = FakeWebServer(extra={"/still": ("text/html", page)})
    def shape():
        r = call("com.freebsdx.Headless", 0x05)
        return struct.unpack("<I", r[44:48])[0] if r else None
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "cursor-still") as s:
            s.shell()
            s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://127.0.0.1:{site.port}/still"])
            wait_for(lambda: on_screen(s, (0x33, 0x66, 0xff), "shown") > 2000, 30, "the page")
            ptr = Pointer()
            ptr.to(360 + 300, 186 + 75)
            for want, what in [(4, "the hand on the link"), (1, "the arrow, the link pushed away"), (4, "the hand, the link back"), (1, "the arrow again"), (4, "and the hand")]:
                wait_for(lambda: shape() == want, 8, f"{what} ({want}; it was {shape()})")
            ptr._inject(INPUT_MOUSE_WHEEL, 0, 5 * abs(WHEEL_NOTCH))
            time.sleep(1.0 * base.TIME_SCALE)
            if shape() != 1:                            # (the other way is down)
                ptr._inject(INPUT_MOUSE_WHEEL, 0, -10 * abs(WHEEL_NOTCH))
            wait_for(lambda: shape() == 1, 5, f"the arrow, the link scrolled away (it was {shape()})")
            time.sleep(3.0 * base.TIME_SCALE)
            check(shape() == 1, f"it stays, over nothing ({shape()})")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_name(work):
    """The Browser has one name: a site's server hears, for the page and all it asks for,
    what its scripts read in navigator.userAgent (a page's and a worker's)."""
    page = b"""<!doctype html><title>Name</title><body style="margin:0;background:#36f"><script>
        const tell = (who, name) => fetch('/said?' + who + '=' + encodeURIComponent(name));
        tell('page', navigator.userAgent);
        const w = new Worker('/w.js'); w.onmessage = (e) => tell('worker', e.data);
        new Image().src = '/picture';</script>"""
    site = FakeWebServer(extra={"/name": ("text/html", page), "/said": ("text/plain", b"ok"), "/picture": ("text/plain", b""),
                                "/w.js": ("text/javascript", b"postMessage(navigator.userAgent)")})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-name") as s:
            s.shell()
            s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://127.0.0.1:{site.port}/name"])
            said = lambda: {k: v for p, _ in list(site.agents) if p.startswith("/said?") for k, v in urllib.parse.parse_qsl(p.split("?", 1)[1])}
            wait_for(lambda: len(said()) == 2, 30, "the page and its worker to say their name")
            wait_for(lambda: any(p == "/picture" for p, _ in site.agents), 10, "the picture to be asked for")
            heard = {a for _, a in site.agents}
            check(len(heard) == 1, f"one name for the server: {heard}")
            check(set(said().values()) == heard, f"and the scripts' is the same: {said()}")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_language(work):
    """Sites are asked for their pages in the desktop's language, and scripts are told the same: one there in
    Korean and in English opened in English on a Korean desktop. A script that asks for another gets it."""
    page = b"""<!doctype html><title>Language</title><body style="margin:0;background:#36f"><script>
        fetch('/said?page=' + encodeURIComponent(navigator.languages.join()));
        const w = new Worker('/w.js'); w.onmessage = (e) => fetch('/said?worker=' + encodeURIComponent(e.data));
        fetch('/french', { headers: { 'Accept-Language': 'fr' } });
        new Image().src = '/picture';</script>"""
    want = {"ko_KR.UTF-8": ("ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7", "ko-KR,ko,en-US"), "en_US.UTF-8": ("en-US,en;q=0.9", "en-US,en")}
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        for locale, (header, languages) in want.items():
            site = FakeWebServer(extra={"/language": ("text/html", page), "/said": ("text/plain", b"ok"), "/picture": ("text/plain", b""),
                                        "/french": ("text/plain", b"ok"), "/w.js": ("text/javascript", b"postMessage(navigator.languages.join())")})
            name = "web-language-" + locale[:2]
            home = os.path.join(work, name, "home")
            os.makedirs(home, exist_ok=True)
            with open(os.path.join(home, ".freebsdx-locale"), "w") as f:
                f.write(locale + "\n")
            try:
                with Session(work, name) as s:
                    s.shell()
                    s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://127.0.0.1:{site.port}/language"])
                    said = lambda: {k: v for p, _ in list(site.languages) if p.startswith("/said?") for k, v in urllib.parse.parse_qsl(p.split("?", 1)[1])}
                    wait_for(lambda: len(said()) == 2, 30, "the page and its worker to say their languages")
                    wait_for(lambda: {"/picture", "/french"} <= {p for p, _ in site.languages}, 10, "the picture and the French")
                    check(set(said().values()) == {languages}, f"{locale}: the scripts' {said()}")
                    heard = {p.split("?")[0]: l for p, l in site.languages}
                    check(heard.pop("/french") == "fr", "a script's own choice goes")
                    check(set(heard.values()) == {header}, f"{locale}: the server heard {heard}")
            finally:
                site.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_tabs_wait(work):
    """The tabs opened again after a sudden end load once they're looked at: at once, six shops' took most of
    the machine. Those that wait have their address for a title, and are still in the session."""
    RED, BLUE, GREEN = (200, 40, 40), (40, 70, 200), (40, 170, 70)
    page = lambda title, c: ("text/html", f"<!doctype html><title>{title}</title><body style='margin:0;background:rgb({c})'>".encode())
    site = FakeWebServer(extra={"/apple": page("Apple", "200,40,40"), "/banana": page("Banana", "40,70,200"), "/cherry": page("Cherry", "40,170,70")})
    exe = os.path.join(base.OUT, "browser")
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "tabs-wait") as s:
            s.shell()
            session = data_of(s.home, "com.freebsdx.browser", "browser", "session")
            os.makedirs(os.path.dirname(session), exist_ok=True)
            states = [f"xweb-handoff 1\n0\n0\n0 http://127.0.0.1:{site.port}/{n}\n" for n in ("apple", "banana", "cherry")]
            with open(session, "w") as f:
                f.write("xweb-session 1\n" + "".join(f"{len(st)}\n{st}" for st in states))
            asked = lambda: [r for r in site.requests if r in ("/apple", "/banana", "/cherry")]
            b = MouseDriver(s, "browser")
            b.press("Restore", 15)
            wait_for(lambda: on_screen(s, RED, "tw1") > 20000, 20, "the first tab")
            wait_for(lambda: len(session_pids(exe)) == 3, 20, "a process for each tab")
            time.sleep(4.0 * base.TIME_SCALE)           # (longer than they look before they load)
            check(asked() == ["/apple"], f"only the one in front is loaded: {asked()}")
            check(on_screen(s, RED, "tw2") > 20000, "the first tab stays in front")
            kept = open(session, "rb").read()
            check(all(n in kept for n in (b"/apple", b"/banana", b"/cherry")), f"all in the session: {kept!r}")
            b.key(3, ctrl=True)                         # Ctrl+2
            wait_for(lambda: on_screen(s, BLUE, "tw3") > 20000, 15, "the second tab, looked at")
            check(asked() == ["/apple", "/banana"], f"and not the third: {asked()}")
            # Ended with one that was never looked at: it's there the next time too.
            check(kill_session(exe) >= 3, "the tabs' processes")
            wait_for(lambda: not session_pids(exe), 15, "the tabs' processes to end")
            b.c.close()
            b = MouseDriver(s, "browser")
            b.press("Restore", 15)
            wait_for(lambda: len(session_pids(exe)) == 3, 20, "three tabs again")
            time.sleep(2.0 * base.TIME_SCALE)
            b.key(4, ctrl=True)                         # Ctrl+3
            wait_for(lambda: on_screen(s, GREEN, "tw4") > 20000, 15, "the third tab, looked at the second time")
            check(asked().count("/banana") == 1, f"the second not again: {asked()}")
            b.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_link_changes(work):
    """A link is followed by what it is, not by where it went when it was pressed: a page that
    changes its address as it's clicked (Naver's search results, each to its counter first:
    none of them opened), or takes it away (a menu that closes), or makes it anew in between."""
    page = b"""<!doctype html><title>Links</title><body style="margin:0;background:#36f">
        <style>a{position:absolute;top:0;width:100px;height:100px;background:#fc0}</style>
        <a style="left:0" href="/no#1" target="_blank" onclick="this.href='/counted'">1</a>
        <a style="left:100px" href="/taken" target="_blank" onclick="this.remove()">2</a>
        <a style="left:200px" href="/anew" target="_blank" onmousedown="const c=this.cloneNode(true);this.replaceWith(c)">3</a>
        <a style="left:300px" href="/no#4" onclick="this.removeAttribute('href')">4</a>
        <a style="left:400px" href="/no#5">5</a><a style="left:500px" href="/no#6">6</a>
        <iframe srcdoc="<body style='margin:0'><a href='/no#7' target='_blank' onclick='this.href=&quot;/framed&quot;' style='display:block;height:100px;background:#0c6'>7</a>"
            style="position:absolute;top:0;left:600px;width:100px;height:100px;border:0"></iframe>"""
    there = ("text/html", b"<title>there</title>there")
    site = FakeWebServer(extra={"/links": ("text/html", page), "/counted": there, "/taken": there, "/anew": there, "/framed": there, "/no": there})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "link-changes") as s:
            s.shell()
            s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://127.0.0.1:{site.port}/links"])
            wait_for(lambda: on_screen(s, (0x33, 0x66, 0xff), "shown") > 2000, 30, "the page")
            ptr = Pointer()
            x, y = 360, 186   # where the page starts
            def went(before):
                return [r for r in site.requests[before:] if "favicon" not in r]
            # Those that go nowhere first: what the others open is in front of the page.
            before = len(site.requests)
            ptr.click(x + 350, y + 50)
            ptr.drag(x + 450, y + 50, 100, 0)          # pressed on one, let go on another
            time.sleep(1.5 * base.TIME_SCALE)
            check(not went(before), f"no link now, and two links: went to {went(before)}")
            for at, to in [(50, "/counted"), (150, "/taken"), (250, "/anew"), (650, "/framed")]:
                before = len(site.requests)
                ptr.click(x + at, y + 50)
                wait_for(lambda: to in went(before), 15, f"{to} (went to {went(before)})")
                check(went(before) == [to], f"only {to}: {went(before)}")
                for state in (1, 0):                   # Ctrl+W
                    send("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 17, state, 2, 0))
                wait_for(lambda: on_screen(s, (0x33, 0x66, 0xff), "back") > 2000, 15, "the page again")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_cursor(work):
    """The page says the pointer's shape: over a map's open hand, closed while it drags, none
    over a game's; a button's and a link's own; in a frame as well."""
    page = b"""<!doctype html><title>Shapes</title><body style="margin:0;background:#fff">
        <style>div,a,button{position:absolute;top:0;width:100px;height:100px;border:0}</style>
        <div style="left:0;cursor:grab" onmousedown="this.style.cursor='grabbing'" onmouseup="this.style.cursor='grab'"></div>
        <div style="left:100px;cursor:none"></div><div style="left:200px;cursor:ew-resize"></div><div style="left:300px"></div>
        <a style="left:400px" href="#x">link</a><button style="left:500px;cursor:not-allowed">no</button>
        <iframe src="/inner" style="position:absolute;top:0;left:600px;width:100px;height:100px;border:0"></iframe>"""
    site = FakeWebServer(extra={"/shapes": ("text/html", page), "/inner": ("text/html", b"<body style='margin:0;height:100px;cursor:zoom-in;background:#36f'>")})
    def shape():
        r = call("com.freebsdx.Headless", 0x05)
        return struct.unpack("<I", r[44:48])[0] if r else None
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-cursor") as s:
            s.shell()
            s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://127.0.0.1:{site.port}/shapes"])
            wait_for(lambda: on_screen(s, (0x33, 0x66, 0xff), "shown") > 2000, 30, "the page and its frame")
            ptr = Pointer()
            x, y = 360, 186   # where the page starts
            for at, want, what in [(50, 16, "an open hand"), (150, 35, "none"), (250, 26, "a side's arrows"), (350, 1, "the arrow"),
                                   (450, 4, "a link's hand"), (550, 15, "not allowed"), (650, 33, "a frame's magnifier")]:
                ptr.to(x + at, y + 50)
                for _ in range(3):   # (it stays, moving about)
                    ptr._inject(INPUT_MOUSE_MOVE, 3, 1)
                wait_for(lambda: shape() == want, 5, f"{what} ({want}; it was {shape()})")
            ptr.to(x + 50, y + 50)
            ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
            for _ in range(3):
                ptr._inject(INPUT_MOUSE_MOVE, 4, 2)
            wait_for(lambda: shape() == 17, 5, "a closed hand while it drags")
            ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
            ptr._inject(INPUT_MOUSE_MOVE, 2, 2)
            ptr._inject(INPUT_MOUSE_MOVE, 2, 2)
            wait_for(lambda: shape() == 16, 5, "the open one again")
            ptr.to(960, 1052)
            wait_for(lambda: shape() in (1, 4), 5, "the taskbar's own")
            check(s.procs[-1].poll() is None, "the Browser ended")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_web_pointerlock(work):
    """A click, and the page holds the pointer: it stays where it is and the page hears how
    it moves, past the screen's edge too; presses and the wheel are the element's that has
    it, not what's under it. Esc lets go, and the page can't take it again by itself;
    one that lets go itself can. With the full screen, Esc ends both."""
    page = b"""<!doctype html><title>Hold</title><body style="margin:0;background:#fff">
        <div id=view style="background:#00cc66;width:400px;height:300px"></div>
        <a href="/elsewhere" id=link style="position:absolute;left:0;top:100px;width:400px;height:50px;background:#cc00cc">link</a><script>
        const say = (...x) => console.log(...x);
        let x = 0, y = 0, n = 0, at = null, both = false, tried = false;
        const hold = () => view.requestPointerLock().then(() => say('HELD'), (e) => say('REFUSED', e.name));
        hold();
        document.onpointerlockchange = () => { say('CHANGE', document.pointerLockElement && document.pointerLockElement.id); x = y = 0; if (!document.pointerLockElement && !tried) { tried = true; setTimeout(hold, 200); } };
        view.onmousemove = (e) => { if (!document.pointerLockElement) return; x += e.movementX; y += e.movementY; at ??= e.clientX + ',' + e.clientY; if (at !== e.clientX + ',' + e.clientY) say('MOVED'); say('BY', x, y); };
        view.onclick = () => { if (document.pointerLockElement) return say('CLICKED IN IT'); if (both) view.requestFullscreen(); hold(); };
        view.onwheel = () => say('WHEEL');
        onkeydown = (e) => { say('KEY', e.code); if (e.code === 'KeyQ') document.exitPointerLock(); if (e.code === 'KeyR') hold(); if (e.code === 'KeyB') both = true; };
        </script>"""
    site = FakeWebServer(extra={"/hold": ("text/html", page), "/elsewhere": ("text/html", b"<title>Elsewhere</title>")})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-pointerlock") as s:
            s.shell()
            s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://127.0.0.1:{site.port}/hold"])
            log = lambda: s.read_log("xwebview")
            count = lambda what: log().count(what)
            wait_for(lambda: "REFUSED NotAllowedError" in log(), 30, "refused without a click")
            ptr, keys = Pointer(), Keys()
            time.sleep(1)
            x, y = 360, 186   # where the page starts
            ptr.click(x + 200, y + 50)
            wait_for(lambda: "HELD" in log() and "CHANGE view" in log(), 8, "the pointer held")
            for _ in range(5):
                ptr._inject(INPUT_MOUSE_MOVE, 900, 30)   # (past the edge of the screen)
            wait_for(lambda: "BY 4500 150" in log(), 5, "every move told, in full")
            ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
            ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
            ptr._inject(INPUT_MOUSE_WHEEL, 0, 10)
            wait_for(lambda: "CLICKED IN IT" in log() and "WHEEL" in log(), 5, "a press and the wheel, the element's")
            keys.press(1)
            wait_for(lambda: "CHANGE null" in log(), 5, "let go at Esc")
            wait_for(lambda: count("REFUSED NotAllowedError") == 2, 5, "not held again by the page alone")
            check("KEY Escape" not in log(), "that Esc was the page's too")
            # Let go by the page: it may have it again. (Where the pointer was: over the box.)
            ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
            ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
            wait_for(lambda: count("CHANGE view") == 2, 5, "held by another click, where it was left")
            keys.press(16)   # q
            wait_for(lambda: count("CHANGE null") == 2, 5, "let go by the page")
            keys.press(19)
            wait_for(lambda: count("CHANGE view") == 3, 5, "held again by the page")
            keys.press(16)
            wait_for(lambda: count("CHANGE null") == 3, 5, "let go again")
            # Both at once, as a game does.
            keys.press(48)   # b
            ptr.click(x + 200, y + 50)
            wait_for(lambda: count("CHANGE view") == 4, 5, "held with the full screen")
            wait_for(lambda: on_screen(s, (0, 0xcc, 0x66), "both") > 1920 * 1080 / 4 * 0.9, 8, "the full screen")
            keys.press(1)
            wait_for(lambda: count("CHANGE null") == 4, 5, "let go at Esc, from the full screen")
            wait_for(lambda: 100 < on_screen(s, (0, 0xcc, 0x66), "after") < 1920 * 1080 / 16, 5, "the page back in its window")
            check("MOVED" not in log() and "Elsewhere" not in log(), "it moved, or clicked what was under it")
            check(s.procs[-1].poll() is None, "the Browser ended")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_tab_close(work):
    """A tab's ✕ closes it whatever its page is doing: a tab behind the one shown, the
    one shown while its script never ends, one middle-clicked; the closed one comes back
    with Ctrl+Shift+T. A window closed ends all its tabs, the hidden and the stuck too."""
    GREEN, BLUE, RED = (40, 180, 60), (40, 40, 220), (210, 40, 40)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    links = "".join(f"<a href={to} style='display:block;height:300px;background:{rgb(GREEN)}'>{to}</a>" for to in ("/two", "/stuck"))
    one = f"<!doctype html><title>Tab One</title><body style='margin:0'>{links}".encode()
    two = f"<!doctype html><title>Tab Two</title><body style='margin:0;background:{rgb(BLUE)}'>".encode()
    # (It's stuck once it's been in front a moment: shown and drawn first.)
    stuck = (f"<!doctype html><title>Stuck</title><body style='margin:0;height:100vh;background:{rgb(RED)}'>"
             "<script>addEventListener('mousedown', () => { fetch('/is-stuck'); setTimeout(() => { for (;;); }, 1000); })</script>").encode()
    site = FakeWebServer(extra={"/one": ("text/html", one), "/two": ("text/html", two), "/stuck": ("text/html", stuck),
                                "/is-stuck": ("text/plain", b"")})
    browser = os.path.join(base.OUT, "browser")
    TOP = 186 - 84                                              # the window's top: its tab row and toolbar are 84 tall
    cross = lambda i: (360 + 6 + 240 * (i + 1) - 19, TOP + 23)   # tab i's close sign
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "tab-close") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            tabs = lambda: len(session_pids(browser))
            b = AppDriver(s, "browser", f"http://127.0.0.1:{site.port}/one")
            wait_for(lambda: on_screen(s, GREEN, "tc0") > 20000, 20, "the first page")
            ptr = Pointer()

            def press(button, mods=0):
                for down in (1, 0):
                    ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, button, down, mods, 0)))
                    time.sleep(0.1)

            def behind(path, y):
                """The link's page in a tab behind (Ctrl+click)."""
                asked = site.requests.count(path)
                ptr.to(660, 186 + y)
                time.sleep(0.2)
                press(BTN_LEFT, 2)
                wait_for(lambda: site.requests.count(path) > asked, 15, f"{path} to be asked for")
                time.sleep(3.0 * base.TIME_SCALE)
                check(on_screen(s, GREEN, "tcb") > 20000, "the first tab stays in front")

            def stick():
                """The second tab in front, its script never ending."""
                b.key(3, ctrl=True)   # Ctrl+2
                wait_for(lambda: on_screen(s, RED, "tcs") > 20000, 10, "the page that gets stuck, in front")
                asked = site.requests.count("/is-stuck")
                ptr.click(960, 500)
                wait_for(lambda: site.requests.count("/is-stuck") > asked, 10, "the page to say it's getting stuck")
                time.sleep(2.0 * base.TIME_SCALE)

            behind("/two", 100)
            check(tabs() == 2, f"two tabs, a process each: {tabs()}")
            ptr.click(*cross(1))
            wait_for(lambda: tabs() == 1, 5, "the tab behind to close by its ✕")
            check(on_screen(s, GREEN, "tc1") > 20000 and on_screen(s, BLUE, "tc1b") < 1000, "the tab in front stays")
            b.key(20, ctrl=True, shift=True)                    # Ctrl+Shift+T
            wait_for(lambda: on_screen(s, BLUE, "tc2") > 20000, 20, "the closed tab back")
            ptr.to(360 + 6 + 240 + 60, TOP + 23)
            time.sleep(0.2)
            press(274)                                          # the middle button, on the tab shown
            wait_for(lambda: on_screen(s, GREEN, "tc3") > 20000, 5, "the middle-clicked tab to close")
            wait_for(lambda: tabs() == 1, 5, "its process to end")

            behind("/stuck", 400)
            stick()
            ptr.click(*cross(1))
            wait_for(lambda: on_screen(s, GREEN, "tc4") > 20000, 4, "the stuck tab to close by its ✕")
            wait_for(lambda: tabs() == 1, 8, "the stuck page's process to end")

            behind("/two", 100)
            behind("/stuck", 400)                               # (right after the first: second of three)
            stick()
            check(tabs() == 3, f"three tabs: {tabs()}")
            ptr.click(1560 - 23, TOP + 20)                      # the window's ✕
            wait_for(lambda: on_screen(s, RED, "tc5") < 1000, 5, "the window to go")
            wait_for(lambda: tabs() == 0, 8, "all its tabs' processes to end")
            ptr.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_tab_close_asked(work):
    """Closing a tab whose page asks not to be left (beforeunload, with something typed in it)
    asks first, by its ✕ from behind (it comes in front to ask), Ctrl+W and its window's ✕:
    Cancel keeps it, Leave closes it. One nothing was done in closes at once, and one whose
    page never answers is closed after two seconds."""
    BLUE, GREEN = (40, 40, 220), (40, 180, 60)
    links = "".join(f"<a href={to} style='display:block;height:250px'>{to}</a>" for to in ("/again", "/plain"))
    def page(handler):
        return ("<!doctype html><title>Edit</title><body style='margin:0;height:100vh;background:rgb(40,40,220)'>"
                f"{links}<input autofocus><script>addEventListener('beforeunload', (e) => {{ {handler} }});</script>").encode()
    ask = page("e.preventDefault()")
    plain = b"<!doctype html><title>Plain</title><body style='margin:0;height:100vh;background:rgb(40,180,60)'>"
    site = FakeWebServer(extra={"/edit": ("text/html", ask), "/again": ("text/html", ask), "/plain": ("text/html", plain),
                                "/hang": ("text/html", page("for (;;);"))})
    browser = os.path.join(base.OUT, "browser")
    TOP = 186 - 84                                              # the window's top: its tab row and toolbar are 84 tall
    cross = lambda i: (360 + 6 + 240 * (i + 1) - 19, TOP + 23)   # tab i's close sign
    WINDOW_CROSS = (1560 - 23, TOP + 20)
    tabs = lambda: len(session_pids(browser))
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "tab-close-asked") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)

            def start(path):
                b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}{path}")
                wait_for(lambda: on_screen(s, BLUE, "ca0") > 20000, 20, f"{path}'s page")
                time.sleep(1.0 * base.TIME_SCALE)
                return b

            def behind(b, path, y):
                """The link's page in a tab behind (Ctrl+click)."""
                asked = site.requests.count(path)
                b.ptr.to(660, 186 + y)
                time.sleep(0.2)
                for down in (1, 0):
                    b.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, BTN_LEFT, down, 2, 0)))
                    time.sleep(0.1)
                wait_for(lambda: site.requests.count(path) > asked and tabs() == 2, 15, f"{path} in a tab behind")
                time.sleep(3.0 * base.TIME_SCALE)

            def asked(b, how):
                wait_for(lambda: "Leave this page?" in [t.strip() for t in b.texts()], 5, f"the question, on {how}")
                time.sleep(2.5)                                 # (past when one that doesn't answer is closed)

            def cancelled(b, how):
                b.press("Cancel")
                wait_for(lambda: "Leave this page?" not in [t.strip() for t in b.texts()], 5, "the question to go")
                time.sleep(1.0 * base.TIME_SCALE)
                check(tabs() == 2 and on_screen(s, BLUE, "ca1") > 20000, f"Cancel keeps both tabs, this one in front ({how}): {tabs()}")

            def other(b):
                b.key(3, ctrl=True)                             # Ctrl+2
                wait_for(lambda: on_screen(s, GREEN, "ca2") > 20000, 10, "the other tab in front")
                time.sleep(0.5 * base.TIME_SCALE)

            b = start("/edit")
            behind(b, "/again", 100)
            b.ptr.click(*cross(1))
            wait_for(lambda: tabs() == 1, 1.5, "a tab nothing was done in to close at once")
            b.type("x")
            behind(b, "/plain", 350)
            other(b)
            b.ptr.click(*cross(0))
            asked(b, "its ✕, from behind")
            cancelled(b, "✕")
            other(b)
            b.ptr.click(*WINDOW_CROSS)
            asked(b, "the window's ✕")
            cancelled(b, "window")
            b.key(17, ctrl=True)                                # Ctrl+W
            asked(b, "Ctrl+W")
            b.press("Leave")
            wait_for(lambda: tabs() == 1 and on_screen(s, GREEN, "ca3") > 20000, 8, "Leave to close the tab, the other in front")
            b.ptr.click(*WINDOW_CROSS)
            wait_for(lambda: tabs() == 0, 5, "a window that doesn't ask to close")

            b = start("/edit")
            b.type("x")
            behind(b, "/plain", 350)
            other(b)
            b.ptr.click(*WINDOW_CROSS)
            asked(b, "the window's ✕")
            b.press("Leave")
            wait_for(lambda: tabs() == 0, 8, "Leave to close the window and all its tabs")

            b = start("/hang")
            b.type("x")
            time.sleep(0.5 * base.TIME_SCALE)
            b.ptr.click(*WINDOW_CROSS)
            wait_for(lambda: on_screen(s, BLUE, "ca4") < 1000, 5, "the page that never answers to be closed")
            wait_for(lambda: tabs() == 0, 6, "its process to end")
            check("didn't say whether it can close" in s.read_log("compositor"), "closed for not answering")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_tabs_at_once(work):
    """Several tabs opened quickly from one page, while the first is still on its way to the
    front: that one comes in front and the rest go behind it. (Each of the rest came up by
    itself five seconds later, a window of its own over the others.)"""
    GREEN, BLUE = (40, 180, 60), (40, 40, 220)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    one = ("<!doctype html><title>Tab One</title><body style='margin:0'>"
           f"<a href=/two target=_blank style='display:block;height:600px;background:{rgb(GREEN)}'>two</a>").encode()
    two = f"<!doctype html><title>Tab Two</title><body style='margin:0;height:100vh;background:{rgb(BLUE)}'>".encode()
    site = FakeWebServer(extra={"/one": ("text/html", one), "/two": ("text/html", two)})
    browser = os.path.join(base.OUT, "browser")
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "tabs-at-once") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            tabs = lambda: len(session_pids(browser))
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/one")
            wait_for(lambda: on_screen(s, GREEN, "ta0") > 20000, 20, "the first page")
            b.ptr.to(660, 186 + 200)
            time.sleep(0.2)
            for _ in range(4):
                for down in (1, 0):
                    b.ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, BTN_LEFT, down, 0, 0)))
                    time.sleep(0.03)
            wait_for(lambda: on_screen(s, BLUE, "ta1") > 20000, 20, "a new tab in front")
            opened = tabs()
            check(opened >= 3, f"several tabs opened: {opened}")
            time.sleep(7.0)                                     # (past the five seconds a window is held)
            log = s.read_log("compositor")
            check("handoff that didn't come" not in log, "no tab was left waiting for its place")
            check(on_screen(s, BLUE, "ta2") > 20000, "the new tab is still in front")
            b.key(2, ctrl=True)                                 # Ctrl+1: the first page
            wait_for(lambda: on_screen(s, GREEN, "ta3") > 20000, 10, "the first tab in front")
            check(on_screen(s, BLUE, "ta4") < 2000, "no other window beside it")
            check(tabs() == opened, f"every tab still there: {tabs()} of {opened}")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_tab_menu(work):
    """The right button on a tab opens its menu: New tab, Reopen closed tab, Close tab and,
    with more than one tab, Close other tabs. Close tab closes the tab it was opened on, in
    front or behind; Close other tabs leaves that one alone, the tab in front closed too
    when it's another's."""
    GREEN, BLUE, RED = (40, 180, 60), (40, 40, 220), (210, 40, 40)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    links = "".join(f"<a href={to} style='display:block;height:300px;background:{rgb(GREEN)}'>{to}</a>" for to in ("/two", "/three"))
    one = f"<!doctype html><title>Tab One</title><body style='margin:0'>{links}".encode()
    two = f"<!doctype html><title>Tab Two</title><body style='margin:0;height:100vh;background:{rgb(BLUE)}'>".encode()
    three = f"<!doctype html><title>Tab Three</title><body style='margin:0;height:100vh;background:{rgb(RED)}'>".encode()
    site = FakeWebServer(extra={"/one": ("text/html", one), "/two": ("text/html", two), "/three": ("text/html", three)})
    browser = os.path.join(base.OUT, "browser")
    TOP = 186 - 84                                              # the window's top: its tab row and toolbar are 84 tall
    tab = lambda i: (360 + 6 + 240 * i + 100, TOP + 23)         # on tab i, left of its close sign
    RIGHT = 273
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "tab-menu") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            tabs = lambda: len(session_pids(browser))
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/one")
            wait_for(lambda: on_screen(s, GREEN, "tm0") > 20000, 20, "the first page")
            ptr = b.ptr

            def press(button, mods=0):
                for down in (1, 0):
                    ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, button, down, mods, 0)))
                    time.sleep(0.1)

            def behind(path, y):
                """The link's page in a tab behind (Ctrl+click)."""
                asked = site.requests.count(path)
                ptr.to(660, 186 + y)
                time.sleep(0.2)
                press(BTN_LEFT, 2)
                wait_for(lambda: site.requests.count(path) > asked, 15, f"{path} to be asked for")
                time.sleep(3.0 * base.TIME_SCALE)
                check(on_screen(s, GREEN, "tmb") > 20000, "the first tab stays in front")

            def menu_on(i):
                ptr.to(*tab(i))
                time.sleep(0.2)
                press(RIGHT)
                wait_for(lambda: "Close tab" in [t.strip() for t in b.texts()], 5, f"tab {i}'s menu: {b.texts()[-8:]}")

            def menu_press(item):
                hits = [(x, y) for x, y, t in b.screen() if t.strip() == item]
                check(hits, f"{item} isn't in the menu: {b.texts()[-8:]}")
                ptr.click(b.ox + hits[-1][0] + 5, b.oy + hits[-1][1] + 6)

            texts = lambda: [t.strip() for t in b.texts()]

            behind("/two", 100)
            behind("/three", 400)
            check(tabs() == 3, f"three tabs, a process each: {tabs()}")

            # A tab behind (the third page's: a tab opened behind comes right after the one in
            # front): its menu, and Close tab closes that one.
            menu_on(1)
            on_screen(s, GREEN, "tm-menu")                      # (a picture of it, kept with the logs)
            check(all(i in texts() for i in ("New tab", "Reopen closed tab", "Close tab", "Close other tabs")), f"the menu's four: {texts()[-8:]}")
            menu_press("Close tab")
            wait_for(lambda: tabs() == 2, 5, "the tab behind to close from its menu")
            check(on_screen(s, GREEN, "tm1") > 20000, "the tab in front stays")

            # Reopen closed tab brings it back, in front.
            menu_on(0)
            menu_press("Reopen closed tab")
            wait_for(lambda: on_screen(s, RED, "tm2") > 20000, 20, "the closed tab back")
            check(tabs() == 3, f"three tabs again: {tabs()}")
            b.key(2, ctrl=True)                                 # Ctrl+1: the first in front again
            wait_for(lambda: on_screen(s, GREEN, "tm3") > 20000, 10, "the first tab in front")

            # The tab in front: Close other tabs leaves only it.
            menu_on(0)
            menu_press("Close other tabs")
            wait_for(lambda: tabs() == 1, 8, "the other tabs to close")
            check(on_screen(s, GREEN, "tm4") > 20000, "the tab in front stays")

            # The only tab: no others to close. Esc puts the menu away.
            menu_on(0)
            check("Close other tabs" not in texts(), f"an only tab's menu has no Close other tabs: {texts()[-8:]}")
            b.key(1)
            wait_for(lambda: "Close tab" not in texts(), 5, "the menu to go")

            # A tab behind: Close other tabs closes the one in front too, and shows it.
            behind("/two", 100)
            check(tabs() == 2, f"two tabs: {tabs()}")
            menu_on(1)
            menu_press("Close other tabs")
            wait_for(lambda: on_screen(s, BLUE, "tm5") > 20000, 10, "the tab the menu was on, in front")
            wait_for(lambda: tabs() == 1, 8, "the tab that was in front to end")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_tab_keys(work):
    """Ctrl+1..9, Ctrl+Tab, Ctrl+Shift+Tab, Ctrl+W and a click on a tab work whatever the
    page shown is doing: here its script never ends. Ctrl+W on the only tab closes the window."""
    GREEN, BLUE, RED = (40, 180, 60), (40, 40, 220), (210, 40, 40)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    links = "".join(f"<a href={to} style='display:block;height:300px;background:{rgb(GREEN)}'>{to}</a>" for to in ("/two", "/stuck"))
    one = f"<!doctype html><title>Tab One</title><body style='margin:0'>{links}".encode()
    two = f"<!doctype html><title>Tab Two</title><body style='margin:0;height:100vh;background:{rgb(BLUE)}'>".encode()
    stuck = (f"<!doctype html><title>Stuck</title><body style='margin:0;height:100vh;background:{rgb(RED)}'>"
             "<script>addEventListener('mousedown', () => { fetch('/is-stuck'); setTimeout(() => { for (;;); }, 1000); })</script>").encode()
    site = FakeWebServer(extra={"/one": ("text/html", one), "/two": ("text/html", two), "/stuck": ("text/html", stuck),
                                "/is-stuck": ("text/plain", b"")})
    browser = os.path.join(base.OUT, "browser")
    TOP = 186 - 84
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "tab-keys") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            tabs = lambda: len(session_pids(browser))
            b = AppDriver(s, "browser", f"http://127.0.0.1:{site.port}/one")
            wait_for(lambda: on_screen(s, GREEN, "tk0") > 20000, 20, "the first page")
            ptr = Pointer()

            def behind(path, y):
                """The link's page in a tab behind (Ctrl+click), right after the first."""
                asked = site.requests.count(path)
                ptr.to(660, 186 + y)
                time.sleep(0.2)
                for down in (1, 0):
                    ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, BTN_LEFT, down, 2, 0)))
                    time.sleep(0.1)
                wait_for(lambda: site.requests.count(path) > asked, 15, f"{path} to be asked for")
                time.sleep(3.0 * base.TIME_SCALE)

            def shows(colour, what):
                wait_for(lambda: on_screen(s, colour, "tk") > 20000, 5, what)
                time.sleep(0.3)

            behind("/two", 100)
            behind("/stuck", 400)                               # one, stuck, two
            check(tabs() == 3, f"three tabs: {tabs()}")
            b.key(3, ctrl=True)
            shows(RED, "Ctrl+2: the page that gets stuck")
            ptr.click(960, 500)
            wait_for(lambda: "/is-stuck" in site.requests, 10, "the page to say it's getting stuck")
            time.sleep(2.0 * base.TIME_SCALE)
            back = lambda: (b.key(3, ctrl=True), shows(RED, "Ctrl+2: the stuck page again"))
            for code, shift, colour, what in ((15, False, BLUE, "Ctrl+Tab"), (15, True, GREEN, "Ctrl+Shift+Tab"), (2, False, GREEN, "Ctrl+1"), (10, False, BLUE, "Ctrl+9")):
                b.key(code, ctrl=True, shift=shift)
                shows(colour, f"{what} away from the stuck page")
                back()
            ptr.click(360 + 6 + 100, TOP + 23)
            shows(GREEN, "a click on the first tab, away from the stuck page")
            back()
            b.key(17, ctrl=True)
            shows(BLUE, "Ctrl+W to close the stuck tab and show the next")
            wait_for(lambda: tabs() == 2, 8, "the stuck page's process to end")
            b.key(17, ctrl=True)
            shows(GREEN, "Ctrl+W to close a page that isn't stuck")
            wait_for(lambda: tabs() == 1, 5, "its process to end")
            b.key(17, ctrl=True)
            wait_for(lambda: tabs() == 0 and on_screen(s, GREEN, "tk9") < 1000, 5, "Ctrl+W on the only tab to close the window")
            ptr.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_tab_crash(work):
    """A tab whose process ends by itself (a crash) takes no other tab with it: the one in
    front gives its place to the next, minimized if it was; one behind just goes. It comes
    back with Ctrl+Shift+T."""
    GREEN, BLUE = (40, 180, 60), (40, 40, 220)
    rgb = lambda c: "rgb(%d,%d,%d)" % c
    one = f"<!doctype html><title>Tab One</title><body style='margin:0'><a href=/two style='display:block;height:900px;background:{rgb(GREEN)}'>two</a>".encode()
    two = f"<!doctype html><title>Tab Two</title><body style='margin:0;height:100vh;background:{rgb(BLUE)}'>".encode()
    site = FakeWebServer(extra={"/one": ("text/html", one), "/two": ("text/html", two)})
    browser = os.path.join(base.OUT, "browser")
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "tab-crash") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")], FBX_UI_DUMP="1")
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            shell = s.procs[-1]
            pids = lambda: set(session_pids(browser))

            def button():
                """The middle of the Browser's button on the taskbar."""
                before = s.read_log("xshell").count("[ui-dump] end")
                os.kill(shell.pid, signal.SIGUSR1)
                wait_for(lambda: s.read_log("xshell").count("[ui-dump] end") > before, 5, "the shell's screen")
                block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
                at = [(int(x) + int(w) // 2, int(y) + int(h) // 2) for x, y, w, h in
                      re.findall(r"\[ui-dump\] control (\d+),(\d+),(\d+)x(\d+) in Button\|[^\n]*Web Browser", block) if int(y) > 1000]
                return at and at[0]

            b = AppDriver(s, "browser", f"http://127.0.0.1:{site.port}/one")
            wait_for(lambda: on_screen(s, GREEN, "tx0") > 20000, 20, "the first page")
            first = pids()
            check(len(first) == 1, f"one tab, one process: {first}")
            ptr = Pointer()

            def second():
                """Its link's page in a second tab, behind (Ctrl+click): its process."""
                before = pids()
                ptr.to(660, 286)
                time.sleep(0.2)
                for down in (1, 0):
                    ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, INPUT_MOUSE_BUTTON, BTN_LEFT, down, 2, 0)))
                    time.sleep(0.1)
                wait_for(lambda: len(pids()) == len(before) + 1, 15, "the second tab's process")
                time.sleep(3.0 * base.TIME_SCALE)
                check(on_screen(s, GREEN, "txb") > 20000, "the first tab stays in front")
                return pids() - before

            def crash(which):
                for pid in which:
                    os.kill(int(pid), signal.SIGKILL)

            crash(second())                                     # the one behind
            wait_for(lambda: pids() == first, 5, "the tab behind to end")
            time.sleep(1.0 * base.TIME_SCALE)
            check(on_screen(s, GREEN, "tx1") > 20000, "the tab in front stays")

            behind = second()
            crash(first)                                        # the one in front
            wait_for(lambda: on_screen(s, BLUE, "tx2") > 20000, 5, "the tab behind in the crashed one's place")
            check(pids() == behind, "its process, the only one")
            b.key(20, ctrl=True, shift=True)                    # Ctrl+Shift+T (it has the keys): the crashed one back
            wait_for(lambda: on_screen(s, GREEN, "tx3") > 20000, 20, "the crashed tab back")
            front = pids() - behind
            check(len(front) == 1, f"a process of its own: {front}")

            ptr.click(1560 - 23 - 2 * 46, 102 + 20)             # minimized
            wait_for(lambda: on_screen(s, GREEN, "tx4") < 1000, 5, "the window minimized")
            crash(front)
            wait_for(lambda: pids() == behind, 5, "the minimized window's tab to end")
            time.sleep(1.5 * base.TIME_SCALE)
            check(on_screen(s, BLUE, "tx5") < 1000, "a minimized window stays so")
            ptr.click(*wait_for(button, 5, "its button on the taskbar"))
            wait_for(lambda: on_screen(s, BLUE, "tx6") > 20000, 5, "the window back, its other tab in it")
            ptr.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_unseen(work):
    """A page nobody can see isn't drawn, and it's told so: its window minimized, all behind
    another, the screen locked. Seen again, it's drawn as it is by then; its sound goes on
    all the while."""
    clip = os.path.join(work, "tone.mp4")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=64x48:r=5:d=90", "-f", "lavfi", "-i", "sine=frequency=440:duration=90",
                    "-c:v", "mpeg4", "-c:a", "aac", "-movflags", "+faststart", clip], check=True, timeout=60)
    GREEN = (40, 180, 60)
    page = ("""<!doctype html><title>Unseen</title><body style="margin:0;background:rgb(40,180,60)">
            <div id=n style="width:200px;height:40px;background:white"></div>
            <video id=a src=/tone.mp4 width=64 height=48></video>
            <script>let i = 0, t = 0;
            setInterval(() => { n.style.width = 100 + ++i % 100 + 'px'; }, 40);
            document.addEventListener('visibilitychange', () => console.log('now ' + document.visibilityState + ';'));
            document.onclick = () => a.play().then(() => console.log('playing;'));
            setInterval(() => { if (a.currentTime > t + 1) { t = a.currentTime; console.log('heard;'); } }, 500);</script>""")
    site = FakeWebServer(extra={"/unseen": ("text/html", page.encode()), "/tone.mp4": ("video/mp4", open(clip, "rb").read())})
    browser = os.path.join(base.OUT, "browser")
    os.environ["FBX_TEST_WEB_LOCAL"] = "1"
    try:
        with Session(work, "web-unseen") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")], FBX_UI_DUMP="1")
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            shell = s.procs[-1]
            s.start("browser", [browser, f"http://127.0.0.1:{site.port}/unseen"], XWEB_DEBUG_PERF="1")
            log = lambda: s.read_log("browser")
            wait_for(lambda: on_screen(s, GREEN, "un0") > 20000, 20, "the page")

            def paints(secs=6):
                """How often the page is painted in the 5 seconds after these."""
                time.sleep(secs)                                # (the count that's begun, and what's still to settle)
                at = len(log())
                time.sleep(secs)
                return sum(int(n) for n in re.findall(r"\[perf\] 5s: (\d+) paints", log()[at:]))

            def told(what, how):
                n = log().count(f"now {what};")
                how()
                wait_for(lambda: log().count(f"now {what};") > n, 8, f"the page to be told it's {what}")

            def button():
                """The middle of the Browser's button on the taskbar."""
                before = s.read_log("xshell").count("[ui-dump] end")
                os.kill(shell.pid, signal.SIGUSR1)
                wait_for(lambda: s.read_log("xshell").count("[ui-dump] end") > before, 5, "the shell's screen")
                block = s.read_log("xshell").rsplit("[ui-dump] begin", 1)[1].split("[ui-dump] end")[0]
                at = [(int(x) + int(w) // 2, int(y) + int(h) // 2) for x, y, w, h in
                      re.findall(r"\[ui-dump\] control (\d+),(\d+),(\d+)x(\d+) in Button\|[^\n]*Web Browser", block) if int(y) > 1000]
                return at and at[0]

            ptr = Pointer()
            ptr.click(900, 600)                                 # its sound
            wait_for(lambda: "playing;" in log(), 10, "the page's sound")
            shown = paints()
            check(shown > 10, f"the page in sight is painted: {shown} times in 5 s")

            told("hidden", lambda: ptr.click(1560 - 23 - 2 * 46, 102 + 20))      # minimized
            check(on_screen(s, GREEN, "un1") < 1000, "the window is minimized")
            heard = log().count("heard;")
            unseen = paints()
            check(unseen <= 1, f"a minimized page is painted {unseen} times in 5 s")
            check(log().count("heard;") > heard + 3, "a minimized page's sound goes on")
            at = wait_for(button, 5, "its button on the taskbar")
            told("visible", lambda: ptr.click(*at))
            wait_for(lambda: on_screen(s, GREEN, "un2") > 20000, 5, "the window back")
            again = paints()
            check(again > 10, f"back, it's painted again: {again} times in 5 s")

            app = MouseDriver(s, "calculator")
            told("hidden", lambda: app.ptr.click(app.ox + 1200 - 69, app.oy - 14))   # that one maximized, over it
            unseen = paints()
            check(unseen <= 1, f"a page behind another window is painted {unseen} times in 5 s")
            told("visible", lambda: app.p.kill())
            wait_for(lambda: on_screen(s, GREEN, "un3") > 20000, 5, "the page, what was over it gone")
            again = paints()
            check(again > 10, f"uncovered, it's painted again: {again} times in 5 s")

            def lock():
                for down in (1, 0):
                    ptr.s.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 38, down, 8 if down else 0, 0)))
            told("hidden", lock)
            unseen = paints()
            check(unseen <= 1, f"with the screen locked the page is painted {unseen} times in 5 s")
            ptr.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_private_log(work):
    """What a page says in its console, and its address, don't get into the desktop's log
    unless it's asked for: people's searches were in it (2026-12-28)."""
    page = b"""<!doctype html><title>P</title><body style="margin:0;background:rgb(40,180,90)"><script>
        console.log('sekrit one'); console.error('sekrit two');
        fetch('http://localhost:1/sekrit').catch(() => 0);
        setTimeout(() => { document.body.style.background = 'rgb(200,40,40)'; throw new Error('sekrit three'); }, 500);
        </script>"""
    site = FakeWebServer(extra={"/private": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        for asked in ("1", ""):
            os.environ["XWEB_PAGE_LOG"] = asked      # (the desktop's too: it says what it refuses)
            with Session(work, "web-private-log" + asked) as s:
                s.start("browser", [os.path.join(base.OUT, "browser"), f"http://127.0.0.1:{site.port}/private?q=sekrit"])
                wait_for(lambda: on_screen(s, (200, 40, 40), "pl") > 20000, 20, "the page, its script run")
                time.sleep(1.0 * base.TIME_SCALE)
                log = s.read_log("browser") + s.read_log("compositor")
                if asked:
                    check(all(f"sekrit {n}" in log for n in ("one", "two", "three")), "asked for, the page's messages are written")
                else:
                    found = [l for l in log.splitlines() if "sekrit" in l or "/private" in l]
                    check(not found, "a page's words or address are in the log: " + "; ".join(found[:3]))
    finally:
        os.environ.pop("XWEB_PAGE_LOG", None)
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_homepage(work):
    """The Home button opens the New tab page, or the page picked in Settings ("This page");
    the Browser starts with a New tab, or with the home page if that's picked. Both
    are kept for the next start."""
    RED, GREEN = (200, 40, 40), (40, 180, 90)
    page = lambda c: f"<!doctype html><title>P</title><body style='margin:0;background:rgb({c})'>".encode()
    site = FakeWebServer(extra={"/red": ("text/html", page("200,40,40")), "/green": ("text/html", page("40,180,90"))})
    # What an older Browser kept for "Tabs from last time", which is no choice now: a New tab.
    kept = os.path.join(work, "homepage", "home", ".config", "freebsd-x", "app-settings")
    os.makedirs(kept, exist_ok=True)
    with open(os.path.join(kept, "com.freebsdx.browser"), "w") as old:
        old.write("start-with=tabs\n")
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "homepage") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            u = lambda p: f"http://127.0.0.1:{site.port}{p}"
            exe = os.path.join(base.OUT, "browser")
            shows = lambda c, what: wait_for(lambda: on_screen(s, c, "hp") > 20000, 20, what)

            def goes(b, path):
                b.key(32, alt=True)                             # Alt+D: the address field
                b.type(u(path))
                b.enter()

            def settings(b):
                b.press("⋮")
                b.press("Favourites")
                menu_gone(b)
                b.press("Settings")
                wait_for(lambda: "When the Browser starts" in [t.strip() for t in b.texts()], 5, "the settings")

            def ends(b):
                time.sleep(1.0 * base.TIME_SCALE)               # (a setting is kept within half a second)
                kill_session(exe)
                wait_for(lambda: not session_pids(exe), 15, "the Browser's processes to end")
                b.c.close()

            b = MouseDriver(s, "browser", u("/red"))
            shows(RED, "the first page")
            b.key(102, alt=True)                                # Alt+Home, nothing picked
            wait_for(lambda: "New tab" in [t.strip() for t in b.texts()], 15, "the New tab page")
            goes(b, "/green")
            shows(GREEN, "the page to pick")
            settings(b)
            b.press("This page")
            b.key(1)
            goes(b, "/red")
            shows(RED, "another page")
            b.key(102, alt=True)
            shows(GREEN, "the home page picked")

            # The next start: a New tab, until the home page is picked for that.
            goes(b, "/red")
            shows(RED, "another page again")
            ends(b)
            b = MouseDriver(s, "browser")
            wait_for(lambda: "New tab" in [t.strip() for t in b.texts()], 15, "a New tab at the start")
            check(on_screen(s, RED, "hp-new") < 100, "not the page from last time")
            with open(os.path.join(kept, "com.freebsdx.browser")) as old:
                check("start-with=tabs" in old.read(), "the older Browser's choice wasn't there to be read")
            settings(b)
            b.press("The home page")
            b.key(1)
            ends(b)
            b = MouseDriver(s, "browser")
            shows(GREEN, "the home page at the start")
            time.sleep(2.0 * base.TIME_SCALE)
            check(len(session_pids(exe)) == 1, "only the home page's tab")
            ends(b)
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_viewsource(work):
    """Ctrl+U opens what the page's server sent, as text in a new tab at "view-source:" and
    its address: nothing in it is run or fetched, and Ctrl+W goes back to the page."""
    GREEN = (40, 180, 90)
    site = FakeWebServer(extra={"/page": ("text/html", b"<!doctype html><title>P</title><body style='margin:0;background:rgb(40,180,90)'>"
                                                       b"<script src='/script.js'></script>"),
                                "/script.js": ("text/javascript", b"var ran = 1;")})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "viewsource") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            url = f"http://127.0.0.1:{site.port}/page"
            asked = lambda path: sum(1 for r in site.requests if path in str(r))
            b = AppDriver(s, "browser", url)
            wait_for(lambda: on_screen(s, GREEN, "vs0") > 20000, 20, "the page")
            wait_for(lambda: asked("/script.js") == 1, 10, "the page's script fetched")
            b.key(22, ctrl=True)
            wait_for(lambda: len(session_pids(os.path.join(base.OUT, "browser"))) >= 2, 20, "a tab for the source")
            wait_for(lambda: on_screen(s, GREEN, "vs1") < 100, 20, "the source in front, not the page")
            wait_for(lambda: on_screen(s, (255, 255, 255), "vs2") > 100000, 20, "the source's white page")
            time.sleep(1.5 * base.TIME_SCALE)
            check(on_screen(s, GREEN, "vs3") < 100, "the source was shown as a page")
            check(asked("/script.js") == 1, "the source's script was fetched")
            b.key(17, ctrl=True)
            wait_for(lambda: on_screen(s, GREEN, "vs4") > 20000, 20, "the page again")
            kill_session(os.path.join(base.OUT, "browser"))
            b.c.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_form_kept(work):
    """What's typed into a page's form is there again when the page is come back to: in a tab
    closed and opened again (Ctrl+Shift+T), and with Back after the form was sent. A password
    isn't kept, neither in the tab's state on the disk nor in the field afterwards."""
    RED, BLUE = (200, 40, 40), (40, 70, 200)
    plain = b"<!doctype html><title>Apple page</title><body style='margin:0;background:rgb(200,40,40)'>"
    form = (b"<!doctype html><title>Form page</title><body style='margin:0;background:rgb(40,70,200)'>"
            b"<form action=/sent><input name=q autofocus><input name=pw type=password><input type=submit value=Go></form>")
    site = FakeWebServer(extra={"/apple": ("text/html", plain), "/form": ("text/html", form)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-form-kept") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            u = lambda p: f"http://127.0.0.1:{site.port}{p}"
            kept = data_of(s.home, "com.freebsdx.browser", "browser", "session")
            session = lambda: open(kept, "rb").read() if os.path.exists(kept) else b""
            sent = lambda: [r for r in site.requests if r.startswith("/sent")]
            b = AppDriver(s, "browser", u("/apple"))
            wait_for(lambda: on_screen(s, RED, "wf0") > 20000, 20, "the first page")
            b.key(20, ctrl=True)                                # a second tab, gone to the form
            time.sleep(2.0 * base.TIME_SCALE)
            b.type(u("/form"))
            b.enter()
            wait_for(lambda: on_screen(s, BLUE, "wf1") > 20000, 20, "the form's page")
            time.sleep(1.0 * base.TIME_SCALE)
            b.type("half a thought")                            # (the field asks for the keyboard itself)
            b.key(15)                                           # Tab: the password
            b.type("opensesame")
            wait_for(lambda: b"#form " in session(), 10, f"what was typed in the tab's state: {session()[-200:]!r}")
            check(b"half a thought".hex().encode() in session(), "the words typed aren't in the tab's state")
            check(b"opensesame" not in session() and b"opensesame".hex().encode() not in session(), "the password is in the tab's state")

            b.key(17, ctrl=True)                                # Ctrl+W, and back with Ctrl+Shift+T
            wait_for(lambda: on_screen(s, RED, "wf2") > 20000, 10, "the first tab back")
            b.key(20, ctrl=True, shift=True)
            wait_for(lambda: on_screen(s, BLUE, "wf3") > 20000, 20, "the closed tab back")
            time.sleep(2.5 * base.TIME_SCALE)                   # (and the second putting back)
            b.enter()                                           # the form sent as it is now
            wait_for(lambda: len(sent()) == 1, 15, f"the form to be sent: {site.requests[-4:]}")
            check(sent()[0] in ("/sent?q=half+a+thought&pw=", "/sent?q=half%20a%20thought&pw="), f"opened again, the form went as {sent()[0]!r}")

            time.sleep(1.5 * base.TIME_SCALE)
            b.key(105, alt=True)                                # Alt+Left: back to the form
            wait_for(lambda: on_screen(s, BLUE, "wf4") > 20000, 20, "the form's page again")
            time.sleep(2.5 * base.TIME_SCALE)
            b.enter()
            wait_for(lambda: len(sent()) == 2, 15, f"the form to be sent again: {site.requests[-4:]}")
            check(sent()[1] == sent()[0], f"come back to, the form went as {sent()[1]!r}")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_leave_asked(work):
    """A page that asks not to be left without a word (beforeunload) has the Browser ask, with its
    own words, once something was typed in the page: Cancel stays, Leave goes. Before anything
    was done in the page it's left without a question."""
    RED, BLUE = (200, 40, 40), (40, 70, 200)
    plain = b"<!doctype html><title>Apple page</title><body style='margin:0;background:rgb(200,40,40)'>"
    edit = (b"<!doctype html><title>Edit page</title><body style='margin:0;background:rgb(40,70,200)'><input name=q autofocus>"
            b"<script>addEventListener('beforeunload', function (e) { e.preventDefault(); e.returnValue = ''; });</script>")
    site = FakeWebServer(extra={"/apple": ("text/html", plain), "/edit": ("text/html", edit)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-leave-asked") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            u = lambda p: f"http://127.0.0.1:{site.port}{p}"
            apples = lambda: site.requests.count("/apple")
            b = MouseDriver(s, "browser", u("/edit"))
            asked = lambda: "Leave this page?" in [t.strip() for t in b.texts()]

            def go(to):
                b.key(32, alt=True)                             # Alt+D: the address field
                b.type(u(to))
                b.enter()

            wait_for(lambda: on_screen(s, BLUE, "wl0") > 20000, 20, "the page that asks")
            time.sleep(1.0 * base.TIME_SCALE)
            # Nothing done in the page yet: no question. (By the mouse to the address field: a key
            # pressed while the page has the keyboard, Alt+D's too, is something done in it.)
            b.press(u("/edit"))
            b.key(30, "a", ctrl=True)
            b.type(u("/apple"))
            b.enter()
            wait_for(lambda: on_screen(s, RED, "wl1") > 20000, 20, "left without a question")
            check(not asked(), "asked though nothing was done in the page")

            b.key(105, alt=True)                                # back to it, and something typed there
            wait_for(lambda: on_screen(s, BLUE, "wl2") > 20000, 20, "the page that asks, again")
            time.sleep(1.5 * base.TIME_SCALE)
            b.type("x")
            time.sleep(0.5 * base.TIME_SCALE)
            before = apples()
            go("/apple")
            wait_for(asked, 10, f"to be asked before leaving: {b.texts()[-8:]}")
            check("What you entered on it may not be saved." in [t.strip() for t in b.texts()], "the question's own words")
            time.sleep(1.0 * base.TIME_SCALE)
            check(apples() == before, "left before the answer")   # (the page is dimmed under the question: not by its colour)
            b.press("Cancel")
            wait_for(lambda: not asked(), 5, "the question to go")
            time.sleep(1.0 * base.TIME_SCALE)
            check(apples() == before and on_screen(s, BLUE, "wl4") > 20000, "left though the answer was Cancel")
            check(u("/edit") in [t.strip() for t in b.texts()], f"the address isn't the page's again: {b.texts()[:12]}")

            b.key(106, alt=True)                                # Forward: asked too, and Leave goes
            wait_for(asked, 10, "to be asked before going forward")
            b.press("Leave")
            wait_for(lambda: on_screen(s, RED, "wl5") > 20000, 20, "left with Leave")
            check(not asked(), "the question stayed up")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_tab_session(work):
    """The Browser's tabs kept for later, as in Edge: a tab closed with Ctrl+W comes back
    with Ctrl+Shift+T, its history too. Closed by the user, the Browser starts with a New tab
    the next time; ended suddenly, it asks whether to open the tabs it had, in their order,
    and still asks after going to another page. Alt+D goes to the address field; Esc there puts the page's address back."""
    RED, BLUE, GREEN = (200, 40, 40), (40, 70, 200), (40, 170, 70)
    page = lambda title, c: (f"<!doctype html><title>{title}</title><body style='margin:0;background:rgb({c})'>"
                             "<div style='height:2000px'></div>").encode()
    site = FakeWebServer(extra={"/apple": ("text/html", page("Apple page", "200,40,40")),
                                "/banana": ("text/html", page("Banana page", "40,70,200")),
                                "/cherry": ("text/html", page("Cherry page", "40,170,70"))})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "tab-session") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            u = lambda p: f"http://127.0.0.1:{site.port}{p}"
            session = lambda: (open(data_of(s.home, "com.freebsdx.browser", "browser", "session"), "rb").read()
                               if os.path.exists(data_of(s.home, "com.freebsdx.browser", "browser", "session")) else b"")
            # Started on its own with no session yet: a New tab (not an empty window).
            b = AppDriver(s, "browser")
            wait_for(lambda: "New tab" in [t.strip() for t in b.texts()], 15, f"a New tab: {b.texts()[:12]}")
            wait_for(session, 10, "the New tab in the session")   # (kept a moment after it's shown)
            check(kill_session(os.path.join(base.OUT, "browser")) >= 1, "the Browser's process")
            wait_for(lambda: not session_pids(os.path.join(base.OUT, "browser")), 15, "the Browser's process to end")
            b.c.close()
            os.remove(data_of(s.home, "com.freebsdx.browser", "browser", "session"))   # (that New tab not part of what follows)

            b = AppDriver(s, "browser", u("/apple"))
            shown = lambda: [t.strip() for t in b.texts()]
            wait_for(lambda: on_screen(s, RED, "ts0") > 20000, 20, "the first page")

            b.key(32, alt=True)                                 # Alt+D: the address field
            b.type(u("/cherry").split("://")[1])
            wait_for(lambda: u("/cherry").split("://")[1] in shown(), 5, f"typed into the address field: {shown()[:12]}")
            b.key(1)                                            # Esc: the page's address back
            wait_for(lambda: u("/apple") in shown(), 5, f"Esc to put the address back: {shown()[:12]}")

            b.key(20, ctrl=True)                                # a second tab, gone to a page
            time.sleep(2.0 * base.TIME_SCALE)
            b.type(u("/banana"))
            b.enter()
            wait_for(lambda: on_screen(s, BLUE, "ts1") > 20000, 20, "the second tab's page")
            wait_for(lambda: b"/apple" in session() and b"/banana" in session(), 5, f"both in the session: {session()[:200]!r}")
            check(session().index(b"/apple") < session().index(b"/banana"), "the session's order")

            b.key(17, ctrl=True)                                # Ctrl+W (in the second tab's process)
            wait_for(lambda: on_screen(s, RED, "ts2") > 20000, 10, "the first tab back")
            wait_for(lambda: b"/banana" not in session(), 5, f"the closed one out of the session: {session()[:200]!r}")
            b.key(20, ctrl=True, shift=True)                    # Ctrl+Shift+T: back, its history too
            wait_for(lambda: on_screen(s, BLUE, "ts3") > 20000, 20, "the closed tab back")
            wait_for(lambda: b"/banana" in session(), 5, "it in the session again")

            exe = os.path.join(base.OUT, "browser")
            asks = lambda: any(t.startswith("The Browser ended suddenly") for t in shown())

            def ended_suddenly(n):
                """All its processes at once, as in a crash; and it's started again."""
                check(kill_session(exe, signal.SIGKILL) >= n, f"the {n} tabs' processes")
                wait_for(lambda: not session_pids(exe), 15, "the tabs' processes to end")
                b.c.close()

            # Ended suddenly: a New tab, with the question; both come back, in their order.
            ended_suddenly(2)
            b = MouseDriver(s, "browser")
            wait_for(lambda: asks() and "New tab" in shown(), 20, f"the question over a New tab: {shown()[:20]}")
            check("The Browser ended suddenly. Open the 2 tabs you had open?" in shown(), f"how many: {shown()[:20]}")
            time.sleep(1.0 * base.TIME_SCALE)
            on_screen(s, RED, "ts-asks")                        # (a picture, to look at)
            check(len(session_pids(exe)) == 1, "nothing opened before the answer")
            # (Not answered, and ended suddenly again: they're still there to ask about.)
            ended_suddenly(1)
            b = MouseDriver(s, "browser")
            wait_for(asks, 20, f"the question again: {shown()[:20]}")
            b.press("Restore")
            wait_for(lambda: on_screen(s, RED, "ts4") > 20000, 20, "the first tab back, in front")
            wait_for(lambda: len(session_pids(exe)) == 2, 20, "the second tab's process, and no New tab left")
            check(not asks(), "the question went")
            time.sleep(2.0 * base.TIME_SCALE)
            b.key(3, ctrl=True)                                 # Ctrl+2: the second, as it was
            wait_for(lambda: on_screen(s, BLUE, "ts5") > 20000, 15, "the second tab back, second")

            # Started with an address: it opens, with the question; "No, thanks" ends that.
            ended_suddenly(2)
            b = MouseDriver(s, "browser", u("/cherry"))
            wait_for(lambda: on_screen(s, GREEN, "ts6") > 20000, 20, "the address it was started with")
            wait_for(asks, 10, f"the question there too: {shown()[:20]}")
            b.press("No, thanks")
            wait_for(lambda: not asks(), 5, "the question to go")
            wait_for(lambda: b"/apple" not in session() and b"/cherry" in session(), 5, f"only the page open kept: {session()[:200]!r}")
            check(len(session_pids(exe)) == 1, "no tab opened")

            # Closed by the user (its close button): nothing to come back to, or to ask about.
            w, _ = b.size()
            b.ptr.click(b.ox + w - 23, b.oy + 20)
            wait_for(lambda: not session_pids(exe), 15, "the Browser to close")
            b.c.close()
            check(b"/cherry" not in session(), f"nothing kept: {session()[:200]!r}")
            b = MouseDriver(s, "browser")
            wait_for(lambda: "New tab" in shown(), 20, f"a New tab: {shown()[:12]}")
            time.sleep(1.5 * base.TIME_SCALE)
            check(not asks(), "no question after closing it")
            b.key(20, ctrl=True, shift=True)                    # Ctrl+Shift+T: the closed window's page, though
            wait_for(lambda: on_screen(s, GREEN, "ts7") > 20000, 20, "the page closed with the window")
            wait_for(lambda: b"/cherry" in session(), 5, "it's in the session")

            # Another program asks for the session: refused.
            r = call("com.freebsdx.Fetch", 0x13, b"\0" * 256)
            check(r is None or struct.unpack("<i", r[44:48])[0] != 0, "another program got the session")

            # The desktop ended as asked, with the Browser open: no sudden end either.
            s.procs[0].send_signal(signal.SIGTERM)
            s.procs[0].wait(20)
            check(b"/cherry" not in session(), f"nothing kept when the desktop ends: {session()[:200]!r}")
            b.c.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_select(work):
    """Selecting text in the Browser, as in Edge: a drag selects (lit in blue), Ctrl+C
    copies it; a double-click the word, a triple-click the paragraph; a drag over two
    paragraphs has a blank line between them; Ctrl+A selects the page; a click elsewhere
    clears it. The pointer is an I-beam over text."""
    PINK, SELECTED = (230, 60, 160), (173, 214, 255)
    page = ("<!doctype html><title>Select</title><body style='margin:0;background:#fff;"
            "font:32px \"DejaVu Sans Mono\",monospace;color:#000'>"
            f"<div style='height:20px;background:rgb{PINK}'></div>"
            "<p style='margin:20px 40px'>alpha bravo charlie</p>"
            "<p style='margin:20px 40px'>delta echo <a href='/x' style='color:#000'>foxtrot</a> golf</p>"
            # (What's pasted here is sent back: the test can't read the clipboard, not being in front.)
            "<textarea id=t style='margin:20px 40px;width:600px;height:80px;font:16px monospace;background:rgb(200,240,200)'></textarea>"
            "<input id=f value='one two three' style='margin:0 40px;width:600px;height:40px;padding:0;border:0;"
            "font:32px \"DejaVu Sans Mono\",monospace;background:rgb(240,220,160)'>"
            "<script>document.getElementById('t').addEventListener('input', e => "
            "fetch('/got?v=' + encodeURIComponent(e.target.value)));"
            "document.getElementById('f').addEventListener('input', e => "
            "fetch('/field?v=' + encodeURIComponent(e.target.value)));</script>").encode()
    site = FakeWebServer(extra={"/select": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "select") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/select")
            wait_for(lambda: on_screen(s, PINK, "sel0") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            # The page's top left: the pink bar's.
            parts = open(os.path.join(s.logs, "sel0.ppm"), "rb").read().split(b"\n", 3)
            w = int(parts[1].split()[0])
            pink = [(i // 3 % w, i // 3 // w) for i in range(0, len(parts[3]) - 2, 3)
                    if all(abs(parts[3][i + k] - PINK[k]) < 10 for k in range(3))]
            left, top = min(x for x, _ in pink), min(y for _, y in pink)
            ch = 32 * 0.602                                      # (DejaVu Sans Mono's advance)
            line1, line2 = top + 40 + 18, top + 40 + 37 + 20 + 18
            at = lambda col: int(left + 40 + col * ch)
            ptr = b.ptr

            GREEN = (200, 240, 200)
            box = centre_of(s, GREEN, "sel-box")

            def clipboard():
                """What's on it: pasted into the page's box (its old text replaced first)."""
                before = len(site.requests)
                ptr.click(*box)
                b.key(30, ctrl=True)
                b.key(14)                                       # (emptied: a paste of the same text is an input too)
                time.sleep(0.3)
                before = len(site.requests)
                b.key(47, ctrl=True)
                end = time.time() + 5
                while time.time() < end:
                    got = [r for r in site.requests[before:] if r.startswith("/got?v=")]
                    if got:
                        time.sleep(0.3)   # (the last of them)
                        got = [r for r in site.requests[before:] if r.startswith("/got?v=")]
                        return urllib.parse.unquote(got[-1][len("/got?v="):])
                    time.sleep(0.1)
                return None

            def clicks(x, y, n):
                ptr.to(x, y)
                time.sleep(0.2)
                for _ in range(n):
                    ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
                    ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
                time.sleep(0.5 * base.TIME_SCALE)

            ptr.drag(at(6) + 2, line1, int(ch * 5), 0)          # "bravo", dragged over
            wait_for(lambda: on_screen(s, SELECTED, "sel1") > 200, 5, "the selection lit")
            b.key(46, ctrl=True)
            got = clipboard()
            check(got == "bravo", f"Ctrl+C to copy it: {got!r}")

            clicks(at(14), line1, 2)                            # a double-click: the word
            b.key(46, ctrl=True)
            got = clipboard()
            check(got == "charlie", f"the word double-clicked: {got!r}")

            clicks(at(2), line2, 3)                             # a triple-click: the paragraph, the link's text too
            b.key(46, ctrl=True)
            got = clipboard()
            check(got == "delta echo foxtrot golf", f"the paragraph: {got!r}")

            ptr.drag(at(0) + 1, line1, int(ch * 5), line2 - line1)   # over two paragraphs
            wait_for(lambda: on_screen(s, SELECTED, "sel-two") > 200, 5, "the two lines lit")
            b.key(46, ctrl=True)
            got = clipboard()
            check(got == "alpha bravo charlie\n\ndelta", f"a blank line between them: {got!r}")

            clicks(at(40), line2 + 200, 1)                      # (the keys the page's, not the box's)
            b.key(30, ctrl=True)                                # Ctrl+A: all of it
            b.key(46, ctrl=True)
            got = clipboard()
            check(got == "alpha bravo charlie\n\ndelta echo foxtrot golf", f"the page (not the box's text): {got!r}")

            ptr.drag(at(6) + 2, line1, int(ch * 5), 0)          # selected, then a click elsewhere: none
            wait_for(lambda: on_screen(s, SELECTED, "sel2") > 200, 5, "the selection lit again")
            clicks(at(40), line2 + 200, 1)
            wait_for(lambda: on_screen(s, SELECTED, "sel3") < 50, 5, "the selection gone")
            b.key(46, ctrl=True)
            got = clipboard()
            check(got == "alpha bravo charlie\n\ndelta echo foxtrot golf", f"Ctrl+C with nothing selected changed it: {got!r}")

            shape = lambda: (lambda r: struct.unpack("<I", r[44:48])[0] if r else None)(call("com.freebsdx.Headless", 0x05))
            # In a field, part of its text: a double-click selects a word, Shift+Left the
            # letters before the caret, a drag what it's over; Ctrl+X takes it out.
            SAND = (240, 220, 160)
            fx, fy = centre_of(s, SAND, "sel-field")
            fleft = fx - 300                                    # (600 wide, no padding or border)
            fat = lambda col: int(fleft + col * ch)
            clicks(fat(5), fy, 2)                               # "two"
            b.key(46, ctrl=True)
            got = clipboard()
            check(got == "two", f"the field's word double-clicked: {got!r}")
            clicks(fat(13) + 4, fy, 1)                          # the end, then Shift+Left five times: "three"
            for _ in range(5):
                b.key(105, shift=True)
            b.key(46, ctrl=True)
            got = clipboard()
            check(got == "three", f"Shift+Left in the field: {got!r}")
            ptr.drag(fat(0) + 1, fy, int(ch * 3), 0)            # "one", dragged over, cut
            wait_for(lambda: on_screen(s, SELECTED, "sel-fdrag") > 200, 5, "the field's selection lit")
            before = len(site.requests)
            b.key(45, ctrl=True)
            wait_for(lambda: "/field?v=%20two%20three" in site.requests[before:], 5,
                     f"Ctrl+X to take it out of the field: {site.requests[before:]}")
            got = clipboard()
            check(got == "one", f"what Ctrl+X cut: {got!r}")

            # The I-beam over text, the arrow off it. (Moved within the window: an app that
            # set a shape doesn't set it again when the pointer comes back from outside.)
            off, on = (at(40), line2 + 200), (at(3), line1)
            ptr.to(*off)
            ptr._inject(INPUT_MOUSE_MOVE, 1, 0)
            wait_for(lambda: shape() == 1, 5, f"the arrow off text: {shape()}")
            ptr._inject(INPUT_MOUSE_MOVE, on[0] - off[0] - 1, on[1] - off[1])
            wait_for(lambda: shape() == 9, 5, f"the I-beam over text: {shape()}")
            ptr._inject(INPUT_MOUSE_MOVE, off[0] - on[0], off[1] - on[1])
            wait_for(lambda: shape() == 1, 5, f"the arrow off it again: {shape()}")
            b.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_scroll(work):
    """A box on a page with more in it than it shows (overflow: auto) scrolls by itself: the wheel over it
    turns it, and at its end the page; what's clicked is what's seen there; its bar is dragged; scripts
    read and set scrollTop, and hear scroll; what's out of it isn't drawn. In a frame just so, its own scripts told;
    and so does a frame's whole page, if there's more of it than the frame shows."""
    PINK, RED, GREEN, BLUE = (230, 60, 160), (220, 40, 40), (40, 180, 80), (40, 90, 220)
    page = ("<!doctype html><title>Scroll</title><body style='margin:0;background:#fff'>"
            f"<div style='height:20px;background:rgb{PINK}'></div>"
            "<div id=box style='overflow:auto;width:400px;height:200px;margin:20px 40px'>"
            f"<div id=red style='height:200px;background:rgb{RED}'></div><div id=green style='height:200px;background:rgb{GREEN}'></div>"
            f"<div style='position:relative;height:200px'><div id=blue style='position:absolute;left:0;top:0;width:400px;height:200px;background:rgb{BLUE}'></div></div></div>"
            "<iframe src=/in style='display:block;border:0;width:460px;height:240px;margin:20px 40px'></iframe>"
            "<iframe src=/long style='position:absolute;left:560px;top:40px;border:0;width:300px;height:200px'></iframe>"
            "<div style='height:3000px'></div>"
            "<script>const $ = (id) => document.getElementById(id), box = $('box');"
            "const say = (...w) => console.log('webscr: ' + w.join(' '));"
            "for (const id of ['red', 'green', 'blue']) $(id).onclick = (e) => say(id, Math.round(box.scrollTop), Math.round($(id).getBoundingClientRect().top - box.getBoundingClientRect().top));"
            "box.addEventListener('scroll', () => say('box', Math.round(box.scrollTop)));"
            "addEventListener('scroll', () => say('page', Math.round(scrollY)));"
            "say('sizes', box.scrollHeight, box.clientHeight);"
            "onkeydown = (e) => { if (e.key === 'g') box.scrollTop = 200; if (e.key === 'b') $('blue').scrollIntoView(); };</script>").encode()
    ORANGE, CYAN = (240, 150, 30), (30, 190, 200)
    inner = ("<!doctype html><body style='margin:0'><div id=box style='overflow-y:auto;width:400px;height:200px;margin:20px 30px'>"
             f"<div id=orange style='height:200px;background:rgb{ORANGE}'></div><a href='#there' id=cyan style='display:block;height:200px;background:rgb{CYAN}'></a></div>"
             "<script>const box = document.getElementById('box'), say = (...w) => console.log('webscr: in ' + w.join(' '));"
             "box.onscroll = () => say('box', Math.round(box.scrollTop));"
             "for (const n of box.children) n.onclick = (e) => { say(n.id, Math.round(n.getBoundingClientRect().top)); e.preventDefault(); };"
             "say('sizes', box.scrollHeight, box.clientHeight);</script>").encode()
    BROWN, VIOLET, OLIVE = (120, 70, 20), (150, 60, 210), (120, 130, 20)
    long = (f"<!doctype html><body style='margin:0'><a href='#end' id=brown style='display:block;height:200px;background:rgb{BROWN}'></a>"
            f"<div id=violet style='height:200px;background:rgb{VIOLET}'></div><div id=end style='height:200px;background:rgb{OLIVE}'></div>"
            "<script>const say = (...w) => console.log('webscr: long ' + w.join(' '));"
            "addEventListener('scroll', () => say('at', Math.round(scrollY), document.documentElement.scrollTop === scrollY));"
            "addEventListener('hashchange', () => say('hash', location.hash));"
            "for (const n of document.body.querySelectorAll('div')) n.onclick = (e) => { say(n.id, Math.round(n.getBoundingClientRect().top), Math.round(e.clientY), Math.round(e.pageY - e.clientY)); if (n.id === 'end') scrollTo(0, 200); };"
            "say('sizes', document.documentElement.scrollHeight, innerHeight);</script>").encode()
    site = FakeWebServer(extra={"/scr": ("text/html", page), "/in": ("text/html", inner), "/long": ("text/html", long)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-scroll") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/scr")
            wait_for(lambda: on_screen(s, RED, "scr0") > 15000, 20, "the box, its first part shown")
            time.sleep(1.0 * base.TIME_SCALE)
            said = lambda: re.findall(r"webscr: ([^\n]*)", s.read_log("browser"))
            says = lambda want, why: wait_for(lambda: said()[-1:] == [want], 5, f"{why}: said {said()[-4:]}, not {want}")
            check("sizes 600 200" in said(), f"how large what's in it is: {said()}")
            check(on_screen(s, GREEN, "scr1") == 0 and on_screen(s, BLUE, "scr1") == 0, "what's further down in the box is drawn outside it")
            x, y = centre_of(s, RED, "scr1")

            # The wheel over it: the box goes, not the page.
            b.ptr.wheel(x, y, WHEEL_NOTCH, 1)
            wait_for(lambda: said()[-1].startswith("box "), 5, f"the box turned: {said()[-3:]}")
            check(int(said()[-1].split()[1]) > 0 and not any(t.startswith("page") for t in said()), f"only the box is scrolled: {said()}")
            b.ptr.wheel(x, y, WHEEL_NOTCH, 12)
            wait_for(lambda: "box 400" in said(), 5, f"to its end: {said()[-4:]}")
            wait_for(lambda: any(t.startswith("page") for t in said()), 5, f"and then the page: {said()[-4:]}")
            b.ptr.wheel(x, y + 300, -WHEEL_NOTCH, 40)
            wait_for(lambda: [t for t in said() if t.startswith("page")][-1:] == ["page 0"], 5, f"the page back at its top: {said()[-4:]}")

            # A positioned box in it, come into view with the rest, is what a click there is on.
            wait_for(lambda: on_screen(s, BLUE, "scr2") > 15000 and on_screen(s, RED, "scr2") == 0, 5, "the last part in the box")
            b.ptr.click(x, y)
            says("blue 400 0", "a click on what's shown there now")
            # A script's own.
            b.key(34, "g")                                            # (g)
            says("box 200", "scrollTop set")
            wait_for(lambda: on_screen(s, GREEN, "scr3") > 15000, 5, "the middle part")
            b.ptr.click(x, y)
            says("green 200 0", "a click there")
            b.key(48, "b")                                            # (b)
            wait_for(lambda: "box 400" in said()[-3:], 5, f"scrollIntoView, of what's in the box: {said()[-4:]}")
            # Its bar: from the end up to the start.
            b.ptr.drag(x + 196, y + 60, 0, -200)
            wait_for(lambda: [t for t in said() if t.startswith("box")][-1:] == ["box 0"], 5, f"the bar dragged up: {said()[-4:]}")

            # A frame's own page, longer than the frame.
            check("long sizes 600 200" in said(), f"how large the frame's page is: {said()[:6]}")
            check(on_screen(s, VIOLET, "scr6") == 0 and on_screen(s, OLIVE, "scr6") == 0, "what's further down in the frame is drawn outside it")
            lx, ly = centre_of(s, BROWN, "scr6")
            pages = len([t for t in said() if t.startswith("page")])
            b.ptr.wheel(lx, ly, WHEEL_NOTCH, 1)
            wait_for(lambda: re.fullmatch(r"long at [1-9]\d* true", said()[-1]), 5, f"the frame's page turned: {said()[-3:]}")
            b.ptr.wheel(lx, ly, -WHEEL_NOTCH, 1)
            wait_for(lambda: "long at 0 true" in said()[-3:], 5, f"and back: {said()[-3:]}")
            b.ptr.click(lx, ly)                                  # (a link to #end)
            wait_for(lambda: "long at 400 true" in said()[-3:] and "long hash #end" in said()[-3:], 5, f"a link to a place in it: {said()[-3:]}")
            wait_for(lambda: on_screen(s, OLIVE, "scr7") > 10000 and on_screen(s, BROWN, "scr7") == 0, 5, "the last part in the frame")
            b.ptr.click(lx, ly)
            wait_for(lambda: any(re.fullmatch(r"long end 0 (9\d|10\d) 400", t) for t in said()[-3:]), 5, f"a click there, where it is: {said()[-3:]}")
            wait_for(lambda: said()[-1:] == ["long at 200 true"], 5, f"its script's own scrollTo: {said()[-3:]}")
            wait_for(lambda: on_screen(s, VIOLET, "scr8") > 10000, 5, "the middle part")
            check(len([t for t in said() if t.startswith("page")]) == pages, f"the page stays: {said()[-6:]}")

            # In a frame.
            check("in sizes 400 200" in said(), f"how large what's in the frame's box is: {said()[:6]}")
            fx, fy = centre_of(s, ORANGE, "scr4")
            pages = len([t for t in said() if t.startswith("page")])
            b.ptr.wheel(fx, fy, WHEEL_NOTCH, 1)
            wait_for(lambda: said()[-1].startswith("in box "), 5, f"the frame's box turned: {said()[-3:]}")
            b.ptr.drag(fx + 196, fy, 0, 150)                     # (its thumb: half way down, as it is)
            wait_for(lambda: said()[-1:] == ["in box 200"], 5, f"its bar dragged down: {said()[-3:]}")
            check(len([t for t in said() if t.startswith("page")]) == pages, f"the page stays: {said()[-6:]}")
            wait_for(lambda: on_screen(s, CYAN, "scr5") > 15000 and on_screen(s, ORANGE, "scr5") == 0, 5, "the last part in the frame's box")
            b.ptr.click(fx, fy)
            says("in cyan 20", "a click on what's shown there")
            b.ptr.wheel(fx, fy, WHEEL_NOTCH, 2)
            wait_for(lambda: len([t for t in said() if t.startswith("page")]) > pages, 5, f"at its end, the page: {said()[-4:]}")
            b.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_scroll_across(work):
    """A frame's page wider than the frame scrolls sideways in it: by the wheel with Shift, the arrows, its bar
    and its scripts, which are told how far; what's clicked is what's seen there. One that hides what's to its
    side (overflow-x: hidden) goes down only, but its scripts can still send it across."""
    RED, GREEN, BLUE, ORANGE, CYAN = (220, 40, 40), (40, 180, 80), (40, 90, 220), (240, 150, 30), (30, 190, 200)
    say = "const say = (...w) => console.log('webacr: ' + w.map((v) => typeof v === 'number' ? Math.round(v) : v).join(' '));"
    page = ("<!doctype html><title>Across</title><body style='margin:0;background:#fff'>"
            "<iframe src=/wide style='position:absolute;left:40px;top:40px;border:0;width:300px;height:200px'></iframe>"
            "<iframe src=/hides style='position:absolute;left:440px;top:40px;border:0;width:300px;height:200px'></iframe>"
            f"<div style='height:3000px'></div><script>{say} onscroll = () => say('page', scrollX, scrollY);</script>").encode()
    wide = ("<!doctype html><body style='margin:0'><div style='display:flex;width:900px'>"
            + "".join(f"<div id={n} style='flex:none;width:300px;height:200px;background:rgb{c}'></div>" for n, c in (("red", RED), ("green", GREEN), ("blue", BLUE))) +
            f"</div><div style='height:200px'></div><script>{say} const root = document.documentElement;"
            "say('sizes', root.scrollWidth, root.scrollHeight, innerWidth);"
            "onscroll = () => say('wide', scrollX, scrollY, pageXOffset === scrollX && root.scrollLeft === scrollX);"
            "onclick = (e) => say(e.target.id, e.clientX, e.pageX - e.clientX, e.target.getBoundingClientRect().left, document.elementFromPoint(e.clientX, e.clientY).id);"
            "onkeydown = (e) => { if (e.key === 'g') scrollTo({ left: 600 }); if (e.key === 'b') scrollBy(-300, 0); if (e.key === 'i') document.getElementById('blue').scrollIntoView(); };</script>").encode()
    hides = ("<!doctype html><style>body{overflow-x:hidden;margin:0}</style><div style='width:900px'>"
             f"<div style='height:200px;background:rgb{ORANGE}'></div><div style='height:200px;background:rgb{CYAN}'></div></div>"
             f"<script>{say} onscroll = () => say('hides', scrollX, scrollY); onkeydown = (e) => {{ if (e.key === 'g') scrollTo(100, scrollY); }};</script>").encode()
    site = FakeWebServer(extra={"/across": ("text/html", page), "/wide": ("text/html", wide), "/hides": ("text/html", hides)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-scroll-across") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/across")
            for colour in (RED, ORANGE):
                wait_for(lambda: on_screen(s, colour, "acr0") > 10000, 20, f"the frames: {colour}")
            time.sleep(1.0 * base.TIME_SCALE)
            said = lambda: re.findall(r"webacr: ([^\n]*)", s.read_log("browser"))
            check("sizes 900 400 300" in said(), f"how large the frame's page is: {said()}")
            check(on_screen(s, GREEN, "acr1") == 0 and on_screen(s, BLUE, "acr1") == 0, "what's to the side is drawn outside the frame")
            x, y = centre_of(s, RED, "acr1")
            hx, hy = centre_of(s, ORANGE, "acr1")

            def does(what, want, why):
                n = len(said())
                what()
                wait_for(lambda: said()[n:][-1:] == [want], 5, f"{why}: said {said()[n:]}, not {want}")

            def turn(px, py, times, across):
                b.ptr.to(px, py)
                for _ in range(times):
                    b.ptr._inject(INPUT_MOUSE_WHEEL, 0, WHEEL_NOTCH, mods=1 if across else 0)
                time.sleep(0.5 * base.TIME_SCALE)

            # The wheel, with Shift: across, and only that.
            turn(x, y, 1, True)
            wait_for(lambda: re.fullmatch(r"wide [1-9]\d* 0 true", said()[-1]), 5, f"turned sideways: {said()[-3:]}")
            b.ptr.click(x, y)                                         # (its keys are the frame's from here on)
            does(lambda: b.key(34, "g"), "wide 600 0 true", "its script's scrollTo")
            wait_for(lambda: on_screen(s, BLUE, "acr2") > 10000 and on_screen(s, RED, "acr2") == 0, 5, "the page's right end")
            n = len(said())
            b.ptr.click(x, y)
            wait_for(lambda: any(re.fullmatch(r"blue 1[45]\d 600 0 blue", t) for t in said()[n:]), 5, f"a click there, where it is: {said()[n:]}")
            # The keys (it was pressed in).
            does(lambda: b.key(105), "wide 560 0 true", "Left")
            does(lambda: b.key(106), "wide 600 0 true", "Right")
            does(lambda: b.key(108), "wide 600 40 true", "Down: where it is across stays")
            does(lambda: b.key(48, "b"), "wide 300 40 true", "scrollBy")
            does(lambda: b.key(23, "i"), "wide 600 0 true", "scrollIntoView, to what's half out of sight")
            # Its bar, along the bottom: from the end, half way back.
            does(lambda: b.ptr.drag(x + 100, y + 96, -100, 0), "wide 300 0 true", "its bar dragged")
            wait_for(lambda: on_screen(s, GREEN, "acr3") > 10000, 5, "the middle part")

            # One that hides it across: down, not across; its script may.
            n = len(said())
            turn(hx, hy, 1, False)
            wait_for(lambda: re.fullmatch(r"hides 0 [1-9]\d*", said()[-1]), 5, f"turned down: {said()[n:]}")
            b.ptr.click(hx, hy)
            n = len(said())
            b.key(34, "g")
            wait_for(lambda: re.fullmatch(r"hides 100 [1-9]\d*", said()[-1]), 5, f"its script's own: {said()[n:]}")
            check(not any(t.startswith("page") for t in said()), f"the page went too: {said()}")
            n = len(said())
            turn(hx, hy, 1, True)                                     # (it's the page's, then)
            check(not any(t.startswith("hides") for t in said()[n:]), f"turned sideways, it went: {said()[n:]}")
            b.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_page_keys_back(work):
    """The keyboard goes to the address field by a click, and back to the page by one, wherever on the page:
    where there's nothing, on a button, in a frame, with the right button. What's typed then is the page's,
    and the address stays as it was."""
    RED, GREEN, CYAN = (220, 40, 40), (40, 180, 80), (30, 190, 200)
    say = "const say = (...w) => console.log('webkb: ' + w.join(' '));"
    inner = f"<!doctype html><body style='margin:0;background:rgb{CYAN}'><script>{say} onkeydown = (e) => say('frame', e.key);</script>".encode()
    page = ("<!doctype html><title>Keys</title><body style='margin:0;background:#fff'>"
            f"<div style='width:400px;height:200px;background:rgb{RED}'></div>"
            f"<button style='width:200px;height:80px;border:0;background:rgb{GREEN}'></button><br>"
            "<iframe src='/inner' style='width:300px;height:120px;border:0'></iframe><div style='height:3000px'></div>"
            f"<script>{say} onkeydown = (e) => say('page', e.key); onscroll = () => say('scrolled'); oncontextmenu = (e) => e.preventDefault();</script>").encode()
    site = FakeWebServer(extra={"/page": ("text/html", page), "/inner": ("text/html", inner)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-page-keys-back") as s:
            s.shell()
            url = f"http://127.0.0.1:{site.port}/page"
            b = MouseDriver(s, "browser", url)
            wait_for(lambda: on_screen(s, RED, "kb0") > 10000 and on_screen(s, CYAN, "kb0") > 5000, 20, "the page and its frame")
            time.sleep(1.0 * base.TIME_SCALE)
            said = lambda: re.findall(r"webkb: ([^\n]*)", s.read_log("browser"))
            places = {"nothing much": centre_of(s, RED, "kb0"), "a button": centre_of(s, GREEN, "kb0"), "a frame": centre_of(s, CYAN, "kb0")}

            def types(where, want):
                n = len(said())
                b.key(45, "x")
                wait_for(lambda: want in said()[n:], 5, f"x typed after a click on {where} to be the page's: {said()[n:]}")
                check(url in [t.strip() for t in b.texts()], f"after a click on {where} the address took the x: {b.texts()[:12]}")

            for where, (x, y) in places.items():
                b.press(url)                                          # the address field has the keyboard
                n = len(said())
                b.key(105)                                            # (Left: changes nothing in it)
                time.sleep(0.5 * base.TIME_SCALE)
                check(said()[n:] == [], f"the page hears what's for the address field: {said()[n:]}")
                b.ptr.click(x, y)
                time.sleep(0.5 * base.TIME_SCALE)
                types(where, "frame x" if where == "a frame" else "page x")
            b.press(url)
            x, y = places["nothing much"]
            b.ptr.to(x, y)
            for down in (1, 0):
                b.ptr._inject(INPUT_MOUSE_BUTTON, 273, down)          # the right button
            types("it with the right button", "page x")
            b.press(url)
            b.ptr.click(x, y)
            b.key(109)                                                # Page Down
            wait_for(lambda: "scrolled" in said(), 5, "Page Down to scroll the page")
            # A syllable half typed there stays there, and is neither lost nor the page's.
            b.press(url)
            b.key(30, "a", ctrl=True)
            b.key(122)                                                # the Hangul key
            for c, ch in ((34, "g"), (37, "k"), (31, "s")): b.key(c, ch)
            time.sleep(0.5 * base.TIME_SCALE)
            n = len(said())
            b.ptr.click(x, y)
            wait_for(lambda: "\ud55c" in [t.strip() for t in b.texts()], 5, f"the last syllable to stay in the address field: {b.texts()[:12]}")
            check(said()[n:] == [], f"the page was given the syllable: {said()[n:]}")
            b.key(45, "x")
            wait_for(lambda: "page x" in said()[n:], 5, f"x typed after that to be the page's: {said()[n:]}")
            check("\ud55c" in [t.strip() for t in b.texts()], f"the address after that: {b.texts()[:12]}")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_page_across(work):
    """A page wider than the window scrolls sideways: by the wheel with Shift, a touchpad, the arrows, its bar
    along the bottom and its scripts, which are told how far. A click is on what's seen there, what's fixed stays
    where it is in the window, and Back comes to where it was across. One that hides what's to its side doesn't
    go there by the user's hand."""
    RED, GREEN, BLUE, CYAN, BROWN = (220, 40, 40), (40, 180, 80), (40, 90, 220), (30, 190, 200), (120, 70, 20)
    say = "const say = (...w) => console.log('webpac: ' + w.map((v) => typeof v === 'number' ? Math.round(v) : v).join(' '));"
    row = "".join(f"<div id={n} style='flex:none;width:800px;height:240px;background:rgb{c}'></div>" for n, c in (("red", RED), ("green", GREEN), ("blue", BLUE)))
    page = ("<!doctype html><title>Wide</title><body style='margin:0;background:#fff'>"
            f"<div style='display:flex;width:2400px'>{row}</div>"
            f"<div id=stays style='position:fixed;left:0;top:300px;width:100px;height:60px;background:rgb{CYAN}'></div>"
            f"<div style='position:fixed;right:0;bottom:0;width:80px;height:40px;background:rgb{BROWN}'></div><div style='height:3000px'></div>"
            f"<script>{say} const root = document.documentElement;"
            "say('sizes', root.scrollWidth, innerWidth < 2400, root.clientWidth === innerWidth);"
            "onscroll = () => say('at', scrollX, scrollY, pageXOffset === scrollX && root.scrollLeft === scrollX);"
            "onclick = (e) => say(e.target.id, e.pageX - e.clientX, e.target.getBoundingClientRect().left, document.elementFromPoint(e.clientX, e.clientY).id);"
            "onkeydown = (e) => { if (e.key === 'g') scrollTo({ left: 700 }); if (e.key === 'e') scrollTo(9999, 0); if (e.key === 'b') scrollBy(-300, 0);"
            " if (e.key === 'z') scrollTo(0, 0); if (e.key === 'w') say('end', scrollX === 2400 - innerWidth); if (e.key === 'n') location.href = '/hides'; };</script>").encode()
    hides = ("<!doctype html><title>Hides</title><style>body{overflow-x:hidden;margin:0}</style>"
             f"<div style='width:2400px;height:240px;background:rgb{CYAN}'></div><div style='height:3000px'></div>"
             f"<script>{say} say('hides'); onscroll = () => say('hidden at', scrollX, scrollY);</script>").encode()
    site = FakeWebServer(extra={"/page": ("text/html", page), "/hides": ("text/html", hides)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-page-across") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/page")
            wait_for(lambda: on_screen(s, RED, "pac0") > 10000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            said = lambda: re.findall(r"webpac: ([^\n]*)", s.read_log("browser"))
            check("sizes 2400 true true" in said(), f"how wide the page is: {said()}")
            x, y = centre_of(s, RED, "pac0")
            sx, sy = centre_of(s, CYAN, "pac0")

            def does(what, want, why):
                n = len(said())
                what()
                wait_for(lambda: said()[n:][-1:] == [want], 5, f"{why}: said {said()[n:]}, not {want}")

            def turn(dx, dy, mods=0):
                b.ptr.to(x, y)
                b.ptr._inject(INPUT_MOUSE_WHEEL, dx, dy, mods=mods)
                time.sleep(0.5 * base.TIME_SCALE)

            turn(0, WHEEL_NOTCH, 1)
            wait_for(lambda: re.fullmatch(r"at [1-9]\d* 0 true", said()[-1]), 5, f"turned with Shift: {said()[-3:]}")
            was = int(said()[-1].split()[1])
            turn(WHEEL_NOTCH, 0)                                      # (a touchpad's, across)
            wait_for(lambda: re.fullmatch(r"at [1-9]\d* 0 true", said()[-1]) and int(said()[-1].split()[1]) > was, 5, f"a touchpad: {said()[-3:]}")
            b.ptr.click(x, y)                                         # (its keys are the page's from here on)
            does(lambda: b.key(34, "g"), "at 700 0 true", "its script's scrollTo")
            does(lambda: b.key(105), "at 660 0 true", "Left")
            does(lambda: b.key(106), "at 700 0 true", "Right")
            does(lambda: b.key(108), "at 700 40 true", "Down: where it is across stays")
            does(lambda: b.key(103), "at 700 0 true", "Up")
            does(lambda: b.key(48, "b"), "at 400 0 true", "scrollBy")
            does(lambda: b.key(34, "g"), "at 700 0 true", "scrollTo again")
            wait_for(lambda: on_screen(s, GREEN, "pac1") > 10000, 5, "the middle part")
            check(centre_of(s, CYAN, "pac1") == (sx, sy), f"what's fixed went along: {centre_of(s, CYAN, 'pac1')}, not {(sx, sy)}")
            gx, gy = centre_of(s, GREEN, "pac1")
            does(lambda: b.ptr.click(gx, gy), "green 700 100 green", "a click, on what's seen there")
            does(lambda: b.ptr.click(sx, sy), "stays 700 0 stays", "a click on what's fixed")
            b.key(18, "e")
            does(lambda: b.key(17, "w"), "end true", "its right end")
            check(on_screen(s, RED, "pac2") == 0 and on_screen(s, BLUE, "pac2") > 10000, "at its right end, the start is still drawn")
            does(lambda: b.key(44, "z"), "at 0 0 true", "back at its start")
            # Its bar, along the window's bottom.
            bx, by = centre_of(s, BROWN, "pac3")                      # (the corner 40 high: its bottom is the page's)
            n = len(said())
            b.ptr.drag(sx, by + 16, 120, 0)
            wait_for(lambda: any(re.fullmatch(r"at [1-9]\d* 0 true", t) for t in said()[n:]), 5, f"its bar dragged: {said()[n:]}")
            check(centre_of(s, BROWN, "pac3") == (bx, by), "what's fixed at the right went along")

            # To another page and back: where it was, across too.
            does(lambda: b.key(34, "g"), "at 700 0 true", "scrollTo, before leaving")
            b.key(49, "n")
            wait_for(lambda: "hides" in said(), 10, f"the other page: {said()[-3:]}")
            wait_for(lambda: on_screen(s, CYAN, "pac4") > 10000, 10, "the other page drawn")
            n = len(said())
            turn(0, WHEEL_NOTCH, 1)
            check(not any(re.match(r"hidden at [1-9]", t) for t in said()[n:]), f"one that hides it went across: {said()[n:]}")
            b.key(105, alt=True)                                       # Alt+Left
            wait_for(lambda: on_screen(s, GREEN, "pac5") > 10000, 10, "Back, across as it was")
            check(centre_of(s, GREEN, "pac5") == (gx, gy), f"Back came elsewhere: {centre_of(s, GREEN, 'pac5')}, not {(gx, gy)}")
            b.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_scroll_keys(work):
    """The keys scroll what was last pressed or come to by Tab: a box (its end reached, the page), a frame's
    box and a frame's own page. The arrows by a step, Space and Page Down by what's shown, Home and End all the
    way; one a script cancels does nothing. Tab stops at a box with nothing in it to stop at, and brings
    what's scrolled out of one into view."""
    PINK, RED, ORANGE, CYAN, BROWN, OLIVE = (230, 60, 160), (220, 40, 40), (240, 150, 30), (30, 190, 200), (120, 70, 20), (120, 130, 20)
    say = "const say = (...w) => console.log('webkey: ' + w.join(' '));"
    page = ("<!doctype html><title>Keys</title><body style='margin:0;background:#fff'>"
            f"<div style='height:20px;background:rgb{PINK}'></div><button id=first style='position:absolute;left:480px;top:40px'>x</button>"
            f"<div id=box style='overflow:auto;width:400px;height:200px;margin:20px 40px'><div style='height:200px;background:rgb{RED}'></div><div style='height:400px'>text</div></div>"
            "<iframe src=/in style='display:block;border:0;width:460px;height:240px;margin:20px 40px'></iframe>"
            "<iframe src=/long style='position:absolute;left:560px;top:40px;border:0;width:300px;height:200px'></iframe>"
            f"<div style='height:3000px'></div><script>{say} const box = document.getElementById('box'); let keep = false;"
            "box.onscroll = () => say('box', Math.round(box.scrollTop)); onscroll = () => say('page', Math.round(scrollY));"
            "document.addEventListener('focusin', (e) => say('on', e.target.id));"
            "onkeydown = (e) => { if (e.key === 'k') say('keep', keep = !keep); else if (keep) { e.preventDefault(); say('kept', e.key); } };</script>").encode()
    inner = ("<!doctype html><body style='margin:0'><div id=box style='overflow-y:auto;width:400px;height:200px;margin:20px 30px'>"
             f"<div style='height:300px;background:rgb{ORANGE}'></div><a href='#x' id=link style='display:block;height:100px;background:rgb{CYAN}'></a></div>"
             f"<script>{say} const box = document.getElementById('box'); box.onscroll = () => say('in box', Math.round(box.scrollTop));"
             "document.addEventListener('focusin', (e) => say('in on', e.target.id));</script>").encode()
    long = (f"<!doctype html><body style='margin:0'><div style='height:200px;background:rgb{BROWN}'></div><div style='height:200px'></div><div style='height:200px;background:rgb{OLIVE}'></div>"
            f"<script>{say} onscroll = () => say('long', Math.round(scrollY));</script>").encode()
    site = FakeWebServer(extra={"/keys": ("text/html", page), "/in": ("text/html", inner), "/long": ("text/html", long)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-scroll-keys") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/keys")
            for colour in (RED, ORANGE, BROWN):
                wait_for(lambda: on_screen(s, colour, "key0") > 5000, 20, f"the page and its frames: {colour}")
            time.sleep(1.0 * base.TIME_SCALE)
            said = lambda: re.findall(r"webkey: ([^\n]*)", s.read_log("browser"))
            DOWN, UP, SPACE, HOME, END, PAGE_UP, PAGE_DOWN = 108, 103, 57, 102, 107, 104, 109

            def key(code, want, why, ch="", **mods):
                n = len(said())
                b.key(code, ch, **mods)
                wait_for(lambda: said()[n:] == want, 5, f"{why}: said {said()[n:]}, not {want}")

            # A box that was pressed in.
            b.ptr.click(*centre_of(s, RED, "key1"))
            key(DOWN, ["box 40"], "Down")
            key(PAGE_DOWN, ["box 200"], "Page Down, a box's height less a line")
            key(SPACE, ["box 360"], "Space", " ")
            key(SPACE, ["box 200"], "Shift+Space", " ", shift=True)
            key(END, ["box 400"], "End")
            key(DOWN, ["page 40"], "Down at its end: the page")
            key(UP, ["box 360"], "Up: the box again")
            key(HOME, ["box 0"], "Home")
            key(UP, ["page 0"], "Up at its start: the page")
            # What a script cancels.
            key(37, ["keep true"], "the page keeps its keys", "k")
            key(DOWN, ["kept ArrowDown"], "a key the page kept")
            key(SPACE, ["kept  "], "Space, kept", " ")
            key(37, ["keep false"], "and no more", "k")
            # A frame's own page.
            b.ptr.click(*centre_of(s, BROWN, "key2"))
            key(DOWN, ["long 40"], "Down in the frame")
            key(END, ["long 400"], "End")
            wait_for(lambda: on_screen(s, OLIVE, "key3") > 10000 and on_screen(s, BROWN, "key3") == 0, 5, "the frame's end")
            key(PAGE_UP, ["long 240"], "Page Up")
            key(HOME, ["long 0"], "Home")
            # And by Tab alone: the button, the box, then into the frames.
            b.ptr.click(*centre_of(s, PINK, "key4"))
            key(DOWN, ["page 40"], "Down, pressed in no box: the page")
            key(HOME, ["page 0"], "Home")
            key(15, ["on first"], "Tab")
            key(15, ["on box"], "Tab to a box with nothing in it to stop at")
            key(DOWN, ["box 40"], "Down in it")
            n = len(said())
            b.tab()
            wait_for(lambda: sorted(said()[n:]) == ["in box 200", "in on link"], 5, f"Tab to a link out of sight in the frame's box: {said()[n:]}")
            wait_for(lambda: on_screen(s, CYAN, "key5") > 5000, 5, "the link, brought into view")
            key(UP, ["in box 160"], "Up, with the keyboard on the link")
            b.tab()
            key(DOWN, ["long 40"], "Tab to the other frame, all text; Down in it")
            b.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_slides(work):
    """A row of pictures that shows one and hides the rest (overflow: hidden), which the page's own buttons
    move: scrollLeft at once, scrollBy and scrollIntoView sliding, where the page asks for that (or its style
    does); what's clicked is what's seen; the wheel over it is the page's. In a frame just so."""
    RED, GREEN, BLUE, ORANGE, CYAN = (220, 40, 40), (40, 180, 80), (40, 90, 220), (240, 150, 30), (30, 190, 200)
    row = lambda name, style, *colours: (f"<div id={name} style='overflow:hidden;width:400px;height:200px;margin:20px 40px;{style}'><div style='display:flex;width:{400 * len(colours)}px'>"
                                         + "".join(f"<div class=slide id={name}{i} style='flex:none;width:400px;height:200px;background:rgb{c}'></div>" for i, c in enumerate(colours)) + "</div></div>")
    page = ("<!doctype html><title>Slides</title><body style='margin:0;background:#fff'>" + row("row", "", RED, GREEN, BLUE) +
            "<iframe src=/in style='display:block;border:0;width:480px;height:240px'></iframe><div style='height:3000px'></div>"
            "<script>const $ = (id) => document.getElementById(id), row = $('row'), say = (...w) => console.log('webslide: ' + w.join(' '));"
            "say('sizes', row.scrollWidth, row.clientWidth, row.scrollLeft);"
            "row.onscroll = () => say('row', Math.round(row.scrollLeft)); onscroll = () => say('page', Math.round(scrollY));"
            "for (const n of document.querySelectorAll('.slide')) n.onclick = () => say(n.id, Math.round(n.getBoundingClientRect().left - row.getBoundingClientRect().left));"
            "const does = { j() { row.scrollLeft = 800; say('jumped', row.scrollLeft); }, n() { row.scrollBy({ left: 400, behavior: 'smooth' }); say('from', row.scrollLeft); },"
            " b() { row.scrollTo({ left: 0, behavior: 'smooth' }); }, i() { $('row1').scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'center' }); } };"
            "onkeydown = (e) => does[e.key]?.();</script>").encode()
    inner = ("<!doctype html><body style='margin:0'>" + row("in", "scroll-behavior:smooth", ORANGE, CYAN) +
             "<script>const row = document.getElementById('in'); row.onscroll = () => console.log('webslide: in ' + Math.round(row.scrollLeft));"
             "row.onclick = () => { row.scrollLeft = row.scrollLeft ? 0 : 400; };</script>").encode()
    site = FakeWebServer(extra={"/slides": ("text/html", page), "/in": ("text/html", inner)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-slides") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/slides")
            for colour in (RED, ORANGE):
                wait_for(lambda: on_screen(s, colour, "sl0") > 15000, 20, f"the rows' first pictures: {colour}")
            time.sleep(1.0 * base.TIME_SCALE)
            said = lambda: re.findall(r"webslide: ([^\n]*)", s.read_log("browser"))
            check("sizes 1200 400 0" in said(), f"how much is in the row: {said()}")
            shows = lambda colour, others, tag: wait_for(lambda: on_screen(s, colour, tag) > 15000 and not any(on_screen(s, c, tag) for c in others), 5, f"{colour} alone in its row")
            shows(RED, (GREEN, BLUE), "sl1")
            x, y = centre_of(s, RED, "sl1")

            def slid(code, ch, end, why):
                """The key: the row's there in the end, by way of somewhere between."""
                n = len(said())
                b.key(code, ch)
                wait_for(lambda: said()[-1:] == [f"row {end}"], 5, f"{why}: said {said()[n:]}, not row {end}")
                between = [int(t.split()[1]) for t in said()[n:] if t.startswith("row ")][:-1]
                check(len(between) >= 2 and between in (sorted(between), sorted(between, reverse=True)), f"{why}: slid there by {between}")
                return said()[n:]

            check("from 0" in slid(49, "n", 400, "scrollBy, smooth"), "it's where it was till it slides")
            shows(GREEN, (RED, BLUE), "sl2")
            b.ptr.click(x, y)
            wait_for(lambda: said()[-1:] == ["row1 0"], 5, f"a click on what's shown there now: {said()[-3:]}")
            n = len(said())
            b.key(36, "j")
            wait_for(lambda: sorted(said()[n:]) == ["jumped 800", "row 800"], 5, f"scrollLeft set, at once: {said()[n:]}")
            shows(BLUE, (RED, GREEN), "sl3")
            slid(23, "i", 400, "scrollIntoView, smooth")
            slid(48, "b", 0, "scrollTo, smooth")
            shows(RED, (GREEN, BLUE), "sl4")
            check(not any(t.startswith("page") for t in said()), f"the page stays: {said()}")
            # The user doesn't scroll it: the wheel's the page's.
            n = len(said())
            b.ptr.wheel(x, y, WHEEL_NOTCH, 1)
            wait_for(lambda: said()[n:] and all(t.startswith("page") for t in said()[n:]), 5, f"the wheel over it: {said()[n:]}")
            b.ptr.wheel(x, y, -WHEEL_NOTCH, 2)
            wait_for(lambda: said()[-1:] == ["page 0"], 5, "and back")
            # A frame's, by its style.
            n = len(said())
            fx, fy = centre_of(s, ORANGE, "sl5")
            b.ptr.click(fx, fy)
            wait_for(lambda: said()[-1:] == ["in 400"], 5, f"the frame's row: {said()[n:]}")
            check(len(said()[n:]) >= 3, f"slid there: {said()[n:]}")
            shows(CYAN, (ORANGE,), "sl6")
            b.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_snap(work):
    """A row whose pictures it's to stop at (scroll-snap-type): turned a little or its bar let go of between two,
    it slides on to one, never back; an arrow key is a picture; a script's scrollLeft ends at the nearest. A column that's
    only to stop at them when they're near (proximity) stays where it's left, further off."""
    RED, GREEN, BLUE, ORANGE = (220, 40, 40), (40, 180, 80), (40, 90, 220), (240, 150, 30)
    page = ("<!doctype html><title>Snap</title><body style='margin:0;background:#fff'>"
            "<div id=row style='overflow-x:auto;scroll-snap-type:x mandatory;width:400px;height:200px;margin:20px 40px'><div style='display:flex;width:1200px'>"
            + "".join(f"<div style='flex:none;scroll-snap-align:center;width:300px;height:200px;background:rgb{c}'></div>" for c in (RED, GREEN, BLUE, ORANGE)) + "</div></div>"
            "<div id=near style='overflow-y:auto;scroll-snap-type:y;width:400px;height:200px;margin:20px 40px'>"
            + "".join(f"<div style='scroll-snap-align:start;height:200px;background:rgb{c}'></div>" for c in ((120, 70, 20), (150, 60, 210), (30, 190, 200))) + "</div><div style='height:3000px'></div>"
            "<script>const $ = (id) => document.getElementById(id), say = (...w) => console.log('websnap: ' + w.join(' '));"
            "say('is', getComputedStyle($('row')).scrollSnapType);"
            "$('row').onscroll = () => say('row', Math.round($('row').scrollLeft)); $('near').onscroll = () => say('near', Math.round($('near').scrollTop)); onscroll = () => say('page', scrollY);"
            "onkeydown = (e) => { if (e.key === 'j') { $('row').scrollLeft = 600; say('at', $('row').scrollLeft); } if (e.key === 'n') { $('near').scrollTop = 180; say('at', $('near').scrollTop); } };</script>").encode()
    site = FakeWebServer(extra={"/snap": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-snap") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/snap")
            for colour in (RED, (120, 70, 20)):
                wait_for(lambda: on_screen(s, colour, "sn0") > 10000, 20, f"the row and the column: {colour}")
            time.sleep(1.0 * base.TIME_SCALE)
            said = lambda: re.findall(r"websnap: ([^\n]*)", s.read_log("browser"))
            check("is x mandatory" in said(), f"how it's to: {said()}")
            x, y = centre_of(s, RED, "sn1")
            nx, ny = centre_of(s, (120, 70, 20), "sn1")

            def rests(want, why):
                """There, and still there after a while."""
                wait_for(lambda: said()[-1:] == [want], 5, f"{why}: {said()[-4:]}, not {want}")
                time.sleep(0.5 * base.TIME_SCALE)
                check(said()[-1:] == [want], f"{why}, it doesn't stay: {said()[-4:]}")

            # (Its pictures are 300 wide in 400, each to the middle: at 0, 250, 550 and the end, 800.)
            b.ptr.to(x, y)
            b.ptr._inject(INPUT_MOUSE_WHEEL, WHEEL_NOTCH, 0)             # (across, as on a touchpad)
            rests("row 250", "turned a notch, a third of a picture")
            wait_for(lambda: on_screen(s, GREEN, "sn2") > 10000, 5, "the second picture")
            b.ptr.click(x, y)
            b.key(106)
            rests("row 550", "Right")
            b.key(105)
            rests("row 250", "Left")
            b.key(106)
            b.key(106)
            rests("row 800", "Right, twice")
            n = len(said())
            b.key(36, "j")
            wait_for(lambda: "at 550" in said()[n:], 5, f"a script's scrollLeft, to the nearest: {said()[n:]}")
            b.ptr.drag(x + 100, y + 96, -50, 0)                          # (its bar's thumb, a sixth of the way back)
            rests("row 250", "the bar let go of between two")
            check(not any(t.startswith("page") for t in said()), f"the page stays: {said()}")
            # The column: half way from any, it's left there; close to one, it goes to it.
            b.ptr.wheel(nx, ny, WHEEL_NOTCH, 1)
            wait_for(lambda: said()[-1].startswith("near "), 5, f"the column turned: {said()[-3:]}")
            rests(said()[-1], "half way between two")
            check(60 < int(said()[-1].split()[1]) < 140, f"half way: {said()[-3:]}")
            n = len(said())
            b.key(49, "n")
            wait_for(lambda: "at 200" in said()[n:], 5, f"close to one: {said()[n:]}")
            b.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_snap_page(work):
    """A page that goes from section to section (scroll-snap-type on its root): the wheel, let be, ends at the
    next, never back; Down and Up are a section; a script's scrollTo ends at the nearest. In one taller than
    the window it's scrolled freely."""
    colours = RED, GREEN, BLUE, ORANGE = (220, 40, 40), (40, 180, 80), (40, 90, 220), (240, 150, 30)
    page = ("<!doctype html><title>Sections</title><style>html{scroll-snap-type:y mandatory}body{margin:0}section{height:100vh;scroll-snap-align:start}</style>"
            + "".join(f"<section style='background:rgb{c}{';height:300vh' if c == ORANGE else ''}'></section>" for c in colours) +
            "<script>const say = (...w) => console.log('websect: ' + w.join(' ')), h = innerHeight; say('high', h, innerWidth);"
            "onscroll = () => say('at', (scrollY / h).toFixed(2));"
            "onkeydown = (e) => { if (e.key === 'j') { scrollTo(0, 1.3 * h); say('to', (scrollY / h).toFixed(2)); } if (e.key === 'l') scrollTo(0, 3 * h); };</script>").encode()
    site = FakeWebServer(extra={"/sections": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-snap-page") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/sections")
            wait_for(lambda: on_screen(s, RED, "se0") > 20000, 20, "the first section")
            time.sleep(1.0 * base.TIME_SCALE)
            said = lambda: re.findall(r"websect: ([^\n]*)", s.read_log("browser"))
            x, y = centre_of(s, RED, "se1")

            def rests(want, why):
                wait_for(lambda: said()[-1:] == [want], 5, f"{why}: {said()[-4:]}, not {want}")
                time.sleep(0.5 * base.TIME_SCALE)
                check(said()[-1:] == [want], f"{why}, it doesn't stay: {said()[-4:]}")

            b.ptr.wheel(x, y, WHEEL_NOTCH, 1)
            rests("at 1.00", "the wheel turned a notch")
            wait_for(lambda: on_screen(s, GREEN, "se2") > 20000 and on_screen(s, RED, "se2") == 0, 5, "the second section alone")
            b.ptr.wheel(x, y, -WHEEL_NOTCH, 1)
            rests("at 0.00", "and back")
            b.ptr.click(x, y)
            b.key(108)
            rests("at 1.00", "Down")
            b.key(57, " ")
            rests("at 2.00", "Space")
            b.key(103)
            rests("at 1.00", "Up")
            b.key(38, "l")
            rests("at 3.00", "a script's scrollTo, to a section")
            b.key(36, "j")
            wait_for(lambda: "to 1.00" in said(), 5, f"and between two: {said()[-3:]}")
            b.key(38, "l")
            rests("at 3.00", "the tall one")
            b.ptr.wheel(x, y, WHEEL_NOTCH, 3)
            wait_for(lambda: said()[-1] != "at 3.00", 5, "the wheel in it")
            def still():                                                 # (its glide over)
                was = said()[-1]
                time.sleep(0.6 * base.TIME_SCALE)
                return said()[-1] == was
            wait_for(still, 8, "the wheel's glide to end")
            now = said()[-1]
            rests(now, "left where the wheel left it")
            check(3.05 < float(now.split()[1]) < 4.9, f"inside the tall one: {now}")
            # The page's own bar: held still between two sections, it stays there till it's let go of.
            b.key(102)
            rests("at 0.00", "Home")
            high, wide = (int(n) for n in next(t for t in said() if t.startswith("high")).split()[1:])
            b.ptr.to(x + wide // 2 - 6, y - high // 2 + high // 12)      # (its thumb is a sixth of it)
            b.ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
            for _ in range(4):
                b.ptr._inject(INPUT_MOUSE_MOVE, 0, high // 60)
            time.sleep(1.5 * base.TIME_SCALE)
            held = said()[-1]
            check(0.2 < float(held.split()[1]) < 0.6, f"the bar held between two: {said()[-4:]}")
            b.ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
            rests("at 1.00", "the bar let go of")
            b.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_selection(work):
    """What's selected on a page, its scripts see: getSelection says what and from where to where, in
    the page's own text (its spaces and letters, not as drawn), with selectionchange as it changes;
    a button of the page's leaves it; what a script selects is lit; a press elsewhere clears it. In a frame, what's selected is the frame's alone."""
    PINK, SELECTED, QUOTE, PICK = (230, 60, 160), (173, 214, 255), (240, 220, 160), (200, 240, 200)
    page = ("<!doctype html><title>Selection</title><body style='margin:0;background:#fff;font:32px \"DejaVu Sans Mono\",monospace;color:#000'>"
            f"<div style='height:20px;background:rgb{PINK}'></div>"
            "<p style='margin:20px 40px'>alpha <b id=b style='font-weight:400'>bravo</b> charlie</p>"
            "<p id=caps style='margin:20px 40px;text-transform:uppercase'>\n   delta\n   echo</p>"
            f"<button id=quote style='display:block;border:0;width:200px;height:60px;margin:20px 40px;background:rgb{QUOTE}'></button>"
            f"<button id=pick style='display:block;border:0;width:200px;height:60px;margin:20px 40px;background:rgb{PICK}'></button>"
            "<iframe src=/in style='display:block;border:0;width:700px;height:60px;margin:20px 40px'></iframe>"
            "<iframe id=blank style='display:block;border:0;width:700px;height:60px;margin:20px 40px'></iframe>"
            "<p style='margin:20px 40px;width:220px'>kilo lima mike novem&shy;ber</p>"          # (three lines: "kilo lima", "mike novem-", "ber")
            "<script>const s = getSelection(), $ = (id) => document.getElementById(id);"
            "const say = (w) => console.log('websel: ' + w + ' ' + [JSON.stringify(String(s)), s.type, s.anchorOffset, s.focusOffset, s.direction].join(' '));"
            "document.addEventListener('selectionchange', () => say('now'));"
            "let no = false; onkeydown = (e) => { if (e.key === 'n') no = true, say('no more'); }; document.addEventListener('selectstart', (e) => { if (no) e.preventDefault(); });"
            "$('quote').onclick = () => { const d = document.createElement('div'); d.append(s.getRangeAt(0).cloneContents()); say('quote ' + d.textContent + ' ' + d.children.length); };"
            "$('pick').onclick = () => s.selectAllChildren($('caps'));"
            # (Nothing's loaded in this one: the page writes it.)
            "const w = $('blank').contentWindow, d = w.document; d.body.style.cssText = 'margin:0;font:32px \"DejaVu Sans Mono\",monospace'; d.body.innerHTML = '<div>india juliet</div>';"
            "d.addEventListener('selectionchange', () => { const s = w.getSelection(); console.log('websel: blank ' + [JSON.stringify(String(s)), s.type, s.anchorOffset, s.focusOffset, s.direction].join(' ')); });"
            "</script>").encode()
    inner = (b"<!doctype html><body style='margin:0;font:32px \"DejaVu Sans Mono\",monospace'><div>golf hotel</div><script>const s = getSelection();"
             b"document.addEventListener('selectionchange', () => console.log('websel: frame ' + [JSON.stringify(String(s)), s.type, s.anchorOffset, s.focusOffset, s.direction].join(' ')));</script>")
    site = FakeWebServer(extra={"/sel": ("text/html", page), "/in": ("text/html", inner)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-selection") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/sel")
            wait_for(lambda: on_screen(s, PINK, "sel0") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            parts = open(os.path.join(s.logs, "sel0.ppm"), "rb").read().split(b"\n", 3)
            w = int(parts[1].split()[0])
            pink = [(i // 3 % w, i // 3 // w) for i in range(0, len(parts[3]) - 2, 3)
                    if all(abs(parts[3][i + k] - PINK[k]) < 10 for k in range(3))]
            left, top = min(x for x, _ in pink), min(y for _, y in pink)
            ch = 32 * 0.602                                      # (DejaVu Sans Mono's advance)
            line1, line2 = top + 40 + 18, top + 40 + 37 + 20 + 18
            at = lambda col: int(left + 40 + col * ch)
            quote, pick = centre_of(s, QUOTE, "sel-quote"), centre_of(s, PICK, "sel-pick")
            said = lambda: re.findall(r"websel: ([^\n]*)", s.read_log("browser"))
            says = lambda want, why: wait_for(lambda: said()[-1:] == [want], 5, f"{why}: said {said()[-3:]}, not {want}")

            b.ptr.drag(at(6) + 2, line1, int(ch * 5), 0)
            says('now "bravo" Range 0 5 forward', "a word dragged over")
            b.ptr.click(*quote)
            says('quote bravo 0 "bravo" Range 0 5 forward', "the page's own button, with it selected still")
            check(on_screen(s, SELECTED, "sel-kept") > 200, "a button of the page's cleared what's selected")
            b.ptr.drag(at(12) + 1, line1, int(-ch * 9), 0)      # from "c" back into "alpha": round the <b>
            says('now "ha bravo " Range 1 3 backward', "backwards, over an element")
            b.ptr.click(*quote)
            says('quote ha bravo  1 "ha bravo " Range 1 3 backward', "copies of what's in it")

            b.ptr.to(at(7), line2)                              # a double-click on ECHO, drawn in capitals after one space
            time.sleep(0.2)
            for _ in range(2):
                b.ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 1)
                b.ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, 0)
            says('now "ECHO" Range 13 17 forward', "a word double-clicked, where it is in the page's text")
            b.ptr.click(at(40), pick[1])
            says('now "" None 0 0 none', "a press elsewhere")
            wait_for(lambda: on_screen(s, SELECTED, "sel-none") < 50, 5, "nothing lit")
            b.ptr.click(*pick)
            says('now "DELTA ECHO" Range 0 1 forward', "what the script selected")
            wait_for(lambda: on_screen(s, SELECTED, "sel-pick") > 400, 5, "what the script selected, lit")

            # In a frame: its own text, and its own scripts told; however far the drag goes.
            line3 = pick[1] + 30 + 20 + 18
            b.ptr.drag(at(0) + 1, line3, int(ch * 4), 0)
            says('frame "golf" Range 0 4 forward', "a word in the frame dragged over")
            wait_for(lambda: 100 < on_screen(s, SELECTED, "sel-frame") < 77 * 40, 5, "just that lit")
            b.ptr.drag(at(10), line3, int(-ch * 10), line1 - line3)
            says('frame "golf hotel" Range 10 0 backward', "a drag out of the frame, up over the page")
            b.key(30, ctrl=True)
            says('frame "golf hotel" Range 0 10 forward', "Ctrl+A in the frame")
            b.ptr.drag(at(6) + 2, line3 + 80, int(ch * 6), 0)
            says('blank "juliet" Range 6 12 forward', "a word in the frame the page filled")
            check('frame "" None 0 0 none' in said()[-8:], f"the other frame isn't told its text isn't selected now: {said()[-8:]}")
            b.ptr.click(at(40), pick[1])
            says('blank "" None 0 0 none', "a press in the page")
            b.key(30, ctrl=True)
            says('now "alpha bravo charlie\\n\\nDELTA ECHO\\n\\nkilo lima mike november" Range 0 24 forward', "Ctrl+A in the page: not the frame's, and a paragraph of three lines as one")
            b.key(49, "n")
            wait_for(lambda: "no more" in s.read_log("browser"), 5, "the page's own key")
            b.ptr.drag(at(0) + 1, line1, int(ch * 5), 0)
            says('now "" None 0 0 none', "a drag on a page that won't have selecting: what was selected let go of, and no more")
            check(on_screen(s, SELECTED, "sel-refused") < 50, "text is lit though the page refused it")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_editor(work):
    """An editable box on a page (contenteditable): a press puts the caret there, by the mouse and by
    Shift with the arrows, Home and End text's selected in it and never out of it, and the page's
    scripts are told; a script's focus and collapse put the caret too. In a frame as in the page."""
    PINK, SELECTED, INK, PUT = (230, 60, 160), (173, 214, 255), (180, 20, 20), (200, 240, 200)
    font = "font:32px/40px \"DejaVu Sans Mono\",monospace"
    say = ("const s = getSelection(), at = (n, o) => n ? (n.data ?? '<' + n.id + '>') + ':' + o : '-';"
           "const say = (w) => console.log('webed: ' + w + ' ' + JSON.stringify(String(s)) + ' ' + at(s.anchorNode, s.anchorOffset) + ' ' + at(s.focusNode, s.focusOffset));"
           "document.addEventListener('selectionchange', () => say('NAME'));")
    page = (f"<!doctype html><title>Editor</title><body style='margin:0;background:#fff;{font};color:#000'>"
            f"<div style='height:20px;background:rgb{PINK}'></div>"
            "<p style='margin:20px 40px'>before</p>"
            f"<div id=ed contenteditable style='margin:20px 40px;color:rgb{INK};outline:0'><div>alpha <b style='font-weight:400'>bravo</b> <a href=/gone style='color:inherit;text-decoration:none'>link</a></div>"
            "<div>so</div><div>charlie delta</div></div>"
            "<p style='margin:20px 40px'>after</p>"
            f"<div id=empty contenteditable style='margin:20px 40px;height:40px;color:rgb{INK};outline:0'></div>"
            f"<button id=put style='display:block;border:0;width:200px;height:40px;margin:20px 40px;background:rgb{PUT}'></button>"
            "<iframe src=/in style='display:block;border:0;width:700px;height:80px;margin:20px 40px'></iframe>"
            f"<div style='height:3000px'></div><script>{say.replace('NAME', 'now')}"
            "const $ = (id) => document.getElementById(id), ed = $('ed');"
            "for (const t of ['focus', 'blur']) ed.addEventListener(t, () => console.log('webed: ' + t + ' ' + (document.activeElement === ed)));"
            "addEventListener('scroll', () => console.log('webed: scrolled'));"
            "$('put').onclick = () => { ed.focus(); say('focused'); s.collapse(ed.lastChild.firstChild, 7); say('put'); };"
            "console.log('webed: editable ' + ed.isContentEditable + ' ' + document.body.isContentEditable);</script>").encode()
    inner = (f"<!doctype html><body contenteditable style='margin:0;{font};color:rgb{INK};outline:0'><div>golf hotel</div><div>india</div><script>{say.replace('NAME', 'frame')}</script>").encode()
    site = FakeWebServer(extra={"/ed": ("text/html", page), "/in": ("text/html", inner)})
    LEFT, RIGHT, UP, DOWN, HOME, END, A = 105, 106, 103, 108, 102, 107, 30
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-editor") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/ed")
            wait_for(lambda: on_screen(s, PINK, "ed0") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)

            def shot(name):
                on_screen(s, INK, name)
                parts = open(os.path.join(s.logs, name + ".ppm"), "rb").read().split(b"\n", 3)
                return int(parts[1].split()[0]), parts[3]
            w, px = shot("ed0")
            first = next(i for i in range(0, len(px) - 2, 3) if all(abs(px[i + k] - PINK[k]) < 10 for k in range(3))) // 3
            left, top = first % w, first // w
            ch = 32 * 0.602                                      # (DejaVu Sans Mono's advance)
            col = lambda c: int(left + 40 + c * ch)
            row = lambda n: top + 20 + 20 + 40 + 20 + 40 * n + 20            # the editor's lines' middles
            empty, put, framed = row(3) + 20 + 40 + 20, row(3) + 20 + 40 + 20 + 40 + 20, row(3) + 20 + 40 + 20 + 40 + 20 + 40 + 20

            def carets():
                """Where there's an upright line of the editors' colour taller than any letter: (column, line's middle)."""
                w, px = shot("ed-caret")
                out = []
                for mid in [row(n) for n in range(3)] + [empty, framed, framed + 40]:
                    for x in range(left + 38, left + 740):
                        if abs(px[(mid * w + x) * 3] - INK[0]) >= 12: continue
                        ink = sum(all(abs(px[(y * w + x) * 3 + k] - INK[k]) < 12 for k in range(3)) for y in range(mid - 20, mid + 20))
                        if ink >= 32: out.append((x, mid))
                return out
            def caret_at(c, mid, why):
                wait_for(lambda: len(carets()) == 1 and abs(carets()[0][0] - col(c)) <= 2 and carets()[0][1] == mid, 5,
                         f"{why}: a caret at {(col(c), mid)}, not {carets()}")
            said = lambda: re.findall(r"webed: ([^\n]*)", s.read_log("browser"))
            says = lambda want, why: wait_for(lambda: said()[-1:] == [want], 5, f"{why}: said {said()[-3:]}, not {want}")
            check(said() == ["editable true false"], f"what's editable: {said()}")
            check(not carets(), "a caret before there was a press")

            b.ptr.click(col(3), row(0))
            says('now "" alpha :3 alpha :3', "a press in the text")
            check("focus true" in said(), f"the box hears it has the keyboard: {said()}")
            caret_at(3, row(0), "a press in the text")
            b.key(RIGHT, shift=True)
            says('now "h" alpha :3 alpha :4', "Shift and an arrow")
            check(not carets(), "a caret beside what's selected")
            for _ in range(3): b.key(RIGHT, shift=True)
            says('now "ha b" alpha :3 bravo:1', "on into the bold, no step lost where they meet")
            b.key(LEFT)
            says('now "" alpha :3 alpha :3', "an arrow alone: to the start of it")
            b.key(END, shift=True)
            says('now "ha bravo link" alpha :3 link:4', "Shift and End")
            b.key(DOWN)
            says('now "" so:2 so:2', "Down, onto a short line")
            caret_at(2, row(1), "a short line")
            b.key(DOWN)
            says('now "" charlie delta:13 charlie delta:13', "and on, as far along as it was")
            b.key(DOWN, shift=True)
            b.key(RIGHT, shift=True)
            says('now "" charlie delta:13 charlie delta:13', "past the end there's nothing: not what's after the box")
            b.key(HOME, ctrl=True)
            says('now "" alpha :0 alpha :0', "Ctrl+Home")
            b.key(LEFT)
            caret_at(0, row(0), "the start")
            b.key(A, ctrl=True)
            says('now "alpha bravo link\\nso\\ncharlie delta" alpha :0 charlie delta:13', "Ctrl+A: the box's text alone")
            wait_for(lambda: on_screen(s, SELECTED, "ed-all") > 1500, 5, "all of it lit")

            b.ptr.drag(col(8) + 2, row(2), int(ch * 9), 90)              # down out of the box, over "after"
            says('now "delta" charlie delta:8 charlie delta:13', "a drag out of the box")
            b.ptr.click(col(13) + 2, row(0))
            says('now "" link:1 link:1', "a press on a link in it: the caret, not the link's page")
            check(not any("/gone" in str(r) for r in site.requests), "the link was followed")
            b.key(57, " ")
            time.sleep(0.5 * base.TIME_SCALE)
            check("scrolled" not in said(), "Space in the box scrolled the page")

            b.ptr.click(col(20), empty)
            says('now "" <empty>:0 <empty>:0', "an empty box")
            check("blur false" in said(), f"the first box hears it's left: {said()[-4:]}")
            caret_at(0, empty, "an empty box")
            b.ptr.click(col(2), put)
            wait_for(lambda: said()[-1:] == ['now "" charlie delta:7 charlie delta:7'], 5, f"the script's caret: {said()[-4:]}")
            check(any(w.startswith('focused "" alpha :0 alpha :0') for w in said()), f"focus() alone: the start: {said()[-5:]}")
            caret_at(7, row(2), "where the script put it")
            b.ptr.click(col(2), top + 60)
            wait_for(lambda: not carets(), 5, "no caret once the box is left")

            b.ptr.click(col(4), framed)
            says('frame "" golf hotel:4 golf hotel:4', "in a frame whose page is all editable")
            caret_at(4, framed, "in a frame")
            b.key(DOWN, shift=True)
            says('frame " hotel\\nindi" golf hotel:4 india:4', "Shift and Down in a frame")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_typing(work):
    """What's typed in an editable box goes in at the caret, by real keys: letters and spaces, Enter,
    Backspace, over what's selected, Ctrl+Z and Ctrl+Y, cut and pasted, Korean by the input method;
    the caret's on a blank line too, and what's typed below the window's end is brought into view."""
    PINK, INK = (230, 60, 160), (180, 20, 20)
    page = (f"<!doctype html><title>Typing</title><body style='margin:0;background:#fff;font:32px/40px \"DejaVu Sans Mono\",monospace'>"
            f"<div style='height:20px;background:rgb{PINK}'></div>"
            f"<div id=ed contenteditable style='margin:20px 40px;min-height:40px;color:rgb{INK};outline:0'></div>"
            "<iframe src=/in style='display:block;border:0;width:700px;height:80px;margin:20px 40px'></iframe><div style='height:2000px'></div>"
            "<script>const ed = document.getElementById('ed'), s = getSelection();"
            "ed.addEventListener('input', (e) => console.log('webtype: ' + ed.innerHTML.replace(/&nbsp;/g, '~') + ' @' + s.focusOffset));"
            "addEventListener('scroll', () => console.log('webtype: scrolled ' + (scrollY > 0)));</script>").encode()
    # (Its page writes itself what's a digit: an editor that keeps its own text does so.)
    inner = (f"<!doctype html><body contenteditable style='margin:0;font:32px/40px \"DejaVu Sans Mono\",monospace;color:rgb{INK};outline:0'><p style='margin:0'>in it</p><script>const s = getSelection();"
             "document.body.addEventListener('beforeinput', (e) => { if (!/[0-9]/.test(e.data)) return; e.preventDefault(); s.focusNode.data += '#'; s.collapse(s.focusNode, s.focusNode.data.length); console.log('webtype: own ' + document.body.firstChild.outerHTML); });"
             "document.body.addEventListener('input', (e) => console.log('webtype: frame ' + document.body.firstChild.innerHTML.replace(/&nbsp;/g, '~')));</script>").encode()
    site = FakeWebServer(extra={"/ty": ("text/html", page), "/in": ("text/html", inner)})
    LEFT, HOME, END, ENTER, BACK, HANGUL = 105, 102, 107, 28, 14, 122
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-typing") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/ty")
            wait_for(lambda: on_screen(s, PINK, "ty0") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            parts = open(os.path.join(s.logs, "ty0.ppm"), "rb").read().split(b"\n", 3)
            w, px = int(parts[1].split()[0]), parts[3]
            first = next(i for i in range(0, len(px) - 2, 3) if all(abs(px[i + k] - PINK[k]) < 10 for k in range(3))) // 3
            left, top = first % w, first // w
            said = lambda: re.findall(r"webtype: ([^\n]*)", s.read_log("browser"))
            says = lambda want, why: wait_for(lambda: said()[-1:] == [want], 5, f"{why}: said {said()[-3:]}, not {want}")
            def caret(line):
                """How far along that line there's a caret (none: None)."""
                on_screen(s, INK, "ty-caret")
                px = open(os.path.join(s.logs, "ty-caret.ppm"), "rb").read().split(b"\n", 3)[3]
                mid = top + 40 + 40 * line + 20
                for x in range(left + 38, left + 700):
                    if abs(px[(mid * w + x) * 3] - INK[0]) < 12 and sum(all(abs(px[(y * w + x) * 3 + k] - INK[k]) < 12 for k in range(3)) for y in range(mid - 20, mid + 20)) >= 32:
                        return x - left - 40
                return None

            b.ptr.click(left + 500, top + 120)
            b.type("s x")
            says("frame in its x", "in a frame")
            b.type("7")
            says("own <p style=\"margin:0\">in its x#</p>", "what the page does itself is done once")
            b.key(BACK)
            says("frame in its x", "and goes on from there")
            b.ptr.click(left + 300, top + 60)
            b.type("ab c")
            says("ab c @4", "letters and a space")
            b.key(ENTER)
            says("ab c<div><br></div> @0", "Enter")
            wait_for(lambda: caret(1) is not None and caret(1) <= 2, 5, "the caret on the blank line")
            b.key(ENTER)
            b.type("de")
            says("ab c<div><br></div><div>de</div> @2", "past a blank line")
            b.key(BACK)
            says("ab c<div><br></div><div>d</div> @1", "Backspace")
            b.key(LEFT)
            b.key(BACK)
            says("ab c<div>d</div> @0", "Backspace at a line's start: joined to the blank one")
            b.key(HOME, ctrl=True)
            b.key(END, shift=True)
            b.key(45, ctrl=True)
            says("<br><div>d</div> @0", "the first line cut")
            b.key(107, ctrl=True)
            b.key(47, ctrl=True)
            says("<br><div>dab c</div> @5", "and pasted at the end")
            b.key(44, ctrl=True)
            says("<br><div>d</div> @1", "Ctrl+Z")
            b.key(44, ctrl=True, shift=True)
            says("<br><div>dab c</div> @5", "Ctrl+Shift+Z")
            b.key(30, ctrl=True)
            b.type("x")
            says("x @1", "over all of it")
            b.key(HANGUL)
            b.type("gksrmf")
            b.key(HANGUL)                                       # (back: finishes 글)
            says("x한글 @3", "Korean")
            b.key(BACK)
            says("x한 @2", "a syllable taken back")
            for _ in range(22): b.key(ENTER, held=0.02)
            wait_for(lambda: "scrolled true" in said(), 5, "the page goes down with the caret")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_korean_composing(work):
    """Korean is seen as it's put together, letter by letter, not only when the next syllable begins: in a page's
    field, whose scripts hear of it as it goes, and in an editable box, whose page has it once it's finished."""
    PINK, INK = (230, 60, 160), (180, 20, 20)
    font = "font:32px/40px \"DejaVu Sans Mono\",monospace"
    page = (f"<!doctype html><title>Putting</title><meta charset=utf-8><body style='margin:0;background:#fff'>"
            f"<div style='height:20px;background:rgb{PINK}'></div>"
            f"<input id=i style='display:block;box-sizing:border-box;border:0;outline:0;padding:0;margin:20px 40px;width:600px;height:40px;{font};color:rgb{INK}'>"
            f"<input id=two maxlength=2 style='display:block;box-sizing:border-box;border:0;outline:0;padding:0;margin:20px 40px;width:600px;height:40px;{font};color:rgb{INK}'>"
            f"<div id=ed contenteditable style='margin:20px 40px;min-height:40px;outline:0;{font};color:rgb{INK}'></div>"
            "<script>const say = (...w) => console.log('webhan: ' + w.join(' '));"
            "for (const f of [document.getElementById('i'), document.getElementById('two')]) {"
            "  f.addEventListener('input', (e) => say(f.id, f.value, e.inputType === 'insertCompositionText' ? 'going' : e.inputType));"
            "  f.addEventListener('compositionend', (e) => say(f.id, 'done', e.data, f.value)); }"
            "const ed = document.getElementById('ed'); ed.addEventListener('input', () => say('ed', ed.textContent));</script>").encode()
    # Pages that have a hand in it: one that writes the value back, in front of it a mark; one that goes on to
    # the next field half way; one that takes its field away; one that sends with Enter.
    field = f"display:block;box-sizing:border-box;border:0;outline:0;padding:0;margin:20px 40px;width:600px;height:40px;{font};color:rgb{INK}"
    hand = (f"<!doctype html><title>Hand</title><meta charset=utf-8><body style='margin:0;background:#fff'><div style='height:20px;background:rgb{PINK}'></div>"
            + "".join(f"<input id={i} style='{field}'>" for i in ("mark", "on", "next", "gone", "send")) +
            "<script>const say = (...w) => console.log('webhan: ' + w.join(' ')), $ = (i) => document.getElementById(i);"
            "$('mark').addEventListener('input', (e) => { e.target.value = '>' + e.target.value.replace('>', ''); });"
            "$('on').addEventListener('input', (e) => { if (e.target.value === '하') $('next').focus(); });"
            "$('gone').addEventListener('input', (e) => { if (e.target.value === '하') e.target.remove(); });"
            "$('send').addEventListener('keydown', (e) => { if (e.key === 'Enter') { say('sent', e.target.value, e.isComposing); e.target.value = ''; } });"
            "for (const f of document.querySelectorAll('input')) {"
            "  f.addEventListener('input', (e) => say(f.id, f.value));"
            "  f.addEventListener('compositionend', (e) => say(f.id, 'done', e.data));"
            "  f.addEventListener('blur', (e) => say(f.id, 'left')); }</script>").encode()
    site = FakeWebServer(extra={"/han": ("text/html", page), "/hand": ("text/html", hand)})
    BACK, LEFT, HANGUL = 14, 105, 122
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-korean-composing") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/han")
            wait_for(lambda: on_screen(s, PINK, "han0") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            parts = open(os.path.join(s.logs, "han0.ppm"), "rb").read().split(b"\n", 3)
            w, px = int(parts[1].split()[0]), parts[3]
            first = next(i for i in range(0, len(px) - 2, 3) if all(abs(px[i + k] - PINK[k]) < 10 for k in range(3))) // 3
            left, top = first % w, first // w
            said = lambda: re.findall(r"webhan: ([^\n]*)", s.read_log("browser"))

            def types(letters, want, why):
                n = len(said())
                if letters: b.type(letters)
                wait_for(lambda: said()[n:] == want, 5, f"{why}: said {said()[n:]}, not {want}")

            def ink(line):
                """How much is written on that line."""
                on_screen(s, INK, "han-ink")
                px = open(os.path.join(s.logs, "han-ink.ppm"), "rb").read().split(b"\n", 3)[3]
                return sum(abs(px[(y * w + x) * 3] - INK[0]) < 40 and px[(y * w + x) * 3 + 1] < 90
                           for y in range(top + 40 + 60 * line, top + 80 + 60 * line) for x in range(left + 44, left + 400))

            b.ptr.click(left + 300, top + 60)
            b.key(HANGUL)
            types("g", ["i ㅎ going"], "the first letter")
            wait_for(lambda: ink(0) > 40, 5, "the first letter to be seen")
            types("ks", ["i 하 going", "i 한 going"], "a syllable")
            types("r", ["i done 한 한", "i 한ㄱ going"], "the next begun")
            types("mf", ["i 한그 going", "i 한글 going"], "and put together")
            n = len(said())
            b.key(BACK)
            wait_for(lambda: said()[n:] == ["i 한그 going"], 5, f"a letter taken back: {said()[n:]}")
            types("f ", ["i 한글 going", "i done 글 한글", "i 한글  insertText"], "a space finishes it")
            types("r", ["i 한글 ㄱ going"], "one more")
            n = len(said())
            b.key(BACK)
            wait_for(lambda: said()[n:] == ["i 한글  going", "i done  한글 "], 5, f"and none after all: {said()[n:]}")
            n = len(said())
            b.type("r")
            b.ptr.click(left + 300, top + 120)                  # to the other field: it's finished where it was
            wait_for(lambda: said()[n:] == ["i 한글 ㄱ going", "i done ㄱ 한글 ㄱ"], 5, f"finished by a click elsewhere: {said()[n:]}")

            n = len(said())
            b.type("gksrmfrk")                                   # (room for two)
            time.sleep(1.0 * base.TIME_SCALE)
            check([t for t in said()[n:] if t.startswith("two")] and all(len(t.split()[1 if "done" not in t else -1]) <= 2 for t in said()[n:]) and
                  [t for t in said()[n:] if "going" in t][-1].startswith("two 한글"), f"a field with room for two: {said()[n:]}")

            b.ptr.click(left + 300, top + 180)
            time.sleep(0.5 * base.TIME_SCALE)
            none = ink(2)
            n = len(said())
            b.type("gk")
            wait_for(lambda: ink(2) > none + 40, 5, "what's put together in the editable box to be seen")
            check(said()[n:] == [], f"the page was given half a syllable: {said()[n:]}")
            types("s ", ["ed 한", "ed 한\u00a0"], "finished by a space")
            one = ink(2)
            b.type("rm")
            wait_for(lambda: ink(2) > one + 40, 5, "the second to be seen, after the first")
            types("f ", ["ed 한 글", "ed 한 글\u00a0"], "and finished")

            b.ptr.click(left + 300, top + 60)                    # undone: all that was typed at one go
            b.key(30, "a", ctrl=True)
            types("gksrmf", ["i ㅎ going", "i 하 going", "i 한 going", "i done 한 한", "i 한ㄱ going", "i 한그 going", "i 한글 going"], "over what was there")
            n = len(said())
            b.key(44, "z", ctrl=True)
            wait_for(lambda: said()[n:] == ["i done 글 한글", "i 한글 ㄱ historyUndo"], 5, f"Ctrl+Z: {said()[n:]}")
            types("rk", ["i ㄱ going", "i 가 going"], "over it again")   # (selected, as it was)
            n = len(said())
            b.key(1)                                              # Esc leaves the field: finished, once
            wait_for(lambda: said()[n:] == ["i done 가 가"], 5, f"Esc: {said()[n:]}")

            b.press(f"http://127.0.0.1:{site.port}/han")
            b.key(HANGUL)
            b.key(30, "a", ctrl=True)
            b.type(f"http://127.0.0.1:{site.port}/hand")
            b.enter()
            wait_for(lambda: "/hand" in site.requests, 10, "the second page")
            time.sleep(1.5 * base.TIME_SCALE)
            b.ptr.click(left + 300, top + 60)
            b.key(HANGUL)
            types("gksrk", ["mark >ㅎ", "mark >하", "mark >한", "mark done 한", "mark >한ㄱ", "mark >한가"], "a value its page writes back")
            b.ptr.click(left + 300, top + 120)
            wait_for(lambda: said()[-2:] == ["mark done 가", "mark left"], 5, f"left for the next: {said()[-4:]}")
            types("gk", ["on ㅎ", "on done 하", "on left", "on 하"], "its page goes on to the next half way")
            types("sk", ["next ㄴ", "next 나"], "typed on in that")
            b.ptr.click(left + 300, top + 240)
            wait_for(lambda: said()[-2:] == ["next done 나", "next left"], 5, f"left for the one after: {said()[-4:]}")
            n = len(said())
            b.type("gksrk")                                       # (it's taken away at 하)
            time.sleep(1.0 * base.TIME_SCALE)
            check(said()[n:n + 2] == ["gone ㅎ", "gone 하"], f"a field that's taken away: {said()[n:]}")
            b.ptr.click(left + 300, top + 240)                    # (the last one's in its place)
            time.sleep(0.5 * base.TIME_SCALE)
            n = len(said())
            b.type("gks")
            b.enter()
            wait_for(lambda: said()[n:] == ["send ㅎ", "send 하", "send 한", "send done 한", "sent 한 false"], 5, f"sent once, whole: {said()[n:]}")
            types("r", ["send ㄱ"], "and typed on")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_editor_bar(work):
    """An editor with a bar over it, as webmail has: its buttons (execCommand) and Ctrl+B, I and U mark
    what's selected, as the page's styles then show it, and say what's on; a list, a link, colours;
    and an older one, a blank frame its page makes and turns designMode on in."""
    PINK, INK, BOLD, LIST = (230, 60, 160), (180, 20, 20), (240, 220, 160), (200, 240, 200)
    page = (f"<!doctype html><title>Bar</title><body style='margin:0;background:#fff;font:32px/40px \"DejaVu Sans Mono\",monospace'>"
            f"<div style='height:20px;background:rgb{PINK}'></div>"
            f"<button id=bold style='display:block;border:0;width:200px;height:40px;margin:20px 40px;background:rgb{BOLD}'></button>"
            f"<button id=list style='display:block;border:0;width:200px;height:40px;margin:20px 40px;background:rgb{LIST}'></button>"
            f"<div id=ed contenteditable style='margin:20px 40px;color:rgb{INK};outline:0'><div>alpha bravo</div></div>"
            "<iframe id=old style='display:block;border:0;width:700px;height:80px;margin:20px 40px'></iframe>"
            "<script>const $ = (id) => document.getElementById(id), ed = $('ed'), s = getSelection();"
            "const say = (w, el = ed) => console.log('webbar: ' + w + ' ' + el.innerHTML.replace(/&nbsp;/g, '~'));"
            "ed.addEventListener('input', (e) => say(e.inputType));"
            "for (const [id, c] of [['bold', 'bold'], ['list', 'insertUnorderedList']]) { $(id).onmousedown = (e) => e.preventDefault();"
            "  $(id).onclick = () => { document.execCommand(c); console.log('webbar: ' + c + ' ' + document.queryCommandState(c) + ' [' + s + ']'); }; }"
            "const d = $('old').contentDocument; d.designMode = 'on'; d.body.style.cssText = 'margin:0;font:32px/40px \"DejaVu Sans Mono\",monospace'; d.body.innerHTML = '<div>old</div>';"
            "d.addEventListener('input', () => say('old ' + d.designMode, d.body));</script>").encode()
    site = FakeWebServer(extra={"/bar": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-editor-bar") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/bar")
            wait_for(lambda: on_screen(s, PINK, "bar0") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            bold, listed = centre_of(s, BOLD, "bar-bold"), centre_of(s, LIST, "bar-list")
            left, line, ch = bold[0] - 100, listed[1] + 60, 32 * 0.602
            said = lambda: re.findall(r"webbar: ([^\n]*)", s.read_log("browser"))
            says = lambda want, why: wait_for(lambda: said()[-len(want):] == want, 5, f"{why}: said {said()[-3:]}, not {want}")
            ink = lambda: on_screen(s, INK, "bar-ink")

            for _ in range(2): b.ptr.click(int(left + 2 * ch), line)                    # a word, by two presses
            thin = ink()
            b.ptr.click(*bold)
            says(["formatBold <div><b>alpha</b> bravo</div>", "bold true [alpha]"], "its button, what's selected still so")
            b.ptr.click(*bold)
            says(["formatBold <div>alpha bravo</div>", "bold false [alpha]"], "and off")
            b.key(48, ctrl=True)
            says(["formatBold <div><b>alpha</b> bravo</div>"], "Ctrl+B")
            b.key(107)
            b.key(48, ctrl=True)
            b.key(23, ctrl=True)
            b.type("x")
            says(["insertText <div><b>alpha</b> bravo<b><i>x</i></b></div>"], "Ctrl+B and Ctrl+I with nothing selected: what's typed next")
            wait_for(lambda: ink() > thin, 5, "bolder on the screen")
            b.key(44, ctrl=True)
            says(["historyUndo <div><b>alpha</b> bravo</div>"], "undone")
            b.ptr.click(*listed)
            says(["insertUnorderedList <ul><li><b>alpha</b> bravo</li></ul>", "insertUnorderedList true []"], "a list")

            b.key(44, ctrl=True)                                # (undone: the frame's where it was)
            says(["historyUndo <div><b>alpha</b> bravo</div>"], "the list undone")
            time.sleep(0.5 * base.TIME_SCALE)
            b.ptr.click(int(left + 300), line + 20 + 20 + 20)
            b.type("er")
            says(["old on <div>older</div>"], "in a blank frame with designMode on")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_shortcuts(work):
    """The Browser's shortcuts are the page's first: what it keeps (preventDefault) the Browser leaves,
    what it doesn't use the Browser does, and it's told once. A new tab and the address field's own
    keys aren't the page's; Ctrl+U underlines where one writes, and shows the source elsewhere."""
    PINK, KEEP, FRAME = (230, 60, 160), (200, 240, 200), (120, 20, 160)   # (none of the desktop's icons')
    page = (f"<!doctype html><title>Keys</title><body style='margin:0;background:#fff;font:32px/40px monospace'>"
            f"<div style='height:20px;background:rgb{PINK}'></div>"
            f"<button id=keep style='display:block;border:0;width:200px;height:40px;margin:20px 40px;background:rgb{KEEP}'></button>"
            "<div id=ed contenteditable style='margin:20px 40px;outline:0'>word</div>"
            "<script>let keep = true; const log = (w) => console.log('webkeys: ' + w), ed = document.getElementById('ed');"
            "addEventListener('keydown', (e) => { if (e.key === 'Control' || e.key === 'Shift' || e.key === 'Alt') return;"
            "  if (e.code === 'KeyY') location.reload(); log((keep ? 'kept ' : 'heard ') + (e.ctrlKey ? 'Ctrl+' : '') + e.code); if (keep && document.activeElement !== ed) e.preventDefault(); });"
            "document.getElementById('keep').onclick = () => { keep = !keep; log(keep ? 'keeps' : 'leaves'); };"
            "ed.addEventListener('input', (e) => log(e.inputType));"
            "addEventListener('message', () => { document.querySelector('iframe').remove(); log('taken out'); });</script>"
            # A frame that has itself taken out of the page as it hears of a key.
            f"<iframe style='border:0;width:200px;height:60px;margin:20px 40px' srcdoc=\"<body style='margin:0;background:rgb{FRAME}'><script>"
            "addEventListener('keydown', (e) => { if (e.key === 'Control') return; parent.postMessage('done', '*');"
            " console.log('webkeys: gone at ' + e.code); e.preventDefault(); });</script>\"></iframe>").encode()
    site = FakeWebServer(extra={"/keys": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-shortcuts") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/keys")
            wait_for(lambda: on_screen(s, PINK, "keys0") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            keep = centre_of(s, KEEP, "keys-keep")
            said = lambda: re.findall(r"webkeys: ([^\n]*)", s.read_log("browser"))
            asked = lambda: site.requests.count("/keys")
            history = lambda: any(t.strip() == "History" for t in b.texts())
            H, F, R, L, T, U, F5 = 35, 33, 19, 38, 20, 22, 63

            def press(code, want, **mods):
                """A key, and all that the page says of it."""
                n = len(said())
                b.key(code, **mods)
                wait_for(lambda: len(said()) >= n + len(want), 5, f"{want}: said {said()[n:]}")
                time.sleep(0.4 * base.TIME_SCALE)            # (told twice, or something more)
                check(said()[n:] == want, f"the page said {said()[n:]}, not {want}")

            # Kept by the page: nothing of the Browser's comes of them.
            loads = asked()
            press(H, ["kept Ctrl+KeyH"], ctrl=True)
            check(not history(), "Ctrl+H, which the page kept, opened History")
            press(F, ["kept Ctrl+KeyF"], ctrl=True)
            press(R, ["kept Ctrl+KeyR"], ctrl=True)
            press(F5, ["kept F5"])
            check(asked() == loads, "a key the page kept loaded it again")

            # Left by it: told once, and the Browser's.
            b.ptr.click(*keep)
            wait_for(lambda: said()[-1] == "leaves", 5, "the page to leave them")
            press(H, ["heard Ctrl+KeyH"], ctrl=True)
            wait_for(history, 5, "History")
            b.key(H, ctrl=True)                               # (open, its keys are the Browser's: it closes)
            wait_for(lambda: not history(), 5, "History to close")
            check(said()[-1] == "heard Ctrl+KeyH" and said().count("heard Ctrl+KeyH") == 1, f"the page heard the list's key: {said()[-3:]}")
            b.ptr.click(*keep)
            wait_for(lambda: said()[-1] == "keeps", 5, "the page to keep them again")

            # In the address field: not the page's, though it keeps all it hears.
            n = len(said())
            b.press(lambda t: t.strip().endswith("/keys"))
            b.key(H, ctrl=True)
            wait_for(history, 5, "History, from the address field")
            check(len(said()) == n, f"the page heard what's typed in the address field: {said()[n:]}")
            b.key(H, ctrl=True)
            wait_for(lambda: not history(), 5, "History to close")

            # Writing: Ctrl+U underlines, and no source is opened.
            b.ptr.click(keep[0], keep[1] + 60)
            b.key(30, ctrl=True)
            tabs = len(session_pids("browser", exact=True))
            n = len(said())
            b.key(U, ctrl=True)
            wait_for(lambda: "formatUnderline" in said()[n:], 5, f"Ctrl+U to underline: {said()[n:]}")
            time.sleep(1.0 * base.TIME_SCALE)
            check(len(session_pids("browser", exact=True)) == tabs, "Ctrl+U opened the source while writing")

            # Gone while it hears of the key: a frame, and the page itself.
            Y = 21
            b.ptr.click(*centre_of(s, FRAME, "keys-frame"))
            press(H, ["gone at KeyH", "taken out"], ctrl=True)
            check(not history(), "Ctrl+H, which the frame kept, opened History")
            check(on_screen(s, FRAME, "keys-gone") == 0, "the frame is still there")
            b.ptr.click(*centre_of(s, PINK, "keys-top"))
            loads = asked()
            press(Y, ["kept Ctrl+KeyY"], ctrl=True)
            wait_for(lambda: asked() == loads + 1, 5, "the page to load itself again")
            wait_for(lambda: on_screen(s, FRAME, "keys-again") > 1000, 10, "the frame again")
            time.sleep(0.5 * base.TIME_SCALE)
            press(H, ["kept Ctrl+KeyH"], ctrl=True)
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_keeps_storage(work):
    """What a site keeps with localStorage is there after the Browser is closed, and after the
    whole desktop is: for that address alone, in a file only the user can read. Not
    sessionStorage; and gone once cookies are cleared."""
    page = (b"<!doctype html><title>Kept</title><body><script>const q = location.search; if ((localStorage.seen || '').includes(q)) throw 0; localStorage.seen = (localStorage.seen || '') + q; const n = Number(localStorage.visits || 0) + 1; localStorage.visits = n;"
            b"if (n === 1) localStorage.setItem('name', '\\uAC00\\uB098');"
            b"console.log('kept: ' + n + ' ' + (localStorage.name === '\\uAC00\\uB098') + ' ' + sessionStorage.length + ' ' + localStorage.length); sessionStorage.s = 1;</script>")
    site = FakeWebServer(extra={f"/kept?{c}": ("text/html", page) for c in "abcdefgh"})
    said = lambda s, name: re.findall(r"kept: ([^\n]*)", s.read_log(name))
    visits = iter("abcdefgh")   # (each its own address: the last tabs are opened again beside a new one, and aren't counted)
    def visit(s, host, want):
        p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://{host}:{site.port}/kept?{next(visits)}"])
        try:
            wait_for(lambda: said(s, "xwebview"), 30, "the page's script")
            check(said(s, "xwebview")[-1] == want, f"{host}: {said(s, 'xwebview')}, not {want}")
        finally:
            p.terminate()
            p.wait(timeout=10)
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-keeps-storage") as s:
            s.shell()
            folder = data_of(s.home, "desktop", "site-storage")
            visit(s, "localhost", "1 true 0 3")
            visit(s, "localhost", "2 true 0 3")
            visit(s, "127.0.0.1", "1 true 0 3")                                  # another site: its own
            mine = os.path.join(folder, f"http~localhost~{site.port}")
            wait_for(lambda: os.path.exists(mine), 5, "the file")
            check(oct(os.stat(mine).st_mode & 0o777) == "0o600" and oct(os.stat(folder).st_mode & 0o777) == "0o700", "others may read what's kept")
            check(sorted(os.listdir(folder)) == sorted([f"http~localhost~{site.port}", f"http~127.0.0.1~{site.port}"]), f"files: {os.listdir(folder)}")
            time.sleep(2 * base.TIME_SCALE)                                      # (what changed within the second is written by then)
            saved = {n: open(os.path.join(folder, n), "rb").read() for n in os.listdir(folder)}
        with Session(work, "web-keeps-storage-2") as s:
            folder = data_of(s.home, "desktop", "site-storage")
            if not os.path.isdir(folder) or not os.listdir(folder):              # (a home of its own: the first's files, put there)
                os.makedirs(folder, mode=0o700, exist_ok=True)
                for n, b in saved.items():
                    with open(os.path.join(folder, n), "wb") as f: f.write(b)
            s.shell()
            visit(s, "localhost", "3 true 0 3")
            b = MouseDriver(s, "browser", f"http://localhost:{site.port}/kept?{next(visits)}")
            wait_for(lambda: said(s, "browser"), 30, "the page in the Browser")
            check(said(s, "browser")[-1] == "4 true 0 3", f"in the Browser: {said(s, 'browser')}")
            b.press("⋮")
            b.press("Favourites")
            menu_gone(b)
            b.press("Settings")
            b.press("Clear cookies")
            wait_for(lambda: any("clears what sites saved" in t for t in b.texts()), 5, "being asked again")
            check(sorted(os.listdir(folder)) == sorted(saved), "cleared at the first press")
            b.press("Clear cookies")
            wait_for(lambda: "[settings] cookies cleared" in s.read_log("browser"), 10, "cookies to be cleared")
            check(os.listdir(folder) == [], f"left after clearing: {os.listdir(folder)}")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_database(work):
    """What a site keeps with IndexedDB is there after its page is closed, and what a transaction
    that was given up did isn't; two pages of a site share it, and another address has its own.
    In a file only the user can read; gone once cookies are cleared."""
    page = (b"<!doctype html><title>Kept</title><body><script>const q = location.search; if ((localStorage.seen || '').includes(q)) throw 0; localStorage.seen = (localStorage.seen || '') + q; const no = (e) => console.log('db: failed ' + e);"
            b"const r = indexedDB.open('notes', 2);"
            b"r.onupgradeneeded = (e) => { console.log('db: made from ' + e.oldVersion); r.result.createObjectStore('visits', { keyPath: 'id', autoIncrement: true }).createIndex('who', 'who'); };"
            b"r.onerror = () => no(r.error); r.onsuccess = () => { const db = r.result, t = db.transaction('visits', 'readwrite'), s = t.objectStore('visits');"
            b" s.add({ who: '\\uAC00', when: new Date(5), what: new Uint8Array([1, 2, 3]) }); t.onabort = () => no(t.error);"
            b" t.oncomplete = () => { const u = db.transaction('visits', 'readwrite'); u.objectStore('visits').add({ who: 'nobody' }).onsuccess = () => u.abort();"
            b"  u.onabort = () => { const q = db.transaction('visits').objectStore('visits').index('who').getAll('\\uAC00'), a = q.transaction.objectStore('visits').count();"
            b"   a.onsuccess = () => { const l = q.result.at(-1); console.log('db: ' + q.result.length + ' of ' + a.result + ', ' + l.id + ' ' + l.when.getTime() + ' ' + l.what.join('')); }; }; }; };</script>")
    site = FakeWebServer(extra={f"/db?{c}": ("text/html", page) for c in "abcdefgh"})
    said = lambda s, name: re.findall(r"db: ([^\n]*)", s.read_log(name))
    visits = iter("abcdefgh")   # (each its own address, as in web-keeps-storage)
    def visit(s, host, *want):
        p = s.start("xwebview", [os.path.join(base.OUT, "xwebview"), f"http://{host}:{site.port}/db?{next(visits)}"])
        wait_for(lambda: len(said(s, "xwebview")) >= len(want), 30, "the page's database")
        check(said(s, "xwebview") == list(want), f"{host}: {said(s, 'xwebview')}, not {want}")
        return p
    def close(p):
        p.terminate()
        p.wait(timeout=10)
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-database") as s:
            s.shell()
            folder = data_of(s.home, "desktop", "site-databases")
            close(visit(s, "localhost", "made from 0", "1 of 1, 1 5 123"))
            first = visit(s, "localhost", "2 of 2, 2 5 123")                     # (the number given up is given again)
            close(visit(s, "localhost", "3 of 3, 3 5 123"))                      # with the other still open
            close(first)
            close(visit(s, "127.0.0.1", "made from 0", "1 of 1, 1 5 123"))       # another site: its own
            names = [n for n in os.listdir(folder) if not n.endswith(("-wal", "-shm", "-journal"))]
            check(sorted(names) == sorted([f"http~localhost~{site.port}", f"http~127.0.0.1~{site.port}"]), f"files: {os.listdir(folder)}")
            check(all(os.stat(os.path.join(folder, n)).st_mode & 0o077 == 0 for n in os.listdir(folder)) and os.stat(folder).st_mode & 0o077 == 0, "others may read what's kept")
            b = MouseDriver(s, "browser", f"http://localhost:{site.port}/db?{next(visits)}")
            wait_for(lambda: said(s, "browser"), 30, "the page in the Browser")
            check(said(s, "browser") == ["4 of 4, 4 5 123"], f"in the Browser: {said(s, 'browser')}")
            b.press("⋮")
            b.press("Favourites")
            menu_gone(b)
            b.press("Settings")
            b.press("Clear cookies")
            wait_for(lambda: any("clears what sites saved" in t for t in b.texts()), 5, "being asked again")
            b.press("Clear cookies")
            wait_for(lambda: "[settings] cookies cleared" in s.read_log("browser"), 10, "cookies to be cleared")
            check(os.listdir(folder) == [], f"left after clearing: {os.listdir(folder)}")
            close(visit(s, "localhost", "made from 0", "1 of 1, 1 5 123"))
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_supports(work):
    """What a page asks with @supports, answered as this browser draws: a header that sticks and a
    gradient are used, and a part that only a newer browser would fade in is there from the start."""
    PINK, YES, SHOWN, HIDDEN, WRONG, RIGHT = (230, 60, 160), (40, 160, 90), (250, 120, 90), (90, 90, 240), (200, 30, 30), (120, 220, 140)
    page = (f"<!doctype html><title>Asks</title><style>body{{margin:0;background:#fff}}div{{height:60px;margin:0 0 20px}}"
            f".a{{background:rgb{HIDDEN}}}@supports (position:sticky) and (background:linear-gradient(red,red)) and (animation:x 1s){{.a{{background:linear-gradient(rgb{YES},rgb{YES})}}}}"
            f".b{{background:rgb{SHOWN}}}@supports (animation-timeline:view()){{.b{{opacity:0}}}}"
            f"input{{display:block;border:0;outline:0;width:300px;height:40px;background:rgb{RIGHT}}}input:invalid{{background:rgb{WRONG}}}</style>"
            f"<div style='height:20px;background:rgb{PINK}'></div><div class=a></div><div class=b></div><input id=i pattern='[0-9]{{4}}' value=12345>"
            "<script>console.log('asks: ' + CSS.supports('filter', 'blur(1px)') + ' ' + CSS.supports('(anchor-name: --a)'));"
            "navigator.permissions.query({ name: 'geolocation' }).then((s) => console.log('asks: ' + s.state));</script>").encode()
    site = FakeWebServer(extra={"/asks": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-supports") as s:
            s.shell()
            MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/asks")
            said = lambda: re.findall(r"asks: ([^\n]*)", s.read_log("browser"))
            wait_for(lambda: len(said()) >= 2, 20, "the page's script")
            check(said()[:2] == ["true false", "denied"], f"the page was told {said()}")
            wait_for(lambda: on_screen(s, YES, "supports0") > 8000, 10, "what's drawn here to be used")
            check(on_screen(s, SHOWN, "supports1") > 8000, "a part only a newer browser would show isn't there")
            check(on_screen(s, HIDDEN, "supports2") == 0, "the plainer one is there too")
            check(on_screen(s, WRONG, "supports3") > 2000 and on_screen(s, RIGHT, "supports4") == 0, "a field that doesn't follow its pattern isn't red")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_old_forms(work):
    """A form as older pages have it: its fields by their names, a list filled again by a script when
    another changes, and a field that's red while what's typed in it is wrong (:invalid), its note with it."""
    PINK, BAD, GOOD, NOTE = (230, 60, 160), (250, 120, 90), (120, 220, 140), (90, 90, 240)
    page = (f"<!doctype html><title>Form</title><style>input{{display:block;border:0;outline:0;width:300px;height:40px;margin:20px 40px;font:24px monospace}}"
            f"input:valid{{background:rgb{GOOD}}}input:invalid{{background:rgb{BAD}}}i{{display:none;width:100px;height:20px;margin-left:40px;background:rgb{NOTE}}}input:invalid + i{{display:block}}</style>"
            f"<body style='margin:0;background:#fff'><div style='height:20px;background:rgb{PINK}'></div>"
            "<form name=join><input name=email type=email required><i></i><select name=city><option value=s>Seoul<option value=b>Busan</select><select name=gu><option>-</select></form>"
            "<script>const f = document.join, fill = () => { const o = f.gu.options; o.length = 0;"
            " for (const g of { s: ['Jongno', 'Mapo', 'Guro'], b: ['Haeundae', 'Saha'] }[f.city.value]) o[o.length] = new Option(g, g.toLowerCase()); };"
            "f.city.onchange = fill; fill(); const say = (w) => console.log('webforms: ' + w + ' ' + f.gu.length + ' ' + f.gu.value + ' ' + f.gu[1].text);"
            "say('first'); f.city.value = 'b'; f.city.onchange(); f.gu.selectedIndex = 1; say('then');"
            "localStorage.joined = 'yes'; console.log('webforms: kept ' + localStorage.getItem('joined'));"
            "f.email.addEventListener('input', () => console.log('webforms: typed ' + f.elements.email.value + ' ' + f.checkValidity()));</script>").encode()
    site = FakeWebServer(extra={"/join": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-old-forms") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/join")
            said = lambda: re.findall(r"webforms: ([^\n]*)", s.read_log("browser"))
            wait_for(lambda: len(said()) >= 3, 20, "the page's script")
            check(said()[:3] == ["first 3 jongno Mapo", "then 2 saha Saha", "kept yes"], f"the page said {said()[:3]}")
            wait_for(lambda: on_screen(s, BAD, "forms0") > 2000, 10, "the empty field to be red")
            check(on_screen(s, NOTE, "forms-note") > 300 and on_screen(s, GOOD, "forms-none") == 0, "its note isn't there")
            b.ptr.click(*centre_of(s, BAD, "forms-field"))
            b.type("ab")                                                         # no address yet
            wait_for(lambda: said()[-1] == "typed ab false", 5, f"what's typed: {said()[-2:]}")
            check(on_screen(s, BAD, "forms-half") > 2000, "half an address isn't red")
            b.key(3, "@", shift=True)
            b.type("c")
            wait_for(lambda: said()[-1] == "typed ab@c true", 5, f"an address: {said()[-2:]}")
            wait_for(lambda: on_screen(s, GOOD, "forms-good") > 2000 and on_screen(s, BAD, "forms-good2") == 0, 5, "the field to be green")
            wait_for(lambda: on_screen(s, NOTE, "forms-gone") == 0, 5, "the note to go")
            b.key(14)
            wait_for(lambda: on_screen(s, BAD, "forms-again") > 2000 and on_screen(s, NOTE, "forms-again2") > 300, 5, "red again, with its note")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_word_keys(work):
    """On a page: Ctrl with the arrows, Backspace and Delete goes by words, in a field and in an
    editable box; a full field takes no more, and what's in it stays."""
    page = ("<!doctype html><meta charset=utf-8><title>Words</title><input id=a value='one two three' autofocus><input id=m maxlength=5 value=abcd>"
            "<input id=p type=password value='two words'><div id=ed contenteditable>alpha <b>bra</b>vo charlie</div><div id=in contenteditable>\n  <b>x</b></div>"
            "<script>const $ = (i) => document.getElementById(i);"
            "for (const i of ['a', 'm', 'p']) $(i).oninput = () => console.log('webwords: ' + i + ' ' + $(i).value + '|');"
            "$('ed').oninput = (e) => console.log('webwords: ed ' + e.inputType + ' ' + $('ed').textContent.replace(/\\u00a0/g, ' ') + '|');"
            "$('in').oninput = (e) => console.log('webwords: in ' + e.inputType + ' ' + $('in').textContent.replace(/[ \\n]/g, '').length);"
            "$('a').focus(); $('a').setSelectionRange(13, 13); console.log('webwords: ready');</script>").encode()
    site = FakeWebServer(extra={"/words": ("text/html", page)})
    LEFT, RIGHT, HOME, END, BACK, DELETE, TAB = 105, 106, 102, 107, 14, 111, 15
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-word-keys") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/words")
            said = lambda: re.findall(r"webwords: ([^\n]*)", s.read_log("browser"))
            wait_for(lambda: "ready" in said(), 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            says = lambda want, why: wait_for(lambda: said()[-1:] == [want], 6, f"{why}: said {said()[-4:]}, not {want!r}")
            b.key(BACK, ctrl=True)
            says("a one two |", "Ctrl+Backspace in a field")
            b.key(LEFT, ctrl=True)
            b.type("x")
            says("a one xtwo |", "Ctrl+Left")
            b.key(HOME)
            b.key(DELETE, ctrl=True)
            says("a xtwo |", "Ctrl+Delete")
            b.key(TAB)
            b.key(HOME)
            b.type("1")
            says("m 1abcd|", "room for one more")
            b.type("2")
            time.sleep(0.6 * base.TIME_SCALE)
            check(not any(w.startswith("m ") and w != "m 1abcd|" for w in said()), f"a full field took more, or lost its end: {said()[-3:]}")
            b.key(TAB)
            b.key(END)
            b.key(BACK, ctrl=True)
            says("p |", "Ctrl+Backspace in a password: all of it")
            b.key(TAB)
            b.key(END)
            b.key(BACK, ctrl=True)
            says("ed deleteWordBackward alpha bravo |", "Ctrl+Backspace in an editable box")
            b.key(BACK, ctrl=True)
            says("ed deleteWordBackward alpha |", "a word that's partly bold")
            b.key(HOME)
            b.key(DELETE, ctrl=True)
            says("ed deleteWordForward |", "Ctrl+Delete in it")
            b.key(TAB)
            b.key(END)
            b.key(BACK)
            says("in deleteContentBackward 0", "a box's last letter gone: the page's own indenting isn't text now")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_caret_steps(work):
    """An editor that deletes for itself: it asks for the character, word or line before the caret
    (Selection.modify) and takes that out. An emoji of several parts is one; a line is one as it's shown."""
    PINK = (230, 60, 160)
    page = (f"<!doctype html><meta charset=utf-8><title>Steps</title><body style='margin:0;background:#fff;font:32px/40px \"DejaVu Sans Mono\",monospace'>"
            f"<div style='height:20px;background:rgb{PINK}'></div>"
            "<div id=ed contenteditable style='margin:20px 40px;outline:0;width:200px'><p>one <b>tw</b>o</p><p>aaaa bbbb cccc</p><p>x\U0001F468\u200D\U0001F469\u200D\U0001F467</p></div>"
            "<script>const ed = document.getElementById('ed'), s = getSelection();"
            "const gone = (n, o, unit) => { s.collapse(n, o); s.modify('extend', 'backward', unit); return s.getRangeAt(0).toString().length + ':' + s.getRangeAt(0).toString().replace(/[^ -~]/g, ''); };"
            "onload = () => setTimeout(() => { const [a, b, c] = ed.children, t = b.firstChild; console.log('websteps: ' + ["
            "gone(a.lastChild, 0, 'character'), gone(a.lastChild, 1, 'word'), gone(t, 0, 'character'), gone(t, 14, 'lineboundary'), gone(t, 4, 'lineboundary'), gone(t, 14, 'word'), gone(c.firstChild, 9, 'character')].join('|')); }, 300);"
            "</script>").encode()
    site = FakeWebServer(extra={"/steps": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-caret-steps") as s:
            s.shell()
            MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/steps")
            said = lambda: re.findall(r"websteps: ([^\n]*)", s.read_log("browser"))
            wait_for(lambda: said(), 20, "the page's answers")
            # (200 px is ten characters: "aaaa bbbb" and then "cccc".)
            check(said()[0] == "1:w|3:two|0:|4:cccc|4:aaaa|4:cccc|8:", f"what's before the caret: {said()[0]}")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_editor_paste(work):
    """What's copied on a page keeps how it looks when it's pasted in an editor (Ctrl+V), as that page's
    styles showed it and with nothing that runs; Ctrl+Shift+V pastes only the text; cut and put back;
    and text another program copied since is only text; what the page says isn't to be selected isn't
    copied either way. Indenting and sizes, by the editor's own buttons."""
    PINK, FAR, BIG = (230, 60, 160), (200, 240, 200), (240, 220, 160)
    page = (f"<!doctype html><title>Paste</title><style>.k{{font-weight:bold}}.h{{display:none}}.n{{user-select:none}}</style>"
            f"<body style='margin:0;background:#fff;font:32px/40px \"DejaVu Sans Mono\",monospace'>"
            f"<div style='height:20px;background:rgb{PINK}'></div>"
            f"<button id=far style='display:block;border:0;width:200px;height:40px;margin:20px 40px;background:rgb{FAR}'></button>"
            f"<button id=big style='display:block;border:0;width:200px;height:40px;margin:20px 40px;background:rgb{BIG}'></button>"
            "<p id=from style='margin:20px 40px' onclick='1'><span class=k>bold</span><span class=h>hidden</span><span class=n>#</span> <a href='/there' id=x>link</a></p>"
            "<div id=ed contenteditable style='margin:20px 40px;outline:0'><div>ab</div></div>"
            "<script>const $ = (id) => document.getElementById(id), ed = $('ed');"
            "ed.addEventListener('input', (e) => console.log('webpaste: ' + e.inputType + ' ' + ed.innerHTML.replace(/&nbsp;/g, '~')));"
            "for (const [id, c, v] of [['far', 'indent'], ['big', 'fontSize', '6']]) { $(id).onmousedown = (e) => e.preventDefault(); $(id).onclick = () => document.execCommand(c, false, v); }"
            "</script>").encode()
    site = FakeWebServer(extra={"/paste": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-editor-paste") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/paste")
            wait_for(lambda: on_screen(s, PINK, "paste0") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            far, big = centre_of(s, FAR, "paste-far"), centre_of(s, BIG, "paste-big")
            left, text, ch = far[0] - 100, big[1] + 60, 32 * 0.602
            line = text + 60
            said = lambda: re.findall(r"webpaste: ([^\n]*)", s.read_log("browser"))
            says = lambda want, why: wait_for(lambda: said()[-1:] == [want], 5, f"{why}: said {said()[-3:]}, not {want}")
            piece = f'<b>bold</b> <a href="http://127.0.0.1:{site.port}/there">link</a>'

            b.ptr.to(int(left + 2 * ch), text)                                   # the paragraph, by three presses
            time.sleep(0.05 * base.TIME_SCALE)
            for down in (1, 0) * 3: b.ptr._inject(INPUT_MOUSE_BUTTON, BTN_LEFT, down)
            time.sleep(0.2 * base.TIME_SCALE)
            b.key(46, ctrl=True)
            time.sleep(0.3 * base.TIME_SCALE)
            b.ptr.click(int(left + 0.9 * ch), line)
            b.key(47, ctrl=True)
            says(f"insertFromPaste <div>a{piece}b</div>", "pasted as it looked")
            b.key(44, ctrl=True)
            says("historyUndo <div>ab</div>", "undone")
            b.key(47, ctrl=True, shift=True)
            says("insertFromPaste <div>abold linkb</div>", "with Shift, only the text")
            b.key(44, ctrl=True)
            says("historyUndo <div>ab</div>", "undone again")
            b.ptr.click(*far)
            says('formatIndent <blockquote style="margin: 0 0 0 40px; border: none; padding: 0px;"><div>ab</div></blockquote>', "indented")
            b.key(44, ctrl=True)
            says("historyUndo <div>ab</div>", "and back")
            b.key(30, ctrl=True)
            b.ptr.click(*big)
            says('formatFontSize <div><font size="6">ab</font></div>', "a size")
            b.key(45, ctrl=True)
            wait_for(lambda: said()[-1].startswith("deleteByCut") and "ab" not in said()[-1], 5, f"cut: said {said()[-2:]}")
            b.key(47, ctrl=True)
            wait_for(lambda: said()[-1].startswith("insertFromPaste") and '<font size="6">ab</font>' in said()[-1], 5, f"put back as it was: said {said()[-2:]}")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_clicks(work):
    """A mouse's click on a box: its page hears of it with the box changed, once; on a label, the box hears of a click
    too; one a script cancels leaves it as it was. A script's click on a link it made, and on a button, does what one does.
    One on the bare page is the page's; one that picks from a list isn't on what's under the list; two are a double click.
    Enter in a field is a keypress, and a form whose "required" field is empty isn't sent."""
    ONE, TWO, KEPT, GO, PICK, FIELD = (230, 60, 160), (200, 240, 200), (240, 220, 160), (200, 210, 250), (160, 220, 230), (220, 170, 240)
    box = "display:block;border:0;width:300px;height:40px;margin:20px 40px;"
    page = (f"<!doctype html><title>Clicks</title><body style='margin:0;background:#fff'>"
            f"<label id=one style='{box}background:rgb{ONE}'><input type=checkbox id=a style='visibility:hidden'></label>"
            f"<label for=b style='{box}background:rgb{TWO}'></label><input type=radio name=r id=c checked hidden><input type=radio name=r id=b hidden>"
            f"<label id=kept for=d style='{box}background:rgb{KEPT}'></label><input type=checkbox id=d hidden>"
            f"<button id=go style='{box}background:rgb{GO}'></button>"
            f"<select id=pick style='{box}background:rgb{PICK}'><option>1<option>2<option>3</select>"
            f"<form id=f><input id=t required style='{box}background:rgb{FIELD}'></form>"
            "<script>const $ = (id) => document.getElementById(id), say = (...a) => console.log('webclicks: ' + a.join(' '));"
            "for (const i of ['a', 'b', 'd']) for (const t of ['click', 'change']) $(i).addEventListener(t, () => say(i, t, $(i).checked));"
            "$('d').addEventListener('click', (e) => e.preventDefault());"
            "$('kept').addEventListener('click', () => setTimeout(() => say('kept', $('d').checked), 50));"
            "$('go').onclick = () => { const l = document.createElement('a'); l.href = '#there'; l.dispatchEvent(new MouseEvent('click')); };"
            "document.addEventListener('click', (e) => { if (e.target === document.documentElement || e.target === document.body) say('page'); });"
            "$('go').ondblclick = () => say('double');"
            "$('t').onkeypress = (e) => say('key', e.keyCode); $('t').oninvalid = () => say('empty'); $('t').onchange = () => say('changed', $('t').value); $('pick').onchange = () => say('picked');"
            "$('f').onsubmit = (e) => { e.preventDefault(); say('sent', $('t').value); };"
            "onhashchange = () => say(location.hash); say('ready');</script>").encode()
    site = FakeWebServer(extra={"/clicks": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-clicks") as s:
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/clicks")
            said = lambda: re.findall(r"webclicks: ([^\n]*)", s.read_log("browser"))
            wait_for(lambda: "ready" in said(), 20, "the page's script")
            time.sleep(1.0 * base.TIME_SCALE)
            want = ["ready"]

            def hears(*more):
                want.extend(more)
                wait_for(lambda: len(said()) >= len(want), 5, f"{want} of {said()}")
                time.sleep(0.3)
                check(said() == want, f"the page heard {said()}, not {want}")

            for color, more in ((ONE, ["a click true", "a change true"]), (ONE, ["a click false", "a change false"]),
                                (TWO, ["b click true", "b change true"]), (KEPT, ["d click true", "kept false"]), (GO, ["#there"])):
                b.ptr.click(*centre_of(s, color, f"clicks-{len(want)}"))
                hears(*more)
            # Pressed on a box and let go elsewhere: nothing's ticked (the page has a click, on what holds both).
            at, go, pick = centre_of(s, ONE, "clicks-one"), centre_of(s, GO, "clicks-go"), centre_of(s, PICK, "clicks-pick")
            b.ptr.drag(*at, 400, 0)
            hears("page")
            b.ptr.click(at[0] + 400, at[1])                 # the bare page
            hears("page")
            time.sleep(0.6)
            b.ptr.double_click(*go)
            hears("double")                                 # (it's at #there already)
            # The list is open over the field: picking from it is no click on that.
            b.ptr.click(*pick)
            time.sleep(0.5)
            field = pick[0], pick[1] + 45
            b.ptr.click(*field)
            hears("picked")
            time.sleep(0.6)
            b.ptr.click(*centre_of(s, FIELD, "clicks-field"))
            b.key(28)
            hears("key 13", "empty")
            b.type("hi")
            b.key(28)
            hears("key 104", "key 105", "key 13", "changed hi", "sent hi")
            b.type("x")
            b.ptr.click(at[0] + 400, at[1])                 # left for the bare page
            hears("key 120", "changed hix", "page")
    finally:
        site.close()
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_web_sliders(work):
    """A page's sliders go where they're pressed and dragged, and by the arrows, a step at a time; the page hears `input` for
    each and `change` once it's let go, before the click. A colour field opens a window: the page sees each colour tried, OK
    keeps it and Cancel puts back the one it had; a form sends both."""
    PINK, FIRST = (230, 60, 160), (18, 52, 86)
    page = (f"<!doctype html><title>Sliders</title><body style='margin:0;background:#fff'><div id=mark style='height:20px;background:rgb{PINK}'></div>"
            "<form id=f><input type=range id=r name=r step=10 value=20 style='display:block;width:316px;height:20px;margin:40px 40px'>"
            "<input type=range id=off disabled style='display:block;width:316px;height:20px;margin:40px 40px'>"
            "<input type=color id=c name=c value='#123456' style='display:block;width:120px;height:60px;margin:40px'></form>"
            "<script>const $ = (id) => document.getElementById(id), say = (...a) => console.log('websliders: ' + a.join(' '));"
            "for (const i of ['r', 'off', 'c']) for (const t of ['input', 'change', 'click']) $(i).addEventListener(t, () => say(i, t, $(i).value));"
            "say('ready');</script>").encode()
    site = FakeWebServer(extra={"/sliders": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-sliders") as s:
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/sliders")
            said = lambda: re.findall(r"websliders: ([^\n]*)", s.read_log("browser"))
            wait_for(lambda: "ready" in said(), 20, "the page's script")
            time.sleep(1.0 * base.TIME_SCALE)
            cx, cy = centre_of(s, FIRST, "sliders-colour")            # (the field's middle: 100, 210 from the page's top left)
            at = lambda v: (cx - 100 + 40 + 8 + 3 * v, cy - 210 + 70)  # (the handle's middle goes 300 px, from 0 to 100)
            seen = 1

            def hears(want, what):
                nonlocal seen
                wait_for(lambda: len(said()) >= seen + len(want), 5, f"{what}: {want} of {said()[seen:]}")
                time.sleep(0.3)
                check(said()[seen:] == want, f"{what}: the page heard {said()[seen:]}, not {want}")
                seen = len(said())

            b.ptr.click(*at(70))
            hears(["r input 70", "r change 70", "r click 70"], "pressed along it")
            b.ptr.click(*at(71))
            hears(["r click 70"], "pressed where it is")
            b.ptr.drag(*at(70), -60, 90)                               # (off it, below: still held)
            wait_for(lambda: "r change 50" in said()[seen:], 5, f"dragged: {said()[seen:]}")
            time.sleep(0.3)
            check([t for t in said()[seen:] if "input" not in t][:1] == ["r change 50"] and said()[seen:].count("r change 50") == 1 and "r input 50" in said()[seen:],
                  f"dragged: the page heard {said()[seen:]}")
            seen = len(said())
            for key, v in ((106, 60), (103, 70), (105, 60), (107, 100), (102, 0), (104, 10)):   # Right, Up, Left, End, Home, Page Up
                b.key(key)
                hears([f"r input {v}", f"r change {v}"], f"key {key}")
            x, y = at(70)
            b.ptr.click(x, y + 60)                                     # one that's switched off
            time.sleep(0.4)
            check(not any("input" in t or "change" in t for t in said()[seen:]), f"a slider that's off moved: {said()[seen:]}")
            seen = len(said())

            b.ptr.click(cx, cy)
            hears(["c click #123456"], "the colour field")
            wait_for(lambda: "OK" in b.texts(), 5, f"the window to choose in: {b.texts()[-20:]}")
            time.sleep(0.4 * base.TIME_SCALE)
            red = centre_of(s, (229, 57, 53), "sliders-red")
            b.ptr.click(*red)
            hears(["c input #e53935"], "a colour tried")
            b.key(1)                                                   # Esc: as Cancel
            hears(["c input #123456"], "given up")
            time.sleep(0.4 * base.TIME_SCALE)
            b.ptr.click(cx, cy)
            hears(["c click #123456"], "the colour field again")
            time.sleep(0.5 * base.TIME_SCALE)
            b.ptr.click(*red)
            hears(["c input #e53935"], "a colour tried again")
            b.press("OK")
            hears(["c change #e53935"], "chosen")
            time.sleep(0.5 * base.TIME_SCALE)
            check(on_screen(s, (229, 57, 53), "sliders-chosen") > 1000, "the field doesn't show the colour chosen")
    finally:
        site.close()
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)


def s_web_several(work):
    """Several files for a page at once, in the desktop's own window: only the kinds it takes are
    listed, a click marks one or takes the mark off, marks stay in another folder, and the page
    gets those files and no others."""
    FIELD, READY = (240, 220, 160), (230, 60, 160)
    page = (f"<!doctype html><body style='margin:0;background:#fff'><div style='height:20px;background:rgb{READY}'></div>"
            f"<input type=file id=f multiple accept='image/*' style='display:block;border:0;width:300px;height:40px;margin:20px 40px;background:rgb{FIELD}'>"
            "<script>f.onchange = async () => console.log('several: ' + (await Promise.all([...f.files].map(async (x) => x.name + '=' + (await x.text())))).join(' '));</script>").encode()
    site = FakeWebServer(extra={"/several": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-several") as s:
            os.makedirs(os.path.join(s.home, "more"), exist_ok=True)
            for name in ("one.png", "two.png", "words.txt", "more/three.jpg", "more/four.png"):
                with open(os.path.join(s.home, name), "w") as f: f.write("in " + name)
            sh = MouseDriver(s, "xshell")
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/several")
            said = lambda: re.findall(r"several: ([^\n]*)", s.read_log("browser"))
            wait_for(lambda: on_screen(s, READY, "several") > 1000, 25, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            x, y = centre_of(s, FIELD, "several-field")
            shown = lambda name: any(t.strip() == name for t in sh.texts())
            def ask():
                b.ptr.click(x - 100, y)
                wait_for(lambda: shown("one.png") and shown("two.png"), 10, "the pictures in the window")
                time.sleep(0.5 * base.TIME_SCALE)
            ask()
            check(not shown("words.txt"), "a text file listed among the pictures")
            sh.press("Show all files")
            wait_for(lambda: shown("words.txt"), 5, "every file")
            sh.press("one.png")
            sh.press("two.png")
            wait_for(lambda: shown("2 files chosen"), 5, "two marked")
            sh.press("two.png")
            wait_for(lambda: not shown("2 files chosen"), 5, "a mark taken off")
            sh.open("more")
            wait_for(lambda: shown("three.jpg"), 5, "the other folder")
            sh.press("three.jpg")
            wait_for(lambda: shown("2 files chosen"), 5, "one marked in each folder")
            time.sleep(0.5 * base.TIME_SCALE)
            on_screen(s, READY, "several-window")            # (a picture of it, kept with the logs)
            sh.press("Open")
            wait_for(lambda: said(), 10, "the page to have them")
            check(said() == ["one.png=in one.png three.jpg=in more/three.jpg"], f"the page got {said()}")
            ask()                                            # nothing marked from the time before
            check(not shown("one.png=") and not any("chosen" in t for t in sh.texts()), f"marks left over: {sh.texts()[-12:]}")
            sh.press("two.png")
            sh.press("Open")
            wait_for(lambda: len(said()) == 2, 10, "one alone")
            check(said()[1] == "two.png=in two.png", f"the page got {said()[1]}")
            ask()
            sh.open("one.png")                               # a double click: that one it is
            wait_for(lambda: len(said()) == 3, 10, f"a double click to open it: {sh.texts()[-12:]}")
            check(said()[2] == "one.png=in one.png", f"the page got {said()[2]}")
            ask()
            sh.press("Cancel")
            time.sleep(1.0 * base.TIME_SCALE)
            check(len(said()) == 3, f"cancelled, and yet: {said()}")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_files(work):
    """A page's file buttons: one of its own that a script presses, and a plain one in a form. The person picks in the
    desktop's picker; the page gets that file and sends it, by a script and by the form, byte for byte. Nothing's asked for
    that the person didn't press."""
    PINK, OWN, PLAIN, SEND = (230, 60, 160), (200, 240, 200), (240, 220, 160), (200, 210, 250)
    box = "display:block;border:0;width:300px;height:40px;margin:20px 40px;"
    page = (f"<!doctype html><title>Files</title><body style='margin:0;background:#fff'><div style='height:20px;background:rgb{PINK}'></div>"
            f"<button id=own style='{box}background:rgb{OWN}'></button><input type=file id=hidden hidden accept='image/*'>"
            f"<form method=post enctype=multipart/form-data action=/form><input name=word value=hi hidden><input type=file name=plain id=plain style='{box}background:rgb{PLAIN}'>"
            f"<button style='{box}background:rgb{SEND}'></button></form>"
            "<script>const $ = (id) => document.getElementById(id), say = (...a) => console.log('webfiles: ' + a.join(' '));"
            "$('hidden').click(); say('ready');"
            "$('own').onclick = () => $('hidden').click();"
            "$('hidden').onchange = async () => { const f = $('hidden').files[0], d = new FormData(); say('chosen', f.name, f.type, f.size); d.append('photo', f);"
            "  say('sent', (await fetch('/script', { method: 'POST', body: d })).status); };"
            "$('plain').onchange = () => say('plain', $('plain').value);</script>").encode()
    got = {}

    class Site(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def answer(self, body):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def do_GET(self): self.answer(page)
        def do_POST(self):
            got[self.path] = self.rfile.read(int(self.headers["Content-Length"]))
            self.answer(f"<!doctype html><title>Sent</title><body style='margin:0;background:rgb{PINK}'>".encode())

    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-files") as s, contextlib.closing(connect()) as shell:
            shell.send(render_msg(999, SHELL_SURFACE_CREATED), socket.MSG_EOR)
            time.sleep(0.3 * base.TIME_SCALE)
            small, large = bytes(range(256)) * 40, os.urandom(6 << 20)              # (a phone's photo: 4 MB was the most)
            photo, big = os.path.join(s.home, "내 사진.png"), os.path.join(s.home, "big.bin")
            for path, data in ((photo, small), (big, large)):
                with open(path, "wb") as f: f.write(data)
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.server_address[1]}/")
            said = lambda: re.findall(r"webfiles: ([^\n]*)", s.read_log("browser"))
            wait_for(lambda: "ready" in said(), 20, "the page's script")
            time.sleep(1.0 * base.TIME_SCALE)
            check("FileChooser" not in s.read_log("compositor"), "a page asked for a file by itself")
            own, plain, send = (centre_of(s, c, f"files-{i}") for i, c in enumerate((OWN, PLAIN, SEND)))

            b.ptr.click(*own)
            answer_picker(shell, None)
            time.sleep(0.5 * base.TIME_SCALE)
            check(said() == ["ready"], f"cancelled, and yet: {said()}")
            b.ptr.click(*own)
            answer_picker(shell, photo)
            wait_for(lambda: said()[-1] == "sent 200", 10, f"the photo to be sent: {said()}")
            check(said()[1] == f"chosen 내 사진.png image/png {len(small)}", f"the page was told {said()[1]!r}")
            check(b"\r\n\r\n" + small + b"\r\n--" in got["/script"], "the photo's bytes changed on the way")
            check('name="photo"; filename="내 사진.png"'.encode() in got["/script"], f"its name: {got['/script'][:200]!r}")

            vast = os.path.join(s.home, "vast.bin")
            with open(vast, "wb") as f: f.truncate(31 << 20)
            b.ptr.click(plain[0] - 100, plain[1])                                # its own "Choose File"
            answer_picker(shell, vast)
            wait_for(lambda: any("vast.bin is too large" in t for t in b.texts()), 10, f"the notice that it's too large: {b.texts()[:20]}")
            check(said()[-1] == "sent 200", f"too large, and yet: {said()[-1]}")
            b.ptr.click(plain[0] - 100, plain[1])
            answer_picker(shell, big)
            wait_for(lambda: said()[-1].endswith("big.bin"), 10, f"the plain button's file: {said()[-2:]}")
            b.ptr.click(*send)
            wait_for(lambda: "/form" in got, 20, "the form to be sent")
            check(b"\r\n\r\n" + large + b"\r\n--" in got["/form"], "the large file's bytes changed on the way")
            check(b'name="word"\r\n\r\nhi\r\n' in got["/form"], "the form's other field is missing")
            wait_for(lambda: on_screen(s, PINK, "files-sent") > 100000, 10, "the page after it")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.shutdown()


def s_web_stream(work):
    """A page reads an answer as it arrives: the first part while the server is still holding the rest back (a video's
    first seconds play before the rest has come), then the rest; an answer that stops short fails the read, not the
    page; and a request that waits for the whole answer still gets it whole."""
    page = ("<!doctype html><title>Stream</title><body><script>const say = (...a) => console.log('webstream: ' + a.join(' '));"
            "const text = (b) => new TextDecoder().decode(b).trim();"
            "const read = async (path, tag) => { const r = await fetch(path, { method: 'POST', body: tag });"
            "  say(tag, 'head', r.status, r.headers.get('x-kind')); const reader = r.body.getReader();"
            "  try { for (;;) { const { value, done } = await reader.read(); if (done) break; say(tag, 'part', text(value)); } say(tag, 'end'); }"
            "  catch (e) { say(tag, 'failed', e.name); } };"
            "read('/slow', 'slow').then(() => read('/cut', 'cut')).then(() => fetch('/slow', { method: 'POST', body: 'whole' }))"
            "  .then((r) => r.text()).then((t) => say('whole', t.replace(/\\s+/g, ' ').trim()));"
            "</script>").encode()
    go = threading.Event()
    asked = []

    class Site(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
        def do_POST(self):
            asked.append(self.path + " " + self.rfile.read(int(self.headers["Content-Length"])).decode())
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("X-Kind", "stream")
            if self.path == "/cut":                           # says 1000 bytes, sends a few, and goes
                self.send_header("Content-Length", "1000")
                self.end_headers()
                self.wfile.write(b"some\n")
                return
            self.end_headers()                                # (no length: it ends when the connection does)
            self.wfile.write(b"one\n")
            self.wfile.flush()
            go.wait(30)
            self.wfile.write(b"two\n")

    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-stream") as s:
            s.shell()
            s.start("browser", [os.path.join(base.OUT, "browser"), f"http://127.0.0.1:{site.server_address[1]}/"])
            said = lambda: re.findall(r"webstream: ([^\n]*)", s.read_log("browser"))
            wait_for(lambda: "slow part one" in said(), 30, f"the first part while the rest is held back: {said()}")
            time.sleep(1.0 * base.TIME_SCALE)
            check(said() == ["slow head 200 stream", "slow part one"], f"before the server sent the rest, the page had {said()}")
            go.set()
            wait_for(lambda: any(t.startswith("whole") for t in said()), 30, f"the rest: {said()}")
            check(said()[2:4] == ["slow part two", "slow end"], f"the rest of the first answer: {said()}")
            check(said()[4:7] == ["cut head 200 stream", "cut part some", "cut failed TypeError"], f"the answer that stopped short: {said()}")
            check(said()[7:] == ["whole one two"], f"the answer waited for whole: {said()}")
            check(asked == ["/slow slow", "/cut cut", "/slow whole"], f"the server was asked {asked}")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        go.set()
        site.shutdown()


def s_web_copy_button(work):
    """A page's own "Copy" buttons put text on the clipboard, both ways there are, and only just after a
    click; a page that says what's copied (Ctrl+C) is heard; and one that wants a paste itself gets it."""
    PINK, NEW, OLD, BOX = (230, 60, 160), (200, 240, 200), (240, 220, 160), (200, 210, 250)
    button = lambda i, c: f"<button id={i} style='display:block;border:0;width:200px;height:40px;margin:20px 40px;background:rgb{c}'></button>"
    page = (f"<!doctype html><title>Copy</title><body style='margin:0;background:#fff;font:32px/40px \"DejaVu Sans Mono\",monospace'>"
            f"<div style='height:20px;background:rgb{PINK}'></div>" + button("new", NEW) + button("old", OLD) +
            f"<textarea id=box style='display:block;border:0;padding:0;width:600px;height:80px;margin:20px 40px;font:32px monospace;background:rgb{BOX}'></textarea>"
            "<p id=from style='margin:20px 40px'>words</p>"
            "<script>const $ = (id) => document.getElementById(id), say = (...a) => console.log('webcopy: ' + a.join(' '));"
            "navigator.clipboard.writeText('unasked').then(() => say('unasked done'), (e) => say('unasked ' + e.name));"
            "$('new').onclick = () => navigator.clipboard.writeText('the new way').then(() => say('new done'), (e) => say('new ' + e.name));"
            "$('old').onclick = () => { const t = document.createElement('textarea'); t.value = 'the old way'; t.style.cssText = 'position:fixed;left:-999px'; document.body.append(t);"
            "  t.select(); say('old ' + document.execCommand('copy')); t.remove(); };"
            "$('from').addEventListener('copy', (e) => { e.clipboardData.setData('text/plain', String(getSelection()).toUpperCase()); e.preventDefault(); });"
            "$('box').addEventListener('paste', (e) => { say('paste ' + e.clipboardData.getData('text')); if (e.clipboardData.getData('text') === 'WORDS') e.preventDefault(); });"
            "$('box').addEventListener('input', () => { say('box ' + $('box').value); });"
            "</script>").encode()
    site = FakeWebServer(extra={"/copy": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-copy-button") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/copy")
            wait_for(lambda: on_screen(s, PINK, "copy0") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            new, old, box = (centre_of(s, c, f"copy-{i}") for i, c in enumerate((NEW, OLD, BOX)))
            said = lambda: re.findall(r"webcopy: ([^\n]*)", s.read_log("browser"))
            says = lambda want, why: wait_for(lambda: said()[-len(want):] == want, 5, f"{why}: said {said()[-3:]}, not {want}")

            says(["unasked NotAllowedError"], "a page that copies by itself, refused")
            b.ptr.click(*new)
            says(["new done"], "navigator.clipboard")
            b.ptr.click(*box)
            b.key(47, ctrl=True)
            says(["paste the new way", "box the new way"], "pasted")
            b.key(30, ctrl=True)
            b.ptr.click(*old)
            says(["old true"], "execCommand, from a field put there for it")
            b.ptr.click(*box)
            b.key(30, ctrl=True)
            b.key(47, ctrl=True)
            says(["paste the old way", "box the old way"], "pasted")
            for _ in range(2): b.ptr.click(box[0] - 300 + 40, box[1] + 40 + 20 + 20)      # the word, by two presses
            b.key(46, ctrl=True)
            time.sleep(0.3 * base.TIME_SCALE)
            b.ptr.click(*box)
            b.key(47, ctrl=True)
            says(["paste WORDS"], "what the page said is copied; and it keeps the paste to itself")
            b.key(30, ctrl=True)
            b.key(45, ctrl=True)
            says(["box "], "cut from the box")
            b.key(47, ctrl=True)
            says(["paste the old way", "box the old way"], "and put back")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def test_pdf(title):
    """A small PDF of one page saying `title`."""
    objects = ["<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Count 1/Kids[4 0 R]>>",
               "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
               "<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 5 0 R/Resources<</Font<</F1 3 0 R>>>>>>"]
    text = f"BT /F1 48 Tf 40 600 Td ({title}) Tj ET"
    objects.append(f"<</Length {len(text)}>>stream\n{text}\nendstream")
    out, at = "%PDF-1.5\n", []
    for n, o in enumerate(objects, 1):
        at.append(len(out))
        out += f"{n} 0 obj\n{o}\nendobj\n"
    end = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{a:010d} 00000 n \n" for a in at)
    out += f"trailer<</Size {len(objects) + 1}/Root 1 0 R>>\nstartxref\n{end}\n%%EOF\n"
    return out.encode()


def s_webpdf(work):
    """A PDF gone to in the Browser opens in the PDF Viewer, as Edge shows one: it's kept in
    Downloads and the page stays (the downloads list not opened for it); gone to in a
    Browser of its own, the page says it's opening there. One the site sends as an
    attachment is only downloaded."""
    YELLOW, GREEN = (230, 200, 40), (40, 180, 90)
    guide, form = test_pdf("Handbook guide"), test_pdf("Tax form")
    box = lambda c: f"display:block;margin:30px 40px;width:200px;height:70px;background:rgb({c})"
    page = (f"<!doctype html><title>Papers</title><body style='margin:0;background:#fff'>"
            f"<a href='/guide.pdf' style='{box('230,200,40')}'></a>"
            f"<a href='/form.pdf' style='{box('40,180,90')}'></a>").encode()
    site = FakeWebServer(
        extra={"/papers": ("text/html", page), "/guide.pdf": ("application/pdf", guide), "/form.pdf": ("application/pdf", form),
               "/manual.pdf": ("application/pdf", guide)},
        headers={"/form.pdf": [("Content-Disposition", 'attachment; filename="form.pdf"')]})
    viewer = os.path.join(base.OUT, "pdfviewer")
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webpdf") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            folder = os.path.join(s.home, "Downloads")
            got = lambda name: open(os.path.join(folder, name), "rb").read() if os.path.exists(os.path.join(folder, name)) else None
            titled = lambda name: re.findall(r"PDF Viewer — ([^\n\"']+?\.pdf)", s.read_log("compositor"))
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/papers")
            wait_for(lambda: on_screen(s, GREEN, "pdf0") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            yellow, green = centre_of(s, YELLOW, "pdf-y"), centre_of(s, GREEN, "pdf-g")
            shown = lambda: [t.strip() for t in b.texts()]

            b.ptr.click(*yellow)                                # shown: in the PDF Viewer
            wait_for(lambda: got("guide.pdf") == guide, 20, f"guide.pdf in Downloads: {os.listdir(folder) if os.path.isdir(folder) else 'no folder'}")
            wait_for(lambda: procs_running(viewer) == 1, 15, "the PDF Viewer to open it")
            wait_for(lambda: "guide.pdf" in titled("guide.pdf"), 10, f"guide.pdf in its title: {titled('')}")
            check("Open folder" not in shown(), "the downloads list opened for a PDF shown")
            kill_session(r"(^|/)pdfviewer( |$)")              # (its window was over the page)
            wait_for(lambda: procs_running(viewer) == 0, 10, "the PDF Viewer closed")
            time.sleep(1.0 * base.TIME_SCALE)
            check(on_screen(s, YELLOW, "pdf1") > 1000, "the page went away for the PDF")

            b.ptr.click(*green)                                 # an attachment: only kept
            wait_for(lambda: got("form.pdf") == form, 20, f"form.pdf in Downloads: {os.listdir(folder)}")
            wait_for(lambda: "Open folder" in shown() and "form.pdf" in shown(), 5, f"the list showing it: {shown()[-12:]}")
            time.sleep(2.0 * base.TIME_SCALE)
            check(procs_running(viewer) == 0, f"a PDF Viewer for an attachment ({procs_running(viewer)} running)")
            check("form.pdf" not in titled(""), "the attachment opened")
            b.close()

            # Gone to in a Browser of its own: it says where it's gone.
            c = AppDriver(s, "browser", f"http://127.0.0.1:{site.port}/manual.pdf")
            wait_for(lambda: "Opening in PDF Viewer" in [t.strip() for t in c.texts()], 15, f"what it says: {c.texts()[-8:]}")
            wait_for(lambda: got("manual.pdf") == guide, 20, f"manual.pdf in Downloads: {os.listdir(folder)}")
            wait_for(lambda: "manual.pdf" in titled(""), 15, f"manual.pdf in the PDF Viewer: {titled('')}")
            c.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def pdf_page_texts(data):
    """The text of each page of a PDF from xkit's PdfWriter: its fonts' ToUnicode maps
    applied to what each page shows; a line for each place it moves down to."""
    objs = {int(m.group(1)): m.group(2) for m in re.finditer(rb"(\d+) 0 obj\n(.*?)\nendobj\n", data, re.S)}

    def stream(n):
        m = re.search(rb">>stream\n(.*)\nendstream", objs[n], re.S)
        return zlib.decompress(m.group(1)) if m else b""
    resources = next(o for o in objs.values() if o.startswith(b"<</Font<<"))
    maps = {}
    for name, ref in re.findall(rb"/F(\d+) (\d+) 0 R", resources.split(b">>")[0]):
        uni = re.search(rb"/ToUnicode (\d+) 0 R", objs[int(ref)])
        cmap = stream(int(uni.group(1))) if uni else b""
        maps[int(name)] = {int(a, 16): bytes.fromhex(b.decode()).decode("utf-16-be")
                           for a, b in re.findall(rb"<([0-9A-F]{2})> <((?:[0-9A-F]{4})+)>", cmap)}
    pages = []
    for n in sorted(objs):
        if not objs[n].startswith(b"<</Type/Page/"):
            continue
        body = stream(int(re.search(rb"/Contents (\d+) 0 R", objs[n]).group(1))).decode("latin-1")
        lines, font, y = [], 0, None
        for m in re.finditer(r"/F(\d+) [\d.]+ Tf|1 0 0 1 [-\d.]+ ([-\d.]+) Tm|<([0-9A-F]*)> Tj", body):
            if m.group(1):
                font = int(m.group(1))
            elif m.group(2):
                if y is None or abs(float(m.group(2)) - y) > 2:
                    lines.append("")
                y = float(m.group(2))
            else:
                h = m.group(3)
                lines[-1] += "".join(maps.get(font, {}).get(int(h[i:i + 2], 16), "?") for i in range(0, len(h), 2))
        pages.append("\n".join(lines))
    return pages


def s_webprint(work):
    """Printing a page in the Browser (Ctrl+P), as Edge prints one: laid out again for
    paper with its print rules (an @media print one, a <link media=print> sheet), cut into
    pages, its text kept as text (Korean too) and its pictures; the date and title at the
    top of each page, the address and "1 / 3" at the bottom. A made-up IPP printer takes
    what's printed."""
    printer = FakePrinter(os.path.join(work, "webprint-printer"))
    listed = os.path.join(work, "webprint-printers")
    with open(listed, "w") as f:
        f.write(f"Desk\t{printer.uri}\tThe desk one\t\n")
    png = os.path.join(work, "red.png")
    write_png(png, 120, 80, (0xc0, 0x20, 0x20))
    paras = "".join(f"<p>Paragraph {i}: the quick brown fox jumps over the lazy dog, again and again.</p>" for i in range(1, 61))
    page = ("<!doctype html><title>Field notes</title>"
            "<link rel=stylesheet media=print href='/print.css'>"
            "<style>body{font:16px 'DejaVu Sans',sans-serif;margin:20px;background:#223}"
            ".onlyprint{display:none} @media print{.noprint{display:none} .onlyprint{display:block}}</style>"
            "<h1>Field notes</h1><img src='/red.png' width=120 height=80>"
            "<p>한글 문단입니다</p><p class=noprint>SCREEN ONLY TEXT</p><p class=onlyprint>PRINT ONLY TEXT</p>"
            "<p class=fromlink>LINKED SCREEN TEXT</p>" + paras).encode()
    site = FakeWebServer(extra={"/notes": ("text/html", page), "/print.css": ("text/css", b".fromlink{display:none}"),
                                "/red.png": ("image/png", open(png, "rb").read())})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with mock.patch.dict(os.environ, FBX_TEST_PRINTERS=listed), Session(work, "webprint") as s:
            d = MouseDriver(s, "xshell")
            url = f"http://127.0.0.1:{site.port}/notes"
            b = AppDriver(s, "browser", url)
            wait_for(lambda: "Field notes" in [t.strip() for t in b.texts()], 20, "the page")
            time.sleep(1.5 * base.TIME_SCALE)
            b.key(25, ctrl=True)                                # Ctrl+P
            wait_for(lambda: any("from Browser" in t or "Field notes" in t for t in d.texts()) and
                     any("The desk one" in t for t in d.texts()), 10, f"the print window: {d.texts()[:40]}")
            hits = [(y, x) for x, y, t in d.screen() if t == "Print"]
            check(hits, f"no Print button: {d.texts()[:40]}")
            y, x = max(hits)
            d.ptr.click(d.ox + x + 5, d.oy + y + 6)
            data = printer.next_job(20)["data"]
            check(data.startswith(b"%PDF-"), f"not a PDF: {data[:20]}")
            pages = pdf_page_texts(data)
            whole = "\n".join(pages)
            check(len(pages) >= 2, f"60 paragraphs should be two pages or more: {len(pages)}")
            for want in ("Paragraph 1:", "Paragraph 60:", "한글 문단입니다", "PRINT ONLY TEXT"):
                check(want in whole, f"{want!r} isn't printed")
            for unwanted in ("SCREEN ONLY TEXT", "LINKED SCREEN TEXT"):
                check(unwanted not in whole, f"{unwanted!r} is printed (its print rule wasn't used)")
            for n, text in enumerate(pages, 1):
                check(f"{n} / {len(pages)}" in text, f"page {n} doesn't say '{n} / {len(pages)}'")
                check("Field notes" in text.split("\n")[1] or "Field notes" in text.split("\n")[0], f"page {n} has no title at its top")
                check(url in text, f"page {n} doesn't have the address")
            for i in range(1, 61):                              # no line cut in two: each paragraph whole on a page
                check(any(f"Paragraph {i}: the quick" in p for p in pages), f"paragraph {i} isn't whole on a page")
            check(b"/Subtype/Image" in data, "the picture isn't in the PDF")
            b.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()
        printer.close()


def s_downloads(work):
    """Downloads in the Browser: a file the server sends as an attachment goes to
    ~/Downloads, whole, while the page stays; an <a download> link too, under its name; a
    second of one name becomes "name (2)"; a slow one can be cancelled (nothing left of
    it); and the list (Ctrl+J, Esc) shows them."""
    YELLOW, GREEN, PURPLE = (230, 200, 40), (40, 180, 90), (120, 60, 160)
    report = bytes((i * 7 + i // 251) % 256 for i in range(3 * 1024 * 1024))
    slow = bytes(i % 253 for i in range(2 * 1024 * 1024))
    box = lambda c: f"display:block;margin:30px 40px;width:200px;height:70px;background:rgb({c})"
    page = (f"<!doctype html><title>Files</title><body style='margin:0;background:#fff'>"
            f"<a href='/files/report.bin' style='{box('230,200,40')}'></a>"
            f"<a href='/notes' download='notes.txt' style='{box('40,180,90')}'></a>"
            f"<a href='/slow.zip' style='{box('120,60,160')}'></a>").encode()
    site = FakeWebServer(
        extra={"/dl": ("text/html", page), "/files/report.bin": ("application/octet-stream", report),
               "/notes": ("text/plain", b"hello notes\n"), "/slow.zip": ("application/zip", slow)},
        headers={"/files/report.bin": [("Content-Disposition", 'attachment; filename="report.bin"')]},
        trickle={"/slow.zip": 16 * 1024})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "downloads") as s:
            s.start("xshell", [os.path.join(base.OUT, "xshell")])
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            folder = os.path.join(s.home, "Downloads")
            got = lambda name: open(os.path.join(folder, name), "rb").read() if os.path.exists(os.path.join(folder, name)) else None
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/dl")
            wait_for(lambda: on_screen(s, PURPLE, "dl0") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            yellow, green, purple = centre_of(s, YELLOW, "dl-y"), centre_of(s, GREEN, "dl-g"), centre_of(s, PURPLE, "dl-p")
            shown = lambda: [t.strip() for t in b.texts()]

            b.ptr.click(*yellow)                                # an attachment: kept, the page stays
            wait_for(lambda: got("report.bin") == report, 20, f"report.bin in Downloads: {os.listdir(folder) if os.path.isdir(folder) else 'no folder'}")
            check(on_screen(s, YELLOW, "dl1") > 1000, "the page went away for the download")
            wait_for(lambda: "Downloads" in shown() and "report.bin" in shown(), 5, f"the list showing it: {shown()[-12:]}")

            b.ptr.click(*green)                                 # <a download>: under its name
            wait_for(lambda: got("notes.txt") == b"hello notes\n", 15, f"notes.txt in Downloads: {os.listdir(folder)}")

            b.ptr.click(*yellow)                                # again: the next free name
            wait_for(lambda: got("report (2).bin") == report, 20, f"report (2).bin: {os.listdir(folder)}")

            b.ptr.click(*purple)                                # a slow one, cancelled
            wait_for(lambda: "slow.zip" in shown() and "Cancel" in shown(), 10, f"slow.zip coming: {shown()[-12:]}")
            wait_for(lambda: any(n.startswith("slow.zip") for n in os.listdir(folder)), 5, "its part")
            b.press("Cancel")
            wait_for(lambda: "Cancelled" in shown(), 5, f"it said cancelled: {shown()[-12:]}")
            time.sleep(1.5 * base.TIME_SCALE)
            check(not any(n.startswith("slow.zip") for n in os.listdir(folder)), f"left of it: {os.listdir(folder)}")

            b.key(1)                                            # Esc closes the list, Ctrl+J opens it
            wait_for(lambda: "Open folder" not in shown(), 5, "Esc to close the list")
            b.key(36, ctrl=True)
            wait_for(lambda: "Open folder" in shown() and "notes.txt" in shown(), 5, f"Ctrl+J to open it: {shown()[-12:]}")
            check(sorted(os.listdir(folder)) == ["notes.txt", "report (2).bin", "report.bin"], f"the folder: {os.listdir(folder)}")
            b.close()
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_websettings(work):
    """The Browser's settings (Favourites, then Settings, as Edge's): the zoom for pages,
    kept for the next start; each download asking where it goes (the shell's save dialog:
    a folder picked, or cancelled for nothing); clearing cookies (twice, as it signs you
    out of sites: the next page comes without) and history."""
    GREEN, YELLOW, RED = (40, 180, 90), (230, 200, 40), (220, 40, 40)
    report = bytes(i % 251 for i in range(200 * 1024))
    page = (b"<!doctype html><title>Set</title><body style='margin:0;background:#fff'>"
            b"<div style='margin:30px 40px;width:300px;height:150px;background:rgb(40,180,90)'></div>"
            b"<a href='/report.bin' style='display:block;margin:0 40px;width:200px;height:60px;background:rgb(230,200,40)'></a>")
    colour = lambda c: f"<!doctype html><title>Me</title><body style='margin:0;background:rgb({c})'>".encode()
    site = FakeWebServer(
        extra={"/page": ("text/html", page), "/report.bin": ("application/octet-stream", report)},
        headers={"/report.bin": [("Content-Disposition", 'attachment; filename="report.bin"')]},
        set_cookies={"/page": ["sid=s3cret; Path=/; Max-Age=3600"]},
        by_cookie={p: ("sid=s3cret", colour("40,180,90"), colour("220,40,40")) for p in ("/me", "/me2")})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "websettings") as s:
            d = MouseDriver(s, "xshell")                        # (the shell, its dialogs read)
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            u = lambda p: f"http://127.0.0.1:{site.port}{p}"
            folder = os.path.join(s.home, "Downloads")
            jar = data_of(s.home, "desktop", "cookies.txt")
            b = MouseDriver(s, "browser", u("/page"))
            shown = lambda: [t.strip() for t in b.texts()]
            says = lambda what, t=8: wait_for(lambda: any(what in x for x in shown()), t, f"{what!r} shown: {shown()[-24:]}")
            wait_for(lambda: on_screen(s, GREEN, "st0") > 1000, 20, "the page")
            time.sleep(1.0 * base.TIME_SCALE)
            at_100 = on_screen(s, GREEN, "st1")

            def settings():
                b.press("⋮")  # the main menu, then its Favourites
                b.press("Favourites")
                menu_gone(b)
                says("Favourites")
                b.press("Settings")
                says("Page zoom")

            # The zoom for pages: two steps up, 125%, the page with it.
            settings()
            says("100%")
            b.press("+")
            says("110%")
            b.press("+")
            says("125%")
            wait_for(lambda: on_screen(s, GREEN, "st2") > at_100 * 1.4, 8, f"the page at 125% ({at_100} at 100%)")

            # Ask where: the dialog, a folder picked (the home one, up from Downloads).
            b.press(lambda t: "Ask where to save each file" in t)
            says("☑  Ask where to save each file")
            b.key(1)                                            # Esc: the panel closes
            wait_for(lambda: "Page zoom" not in shown(), 5, "the panel to close")
            def shell_shows(what):
                wait_for(lambda: any(what in t for t in d.texts()), 8, f"the dialog to say {what!r}: {d.texts()[:40]}")
            def shell_button(what):
                hits = [(y, x) for x, y, t in d.screen() if t.strip() == what]
                check(hits, f"no {what} button: {d.texts()[:40]}")
                y, x = max(hits)
                d.ptr.click(d.ox + x + 5, d.oy + y + 6)
            yellow = centre_of(s, YELLOW, "st-y")
            b.ptr.click(*yellow)
            shell_shows("report.bin")
            shell_button("← Back")
            time.sleep(0.8 * base.TIME_SCALE)
            shell_button("Save")
            mine = os.path.join(s.home, "report.bin")
            wait_for(lambda: os.path.exists(mine) and open(mine, "rb").read() == report, 15, f"report.bin in the home folder: {os.listdir(s.home)}")
            check(not os.path.exists(os.path.join(folder, "report.bin")), "it went to Downloads too")
            check(not any(n.endswith(".part") for n in os.listdir(s.home)), "a .part left behind")
            # Again, cancelled: nothing comes.
            b.key(1)
            time.sleep(0.5 * base.TIME_SCALE)
            b.ptr.click(*yellow)
            shell_shows("report.bin")
            shell_button("Cancel")
            time.sleep(2.0 * base.TIME_SCALE)
            there = os.listdir(folder) if os.path.isdir(folder) else []
            check(not there, f"a cancelled one came anyway: {there}")
            check("no place picked" in s.read_log("browser"), "the Browser wasn't told it was cancelled")

            # Cookies: the site's comes back, until they're cleared (asked twice).
            b.key(32, alt=True)                                 # Alt+D
            b.type(u("/me"))
            b.enter()
            wait_for(lambda: on_screen(s, GREEN, "st-me") > 20000, 15, "the cookie sent (a green page)")
            settings()
            b.press("Clear cookies")
            says("press Clear cookies again")
            check(os.path.getsize(jar) > 0 if os.path.exists(jar) else False, "no cookie kept before clearing")
            b.press("Clear cookies")
            says("Cookies cleared")
            wait_for(lambda: os.path.getsize(jar) == 0, 5, "the cookie file emptied")
            b.key(1)
            b.key(32, alt=True)
            b.type(u("/me2"))
            b.enter()
            wait_for(lambda: on_screen(s, RED, "st-me2") > 20000, 15, "the next page without the cookie (red)")

            # History: cleared from here too.
            settings()
            b.press("Clear history")
            says("History cleared")
            b.press("History")
            says("Nothing in history")
            b.key(1)

            # The next start: both kept.
            time.sleep(1.0 * base.TIME_SCALE)                   # (AppSettings: saved within half a second)
            check(kill_session(os.path.join(base.OUT, "browser")) >= 1, "the Browser's process")
            wait_for(lambda: not session_pids(os.path.join(base.OUT, "browser")), 15, "the Browser's process to end")
            b.c.close()
            b = MouseDriver(s, "browser", u("/page"))
            wait_for(lambda: on_screen(s, GREEN, "st3") > at_100 * 1.4, 20, "the next start at 125%")
            settings()
            says("125%")
            says("☑  Ask where to save each file")

    finally:
        site.close()


def s_webswap(work):
    """A link going on to another site (a new process in the window's place) or to a new
    tab: the old page stays shown till the new one has its page, then it's there at once,
    the same size (no moment of nothing, no window growing in: that was a blink)."""
    RED, BLUE, GREEN = (200, 60, 60), (40, 60, 200), (60, 180, 60)
    site = FakeWebServer(extra={})
    here, other = f"http://127.0.0.1:{site.port}", f"http://localhost:{site.port}"
    link = lambda to, extra="": (f"<!doctype html><title>One</title><body style='margin:0;background:rgb(200,60,60)'>"
                                 f"<a href='{to}'{extra} style='display:block;margin:40px;width:300px;height:120px;background:rgb(40,60,200)'></a>").encode()
    site.pages["/two"] = ("text/html", b"<!doctype html><title>Two</title><body style='margin:0;background:rgb(60,180,60)'>")
    site.pages["/to-site"] = ("text/html", link(other + "/two"))
    site.pages["/to-tab"] = ("text/html", link(here + "/two", " target=_blank"))
    cap = os.path.join(base.OUT, "freebsdx-headless-capture")

    def counts(ppm):
        data = open(ppm, "rb").read().split(b"\n", 3)
        w, h = map(int, data[1].split())
        pix = data[3]
        got = {"red": 0, "green": 0}
        for y in range(0, h, 8):
            for x in range(0, w, 8):
                o = (y * w + x) * 3
                c = (pix[o], pix[o + 1], pix[o + 2])
                if c == RED: got["red"] += 1
                elif c == GREEN: got["green"] += 1
        return got

    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        for path in ("/to-site", "/to-tab"):
            with Session(work, "webswap" + path.replace("/", "-")) as s:
                MouseDriver(s, "xshell")
                wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
                time.sleep(2.0 * base.TIME_SCALE)
                b = MouseDriver(s, "browser", here + path)
                wait_for(lambda: on_screen(s, RED, "sw0") > 20000, 20, f"{path}: the first page")
                time.sleep(1.5 * base.TIME_SCALE)
                blue = centre_of(s, BLUE, "sw1")
                frames, stop = [], [False]
                def grab():
                    # (Only frames whole on the disk: under load a capture can fail or not end,
                    # and one being written is read half; each is renamed once it's there.)
                    for i in range(150):
                        if stop[0]: break
                        p = os.path.join(s.logs, f"swap{i:03d}.ppm")
                        try:
                            r = subprocess.run([cap, p + ".part"], env=s.env(), capture_output=True, timeout=15 * base.TIME_SCALE)
                        except subprocess.TimeoutExpired:
                            continue
                        if r.returncode == 0 and os.path.isfile(p + ".part"):
                            os.rename(p + ".part", p)
                            frames.append(p)
                t = threading.Thread(target=grab)
                t.start()
                time.sleep(0.3)
                b.ptr.click(*blue)
                try:
                    wait_for(lambda: frames and counts(frames[-1])["green"] > 12000, 15, f"{path}: the second page")
                    time.sleep(0.5)
                finally:
                    stop[0] = True
                    t.join()
                seen = [counts(p) for p in frames]
                full = lambda c: c["red"] > 12000 or c["green"] > 12000
                gaps = [i for i, c in enumerate(seen) if not full(c)]
                check(not gaps, f"{path}: {len(gaps)} frame(s) with neither page whole: {[seen[i] for i in gaps[:6]]}")
                check(frames, f"{path}: no frame could be captured")
                for p in glob.glob(os.path.join(s.logs, "swap*.ppm*")):
                    os.remove(p)
    finally:
        site.close()


def s_websearch(work):
    """Words typed in the address field are searched for, as in Chromium: with Naver to
    start with, or the engine picked in Settings (kept for the next start); an address is
    gone to; "?" first searches whatever follows. (No site handoff: the one process, its
    address field read. Only the address asked for is checked.)"""
    GREEN = (40, 180, 90)
    site = FakeWebServer(extra={"/page": ("text/html", b"<!doctype html><title>P</title><body style='margin:0;background:rgb(40,180,90)'>")})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "websearch") as s:
            MouseDriver(s, "xshell")
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            time.sleep(2.0 * base.TIME_SCALE)
            u = lambda p: f"http://127.0.0.1:{site.port}{p}"

            def start():
                d = MouseDriver(s, "browser", u("/page"), env={"XWEB_NO_HANDOFF": "1"})
                wait_for(lambda: on_screen(s, GREEN, "ws0") > 1000, 20, "the page")
                return d
            b = start()
            def address():
                b.texts()
                found = re.findall(r"control [^\n]* in TextInput\|([^|\n]*)\|Address", s.read_log("browser"))
                return found[-1] if found else ""
            def goes(typed, want):
                b.key(32, alt=True)
                b.type(typed)
                b.enter()
                wait_for(lambda: address() == want, 8, f"{typed!r} to go to {want}, not {address()!r}")

            goes("freebsd handbook", "https://search.naver.com/search.naver?query=freebsd+handbook")
            b.press("⋮")  # the main menu, then its Favourites
            b.press("Favourites")
            menu_gone(b)
            b.press("Settings")
            wait_for(lambda: "Search engine" in [t.strip() for t in b.texts()], 5, "the settings")
            b.press("Bing")
            time.sleep(0.8 * base.TIME_SCALE)                   # (kept within half a second)
            b.key(1)
            goes("free bsd 한글", "https://www.bing.com/search?q=free+bsd+%ED%95%9C%EA%B8%80")
            goes("?example.com", "https://www.bing.com/search?q=example.com")
            goes("freebsd", "https://www.bing.com/search?q=freebsd")
            goes("example.com/a b", "https://www.bing.com/search?q=example.com%2Fa+b")
            goes(u("/page"), u("/page"))
            goes(f"localhost:{site.port}/page", f"https://localhost:{site.port}/page")   # (https, as before)

            kill_session(os.path.join(base.OUT, "browser"))
            time.sleep(1.0 * base.TIME_SCALE)
            b.c.close()
            b = start()
            goes("kept", "https://www.bing.com/search?q=kept")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_web_tab(work):
    """A web page by the keyboard alone: Tab goes through its links, buttons, boxes and fields, a
    frame's too, in order, past what's hidden, inert or disabled, with a ring round each and
    scrolled into view; past the last to the Browser's own bars, and Shift+Tab back. Space ticks
    a box, the arrows go through radio buttons, Enter presses a button once however long it's
    held and follows a link; a page's script can keep the Tab, and give the keyboard to what
    it likes. Up, Down, Home and End go by lines in a text area. A script is told what's selected in
    one, once its own button has the keyboard too, and when that changes; what it selects is typed over."""
    RING = (0, 95, 204)
    page = b"""<!doctype html><title>Tab</title><body style='margin:20px;background:rgb(240,240,240)'>
<a id=one href=/one>one</a> <a id=nowhere>nowhere</a> <a id=gone href=/x style='display:none'>x</a>
<a id=unseen href=/x style='visibility:hidden'>x</a> <div inert><button id=inert>x</button></div>
<button id=press>Press</button> <button id=off disabled>Off</button>
<input type=checkbox id=box> <input type=radio name=r id=r1 value=1> <input type=radio name=r id=r2 value=2>
<input id=field> <span id=trap tabindex=0>trap</span>
<iframe src=/frame width=200 height=60 style='border:0;display:block'></iframe>
<div style='height:3000px'></div><a id=last href=/last>last</a>
<script>
const say = (t) => console.log('webtab: ' + t);
document.addEventListener('focusin', (e) => say('on ' + e.target.id));
document.addEventListener('click', (e) => say('click ' + e.target.id));
document.addEventListener('change', (e) => say(e.target.id + ' ' + e.target.checked));
document.getElementById('field').addEventListener('input', (e) => say('field ' + e.target.value));
let kept = 0;
document.getElementById('trap').addEventListener('keydown', (e) => { if (e.key === 'Tab' && kept++ < 1) { e.preventDefault(); say('kept'); } });
</script>"""
    frame = b"""<!doctype html><body style='margin:0'><button id=inside>Inside</button><script>
document.addEventListener('focusin', (e) => console.log('webtab: on ' + e.target.id));
document.addEventListener('click', (e) => console.log('webtab: click ' + e.target.id));
</script>"""
    more = b"""<!doctype html><title>More</title><body style='margin:20px;background:rgb(240,240,240)'>
<button id=open>Menu</button> <div id=item tabindex=-1>an item</div>
<textarea id=area style='display:block;width:200px;height:80px'>abcd\nx\nwxyz</textarea> <button id=bold>Bold</button>
<script>
const say = (t) => console.log('webtab: ' + t);
const $ = (id) => document.getElementById(id);
document.addEventListener('focusin', (e) => say('on ' + e.target.id));
$('open').addEventListener('click', () => { say('click open'); $('item').focus(); });
$('item').addEventListener('keydown', (e) => {
  if (e.key === 'ArrowDown') say('key item');
  if (e.key === 'Enter') say('click item');
});
$('bold').addEventListener('click', () => {
  const t = $('area'), a = t.selectionStart, b = t.selectionEnd;
  t.value = t.value.slice(0, a) + '**' + t.value.slice(a, b) + '**' + t.value.slice(b);
  say('bold ' + JSON.stringify(t.value));
  t.setSelectionRange(a + 2, b + 2);
  t.focus();
});
let told = [];                                               // F9: what the page was told since the last
for (const type of ['select', 'selectionchange'])
  document.addEventListener(type, (e) => told.push(type + ' ' + e.target.id + ' ' + e.target.selectionStart + '-' + e.target.selectionEnd));
$('area').addEventListener('keydown', (e) => { if (e.key === 'F9') { say('told ' + told.join(', ')); told = []; } });
$('area').addEventListener('keydown', (e) => { if (e.key === 'F8') say('caret ' + $('area').selectionStart + ' ' + $('area').selectionEnd); });
</script>"""
    done = b"<!doctype html><title>One</title><body style='margin:0;background:rgb(40,180,90)'><p>one"
    site = FakeWebServer(extra={"/tab": ("text/html", page), "/frame": ("text/html", frame), "/more": ("text/html", more), "/one": ("text/html", done), "/last": ("text/html", done)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "web-tab") as s:
            s.shell()
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/tab")
            wait_for(lambda: "/frame" in site.requests, 25, f"the page and its frame: {site.requests}")
            time.sleep(1.5 * base.TIME_SCALE)
            said = lambda: re.findall(r"webtab: ([^\n]*)", s.read_log("browser"))

            def says(what, do, why):
                """`do`, and what the page says of it, just that."""
                n = len(said())
                do()
                wait_for(lambda: len(said()) >= n + len(what), 5, f"{why}: said {said()[n:]}, not {what}")
                time.sleep(0.2 * base.TIME_SCALE)
                check(said()[n:] == what, f"{why}: said {said()[n:]}, not {what}")

            space = lambda: b.key(57)
            says(["on one"], b.tab, "Tab to the first link")
            wait_for(lambda: on_screen(s, RING, "ring") > 15, 5, "a ring round the link")
            says(["on press"], b.tab, "Tab past what can't be pressed")

            def hold():
                for down in (1, 0):
                    b.c.send(xbus_msg("com.freebsdx.Headless", HEADLESS_INJECT, struct.pack(INPUT_FMT, 2, 28, down, 0, 0)))
                    time.sleep(1.2)
            says(["click press"], hold, "Enter, held down, on the button")
            says(["click press"], space, "Space on the button")
            says(["on box"], b.tab, "Tab to the box")
            says(["click box", "box true"], space, "Space on the box")
            says(["on r1"], b.tab, "Tab to the radio buttons")
            says(["on r2", "click r2", "r2 true"], lambda: b.key(108), "Down in them")
            says(["on field"], b.tab, "Tab past the rest of them")
            check(on_screen(s, RING, "field") < 15, "the ring stayed when a field was come to")
            says(["field a"], lambda: b.type("a"), "typing in the field")
            says(["field false", "on trap"], b.tab, "Tab to what has a tabindex (and the field left tells of its change)")
            says(["kept"], b.tab, "Tab, which the page keeps")
            says(["on inside"], b.tab, "Tab into the frame")
            says(["click inside"], b.enter, "Enter in the frame")
            says(["on last"], b.tab, "Tab out of the frame")
            wait_for(lambda: on_screen(s, RING, "last") > 15, 5, "the last link scrolled into view, with its ring")
            says([], b.tab, "Tab past the last")
            wait_for(lambda: keyboard_on(b), 5, "the Browser's own bar to have the keyboard")
            says(["on last"], lambda: b.tab(shift=True), "Shift+Tab back into the page")
            says(["on inside"], lambda: b.tab(shift=True), "Shift+Tab into the frame")
            for _ in range(2):
                b.tab(shift=True)
            check(said()[-1] == "on field", f"Shift+Tab to the field: {said()[-4:]}")

            # Esc lets go, and Tab goes on from there; Enter follows a link.
            b.key(1)                                            # (Esc: no field has the keyboard)
            says(["on trap"], b.tab, "Tab after Esc, from where it was")
            for want in ("field", "r2", "box", "press", "one"):
                says([f"on {want}"], lambda: b.tab(shift=True), "Shift+Tab back up")
            b.enter()
            wait_for(lambda: "/one" in site.requests, 10, f"Enter to follow the link: {site.requests}")

            # What a script gives the keyboard to has it: a menu's item, by Enter on its button. And
            # in a text area Up and Down go by lines, as far along as they began.
            time.sleep(1.0 * base.TIME_SCALE)
            b.key(32, alt=True)                                 # Alt+D
            b.type(f"http://127.0.0.1:{site.port}/more")
            b.enter()
            wait_for(lambda: "/more" in site.requests, 15, "the second page")
            time.sleep(1.5 * base.TIME_SCALE)
            b.key(1)
            says(["on open"], b.tab, "Tab to the menu's button")
            says(["click open", "on item"], b.enter, "Enter on it, which opens the menu")
            wait_for(lambda: on_screen(s, RING, "item") > 60, 5, "the ring round the menu's item")
            says(["key item"], lambda: b.key(108), "a key, to the item")
            says(["click item"], b.enter, "Enter on the item")
            says(["on area"], b.tab, "Tab to the text area")

            def caret(key, want, shift=False):
                b.key(key, shift=shift)
                says([f"caret {want}"], lambda: b.key(66), f"key {key}")   # F8: the page says where it is
            b.key(107, ctrl=True)                               # Ctrl+End, of three lines: abcd, x, wxyz
            caret(103, "6 6")                                   # Up: the short line's end
            caret(103, "4 4")                                   # and as far along as it was
            caret(102, "0 0")                                   # Home: this line's
            caret(108, "5 5")
            caret(108, "7 7")
            caret(107, "7 11", shift=True)                      # Shift+End: all of it selected
            b.type("no")                                        # in its place; and back, and again
            for key, want in ((44, "7 11"), (21, "9 9"), (44, "7 11")):      # Ctrl+Z, Ctrl+Y
                b.key(key, ctrl=True)
                says([f"caret {want}"], lambda: b.key(66), f"Ctrl and key {key}")

            # The page's own button, on what's selected: it's known after the keyboard has left, and
            # what the script selects is selected when it's given back.
            says(["on bold"], b.tab, "Tab to the page's Bold")
            says(['bold "abcd\\nx\\n**wxyz**"', "on area"], space, "Space on it, with a word selected")
            says(["caret 9 13"], lambda: b.key(66), "what the script selected")
            b.type("k")
            says(["caret 10 10"], lambda: b.key(66), "a letter typed over it")

            # And it's told when that changes: with the keys, and with the caret alone.
            b.key(67)
            wait_for(lambda: said()[-1].startswith("told "), 5, f"what the page was told: {said()[-3:]}")
            b.key(102, shift=True)
            says(["told select area 7-10, selectionchange area 7-10"], lambda: b.key(67), "Shift+Home")
            b.key(107)
            says(["told selectionchange area 12-12"], lambda: b.key(67), "End")
            says(["told "], lambda: b.key(67), "nothing moved")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_webframegoes(work):
    """A page in a frame goes elsewhere by its own script, as login and payment boxes do: by
    its address, a form sent by its script (with the button's value), one posted, a link its
    script presses, and a reload. The page it's in stays. A frame that sends itself on for
    ever is stopped, and one can't take the window with nobody having clicked."""
    GREEN = (40, 180, 90)
    page = lambda script: b"<!doctype html><body style='margin:0'>" + script
    site = FakeWebServer(extra={
        "/top": page(b"""<script>addEventListener('message', (e) => { console.log('framegoes: ' + e.data); document.body.style.background = 'rgb(40,180,90)'; });</script>
<iframe src=/a width=200 height=100></iframe><iframe src=/loop width=50 height=50></iframe><iframe src=/taker width=50 height=50></iframe>
<iframe src=/shut sandbox='allow-scripts' width=50 height=50></iframe>"""),
        "/a": page(b"<script>setTimeout(() => { location.href = '/b?from=a'; }, 50)</script>"),
        "/b": page(b"""<form id=f action=/nowhere><input name=q value=1><button id=k name=k value=go formaction=/c>s</button></form>
<script>setTimeout(() => f.requestSubmit(k), 50)</script>"""),
        "/c": page(b"<form id=f method=post action=/d><input name=token value='x y'></form><script>f.submit()</script>"),
        "/thanks": page(b"<a id=l href=/e>on</a><script>setTimeout(() => l.click(), 50)</script>"),
        "/e": page(b"""<script>if (!sessionStorage.again) { sessionStorage.again = '1'; setTimeout(() => location.reload(), 50); } else parent.postMessage('done ' + location.pathname, '*');</script>"""),
        "/loop": page(b"<script>location.href = '/loop?' + Math.random()</script>"),
        "/taker": page(b"<a id=l href=/taken target=_top>x</a><form id=f action=/taken target=_top></form><script>setTimeout(() => { l.click(); f.submit(); }, 50)</script>"),
        "/shut": page(b"<form id=f action=/sent></form><script>f.submit()</script>"),
        "/taken": page(b"taken"), "/sent": page(b"sent")})
    for path in list(site.pages):
        if isinstance(site.pages[path], bytes):
            site.pages[path] = ("text/html", site.pages[path])
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webframegoes") as s:
            MouseDriver(s, "xshell")
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/top")
            said = lambda: re.findall(r"framegoes: ([^\n]*)", s.read_log("browser"))
            wait_for(lambda: said(), 30, "the frame to get through its pages")
            asked = [r for r in site.requests if r.split("?")[0] in ("/a", "/b", "/c", "/e")]
            check(said()[-1].startswith("done /e"), f"the frame ended elsewhere: {said()}")
            check(asked[:3] == ["/a", "/b?from=a", "/c?q=1&k=go"] and asked[3:] in (["/e", "/e"], ["/e"]), f"asked for {asked}")
            check([(p, b) for p, _, b in site.posts] == [("/d", "token=x+y")], f"posted {site.posts}")
            wait_for(lambda: on_screen(s, GREEN, "framegoes") > 1000, 10, "the page, still there, green")
            time.sleep(1.5)
            loops = sum(r.startswith("/loop") for r in site.requests)
            check(3 <= loops <= 45, f"the frame that goes on for ever was loaded {loops} times")
            check("/taken" not in " ".join(site.requests), "a frame took the window with nobody having clicked")
            check("/sent" not in " ".join(site.requests), "a sandboxed frame sent its form")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_webframekeys(work):
    """A code asked for in a frame, a box a digit, as banks and sign-ins do: its script moves
    the keyboard to the next box as each is filled. It can't take it from a field of the page
    that's being typed in."""
    BOX, FIELD = (240, 200, 40), (40, 180, 200)
    style = b"border:0;outline:0;color:#000"
    top = b"""<!doctype html><body style='margin:0;background:#fff'>
<input id=t style='position:absolute;left:0;top:200px;width:200px;height:60px;background:rgb(40,180,200);""" + style + b"""'>
<iframe src=/code width=400 height=100 style='border:0'></iframe><script>
t.addEventListener('input', () => { console.log('framekeys: top ' + t.value); document.querySelector('iframe').contentWindow.postMessage('steal', '*'); });
</script>"""
    code = b"""<!doctype html><body style='margin:0'>""" + b"".join(
        b"<input maxlength=1 style='position:absolute;left:%dpx;top:0;width:80px;height:80px;background:%s;%s'>" % (100 * i, b"rgb(240,200,40)" if i == 0 else b"#eee", style)
        for i in range(3)) + b"""<script>
const all = [...document.querySelectorAll('input')];
all.forEach((e, i) => e.addEventListener('input', () => { if (all[i + 1]) all[i + 1].focus(); else e.blur(); console.log('framekeys: code ' + all.map((x) => x.value).join('') + ' ' + all.indexOf(document.activeElement)); }));
addEventListener('message', () => { all[0].value = ''; all[0].focus(); });
</script>"""
    site = FakeWebServer(extra={"/top": ("text/html", top), "/code": ("text/html", code)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webframekeys") as s:
            MouseDriver(s, "xshell")
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/top")
            said = lambda: re.findall(r"framekeys: ([^\n]*)", s.read_log("browser"))
            wait_for(lambda: on_screen(s, BOX, "framekeys") > 300 and on_screen(s, FIELD, "framekeys") > 300, 25, "the boxes")
            b.ptr.click(*centre_of(s, BOX, "framekeys-box"))
            time.sleep(0.3)
            b.type("123")
            wait_for(lambda: len(said()) >= 3, 10, f"three digits (said {said()})")
            check(said() == ["code 1 1", "code 12 2", "code 123 -1"], f"the digits went {said()}")
            b.ptr.click(*centre_of(s, FIELD, "framekeys-field"))
            time.sleep(0.3)
            b.type("ab")
            wait_for(lambda: len(said()) >= 5, 10, f"two letters in the page (said {said()})")
            check(said()[3:] == ["top a", "top ab"], f"the frame took the keyboard from the page: {said()}")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_webautofocus(work):
    """A page that asks for the cursor in its field as it opens can be typed in at once, in
    Korean too, with nothing clicked; so can the field its script goes to next. A password
    it goes to is typed as it is, with no Korean made of it."""
    READY = (40, 180, 90)
    page = """<!doctype html><meta charset=utf-8><body style='margin:0;background:rgb(40,180,90)'>
<input id=a autofocus><input id=b><input id=p type=password><script>
const say = (e) => console.log('autofocus: ' + e.id + ' ' + e.value);
a.oninput = () => { say(a); if (a.value === '한 ') b.focus(); };
b.oninput = () => { say(b); if (b.value === '한 ') p.focus(); };
p.oninput = () => say(p);
</script>""".encode()
    site = FakeWebServer(extra={"/ask": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webautofocus") as s:
            MouseDriver(s, "xshell")
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            b = AppDriver(s, "browser", f"http://127.0.0.1:{site.port}/ask")
            said = lambda: re.findall(r"autofocus: ([^\n]*)", s.read_log("browser"))
            wait_for(lambda: on_screen(s, READY, "autofocus") > 1000, 25, "the page")
            time.sleep(1.0)
            b.key(57, " ", ctrl=True)                       # to Korean
            for name in ("a", "b"):
                for code, ch in ((34, "g"), (37, "k"), (31, "s"), (57, " ")):
                    b.key(code, ch)
                wait_for(lambda: any(t.startswith(f"{name} 한") for t in said()), 10, f"한 in {name} (said {said()})")
                time.sleep(0.5)
            for code, ch in ((34, "g"), (37, "k")):
                b.key(code, ch)
            wait_for(lambda: said() and said()[-1].startswith("p "), 10, f"the password typed (said {said()})")
            time.sleep(0.3)
            check(said()[-1] == "p gk", f"the password was made Korean: {said()}")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_webboxes(work):
    """A page's box with buttons of its own: one opens it with no script, OK closes it and
    says so, a press beside it closes it, and Escape closes the menu over it, then it."""
    OPEN, BOX, OK, MORE, MENU = (40, 180, 90), (240, 200, 40), (40, 90, 200), (200, 60, 160), (40, 190, 210)
    at = lambda left, top, w, h, c: f"border:0;padding:0;margin:0;position:absolute;left:{left}px;top:{top}px;width:{w}px;height:{h}px;background:rgb{c}"
    page = f"""<!doctype html><meta charset=utf-8><style>dialog::backdrop{{background:transparent}}</style><body style='margin:0;background:#fff'>
<button commandfor=d command=show-modal style='{at(20, 20, 100, 60, OPEN)}'></button>
<dialog id=d closedby=any style='{at(200, 120, 320, 220, BOX)};position:fixed'><form method=dialog>
<button value=yes style='{at(20, 20, 80, 50, OK)}'></button><button type=button popovertarget=m style='{at(120, 20, 80, 50, MORE)}'></button></form>
<div id=m popover style='{at(260, 240, 100, 60, MENU)};position:fixed'></div></dialog><script>
d.addEventListener('close', () => {{ console.log('boxes: closed ' + d.returnValue); d.returnValue = ''; }});
</script>""".encode()
    site = FakeWebServer(extra={"/boxes": ("text/html", page)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webboxes") as s:
            MouseDriver(s, "xshell")
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            b = MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/boxes")
            said = lambda: re.findall(r"boxes: ([^\n]*)", s.read_log("browser"))
            seen = lambda c: on_screen(s, c, "boxes") > 1000
            wait_for(lambda: seen(OPEN), 25, "the page")
            opener = centre_of(s, OPEN, "boxes-open")

            def opened():
                b.ptr.click(*opener)
                wait_for(lambda: seen(BOX), 8, "the box")
                time.sleep(0.4 * base.TIME_SCALE)
            opened()
            check(said() == [], f"the press that opened it closed it: {said()}")
            b.ptr.click(*centre_of(s, OK, "boxes-ok"))
            wait_for(lambda: said() == ["closed yes"], 8, f"OK closing it (said {said()})")
            wait_for(lambda: not seen(BOX), 8, "the box gone")
            opened()
            b.ptr.click(opener[0] + 30, opener[1] + 250)     # beside it: on nothing
            wait_for(lambda: said() == ["closed yes", "closed "], 8, f"a press beside closing it (said {said()})")
            wait_for(lambda: not seen(BOX), 8, "the box gone again")
            opened()
            b.ptr.click(*centre_of(s, MORE, "boxes-more"))
            wait_for(lambda: seen(MENU), 8, "the menu")
            b.key(1)
            wait_for(lambda: not seen(MENU), 8, "Escape closing the menu")
            time.sleep(0.5 * base.TIME_SCALE)
            check(seen(BOX) and len(said()) == 2, f"Escape closed the box with its menu: {said()}")
            b.key(1)
            wait_for(lambda: len(said()) == 3 and not seen(BOX), 8, f"Escape closing the box (said {said()})")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()


def s_webframes(work):
    """Frames as reCAPTCHA uses them: one hidden away (visibility:hidden, far off the page)
    is loaded all the same and laid out at its size for its script to measure; it finds
    the page's other frame by name (parent.frames.a) and they talk by postMessage, each
    answering the event's source. The page turns green once it's all been done."""
    GREEN, BLUE = (40, 180, 90), (40, 40, 220)
    top = b"""<!doctype html><title>Frames</title><body style='margin:0;background:rgb(220,40,40)'>
<iframe name="a" src="/a" width="200" height="100" style="border:0"></iframe>
<div style="visibility:hidden;position:absolute;top:-10000px;left:0"><iframe name="b" src="/b" width="400" height="300"></iframe></div>
<script>
addEventListener('message', (e) => {
  if (typeof e.data !== 'string' || !e.data.startsWith('done ')) return;
  console.log('webframes: ' + e.data);
  document.body.style.background = e.data === 'done 400 300 pong' ? 'rgb(40,180,90)' : 'rgb(40,40,220)';
});
</script>"""
    a = b"""<!doctype html><body style='margin:0;background:rgb(40,180,90)'><script>
addEventListener('message', (e) => { if (e.data && e.data.ping) e.source.postMessage('pong', '*'); });
</script>"""
    bf = b"""<!doctype html><body style='margin:0'><div id="d">Select all squares with <b>buses</b></div><script>
const r = document.body.getBoundingClientRect();
const size = Math.round(r.width) + ' ' + Math.round(innerHeight);
let answered = false;
addEventListener('message', (e) => {
  if (e.data !== 'pong' || answered) return;
  answered = true;
  parent.postMessage('done ' + size + ' pong', '*');
});
const ask = () => {
  if (answered) return;
  const other = parent.frames.a;
  if (other) other.postMessage({ ping: 1 }, '*');
  setTimeout(ask, 200);
};
ask();
</script>"""
    site = FakeWebServer(extra={"/top": ("text/html", top), "/a": ("text/html", a), "/b": ("text/html", bf)})
    try:
        os.environ["FBX_TEST_WEB_LOCAL"] = "1"
        with Session(work, "webframes") as s:
            MouseDriver(s, "xshell")
            wait_for(lambda: "Shell Surface CREATED (ID: 999)" in s.read_log("compositor"), 20, "the shell surface")
            MouseDriver(s, "browser", f"http://127.0.0.1:{site.port}/top")
            said = lambda: (re.findall(r"webframes: ([^\n]*)", s.read_log("browser")) or [""])[-1]
            wait_for(lambda: said(), 25, "the hidden frame to talk to the other (nothing said)")
            check(said() == "done 400 300 pong", f"the hidden frame measured or answered wrongly: {said()!r}")
            wait_for(lambda: on_screen(s, GREEN, "frames") > 1000, 10, "the page green")
            check(on_screen(s, BLUE, "frames-blue") == 0, "the page blue: something went wrong")
    finally:
        os.environ.pop("FBX_TEST_WEB_LOCAL", None)
        site.close()
