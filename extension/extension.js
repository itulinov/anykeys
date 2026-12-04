import Clutter from 'gi://Clutter';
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
        this._matches = 0;
        this._signals = [];
        this._indicator = new PanelMenu.Button(0, 'AnyKeys', true);
        this._label = new St.Label({text: 'AnyKeys', y_align: Clutter.ActorAlign.CENTER});
        this._indicator.add_child(this._label);
        try {
            Main.panel.addToStatusArea(this.uuid, this._indicator);
            this._paste = new Paste();
            this._capture = new Capture(msg => this._show(msg), (origin, rule) => {
                this._paste.send(origin, rule.text, this._config.paste_overrides, () => {
                    this._matches++;
                    this._show('');
                });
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

    _show(message) {
        const leader = this._config?.enabled ? this._config.leader : 'Выкл';
        this._label.text = message || `AnyKeys · ${leader} · ✓${this._matches}`;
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
        this._indicator = this._label = null;
        this._settings?.destroy();
        this._settings = null;
    }
}
