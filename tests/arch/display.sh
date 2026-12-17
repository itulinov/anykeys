#!/usr/bin/bash
set -euo pipefail
[[ $(id -un) =~ ^(aktest|akother)$ && -n $XDG_SESSION_ID ]]
grep -qw anykeys_disposable=1 /proc/cmdline
cd "$XDG_RUNTIME_DIR"
export WLR_BACKENDS=headless WLR_RENDERER=gles2 WLR_LIBINPUT_NO_DEVICES=1 WLR_HEADLESS_OUTPUTS=1
if [[ $1 == second ]]; then
    # Keep both compositors on the same user bus, with separate displays.
    declare -A existing=()
    for socket in "$XDG_RUNTIME_DIR"/{wayland-*,hypr/*/.socket.sock}; do
        if [[ -S $socket ]]; then existing[$socket]=1; fi
    done
    cd "$(mktemp -d "$XDG_RUNTIME_DIR/secondary-XXXXXXXX")"
fi
echo 'output HEADLESS-1 resolution 1024x768' > sway.conf
sway -c "$PWD/sway.conf" >sway.log 2>&1 &
sway_pid=$!
sleep 1
if [[ $1 == second ]]; then
    for socket in "$XDG_RUNTIME_DIR"/wayland-*; do
        if [[ -S $socket && ! ${existing[$socket]+yes} ]]; then
            export WAYLAND_DISPLAY=${socket##*/}
            break
        fi
    done
    existing[$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY]=1
    cat "$XDG_RUNTIME_DIR/test.lua" > test.lua
    LD_PRELOAD=/opt/anykeys/tests/arch/compat.so Hyprland -c "$PWD/test.lua" >hypr.log 2>&1 &
    pid=$!
    for i in {1..80}; do
        for socket in "$XDG_RUNTIME_DIR"/hypr/*/.socket.sock; do
            if [[ -S $socket && ! ${existing[$socket]+yes} ]]; then
                directory=${socket%/*}
                export HYPRLAND_INSTANCE_SIGNATURE=${directory##*/} XDG_CURRENT_DESKTOP=Hyprland
                hyprctl -j monitors
                for display in "$XDG_RUNTIME_DIR"/wayland-*; do
                    if [[ -S $display && ! ${existing[$display]+yes} ]]; then
                        export WAYLAND_DISPLAY=${display##*/}
                        break
                    fi
                done
                [[ ! ${existing[$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY]+yes} ]]
                echo "$pid" > "$XDG_RUNTIME_DIR/ak-secondary"
                for i in {1..3600}; do
                    [[ -e $XDG_RUNTIME_DIR/ak-survivor ]] && break
                    sleep .1
                done
                test -e "$XDG_RUNTIME_DIR/ak-survivor"
                python /opt/anykeys/tests/arch/notifications.py &
                receiver=$!
                for i in {1..50}; do
                    owner=$(busctl --user list | awk '$1=="org.freedesktop.Notifications" {print $2}')
                    [[ $owner == "$receiver" ]] && break
                    sleep .1
                done
                [[ $owner == "$receiver" ]]
                hyprctl -j monitors
                /usr/bin/anykeys-hyprland --start
                echo "$XDG_SESSION_ID $pid $receiver" > "$XDG_RUNTIME_DIR/ak-survived"
                wait "$pid"
                exit 0
            fi
        done
        sleep .1
    done
    exit 1
fi
for d in wayland-*; do if test -S "$d"; then export WAYLAND_DISPLAY=$d; break; fi; done
echo 'hl.monitor({output="",mode="preferred",position="auto",scale=1})' >test.lua
if [[ $1 == lua* ]]; then
    anykeys-hyprland --lua-sync >/dev/null
    # Keep the generated file intact. F6 removes both W events after positive paste checks.
    cat >>test.lua <<'LUA'
local handles = {}
local probe = setmetatable({}, {__index=hl})
function probe.bind(key, fn, options)
    local handle = hl.bind(key, fn, options)
    if key == "code:25" then handles[#handles+1] = handle end
    return handle
end
hl.bind("F6", function()
    assert(#handles == 2)
    for _, handle in ipairs(handles) do handle:unbind() end
end)
LUA
    sed 's/)(hl, /)(probe, /' "$HOME/.config/anykeys/capture.lua" >>test.lua
fi
LD_PRELOAD=/opt/anykeys/tests/arch/compat.so Hyprland -c "$PWD/test.lua" >hypr.log 2>&1 &
pid=$!
sleep 2
for d in hypr/*; do if [[ -S $d/.socket.sock ]]; then export HYPRLAND_INSTANCE_SIGNATURE=${d##*/}; fi; done
for d in wayland-*; do if [[ -S $d && $d != "$WAYLAND_DISPLAY" ]]; then export WAYLAND_DISPLAY=$d; break; fi; done
export XDG_CURRENT_DESKTOP=Hyprland
hyprctl -j monitors
systemctl --user import-environment WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE XDG_CURRENT_DESKTOP XDG_SESSION_ID
if [[ $1 != foreign-owner ]]; then
    python /opt/anykeys/tests/arch/notifications.py "$1" &
fi
sleep .5
if [[ $1 == unsafe ]]; then
    mkdir foreign
    cp /usr/lib/anykeys/anykeys.so foreign/
    hyprctl plugin load "$PWD/foreign/anykeys.so"
fi
if [[ $1 == login-retry ]]; then
    # Keep the packaged ExecStart. Only its bus endpoint is initially missing.
    test ! -e "$PWD/ak-login-bus"
    mkdir -p systemd/user/anykeys-start.service.d
    printf '[Service]\nEnvironment=DBUS_SESSION_BUS_ADDRESS=unix:path=%s/ak-login-bus\n' "$PWD" \
        >systemd/user/anykeys-start.service.d/guest.conf
    mkdir ak-real
    cp /usr/bin/systemctl ak-real/systemctl
    cat >ak-systemctl <<'SH'
#!/usr/bin/bash
set -eu
if [[ $* == "--user daemon-reload" ]]; then
    log=$XDG_RUNTIME_DIR/ak-preflight
    if [[ ! -e $log ]]; then
        sha256sum "$HOME/.local/state/anykeys/pending.json" >"$XDG_RUNTIME_DIR/ak-original"
        echo failure >"$log"
        exit 1
    fi
    echo retry >>"$log"
fi
exec "$XDG_RUNTIME_DIR/ak-real/systemctl" "$@"
SH
    chmod 755 ak-systemctl
    printf 'BindReadOnlyPaths=%s/ak-systemctl:/usr/bin/systemctl\n' "$PWD" >>systemd/user/anykeys-start.service.d/guest.conf
    systemctl --user daemon-reload
fi
systemctl --user start graphical-session.target
sleep 2
echo "$pid" > ak-compositor
if [[ $1 == multiple ]]; then
    for i in {1..3600}; do
        [[ -e ak-finish-primary ]] && break
        sleep .1
    done
    test -e ak-finish-primary
    # End only the first test display through its private headless backend.
    swaymsg -s "$XDG_RUNTIME_DIR/sway-ipc.$UID.$sway_pid.sock" exit
fi
wait "$pid"
