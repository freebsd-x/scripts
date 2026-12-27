#!/usr/bin/env python3
"""The SDK's reference: every public class and function of its headers, on one page.

    make-reference.py [--sdk DIR] [-o reference.html]     write it
    make-reference.py [--sdk DIR] --names                 only the names in it, one a line

DIR is the folder with xkit, x2d and x3d (default: ../sdk). The words are the headers' own
comments: what stands right above a declaration, or after it on its line. Private parts,
namespaces called detail, and functions' bodies are left out. It reads the way our headers
are written; it's no C++ compiler.
"""
import argparse, html, pathlib, re, sys

HERE = pathlib.Path(__file__).resolve().parent
LIBRARIES = [("xkit", "Windows and what's in them", "xkit/include/xkit"),
             ("x2d", "Drawing on a canvas", "x2d/include/x2d"),
             ("x3d", "3D scenes", "x3d/include/x3d")]
# What most apps start with, first; what the toolkit itself is made of, last.
FIRST = ["ui.h", "component.h", "application.h", "widget.h"]
INSIDE = {"element.h", "engine.h", "render_node.h", "overlay_layout.h", "touch_router.h", "lent_buffers.h",
          "shared_image.h", "focus_place.h", "layout.h", "a11y_phrasing.h", "xbus_client.h", "text_call.h"}

TOKEN = re.compile(r'''
    (?P<line>//[^\n]*) | (?P<block>/\*.*?\*/) | (?P<pre>^[ \t]*\#(?:\\\n|[^\n])*) |
    (?P<raw>R"(?P<mark>[^(\s]*)\(.*?\)(?P=mark)") | (?P<str>"(?:\\.|[^"\\\n])*") | (?P<num>\d(?:'?[\w.])*) |
    (?P<chr>'(?:\\.|[^'\\\n])+') | (?P<word>[A-Za-z_]\w*) | (?P<space>\s+) | (?P<sign>::|->|&&|[=!<+*/|-]=|\[\[|\]\]|.)
''', re.X | re.S | re.M)


class Item:
    """A declaration: how it's written, what's said of it, and what's in it (a class's)."""
    def __init__(self, code, kind, name, line):
        self.code, self.kind, self.name, self.line = code, kind, name, line
        self.words, self.after, self.inside = [], "", None


class Reader:
    def __init__(self, text):
        self.toks = []
        line = 1
        for m in TOKEN.finditer(text):
            kind = m.lastgroup if m.lastgroup != "mark" else "raw"
            if kind != "space":
                self.toks.append((kind, m.group(), line, line + m.group().count("\n"), m.start() - text.rfind("\n", 0, m.start()) - 1))
            line += m.group().count("\n")
        self.i = 0

    def skip_braces(self):
        """Past the } that closes the { at i."""
        depth = 0
        while self.i < len(self.toks):
            t = self.toks[self.i]
            if t[0] == "sign": depth += (t[1] == "{") - (t[1] == "}")
            self.i += 1
            if depth == 0: return

    def scope(self, shown=True):
        """What's declared up to the closing }, as a list of comments (lists of lines) and Items."""
        out, comment, last_line, public = [], [], 0, shown
        def said():
            nonlocal comment
            if comment and public: out.append(comment)
            comment = []
        while self.i < len(self.toks):
            kind, s, line, end, col = self.toks[self.i]
            if kind == "line" and re.match(r"//\s*(NOLINT|namespace\b)", s):              # not for readers
                self.i += 1
                continue
            if kind in ("line", "block"):
                previous = out[-1] if out and isinstance(out[-1], Item) else None
                if previous and not comment and line == previous.line:                # after it, on its line
                    previous.after = s[2:].strip().removesuffix("*/").strip()
                    previous.tail = (line, col)
                elif previous and not comment and getattr(previous, "tail", None) == (line - 1, col):
                    previous.after += " " + s[2:].strip()                             # and going on below it
                    previous.tail = (line, col)
                else:
                    if comment and line > last_line + 1: said()
                    text = s[2:] if kind == "line" else s[2:-2]
                    comment += [t.removeprefix(" ") for t in text.split("\n")]
                    last_line = end
                self.i += 1
                continue
            if comment and line > last_line + 1: said()
            if kind == "pre":
                self.i += 1
                said()
                continue
            if s == "}":
                self.i += 1
                break
            if s == ";":
                self.i += 1
                continue
            if s in ("public", "protected", "private") and self.toks[self.i + 1][1] == ":":
                said()
                public = shown and s != "private"
                self.i += 2
                continue
            item, hidden = self.declaration(public, bool(comment))
            if item and public and not hidden:
                item.words, comment = comment, []
                out.append(item)
            comment = []
        said()
        return out

    def declaration(self, shown, said):
        start, depth, toks = self.i, 0, []
        params = members = False                        # past the ( ) of a function; in a constructor's ": a_(…)"
        last_tok = ("sign", "", 0, 0, 0)
        item, called = None, ""                         # its name, where a function's ( begins
        template = angle = 0                            # in a template's < >, in a type's
        while self.i < len(self.toks):
            kind, s, line, end, _ = self.toks[self.i]
            if kind in ("line", "block", "pre"): self.i += 1; continue
            if s in "([" or s == "[[": depth += 1
            elif s in ")]" or s == "]]": depth -= 1
            words = [t[1] for t in toks]
            if words == ["template"] or template:                                      # its < >, which may hold =, class …
                if kind == "sign": template += s.count("<") - s.count(">")
            elif kind == "sign" and depth == 0 and "operator" not in words[-2:] and "=" not in words:
                angle = max(0, angle + (s == "<") - (s == ">"))
            if s == "(" and depth == 1 and not template and not angle and not params and "=" not in words[:-1] and self.bare(words)[-1:] not in ([], ["requires"]):
                called = words[-1]
            if s == ")" and depth == 0 and called: params = True
            if s == ";" and depth == 0: self.i += 1; break
            if s == ":" and depth == 0 and params: members = True
            if s == "{" and depth == 0:
                previous = last_tok
                plain = [w for w in self.bare(words)]
                if plain[:1] == ["namespace"] or plain[:2] == ["inline", "namespace"] or plain[:1] == ["extern"] and toks[-1][0] == "str":
                    name = "".join(plain[1:]).removeprefix("namespace")
                    self.i += 1
                    item = Item("namespace " + name, "namespace", name, line)
                    item.inside = self.scope(shown and bool(name) and "detail" not in name)
                    return item, not name or "detail" in name
                if plain[:1] and plain[0] in ("class", "struct", "union", "enum") and not params:
                    name = next((w for w in plain[1:] if re.fullmatch(r"[A-Za-z_]\w*", w) and w not in ("class", "struct", "alignas", "final")), "")
                    item = Item(self.code(toks), "enum" if plain[0] == "enum" else "class", name, line)
                    self.i += 1
                    if plain[0] == "enum":
                        self.i -= 1
                        item.inside = self.values()
                    else:
                        inner = Reader.__new__(Reader)
                        inner.toks, inner.i = self.toks, self.i
                        item.inside = inner.scope(shown)
                        self.i = inner.i
                    while self.i < len(self.toks) and self.toks[self.i][1] != ";": self.i += 1
                    if self.i < len(self.toks): item.line = self.toks[self.i][2]; self.i += 1
                    return item, False
                body = params and not (members and (previous[0] == "word" or previous[1] == ">"))
                begin = self.i
                self.skip_braces()
                last_tok = ("sign", "}", line, line, 0)
                if body: end = self.toks[self.i - 1][2]; break
                if not params:                                     # a value's beginning, as written if it's short
                    held = self.code([t for t in self.toks[begin + 1:self.i - 1] if t[0] not in ("line", "block")])
                    toks.append(("sign", "{" + (held if len(held) <= 40 else "…") + "}", line, line, 0))
                continue
            if not members or s == "=": toks.append(self.toks[self.i])
            last_tok = self.toks[self.i]
            self.i += 1
        words = self.bare([t[1] for t in toks])
        if not words: return None, True
        last = self.toks[self.i - 1][2]
        code = self.code(toks)
        if words[0] in ("friend", "static_assert", "extern") or (words[0] in ("class", "struct", "enum", "union") and not params):
            return None, True                                                          # (a promise of a class to come)
        if "override" in words and not said: return None, True                          # (its base says it)
        if words[-2:] == ["=", "delete"] or "~" in words or re.search(r"\)\s*(const\s*)?&&$", code): return None, True
        if words[0] == "using" and "=" not in words: return None, True
        if words[0] == "using": name, params = words[1], False
        elif params and "operator" in words: name = re.match(r"operator\s*(\(\)|[^\w\s(]+|[^(]+)", code[code.index("operator"):]).group().strip()
        elif params: name = called
        else:
            names, nested, skip = [], 0, False                 # "float a = 0, b{1}" is two
            for w in words + [","]:
                if w == "=": skip = True
                if skip and w in ("<", ">"): continue
                nested += (w in ("(", "[", "<", "{")) - (w in (")", "]", ">", "}"))
                if w == "," and nested <= 0:
                    names.append(last_word)
                    nested, skip = 0, False
                elif not skip and nested <= 0 and re.fullmatch(r"[A-Za-z_]\w*", w): last_word = w
            name = " ".join(names)
        return Item(code, "function" if params else "value", name, last), False

    def values(self):
        """An enum's names, each with what's said of it."""
        out, comment, fresh, depth = [], [], True, 0
        self.i += 1
        while self.i < len(self.toks):
            kind, s, line, end, _ = self.toks[self.i]
            self.i += 1
            if s == "}" and depth == 0: break
            if kind in ("line", "block"):
                text = s[2:].strip().removesuffix("*/").strip()
                if out and out[-1].line == line: out[-1].after = (out[-1].after + " " + text).strip()
                else: comment.append(text)
            elif s == "," and depth == 0: fresh = True
            else:
                depth += (s in "({") - (s in ")}")
                if fresh:
                    out.append(Item(s, "name", s, line))
                    out[-1].words, comment, fresh = comment, [], False
                else: out[-1].code += (" " if s == "=" or out[-1].code.endswith("=") else "") + s
        return out

    @staticmethod
    def bare(words):
        """Without attributes and a template's < >."""
        out, attribute, i = [], 0, 0
        for w in words:
            if w == "[[": attribute += 1
            if not attribute: out.append(w)
            if w == "]]": attribute -= 1
        if out[:1] == ["template"]:
            depth = 0
            for i, w in enumerate(out[1:], 1):
                depth += w.count("<") - w.count(">")
                if depth == 0: break
            out = out[i + 1:]
            while out[:1] == ["requires"]:
                depth = 0
                for i, w in enumerate(out[1:], 1):                 # (…), or a::concept<…>
                    depth += (w in "(<") - (w in ")>")
                    if depth == 0 and w in ")>": break
                out = out[i + 1:]
        return out

    @staticmethod
    def code(toks):
        out, before, attribute = "", None, 0
        for t in toks:
            if t[1] == "[[": attribute += 1
            if attribute or t[1] in ("noexcept", "inline", "override"):
                if t[1] == "]]": attribute -= 1
                before = before if before is None else (before[0], before[1], t[2], t[3], None)
                continue
            w, p = t[1], before[1] if before else ""
            glued = not out or (p == "operator" and t[0] == "sign") or (w in (",", ")", "]", ">", ";", "::", "->", ".")) or (len(w) > 1 and w[0] == "{") or p in ("(", "[", "<", "::", "->", ".", "~", "!") or \
                (w in ("(", "[", "<") and p not in ("=", ",", "return", "&&", "requires")) or (w in ("&", "*", "&&") and p not in ("=", ")")) or (w == "..." ) or \
                (w == "." and p == ".") or (p == "-" and len(out) > 1 and out[-2:-1] in ("(", " ", "="))
            out += ("" if glued else " ") + w
            before = t
        out = re.sub(r"\)( const)? ?&$", r")\1", out)
        return re.sub(r"\s+", " ", out).replace("{ }", "{}").replace(". ..", "...").replace("> ::", ">::").strip()


def headers(sdk):
    for library, about, folder in LIBRARIES:
        files = sorted((sdk / folder).glob("*.h"))
        order = {n: i for i, n in enumerate(FIRST)}
        files.sort(key=lambda f: (f.name in INSIDE, order.get(f.name, len(FIRST)), f.name))
        yield library, about, files


def flat(items, within=""):
    """Out of the namespaces; what's in one of its own (not just fbx::xkit) after its name."""
    before = within
    for it in items:
        if isinstance(it, Item) and it.kind == "namespace":
            yield from flat(it.inside, it.name.removeprefix("fbx::") if not within else within + "::" + it.name)
            before = None
        else:
            if before != within or isinstance(it, Item) and flat.now != within: yield within
            before = flat.now = within
            yield it


def read(path):
    text = path.read_text()
    flat.now = ""
    items = [i for i in flat(Reader(text).scope())]
    intro = []
    body = re.sub(r"^\s*#pragma once\n", "", text)
    if body.lstrip().startswith("//") and (m := re.match(r"\s*((?://[^\n]*\n)+)(?=\s*(?:\n|#))", body)):
        intro = [l[2:].removeprefix(" ") for l in m.group(1).strip().split("\n")]
        items = [i for n, i in enumerate(items) if n > 1 or i != intro]
        intro[0] = re.sub(r"^(xkit/|x2d/|x3d/)?\w+\.h\s*(:|—|-)\s*", "", intro[0])
        intro[0] = intro[0][:1].upper() + intro[0][1:]
    return intro, items


# ── The page ────────────────────────────────────────────────────────────────────────

def words(lines):
    """A comment as paragraphs: what's further in is code, "- " a list."""
    out, para, code, points = [], [], [], []
    esc = lambda t: re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(t, quote=False))
    def close(which="all"):
        nonlocal para, code, points
        if para: out.append(f"<p>{esc(' '.join(para))}</p>"); para = []
        if code and which != "code":
            while code and not code[-1].strip(): code.pop()
            margin = min((len(l) - len(l.lstrip()) for l in code if l.strip()), default=0)
            out.append("<pre>" + html.escape("\n".join(l[margin:] for l in code), quote=False) + "</pre>"); code = []
        if points and which != "points": out.append("<ul>" + "".join(f"<li>{esc(p)}</li>" for p in points) + "</ul>"); points = []
    for l in lines:
        l = l.rstrip()
        if m := re.match(r"\s*[-•] (.*)", l): 
            if code: close()
            if para: close("points")
            points.append(m.group(1))
        elif points and l.startswith("  "): points[-1] += " " + l.strip()
        elif l.startswith("   ") or (code and not l): 
            if not code: close()
            code.append(l)
        elif not l: close()
        elif m := re.match(r"[─═—=-]{2,}\s*(.*?)\s*[─═—=-]*$", l):
            close()
            if m.group(1): out.append(f"<h4>{esc(m.group(1))}</h4>")
        else:
            if code or points: close()
            para.append(l)
    close()
    return "".join(out)


class Page:
    def __init__(self, known):
        self.known = known

    def link(self, code, own=""):
        def one(m):
            w = m.group()
            return f'<a href="#{self.known[w]}">{w}</a>' if w in self.known and w != own else w
        return re.sub(r"(?<![\w&])[A-Z]\w+", one, html.escape(code, quote=False))

    def block(self, items):
        """Declarations one below another with nothing between them, and what's said of them."""
        said = words(items[0].words)
        lines = "".join(f'<span id="{i.id}">{self.link(i.code)}</span>' + (f' <i>// {html.escape(i.after, quote=False)}</i>' if i.after else "") + "\n" for i in items)
        return f'<div class="d" data-n="{html.escape(" ".join(i.name for i in items).lower())}"><pre class="s">{lines.rstrip()}</pre>{said}</div>'

    def items(self, items):
        out, group, shown_in = [], [], None
        def close():
            nonlocal group
            if group: out.append(self.block(group)); group = []
        for it in items:
            if isinstance(it, str):
                close()
                if it and it != shown_in: out.append(f'<p class="ns">In <code>fbx::{html.escape(it)}</code></p>')
                shown_in = it or shown_in
            elif not isinstance(it, Item):
                close()
                out.append(f'<div class="t">{words(it)}</div>')
            elif it.kind in ("class", "enum"):
                close()
                inside = self.items(it.inside) if it.kind == "class" else \
                    "<table>" + "".join(f"<tr><td><code>{html.escape(v.code)}</code></td><td>{html.escape(' '.join(v.words + [v.after]).strip(), quote=False)}</td></tr>" for v in it.inside) + "</table>"
                out.append(f'<section class="c" id="{it.id}" data-n="{it.name.lower()}"><h3>{html.escape(it.name)}</h3>'
                           f'<pre class="s">{self.link(it.code, it.name)}</pre>{words(it.words)}{f"<p>{html.escape(it.after, quote=False)}</p>" if it.after else ""}{inside}</section>')
            else:
                if group and (it.words or it.line > group[-1].line + 1 + it.code.count("\n")): close()
                group.append(it)
        close()
        return "".join(out)


STYLE = """
:root{--bg:#fff;--ink:#1b1b1f;--dim:#5c5f66;--line:#e2e4e9;--code:#f4f5f8;--link:#0b5cad;--side:#f8f9fb}
@media (prefers-color-scheme:dark){:root{--bg:#1c1d21;--ink:#ececf0;--dim:#a3a7b0;--line:#34363d;--code:#26282e;--link:#7db8f5;--side:#212227}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 sans-serif}
a{color:var(--link);text-decoration:none}a:hover{text-decoration:underline}
nav{position:fixed;left:0;top:0;bottom:0;width:280px;overflow-y:auto;background:var(--side);border-right:1px solid var(--line);padding:16px}
nav input{width:100%;padding:8px 10px;font-size:14px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--ink)}
nav h2{font-size:13px;margin:18px 0 4px}nav a{display:block;padding:2px 0;font-size:13px}nav .in{color:var(--dim);font-size:12px;margin:10px 0 2px}
main{margin-left:280px;padding:24px 40px 80px;max-width:1060px}
h1{font-size:26px;margin:0 0 8px}h2.h{font-size:20px;margin:48px 0 8px;padding-top:16px;border-top:1px solid var(--line)}
h3{font-size:17px;margin:0 0 6px}h4{font-size:14px;margin:18px 0 4px}p{margin:6px 0}.d>p,.d>ul{color:var(--dim)}
pre,code{font:13px/1.5 monospace}pre{background:var(--code);border-radius:6px;padding:8px 12px;margin:6px 0;white-space:pre-wrap;overflow-wrap:anywhere}
code{background:var(--code);border-radius:3px;padding:0 3px}pre.s i{color:var(--dim);font-style:normal}
section.c{margin:26px 0;padding:14px 18px;border:1px solid var(--line);border-radius:8px}.d{margin:14px 0}.ns{color:var(--dim)}
td{vertical-align:top;padding:3px 14px 3px 0}.off{display:none}
@media (max-width:800px){nav{position:static;width:auto;height:240px}main{margin:0;padding:16px}}
"""
SCRIPT = """
var box=document.getElementById('q'),all=[].slice.call(document.querySelectorAll('.d,.c')),
files=[].slice.call(document.querySelectorAll('article')),texts=[].slice.call(document.querySelectorAll('.t'));
box.addEventListener('input',function(){
  var q=box.value.trim().toLowerCase();
  all.forEach(function(e){e.classList.toggle('off',!!q&&e.getAttribute('data-n').indexOf(q)<0)});
  if(q)all.forEach(function(e){if(e.classList.contains('off'))return;
    if(e.classList.contains('c'))[].forEach.call(e.querySelectorAll('.d,.c'),function(x){x.classList.remove('off')});
    for(var p=e.parentNode;p&&p.classList;p=p.parentNode)p.classList.remove('off')});
  texts.forEach(function(e){e.classList.toggle('off',!!q)});
  files.forEach(function(f){f.classList.toggle('off',!!q&&!f.querySelector('.d:not(.off),.c:not(.off)'))});
});
"""


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--sdk", type=pathlib.Path, default=HERE.parent / "sdk")
    a.add_argument("-o", dest="out", type=pathlib.Path, default=pathlib.Path("reference.html"))
    a.add_argument("--names", action="store_true")
    a = a.parse_args()
    known, used, pages, names = {}, set(), [], []
    def mark(items, within):
        for it in items:
            if isinstance(it, str): within = [w for w in it.split("::")[1:] if w]
            if not isinstance(it, Item): continue
            it.id = base = re.sub(r"\W+", "-", "-".join(within + [it.name])).strip("-") or "x"
            n = 1
            while it.id in used: n += 1; it.id = f"{base}-{n}"
            used.add(it.id)
            for n in it.name.split() if it.kind == "value" else [it.name]: names.append("::".join(within + [n]))
            if it.kind == "enum": names.extend("::".join(within + [it.name, v.name]) for v in it.inside)
            if it.kind in ("class", "enum") or it.code.startswith("using"): known.setdefault(it.name, it.id)
            if it.kind == "class": mark(it.inside, within + [it.name])
    for library, about, files in headers(a.sdk):
        for f in files:
            intro, items = read(f)
            if any(isinstance(i, Item) for i in items):
                mark(items, [])
                pages.append((library, about, f.name, intro, items))
    if not pages: sys.exit(f"make-reference: no headers in {a.sdk}")
    if a.names: return print("\n".join(names))
    page, side, body, now = Page(known), [], [], (None, None)
    for library, about, name, intro, items in pages:
        if library != now[0]: side.append(f"<h2>{library}: {about}</h2>")
        if (name in INSIDE) and now != (library, True): side.append('<div class="in">What the toolkit is made of</div>')
        now = (library, name in INSIDE)
        side.append(f'<a href="#{library}-{name}">{name}</a>')
        body.append(f'<article><h2 class="h" id="{library}-{name}">{library}/{name}</h2>{words(intro)}{page.items(items)}</article>')
    a.out.write_text(f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>FreeBSD-X SDK reference</title><style>{STYLE}</style></head>
<body><nav><input id="q" type="search" placeholder="Find a class or function" aria-label="Find a class or function">{''.join(side)}</nav>
<main><h1>FreeBSD-X SDK reference</h1><p>Every public class and function of the toolkit (xkit), the canvas (x2d) and 3D (x3d), with what the
headers say of them. New here? Begin with the guides beside this page, or an example in Code.</p>{''.join(body)}</main><script>{SCRIPT}</script></body></html>
""")
    print(f"{a.out}: {len(names)} names from {len(pages)} headers")


if __name__ == "__main__":
    main()
