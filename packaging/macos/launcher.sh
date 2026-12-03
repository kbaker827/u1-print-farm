#!/bin/sh
# The app's main executable (CFBundleExecutable). macOS starts it on every
# double-click only while the app is not running, so it does not stay running:
# it starts the farm ("U1 Farm", the PyInstaller program next to it) in the
# background and quits. Each double-click therefore runs again, and the farm
# either starts or, when it is already running, just opens the dashboard.
dir=$(cd "$(dirname "$0")" && pwd)
nohup "$dir/U1 Farm" "$@" > /dev/null 2>&1 &
exit 0
