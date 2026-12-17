#!/bin/bash
set -euo pipefail

root=$(cd -- "$(dirname -- "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

cd "$root"
cp -R Cargo.toml Cargo.lock crates extension icon packaging "$work/"
cp packaging/arch/PKGBUILD "$work/"
cp packaging/arch/anykeys.install "$work/"
mkdir -p "$root/dist"
cd "$work"
export PKGDEST="$root/dist" PKGEXT='.pkg.tar.zst' BUILDDIR="$work"
makepkg --force --nosign
package=$(makepkg --packagelist)
cd "$root/dist"
sha256sum -- "${package##*/}" > "${package##*/}.sha256"
printf "%s\n" "$package"
