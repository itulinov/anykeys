import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, Gtk


application = Gtk.Application(application_id="org.kde.konsole", flags=Gio.ApplicationFlags.NON_UNIQUE)
copies = Path(sys.argv[1])


def activate(app):
    window = Gtk.ApplicationWindow(application=app, title="AnyKeys delayed terminal")
    view = Gtk.TextView()
    view.get_buffer().set_text("Delayed terminal selection")
    count = 0

    def pressed(_controller, key, _code, modifiers):
        nonlocal count
        chord = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
        if Gdk.keyval_to_lower(key) != Gdk.KEY_c or modifiers & chord != chord:
            return False
        count += 1
        copies.write_text(str(count))
        if count == 2:
            view.get_clipboard().set_content(Gdk.ContentProvider.new_for_value("Delayed terminal selection"))
        elif count == 3:
            window.close()
        return True

    keys = Gtk.EventControllerKey()
    keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    keys.connect("key-pressed", pressed)
    window.add_controller(keys)
    window.set_child(view)
    window.present()
    view.grab_focus()


application.connect("activate", activate)
application.run([])
