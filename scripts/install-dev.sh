#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
dest=${XDG_DATA_HOME:-"$HOME/.local/share"}/gnome-shell/extensions/anykeys@anykeys.local
install -d "$dest"
install -m 644 "$root"/extension/*.json "$root"/extension/*.js "$root"/extension/chatgpt.py "$root"/extension/kitty-selection.py "$root/icon/default.png" "$root/icon/active.png" "$dest/"
printf 'Установлено в %s\n' "$dest"
