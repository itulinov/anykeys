// Test observer loaded only in the independently started compositor.
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
export default class Probe extends Extension {
    enable() {
        this._action = global.display.grab_accelerator('F12', Meta.KeyBindingFlags.NONE);
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 30, () => {
            // Exercise the same session-mode transition used by the lock screen,
            // without asking logind to lock the developer's physical session.
            const request = GLib.build_filenamev([GLib.get_home_dir(), 'mode-request']);
            if (GLib.file_test(request, GLib.FileTest.EXISTS)) {
                const mode = new TextDecoder().decode(GLib.file_get_contents(request)[1]);
                GLib.unlink(request);
                if (mode === 'lock')
                    Main.sessionMode.pushMode('unlock-dialog');
                else
                    Main.sessionMode.popMode('unlock-dialog');
            }
            const w = global.display.focus_window;
            const frame = w?.get_frame_rect();
            const [px, py] = global.get_pointer();
            GLib.file_set_contents(GLib.build_filenamev([GLib.get_home_dir(), 'observation']),
                JSON.stringify({ready: !Main.layoutManager._startingUp && !Main.overview.animationInProgress,
                    pointer: [px, py], frame: frame && [frame.x, frame.y, frame.width, frame.height],
                    mode: Main.actionMode, title: w?.get_title(), app: w?.get_wm_class(),
                    gtk: w?.get_gtk_application_id(), layout: Main.inputMethod?.currentSource?.id,
                    label: Main.panel.statusArea['anykeys@anykeys.local']?.get_first_child()?.text}));
            return GLib.SOURCE_CONTINUE;
        });
    }
    disable() {
        global.display.ungrab_accelerator(this._action);
        GLib.source_remove(this._timer);
    }
}
