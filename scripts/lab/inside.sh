set -eu
test "${ANYKEYS_LAB:-}" = hypr
mkdir -m700 /tmp/run /tmp/home /tmp/home/.config
cp -R /fixture /tmp/home/.config/anykeys
export WLR_BACKENDS=headless WLR_RENDERER=gles2 WLR_LIBINPUT_NO_DEVICES=1 WLR_HEADLESS_OUTPUTS=1
echo 'output HEADLESS-1 resolution 1024x768' > sway.conf
sway -c /tmp/sway.conf >sway.log 2>&1 &
sleep 1
export WAYLAND_DISPLAY=wayland-1
for d in /tmp/run/wayland-*; do if test -S "$d"; then export WAYLAND_DISPLAY=${d##*/}; break; fi; done
echo 'hl.monitor({output="",mode="preferred",position="auto",scale=1})' >test.lua
if [[ "$1" == lua ]]; then anykeys-hyprland --lua-sync >>test.lua; fi
LD_PRELOAD=/tools/compat.so Hyprland -c /tmp/test.lua >hypr.log 2>&1 &
export COMPOSITOR_PID=$!
sleep 2
export HYPRLAND_INSTANCE_SIGNATURE=$(ls /tmp/run/hypr|head -1)
for d in /tmp/run/wayland-*; do if [[ -S "$d" && ${d##*/} != "$WAYLAND_DISPLAY" ]]; then export WAYLAND_DISPLAY=${d##*/}; break; fi; done
export XDG_CURRENT_DESKTOP=Hyprland
hyprctl -j monitors >/dev/null || { tail -30 hypr.log; exit 77; }
foot -e bash -c 'stty raw -echo && touch /tmp/ready && cat >/tmp/input' >foot.log 2>&1 &
sleep 1
anykeys-hyprland >events 2>&1 &
export HELPER=$!
trap 'tail -12 events; tail -3 foot.log' EXIT
sleep 1
python -u /test/functional.py "$1"
