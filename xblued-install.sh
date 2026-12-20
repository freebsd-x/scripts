#!/bin/sh
# scripts/xblued-install.sh — install xblued (FreeBSD-X's Bluetooth daemon) as
# an rc.d service that starts at boot.
#
# Copies the built daemon to /usr/local/bin, the rc.d script to the local
# startup dir, enables it in /etc/rc.conf and (re)starts it. Idempotent:
# re-running installs the current build and restarts the service.
#   sudo sh scripts/xblued-install.sh

set -eu

# The workspace this script is in; the build in out-opt (else out), or XBLUED_BIN.
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BIN_SRC="${XBLUED_BIN:-${REPO}/out-opt/xblued}"
[ -r "$BIN_SRC" ] || BIN_SRC="${REPO}/out/xblued"
RCD_SRC="${REPO}/core/xserver/rc.d/xblued"
BIN_DST="/usr/local/bin/xblued"
RCD_DST="/usr/local/etc/rc.d/xblued"

if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: must run as root (use: sudo sh $0)" >&2
    exit 1
fi
for f in "$BIN_SRC" "$RCD_SRC"; do
    [ -r "$f" ] || { echo "ERROR: missing $f — build first (ninja -C out xblued)" >&2; exit 1; }
done

echo "=> stopping any running instance"
service xblued stop 2>/dev/null || true
pkill -x xblued 2>/dev/null || true
rm -f /var/run/xblued.sock

echo "=> installing binary   -> $BIN_DST"
install -m 755 "$BIN_SRC" "$BIN_DST"
echo "=> installing rc.d     -> $RCD_DST"
install -m 755 "$RCD_SRC" "$RCD_DST"
echo "=> enabling in /etc/rc.conf (xblued_enable=YES)"
sysrc xblued_enable=YES >/dev/null
# Only these compositor binaries may use the daemon: the ones xsessiond trusts
# (the desktop that's started is one of them), else the dev builds here and the
# installed one.
COMPOSITORS="$(sysrc -n xsessiond_compositor 2>/dev/null || true)"
[ -n "$COMPOSITORS" ] || COMPOSITORS="${REPO}/out/freebsdx:${REPO}/out-opt/freebsdx:/usr/local/bin/freebsdx:/usr/local/bin/xserver"
sysrc xblued_compositor="${COMPOSITORS}" >/dev/null
install -d -m 700 /var/db/xblued

# FreeBSD's own pairing daemon would answer the same requests as xblued, which
# pairs itself. Only said — not changed here.
if service hcsecd enabled >/dev/null 2>&1; then
    echo "NOTE: hcsecd is enabled; xblued pairs devices itself, so it can be turned off."
fi

if ! ls /usr/local/share/iwmbt-firmware >/dev/null 2>&1 && \
   usbconfig 2>/dev/null | grep -q 'Intel'; then
    echo "NOTE: Intel Bluetooth adapters need firmware: pkg install iwmbt-firmware, then replug/reboot."
fi

echo "=> starting service"
service xblued start
sleep 1
if [ -S /var/run/xblued.sock ]; then
    echo "OK: xblued is running (log: /var/log/messages, tag xblued)"
else
    echo "WARNING: /var/run/xblued.sock not there — see /var/log/messages" >&2
    exit 1
fi
