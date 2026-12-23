#!/usr/bin/env bash
# Stops the desk demo that runs in the background, until ./launchagent/start.sh or the next login.
set -euo pipefail

SERVICE="gui/$(id -u)/local.statuspanel"

if ! launchctl print "$SERVICE" &>/dev/null; then
    echo "It isn't running"
    exit
fi
launchctl bootout "$SERVICE" 2>/dev/null || true # Fails if it takes a while to stop
for _ in {1..100}; do
    if ! launchctl print "$SERVICE" &>/dev/null; then
        echo "Stopped"
        exit
    fi
    sleep 0.1
done
echo "It's still running" >&2
exit 1
