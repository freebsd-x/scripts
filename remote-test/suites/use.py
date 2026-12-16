"""What a person does: click, type, move windows."""

from fbxtest.runner import test
from fbxtest.target import check
from fbxtest.ui import App


@test
def calculator_by_mouse(t):
    """12 + 30 = 42, by clicking its buttons."""
    with App(t.d, "calculator") as app:
        for button in ("1", "2", "+", "3", "0", "="):
            app.tap(button)
        app.wait_text("42")
        t.shot()


@test
def typing_shows(t):
    """Typed text shows in the editor, every letter once and in order."""
    text = "The quick brown fox, 1234567890 times (really)!"
    with App(t.d, "texteditor") as app:
        app.locate()
        t.d.pointer.click(app.origin[0] + 300, app.origin[1] + 200)
        app.type(text)
        app.wait_text(text)
        t.shot()


@test
def window_follows_drag(t):
    """A window dragged by its title bar ends up where it was taken."""
    with App(t.d, "calculator") as app:
        t.shot("before")
        ox, oy = app.drag_window(-120, 60)
        x, y = app.locate()
        t.shot("after")
        check(abs(x - ox + 120) <= 1 and abs(y - oy - 60) <= 1, f"it moved by {x - ox},{y - oy}, not -120,60")
