"""An app under test: found by what it shows, worked as a user works it."""

import re
import signal
import time

from .target import check, e2e, wait_for

# Characters to key codes (evdev), US layout: what a keyboard would send.
_ROWS = (("1234567890-=", 2), ("qwertyuiop[]", 16), ("asdfghjkl;'`", 30), ("\\zxcvbnm,./", 43))
KEYS = {c: base + i for row, base in _ROWS for i, c in enumerate(row)}
SHIFTED = dict(zip('!@#$%^&*()_+{}:"~|<>?', "1234567890-=[];'`\\,./"))


class App(e2e.AppDriver):
    """App(target, "calculator"): started, and painting."""

    def __init__(self, target, name, *args):
        super().__init__(target.s, name, *args)
        self.target, self.origin = target, None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def type(self, text):
        for ch in text:
            low = SHIFTED.get(ch, ch.lower())
            check(ch == " " or low in KEYS, f"no key for {ch!r}")
            self.key(57 if ch == " " else KEYS[low], ch, shift=ch in SHIFTED or ch.isupper())
        time.sleep(0.3)

    def wait_text(self, want, timeout=5):
        """Until some text shown contains `want` (or matches it, a compiled pattern)."""
        found = (lambda t: want.search(t)) if isinstance(want, re.Pattern) else (lambda t: want in t)
        try:
            return wait_for(lambda: next((t for t in self.texts() if found(t)), None), timeout, f"{want!r}")
        except e2e.Failed as e:
            raise e2e.Failed(f"{e}; {self.name} shows {self.texts()[:15]}") from None

    def _pointer_in_window(self):
        self.screen()
        block = self.s.read_log(self.name).rsplit("[ui-dump] begin", 1)[1]
        return tuple(map(int, re.search(r"\[ui-dump\] pointer (-?\d+),(-?\d+)", block).groups()))

    def locate(self):
        """Where its window's content starts on the screen: the pointer put over it, the
        app says where in the window that is."""
        i = self.target.info()
        x, y = i["width"] // 2, i["height"] // 2
        seen = []
        for n in range(8):      # (a window just moved glides into place)
            dx = 9 * (n % 2)
            self.target.pointer.to(x + dx, y + dx)
            time.sleep(0.3)
            wx, wy = self._pointer_in_window()
            seen.append((x + dx - wx, y + dx - wy))
            if n and seen[-1] == seen[-2]:
                self.origin = seen[-1]
                return self.origin
        raise e2e.Failed(f"{self.name}'s window isn't under the pointer, or doesn't come to rest: {seen}")

    def tap(self, text, nth=0):
        """Click on a text it shows."""
        at = [(x, y) for x, y, t in self.screen() if t == text]
        check(len(at) > nth, f"{self.name} doesn't show {text!r}; it shows {self.texts()[:15]}")
        ox, oy = self.origin or self.locate()
        self.target.pointer.click(ox + at[nth][0] + 3, oy + at[nth][1] + 6)

    def drag_window(self, dx, dy, steps=20):
        """By its title bar, just above the content."""
        ox, oy = self.locate()
        self.target.pointer.drag(ox + 300, oy - 14, dx, dy, steps)
        before, self.origin = (ox, oy), None
        return before
