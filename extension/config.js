import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import {compile} from './sequences.js';

function directory(parent) {
    const path = GLib.build_filenamev([parent, 'anykeys']);
    if (GLib.mkdir_with_parents(path, 0o700) !== 0)
        throw Error('Не удалось создать каталог AnyKeys');
    const dir = Gio.File.new_for_path(path);
    dir.set_attribute_uint32('unix::mode', 0o700, Gio.FileQueryInfoFlags.NONE, null);
    return dir;
}

export function runtimeDirectory() {
    return directory(GLib.get_user_runtime_dir());
}

function read(file) {
    let bytes;
    try {
        [, bytes] = file.load_contents(null);
    } catch {
        throw Error('Файл конфигурации недоступен');
    }
    try {
        return JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(bytes));
    } catch {
        throw Error('Некорректный JSON');
    }
}

function write(file, value) {
    const data = new TextEncoder().encode(JSON.stringify(value, null, 2) + '\n');
    file.replace_contents(data, null, false,
        Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION, null);
}

export class Settings {
    constructor(extensionDir, apply, cancel) {
        this._dir = directory(GLib.get_user_config_dir());
        this._desired = this._dir.get_child('config.json');
        this._good = this._dir.get_child('last-good.json');
        this._status = runtimeDirectory().get_child('status.json');
        this._apply = apply;
        this._cancel = cancel;
        if (!this._desired.query_exists(null) && !this._good.query_exists(null))
            write(this._desired, read(extensionDir.get_child('default.json')));
    }

    start() {
        this._monitor = this._dir.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, null);
        this._monitor.connect('changed', (_m, file, other) => {
            if (![file, other].some(f => f?.equal(this._desired)))
                return;
            this._cancel();
            if (this._timer)
                GLib.source_remove(this._timer);
            this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 40, () => {
                this._timer = 0;
                this._reload();
                return GLib.SOURCE_REMOVE;
            });
        });
        this._reload();
    }

    _reload() {
        let requested = null;
        let problem = '';
        try {
            const config = read(this._desired);
            requested = typeof config?.revision === 'string' && /^[a-f0-9-]{36}$/i.test(config.revision)
                ? config.revision : null;
            this._apply(config, compile(config));
            this._active = config.revision;
            write(this._good, config);
        } catch (error) {
            problem = error.message;
            if (!this._active && this._good.query_exists(null)) {
                try {
                    const previous = read(this._good);
                    this._apply(previous, compile(previous));
                    this._active = previous.revision;
                } catch {
                    problem += '. Резервная конфигурация также недоступна';
                }
            }
        }
        write(this._status, {requested, active: this._active ?? null, error: problem, online: true});
    }

    destroy() {
        this._monitor?.cancel();
        if (this._timer)
            GLib.source_remove(this._timer);
        write(this._status, {online: false, requested: null, active: null, error: ''});
    }
}
