#!/usr/bin/env python3
"""Headless end-to-end checks for the FreeBSD-X desktop.

Drives a real `out/freebsdx --headless` compositor (plus the real shell and
apps where a scenario needs them) and checks what a user would see: files
open in the right app, the Screen Time card works, the trust gates hold, every
app starts cleanly, and nothing lays out off-screen.

    python3 scripts/headless-e2e.py              # every scenario
    python3 scripts/headless-e2e.py --list       # scenario names
    python3 scripts/headless-e2e.py file-open gates
    python3 scripts/headless-e2e.py --shots /tmp/shots   # + a capture of every app

Each scenario gets a fresh compositor and a throwaway $HOME, so nothing touches
your real configuration. It refuses to run while a desktop session is up: the
compositor must never be started without --headless on a live seat.
Exit status: 0 if every scenario passed.

Standard library only. Uses netpbm (pnmtopng, pnmcut, pnmscale, pnmcat) for
--shots only.
"""

import datetime
import argparse
import email
import email.policy
import glob
import base64
import wave
import ssl
import os
import re
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zlib


# The scenarios and their plumbing are in scripts/e2e/, a file per area.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from e2e import base  # noqa: E402
from e2e import plan  # noqa: E402
from e2e.base import *  # noqa: E402,F401,F403
from e2e.trust import *  # noqa: E402,F401,F403
from e2e.system import *  # noqa: E402,F401,F403
from e2e.input import *  # noqa: E402,F401,F403
from e2e.windows import *  # noqa: E402,F401,F403
from e2e.shell import *  # noqa: E402,F401,F403
from e2e.apps import *  # noqa: E402,F401,F403
from e2e.web import *  # noqa: E402,F401,F403
from e2e.audits import *  # noqa: E402,F401,F403


def __getattr__(name):
    # For click-test.py and remote-test, which load this file as a module: its
    # plumbing, OUT and TIME_SCALE read live from e2e.base.
    return getattr(base, name)


SCENARIOS = {
    "window-resize": s_window_resize,
    "sharp": s_sharp,
    "webbusy": s_webbusy,
    "webhover": s_webhover,
    "webvideo-sound": s_webvideo_sound,
    "webvideo-busy": s_webvideo_busy,
    "webaudio": s_webaudio,
    "web-synth": s_web_synth,
    "idle-lock": s_idle_lock,
    "unlock-slow": s_unlock_slow,
    "sign-in-dark": s_sign_in_dark,
    "socket-kept": s_socket_kept,
    "file-open": s_file_open,
    "media": s_media,
    "mail": s_mail,
    "notices": s_notices,
    "open-again": s_open_again,
    "picker-follows": s_picker_follows,
    "back-where-it-was": s_back_where_it_was,
    "microphone": s_microphone,
    "sound-outputs": s_sound_outputs,
    "volume": s_volume,
    "sound-page": s_sound_page,
    "startup-sound": s_startup_sound,
    "notifications-page": s_notifications_page,
    "advanced-page": s_advanced_page,
    "advanced-lists": s_advanced_lists,
    "keyboard": s_keyboard,
    "keyboard-panels": s_keyboard_panels,
    "keyboard-place": s_keyboard_place,
    "shortcut-keys": s_shortcut_keys,
    "workspaces": s_workspaces,
    "broadcast-numbers": s_broadcast_numbers,
    "notices-korean": s_notices_korean,
    "power-saver-lent": s_power_saver_lent,
    "wifi-all": s_wifi_all,
    "wifi-deaf": s_wifi_deaf,
    "wifi-not-heard": s_wifi_not_heard,
    "modem": s_modem,
    "look-elsewhere": s_look_elsewhere,
    "settings-live": s_settings_live,
    "refresh-rate": s_refresh_rate,
    "screens": s_screens,
    "second-bar": s_second_bar,
    "monitor-mode": s_monitor_mode,
    "maximize-bar": s_maximize_bar,
    "tv-sound": s_tv_sound,
    "notes-helper": s_notes_helper,
    "reminder-helper": s_reminder_helper,
    "remote-off": s_remote_off,
    "remote-guard": s_remote_guard,
    "remote-see": s_remote_see,
    "remote-viewer": s_remote_viewer,
    "remote-kept": s_remote_kept,
    "remote-type": s_remote_type,
    "settings-korean": s_settings_korean,
    "licences": s_licences,
    "printers": s_printers,
    "chime": s_chime,
    "sound-streams": s_sound_streams,
    "update-notice": s_update_notice,
    "update-daily": s_update_daily,
    "update-terminal": s_update_terminal,
    "emoji": s_emoji,
    "widgets": s_widgets,
    "search": s_search,
    "sandbox-audit": s_sandbox_audit,
    "launch-trust": s_launch_trust,
    "app-paths": s_app_paths,
    "browser": s_browser,
    "browser-long": s_browser_long,
    "browser-too-long": s_browser_too_long,
    "long-address": s_long_address,
    "chromium-window": s_chromium_window,
    "chromium-menus": s_chromium_menus,
    "chromium-pick": s_chromium_pick,
    "wayland-menus": s_wayland_menus,
    "chromium-pointer": s_chromium_pointer,
    "chromium-typing": s_chromium_typing,
    "chromium-drag": s_chromium_drag,
    "chromium-drag-out": s_chromium_drag_out,
    "terminal-link": s_terminal_link,
    "chromium-open": s_chromium_open,
    "webview": s_webview,
    "webnav": s_webnav,
    "webfont": s_webfont,
    "webpaint": s_webpaint,
    "webform": s_webform,
    "webcookies": s_webcookies,
    "webcache": s_webcache,
    "websocket": s_websocket,
    "webscript": s_webscript,
    "replies": s_replies,
    "window-chrome": s_window_chrome,
    "window-buttons": s_window_buttons,
    "taskbar-clicks": s_taskbar_clicks,
    "taskbar-apps": s_taskbar_apps,
    "snap": s_snap,
    "startup-time": s_startup_time,
    "startup-list": s_startup_list,
    "own-backgrounds": s_own_backgrounds,
    "desktop": s_desktop,
    "desktop-keeps": s_desktop_keeps,
    "settings": s_settings,
    "bluetooth": s_bluetooth,
    "quick-bluetooth": s_quick_bluetooth,
    "clipboard-history": s_clipboard_history,
    "contacts-form-kept": s_contacts_form_kept,
    "contacts-form-keys": s_contacts_form_keys,
    "lists-keys": s_lists_keys,
    "calendar-form-kept": s_calendar_form_kept,
    "picture-replaced": s_picture_replaced,
    "long-save-names": s_long_save_names,
    "korean-last-syllable": s_korean_last_syllable,
    "editor-on-disk": s_editor_on_disk,
    "editor-korean-file": s_editor_korean_file,
    "editor-wide-file": s_editor_wide_file,
    "mail-draft-kept": s_mail_draft_kept,
    "mail-keys": s_mail_keys,
    "mail-closing": s_mail_closing,
    "mail-ended": s_mail_ended,
    "mail-account-fixed": s_mail_account_fixed,
    "editor-selection": s_editor_selection,
    "capture": s_capture,
    "scene3d": s_scene3d,
    "code": s_code,
    "code-git": s_code_git,
    "code-korean-file": s_code_korean_file,
    "code-leaving": s_code_leaving,
    "code-libraries": s_code_libraries,
    "named-driver-missing": s_named_driver_missing,
    "frame-pace": s_frame_pace,
    "app-keys": s_app_keys,
    "canvas-exit": s_canvas_exit,
    "sticks": s_sticks,
    "phones": s_phones,
    "shares": s_shares,
    "shares-remembered": s_shares_remembered,
    "shares-install": s_shares_install,
    "shares-nearby": s_shares_nearby,
    "title-bar": s_title_bar,
    "taskbar": s_taskbar,
    "shell-crash": s_shell_crash,
    "shell-freeze": s_shell_freeze,
    "persistence": s_persistence,
    "times-up": s_times_up,
    "shell-trust": s_shell_trust,
    "surface-ownership": s_surface_ownership,
    "gates": s_gates,
    "sleep": s_sleep,
    "scroll-keys": s_scroll_keys,
    "touch": s_touch,
    "key-repeat": s_key_repeat,
    "hanja": s_hanja,
    "ctrl-space": s_ctrl_space,
    "cursor-owner": s_cursor_owner,
    "drag-ends": s_drag_ends,
    "next-window": s_next_window,
    "power": s_power,
    "tasks": s_tasks,
    "end-asks": s_end_asks,
    "notes-ended": s_notes_ended,
    "editor-kept": s_editor_kept,
    "code-kept": s_code_kept,
    "code-tabs": s_code_tabs,
    "viewer-kept": s_viewer_kept,
    "drop-file": s_drop_file,
    "buttons-held": s_buttons_held,
    "busy-window": s_busy_window,
    "pdf-locked": s_pdf_locked,
    "text-keys": s_text_keys,
    "windows-lines": s_windows_lines,
    "find-case": s_find_case,
    "quick-note": s_quick_note,
    "big-app": s_big_app,
    "save-over": s_save_over,
    "new-app": s_new_app,
    "open-kinds": s_open_kinds,
    "files-manage": s_files_manage,
    "trash-counted": s_trash_counted,
    "files-path": s_files_path,
    "files-above-home": s_files_above_home,
    "ordinary-account": s_ordinary_account,
    "scroll-bars": s_scroll_bars,
    "files-view": s_files_view,
    "camera": s_camera,
    "apps-ended": s_apps_ended,
    "root-asks": s_root_asks,
    "disks": s_disks,
    "auto-sleep": s_auto_sleep,
    "battery": s_battery,
    "power-each": s_power_each,
    "disk-full": s_disk_full,
    "swipes": s_swipes,
    "consent": s_consent,
    "consent-two": s_consent_two,
    "screen-reader": s_screen_reader,
    "shell-keyboard": s_shell_keyboard,
    "fetch": s_fetch,
    "apps-start": s_apps_start,
    "idle-load": s_idle_load,
    "layout-audit": s_layout_audit,
    "layout-audit-200": s_layout_audit_200,
    "contrast": s_contrast,
    "app-tasks": s_app_tasks,
    "terminal-exit": s_terminal_exit,
    "terminal-tabs": s_terminal_tabs,
    "terminal-paste": s_terminal_paste,
    "terminal-clipboard": s_terminal_clipboard,
    "terminal-drag-scroll": s_terminal_drag_scroll,
    "terminal-font": s_terminal_font,
    "vkb-korean": s_vkb_korean,
    "start-quick": s_start_quick,
    "start-korean": s_start_korean,
    "korean": s_korean,
    "x-hangul": s_x_hangul,
    "korean-x-hangul": s_korean_x_hangul,
    "wifi-scan-once": s_wifi_scan_once,
    "quick-wifi": s_quick_wifi,
    "settings-networks": s_settings_networks,
    "sign-in": s_sign_in,
    "accounts": s_accounts,
    "pin": s_pin,
    "sharing": s_sharing,
    "reset-settings": s_reset_settings,
    "dnd-stays": s_dnd_stays,
    "dnd-one": s_dnd_one,
    "editor-tabs": s_editor_tabs,
    "app-settings": s_app_settings,
    "app-system": s_app_system,
    "removals-asked": s_removals_asked,
    "xpkg-trust": s_xpkg_trust,
    "install-app": s_install_app,
    "own-data": s_own_data,
    "players": s_players,
    "media-keys": s_media_keys,
    "viewers": s_viewers,
    "archive": s_archive,
    "weather": s_weather,
    "clock": s_clock,
    "welcome": s_welcome,
    "own-desktop": s_own_desktop,
    "autologin": s_autologin,
    "installer": s_installer,
    "new-computer": s_new_computer,
    "recovery": s_recovery,
    "first-start": s_first_start,
    "switch-user": s_switch_user,
    "secure-keys": s_secure_keys,
    "leaving-waits": s_leaving_waits,
    "leaving-programs": s_leaving_programs,
    "leaving-copies": s_leaving_copies,
    "calculator": s_calculator,
    "font-search": s_font_search,
    "font-install": s_font_install,
    "maps": s_maps,
    "printing": s_printing,
    "smoke-tools": s_smoke_tools,
    "assistant-chat": s_assistant_chat,
    "chat": s_chat,
    "chat-encrypted": s_chat_encrypted,
    "chat-start": s_chat_start,
    "update-badge": s_update_badge,
    "tabs": s_tabs,
    "webhistory": s_webhistory,
    "find": s_find,
    "zoom": s_zoom,
    "contextmenu": s_contextmenu,
    "downloads": s_downloads,
    "websettings": s_websettings,
    "webswap": s_webswap,
    "websearch": s_websearch,
    "webframes": s_webframes,
    "web-frame-goes": s_webframegoes,
    "web-frame-keys": s_webframekeys,
    "web-autofocus": s_webautofocus,
    "web-boxes": s_webboxes,
    "web-several": s_web_several,
    "web-tab": s_web_tab,
    "bookmarks": s_bookmarks,
    "web-pointer": s_web_pointer,
    "web-offscreen": s_web_offscreen,
    "web-fullscreen": s_web_fullscreen,
    "web-pointerlock": s_web_pointerlock,
    "web-cursor": s_web_cursor,
    "web-clearkey": s_web_clearkey,
    "web-camera": s_web_camera,
    "link-changes": s_link_changes,
    "cursor-still": s_cursor_still,
    "tabs-wait": s_tabs_wait,
    "web-name": s_web_name,
    "web-language": s_web_language,
    "canvas-anim": s_canvas_anim,
    "tab-close": s_tab_close,
    "tab-close-asked": s_tab_close_asked,
    "web-unseen": s_web_unseen,
    "tab-crash": s_tab_crash,
    "tab-keys": s_tab_keys,
    "tab-menu": s_tab_menu,
    "tabs-at-once": s_tabs_at_once,
    "tab-session": s_tab_session,
    "web-form-kept": s_web_form_kept,
    "web-leave-asked": s_web_leave_asked,
    "homepage": s_homepage,
    "unseen-apps": s_unseen_apps,
    "web-private-log": s_web_private_log,
    "viewsource": s_viewsource,
    "select": s_select,
    "web-scroll": s_web_scroll,
    "web-scroll-across": s_web_scroll_across,
    "web-page-across": s_web_page_across,
    "web-page-keys-back": s_web_page_keys_back,
    "web-korean-composing": s_web_korean_composing,
    "web-scroll-keys": s_web_scroll_keys,
    "web-slides": s_web_slides,
    "web-snap": s_web_snap,
    "web-snap-page": s_web_snap_page,
    "web-selection": s_web_selection,
    "web-editor": s_web_editor,
    "web-typing": s_web_typing,
    "web-editor-bar": s_web_editor_bar,
    "web-shortcuts": s_web_shortcuts,
    "web-editor-paste": s_web_editor_paste,
    "web-caret-steps": s_web_caret_steps,
    "web-word-keys": s_web_word_keys,
    "web-old-forms": s_web_old_forms,
    "web-keeps-storage": s_web_keeps_storage,
    "web-database": s_web_database,
    "web-supports": s_web_supports,
    "web-copy-button": s_web_copy_button,
    "web-files": s_web_files,
    "web-stream": s_web_stream,
    "web-clicks": s_web_clicks,
    "web-sliders": s_web_sliders,
    "webpdf": s_webpdf,
    "webprint": s_webprint,
    "assistant-stream": s_assistant_stream,
    "assistant-localai": s_assistant_localai,
    "assistant-keep": s_assistant_keep,
    "assistant-listen": s_assistant_listen,
    "assistant-actions": s_assistant_actions,
    "assistant-several": s_assistant_several,
    "assistant-memory": s_assistant_memory,
    "assistant-reminders": s_assistant_reminders,
    "assistant-repeating": s_assistant_repeating,
    "assistant-files": s_assistant_files,
    "assistant-copied": s_assistant_copied,
    "assistant-notices": s_assistant_notices,
    "assistant-morning": s_assistant_morning,
    "assistant-music": s_assistant_music,
    "assistant-look": s_assistant_look,
    "assistant-korean": s_assistant_korean,
    "assistant-settings": s_assistant_settings,
    "assistant-clock": s_assistant_clock,
    "assistant-name": s_assistant_name,
    "assistant-panel": s_assistant_panel,
    "assistant-speak": s_assistant_speak,
    "assistant-followup": s_assistant_followup,
    "assistant-close": s_assistant_close,
}


# ── Screenshots ───────────────────────────────────────────────────────────────

def take_shots(work, dest):
    """A capture of every app (its window region) plus a contact sheet."""
    for tool in ("pnmtopng", "pnmcut", "pnmscale", "pnmcat"):
        if not shutil.which(tool):
            raise Failed(f"--shots needs netpbm ({tool} not found)")
    os.makedirs(dest, exist_ok=True)
    capture = os.path.join(base.OUT, "freebsdx-headless-capture")
    thumbs = []
    with Session(work, "shots") as s:
        for name, path in built_apps():
            p = s.start(name, [path])
            time.sleep(4)
            ppm = os.path.join(s.logs, name + ".ppm")
            subprocess.run([capture, ppm], capture_output=True, timeout=15)
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            p.wait()
            if not os.path.exists(ppm):
                continue
            win = subprocess.run(["pnmcut", "360", "100", "1200", "880", ppm], capture_output=True).stdout
            with open(os.path.join(dest, name + ".png"), "wb") as f:
                f.write(subprocess.run(["pnmtopng"], input=win, capture_output=True).stdout)
            th = os.path.join(s.logs, name + ".th.ppm")
            with open(th, "wb") as f:
                f.write(subprocess.run(["pnmscale", "-xsize", "360"], input=win, capture_output=True).stdout)
            thumbs.append(th)
        rows = []
        for i in range(0, len(thumbs), 4):
            row = os.path.join(s.logs, f"row{i}.ppm")
            with open(row, "wb") as f:
                f.write(subprocess.run(["pnmcat", "-lr", "-jtop"] + thumbs[i:i + 4], capture_output=True).stdout)
            rows.append(row)
        if rows:
            sheet = subprocess.run(["pnmcat", "-tb", "-jleft"] + rows, capture_output=True).stdout
            with open(os.path.join(dest, "contact-sheet.png"), "wb") as f:
                f.write(subprocess.run(["pnmtopng"], input=sheet, capture_output=True).stdout)
    print(f"  shots: {len(thumbs)} apps → {dest} (contact-sheet.png)")


def keep_time(path, name, seconds):
    """How long a scenario took, for the order of the next run (one short line: whole or not at all)."""
    try:
        with open(path, "a") as f:
            f.write(f"{name} {seconds:.1f}\n")
    except OSError:
        pass


def scenarios_for(since):
    """The scenarios for what differs from `since`, and why."""
    import inspect
    here = os.path.dirname(os.path.abspath(__file__))
    module = lambda fn: "scripts/" + os.path.relpath(inspect.getsourcefile(fn), here)
    helpers = {}                                    # the scenarios' own functions, by name
    for m in {sys.modules[fn.__module__] for fn in SCENARIOS.values()}:
        for n, f in vars(m).items():
            if inspect.isfunction(f) and f.__module__.startswith("e2e.") and f.__module__ != "e2e.base":
                helpers.setdefault(n, inspect.getsource(f))
    sources = {}
    for name, fn in SCENARIOS.items():              # its text, with that of what it calls
        text, seen, todo = "", set(), [fn.__name__]
        while todo:
            n = todo.pop()
            if n in seen or n not in helpers:
                continue
            seen.add(n)
            text += helpers[n]
            todo += re.findall(r"\b([A-Za-z_]\w*)\(", helpers[n])
        sources[name] = text
    every_app = {n for n, t in sources.items() if re.search(r"built_apps\(|launch_with_file\(|SHELL_LAUNCH", t)}
    changed = plan.changed_files(ROOT, since)
    if not changed:
        return [], ["nothing differs"]
    chosen, why = plan.choose(changed, plan.programs(base.OUT, ROOT), sources, {n: module(f) for n, f in SCENARIOS.items()}, every_app, ROOT)
    return [n for n in SCENARIOS if n in chosen], why


KEPT_RUNS = 20   # runs whose folders are left to look at: those that failed, or were asked for with --keep


def runs_folder():
    """Where the runs' folders go: FBX_E2E_DIR, else ~/vm/e2e where there's a ~/vm, else the
    system's for temporary files. (Not /tmp where it can be helped: emptied at boot, thousands of
    these held a start up for half an hour; and where it's in memory, they'd fill that.)"""
    chosen = os.environ.get("FBX_E2E_DIR")
    beside = os.path.expanduser("~/vm")
    if not chosen and not os.path.isdir(beside):
        return tempfile.gettempdir()
    chosen = chosen or os.path.join(beside, "e2e")
    os.makedirs(chosen, exist_ok=True)
    return chosen


def new_run():
    work = tempfile.mkdtemp(prefix="fbx-e2e.", dir=runs_folder())
    with open(os.path.join(work, "pid"), "w") as f:
        f.write(str(os.getpid()))
    return work


def drop_old_runs(folder, most=KEPT_RUNS):
    """All but the newest of the runs left in `folder`; never one that's still going, or not known
    to be over (no number of its process in it)."""
    def when(path):
        try:
            return os.stat(path).st_mtime
        except OSError:
            return 0

    def over(path):
        try:
            with open(os.path.join(path, "pid")) as f:
                os.kill(int(f.read()), 0)
            return False
        except ProcessLookupError:
            return True
        except (OSError, ValueError):
            return False
    runs = [os.path.join(folder, n) for n in os.listdir(folder) if n.startswith("fbx-e2e.")]
    for path in sorted((r for r in runs if os.path.isdir(r) and over(r)), key=when, reverse=True)[most:]:
        shutil.rmtree(path, ignore_errors=True)


def drop_run(work):
    """A run that's over and needs no looking at: its folder, and what was written beside its socket."""
    shutil.rmtree(work, ignore_errors=True)
    if not os.environ.get("FBX_E2E_SOCK"):
        for path in glob.glob(glob.escape(base.SOCK) + "*"):
            try:
                os.unlink(path)
            except OSError:
                pass


def side_by_side(names, args, times_file):
    """Several at a time, each a run of this program with one scenario and a socket of its own;
    beside them those that mostly wait, one after another (plan.WAITING)."""
    import concurrent.futures
    env = {k: v for k, v in os.environ.items() if k not in ("FBX_E2E_SOCK", "XBUS_SOCKET")}
    own = [sys.executable, "-B", os.path.abspath(__file__), "--out", base.OUT] + (["--keep"] if args.keep else [])
    if args.asan:
        own = [sys.executable, "-B", os.path.abspath(__file__), "--asan"] + (["--keep"] if args.keep else [])

    def one(name):
        r = subprocess.run(own + [name], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        said = [l for l in (r.stdout + r.stderr).splitlines() if l.strip() and not re.match(r"(PASS|FAIL): \d+ failure", l)]
        return name, r.returncode == 0, said

    failed, alone = [], []
    known = plan.known_alone(os.path.join(os.path.dirname(os.path.abspath(__file__)), "e2e", "BUSY.md"))
    busy, waiting = plan.lanes(names, args.jobs)
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool, concurrent.futures.ThreadPoolExecutor(1) as aside:
        runs = [aside.submit(one, n) for n in waiting] + [pool.submit(one, n) for n in busy]
        for run in concurrent.futures.as_completed(runs):
            name, ok, said = run.result()
            print("\n".join(said), flush=True)
            if not ok:
                failed.append(name)
    for name in list(failed):                       # was it the others? Once more, by itself
        _, ok, said = one(name)
        print("  alone:\n" + "\n".join(said), flush=True)
        if ok:
            failed.remove(name)
            alone.append(name)
    for name in alone:
        print(f"  ALONE {name:18} failed beside others, passed by itself")
        for line in known.get(name, []) or ["not in e2e/BUSY.md yet: find its cause (its logs are kept), and add it"]:
            print(f"        {line}")
    bad = len(failed) + len(alone)
    print(f"{'PASS' if not bad else 'FAIL'}: {len(failed)} failure(s) in {len(names)} scenario(s)"
          + (f", {len(alone)} passed only alone" if alone else ""))
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description="Headless end-to-end checks for FreeBSD-X.")
    ap.add_argument("scenarios", nargs="*", help="scenarios to run (default: all)")
    ap.add_argument("--list", action="store_true", help="list the scenarios")
    ap.add_argument("--shots", metavar="DIR", help="also capture every app into DIR")
    ap.add_argument("--keep", action="store_true", help=f"keep the logs and scratch homes of a run that passes too (the newest {KEPT_RUNS} runs stay)")
    ap.add_argument("--asan", action="store_true",
                    help="run the out-asan/ (ASan+UBSan) binaries; any sanitizer report fails the scenario. "
                         "Without named scenarios it runs the sanitizer set (ASAN_DEFAULT, ~5 min), not all")
    ap.add_argument("--all", action="store_true", help="with --asan: every scenario (~14 min)")
    ap.add_argument("--out", metavar="DIR",
                    help="run the binaries of this build folder (default: out/), e.g. builddir, "
                         "so a test run doesn't need the out/ the desktop or another session uses")
    ap.add_argument("--jobs", type=int, default=1, metavar="N",
                    help="run N scenarios at a time, the long ones first, each with a compositor of its own (and, beside "
                         "them, one of those that mostly wait). "
                         "One that fails is run once more alone, and said to be so")
    ap.add_argument("--changed", nargs="?", const="origin/main", metavar="SINCE",
                    help="a short run: only the scenarios for what differs from SINCE (default origin/main) "
                         "in each repository, by what the build folder says each program is made from")
    ap.add_argument("--plan", action="store_true", help="say what would run, why and for how long; run nothing")
    args = ap.parse_args()
    if args.out:
        base.OUT = os.path.abspath(os.path.join(ROOT, args.out))
        if not os.path.exists(os.path.join(base.OUT, "freebsdx")):
            print(f"no freebsdx in {base.OUT}", file=sys.stderr)
            return 2
    if args.asan:
        base.OUT = os.path.join(ROOT, "out-asan")
        base.TIME_SCALE = 3
        # Shaders are only built into out/. halt_on_error=0 so one report doesn't
        # hide the next; the scenario fails on any of them.
        os.environ.update(FREEBSDX_SHADER_DIR=os.path.join(ROOT, "out", "freebsdx.p"),
                          ASAN_OPTIONS="detect_leaks=0:halt_on_error=0",
                          UBSAN_OPTIONS="print_stacktrace=1:halt_on_error=0")

    if args.list:
        for name, fn in SCENARIOS.items():
            print(f"{name:18} {fn.__doc__.splitlines()[0]}")
        return 0
    unknown = [n for n in args.scenarios if n not in SCENARIOS]
    if unknown:
        print("unknown scenario(s): " + ", ".join(unknown), file=sys.stderr)
        return 2
    busy = live_session()
    if busy:
        print(f"refusing to run: {busy} (stop the desktop session first)", file=sys.stderr)
        return 2
    if not os.access(os.path.join(base.OUT, "freebsdx"), os.X_OK):
        d = os.path.basename(base.OUT)
        print(f"{d}/freebsdx isn't built (ninja -C {d})", file=sys.stderr)
        return 2

    drop_old_runs(runs_folder())
    work = new_run()
    scanned = set()
    loop_scanned = set()
    log_scanned = set()
    failed = 0
    names = args.scenarios or (ASAN_DEFAULT if args.asan and not args.all else list(SCENARIOS))
    times_file = os.path.join(base.OUT, "e2e-times.txt")
    times = plan.read_times(os.path.join(os.path.dirname(os.path.abspath(__file__)), "e2e", "times.txt"), times_file)
    if args.changed:
        try:
            names, why = scenarios_for(args.changed)
        except (RuntimeError, OSError) as e:
            print(f"  what changed can't be placed ({e}): everything runs")
            why = []
        for line in why:
            print(f"  {line}")
        print(f"  {len(names)} of {len(SCENARIOS)} scenarios")
    if args.plan or args.jobs > 1:
        took = plan.expected(names, times, args.jobs)
        print(f"  about {took / 60:.0f} minutes with {args.jobs} at a time")
    if args.plan:
        shutil.rmtree(work, ignore_errors=True)
        print(" ".join(plan.longest_first(names, times)))
        return 0
    if args.jobs > 1:
        shutil.rmtree(work, ignore_errors=True)
        if args.shots:
            print("--shots goes with one at a time", file=sys.stderr)
            return 2
        return side_by_side(plan.longest_first(names, times), args, times_file)
    for name in names:
        t0 = time.time()
        try:
            SCENARIOS[name](work)
            slow = off_loop_reports(work, loop_scanned)
            check(not slow, "on the compositor's loop again: " + "; ".join(slow[:3]))
            wrong = log_problems(work, log_scanned, name)
            check(not wrong, f"the desktop's log says {len(wrong)} thing(s) went wrong: " + "; ".join(wrong[:3]))
            if args.asan:
                reports = sanitizer_reports(work, scanned)
                check(not reports, f"{len(reports)} sanitizer report(s): " + "; ".join(reports[:3]))
            print(f"  PASS  {name:18} {time.time() - t0:5.1f}s", flush=True)
            if not args.asan:
                keep_time(times_file, name, time.time() - t0)
        except Failed as e:
            failed += 1
            print(f"  FAIL  {name:18} {time.time() - t0:5.1f}s  {e}")
            log_problems(work, log_scanned, name)   # (its own, not the next one's)
        except Exception as e:   # a broken scenario shouldn't hide the others
            failed += 1
            where = traceback.extract_tb(e.__traceback__)[-1]
            print(f"  ERROR {name:18} {type(e).__name__}: {e} (line {where.lineno})")
    if args.shots:
        try:
            take_shots(work, args.shots)
        except Failed as e:
            failed += 1
            print(f"  FAIL  shots: {e}")
    if args.keep or failed:
        print(f"  logs: {work}")
    else:
        drop_run(work)
    print(f"{'PASS' if not failed else 'FAIL'}: {failed} failure(s) in {len(names)} scenario(s)"
          + (" + shots" if args.shots else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
