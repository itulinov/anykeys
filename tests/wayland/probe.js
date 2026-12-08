// Test observer loaded only in the independently started compositor.
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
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
            const app = w && Shell.WindowTracker.get_default().get_window_app(w);
            const [px, py] = global.get_pointer();
            const indicator = Main.panel.statusArea['anykeys@anykeys.local'];
            const content = indicator?.get_first_child();
            const icon = content?.get_first_child();
            const label = content?.get_last_child();
            const [x, y] = indicator?.get_transformed_position() ?? [];
            const [width, height] = indicator?.get_transformed_size() ?? [];
            GLib.file_set_contents(GLib.build_filenamev([GLib.get_home_dir(), 'observation']),
                JSON.stringify({ready: !Main.layoutManager._startingUp && !Main.overview.animationInProgress,
                    pointer: [px, py], frame: frame && [frame.x, frame.y, frame.width, frame.height],
                    mode: Main.actionMode, title: w?.get_title(), app: w?.get_wm_class(),
                    gtk: w?.get_gtk_application_id(), layout: Main.inputMethod?.currentSource?.id,
                    icon: icon?.visible && icon.gicon?.get_file().get_basename(),
                    indicator: indicator?.mapped && [x, y, width, height],
                    label: label?.visible ? label.text : null,
                    desktop: app?.get_id(), desktopIcon: app?.get_app_info()?.get_icon()?.to_string(),
                    maximized: w?.maximized_horizontally && w?.maximized_vertically,
                    window: w?.get_stable_sequence(),
                    editors: global.get_window_actors().filter(a =>
                        a.meta_window.get_title() === 'AnyKeys').length}));
            return GLib.SOURCE_CONTINUE;
        });
    }
    disable() {
        global.display.ungrab_accelerator(this._action);
        GLib.source_remove(this._timer);
    }
}
