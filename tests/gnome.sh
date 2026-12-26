#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Install the release ZIP in a private home and exercise its menu in a real Shell.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf --one-file-system -- "$tmp"' EXIT
mkdir -m 700 "$tmp/runtime"
# Prevent the test bus from starting portals or other desktop services.
cat >"$tmp/bus.conf" <<'BUS'
<busconfig>
  <type>session</type>
  <listen>unix:tmpdir=/tmp</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*"/>
    <allow receive_sender="*"/>
    <allow own="*"/>
  </policy>
</busconfig>
BUS
cd "$root"
env -i HOME="$tmp" PATH=/usr/bin:/bin LANG=C.UTF-8 \
    XDG_RUNTIME_DIR="$tmp/runtime" XDG_DATA_HOME="$tmp/data" XDG_CONFIG_HOME="$tmp/config" \
    XDG_SESSION_TYPE=wayland XDG_CURRENT_DESKTOP=GNOME GNOME_SHELL_SESSION_MODE=user \
    GSETTINGS_BACKEND=keyfile GIO_USE_VFS=local LIBGL_ALWAYS_SOFTWARE=1 \
    dbus-run-session --config-file="$tmp/bus.conf" -- bash -eu <<'SESSION'
export DBUS_SYSTEM_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS"
uuid=portlight@portlight.local
driver=portlight-test@portlight.local
extensions="$XDG_DATA_HOME/gnome-shell/extensions"
gnome-shell --version
gnome-extensions install dist/portlight-gnome.shell-extension.zip

# Only this private copy uses synthetic data. The driver cannot signal a process.
cp tests/fixture.py "$extensions/$uuid/ports.py"
mkdir "$extensions/$driver"
sed "s/$uuid/$driver/" "$extensions/$uuid/metadata.json" > "$extensions/$driver/metadata.json"
cp tests/panel.js "$extensions/$driver/extension.js"
gsettings set org.gnome.shell enabled-extensions "['$uuid', '$driver']"
gsettings set org.gnome.shell disabled-extensions '[]'
gsettings set org.gnome.shell disable-user-extensions false
gsettings set org.gnome.shell welcome-dialog-last-shown-version "'99.0'"
log="$HOME/shell.log"
gnome-shell --headless --wayland --virtual-monitor 1280x800 --no-x11 >"$log" 2>&1 &
shell=$!
trap 'kill "$shell" 2>/dev/null || true; wait "$shell" || true' EXIT
for step in {1..200}; do
    if grep -q 'PORTLIGHT_TEST_PASS' "$log"; then
        echo 'Panel opened, filtered, refreshed, closed and disabled.'
        exit 0
    fi
    if ! kill -0 "$shell" 2>/dev/null || grep -q 'PORTLIGHT_TEST_FAIL' "$log"; then
        break
    fi
    sleep 0.1
done
tail -80 "$log" >&2
exit 1
SESSION
