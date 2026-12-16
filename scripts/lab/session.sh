#!/bin/bash
set -euo pipefail
work=$1
package=$2
device=${ANYKEYS_RENDER_NODE:-$(find /dev/dri -name 'renderD*' 2>/dev/null | sort | tail -1 || true)}
[[ "$device" =~ ^/dev/dri/renderD[0-9]+$ && -c "$device" ]] || exit 77
image=docker.io/library/archlinux:base
podman image exists "$image" || { echo "UNAVAILABLE $image"; exit 77; }
bsdtar -xf "$package" -C "$work" usr etc
cp -rn /usr/lib/systemd/user/. "$work/usr/lib/systemd/user/"
gcc -std=gnu17 -fPIC -shared "$(dirname "$0")/compat.c" -o "$work/compat.so" -ldl -lwayland-client
cp "$(dirname "$0")/login.sh" "$work/"
install -m755 /usr/bin/sway "$work/sway"
id=$(id -u)
test "$id" -gt 0 || exit 77
name=anykeys-session-$(cat /proc/sys/kernel/random/uuid)
trap 'podman rm -f --ignore "$name" >/dev/null 2>&1 || :' EXIT
args=()
for path in usr/lib/anykeys usr/share/anykeys usr/bin/anykeys usr/bin/anykeys-hyprland usr/lib/systemd/user usr/share/applications/anykeys.desktop; do
    args+=(-v "$work/$path:/$path:ro")
done
cycles=(1 2)
if [[ ${3:-} == omarchy ]]; then
    cycles=(omarchy)
    mkdir "$work/proof"
    dbus-uuidgen >"$work/machine-id"
    args+=(-v "$work/machine-id:/etc/machine-id:ro")
    cp "$(dirname "$0")/menu.py" "$work/"
    gcc "$(dirname "$0")/keys.c" -o "$work/type" -lwayland-client -lxkbcommon
    icon=usr/share/icons/hicolor/128x128/apps/anykeys.png
    args+=(-v "$work/$icon:/$icon:ro" -v "$work/proof:/proof:rw")
fi
podman run -d --name "$name" --pull=never --network=none --systemd=always --userns=keep-id --user=0:0 \
    -v /usr:/usr:ro -v /etc/fonts:/etc/fonts:ro -v "$work:/lab:ro" "${args[@]}" --device "$device" \
    --entrypoint /usr/lib/systemd/systemd "$image" --unit=basic.target
sleep 2
podman exec "$name" install -d -o "$id" -m700 /tmp/home
for cycle in "${cycles[@]}"; do
    runtime=/run/user/$id
    podman exec "$name" install -d -o "$id" -m700 "$runtime"
    podman exec "$name" systemd-run --unit="lab-$cycle" --property=Delegate=yes --uid="$id" \
        --setenv=HOME=/tmp/home --setenv=XDG_RUNTIME_DIR="$runtime" /usr/lib/systemd/systemd --user --unit=basic.target
    sleep 1
    podman exec --env ANYKEYS_LAB=login --user "$id" -w /tmp --env HOME=/tmp/home --env XDG_RUNTIME_DIR="$runtime" \
        --env DBUS_SESSION_BUS_ADDRESS="unix:path=$runtime/bus" --env WLR_RENDER_DRM_DEVICE="$device" \
        "$name" dbus-run-session -- bash /lab/login.sh "$cycle"
    podman exec "$name" systemctl stop "lab-$cycle"
done
if [[ $cycle != omarchy ]]; then echo 'PASS hypr.session'; fi
