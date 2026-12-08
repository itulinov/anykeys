#!/bin/bash
# Check capabilities available to an ordinary client of an isolated GNOME Shell.
set -eu
profile=$(mktemp -d)
trap 'rm -rf -- "$profile"' EXIT
env -u DISPLAY -u WAYLAND_DISPLAY HOME="$profile" XDG_RUNTIME_DIR="$profile" \
    XDG_CONFIG_HOME="$profile/config" XDG_DATA_HOME="$profile/data" \
    GSETTINGS_BACKEND=memory dbus-run-session -- bash -eu -c '
    export WAYLAND_DISPLAY=anykeys-probe
    gnome-shell --headless --wayland --wayland-display="$WAYLAND_DISPLAY" \
        --no-x11 --virtual-monitor 800x600 >"$HOME/shell.log" 2>&1 &
    pid=$!
    trap "kill $pid 2>/dev/null || true; wait $pid || true" EXIT
    timeout 10 gdbus wait --session org.gnome.Shell.Introspect
    for attempt in {1..100}; do
        [[ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]] && break
        sleep 0.1
    done
    failed=0
    gdbus call --session --dest org.gnome.Shell.Introspect \
        --object-path /org/gnome/Shell/Introspect \
        --method org.gnome.Shell.Introspect.GetWindows || failed=1
    timeout 5 wl-copy anykeys-probe || failed=1
    value=$(timeout 5 wl-paste --no-newline) || failed=1
    if [[ "$value" == anykeys-probe ]]; then
        echo "Clipboard round trip passed"
    else
        echo "Clipboard round trip failed" >&2
        failed=1
    fi
    exit "$failed"
'
