"""In the disposable guest, make the next GTK initialization fail once."""
import os
from pathlib import Path
import subprocess as sp
import time

if ("anykeys_disposable=1" not in Path("/proc/cmdline").read_text().split()
        or os.getuid() == 0 or Path.home() != Path("/home/aktest") or not __debug__):
    raise SystemExit(77)


def system(*args):
    return sp.check_output(["/usr/bin/systemctl", "--user", *args], text=True, timeout=3).strip()


def main(unit):
    return int(system("show", unit, "-p", "MainPID", "--value"))


assert not any(row.startswith("GDK_BACKEND=") for row in system("show-environment").splitlines())
old = main("anykeys.service")
tray = main("anykeys-tray.service")
assert min(old, tray) > 1
system("set-environment", "GDK_BACKEND=anykeys-invalid-test-backend")
try:
    print("armed", flush=True)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        handler = main("anykeys.service")
        if handler > 1 and handler != old and Path(f"/proc/{handler}/exe").samefile("/usr/bin/anykeys-hyprland"):
            details = dict(row.split("=", 1) for row in system(
                "show", "anykeys-tray.service", "-p", "ExecMainPID,ExecMainStatus,Result").splitlines())
            if (int(details["ExecMainPID"]) not in (0, tray) and int(details["ExecMainStatus"]) != 0
                    and details["Result"] == "exit-code"):
                print("new handler", handler, "failed tray", details, flush=True)
                break
        time.sleep(.025)
    else:
        raise AssertionError("no confirmed tray failure after handler replacement")
finally:
    system("unset-environment", "GDK_BACKEND")
