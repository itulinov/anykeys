#!/bin/bash
set -euo pipefail
test "${ANYKEYS_LAB:-}" = login
ulimit -c 0
export PATH=/usr/bin
mkdir -p "$HOME/.config/systemd/user"
unit="$HOME/.config/systemd/user/anykeys.service"
if [[ $1 == 1 ]]; then
    cp -R /lab/home/test/.config/anykeys "$HOME/.config/"
    cp /usr/lib/systemd/user/anykeys.service "$unit"
fi
cd "$(mktemp -d)"
export WLR_BACKENDS=headless WLR_RENDERER=gles2 WLR_LIBINPUT_NO_DEVICES=1 WLR_HEADLESS_OUTPUTS=1 GIO_USE_VFS=local
echo 'output HEADLESS-1 resolution 1024x768' > sway.conf
/lab/sway -c "$PWD/sway.conf" >sway.log 2>&1 &
parent=$!
sleep .3
kill -0 "$parent" || { cat sway.log; exit 77; }
sleep 1
export WAYLAND_DISPLAY=wayland-1
for d in "$XDG_RUNTIME_DIR"/wayland-*; do if test -S "$d"; then export WAYLAND_DISPLAY=${d##*/}; break; fi; done
echo 'hl.monitor({output="",mode="preferred",position="auto",scale=1})' >test.lua
LD_PRELOAD=/lab/compat.so Hyprland -c "$PWD/test.lua" >hypr.log 2>&1 &
compositor=$!
sleep 2
trap 'tail -6 sway.log; tail -10 hypr.log; systemctl --user status anykeys.service anykeys-tray.service --no-pager || true' ERR
export HYPRLAND_INSTANCE_SIGNATURE=$(ls "$XDG_RUNTIME_DIR/hypr" | tail -1)
for d in "$XDG_RUNTIME_DIR"/wayland-*; do if [[ -S "$d" && ${d##*/} != "$WAYLAND_DISPLAY" ]]; then export WAYLAND_DISPLAY=${d##*/}; break; fi; done
export XDG_CURRENT_DESKTOP=Hyprland
hyprctl -j monitors >/dev/null
systemctl --user import-environment DBUS_SESSION_BUS_ADDRESS WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE XDG_CURRENT_DESKTOP
if [[ "$1" == omarchy ]]; then
    cp -R /lab/home/test/.config/anykeys "$HOME/.config/"
    systemctl --user start wayland-wm-app-daemon.service
    export OMARCHY_PATH=/usr/share/omarchy QS_DISABLE_FILE_WATCHER=1 QS_NO_RELOAD_POPUP=1 QS_DISABLE_CRASH_HANDLER=1
    export PATH=/usr/bin:/usr/share/omarchy/bin QT_QPA_PLATFORM=wayland
    # Start inside the delegated user subtree so UWSM can create a gtk-launch scope.
    systemctl --user import-environment OMARCHY_PATH PATH QT_QPA_PLATFORM QS_DISABLE_FILE_WATCHER QS_NO_RELOAD_POPUP QS_DISABLE_CRASH_HANDLER HOME
    systemd-run --user --unit=lab-shell /usr/bin/quickshell -n -p "$OMARCHY_PATH/shell"
    trap 'if (( $? )); then journalctl -n 15 --no-pager; fi' EXIT
    for attempt in {1..50}; do
        if omarchy-menu ping >/dev/null 2>&1; then break; fi
        sleep .2
    done
    omarchy-menu summon apps
    python -u /lab/menu.py
    exit
fi
test -L /usr/lib/systemd/user/graphical-session.target.wants/anykeys-start.service
systemctl --user start anykeys-start.service
sleep 1
gio launch /lab/etc/xdg/autostart/anykeys-autostart.desktop
sleep 1
pid=$(systemctl --user show -p MainPID --value anykeys.service)
test "$pid" -gt 0
test ! -e "$unit"
test "$(systemctl --user show -p FragmentPath --value anykeys.service)" = /usr/lib/systemd/user/anykeys.service
test "$(pgrep -u "$(id -u)" -fx /usr/bin/anykeys-hyprland)" = "$pid"
for attempt in {1..15}; do systemctl --user is-active --quiet anykeys-tray.service && break; sleep .2; done
systemctl --user is-active anykeys-tray.service
busctl --user --no-pager list | grep "^local.anykeys.Tray "
echo "Login $1, helper PID $pid"
systemctl --user stop anykeys-start.service anykeys.service anykeys-tray.service
kill "$compositor" "$parent" || :
wait || :
