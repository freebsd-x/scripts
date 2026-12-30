# Tests that failed in a full run and passed alone

A full run has three desktops on one laptop, so everything takes longer and things happen
in another order. A test that fails there and passes alone is written down here with its
cause. "It was busy" is not a cause: three of these were faults a person would have met.

| Day | Test | What was seen | Cause | Fault of | State |
|---|---|---|---|---|---|
| 2026-12-10 | idle-lock | no lock screen to kill | not found; once, 3 of 3 alone | ? | not noted since |
| 2026-12-11 | times-up | the viewer not seen to start, though it had | not found; once, 8 of 8 after | ? | not noted since |
| 2026-12-13 | browser | a Browser process outlived the 10 s it was given | not found; 2 of 24 | ? | not noted since |
| 2026-12-14 | app-paths | timed out | not found; once, 3 of 3 alone | ? | not noted since |
| 2026-12-15 | file-open | not written down | not found; once, passed alone | ? | not noted since |
| 2026-12-20 | tab-session | nothing restored | the Browser was started 1.5 s after its tabs were ended; one still running counts as open | test | fixed 49997fb |
| 2026-12-20 | title-bar, taskbar-clicks, snap | the window in the wrong place | looked at once, while it still moved there | test | fixed 49997fb (`locate_until`) |
| 2026-12-21 | power-each | the brightness didn't change | the screen had gone off by then, and the key only woke it | test | fixed b090685 |
| 2026-12-22 | webscript | no answer in 30 s | the page is busy for 2 s, in a program that has only just started | test | 60 s, 33182d6 |
| 2026-12-21 | webswap | the next page's window over the page before | held back only when the handoff came, some frames late | **Browser** | fixed xserver 2376913 |
| 2026-12-23 | websearch | "Settings isn't in view" | pressed before the menu was drawn | test | fixed e6c0a9b (`press` waits 3 s) |
| 2026-12-23 | webswap | a picture that can't be read | a capture that failed was listed as one | test | fixed 2bb9157 |
| 2026-12-26 | media | no picture | it's read on a thread of its own, and wasn't waited for | test | fixed 5b1a3b4 |
| 2026-12-26 | hanja | the list not there | waited for the taskbar, not for the list | test | fixed 55230b6 |
| 2026-12-26 | the slow-call check | a call "blocked the desktop" | other programs had the processor; the call itself did little | desktop's log line | fixed 5b1a3b4, xserver e8c6a32 |
| 2026-12-27 | key-repeat | too few repeats | a held key repeats more slowly on a busy machine | test | fixed 81edfa0 |
| 2026-12-27 | typing | a letter typed twice | a key let go during a pause of the desktop was repeated after it | **desktop** | fixed xserver a4cb7a7, 8014e15 |
| 2026-12-27 | viewers | the PDF opened at another page | it was closed before the page was written down | test | fixed 3fd33c7 |
| 2026-12-28 | webfont | no file `aim.ppm` | the capture was missed, and its file read all the same | test | fixed 448d3ec |
| 2026-12-28 | phones | "It was taken out." for "can be taken out now" | the list of devices was read again before Eject's answer came | **Files** | fixed Files 73dec87 |
| 2026-12-28 | websearch | "timed out waiting for the settings" | the menu, still closing, has a "Settings" too: that one was pressed, not the panel's | test | fixed (`menu_gone`) |
| 2026-12-28 | own-desktop | the environment was only "-" | for about one program in 30 the kernel never tells it | test | fixed (read from what it started) |
| 2026-12-29 | root-asks | "Mount" pressed, nothing asked | the window's place was measured once, while it still opened: the press missed | test | fixed (`MouseDriver`) |
| 2026-12-29 | power | "Cancel left the question there" | looked at once, 0.3 s after the press | test | fixed (`until`) |
| 2026-12-29 | app-tasks | the calculator's history without the sum | looked at once, right after Enter | test | fixed (`until`) |
| 2026-12-29 | assistant-close | not listening | the microphone's question was answered once, maybe before it was drawn | test | fixed (asked again), not seen again since or proven |
| 2026-12-29 | editor-tabs | one.c not saved | its name was typed 0.8 s after Ctrl+S, before the chooser was there | test | fixed (waits for the chooser) |
| 2026-12-29 | assistant-files | the dropped file not there (twice alone too) | Files was dragged to the screen's edge and snapped; the offer for the other half lay over the Assistant | test | fixed (not to the edge) |
| 2026-12-29 | taskbar-clicks | the Apps menu didn't open | not found; once, passed alone. The desktop stood still for 657 ms just before | ? | passed in both full runs of 29–30 Dec |
| 2026-12-29 | maps | `3.5665` for `37.5665`: a letter lost | not found; once. Not the field, the input method or joined messages, by reading. Maybe xserver de7fb08 (keys wait for a busy window) or 56f2495 (input in the order it happened), both later that day: not proven | ? | passed in both full runs of 29–30 Dec |
| 2026-12-30 | chromium-window | "moving it changed its size": 1199 for 1200 | read while the window glided its last fraction of a pixel (the edge pixel 81% drawn) | test | fixed 1360fe5 (waits for its size) |

What they have in common:

- **Looked once.** Most of them: something was read after a fixed time. Wait for the thing
  itself (`wait_for`, `shows`, `press`, `locate_until`), with a limit that's generous.
- **Two answers that may come in either order.** Then it's likely a fault of the program, as
  `phones` was: look there first.
- **A thing that must not happen** (a window that mustn't move) can't be waited for: those
  keep their fixed time.

Two full runs of 29–30 December (282 tests each): the one failure was chromium-window; every
"not found" above passed in both. The shell's two SIGABRTs in each run (dmesg: `exited on
signal 6`) are `shell-freeze`'s, as meant: the desktop stops a frozen shell so, for its core
(xserver main.cc). Looking for them found a real one all the same: a post while a program ends
(xkit 785f006, PostAtExit).

A new one: run it alone (`--jobs` does so by itself, and says what's written here of it), find the cause, add a line.
| 2026-12-30 | disks | "list index out of range" for the drive's row | looked for once, right after a format, before the row was drawn | test | fixed (waits for the row) |
| 2026-12-30 | update-daily | "timed out waiting for Settings to open" | the notice was pressed while its panel still slid in: the press missed | test | fixed (waits till it stands still) |
