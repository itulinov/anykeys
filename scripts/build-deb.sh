#!/bin/bash
set -euo pipefail

root=$(cd -- "$(dirname -- "$0")/.." && pwd)
dist="$root/dist"
package=gnome-shell-extension-anykeys
revision=23

metadata=$(python3 - "$root/extension/metadata.json" <<'PY'
import json
import re
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    metadata = json.load(source)

uuid = metadata["uuid"]
version = metadata["version-name"]
shell_versions = metadata["shell-version"]
if not re.fullmatch(r"[A-Za-z0-9._-]+@[A-Za-z0-9._-]+", uuid):
    sys.exit("Invalid extension UUID")
if not re.fullmatch(r"[0-9][A-Za-z0-9.+~]*", version):
    sys.exit("Invalid package version in version-name")
if len(shell_versions) != 1 or not re.fullmatch(r"[1-9][0-9]*", shell_versions[0]):
    sys.exit("Expected one GNOME Shell major version in shell-version")
print(uuid, version, shell_versions[0])
PY
)
read -r uuid upstream shell_major <<< "$metadata"
version="$upstream-$revision"
arch=$(dpkg --print-architecture)
filename="${package}_${version}_${arch}.deb"
cd "$root"
cargo build --locked --release -p anykeys

mkdir -p -- "$dist"
work=$(mktemp -d "$dist/.build-XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
trap 'exit 1' HUP INT TERM

umask 022
stage="$work/package"
extensions="$stage/usr/share/gnome-shell/extensions/$uuid"
install -d -m 0755 "$stage/DEBIAN" "$extensions"
install -m 0644 extension/metadata.json "$extensions/"
install -m 0644 packaging/loader.js "$extensions/extension.js"
payload="$stage/usr/share/anykeys/payload"
install -d "$payload"
install -m 0644 extension/*.js extension/default.json extension/chatgpt.py extension/kitty-selection.py icon/default.png icon/active.png "$payload/"
install -D -m 0755 packaging/migrate-user "$stage/usr/libexec/anykeys/migrate-user"
install -Dm644 icon/default.png "$stage/usr/share/icons/hicolor/128x128/apps/anykeys.png"
units="$stage/usr/lib/systemd/user"
install -D -m 0644 packaging/anykeys-migrate.service "$units/anykeys-migrate.service"
install -d "$units/org.gnome.Shell@wayland.service.d"
printf '[Unit]\nWants=anykeys-migrate.service\nAfter=anykeys-migrate.service\n' > "$units/org.gnome.Shell@wayland.service.d/anykeys.conf"
sed "s/@VERSION@/$version/g" packaging/postinst > "$stage/DEBIAN/postinst"
chmod 0755 "$stage/DEBIAN/postinst"
install -D -m 0755 "$root/target/release/anykeys" "$stage/usr/bin/anykeys"
install -D -m 0644 "$root/packaging/anykeys.desktop" "$stage/usr/share/applications/anykeys.desktop"
# Resolve the versioned ELF dependencies for this native build.
mkdir "$work/debian"
printf 'Source: anykeys\n\nPackage: %s\nArchitecture: any\n' "$package" > "$work/debian/control"
deps=$(cd "$work" && dpkg-shlibdeps -O -e"$stage/usr/bin/anykeys")
cat > "$stage/DEBIAN/control" <<EOF
Package: $package
Version: $version
Architecture: $arch
Maintainer: itulinov <itulinov@users.noreply.github.com>
Section: gnome
Priority: optional
Depends: gnome-shell (>= $shell_major), gnome-shell (<< $((shell_major + 1))), ${deps#shlibs:Depends=}, libwayland-client0, libegl1, libxkbcommon0, libglib2.0-bin, python3, libnotify-bin
Description: Configurable text snippets for GNOME Shell
 AnyKeys pastes text using physical key sequences and includes a settings editor.
EOF

dpkg-deb --root-owner-group --build "$stage" "$work/$filename" >&2
mv -fT -- "$work/$filename" "$dist/$filename"
printf '%s\n' "$dist/$filename"
