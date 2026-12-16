# remote-test

Tests the FreeBSD-X desktop from afar, as Android's and iOS's UI tests do a phone:
starts it, clicks, types, reads what apps show, takes pictures, writes a report.
Python's standard library only.

```sh
python3 scripts/remote-test/run.py doctor --target device    # is the machine ready?
python3 scripts/remote-test/run.py list
python3 scripts/remote-test/run.py run                       # all, hidden
python3 scripts/remote-test/run.py run --target device smoke # one suite, on the real screen
python3 scripts/remote-test/run.py run --host imac --target device   # there, by ssh; the report comes here
```

Reports go to `~/freebsdx-test-results/<time>-<target>/`: `index.html` with the
pictures, `junit.xml` for CI, and the logs of what failed. The pictures show the whole
screen, the Wi-Fi network's name included.

| Target | What runs | Like |
|---|---|---|
| `sim` | a `--headless` compositor | a simulator |
| `virtual` | all that `device` runs, without a screen: no root, no display driver | |
| `device` | the real screen, through xsessiond and the display driver | a phone on a cable |

`device` needs `xsessiond` and a display driver loaded (root, once per boot), and no
desktop in use. Each test gets a fresh desktop with a throwaway `$HOME`.

## On the real screen

A live desktop refuses `com.freebsdx.Headless`, which types and reads the screen, to
everyone. `freebsdx --remote-test=<file>` opens it to connections that show the file's
secret: 64 characters, made for the one run, readable by us alone, deleted once read. In
such a desktop there's no login, so the machine's own keyboard and mouse are ignored; no
sound; no sleep. `timeout(1)` ends it after 10 minutes, even if the runner or ssh is gone.

It says what the desktop gave the display, not what the panel shows: a broken cable or a
wrong colour on the glass passes.

## A test

A function in `suites/*.py`:

```python
@test
def calculator_by_mouse(t):
    """12 + 30 = 42, by clicking its buttons."""
    with App(t.d, "calculator") as app:
        for button in ("1", "2", "+", "3", "0", "="):
            app.tap(button)
        app.wait_text("42")
        t.shot()
```

`t.shot()` puts a picture in the report, `t.fact("...")` a measurement; `check(cond, why)`
fails. `@test(only=("device",))` is for some targets, `@test(each=fn)` runs per item.

`headless-e2e.py` next door has the deeper scenarios, hidden only; its plumbing is used here.
