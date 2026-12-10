import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const terminalIds = new Set([
    'kitty', 'net.kovidgoyal.kitty', 'org.gnome.ptyxis', 'ptyxis',
    'org.gnome.terminal', 'gnome-terminal', 'gnome-terminal-server',
    'org.kde.konsole', 'konsole',
]);

function focused(window) {
    return window && global.display.focus_window === window &&
        !Main.sessionMode.isLocked && Main.actionMode === Shell.ActionMode.NORMAL;
}

function application(window) {
    const app = Shell.WindowTracker.get_default().get_window_app(window);
    const desktopId = app?.get_id();
    const ids = [window.get_gtk_application_id(), window.get_wm_class(), desktopId?.replace(/\.desktop$/, '')];
    const terminal = ids.some(candidate => terminalIds.has(candidate?.toLowerCase())) ||
        app?.get_app_info()?.get_categories()?.split(';').includes('TerminalEmulator');
    return {ids, terminal};
}

export function isTerminal(window) {
    return !!window && !!application(window).terminal;
}

export function isKitty(window) {
    return !!window && application(window).ids.some(candidate =>
        ['kitty', 'net.kovidgoyal.kitty'].includes(candidate?.toLowerCase()));
}

const TERMINAL_COPY_DELAY = 150;
const COPY_FOCUS_CHANGED = 'Копирование отменено: исходное окно потеряло фокус.';
const NO_CLIPBOARD_TEXT = 'После копирования в буфере нет нового текста.';

export class Paste {
    constructor(dir) {
        this._dir = dir;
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
                if (!focused(window))
                    return GLib.SOURCE_REMOVE;
                const {ids, terminal} = application(window);
                const id = ids.find(candidate => candidate && Object.hasOwn(overrides, candidate));
                const shift = id !== undefined ? overrides[id] === 'Ctrl+Shift+V' : terminal;
                St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, text);
                if (focused(window))
                    this._chord(47, shift);
            } finally {
                done();
            }
            return GLib.SOURCE_REMOVE;
        });
    }

    copy(window, progress, done) {
        this.cancel();
        if (isKitty(window)) {
            this._copyKitty(window, progress, done);
            return;
        }
        const terminal = isTerminal(window);
        const copy = {selection: global.display.get_selection(), done, started: false, update: 0};
        this._copy = copy;
        copy.focusSignal = global.display.connect('notify::focus-window', () => {
            const current = global.display.focus_window;
            if (current !== window && (current || copy.started))
                this._finishCopy(null, COPY_FOCUS_CHANGED);
        });
        this._timer = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            this._timer = 0;
            const current = global.display.focus_window;
            if (terminal && !focused(window) && (!current || current === window) && !Main.sessionMode.isLocked) {
                progress('Ожидается возврат фокуса в терминал.');
                this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, TERMINAL_COPY_DELAY, () => {
                    this._timer = 0;
                    this._beginCopy(copy, window, terminal, progress);
                    return GLib.SOURCE_REMOVE;
                });
            } else {
                this._beginCopy(copy, window, terminal, progress);
            }
            return GLib.SOURCE_REMOVE;
        });
    }

    _copyKitty(window, progress, done) {
        const pid = window.get_pid();
        const helper = this._dir.get_child('kitty-selection.py').get_path();
        const python = GLib.find_program_in_path('python3') ?? '/usr/bin/python3';
        const socket = GLib.build_filenamev([GLib.get_user_runtime_dir(), 'anykeys', `kitty-${pid}.sock`]);
        if (!GLib.file_test(socket, GLib.FileTest.EXISTS)) {
            progress('Откройте Kitty для ChatGPT через меню AnyKeys.');
            done(null, 'Окно Kitty не подключено к AnyKeys.');
            return;
        }
        let process;
        try {
            process = Gio.Subprocess.new([python, helper, String(pid)],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE);
        } catch (error) {
            done(null, `Не удалось запустить чтение Kitty: ${error.message}`);
            return;
        }
        const io = new Gio.Cancellable();
        const copy = {done, process, io, window};
        this._copy = copy;
        copy.focusSignal = global.display.connect('notify::focus-window', () => {
            if (global.display.focus_window !== window)
                this._finishKitty(copy, null, COPY_FOCUS_CHANGED);
        });
        progress('Читается выделение из Kitty.');
        process.communicate_utf8_async(null, io, (child, result) => {
            if (this._copy !== copy)
                return;
            try {
                const [, stdout, stderr] = child.communicate_utf8_finish(result);
                if (!focused(window))
                    this._finishKitty(copy, null, COPY_FOCUS_CHANGED);
                else if (!child.get_successful())
                    this._finishKitty(copy, null,
                        `Не удалось прочитать выделение из Kitty (ошибка ${child.get_exit_status()}).`);
                else if (!stdout?.trim())
                    this._finishKitty(copy, null, 'В Kitty нет выделенного текста.');
                else
                    this._finishKitty(copy, stdout, null);
            } catch (error) {
                this._finishKitty(copy, null, `Не удалось прочитать выделение из Kitty: ${error.message}`);
            }
        });
    }

    _finishKitty(copy, text, reason) {
        if (this._copy !== copy)
            return;
        this._copy = null;
        if (copy.focusSignal)
            global.display.disconnect(copy.focusSignal);
        copy.io.cancel();
        if (copy.process.get_if_exited() === false)
            copy.process.force_exit();
        copy.done(text, reason);
    }

    _beginCopy(copy, window, terminal, progress) {
        if (!focused(window)) {
            this._finishCopy(null, COPY_FOCUS_CHANGED);
            return;
        }
        copy.started = true;
        copy.selectionSignal = copy.selection.connect('owner-changed', (_selection, type, owner) => {
            if (type !== Meta.SelectionType.SELECTION_CLIPBOARD)
                return;
            // Even the same text can be copied by a fresh owner.
            const update = ++copy.update;
            if (!owner)
                return;
            copy.hasOwner = true;
            St.Clipboard.get_default().get_text(St.ClipboardType.CLIPBOARD, (_clipboard, text) => {
                if (this._copy !== copy || copy.update !== update)
                    return;
                if (!focused(window))
                    this._finishCopy(null, COPY_FOCUS_CHANGED);
                else if (text?.trim())
                    this._finishCopy(text);
                else
                    this._finishCopy(null, NO_CLIPBOARD_TEXT);
            });
        });
        copy.timeout = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 1200, () => {
            copy.timeout = 0;
            this._finishCopy(null, focused(window) ? NO_CLIPBOARD_TEXT : COPY_FOCUS_CHANGED);
            return GLib.SOURCE_REMOVE;
        });
        if (terminal) {
            copy.retry = GLib.timeout_add(GLib.PRIORITY_DEFAULT, TERMINAL_COPY_DELAY, () => {
                copy.retry = 0;
                if (!focused(window))
                    this._finishCopy(null, COPY_FOCUS_CHANGED);
                else if (!copy.hasOwner) {
                    progress('Буфер не обновился. Повторяется Ctrl+Shift+C.');
                    this._chord(46, true);
                }
                return GLib.SOURCE_REMOVE;
            });
        }
        progress(terminal ? 'Отправлено Ctrl+Shift+C в терминал.' : 'Отправлено Ctrl+C.');
        this._chord(46, terminal);
    }

    _chord(key, shift) {
        // Linux evdev codes expected by ClutterVirtualInputDevice.
        const codes = shift ? [29, 42, key] : [29, key];
        for (const code of codes)
            this._keyboard.notify_key(GLib.get_monotonic_time(), code, Clutter.KeyState.PRESSED);
        for (const code of codes.reverse())
            this._keyboard.notify_key(GLib.get_monotonic_time(), code, Clutter.KeyState.RELEASED);
    }

    _finishCopy(text, reason) {
        const copy = this._copy;
        if (!copy)
            return;
        if (copy.process) {
            this._finishKitty(copy, null, 'Копирование отменено.');
            return;
        }
        this._copy = null;
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = 0;
        }
        if (copy.timeout)
            GLib.source_remove(copy.timeout);
        if (copy.retry)
            GLib.source_remove(copy.retry);
        if (copy.selectionSignal)
            copy.selection.disconnect(copy.selectionSignal);
        if (copy.focusSignal)
            global.display.disconnect(copy.focusSignal);
        copy.done(text, reason);
    }

    cancel() {
        if (this._timer)
            GLib.source_remove(this._timer);
        this._timer = 0;
        const done = this._done;
        this._done = null;
        done?.();
        this._finishCopy(null, 'Копирование отменено.');
    }
}
