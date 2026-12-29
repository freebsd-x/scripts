#!/usr/bin/env python3
"""Typed colours, text sizes and corner radii in the apps and the shell: the count may
only go down.

The design guide (sdk/xkit/docs/DESIGN.md) wants every colour from the theme's roles
(setColor(ThemeRole::TextSecondary)), and sizes and radii from its few named values.
This counts what's typed in instead, area by area (each app, the shell, the login and
lock screens, the Browser's window), and fails when an area has more than
scripts/design-counts.txt says: new code takes the theme's. When an area has fewer,
it says so; run with --update to write the new counts down, so they can't come back.

What's counted (comments and strings left out):
  colour  Color{…} or Color(…) of three or four numbers, or {…} of three or four
          numbers from 0 to 1 with at least one decimal ({0.12f, 0.17f, 0.27f, 1.0f})
  size    setFontSize(12), make_shared<TextWidget>(…, 13.0f), and an app's own text
          helpers called with a number: label("…", 12.0f), text(…, 15.0f)
  radius  setBorderRadius(8), and radius = 8

    python3 scripts/lint-design.py [repo-root] [--update] [--list AREA]

--list AREA prints each one counted in that area, file and line, to convert from.
"""
import os
import re
import sys

KINDS = ("colour", "size", "radius")
COUNTS = "scripts/design-counts.txt"
SKIP_DIRS = {".git", "tests", "third_party", "external", "build", "out"}
SOURCES = (".cc", ".cpp", ".h", ".hpp")

NUM = r"(?:\d+\.?\d*|\.\d+)f?"
PATTERNS = {
    "colour": [
        re.compile(r"\bColor\s*[{(]\s*(" + NUM + r")\s*,\s*(" + NUM + r")\s*,\s*(" + NUM + r")\s*(?:,\s*(" + NUM + r")\s*)?[})]"),
        re.compile(r"\{\s*(" + NUM + r")\s*,\s*(" + NUM + r")\s*,\s*(" + NUM + r")\s*(?:,\s*(" + NUM + r")\s*)?\}"),
    ],
    "size": [
        re.compile(r"\bsetFontSize\(\s*" + NUM + r"\s*\)"),
        re.compile(r"make_shared<(?:fbx::xkit::)?TextWidget>\((?:[^;()]|\([^;()]*\))*?,\s*" + NUM + r"\s*[,)]"),
        re.compile(r"(?<![\w.>:])(?:label|text|caption|title|heading)\(\s*(?:[^;(),]|\([^;()]*\))+,\s*" + NUM + r"\s*[,)]"),
    ],
    "radius": [
        re.compile(r"\bsetBorderRadius\(\s*" + NUM + r"\s*\)"),
        re.compile(r"\b\w*radius\w*\s*=\s*" + NUM + r"\s*;", re.IGNORECASE),
    ],
}


def areas(root):
    """(area, folder): each app, the shell, the login and lock screens, the Browser's window, the toolkit."""
    out = []
    apps = os.path.join(root, "apps")
    for name in sorted(os.listdir(apps)) if os.path.isdir(apps) else []:
        if name.endswith(".xapp"):
            out.append((name[:-5], os.path.join(apps, name)))
    for name in ("xshell", "xlogin", "lockscreen"):
        out.append((name, os.path.join(root, "core", name)))
    out.append(("browser-window", os.path.join(root, "sdk", "xweb", "tools", "xweb_view.cc")))
    # The toolkit's own widgets, which every app gets: its sources and headers (not the
    # palette itself, theme.h, where the colours are named).
    out.append(("xkit", os.path.join(root, "sdk", "xkit", "src")))
    out.append(("xkit-headers", os.path.join(root, "sdk", "xkit", "include", "xkit")))
    return [(a, p) for a, p in out if os.path.exists(p)]


def blank(text):
    """The source with comments and strings blanked (lines kept, for line numbers)."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i)); i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append("".join(ch if ch == "\n" else " " for ch in text[i:j])); i = j
        elif c == 'R' and text.startswith('R"', i):
            m = re.match(r'R"([^(\s]*)\(', text[i:])
            if not m:
                out.append(c); i += 1; continue
            end = text.find(")" + m.group(1) + '"', i)
            j = n if end < 0 else end + len(m.group(1)) + 2
            out.append('""' + "".join("\n" for ch in text[i:j] if ch == "\n")); i = j
        elif c in "\"'":
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            out.append(c + " " * max(0, j - i - 1) + (c if j < n else "")); i = j + 1
        else:
            out.append(c); i += 1
    return "".join(out)


def is_colour(groups):
    vals = [g for g in groups if g is not None]
    nums = [float(v.rstrip("f")) for v in vals]
    return all(0.0 <= x <= 1.0 for x in nums)


def found(path):
    """[(kind, line, text)] in one file."""
    try:
        src = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return []
    code = blank(src)
    hits = []
    for kind, pats in PATTERNS.items():
        seen = set()
        for k, pat in enumerate(pats):
            for m in pat.finditer(code):
                if kind == "colour":
                    if not is_colour(m.groups()):
                        continue
                    if k == 1 and not any(g and "." in g for g in m.groups()):
                        continue
                if any(s <= m.start() < e for s, e in seen):
                    continue
                seen.add((m.start(), m.end()))
                line = code.count("\n", 0, m.start()) + 1
                hits.append((kind, line, " ".join(m.group(0).split())))
    return hits


# (The palette: where colours, sizes and radii get their names. The start-up sound: the
# loudness of its notes, three numbers like a colour's.)
NOT_COUNTED = {"theme.h", "audio_player.cc"}


def files(folder):
    if os.path.isfile(folder):
        yield folder
        return
    for dirpath, dirnames, names in os.walk(folder):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("out"))
        for name in sorted(names):
            if name.endswith(SOURCES) and name not in NOT_COUNTED:
                yield os.path.join(dirpath, name)


def count(root):
    result, where = {}, {}
    for area, folder in areas(root):
        c = dict.fromkeys(KINDS, 0)
        where[area] = []
        for path in files(folder):
            for kind, line, text in found(path):
                c[kind] += 1
                where[area].append((kind, os.path.relpath(path, root), line, text))
        result[area] = c
    return result, where


def read_counts(path):
    kept = {}
    try:
        for line in open(path, encoding="utf-8"):
            line = line.split("#", 1)[0].split()
            if len(line) == 4:
                kept[line[0]] = dict(zip(KINDS, map(int, line[1:])))
    except OSError:
        pass
    return kept


def write_counts(path, counts):
    with open(path, "w", encoding="utf-8") as f:
        f.write("# Typed colours, text sizes and corner radii, area by area (scripts/lint-design.py).\n"
                "# They may only go down: take the theme's roles and named sizes instead.\n"
                "# area colour size radius\n")
        for area in sorted(counts):
            c = counts[area]
            f.write(f"{area} {c['colour']} {c['size']} {c['radius']}\n")


def main(argv):
    args = [a for i, a in enumerate(argv[1:], 1) if not a.startswith("--") and argv[i - 1] != "--list"]
    root = os.path.abspath(args[0] if args else os.path.join(os.path.dirname(__file__), ".."))
    counts, where = count(root)
    if "--list" in argv:
        area = argv[argv.index("--list") + 1]
        for kind, path, line, text in where.get(area, []):
            print(f"{path}:{line}: {kind}: {text}")
        return 0
    path = os.path.join(root, COUNTS)
    if "--update" in argv:
        write_counts(path, counts)
        total = {k: sum(c[k] for c in counts.values()) for k in KINDS}
        print(f"lint-design: written to {COUNTS}: {total['colour']} colours, {total['size']} sizes, {total['radius']} radii")
        return 0
    kept = read_counts(path)
    rose, fell = [], []
    for area in sorted(counts):
        now, was = counts[area], kept.get(area)
        if was is None:
            if any(now.values()):
                rose.append(f"{area}: a new area with {now['colour']} colours, {now['size']} sizes, "
                            f"{now['radius']} radii typed in (take the theme's; or --update to write it down)")
            continue
        for kind in KINDS:
            if now[kind] > was[kind]:
                rose.append(f"{area}: {now[kind]} typed {kind}s, {was[kind]} before "
                            f"(lint-design.py --list {area} shows them)")
            elif now[kind] < was[kind]:
                fell.append(f"{area}: {kind} {was[kind]} -> {now[kind]}")
    for line in fell:
        print(f"lint-design: fewer, good: {line} (run with --update to keep it so)")
    if rose:
        for line in rose:
            print(f"lint-design: more: {line}")
        print("lint-design: new code takes the theme's colours, sizes and radii (sdk/xkit/docs/DESIGN.md)")
        return 1
    total = {k: sum(c[k] for c in counts.values()) for k in KINDS}
    print(f"lint-design: OK ({total['colour']} colours, {total['size']} sizes, {total['radius']} radii typed in, none more)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
