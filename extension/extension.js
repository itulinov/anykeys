import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import Clutter from 'gi://Clutter';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';

export default class AnyKeys extends Extension {
    enable() {
        this._action = Meta.KeyBindingAction.NONE;
        this._signals = [];
        this._presses = 0;
        this._releases = 0;
        this._indicator = new PanelMenu.Button(0, 'AnyKeys', true);
        this._label = new St.Label({y_align: Clutter.ActorAlign.CENTER});
        this._indicator.add_child(this._label);

        try {
            Main.panel.addToStatusArea(this.uuid, this._indicator);
            this._action = global.display.grab_accelerator('F8',
                Meta.KeyBindingFlags.IGNORE_AUTOREPEAT | Meta.KeyBindingFlags.TRIGGER_RELEASE);
            if (this._action === Meta.KeyBindingAction.NONE) {
                this._label.text = 'AnyKeys · F8 недоступна';
                return;
            }

            this._binding = Meta.external_binding_name_for_action(this._action);
            Main.wm.allowKeybinding(this._binding, Shell.ActionMode.NORMAL);
            for (const [signal, pressed] of [
                ['accelerator-activated', true],
                ['accelerator-deactivated', false],
            ]) {
                this._signals.push(global.display.connect(signal, (_display, action) => {
                    if (action !== this._action)
                        return;
                    if (pressed)
                        this._presses++;
                    else
                        this._releases++;
                    this._showCounts();
                }));
            }
            this._showCounts();
        } catch (error) {
            this.disable();
            throw error;
        }
    }

    _showCounts() {
        this._label.text = `F8 ↓${this._presses} ↑${this._releases}`;
    }

    disable() {
        for (const id of this._signals)
            global.display.disconnect(id);
        this._signals = [];
        if (this._binding)
            Main.wm.allowKeybinding(this._binding, Shell.ActionMode.NONE);
        this._binding = null;
        if (this._action !== Meta.KeyBindingAction.NONE)
            global.display.ungrab_accelerator(this._action);
        this._action = Meta.KeyBindingAction.NONE;
        this._indicator?.destroy();
        this._indicator = null;
        this._label = null;
    }
}
