import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import {Capture} from './capture.js';
import {ChatGPT} from './chatgpt.js';
import {runtimeDirectory, Settings} from './config.js';
import {isTerminal, Paste} from './paste.js';
import {accelerator} from './sequences.js';

const CHATGPT_INTERFACE = `
<node>
  <interface name="io.github.itulinov.AnyKeys">
    <method name="OpenFirefox">
      <arg type="s" name="revision" direction="in"/>
      <arg type="s" name="error" direction="out"/>
    </method>
  </interface>
</node>`;

// The package loader can import multiple releases into the same Shell process.
const Indicator = GObject.registerClass({
    GTypeName: `AnyKeysIndicator${GLib.uuid_string_random().replaceAll('-', '')}`,
}, class extends PanelMenu.Button {
    _init(openEditor) {
        super._init(0.5, 'AnyKeys');
        const click = new Clutter.ClickGesture({required_button: Clutter.BUTTON_PRIMARY});
        click.connect('recognize', () => this._handlePrimaryClick(openEditor));
        this.add_action(click);
        this.connect('destroy', () => this._cancelClick());
    }

    _handlePrimaryClick(openEditor) {
        const settings = Clutter.Settings.get_default();
        const [x, y] = global.get_pointer();
        const doubleClick = this._clickSource &&
            Math.abs(x - this._clickX) <= settings.double_click_distance &&
            Math.abs(y - this._clickY) <= settings.double_click_distance;
        this._cancelClick();
        if (doubleClick) {
            this.menu.close();
            openEditor();
            return;
        }

        this._clickX = x;
        this._clickY = y;
        this._clickSource = GLib.timeout_add(GLib.PRIORITY_DEFAULT, settings.double_click_time, () => {
            this._clickSource = 0;
            this.menu.toggle();
            return GLib.SOURCE_REMOVE;
        });
    }

    _cancelClick() {
        if (this._clickSource) {
            GLib.source_remove(this._clickSource);
            this._clickSource = 0;
        }
    }

    vfunc_event(event) {
        if (event.type() === Clutter.EventType.BUTTON_PRESS &&
            event.get_button() === Clutter.BUTTON_SECONDARY) {
            this._cancelClick();
            this.menu.toggle();
            return Clutter.EVENT_STOP;
        }
        return Clutter.EVENT_PROPAGATE;
    }
});

export default class AnyKeys extends Extension {
    enable() {
        this._action = Meta.KeyBindingAction.NONE;
        this._signals = [];
        try {
            const runtime = runtimeDirectory();
            this._stopped = runtime.get_child('stopped');
            this._runtimeMonitor = runtime.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, null);
            this._runtimeMonitor.connect('changed', (_monitor, file, other) => {
                if (![file, other].some(candidate => candidate?.equal(this._stopped)))
                    return;
                try {
                    this._syncRunning();
                } catch (error) {
                    Main.notify('AnyKeys', error.message);
                }
            });
            this._syncRunning();
        } catch (error) {
            this.disable();
            throw error;
        }
    }

    _syncRunning() {
        if (this._stopped.query_exists(null))
            this._stop();
        else if (!this._indicator)
            this._start();
    }

    _start() {
        try {
            this._indicator = new Indicator(() => this._openEditor());
            this._defaultIcon = new Gio.FileIcon({file: this.dir.get_child('default.png')});
            this._activeIcon = new Gio.FileIcon({file: this.dir.get_child('active.png')});
            this._icon = new St.Icon({
                gicon: this._defaultIcon,
                style_class: 'system-status-icon',
            });
            this._indicator.add_child(this._icon);

            this._indicator.menu.addAction('Открыть Kitty для ChatGPT', () => this._openKitty());
            this._indicator.menu.addAction('Настройки', () => this._openEditor());
            this._indicator.menu.addAction('Выход', event => this._queueQuit(event.get_time()));
            Main.panel.addToStatusArea(this.uuid, this._indicator);
            this._chatgpt = new ChatGPT(runtimeDirectory());
            this._chatgptControl = Gio.DBusExportedObject.wrapJSObject(CHATGPT_INTERFACE, {
                OpenFirefox: revision => this._openFirefox(revision),
            });
            this._chatgptControl.export(Gio.DBus.session, '/io/github/itulinov/AnyKeys');
            this._paste = new Paste(this.dir);
            const progress = message => this._chatgpt.attempt(message);
            this._capture = new Capture(active => this._setActive(active), (origin, rule) => {
                if (rule.action === 'chatgpt') {
                    if (this._chatgpt.ready) {
                        progress('Цепочка распознана. Копируется выделение.');
                        this._paste.copy(origin, progress, (text, reason) => {
                            this._setActive(false);
                            if (text !== null && this._chatgpt.ready)
                                this._chatgpt.send(text);
                            else
                                progress(reason ?? 'Скрипт Firefox не готов принять запрос.');
                        });
                    } else {
                        progress('Цепочка распознана. Скрипт Firefox не готов принять запрос.');
                        this._setActive(false);
                    }
                    return;
                }
                this._paste.send(origin, rule.text, this._config.paste_overrides,
                    () => this._setActive(false));
            });
            this._signals.push(global.display.connect('accelerator-activated', (_d, action) => {
                if (action === this._action) {
                    this._paste.cancel();
                    const terminal = isTerminal(global.display.focus_window);
                    const trace = terminal && this._config.rules.some(rule => rule.enabled && rule.action === 'chatgpt');
                    this._capture.start(this._tree, this._config, trace ? progress : null);
                }
            }));
            this._signals.push(global.display.connect('accelerator-deactivated', (_d, action) => {
                if (action === this._action)
                    this._capture.leaderReleased();
            }));
            this._settings = new Settings(this.dir, (config, tree) => this._apply(config, tree),
                () => { this._paste.cancel(); this._capture.cancel(); });
            this._settings.start();
        } catch (error) {
            this._stop();
            throw error;
        }
    }

    _queueQuit(timestamp) {
        if (this._quitSource)
            return;
        // Let GNOME finish activating the menu item before destroying its menu.
        this._quitSource = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            this._quitSource = 0;
            try {
                this._stopped.replace_contents(new TextEncoder().encode('stopped\n'), null, false,
                    Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION, null);
                this._stop();
                const app = Shell.AppSystem.get_default().lookup_app('anykeys.desktop');
                const windows = app?.get_windows() ?? [];
                if (!windows.length)
                    this._editorProcess?.force_exit();
                for (const window of windows)
                    window.delete(timestamp);
            } catch (error) {
                Main.notify('AnyKeys', error.message);
            }
            return GLib.SOURCE_REMOVE;
        });
    }

    _apply(config, tree) {
        const name = config.enabled ? accelerator(config.leader) : null;
        if (name !== this._name) {
            let action = Meta.KeyBindingAction.NONE;
            if (name) {
                action = global.display.grab_accelerator(name,
                    Meta.KeyBindingFlags.IGNORE_AUTOREPEAT | Meta.KeyBindingFlags.TRIGGER_RELEASE);
                if (action === Meta.KeyBindingAction.NONE)
                    throw Error('Лидер уже занят');
                Main.wm.allowKeybinding(Meta.external_binding_name_for_action(action), Shell.ActionMode.NORMAL);
            }
            this._ungrab();
            this._action = action;
            this._name = name;
        }
        this._config = config;
        this._tree = tree;
    }

    _setActive(active) {
        this._icon.gicon = active ? this._activeIcon : this._defaultIcon;
    }

    _openEditor() {
        const app = Shell.AppSystem.get_default().lookup_app('anykeys.desktop');
        if (!app) {
            Main.notify('AnyKeys', 'Ярлык приложения AnyKeys не найден');
            return;
        }
        if (app.get_windows().length > 0) {
            app.activate();
            return;
        }
        if (this._editorProcess)
            return;

        try {
            const process = Gio.Subprocess.new([app.get_app_info().get_executable(), '--settings'],
                Gio.SubprocessFlags.NONE);
            this._editorProcess = process;
            process.wait_check_async(null, (child, result) => {
                this._editorProcess = null;
                try {
                    child.wait_check_finish(result);
                } catch (error) {
                    if (this._indicator)
                        Main.notify('AnyKeys', 'Не удалось открыть настройки: ' + error.message);
                }
            });
        } catch (error) {
            Main.notify('AnyKeys', 'Не удалось открыть настройки: ' + error.message);
        }
    }

    _openKitty() {
        const runtime = runtimeDirectory().get_path();
        const candidates = [GLib.find_program_in_path('kitty'),
            GLib.build_filenamev([GLib.get_home_dir(), '.local', 'bin', 'kitty']),
            '/usr/bin/kitty'].filter(Boolean);
        const kitty = candidates.find(path => GLib.file_test(path, GLib.FileTest.IS_EXECUTABLE));
        if (!kitty) {
            Main.notify('AnyKeys', 'Не найден исполняемый файл Kitty.');
            return;
        }
        try {
            Gio.Subprocess.new([kitty, '--single-instance=no', '-o', 'allow_remote_control=socket-only',
                '--listen-on', `unix:${runtime}/kitty-{kitty_pid}.sock`, '--title', 'Kitty — AnyKeys'],
            Gio.SubprocessFlags.NONE);
        } catch {
            Main.notify('AnyKeys', 'Не удалось открыть Kitty для ChatGPT.');
        }
    }

    _openFirefox(revision) {
        if (revision !== this._config?.revision)
            return 'Дождитесь применения сохранённых настроек.';
        try {
            const script = this._config.chatgpt_script ?? new TextDecoder().decode(
                this.dir.get_child('chatgpt.py').load_contents(null)[1]);
            this._chatgpt.open(script);
            return '';
        } catch {
            return 'Не удалось прочитать или запустить скрипт Python.';
        }
    }

    _ungrab() {
        if (this._action !== Meta.KeyBindingAction.NONE) {
            Main.wm.allowKeybinding(Meta.external_binding_name_for_action(this._action), Shell.ActionMode.NONE);
            global.display.ungrab_accelerator(this._action);
        }
        this._action = Meta.KeyBindingAction.NONE;
        this._name = null;
    }

    disable() {
        this._runtimeMonitor?.cancel();
        this._runtimeMonitor = this._stopped = null;
        this._stop();
    }

    _stop() {
        if (this._quitSource) {
            GLib.source_remove(this._quitSource);
            this._quitSource = 0;
        }
        for (const id of this._signals)
            global.display.disconnect(id);
        this._signals = [];
        this._ungrab();
        this._capture?.destroy();
        this._paste?.cancel();
        this._chatgptControl?.unexport();
        this._chatgpt?.destroy();
        this._chatgptControl = this._chatgpt = null;
        this._capture = this._paste = this._config = this._tree = null;
        this._indicator?.destroy();
        this._indicator = this._icon = this._defaultIcon = this._activeIcon = null;
        this._settings?.destroy();
        this._settings = null;
    }
}
