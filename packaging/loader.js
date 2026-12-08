import Gio from 'gi://Gio';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

export default class Loader extends Extension {
    enable() {
        const root = Gio.File.new_for_path('/var/lib/anykeys/releases');
        const marker = root.get_child('current');
        const monitor = root.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, null);
        this._monitor = monitor;
        let request = 0;
        const refresh = async () => {
            const ticket = ++request;
            try {
                const version = new TextDecoder().decode(marker.load_contents(null)[1]).trim();
                if (!/^[0-9][A-Za-z0-9.+~-]*$/.test(version))
                    throw Error('Invalid AnyKeys release');
                if (version === this._version)
                    return;
                const dir = root.get_child(version);
                const module = await import(dir.get_child('extension.js').get_uri());
                if (this._monitor !== monitor || ticket !== request)
                    return;
                const next = new module.default({...this.metadata, dir, path: dir.get_path()});
                const previous = this._active;
                previous?.disable();
                try {
                    next.enable();
                } catch (error) {
                    previous?.enable();
                    throw error;
                }
                this._active = next;
                this._version = version;
            } catch (error) {
                if (this._monitor === monitor && ticket === request) {
                    console.error(error);
                    Main.notify('AnyKeys', String(error.message));
                }
            }
        };
        monitor.connect('changed', (_monitor, file, other) => {
            if (file.equal(marker) || other?.equal(marker))
                refresh();
        });
        refresh();
    }

    disable() {
        this._monitor?.cancel();
        this._monitor = null;
        this._active?.disable();
        this._active = this._version = null;
    }
}
