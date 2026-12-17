#!/usr/bin/bash
set -euo pipefail
[[ $(id -un) == aktest && -n $HYPRLAND_INSTANCE_SIGNATURE ]]
grep -qw anykeys_disposable=1 /proc/cmdline
cd "$(mktemp -d)"
foot -e bash -c 'stty raw -echo && touch ready && cat >input' &
for i in {1..30}; do [[ -f ready ]] && break; sleep .1; done
test -f ready
hyprctl -j activewindow | python -c 'import json,sys; assert json.load(sys.stdin)["class"]=="foot"'
echo '66 -66 17 -17 50 -50 0' | /opt/anykeys/tests/arch/type
sleep 1
if [[ ${1:-} == stale ]]; then
    [[ -f input && ! -s input ]]
    exit 0
fi
cat input
[[ $(cat input) == 'Привет из AnyKeys!' ]]
