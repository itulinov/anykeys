"""Private notification receiver in a disposable guest."""
from pathlib import Path
import os
import sys
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib


class Receiver(dbus.service.Object):
    @dbus.service.method("org.freedesktop.Notifications", in_signature="susssasa{sv}i", out_signature="u")
    def Notify(self, app, replaces, icon, summary, body, actions, hints, timeout):
        with (Path(os.environ["XDG_RUNTIME_DIR"]) / "notifications").open("a") as out:
            print(body, file=out)
        return 1


if __name__ == "__main__":
    if "anykeys_disposable=1" not in Path("/proc/cmdline").read_text().split():
        raise SystemExit(77)
    DBusGMainLoop(set_as_default=True)
    name = dbus.service.BusName("org.freedesktop.Notifications", dbus.SessionBus(), do_not_queue=True)
    service = Receiver(name, "/org/freedesktop/Notifications")
    loop = GLib.MainLoop()
    if sys.argv[1:] == ["multiple"]:
        def monitor():
            if (Path(os.environ["XDG_RUNTIME_DIR"]) / "ak-finish-primary").exists():
                loop.quit()
                return False
            return True
        GLib.timeout_add(100, monitor)
    loop.run()
