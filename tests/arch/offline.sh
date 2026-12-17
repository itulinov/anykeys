#!/usr/bin/bash
set -euo pipefail
[[ $EUID == 0 && ! -e /proc/1 && ! -e /run/systemd && -f /lab/new.pkg.tar.zst ]]
cd /lab
test ! -e /usr/share/libalpm/hooks/99-anykeys.hook
data=/home/test/.config/anykeys
sed -i 's/KEY_W/KEY_Q/g' "$data/config.json"
printf 'local data\n' > "$data/local"
cp "$data/config.json" "$data/last-good.json"
sha256sum "$data"/* > saved.sha
transaction() {
    local log=$1 rc=0
    shift
    echo "pacman --noconfirm $*" > "$log"
    timeout 55 pacman --noconfirm "$@" >> "$log" 2>&1 || rc=$?
    echo "exit=$rc" >> "$log"
    cat "$log"
    [[ $rc == 0 ]]
    ! grep -E 'scriptlet failed|command failed|Чтобы завершить обновление|Traceback' "$log" || return 1
    sha256sum -c saved.sha
}
transaction A12-install.log -U new.pkg.tar.zst
pacman -Qk anykeys
test -x /usr/lib/anykeys/activate
test -x /usr/lib/anykeys/session
transaction A17-remove.log -R anykeys
test ! -e /usr/lib/anykeys/session
transaction baseline.log -U old.pkg.tar.zst
test ! -e /usr/share/libalpm/hooks/99-anykeys.hook
transaction A12-upgrade.log -U new.pkg.tar.zst
[[ $(pacman -Q anykeys) == 'anykeys 1.1.3-1' ]]
transaction reinstall.log -U new.pkg.tar.zst
grep -F 'Checking AnyKeys session activation' reinstall.log
if pacman -U --noconfirm missing.pkg.tar.zst > A18.log 2>&1; then exit 1; fi
if grep -F 'AnyKeys 1.1.3 установлен' A18.log; then exit 1; fi
