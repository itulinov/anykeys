"""Verify an unsaved value by copying it twice from the same focused widget."""
import json
import os
import re
from pathlib import Path
import subprocess as sp
import sys
import time

if "anykeys_disposable=1" not in Path("/proc/cmdline").read_text().split() or not __debug__:
    raise SystemExit(77)
pid = int(sys.argv[2])
role = sys.argv[3] if len(sys.argv) > 3 else "editor"
assert role in ("editor", "menu")
draft = "draft" + str(pid)
proc = Path(f"/proc/{pid}")
identity = dict(pid=pid, ppid=(proc / "status").read_text().split("PPid:")[1].split()[0],
                comm=(proc / "comm").read_text().strip(), exe=str((proc / "exe").readlink()),
                inode=(proc / "exe").stat().st_ino, cgroup=(proc / "cgroup").read_text().strip(),
                start=(proc / "stat").read_text().rsplit(")", 1)[1].split()[19])


def focused():
    return json.loads(sp.check_output(["hyprctl", "-j", "activewindow"], timeout=2))


client, = [c for c in json.loads(sp.check_output(["hyprctl", "-j", "clients"], timeout=2))
           if c["pid"] == pid and c["mapped"]]
address = identity["address"] = client["address"]
assert re.fullmatch(r"0x[0-9a-fA-F]+", address)
print(identity)
record = Path(os.environ["XDG_RUNTIME_DIR"]) / f"ak-window-{role}-{pid}"
identity.pop("exe")
if sys.argv[1] == "before":
    record.write_text(json.dumps(identity))
else:
    assert identity == json.loads(record.read_text())
if focused().get("address") != address:
    sp.run(["hyprctl", "dispatch", f'hl.dsp.focus({{window="address:{address}"}})'], check=True, timeout=2)
for _ in range(30):
    window = focused()
    if window.get("address") == address and window.get("pid") == pid:
        break
    time.sleep(.05)
else:
    raise AssertionError("original editor did not regain focus")
keyboard = sp.Popen(["/opt/anykeys/tests/arch/type"], stdin=sp.PIPE, stdout=sp.PIPE, text=True)


def keys(sequence):
    print(sequence, 0, file=keyboard.stdin, flush=True)
    assert keyboard.stdout.readline().strip() == "ok"


def read_selection():
    sp.run(["wl-copy", "sentinel"], check=True, timeout=3)
    keys("29 30 -30 46 -46 -29")
    time.sleep(.15)
    return sp.check_output(["wl-paste", "-n"], timeout=3).decode()


if sys.argv[1] == "before":
    digits = [11 if d == "0" else int(d) + 1 for d in str(pid)]
    suffix = " ".join(f"{key} -{key}" for key in digits)
    for _ in range(32):
        # Tab, select all, then type 'draft'. Never save the form.
        keys("15 -15 29 30 -30 -29 32 -32 19 -19 30 -30 33 -33 20 -20 " + suffix)
        if read_selection() == draft:
            break
    else:
        raise AssertionError("no editable field received draft")
else:
    assert read_selection() == draft
print("editor", pid, sys.argv[1], role, draft)
keyboard.stdin.close()
assert keyboard.wait(timeout=3) == 0
