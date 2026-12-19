#!/bin/sh
# scripts/runtime_smoke_test.sh - Headless Runtime Verification for FreeBSD-X

LOG_DIR="$(pwd)/logs"
mkdir -p "$LOG_DIR"

# Its own socket, and only its own compositor stopped: a desktop that's running (on
# /tmp/freebsdx.sock) is left alone. (This used to pkill every freebsdx and xshell.)
XBUS_SOCKET="/tmp/fbx-smoke-$$.sock"
export XBUS_SOCKET
echo "=> [1/4] Using its own socket, $XBUS_SOCKET"
rm -f "$XBUS_SOCKET"

echo "=> [2/4] Starting Master Compositor in Headless Test Mode..."
# --no-input ensures we don't capture the keyboard/CLI session
# (--headless --virtual: no seat needed, so no xsessiond either)
./out/freebsdx --headless --virtual > "$LOG_DIR/freebsdx-health-boot.log" 2>&1 &
SERVER_PID=$!

echo "=> [3/4] Waiting for OS to ignite (Max 20s)..."
count=0
while [ ! -S "$XBUS_SOCKET" ] && [ $count -lt 20 ]; do
    printf "."
    sleep 1
    count=$((count+1))
done
echo ""

if [ ! -S "$XBUS_SOCKET" ]; then
    echo "ERROR: Server failed to start the IPC socket."
    tail -n 20 "$LOG_DIR/freebsdx-health-boot.log"
    kill -9 $SERVER_PID 2>/dev/null
    exit 1
fi

echo "=> [4/5] Executing Health Diagnostic Suite..."
# Test IPC, telemetry, and GPU without taking console focus
./out/freebsdx-health
HEALTH_RESULT=$?

echo "=> [5/5] Executing Visual Regression Suite (GUI Auditor)..."
# Mathematically verify decorations, blur, and branding
./out/gui_auditor
AUDIT_RESULT=$?

echo "=> Finalizing session..."
# Request graceful shutdown if the health check didn't already
if kill -0 $SERVER_PID 2>/dev/null; then
    kill -15 $SERVER_PID
    sleep 2
    kill -9 $SERVER_PID 2>/dev/null
fi
rm -f "$XBUS_SOCKET"

if [ $HEALTH_RESULT -eq 0 ] && [ $AUDIT_RESULT -eq 0 ]; then
    echo "SUCCESS: FreeBSD-X verified working well (Behavioral & Visual)."
    RESULT=0
else
    echo "FAILURE: OS did not meet health or visual requirements."
    RESULT=1
fi

exit $RESULT
