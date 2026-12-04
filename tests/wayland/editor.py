import gi,os,sys
gi.require_version('Gtk','4.0')
from gi.repository import Gtk,GLib
from pathlib import Path
w=Gtk.Window(title=f'AnyKeys GTK Editor {os.getpid()}')
v=Gtk.TextView()
def changed(b):
    Path(sys.argv[1]).write_text(b.get_text(*b.get_bounds(),True))
v.get_buffer().connect('changed',changed)
w.set_child(v);w.present();v.grab_focus();GLib.MainLoop().run()
