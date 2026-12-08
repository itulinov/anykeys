import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import {Capture} from './capture.js';
import {Settings} from './config.js';
import {Paste} from './paste.js';
import {accelerator} from './sequences.js';

export default class AnyKeys extends Extension {
    enable() {
        this._action = Meta.KeyBindingAction.NONE;
        this._signals = [];
        this._statusTimer = 0;
        this._indicator = new PanelMenu.Button(0, 'AnyKeys', true);
        try {
            this._icon = new St.Icon({
                gicon: new Gio.FileIcon({file: this.dir.get_child('any.png')}),
                style_class: 'system-status-icon',
            });
            this._label = new St.Label({visible: false, y_align: Clutter.ActorAlign.CENTER});
            const content = new St.BoxLayout();
            content.add_child(this._icon);
            content.add_child(this._label);
            this._indicator.add_child(content);

            const doubleClick = new Clutter.ClickGesture({
                required_button: Clutter.BUTTON_PRIMARY,
                n_clicks_required: 2,
            });
            doubleClick.connect('recognize', () => this._openEditor());
            this._indicator.add_action(doubleClick);
            Main.panel.addToStatusArea(this.uuid, this._indicator);
            this._paste = new Paste();
            this._capture = new Capture((message, transient) => this._show(message, transient), (origin, rule) => {
                this._paste.send(origin, rule.text, this._config.paste_overrides,
                    () => this._show(''));
            });
            this._signals.push(global.display.connect('accelerator-activated', (_d, action) => {
                if (action === this._action) {
                    this._paste.cancel();
                    this._capture.start(this._tree, this._config);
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
            this.disable();
            throw error;
        }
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
        this._show('');
    }

    _show(message, transient = false) {
        if (this._statusTimer) {
            GLib.source_remove(this._statusTimer);
            this._statusTimer = 0;
        }
        this._label.text = message;
        this._label.visible = message !== '';
        this._icon.visible = message === '';
        if (transient) {
            this._statusTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 1000, () => {
                this._statusTimer = 0;
                this._show('');
                return GLib.SOURCE_REMOVE;
            });
        }
    }

    _openEditor() {
        const app = Shell.AppSystem.get_default().lookup_app('anykeys.desktop');
        if (app)
            app.activate();
        else
            Main.notify('AnyKeys', 'Ярлык приложения AnyKeys не найден');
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
        for (const id of this._signals)
            global.display.disconnect(id);
        this._signals = [];
        this._ungrab();
        this._capture?.destroy();
        this._paste?.cancel();
        this._capture = this._paste = this._config = this._tree = null;
        this._indicator?.destroy();
        this._indicator = this._icon = this._label = null;
        this._settings?.destroy();
        this._settings = null;
    }
}
