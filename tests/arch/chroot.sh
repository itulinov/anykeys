#!/usr/bin/bash
# Real libalpm, private package database, no host /run, /proc, /home or hooks.
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ $EUID != 0 ]]
root=$(mktemp -d)
umask 022
echo "Logs: $root/lab"
mkdir -p "$root"/{etc,run,tmp,dev,proc,sys,home/test/.config/anykeys,var/lib/pacman/local,var/cache/pacman/pkg,var/log,lab,usr/bin,usr/lib}
old=dist/anykeys-1.1.2-1-x86_64.pkg.tar.zst
new=dist/anykeys-1.1.3-1-x86_64.pkg.tar.zst
echo "63a8f188fc261d96267a8fbc2e76e4210e09a99be2e896707a4578fbc76692c8  $old" | sha256sum -c
(cd dist && sha256sum -c "${new##*/}.sha256")
cp "$old" "$root/lab/old.pkg.tar.zst"
cp "$new" "$root/lab/new.pkg.tar.zst"
cp extension/default.json "$root/home/test/.config/anykeys/config.json"
cp tests/arch/offline.sh "$root/lab/"
# Copy only packaged files, never the host pacman configuration.
mapfile -t deps < <(bsdtar -xOf "$new" .PKGINFO | sed -nE 's/^depend = ([^=<> ]+).*/\1/p')
mapfile -t packages < <(for dep in pacman bash coreutils grep sed "${deps[@]}"; do pactree -lu "$dep"; done | sort -u)
pacman -Qlq "${packages[@]}" | awk '/^\/usr\// && !/\/$/ {print substr($0,2)}' |
    grep -Ev '^usr/(share/|lib/dbus-daemon-launch-helper$|lib/modules/)' | sort -u > "$root/lab/files"
tar -C / --no-recursion -cf - -T "$root/lab/files" | tar -C "$root" --no-same-owner -xf -
ln -s usr/bin "$root/bin"
ln -s usr/lib "$root/lib"
ln -s usr/lib "$root/lib64"
cp /var/lib/pacman/local/ALPM_DB_VERSION "$root/var/lib/pacman/local/"
while read -r name version; do
    cp -R "/var/lib/pacman/local/$name-$version" "$root/var/lib/pacman/local/"
done < <(pacman -Q "${packages[@]}")
printf '[options]\nArchitecture = auto\nLocalFileSigLevel = Optional\n' > "$root/etc/pacman.conf"
printf 'root:x:0:0:root:/root:/bin/bash\n' > "$root/etc/passwd"
printf 'root:x:0:\n' > "$root/etc/group"
touch "$root/dev/null"
cd "$root"
exec env -i PATH=/usr/bin LANG=C.UTF-8 HOME=/root unshare --user --map-root-user --mount --pid --fork \
    chroot "$root" /bin/bash /lab/offline.sh
