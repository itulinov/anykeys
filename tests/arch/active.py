"""Cross-check a committed session with live process images in the guest."""
import json
import os
from pathlib import Path

if "anykeys_disposable=1" not in Path("/proc/cmdline").read_text().split() or not __debug__:
    raise SystemExit(77)
runtime = Path(os.environ["XDG_RUNTIME_DIR"])
active = json.loads((runtime / "anykeys-active.json").read_text())
tx = json.loads((runtime / "anykeys-transaction.json").read_text())
print(active, tx["id"], tx["step"])
assert tx["step"] == "committed" and tx["id"] == active["transaction"]
assert active["version"] == "1.1.3" and active["login"]["uid"] == os.getuid()
assert int((runtime / "ak-compositor").read_text()) == active["compositor"]
found = []
for proc in Path("/proc").glob("[0-9]*"):
    try:
        if proc.stat().st_uid != os.getuid():
            continue
        name = Path(os.readlink(proc / "exe").removesuffix(" (deleted)")).name
        if name not in ("anykeys", "anykeys-hyprland"):
            continue
        args = (proc / "cmdline").read_bytes().split(b"\0")[1:-1]
        if name == "anykeys" and args == [b"--settings"]:
            continue
        assert not args and (proc / "exe").samefile("/usr/bin/" + name)
        unit = "anykeys-tray.service" if name == "anykeys" else "anykeys.service"
        assert active["services"][unit] == int(proc.name)
        assert active["snapshots"][unit]["start"] == int((proc / "stat").read_text().rsplit(")", 1)[1].split()[19])
        env = (proc / "environ").read_bytes().split(b"\0")
        for key in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE"):
            assert f"{key}={os.environ[key]}".encode() in env
        found.append(unit)
    except (FileNotFoundError, ProcessLookupError):
        continue
assert sorted(found) == ["anykeys-tray.service", "anykeys.service"]
