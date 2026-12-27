# scripts

Helper scripts for the FreeBSD-X workspace.

Part of **FreeBSD-X**, a GUI platform for FreeBSD. The full workspace is a
multi-repo project assembled with the [`repo`](https://gerrit.googlesource.com/git-repo)
tool:

```sh
repo init -u https://github.com/freebsd-x/manifest.git
repo sync
```

## Testing

| Script | What it checks |
|---|---|
| `sanitize-tests.sh` | builds the xserver + xkit test binaries in `out-asan/` and runs them under ASan + UBSan |
| `headless-e2e.py` | end-to-end scenarios against a real headless compositor, shell and apps: file opening, the Screen Time card, the shell-trust and per-service gates, window ownership, sandboxed network fetches (Maps tiles through `com.freebsdx.Fetch`, offline from a seeded cache), every app starting cleanly, the layout audit (nothing laid out off-screen), and all `freebsdx-*-smoke` tools |
| `e2e-pick.py` | which of those scenarios (and unit tests) a change can touch, the nearest first: `python3 scripts/e2e-pick.py` for what differs from `origin/main`, `--why` for the reasons. For a quick first round; it doesn't replace the full run |
| `remote-test/` | UI tests driven from afar, hidden or on the machine's real screen, with a report: see its README |

```sh
ninja -C out                                    # build first
python3 scripts/headless-e2e.py                 # every scenario (~4 min)
python3 scripts/headless-e2e.py --list          # scenario names
python3 scripts/headless-e2e.py gates times-up  # just these
python3 scripts/headless-e2e.py --shots /tmp/s  # + a capture of every app and a contact sheet
python3 scripts/headless-e2e.py --asan          # the sanitizer set on the out-asan/ (ASan+UBSan) build (~5 min)
python3 scripts/headless-e2e.py --asan --all    # every scenario under ASan (~14 min)
```

`--asan` runs the compositor, shell and every app from `out-asan/` (build it with
`ninja -C out-asan -j2` — more parallel jobs run an 8 GB machine out of memory on
the shell's sources) and fails a scenario on any sanitizer report in any log.
Timeouts are scaled 3×. Apps the shell launches itself still come from `out/`.
By default `--asan` runs a focused set (every app via `apps-start`, plus the
compositor paths: file-open, trust, gates, consent, shell keyboard, fetch); the
layout/contrast audits and the smoke tools are left to the normal run.

The scenarios live in `e2e/`, a file per area (`trust`, `system`, `input`,
`windows`, `shell`, `apps`, `web`, `audits`), on the plumbing in `e2e/base.py`
and the made-up web and mail servers in `e2e/fakes.py`; `headless-e2e.py` is
the command and its `SCENARIOS` table the order they run in. A new scenario is
an `s_name(work)` in its area's file plus a line in that table. `base.OUT` and
`base.TIME_SCALE` change at run time (`--out`, `--asan`): read them through
`base.`, never copied.

`headless-e2e.py` gives each scenario a fresh compositor and a throwaway
`$HOME`, and refuses to run while a desktop session is up — the compositor
must never run without `--headless` on a live seat.

## License

Released under the MIT License — see [LICENSE](LICENSE).
