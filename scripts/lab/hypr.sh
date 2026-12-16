#!/bin/bash
set -euo pipefail
work=$1
package=$2
device=${ANYKEYS_RENDER_NODE:-$(find /dev/dri -name 'renderD*' 2>/dev/null | sort | tail -1 || true)}
[[ "$device" =~ ^/dev/dri/renderD[0-9]+$ && -c "$device" ]] || exit 77
bsdtar -xf "$package" -C "$work" usr
cp -rn /usr/lib/systemd/user/. "$work/usr/lib/systemd/user/"
cd "$(dirname "$0")"
gcc keys.c -o "$work/type" -lwayland-client -lxkbcommon
gcc -std=gnu17 -fPIC -shared compat.c -o "$work/compat.so" -ldl -lwayland-client
ulimit -c 0
for mode in native lua; do
    timeout -k 3 65 bwrap --unshare-all --die-with-parent --new-session --clearenv \
      --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 \
      --ro-bind /etc /etc --ro-bind /sys /sys --proc /proc --dev /dev --tmpfs /tmp --tmpfs /run \
      --dev-bind "$device" "$device" --setenv WLR_RENDER_DRM_DEVICE "$device" \
      --ro-bind "$work/usr/lib/anykeys" /usr/lib/anykeys --ro-bind "$work/usr/share/anykeys" /usr/share/anykeys \
      --ro-bind "$work/usr/bin/anykeys-hyprland" /usr/bin/anykeys-hyprland --ro-bind "$work/usr/bin/anykeys" /usr/bin/anykeys \
      --ro-bind "$work/usr/share/applications/anykeys.desktop" /usr/share/applications/anykeys.desktop \
      --ro-bind "$work/usr/share/icons/hicolor/128x128/apps/anykeys.png" /usr/share/icons/hicolor/128x128/apps/anykeys.png \
      --ro-bind "$work/usr/lib/systemd/user" /usr/lib/systemd/user \
      --ro-bind "$PWD" /test --ro-bind "$work/type" /tools/type --ro-bind "$work/compat.so" /tools/compat.so \
      --ro-bind "$work/home/test/.config/anykeys" /fixture --setenv ANYKEYS_LAB hypr --setenv HOME /tmp/home --setenv PATH /usr/bin \
      --setenv XDG_RUNTIME_DIR /tmp/run --setenv LANG C.UTF-8 --setenv GIO_USE_VFS local --chdir /tmp dbus-run-session -- bash /test/inside.sh "$mode"
done
