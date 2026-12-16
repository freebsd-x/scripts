"""Every app opens, paints and stays up."""

import time

from fbxtest.runner import test
from fbxtest.target import check, e2e
from fbxtest.ui import App


@test(each=lambda: [n for n, _ in e2e.built_apps() if n != "gpudemo"])   # (draws by itself: no text to read)
def opens(t, name):
    """The app opens, shows some text, and is still there two seconds on."""
    before = t.d.capture()
    with App(t.d, name) as app:
        time.sleep(2)
        check(app.p.poll() is None, f"it ended: {t.d.tail(name)}")
        check(app.texts(), "it shows no text")
        changed = t.shot().differs(before)
        check(changed > 0.05, f"only {changed:.1%} of the screen changed")
