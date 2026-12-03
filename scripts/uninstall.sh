#!/bin/sh
set -eu
uuid=anykeys@anykeys.local
dest=${XDG_DATA_HOME:-"$HOME/.local/share"}/gnome-shell/extensions/$uuid
gnome-extensions disable "$uuid" 2>/dev/null || :
rm -f -- "$dest/metadata.json" "$dest/extension.js"
if [ -d "$dest" ]; then rmdir "$dest"; fi
