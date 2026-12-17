"""Open settings via the actual tray menu and identify the new window."""
import json
from pathlib import Path
import subprocess
import time
import sys
import os

import dbus

if "anykeys_disposable=1" not in Path("/proc/cmdline").read_text().split() or not __debug__:
    raise SystemExit(77)
bus = dbus.SessionBus()
name = bus.get_name_owner("local.anykeys.Tray")
daemon = dbus.Interface(bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus"), "org.freedesktop.DBus")
tray = daemon.GetConnectionUnixProcessID(name)
mode, = sys.argv[1:]
assert mode in ("old", "new")
assert str(Path(f"/proc/{tray}/exe").readlink()) == "/usr/bin/anykeys" + (" (deleted)" if mode == "old" else "")
before = {item["pid"] for item in json.loads(subprocess.check_output(["hyprctl", "-j", "clients"]))}
menu = dbus.Interface(bus.get_object(name, "/org/ayatana/NotificationItem/anykeys/Menu"), "com.canonical.dbusmenu")
_, layout = menu.GetLayout(0, -1, ["label"])
item, = [key for key, data, _ in layout[2] if data.get("label") == "Настройки"]
menu.Event(item, "clicked", dbus.Int32(0, variant_level=1), dbus.UInt32(0))
for _ in range(50):
    clients = json.loads(subprocess.check_output(["hyprctl", "-j", "clients"], timeout=2))
    for client in clients:
        if client["pid"] in before:
            continue
        proc = Path(f"/proc/{client['pid']}")
        try:
            if (proc / "status").read_text().split("PPid:")[1].split()[0] != str(tray):
                continue
            assert (proc / "exe").samefile("/usr/bin/anykeys")
            assert (proc / "cmdline").read_bytes().split(b"\0")[1:] == [b"--settings", b""]
            assert (proc / "cgroup").read_text() == Path(f"/proc/{tray}/cgroup").read_text()
            assert bus.get_name_owner("local.anykeys.Tray") == name
            print("tray", tray, mode, "opened settings", client["pid"])
            (Path(os.environ["XDG_RUNTIME_DIR"]) / "ak-menu-editor").write_text(proc.name)
            raise SystemExit(0)
        except FileNotFoundError:
            continue
    time.sleep(.1)
raise AssertionError("no editor window launched by the deferred tray")
