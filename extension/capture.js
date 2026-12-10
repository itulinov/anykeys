import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {physicalKeys} from './sequences.js';

const MODIFIERS = Clutter.ModifierType.CONTROL_MASK | Clutter.ModifierType.SHIFT_MASK |
    Clutter.ModifierType.MOD1_MASK | Clutter.ModifierType.SUPER_MASK |
    Clutter.ModifierType.MOD4_MASK;

export class Capture {
    constructor(setActive, onMatch) {
        this._setActive = setActive;
        this._onMatch = onMatch;
        this._actor = new St.Widget({reactive: true, can_focus: true});
        Main.uiGroup.add_child(this._actor);
        this._actor.connect('event', (_actor, event) => this._event(event));
        this._held = new Set();
    }

    start(tree, config, progress) {
        if (this._grab)
            return;
        const origin = global.display.focus_window;
        if (!origin)
            return;
        this._node = tree;
        this._leader = config.leader.split('+').pop();
        this._timeout = config.timeout_ms;
        this._progress = progress;
        this._grab = Main.pushModal(this._actor);
        if (this._grab.get_seat_state() !== Clutter.GrabState.ALL) {
            this._progress?.('Не удалось захватить клавиатуру.');
            this._finish();
            return;
        }
        if (origin) {
            this._origin = origin;
            this._closedSignal = origin.connect('unmanaged', () => this._cancel('Исходное окно закрыто.'));
            this._focusSignal = global.display.connect('notify::focus-window', () => {
                const current = global.display.focus_window;
                if (current && current !== origin)
                    this._cancel('Цепочка отменена из-за смены фокуса.');
            });
        }
        this._leaderHeld = true;
        this._state = 'leader';
        this._rule = null;
        this._hardTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 10000, () => {
            this._hardTimer = 0;
            if (this._state !== 'cancel')
                this._progress?.('Истекло время захвата клавиатуры.');
            this._finish();
            return GLib.SOURCE_REMOVE;
        });
        this._progress?.(`Распознана клавиша ${config.leader} в терминале.`);
        this._setActive(true);
    }

    leaderReleased() {
        if (!this._leaderHeld)
            return;
        this._leaderHeld = false;
        if (this._state === 'cancel') {
            this._cancel();
            return;
        }
        this._state = 'sequence';
        this._waitForStep();
    }

    _waitForStep() {
        this._clearStepTimer();
        this._stepTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, this._timeout, () => {
            this._stepTimer = 0;
            this._cancel('Истекло время ожидания следующей клавиши.');
            return GLib.SOURCE_REMOVE;
        });
    }

    _clearStepTimer() {
        if (this._stepTimer)
            GLib.source_remove(this._stepTimer);
        this._stepTimer = 0;
    }

    _cancel(reason) {
        this._clearStepTimer();
        if (reason && this._state !== 'cancel')
            this._progress?.(reason);
        this._state = 'cancel';
        this._setActive(false);
        if (!this._leaderHeld && this._held.size === 0)
            this._finish();
    }

    _event(event) {
        if (!this._grab)
            return Clutter.EVENT_PROPAGATE;
        const type = event.type();
        if (type === Clutter.EventType.BUTTON_PRESS) {
            this._cancel('Цепочка отменена нажатием мыши.');
            return Clutter.EVENT_STOP;
        }
        if (type !== Clutter.EventType.KEY_PRESS && type !== Clutter.EventType.KEY_RELEASE)
            return Clutter.EVENT_PROPAGATE;

        const pressed = type === Clutter.EventType.KEY_PRESS;
        if (event.get_key_symbol() === Clutter['KEY_' + this._leader] && this._leaderHeld) {
            if (!pressed)
                this.leaderReleased();
            return Clutter.EVENT_STOP;
        }
        const code = event.get_key_code();
        if (!pressed) {
            this._held.delete(code);
            if (this._held.size === 0 && this._state === 'matched') {
                this._complete();
            } else if (this._held.size === 0 && this._state === 'cancel') {
                this._cancel();
            }
            return Clutter.EVENT_STOP;
        }

        if (this._held.has(code))
            return Clutter.EVENT_STOP;
        this._held.add(code);
        const key = physicalKeys.get(code);
        const next = this._node.next.get(key);
        if (this._state !== 'sequence' || !next) {
            this._cancel('Цепочка отменена: клавиша не соответствует правилу.');
            return Clutter.EVENT_STOP;
        }

        this._node = next;
        if (next.rule) {
            this._rule = next.rule;
            this._clearStepTimer();
            this._state = 'matched';
        } else {
            this._progress?.(`Распознана клавиша ${key.slice(4)}. Ожидается продолжение.`);
            this._waitForStep();
        }
        return Clutter.EVENT_STOP;
    }

    _complete() {
        if (global.get_pointer()[2] & MODIFIERS) {
            if (!this._modifierTimer) {
                this._modifierTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 16, () => {
                    if (this._state === 'matched' && (global.get_pointer()[2] & MODIFIERS))
                        return GLib.SOURCE_CONTINUE;
                    this._modifierTimer = 0;
                    if (this._state === 'matched' && this._held.size === 0)
                        this._complete();
                    return GLib.SOURCE_REMOVE;
                });
            }
            return;
        }
        const origin = this._origin;
        const rule = this._rule;
        if (rule.action !== 'chatgpt')
            this._progress?.('Распознано правило вставки текста.');
        this._finish(true);
        this._onMatch(origin, rule);
    }

    cancel() {
        if (this._grab)
            this._cancel('Цепочка отменена при обновлении настроек.');
    }

    _finish(keepActive = false) {
        if (this._modifierTimer)
            GLib.source_remove(this._modifierTimer);
        this._modifierTimer = 0;
        this._node = null;
        this._rule = null;
        this._progress = null;
        this._state = 'idle';
        this._clearStepTimer();
        if (this._hardTimer)
            GLib.source_remove(this._hardTimer);
        this._hardTimer = 0;
        this._leaderHeld = false;
        this._held.clear();
        if (this._origin) {
            this._origin.disconnect(this._closedSignal);
            global.display.disconnect(this._focusSignal);
            this._origin = null;
        }
        if (this._grab) {
            const grab = this._grab;
            this._grab = null;
            Main.popModal(grab);
        }
        if (!keepActive)
            this._setActive(false);
    }

    destroy() {
        this._finish();
        this._actor.destroy();
    }
}
