#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$root"
cargo build --locked --release -p anykeys
./scripts/install-dev.sh
bindir="$HOME/.local/bin"
apps="${XDG_DATA_HOME:-"$HOME/.local/share"}/applications"
install -Dm644 icon/default.png "${XDG_DATA_HOME:-"$HOME/.local/share"}/icons/hicolor/128x128/apps/anykeys.png"
install -d "$bindir" "$apps"
install -m 755 target/release/anykeys "$bindir/anykeys"
# The desktop launcher also works when ~/.local/bin is outside the session PATH.
python3 - "$bindir/anykeys" "$apps/anykeys.desktop" <<'PY'
import sys
from pathlib import Path
binary, dest = sys.argv[1:]
arg = binary.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '\\$').replace(chr(96), '\\' + chr(96))
Path(dest).write_text(Path('packaging/anykeys.desktop').read_text().replace('Exec=/usr/bin/anykeys', f'Exec="{arg}"'))
PY
