import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const terminalIds = new Set([
    'kitty', 'net.kovidgoyal.kitty', 'org.gnome.ptyxis', 'ptyxis',
    'org.gnome.terminal', 'gnome-terminal', 'gnome-terminal-server',
    'org.kde.konsole', 'konsole',
]);

export class Paste {
    constructor() {
        this._keyboard = Clutter.get_default_backend().get_default_seat()
            .create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
    }

    send(window, text, overrides, done) {
        this.cancel();
        this._done = done;
        // Wait for popModal to return keyboard focus to the Wayland client.
        this._timer = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            this._timer = 0;
            this._done = null;
            try {
                const focused = () => window && global.display.focus_window === window &&
                    !Main.sessionMode.isLocked && Main.actionMode === Shell.ActionMode.NORMAL;
                if (!focused())
                    return GLib.SOURCE_REMOVE;
                const app = Shell.WindowTracker.get_default().get_window_app(window);
                const desktopId = app?.get_id();
                const ids = [window.get_gtk_application_id(), window.get_wm_class(), desktopId?.replace(/\.desktop$/, '')];
                const id = ids.find(candidate => candidate && Object.hasOwn(overrides, candidate));
                const shift = id !== undefined
                    ? overrides[id] === 'Ctrl+Shift+V'
                    : ids.some(candidate => terminalIds.has(candidate?.toLowerCase())) ||
                      app?.get_app_info()?.get_categories()?.split(';').includes('TerminalEmulator');
                St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, text);
                if (focused()) {
                    // Linux evdev codes expected by ClutterVirtualInputDevice.
                    const codes = shift ? [29, 42, 47] : [29, 47];
                    for (const code of codes)
                        this._keyboard.notify_key(GLib.get_monotonic_time(), code, Clutter.KeyState.PRESSED);
                    for (const code of codes.reverse())
                        this._keyboard.notify_key(GLib.get_monotonic_time(), code, Clutter.KeyState.RELEASED);
                }
            } finally {
                done();
            }
            return GLib.SOURCE_REMOVE;
        });
    }

    cancel() {
        if (this._timer)
            GLib.source_remove(this._timer);
        this._timer = 0;
        const done = this._done;
        this._done = null;
        done?.();
    }
}
