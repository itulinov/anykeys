#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
pkg=$(realpath "${1:?pass the built package path}")
(cd "$(dirname "$pkg")" && sha256sum -c "$(basename "$pkg").sha256")
pacman -Qip "$pkg"
pacman -Qlp "$pkg"
[[ $(pacman -Qp "$pkg") == "anykeys "* ]]
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
root=$work/root
mkdir -p "$root/var/lib/pacman" "$work/old"
cp -R /var/lib/pacman/local "$root/var/lib/pacman/"
printf '[options]\nArchitecture = auto\nLocalFileSigLevel = Optional\n' > "$work/pacman.conf"
isolated_pacman() {
    unshare -Ur pacman --config "$work/pacman.conf" --root "$root" \
        --cachedir "$work" --logfile "$work/pacman.log" --noconfirm "$@"
}
isolated_pacman -U "$pkg"
isolated_pacman -Qkk anykeys
if [[ ${TEST_OVERLAY:-0} == 1 || ${TEST_HYPRLAND:-0} == 1 ]]; then
    bash tests/hyprland/nested.sh "$root" --check-overlay
fi
session_status=0
if [[ ${TEST_HYPRLAND:-0} == 1 ]]; then
    bash tests/hyprland/nested.sh "$root" || session_status=$?
    if (( session_status )); then
        echo "F8 → W → M unconfirmed (nested.sh exit=$session_status)" >&2
    fi
else
    echo "F8 → W → M skipped (TEST_HYPRLAND disabled)"
fi
isolated_pacman -R anykeys
# Simulate a previous release with the same payload.
bsdtar -xf "$pkg" -C "$work/old"
sed -i 's/^pkgver = .*/pkgver = 0.0.0-1/' "$work/old/.PKGINFO"
bsdtar --uid 0 --gid 0 -cf "$work/old.pkg.tar" -C "$work/old" .PKGINFO usr
isolated_pacman -U "$work/old.pkg.tar"
export HOME="$root/home/test" XDG_CONFIG_HOME="$root/home/test/.config"
config=$XDG_CONFIG_HOME/anykeys/config.json
mkdir -p "$(dirname "$config")"
sed 's/Пример/Мой пример/' "$root/usr/share/anykeys/default.json" > "$config"
cp "$config" "$work/saved"
isolated_pacman -U "$pkg"
isolated_pacman -Qkk anykeys
cmp "$config" "$work/saved"
cmp extension/default.json "$root/usr/share/anykeys/default.json"
for binary in "$root"/usr/bin/anykeys{,-hyprland} "$root/usr/lib/anykeys/anykeys.so"; do
    test -x "$binary"
    libs=$(ldd "$binary")
    [[ $libs != *"not found"* ]]
done
if [[ ${TEST_DAEMON:-0} == 1 ]]; then
    ANYKEYS_TEST_ROOT="$root" python3 tests/hyprland/daemon.py
fi
isolated_pacman -R anykeys
cmp "$config" "$work/saved"
test -z "$(find "$root/usr" -type f -print -quit 2>/dev/null || true)"
echo 'Package upgrade and removal OK'
exit "$session_status"
