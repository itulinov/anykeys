#!/bin/bash
set -euo pipefail
export LC_ALL=C
root=$1
package=$2
previous=$3
mkdir -p "$root"/{etc,run,tmp,dev,proc,sys,home/test/.config/anykeys,var/lib/pacman/local,var/cache/pacman/pkg,var/log,lab}
# Assemble only the installed Arch runtime dependency closure. No host configuration or home.
mapfile -t deps < <(bsdtar -xOf "$package" .PKGINFO | sed -nE 's/^depend = ([^=<> ]+).*/\1/p')
(( ${#deps[@]} > 0 ))
for dep in pacman bash coreutils grep sed "${deps[@]}"; do
    pactree -lu "$dep"
done | sort -u > "$root/lab/packages"
mapfile -t packages < "$root/lab/packages"
pacman -Qlq "${packages[@]}" | awk '/^\/usr\// && !/\/$/ {print substr($0,2)}' | grep -Ev '^usr/(share/factory/|lib/dbus-daemon-launch-helper$)' | sort -u > "$root/lab/files"
tar -C / --no-recursion -cf - -T "$root/lab/files" | tar -C "$root" --no-same-owner -xf -
ln -s usr/bin "$root/bin"
ln -s usr/lib "$root/lib"
ln -s usr/lib "$root/lib64"
ln -s usr/bin "$root/sbin"
cp /var/lib/pacman/local/ALPM_DB_VERSION "$root/var/lib/pacman/local/"
while read -r name version; do
    cp -R "/var/lib/pacman/local/$name-$version" "$root/var/lib/pacman/local/"
done < <(pacman -Q "${packages[@]}")
printf '[options]\nArchitecture = auto\nLocalFileSigLevel = Optional\n' > "$root/etc/pacman.conf"
printf 'root:x:0:0:root:/root:/bin/bash\n' > "$root/etc/passwd"
printf 'root:x:0:\n' > "$root/etc/group"
cp "$package" "$root/lab/new.pkg.tar.zst"
if [[ -f $previous ]]; then cp "$previous" "$root/lab/old.pkg.tar.zst"; fi
cp "$(dirname "$0")/transaction.sh" "$root/lab/"
name=anykeys-lab-$(cat /proc/sys/kernel/random/uuid)
trap 'podman rm -f --ignore "$name" >/dev/null 2>&1 || :' EXIT
podman run -e ANYKEYS_LAB=transaction --name "$name" --rm --network=none --rootfs "$root" /bin/bash /lab/transaction.sh
