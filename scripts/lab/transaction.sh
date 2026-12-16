#!/bin/bash
set -euo pipefail
export LC_ALL=C
test "${ANYKEYS_LAB:-}" = transaction
test "$(id -u)" = 0
if command -v cargo || command -v rustc || pacman -Q rust 2>/dev/null; then exit 1; fi
cd /lab
pacman -D --asexplicit $(pacman -Qq) > /dev/null
sha256sum new.pkg.tar.zst
install_check() {
    pacman --noconfirm -U "$1"
    pacman -Qk anykeys
    pacman -Qql anykeys > /tmp/paths
    while read -r path; do
        [[ "$path" == */ ]] && continue
        test "$(stat -c '%u:%g' "$path")" = 0:0
        test "$(pacman -Qoq -- "$path")" = anykeys
    done < /tmp/paths
    test -x /usr/bin/anykeys
    test -x /usr/bin/anykeys-hyprland
}
remove_check() {
    pacman --noconfirm -Rns anykeys
    test ! -e /usr/bin/anykeys
    test ! -e /usr/bin/anykeys-hyprland
    sha256sum -c /lab/user.sha
}
install_check new.pkg.tar.zst
XDG_CURRENT_DESKTOP=other /usr/bin/anykeys
echo 'PASS arch.install'
remove_check
if [[ -f old.pkg.tar.zst ]]; then
    install_check old.pkg.tar.zst
    sha256sum -c /lab/user.sha
    install_check new.pkg.tar.zst
    sha256sum -c /lab/user.sha
    remove_check
    echo 'PASS arch.upgrade'
fi
