#!/usr/bin/bash
# Only inside a throwaway Arch VM booted specifically for this test.
set -euo pipefail
[[ $EUID == 0 && -f /etc/arch-release && -d /run/systemd/system ]]
systemd-detect-virt --vm
grep -qw anykeys_disposable=1 /proc/cmdline
[[ $(getent passwd aktest | cut -d: -f6) == /home/aktest ]]
cd /opt/anykeys
mode=${1:?}
case $mode in cutoff-multiple|multiple-login|clean|system-logind|editor|rollback|manager|client-failure|login-retry|foreign-owner|omarchy|upgrade|unsafe|lua|lua-legacy|lua-stale|offline|login|offline-login|nobus|multiple|users) ;; *) exit 2;; esac
logs=$(mktemp -d /var/tmp/anykeys-XXXXXXXX)
echo "$logs"
exec > >(tee "$logs/$mode.log") 2>&1
trap 'echo "exit=$?"' EXIT
set -x
scenario=$mode
if [[ $scenario == cutoff-multiple ]]; then mode=multiple; fi
if [[ $scenario == multiple-login ]]; then mode=login; fi
old=dist/anykeys-1.1.2-1-x86_64.pkg.tar.zst
new=dist/anykeys-1.1.3-1-x86_64.pkg.tar.zst
(cd dist && sha256sum -c "${new##*/}.sha256")
echo "63a8f188fc261d96267a8fbc2e76e4210e09a99be2e896707a4578fbc76692c8  $old" | sha256sum -c
message='AnyKeys 1.1.3 установлен. Чтобы завершить обновление, выйдите из учётной записи и войдите снова или перезагрузите компьютер.'
uid=$(id -u aktest)
runtime=/run/user/$uid
account=/home/aktest
marker=$account/.local/state/anykeys/pending.json
config=$account/.config/anykeys/config.json
as_user() {
    runuser -u aktest -- env -i PATH=/usr/bin LANG=C.UTF-8 HOME="$account" XDG_RUNTIME_DIR="$runtime" \
        DBUS_SESSION_BUS_ADDRESS="unix:path=$runtime/bus" "$@"
}
session() {
    as_user systemd-run --user --wait --pipe --collect --quiet "$@"
}
verify_editor() {
    [[ $(as_user systemctl --user show -p MainPID --value ak-editor) == "$editor" ]]
    session /usr/bin/python /opt/anykeys/tests/arch/editor.py after "$editor"
    sha256sum -c "$logs/original"
}
install_new() {
    local since=$SECONDS cursor
    cursor=$(journalctl -n1 --show-cursor --no-pager | sed -n 's/^-- cursor: //p')
    test -n "$cursor"
    local -a runner=()
    if [[ ($mode == system-logind && $1 == transaction) || ($scenario == cutoff-multiple && $1 == initial) ]]; then
        runner=(systemd-run --pipe --wait --collect --quiet --working-directory=/opt/anykeys
                -p BindReadOnlyPaths=/usr/bin/false:/usr/bin/loginctl)
    fi
    timeout 155 "${runner[@]}" /usr/bin/pacman -U --noconfirm "$new" 2>&1 | tee "$logs/$1"
    echo "case=$mode transaction=$1 pacman=0 elapsed=$((SECONDS-since))"
    journalctl --after-cursor="$cursor" _UID="$uid" -o json > "$logs/$1.systemd"
    if [[ -f $runtime/anykeys-transaction.json ]]; then
        cat "$runtime/anykeys-transaction.json" | tee "$logs/$1.journal"
    fi
    pacman -Qk anykeys
    sha256sum -c "$logs/original"
}
if [[ $mode != login && $mode != login-retry && $mode != offline-login ]]; then
    if pacman -Q anykeys || [[ -e $config || -e $runtime ]]; then exit 1; fi
    as_user mkdir -p "$account/.config/anykeys"
    as_user cp extension/default.json "$config"
    if [[ $mode == system-logind || $mode == manager || $mode == rollback || $mode == omarchy || $mode == upgrade || $mode == unsafe || $mode == lua-legacy ]]; then
        pacman --noconfirm -U "$old"
    fi
    test ! -e /usr/share/libalpm/hooks/99-anykeys.hook
    if [[ $mode == lua || $mode == lua-stale ]]; then
        pacman --noconfirm -U "$new"
    fi
fi
if [[ $mode == login || $mode == login-retry ]]; then
    [[ -s $marker && -f $marker && ! -L $marker ]]
    as_user cat "$marker" > "$logs/before-login"
elif [[ $mode == offline-login ]]; then
    [[ ! -e $marker && ! -L $marker ]]
fi
sha256sum "$config" > "$logs/original"
if [[ $mode == offline ]]; then
    install_new A09
    if grep -F "$message" "$logs/A09"; then exit 1; fi
    exit 0
fi
systemd-run --unit=ak-display --uid=aktest -p PAMName=login -E XDG_SESSION_TYPE=wayland \
    -E XDG_SESSION_DESKTOP=Hyprland -E HOME="$account" /usr/bin/bash /opt/anykeys/tests/arch/display.sh "$mode"
for i in {1..100}; do [[ -s $runtime/ak-compositor ]] && break; sleep .2; done
pid=$(cat "$runtime/ak-compositor")
compositor_start=$(awk '{print $22}' "/proc/$pid/stat")
loginctl list-sessions
session hyprctl -j version
session hyprctl -j plugin list
snapshot() {
    [[ $(readlink "/proc/$pid/exe") == /usr/bin/Hyprland ]]
    [[ $(awk '{print $22}' "/proc/$pid/stat") == "$compositor_start" ]]
    session hyprctl -j plugin list
    grep -E 'anykeys(-paste)?\.so' "/proc/$pid/maps" || [[ $mode == lua* ]]
    local name main binary
    for name in anykeys anykeys-tray; do
        main=$(as_user systemctl --user show -p MainPID --value "$name.service")
        echo "$name pid=$main"
        awk '{print $1,$22}' "/proc/$main/stat" > "$logs/$name.$1.start"
        [[ $main -gt 1 ]]
        sha256sum "/proc/$main/exe" | tee "$logs/$name.$1"
        if [[ $1 == current ]]; then
            binary=anykeys-hyprland
            if [[ $name == anykeys-tray ]]; then binary=anykeys; fi
            [[ /proc/$main/exe -ef /usr/bin/$binary ]]
        fi
    done
    if [[ $1 == current ]]; then
        session /usr/bin/python -I /opt/anykeys/tests/arch/active.py
    fi
    [[ $(pgrep -u "$uid" -fx /usr/bin/anykeys-hyprland | wc -l) == 1 ]]
    [[ $(pgrep -u "$uid" -fx /usr/bin/anykeys) == "$main" ]]
    [[ $(as_user busctl --user list | awk '$1=="local.anykeys.Tray" {print $2}') == "$main" ]]
}
if [[ $mode == login || $mode == login-retry || $mode == offline-login ]]; then
    if [[ $mode == login-retry ]]; then
        for i in {1..60}; do
            journalctl -b _UID="$uid" _SYSTEMD_USER_UNIT=anykeys-start.service -o cat --no-pager > "$logs/retry"
            grep -F 'AnyKeys login retry sid=' "$logs/retry" && break
            sleep .1
        done
        grep -F 'AnyKeys login retry sid=' "$logs/retry"
        cmp "$marker" "$logs/before-login"
        as_user ln -s "$runtime/bus" "$runtime/ak-login-bus"
        as_user busctl --address="unix:path=$runtime/ak-login-bus" get-property org.freedesktop.systemd1 \
            /org/freedesktop/systemd1 org.freedesktop.systemd1.Manager Environment >/dev/null
        echo 'Manager.Environment available'
    fi
    for i in {1..180}; do
        [[ ! -e $marker && -s $runtime/anykeys-active.json ]] && break
        sleep .1
    done
    snapshot current
    session /usr/bin/bash /opt/anykeys/tests/arch/paste.sh
    if [[ $mode == login || $mode == login-retry ]]; then
        if [[ $mode == login-retry ]]; then
            sid=$(python -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["session"])' "$runtime/anykeys-active.json")
            journalctl -b _UID="$uid" _SYSTEMD_USER_UNIT=anykeys-start.service -o cat --no-pager > "$logs/retry"
            grep -Fx "AnyKeys login retry sid=$sid: systemctl daemon-reload" "$logs/retry"
            as_user cat "$runtime/ak-preflight" > "$logs/preflight"
            diff <(printf 'failure\nretry\n') "$logs/preflight"
            [[ $(as_user cut -d' ' -f1 "$runtime/ak-original") == "$(sha256sum "$logs/before-login" | cut -d' ' -f1)" ]]
        fi
        python -I - "$logs/before-login" "$runtime/anykeys-active.json" "$scenario" <<'PYTHON'
import json, sys
old, active = (json.load(open(name)) for name in sys.argv[1:3])
print(old, active)
assert old["version"] == "1.1.3" and old["reason"] == (10 if sys.argv[3] == "multiple-login" else 13)
if sys.argv[3] == "multiple-login":
    assert len(old["logins"]) == 2
    new = active["login"]
    assert old["boot"] != new["boot"] or [new["session"], new["start"]] not in old["logins"]
assert old["uid"] == active["login"]["uid"]
for entry in (old, active["login"]):
    assert entry["session"].isalnum() and entry["start"] > 0 and entry["boot"]
assert any(old[k] != active["login"][k] for k in ("boot", "session", "start"))
PYTHON
    fi
    [[ ! -e $marker && ! -L $marker ]]
    test ! -s "$runtime/notifications"
    exit 0
fi
if [[ $mode == users ]]; then
    other=/run/user/$(id -u akother)
    test ! -e "$other"
    systemd-run --unit=ak-other --uid=akother -p PAMName=login -E XDG_SESSION_TYPE=wayland \
        -E XDG_SESSION_DESKTOP=Hyprland -E HOME=/home/akother /usr/bin/bash /opt/anykeys/tests/arch/display.sh clean
    for i in {1..100}; do [[ -s $other/ak-compositor ]] && break; sleep .2; done
    test -s "$other/ak-compositor"
    loginctl list-sessions
fi
if [[ $mode == multiple || $mode == foreign-owner ]]; then
    primary=$(tr '\0' '\n' < "/proc/$pid/environ" | sed -n 's/^XDG_SESSION_ID=//p')
    [[ $primary =~ ^[[:alnum:]]+$ ]]
    if [[ $scenario == cutoff-multiple ]]; then
        install_new initial
        grep -Fx "$message" "$logs/initial"
        grep -Fx 'AnyKeys — недоступны сведения logind' "$logs/initial"
        cp /run/anykeys.logind-cutoff "$logs/cutoff"
        cutoff=$(cat "$logs/cutoff")
        first_start=$(loginctl show-session "$primary" -p TimestampMonotonic --value)
        (( first_start > 0 && first_start <= cutoff ))
        [[ ! -e $marker && ! -e $runtime/anykeys-active.json && ! -s $runtime/notifications ]]
    fi
    second_desktop=Hyprland
    second_command=(/usr/bin/bash /opt/anykeys/tests/arch/display.sh second)
    if [[ $mode == foreign-owner ]]; then
        second_desktop=TestDesktop
        second_command=(/usr/bin/python /opt/anykeys/tests/arch/notifications.py)
    fi
    systemd-run --unit=ak-second --uid=aktest -p PAMName=login -E XDG_SESSION_TYPE=wayland \
        -E XDG_SESSION_DESKTOP="$second_desktop" -E HOME="$account" /usr/bin/bash -ec \
        'echo "${XDG_SESSION_ID:?}" > "$XDG_RUNTIME_DIR/ak-second"; exec "$@"' _ "${second_command[@]}"
    for i in {1..50}; do [[ -s $runtime/ak-second ]] && break; sleep .1; done
    second=$(cat "$runtime/ak-second")
    [[ $second =~ ^[[:alnum:]]+$ && $second != "$primary" ]]
    if [[ $mode == multiple ]]; then
        for i in {1..100}; do [[ -s $runtime/ak-secondary ]] && break; sleep .1; done
        secondary=$(cat "$runtime/ak-secondary")
        if [[ $scenario == cutoff-multiple ]]; then
            second_start=$(loginctl show-session "$second" -p TimestampMonotonic --value)
            (( second_start > cutoff ))
            printf '%s %s %s\n' "$first_start" "$cutoff" "$second_start" > "$logs/bounds"
        fi
        awk '{print $22}' "/proc/$secondary/stat" > "$logs/secondary-start"
        awk '/anykeys(-paste)?\.so/ {print $1,$4,$5}' "/proc/$secondary/maps" > "$logs/secondary-maps"
        [[ $secondary != "$pid" && /proc/$secondary/exe -ef /usr/bin/Hyprland ]]
    fi
    verify_sessions() {
        local sid details
        for sid in "$primary" "$second"; do
            details=$(loginctl show-session "$sid" -p User -p Class -p Type -p Active -p State -p Remote -p TimestampMonotonic -p Desktop)
            echo "$details"
            for field in "User=$uid" Type=wayland Active=yes State=active Remote=no; do
                grep -Fx "$field" <<< "$details"
            done
            grep -Ex 'Class=user(-early)?' <<< "$details"
        done
    }
    verify_sessions
    for i in {1..50}; do
        owner=$(as_user busctl --user list | awk '$1=="org.freedesktop.Notifications" {print $2}')
        [[ $owner =~ ^[0-9]+$ ]] && break
        sleep .1
    done
    expected=$primary
    if [[ $mode == foreign-owner ]]; then expected=$second; fi
    tr '\0' '\n' < "/proc/$owner/environ" | grep -Fx "XDG_SESSION_ID=$expected"
fi
if [[ $mode == manager ]]; then
    snapshot previous
    awk '/anykeys(-paste)?\.so/ {print $1,$4,$5}' "/proc/$pid/maps" > "$logs/before"
    python -I tests/arch/manager.py 2>&1 | tee "$logs/manager"
    grep -Fx "$message" "$logs/manager"
    grep -Fx 'AnyKeys — недоступны пользовательская шина или systemd' "$logs/manager"
    grep -Fx "$message" "$runtime/notifications"
    python -I -c 'import json,sys; assert json.load(open(sys.argv[1]))["reason"]==11' "$marker"
    snapshot deferred
    for service in anykeys anykeys-tray; do diff "$logs/$service.previous" "$logs/$service.deferred"; done
    diff "$logs/before" <(awk '/anykeys(-paste)?\.so/ {print $1,$4,$5}' "/proc/$pid/maps")
    sha256sum -c "$logs/original"
    session /usr/bin/bash /opt/anykeys/tests/arch/paste.sh
    exit 0
fi
if [[ $mode == client-failure ]]; then
    as_user busctl --user list
    unshare --mount --propagation private bash -ec 'mount --bind /usr/bin/false /usr/bin/systemctl; timeout 155 pacman --noconfirm -U "$1"' _ "$new" 2>&1 | tee "$logs/client-failure"
    grep -Fx "$message" "$logs/client-failure"
    grep -Fx 'AnyKeys — не подтверждено состояние процессов или открыт редактор службы' "$logs/client-failure"
    grep -Fx "$message" "$runtime/notifications"
    sha256sum -c "$logs/original"
    exit 0
fi
if [[ $mode == nobus ]]; then
    # Hide the guest bus socket only in the transaction's private mount namespace.
    unshare --mount --propagation private bash -ec 'mount --bind /dev/null "$1"; timeout 155 pacman --noconfirm -U "$2"' _ "$runtime/bus" "$new" 2>&1 | tee "$logs/A10"
    grep -F "$message" "$logs/A10"
    sha256sum -c "$logs/original"
    exit 0
fi
if [[ $mode =~ ^(system-logind|upgrade|unsafe|omarchy|lua|lua-legacy|lua-stale|rollback)$ ]]; then
    snapshot previous
    session /usr/bin/bash /opt/anykeys/tests/arch/paste.sh
    awk '/anykeys(-paste)?\.so/ {print $1,$4,$5}' "/proc/$pid/maps" > "$logs/before"
    if [[ $mode == omarchy ]]; then
        install -d -o aktest /proof
        install -d /lab
        install -m755 tests/arch/type /lab/type
        as_user systemctl --user start wayland-wm-app-daemon.service
        as_user systemd-run --user --unit=ak-shell --setenv=OMARCHY_PATH=/usr/share/omarchy \
            --setenv=PATH=/usr/bin:/usr/share/omarchy/bin --setenv=QT_QPA_PLATFORM=wayland \
            /usr/bin/quickshell -n -p /usr/share/omarchy/shell
        sleep 4
        session /usr/bin/python /opt/anykeys/tests/arch/indicator.py
    else
        as_user systemd-run --user --unit=ak-editor /usr/bin/anykeys --settings
        sleep 2
        editor=$(as_user systemctl --user show -p MainPID --value ak-editor)
        [[ $editor -gt 1 ]]
        session /usr/bin/python /opt/anykeys/tests/arch/editor.py before "$editor"
    fi
fi
if [[ $mode == rollback ]]; then
    as_user python -I tests/arch/rollback.py > "$logs/fault" &
    watcher=$!
    for i in {1..100}; do [[ -s $logs/fault ]] && break; sleep .1; done
    grep -Fx armed "$logs/fault"
fi
if [[ $mode == lua-stale ]]; then
    cp "$runtime/anykeys-active.json" "$logs/active-before"
    session /usr/bin/anykeys-hyprland --lua-expected > "$logs/mapA"
    session hyprctl -j binds > "$logs/loaded"
    as_user python -I - "$config" <<'PY'
import json, pathlib, sys, uuid
path = pathlib.Path(sys.argv[1])
data = json.loads(path.read_text())
data["revision"] = str(uuid.uuid4())
data["rules"][0]["text"] = "Revision B"
path.write_text(json.dumps(data))
PY
    sha256sum "$config" > "$logs/original"
    session /usr/bin/anykeys-hyprland --lua-sync
    session /usr/bin/anykeys-hyprland --lua-expected > "$logs/mapB"
    python -I - "$logs" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
a, b, binds = [json.loads((root / name).read_text()) for name in ("mapA", "mapB", "loaded")]
assert a["revision"] != b["revision"] and dict(a, revision=b["revision"]) == b
assert sum(x.get("description") == "AnyKeys Lua 1.1 " + a["revision"] for x in binds) == 1
PY
fi
install_new transaction
if [[ $mode == system-logind ]]; then
    grep -Fx "$message" "$logs/transaction"
    grep -Fx 'AnyKeys — недоступны сведения logind' "$logs/transaction"
    grep -E ' deferred$' /run/anykeys.transaction
    cp /run/anykeys.logind-cutoff "$logs/cutoff"
    loginctl list-sessions
    session /usr/bin/anykeys-hyprland --start
    install_new repeated
    grep -Fx 'AnyKeys — активация отложена до нового входа' "$logs/repeated"
    cmp "$logs/cutoff" /run/anykeys.logind-cutoff
    [[ ! -e $marker && ! -e $runtime/anykeys-active.json ]]
    snapshot retained
    for service in anykeys anykeys-tray; do
        for suffix in "" .start; do
            diff "$logs/$service.previous$suffix" "$logs/$service.retained$suffix"
        done
    done
    diff "$logs/before" <(awk '/anykeys(-paste)?\.so/ {print $1,$4,$5}' "/proc/$pid/maps")
    verify_editor
    session /usr/bin/bash /opt/anykeys/tests/arch/paste.sh
    exit 0
fi
if [[ $mode == lua-stale || $mode == lua-legacy ]]; then
    grep -Fx "$message" "$logs/transaction"
    grep -F "$message" "$runtime/notifications"
    python -I -c 'import json,sys; assert json.load(open(sys.argv[1]))["reason"] == 13' "$marker"
    snapshot retained
    for service in anykeys anykeys-tray; do diff "$logs/$service.previous" "$logs/$service.retained"; done
    verify_editor
    if [[ $mode == lua-stale ]]; then
        cmp "$runtime/anykeys-active.json" "$logs/active-before"
        session hyprctl -j binds > "$logs/retained-binds"
        cmp "$logs/loaded" "$logs/retained-binds"
        cursor=$(journalctl -n1 --show-cursor --no-pager | sed -n 's/^-- cursor: //p')
        test -n "$cursor"
        session /usr/bin/bash /opt/anykeys/tests/arch/paste.sh stale
        journalctl --after-cursor="$cursor" _UID="$uid" _SYSTEMD_USER_UNIT=anykeys.service -o cat > "$logs/rejected"
        grep -F 'AnyKeys Lua: Проверьте фокус и обновите карту --lua-sync' "$logs/rejected"
    else
        test ! -e "$runtime/anykeys-active.json"
        session /usr/bin/bash /opt/anykeys/tests/arch/paste.sh
    fi
    exit 0
fi
if [[ $mode == rollback ]]; then
    wait "$watcher"
    cat "$logs/fault"
    grep -Fx "$message" "$logs/transaction"
    python -I - "$logs/transaction.journal" <<'PYTHON'
import json, sys
tx = json.load(open(sys.argv[1]))
assert tx["step"] == "restored" and not tx["attempts"]
PYTHON
    for name in anykeys anykeys-tray; do
        main=$(as_user systemctl --user show -p MainPID --value "$name.service")
        [[ $main -gt 1 ]]
        [[ $(sha256sum "/proc/$main/exe" | cut -d' ' -f1) == "$(cut -d' ' -f1 "$logs/$name.previous")" ]]
        test ! -e "$runtime/systemd/user/$name.service.d/99-anykeys-restore.conf"
    done
    verify_editor
    session /usr/bin/bash /opt/anykeys/tests/arch/paste.sh
    exit 0
fi
if [[ $mode == users ]]; then
    runuser -u akother -- env -i PATH=/usr/bin HOME=/home/akother XDG_RUNTIME_DIR="$other" \
        DBUS_SESSION_BUS_ADDRESS="unix:path=$other/bus" systemd-run --user --wait --pipe --collect --quiet \
        /usr/bin/python -I /opt/anykeys/tests/arch/active.py
    for dir in "$runtime" "$other"; do
        python -I - "$dir" <<'PYTHON'
import json, sys
from pathlib import Path
directory = Path(sys.argv[1])
state = json.loads((directory / 'anykeys-active.json').read_text())
print(directory, state)
assert state["compositor"] == int((directory / 'ak-compositor').read_text())
for pid in state["services"].values():
    assert Path(f"/proc/{pid}").stat().st_uid == directory.stat().st_uid
PYTHON
    done
fi
if [[ -n ${editor:-} ]]; then
    verify_editor
fi
if [[ $mode == omarchy ]]; then
    session /usr/bin/python /opt/anykeys/tests/arch/indicator.py
    session /usr/bin/env OMARCHY_PATH=/usr/share/omarchy PATH=/usr/bin:/usr/share/omarchy/bin omarchy-menu summon apps
    session /usr/bin/env ANYKEYS_LAB=login python /opt/anykeys/scripts/lab/menu.py
fi
if [[ $mode == unsafe || $mode == multiple || $mode == foreign-owner ]]; then
    [[ $(grep -Fc "$message" "$logs/transaction") == 1 ]]
    cat "$marker"
    if [[ $mode == unsafe ]]; then
        grep -F "$message" "$runtime/notifications"
        snapshot deferred
        for service in anykeys anykeys-tray; do
            diff "$logs/$service.previous" "$logs/$service.deferred"
        done
        session /usr/bin/python /opt/anykeys/tests/arch/tray_settings.py old
        menu_editor=$(as_user cat "$runtime/ak-menu-editor")
        [[ $menu_editor =~ ^[1-9][0-9]+$ && $menu_editor != "$editor" ]]
        session /usr/bin/python /opt/anykeys/tests/arch/editor.py before "$menu_editor" menu | tee "$logs/menu-before"
        cp "$marker" "$logs/pending"
        cp "$runtime/notifications" "$logs/notified"
        as_user systemd-run --user --unit=ak-launch /usr/bin/anykeys-hyprland --launch
        sleep 2
        launched=$(as_user systemctl --user show -p MainPID --value ak-launch)
        [[ $launched -gt 1 && /proc/$launched/exe -ef /usr/bin/anykeys ]]
        session hyprctl -j clients | python -c 'import json,sys; assert any(c["pid"]==int(sys.argv[1]) for c in json.load(sys.stdin))' "$launched"
        as_user systemctl --user start anykeys-start.service
        session /usr/bin/anykeys-hyprland --start
        install_new repeated
        verify_editor
        session /usr/bin/python /opt/anykeys/tests/arch/editor.py after "$menu_editor" menu | tee "$logs/menu-after"
        sha256sum -c "$logs/original"
        diff "$logs/pending" "$marker"
        diff "$logs/notified" "$runtime/notifications"
        snapshot repeated
        for service in anykeys anykeys-tray; do diff "$logs/$service.previous" "$logs/$service.repeated"; done
        diff "$logs/before" <(awk '/anykeys(-paste)?\.so/ {print $1,$4,$5}' "/proc/$pid/maps")
        session /usr/bin/bash /opt/anykeys/tests/arch/paste.sh
    else
        verify_sessions
        grep -F "AnyKeys activation uid=$uid sid=$primary" "$logs/transaction"
        grep -Fx 'AnyKeys — несколько графических сеансов' "$logs/transaction"
        if [[ $mode == foreign-owner ]]; then
            test ! -s "$runtime/notifications"
        else
            [[ $(grep -Fxc "$message" "$runtime/notifications") == 1 ]]
            python -I - "$marker" "$primary" "$second" <<'PYTEST'
import json, pathlib, subprocess, sys
record = json.load(open(sys.argv[1]))
assert record["boot"] == pathlib.Path("/proc/sys/kernel/random/boot_id").read_text().strip()
assert record["uid"] == pathlib.Path(sys.argv[1]).stat().st_uid
expected = {}
for sid in sys.argv[2:]:
    details = subprocess.check_output(["loginctl", "show-session", sid], text=True)
    info = dict(row.split("=", 1) for row in details.splitlines() if "=" in row)
    assert info["Desktop"].lower() == "hyprland"
    expected[sid] = int(info["TimestampMonotonic"])
assert sorted(record["logins"]) == sorted([sid, start] for sid, start in expected.items())
PYTEST
            cp "$marker" "$logs/pending"
            cp "$runtime/notifications" "$logs/notified"
            install_new repeated
            verify_sessions
            diff "$logs/pending" "$marker"
            diff "$logs/notified" "$runtime/notifications"
            [[ /proc/$secondary/exe -ef /usr/bin/Hyprland && /proc/$pid/exe -ef /usr/bin/Hyprland ]]
            survivor_start=$(loginctl show-session "$second" -p TimestampMonotonic --value)
            survivor_pid_start=$(awk '{print $22}' "/proc/$secondary/stat")
            units() {
                as_user systemctl --user show anykeys.service anykeys-tray.service \
                    -p MainPID -p ActiveState -p ExecMainStartTimestampMonotonic
            }
            units > "$logs/units-before"
            [[ $(grep -c '^MainPID=0$' "$logs/units-before") == 2 ]]
            as_user touch "$runtime/ak-finish-primary"
            for i in {1..150}; do
                ids=$(loginctl show-user "$uid" -p Sessions --value)
                [[ " $ids " != *" $primary "* ]] && break
                sleep .1
            done
            [[ " $ids " != *" $primary "* && " $ids " == *" $second "* ]]
            [[ ! -e /proc/$pid ]]
            [[ $(loginctl show-session "$second" -p Active --value) == yes ]]
            [[ $(loginctl show-session "$second" -p TimestampMonotonic --value) == "$survivor_start" ]]
            as_user touch "$runtime/ak-survivor"
            for i in {1..300}; do [[ -s $runtime/ak-survived ]] && break; sleep .1; done
            read -r sid live receiver < "$runtime/ak-survived"
            [[ $sid == "$second" && $live == "$secondary" && /proc/$live/exe -ef /usr/bin/Hyprland ]]
            [[ $(awk '{print $22}' "/proc/$live/stat") == "$survivor_pid_start" ]]
            [[ $(loginctl show-session "$sid" -p TimestampMonotonic --value) == "$survivor_start" ]]
            [[ $(loginctl show-session "$sid" -p Active --value) == yes ]]
            [[ $(as_user busctl --user list | awk '$1=="org.freedesktop.Notifications" {print $2}') == "$receiver" ]]
            cmp "$logs/secondary-start" <(awk '{print $22}' "/proc/$live/stat")
            diff "$logs/secondary-maps" <(awk '/anykeys(-paste)?\.so/ {print $1,$4,$5}' "/proc/$live/maps")
            if [[ $scenario == cutoff-multiple ]]; then
                cmp "$logs/cutoff" /run/anykeys.logind-cutoff
                [[ $survivor_start == "$second_start" ]]
            fi
            units > "$logs/units-after"
            diff "$logs/units-before" "$logs/units-after"
            cmp "$logs/pending" "$marker"
            cmp "$logs/notified" "$runtime/notifications"
            test ! -e "$runtime/anykeys-active.json"
        fi
        python -I -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d["reason"]==10 and d["session"]==sys.argv[2]' "$marker" "$primary"
        if as_user systemctl --user is-active --quiet anykeys.service; then exit 1; fi
    fi
    exit 0
fi
if grep -F "$message" "$logs/transaction"; then exit 1; fi
python -I tests/arch/events.py "$logs/transaction" "$uid"
snapshot current
if [[ -n ${editor:-} ]]; then
    [[ $(as_user systemctl --user show -p MainPID --value ak-editor) == "$editor" ]]
    diff "$logs/before" <(awk '/anykeys(-paste)?\.so/ {print $1,$4,$5}' "/proc/$pid/maps")
fi
session /usr/bin/bash /opt/anykeys/tests/arch/paste.sh
if [[ $mode == editor ]]; then
    session /usr/bin/python /opt/anykeys/tests/arch/tray_settings.py new
    menu_editor=$(cat "$runtime/ak-menu-editor")
    session /usr/bin/python /opt/anykeys/tests/arch/editor.py before "$menu_editor"
    install_new editor
    grep -Fx "$message" "$logs/editor"
    snapshot retained
    for service in anykeys anykeys-tray; do diff "$logs/$service.current" "$logs/$service.retained"; done
    session /usr/bin/python /opt/anykeys/tests/arch/editor.py after "$menu_editor"
    sha256sum -c "$logs/original"
    exit 0
fi
install_new reinstall
if [[ -n ${editor:-} ]]; then verify_editor; fi
[[ $(grep -Fc "AnyKeys activation uid=$uid sid=" "$logs/reinstall") == 1 ]]
python -I tests/arch/events.py "$logs/reinstall" "$uid"
if grep -F "$message" "$logs/reinstall"; then exit 1; fi
snapshot current
session /usr/bin/bash /opt/anykeys/tests/arch/paste.sh
test ! -e "$marker"
test ! -s "$runtime/notifications"

if [[ $mode == lua ]]; then
    session /usr/bin/anykeys-hyprland --lua-expected > "$logs/expected"
    session hyprctl -j binds > "$logs/full"
    session bash -c 'echo "64 -64 0" | /opt/anykeys/tests/arch/type'
    sleep .5
    session hyprctl -j binds > "$logs/missing"
    python -I - "$logs" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
expected = json.loads((root / "expected").read_text())
assert 25 in expected["codes"] and 58 in expected["codes"]
def events(name):
    binds = json.loads((root / name).read_text())
    assert sum(b.get("description") == "AnyKeys Lua 1.1 " + expected["revision"] for b in binds) == 1
    return sorted((b["keycode"], b["release"]) for b in binds
                  if b.get("submap") == "anykeys-lua" and b["keycode"])
full = events("full")
assert full == sorted((k, r) for k in [9, expected["leader"], *expected["codes"]] for r in (False, True))
assert events("missing") == [pair for pair in full if pair[0] != 25]
PY
    cp "$runtime/anykeys-active.json" "$logs/active-before"
    install_new missing-pair
    grep -Fx "$message" "$logs/missing-pair"
    grep -F "$message" "$runtime/notifications"
    python -I -c 'import json,sys; assert json.load(open(sys.argv[1]))["reason"] == 13' "$marker"
    cmp "$runtime/anykeys-active.json" "$logs/active-before"
    snapshot retained
    for service in anykeys anykeys-tray; do diff "$logs/$service.current" "$logs/$service.retained"; done
    verify_editor
fi
