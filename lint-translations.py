#!/usr/bin/env python3
"""Every word the desktop asks to have translated is in the Korean catalog.

A word is asked for with fbx::xkit::tr("…") or trf("…", {…}), also as
tr(cond ? "…" : "…"). This finds each such literal in the desktop's C++
(apps, shell, xkit, the Browser's window) and fails on any that
sdk/xkit/locale/ko.lang doesn't have: it would show in English on a
Korean desktop. So does a whole sentence in a service (core/xserver/src),
which the app that gets it as an answer looks up. A literal joined to something else ("{0} " + what) is
built at run time and isn't checked.

    python3 scripts/lint-translations.py [repo-root] [--unused]

--unused also lists catalog words no literal asks for: many are reached
through a variable (a table, a helper that translates), so that list is
for reading, not a failure.
"""
import os
import re
import sys

# Asked for, and the same in every language: shown as they are.
KEEP = {
    "/path/to/App.xpkg": "an example path in a field",
    "/path/to/key.pub": "an example path in a field",
    "xpkg sign/verify/trust": "the command's own words",
    "#33AADA": "a colour's hex value",
    "rgb(51, 170, 218)": "a colour's value",
    "imap.example.com": "an example server",
    "smtp.example.com": "an example server",
    "UFS": "a file system's name",
    "FAT32": "a file system's name",
    "XTFS": "a file system's name",
}

# Where the desktop's own C++ is; tests ask for unknown words on purpose.
SKIP_DIRS = {".git", "tests", "third_party", "external", "kernel", "packaging"}

CALL = re.compile(r'(?<![\w.>])(?:fbx::xkit::)?(trf?)\(')
LITERAL = re.compile(r'"((?:[^"\\\n]|\\.)*)"')


def c_unescape(s):
    """A C++ literal's text, as the program has it (UTF-8)."""
    out = bytearray()
    i = 0
    raw = s.encode("utf-8")
    while i < len(raw):
        c = raw[i]
        if c == 0x5C and i + 1 < len(raw):            # backslash
            n = chr(raw[i + 1])
            if n == "x":
                j = i + 2
                while j < len(raw) and j < i + 4 and chr(raw[j]) in "0123456789abcdefABCDEF":
                    j += 1
                out.append(int(raw[i + 2:j], 16))
                i = j
                continue
            out += {"n": b"\n", "t": b"\t", "\\": b"\\", '"': b'"', "'": b"'"}.get(n, n.encode())
            i += 2
            continue
        out.append(c)
        i += 1
    return out.decode("utf-8", "replace")


def catalog(root):
    have = set()
    with open(os.path.join(root, "sdk/xkit/locale/ko.lang"), encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            m = re.search(r"(?<!\\)=", line)
            if not m:
                continue
            key = line[:m.start()]
            # As the translator reads it (translator.cc unescape).
            have.add(re.sub(r"\\([nt\\=])", lambda e: {"n": "\n", "t": "\t", "\\": "\\", "=": "="}[e.group(1)], key))
    return have


def without_comments(src):
    """The code with its comments blanked (lines kept): a comment's example tr("…") isn't asked for."""
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c == '"' or c == "'":
            j = i + 1
            while j < n and src[j] != c and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            out.append(src[i:j + 1])
            i = j + 1
        elif src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append("\n" * src.count("\n", i, j))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def argument(src, at):
    """The first argument of the call whose '(' is just before `at`: up to a top-level ',' or ')'."""
    depth, i = 0, at
    while i < len(src):
        c = src[i]
        if c == '"':
            m = LITERAL.match(src, i)
            if not m:
                return src[at:i]
            i = m.end()
            continue
        if c == "'":
            j = src.find("'", i + 1)
            while j > 0 and src[j - 1] == "\\" and src[j - 2] != "\\":
                j = src.find("'", j + 1)
            i = j + 1 if j > 0 else i + 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                return src[at:i]
            depth -= 1
        elif c == "," and depth == 0:
            return src[at:i]
        i += 1
    return src[at:]


def asked(arg):
    """The whole literals the argument can be: "a", or each branch of c ? "a" : "b"."""
    words = []
    for m in LITERAL.finditer(arg):
        before = arg[:m.start()].rstrip()
        after = arg[m.end():].lstrip()
        # Joined at run time, or one piece of "a" "b" / MACRO "b": not a whole word.
        if before.endswith(("+", '"', "==", "!=")) or after.startswith(("+", '"', "==", "!=")):
            continue
        if re.search(r"[\w)]$", before) and not before.endswith(("return",)):
            continue
        words.append(c_unescape(m.group(1)))
    return words


def sources(root):
    for top in ("apps", "core", "sdk"):
        for dirpath, dirs, files in os.walk(os.path.join(root, top)):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(("out", "."))]
            for fn in files:
                if fn.endswith((".cc", ".h", ".cpp")):
                    yield os.path.join(dirpath, fn)


# What a service of the desktop answers is whole sentences, in English; the app that shows one
# looks it up. So each has to be in the catalog, though no tr("…") names it.
SERVICES = "core/xserver/src"
SAID_TO_NOBODY = re.compile(r"LOG_|std::c(?:out|err|log)|printf|static_assert|runtime_error")


def answered(code):
    """(line, sentence) for every "Like this." in a service."""
    for n, line in enumerate(code.split("\n"), 1):
        if SAID_TO_NOBODY.search(line):
            continue
        for m in LITERAL.finditer(line):
            word = c_unescape(m.group(1))
            if not re.match(r"[A-Z][^\n=]* [^\n=]*[a-z)]\.$", word):
                continue
            if line[:m.start()].rstrip().endswith("+") or line[m.end():].lstrip().startswith(("+", '"')):
                continue                              # a piece of one, joined at run time
            yield n, word


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    root = os.path.abspath(args[0] if args else os.path.join(os.path.dirname(__file__), ".."))
    have = catalog(root)
    missing, used = {}, set()
    for path in sources(root):
        try:
            with open(path, encoding="utf-8") as f:
                src = f.read()
        except (UnicodeDecodeError, OSError):
            continue
        service = os.path.relpath(os.path.dirname(path), root) == SERVICES
        if "tr(" not in src and not service:
            continue
        code = without_comments(src)
        for line, word in answered(code) if service else ():
            used.add(word)
            if word not in have and word not in KEEP:
                missing.setdefault(word, f"{os.path.relpath(path, root)}:{line}")
        for m in CALL.finditer(code):
            for word in asked(argument(code, m.end())):
                if not re.search(r"[A-Za-z]{2}", word):
                    continue                          # a sign, a number: nothing to translate
                used.add(word)
                if word in have or word in KEEP:
                    continue
                line = code.count("\n", 0, m.start()) + 1
                missing.setdefault(word, f"{os.path.relpath(path, root)}:{line}")
    for word, where in sorted(missing.items(), key=lambda kv: kv[1]):
        print(f"{where}: not in ko.lang: {word!r}")
    if "--unused" in sys.argv:
        for word in sorted(have - used):
            print(f"unused (or asked through a variable): {word!r}")
    if missing:
        print(f"\n{len(missing)} word(s) would show in English on a Korean desktop: add them to sdk/xkit/locale/ko.lang"
              " (or, if a word is the same in every language, to KEEP in this script).")
        return 1
    print(f"ok: {len(used)} words asked for, all in ko.lang")
    return 0


if __name__ == "__main__":
    sys.exit(main())
