#!/bin/sh
set -eu
uuid=anykeys@anykeys.local
data=${XDG_DATA_HOME:-"$HOME/.local/share"}
dest=$data/gnome-shell/extensions/$uuid
gnome-extensions disable "$uuid" 2>/dev/null || :
for file in any.png default.png active.png metadata.json default.json extension.js capture.js config.js sequences.js paste.js chatgpt.js chatgpt.py kitty-selection.py; do
    rm -f -- "$dest/$file"
done
if [ -d "$dest" ]; then rmdir "$dest"; fi
rm -f -- "$HOME/.local/bin/anykeys" "$data/applications/anykeys.desktop" "$data/icons/hicolor/128x128/apps/anykeys.png"
