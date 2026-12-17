"""Inspect the live tray registration and exported menu in the guest."""
from pathlib import Path
import dbus

if "anykeys_disposable=1" not in Path("/proc/cmdline").read_text().split() or not __debug__:
    raise SystemExit(77)
bus = dbus.SessionBus()
daemon = dbus.Interface(bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus"), "org.freedesktop.DBus")
pid = daemon.GetConnectionUnixProcessID("local.anykeys.Tray")
watch = "org.kde.StatusNotifierWatcher"
props = dbus.Interface(bus.get_object(watch, "/StatusNotifierWatcher"), "org.freedesktop.DBus.Properties")
items = [entry for entry in props.Get(watch, "RegisteredStatusNotifierItems")
         if daemon.GetConnectionUnixProcessID(entry.split("/")[0]) == pid]
print("tray pid", pid, "items", items)
item, = items
name, path = item.split("/", 1)
props = dbus.Interface(bus.get_object(name, "/" + path), "org.freedesktop.DBus.Properties")
menu = props.Get("org.kde.StatusNotifierItem", "Menu")
layout = dbus.Interface(bus.get_object(name, menu), "com.canonical.dbusmenu").GetLayout(0, -1, ["label", "enabled", "visible"])
labels = {str(data["label"]) for _, data, _ in layout[1][2]
          if "label" in data and data.get("enabled", True) and data.get("visible", True)}
print("menu", labels)
assert {"Настройки", "Выход"} <= labels
