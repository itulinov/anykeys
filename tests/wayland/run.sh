#!/bin/bash
set -euo pipefail
root=$(cd -- "$(dirname -- "$0")/../.." && pwd)
profile=$(mktemp -d)
cleanup() {
    # Portals can finish writing after the private D-Bus daemon exits.
    for delay in 0.1 0.2 0.5 1; do
        if mountpoint -q "$profile/run/doc"; then
            fusermount3 -u "$profile/run/doc" 2>/dev/null || :
        fi
        if ! mountpoint -q "$profile/run/doc" && rm -rf -- "$profile"; then
            return
        fi
        sleep "$delay"
    done
    echo "Temporary profile cleanup failed: $profile" >&2
    return 1
}
trap cleanup EXIT
export HOME="$profile" XDG_DATA_HOME="$profile/data" XDG_CONFIG_HOME="$profile/config"
export XDG_RUNTIME_DIR="$profile/run" XDG_CACHE_HOME="$profile/cache" GSETTINGS_BACKEND=keyfile
mkdir -m 700 "$XDG_RUNTIME_DIR"
unset WAYLAND_DISPLAY DISPLAY DBUS_SESSION_BUS_ADDRESS SESSION_MANAGER GNOME_SETUP_DISPLAY
export LIBGL_ALWAYS_SOFTWARE=1 GDK_BACKEND=wayland
"$root/scripts/install-dev.sh"
install -Dm644 "$root/icon/default.png" "$XDG_DATA_HOME/icons/hicolor/128x128/apps/anykeys.png"
mkdir -p "$XDG_DATA_HOME/applications"
ln -s "$root/target/release/anykeys" "$profile/anykeys"
sed "s|^Exec=/usr/bin/anykeys$|Exec=$profile/anykeys|" "$root/packaging/anykeys.desktop" \
    > "$XDG_DATA_HOME/applications/anykeys.desktop"
probe="$XDG_DATA_HOME/gnome-shell/extensions/probe@anykeys.test"
mkdir "$probe"
cp "$root/tests/wayland/probe.js" "$probe/extension.js"
echo '{"uuid":"probe@anykeys.test","name":"AnyKeys test","description":"Isolated test observer","shell-version":["49"],"session-modes":["user","unlock-dialog"]}' > "$probe/metadata.json"
cd "$root"
dbus-run-session -- bash -ec '
    gsettings set org.gnome.shell enabled-extensions "[\"probe@anykeys.test\", \"anykeys@anykeys.local\"]"
    gsettings set org.gnome.shell welcome-dialog-last-shown-version 49.0
    start_shell() {
        gnome-shell --mode=user --headless --wayland --wayland-display=wayland-anykeys-test --no-x11 --virtual-monitor 1100x800 > "$HOME/shell.log" 2>&1 &
        shell_pid=$!
    }
    start_shell
    stop_shell() {
        kill -TERM "$shell_pid" 2>/dev/null || :
        wait "$shell_pid" || :
    }
    trap stop_shell EXIT
    export WAYLAND_DISPLAY=wayland-anykeys-test
    python3 tests/wayland/acceptance.py "$shell_pid" || { tail -25 "$HOME/shell.log"; exit 1; }
    stop_shell
    unlink "$HOME/observation"
    echo "{" > "$XDG_CONFIG_HOME/anykeys/config.json"
    start_shell
    python3 tests/wayland/acceptance.py "$shell_pid" restart || { tail -25 "$HOME/shell.log"; exit 1; }
'
