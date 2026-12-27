#!/usr/bin/env python3
"""Tests of make-reference.py: a header with each of the shapes ours have, read and shown."""
import html, pathlib, re, subprocess, sys, tempfile

SCRIPT = pathlib.Path(__file__).resolve().parent / "make-reference.py"
HEADER = r'''// xkit/thing.h: things.
#pragma once
#include <string>
namespace fbx::xkit {
class Later;
namespace detail { void hidden(); }

// Which way.
enum class Way : uint8_t { Up, Down };   // two of them

// A thing.
//
//     Thing t{1};
class Thing : public Base {
public:
    using Done = std::function<void(int)>;
    explicit Thing(int a, Done done = {}) noexcept : a_(a), b_{a}, done_(std::move(done)) {}
    [[nodiscard]] int first() const noexcept { return a_ < 3 ? a_ : 3; }   // right after a list
    // Said once.
    void set(int a) noexcept;
    void set(int a, int b) noexcept;

    [[nodiscard]] const std::function<void(int)>& done() const noexcept { return done_; }
    void draw() noexcept override;
    Thing(const Thing&) = delete;
    template <class T> requires std::derived_from<T, Base> void take(T&& t) { t(); }
    bool operator==(const Thing&) const = default;
    float wide = 1, high{2};
    float turn = degrees(45);
    std::function<void()> on_tap;
protected:
    virtual void moved() = 0;
private:
    // Not for others.
    int a_, b_;
    Done done_;
};

namespace inner { int within(const char* s = "}{"); }
}  // namespace fbx::xkit
'''
WANTED = """Way Way::Up Way::Down Thing Thing::Done Thing::Thing Thing::first Thing::set Thing::set Thing::done
Thing::take Thing::operator== Thing::wide Thing::high Thing::turn Thing::on_tap Thing::moved inner::within""".split()


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], check=True, capture_output=True, text=True).stdout


with tempfile.TemporaryDirectory() as d:
    sdk = pathlib.Path(d)
    (sdk / "xkit/include/xkit").mkdir(parents=True)
    (sdk / "xkit/include/xkit/thing.h").write_text(HEADER)
    names = run("--sdk", sdk, "--names").split()
    assert names == WANTED, f"names: {names}"
    run("--sdk", sdk, "-o", sdk / "r.html")
    page = (sdk / "r.html").read_text()
    text = html.unescape(re.sub(r"<[^>]+>", "", page.split("<main>")[1]))
    for shown in ("Things.", "Thing t{1};", "explicit Thing(int a, Done done = {})", "right after a list", "Said once.",
                  "void set(int a)\nvoid set(int a, int b)", "float wide = 1, high{2}", "virtual void moved() = 0", "In fbx::xkit::inner"):
        assert shown in text, f"not on the page: {shown}"
    for hidden in ("Not for others", "a_", "hidden", "= delete", "namespace fbx"):
        assert hidden not in text.split("</html>")[0], f"on the page: {hidden}"
    ids = re.findall(r' id="([^"]+)"', page)
    assert len(ids) == len(set(ids)), "an id twice"
    assert set(re.findall(r'href="#([^"]+)"', page)) <= set(ids), "a link to nowhere"

# The real headers: read whole, and what every app uses is there.
names = set(run("--names").split())
missing = {"XApplication::Run", "ui::Column", "ui::Button", "Component::setState", "TextWidget::setText", "Painter::fill"} - names
assert not missing, f"missing: {missing}"
print(f"ok: {len(names)} names")
