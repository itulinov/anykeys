import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

const BOOTSTRAP = `
import json
import sys

try:
    source = json.loads(sys.stdin.readline())["script"]
    exec(compile(source, "Скрипт AnyKeys", "exec"), {"__name__": "__main__"})
except Exception as error:
    if isinstance(error, SyntaxError):
        message = f"Ошибка в скрипте Python, строка {error.lineno}."
    elif isinstance(error, ModuleNotFoundError) and error.name == "playwright":
        message = "Установите Playwright в окружение AnyKeys."
    else:
        message = f"Скрипт Python завершился с ошибкой ({type(error).__name__}). Проверьте установку Firefox."
    print(json.dumps({"state": "failed", "message": message}), flush=True)
    sys.exit(1)
`;

export class ChatGPT {
    constructor(dir) {
        this._status = dir.get_child('chatgpt-status');
        this._attempt = dir.get_child('chatgpt-attempt');
        this._setStatus('Firefox не открыт.');
    }

    _setStatus(message) {
        this._writeStatus(this._status, message);
    }

    attempt(message) {
        const time = GLib.DateTime.new_now_local().format('%T');
        this._writeStatus(this._attempt, `${time}  ${message}`);
    }

    _writeStatus(file, message) {
        file.replace_contents(new TextEncoder().encode(message), null, false,
            Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION, null);
    }

    open(script) {
        if (this._run?.state === 'sending') {
            this._setStatus('Дождитесь завершения отправки.');
            return;
        }
        this._nextScript = script;
        if (this._run)
            this._close(this._run);
        else
            this._start();
    }

    _start() {
        const script = this._nextScript;
        this._nextScript = null;
        const data = GLib.build_filenamev([GLib.get_user_data_dir(), 'anykeys']);
        const python = GLib.build_filenamev([data, 'playwright-venv', 'bin', 'python']);
        const profile = GLib.build_filenamev([data, 'firefox-profile']);
        if (!GLib.file_test(python, GLib.FileTest.IS_EXECUTABLE)) {
            this._setStatus('Подготовьте окружение Python и установите Firefox для Playwright.');
            return;
        }

        try {
            if (GLib.mkdir_with_parents(profile, 0o700) !== 0)
                throw Error('Не удалось создать профиль Firefox');
            const process = Gio.Subprocess.new([python, '-u', '-c', BOOTSTRAP, profile],
                Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDOUT_PIPE |
                Gio.SubprocessFlags.STDERR_SILENCE);
            const run = {
                process,
                input: process.get_stdin_pipe(),
                output: new Gio.DataInputStream({base_stream: process.get_stdout_pipe()}),
                io: new Gio.Cancellable(),
                state: 'starting',
            };
            this._run = run;
            this._setStatus('Открывается Firefox…');
            this._read(run);
            this._write(run, {script});
            this._watch(run, 60000, 'Скрипт не подтвердил запуск Firefox.');
        } catch {
            this._setStatus('Не удалось запустить Python или открыть профиль Firefox.');
        }
    }

    _watch(run, timeout, message) {
        this._clearTimer(run);
        run.timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, timeout, () => {
            run.timer = 0;
            this._fail(run, message);
            return GLib.SOURCE_REMOVE;
        });
    }

    _clearTimer(run) {
        if (run.timer)
            GLib.source_remove(run.timer);
        run.timer = 0;
    }

    _read(run) {
        run.output.read_line_async(GLib.PRIORITY_DEFAULT, run.io, (stream, result) => {
            if (run.closing)
                return;
            try {
                const [line] = stream.read_line_finish_utf8(result);
                if (line === null) {
                    if (run.state === 'failed')
                        this._close(run);
                    else
                        this._fail(run, run.state === 'starting'
                            ? 'Скрипт Python завершился при запуске.'
                            : 'Firefox или скрипт Python закрыт.');
                    return;
                }
                const {state, message} = JSON.parse(line);
                if (typeof message !== 'string')
                    throw Error('Missing status');
                if (state === 'ready' && run.state === 'starting' ||
                    ['sent', 'error'].includes(state) && run.state === 'sending') {
                    this._clearTimer(run);
                    run.state = 'ready';
                } else if (state === 'failed') {
                    run.state = 'failed';
                    this._watch(run, 5000, message);
                } else {
                    throw Error('Unexpected status');
                }
                this._setStatus(message);
                this._read(run);
            } catch {
                this._fail(run, 'Скрипт Python вернул некорректный статус.');
            }
        });
    }

    _write(run, value) {
        const bytes = new TextEncoder().encode(JSON.stringify(value) + '\n');
        run.input.write_all_async(bytes, GLib.PRIORITY_DEFAULT, run.io, (stream, result) => {
            try {
                stream.write_all_finish(result);
            } catch {
                if (!run.closing && run.state !== 'failed')
                    this._fail(run, 'Не удалось передать данные скрипту Python.');
            }
        });
    }

    get ready() {
        return this._run?.state === 'ready' && !this._run.closing;
    }

    send(text) {
        if (!this.ready)
            return;
        const run = this._run;
        run.state = 'sending';
        this.attempt('Текст передаётся скрипту Firefox.');
        this._setStatus('Отправляется запрос…');
        this._write(run, {text});
        this._watch(run, 70000, 'Истекло время отправки. Проверьте чат в Firefox.');
    }

    _fail(run, message) {
        this._setStatus(message);
        this._close(run);
    }

    _close(run) {
        if (run.closing)
            return;
        run.closing = true;
        this._clearTimer(run);
        run.io.cancel();
        if (!run.input.has_pending())
            run.input.close_async(GLib.PRIORITY_DEFAULT, null, null);
        run.timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 5000, () => {
            run.timer = 0;
            run.process.force_exit();
            return GLib.SOURCE_REMOVE;
        });
        run.process.wait_async(null, (process, result) => {
            process.wait_finish(result);
            this._clearTimer(run);
            this._run = null;
            if (this._nextScript !== null && this._nextScript !== undefined)
                this._start();
        });
    }

    destroy() {
        this._nextScript = null;
        if (this._run)
            this._close(this._run);
        this._setStatus('Firefox не открыт.');
    }
}
