#!/usr/bin/env bash
set -euo pipefail

# Отдельный процесс GTK. Не выводит коды, символы или последовательности.
if [[ ${1:-} == client ]]; then
    [[ -n ${HYPRLAND_INSTANCE_SIGNATURE:-} && ${WAYLAND_DISPLAY:-} != "${ANYKEYS_PARENT:-}" ]] || exit 1
    exec env GDK_BACKEND=wayland python3 - <<'PY'
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, GLib

loop = GLib.MainLoop()
window = Gtk.Window(title="AnyKeys POC-001")
window.set_default_size(520, 300)
label = Gtk.Label()
window.set_child(label)
keys = Gtk.EventControllerKey()
keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
window.add_controller(keys)
held = set()
presses = repeats = releases = orphan = 0

def update():
    label.set_text(f"Нажатия {presses}   Повторы {repeats}   Отпускания {releases}\n"
                   f"Без нажатия {orphan}   Зажато {len(held)}\n\n"
                   "F8 → W → M     Alt+Shift меняет раскладку\n"
                   "F6 перезагрузка     F7 новое окно\n"
                   "Ctrl+Alt+F12 выход из стенда")

def down(controller, symbol, code, mods):
    global presses, repeats
    if code in held:
        repeats += 1
    else:
        presses += 1
        held.add(code)
    update()
    return True

def up(controller, symbol, code, mods):
    global releases, orphan
    releases += 1
    orphan += int(code not in held)
    held.discard(code)
    update()

keys.connect("key-pressed", down)
keys.connect("key-released", up)
window.connect("close-request", lambda *_: loop.quit())
update()
window.present()
loop.run()
PY
fi

cd -- "$(dirname -- "$0")/../.."
case ${1:-model} in
    model) exec lua -E -e 'package.path="integrations/hyprland/?.lua"' tests/hyprland/capture.lua ;;
    nested|verify) ;;
    *) echo "bash tests/hyprland/run.sh [model|verify|nested]" >&2; exit 2 ;;
esac

if [[ $1 == nested ]]; then
    parent=${WAYLAND_DISPLAY:?Нужна родительская сессия Wayland}
    [[ $parent == /* ]] || parent="${XDG_RUNTIME_DIR:?}/$parent"
    [[ -S $parent ]] || exit 1
    export WAYLAND_DISPLAY="$parent" ANYKEYS_PARENT="$parent"
fi
umask 077
sandbox=$(mktemp -d /tmp/anykeys-poc.XXXXXXXX)
echo "Временный каталог стенда $sandbox"
mkdir -p "$sandbox/.config/hypr" "$sandbox/runtime"
cp integrations/hyprland/anykeys.lua "$sandbox/.config/hypr/"
cp tests/hyprland/capture.lua "$sandbox/.config/hypr/hyprland.lua"
cp tests/hyprland/run.sh "$sandbox/"
unset DISPLAY HYPRLAND_INSTANCE_SIGNATURE WAYLAND_SOCKET DBUS_SESSION_BUS_ADDRESS
export HOME="$sandbox" XDG_RUNTIME_DIR="$sandbox/runtime" XDG_CONFIG_HOME="$sandbox/.config"
export XDG_CACHE_HOME="$sandbox/.cache" XDG_DATA_HOME="$sandbox/.local/share" XDG_STATE_HOME="$sandbox/.local/state"
export LUA_PATH="$XDG_CONFIG_HOME/hypr/?.lua;;"
cd "$sandbox"
if [[ $1 == verify ]]; then
    exec Hyprland --verify-config -c "$XDG_CONFIG_HOME/hypr/hyprland.lua"
fi
exec Hyprland -c "$XDG_CONFIG_HOME/hypr/hyprland.lua"
