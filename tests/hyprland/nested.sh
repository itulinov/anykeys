#!/bin/bash
set -euo pipefail
root=${1:?temporary pacman root}
# The package supplies paths absent from a clean host. Its layer takes priority.
usr=(--overlay-src /usr --overlay-src "$root/usr" --ro-overlay /usr
     --symlink usr/lib /lib --symlink usr/lib /lib64)
if [[ ${2:-} == --check-overlay ]]; then
    bwrap --unshare-user --die-with-parent --clearenv "${usr[@]}" \
        --ro-bind "$root/usr" /installed /usr/bin/bash -ec '
        for file in bin/anykeys bin/anykeys-hyprland lib/anykeys/anykeys.so share/anykeys/default.json; do
            /usr/bin/cmp "/installed/$file" "/usr/$file"
        done'
    echo 'Installed files in /usr overlay OK'
    exit 0
fi
parent=${WAYLAND_DISPLAY:?run from a Wayland session}
[[ $parent == /* ]] || parent=$XDG_RUNTIME_DIR/$parent
test -S "$parent"
cc tests/hyprland/keys.c -o "$root/keys" -lwayland-client -lxkbcommon
timeout 35 bwrap --unshare-all --die-with-parent --new-session --clearenv \
    "${usr[@]}" \
    --symlink usr/bin /bin --ro-bind /etc /etc --ro-bind /sys /sys \
    --proc /proc --dev /dev --dev-bind /dev/dri /dev/dri --tmpfs /tmp \
    --ro-bind "$parent" /parent --ro-bind "$root/keys" /keys \
    --setenv PATH /usr/bin --setenv LANG C.UTF-8 --setenv HOME /tmp/home \
    --setenv XDG_RUNTIME_DIR /tmp/runtime --chdir /tmp dbus-run-session -- bash -seu <<'SESSION'
set -o pipefail
mkdir -m700 "$XDG_RUNTIME_DIR"
install -Dm644 /usr/share/anykeys/default.json "$HOME/.config/anykeys/config.json"
echo 'hl.monitor({output="", mode="preferred", position="auto", scale="auto"})' > /tmp/test.lua
trap 'tail -30 compositor.log >&2' ERR
WAYLAND_DISPLAY=/parent Hyprland -c /tmp/test.lua >compositor.log 2>&1 &
compositor=$!
until compgen -G "$XDG_RUNTIME_DIR/hypr/*/.socket2.sock" >/dev/null; do
    kill -0 "$compositor"
    sleep .1
done
sockets=("$XDG_RUNTIME_DIR"/hypr/*/.socket2.sock)
instance=${sockets[0]%/*}
export HYPRLAND_INSTANCE_SIGNATURE=${instance##*/}
while :; do
    for display in "$XDG_RUNTIME_DIR"/wayland-*; do
        [[ -S $display ]] || continue
        export WAYLAND_DISPLAY=${display##*/}
        break 2
    done
    kill -0 "$compositor"
    sleep .1
done
until hyprctl -j plugin list | jq -e 'type == "array"' >/dev/null; do
    kill -0 "$compositor"
    sleep .1
done
/usr/bin/anykeys-hyprland >events &
daemon=$!
until hyprctl -j plugin list | jq -ce '.[] | select(.name=="anykeys")'; do
    kill -0 "$daemon"
    sleep .1
done
echo 'Hyprland loaded the AnyKeys plugin'
name=io.github.itulinov.AnyKeys
timeout 5 gdbus wait --session "$name"
gdbus introspect --session --dest "$name" --object-path /io/github/itulinov/AnyKeys |
    grep -F 'OpenFirefox('
owner=$(gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
    --method org.freedesktop.DBus.NameHasOwner org.gnome.Shell)
[[ $owner == '(false,)' ]]
echo 'AnyKeys exports OpenFirefox without owning org.gnome.Shell'
foot -e bash -c 'stty raw -echo && touch /tmp/ready && cat >/tmp/input' &
terminal=$!
until [[ -f ready ]] && hyprctl -j activewindow | jq -e '.class=="foot"'; do
    kill -0 "$terminal"
    sleep .1
done
sleep .5
echo "Sending F8 → W → M to focused foot"
/keys
printf '"example"\n' | cmp - events
printf 'Привет из AnyKeys!' | cmp - input
echo "F8 → W → M OK: $(cat input)"
SESSION
