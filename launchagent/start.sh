#!/usr/bin/env bash
# Starts the desk demo in the background, after ./launchagent/install.py. It also starts by itself on login.
set -euo pipefail

SERVICE="gui/$(id -u)/local.statuspanel"
PLIST="$HOME/Library/LaunchAgents/local.statuspanel.plist"

if [[ ! -e "$PLIST" ]]; then
    echo "It isn't installed, run ./launchagent/install.py first" >&2
    exit 1
fi
if launchctl print "$SERVICE" &>/dev/null; then
    echo "Already running"
    exit
fi
launchctl bootstrap "${SERVICE%/*}" "$PLIST"
echo "Started, the log is in ~/Library/Logs/statuspanel.log"
