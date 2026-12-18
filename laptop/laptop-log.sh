#!/bin/sh
# laptop-log.sh: the desktop's log lines for one test of laptop/CHECKLIST.md.
#
#   laptop-log.sh mark      before a test: remember where the log ends now
#   laptop-log.sh show      after it: what the desktop logged since, for the
#                           laptop's parts only (lid, sleep, power, screen,
#                           keys, sound, Wi-Fi, Bluetooth)
#   laptop-log.sh show -a   the same, every line
#
# Read-only, no root. (Log lines carry no times yet, so "since" is a line count.)

LOG="${XDG_STATE_HOME:-$HOME/.local/state}/freebsdx/freebsdx.log"
MARK="${TMPDIR:-/tmp}/fbx-laptop-log.$(id -u)"
TAGS='\[(Idle|Sleep|PowerService|PowerProfileService|BatteryHealth|BacklightService|DisplayService|AudioService|NetworkService|BluetoothService|xblued|Shell)\]|crash|ERROR|WARN'

[ -r "$LOG" ] || { echo "no desktop log at $LOG" >&2; exit 1; }
case $1 in
    mark)
        wc -l < "$LOG" | tr -d ' ' > "$MARK"
        echo "marked line $(cat "$MARK") of $LOG" ;;
    show)
        mark=$(cat "$MARK" 2>/dev/null || echo 0)
        if [ "$(wc -l < "$LOG" | tr -d ' ')" -lt "$mark" ]; then mark=0; echo "(the log started again since the mark: all of it)"; fi
        from=$((mark + 1))
        if [ "$2" = -a ]; then tail -n +"$from" "$LOG"
        else tail -n +"$from" "$LOG" | grep -E "$TAGS" | grep -vE 'FrameReady|Painting'
        fi ;;
    *) sed -n '2,/^$/s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac
