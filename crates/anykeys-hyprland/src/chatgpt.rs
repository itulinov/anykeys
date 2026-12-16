use anykeys_core::{Config, RuleAction, CHATGPT_SCRIPT};
use anykeys_hyprland::paste::Window;
use serde_json::{json, Value};
use std::{
    env, fs,
    io::{self, BufRead, BufReader, Write},
    os::unix::fs::DirBuilderExt,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Receiver, SyncSender},
        Arc, Mutex,
    },
    thread,
    time::Duration,
};

fn directory(key: &str, fallback: &str) -> io::Result<PathBuf> {
    env::var_os(key)
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .or_else(|| env::var_os("HOME").map(|home| PathBuf::from(home).join(fallback)))
        .map(|p| p.join("anykeys"))
        .ok_or_else(|| io::ErrorKind::NotFound.into())
}

fn script(config: Config, id: &str) -> Option<String> {
    (config.enabled
        && config
            .rules
            .iter()
            .any(|r| r.enabled && r.id == id && r.action == RuleAction::Chatgpt))
    .then(|| {
        config
            .chatgpt_script
            .unwrap_or_else(|| CHATGPT_SCRIPT.into())
    })
}

fn report(dir: &Path, file: &str, message: &str) {
    let save = || -> io::Result<()> {
        let mut tmp = tempfile::NamedTempFile::new_in(dir)?;
        writeln!(tmp, "{message}")?;
        tmp.persist(dir.join(file))?;
        Ok(())
    };
    if let Err(e) = save() {
        eprintln!("AnyKeys: {e}");
    }
}

const NOT_READY: &str = "Скрипт Firefox не готов. Откройте Firefox в редакторе AnyKeys.";

enum Request {
    Open(String),
    Submit {
        source: String,
        text: String,
        token: Arc<AtomicBool>,
    },
}

fn process(
    session: &mut Option<Session>,
    dir: &Path,
    pid: u32,
    request: Request,
) -> io::Result<String> {
    match request {
        Request::Open(revision) => {
            let path = directory("XDG_CONFIG_HOME", ".config")?.join("config.json");
            let cfg = anykeys_core::parse(&fs::read(path)?).map_err(io::Error::other)?;
            if cfg.revision != revision {
                return Err(io::Error::other(
                    "Сохраните настройки перед запуском Firefox.",
                ));
            }
            if !anykeys_hyprland::is_applied(pid, &cfg)? {
                return Err(io::Error::other("Плагин ещё не применил настройки. Проверьте сочетание лидера и нажмите клавишу."));
            }
            report(dir, "chatgpt-status", "Запуск Firefox…");
            *session = Some(open_firefox(
                session,
                cfg.chatgpt_script.unwrap_or_else(|| CHATGPT_SCRIPT.into()),
            )?);
            Ok("Firefox открыт. При необходимости войдите в ChatGPT.".into())
        }
        Request::Submit {
            source,
            text,
            token,
        } => {
            if !session
                .as_ref()
                .is_some_and(|run| Arc::ptr_eq(&run.token, &token))
            {
                return Err(io::Error::other(NOT_READY));
            }
            report(dir, "chatgpt-status", "Отправка в ChatGPT…");
            send(session, source, &text)
        }
    }
}

#[derive(Clone)]
pub struct Actions {
    worker: SyncSender<Request>,
    ready: Arc<Mutex<Option<Arc<AtomicBool>>>>,
    capturing: Arc<AtomicBool>,
    dir: PathBuf,
}

impl Actions {
    pub fn start(pid: u32) -> io::Result<Self> {
        let dir = PathBuf::from(env::var_os("XDG_RUNTIME_DIR").ok_or(io::ErrorKind::NotFound)?)
            .join("anykeys");
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(&dir)?;
        let (worker, rx) = mpsc::sync_channel(1);
        let ready = Arc::new(Mutex::new(None));
        let actions = Self {
            ready: ready.clone(),
            worker,
            capturing: Arc::default(),
            dir: dir.clone(),
        };
        thread::Builder::new().spawn(move || {
            let mut session = None;
            for request in rx {
                let submit = matches!(request, Request::Submit { .. });
                *ready.lock().unwrap() = None;
                let message =
                    process(&mut session, &dir, pid, request).unwrap_or_else(|e| e.to_string());
                *ready.lock().unwrap() = session.as_ref().map(|run| run.token.clone());
                report(&dir, "chatgpt-status", &message);
                if submit {
                    report(&dir, "chatgpt-attempt", &message);
                }
            }
        })?;
        Ok(actions)
    }

    fn queue(&self, request: Request) {
        if self.worker.try_send(request).is_err() {
            report(
                &self.dir,
                "chatgpt-attempt",
                "ChatGPT занят. Повторите позже.",
            );
        }
    }

    pub fn trigger(
        &self,
        config: Config,
        id: &str,
        address: Option<&str>,
        cancelled: Arc<AtomicBool>,
    ) {
        if let Some(source) = script(config, id) {
            let address = address.map(String::from);
            self.capture(source, cancelled, move || selection(address.as_deref()));
        }
    }

    // Never queue a selection read behind Firefox or a previous selection.
    fn capture(
        &self,
        source: String,
        cancelled: Arc<AtomicBool>,
        read: impl FnOnce() -> io::Result<String> + Send + 'static,
    ) {
        // A selection must never cross a Firefox restart.
        let Some(token) = self
            .ready
            .lock()
            .unwrap()
            .clone()
            .filter(|token| token.load(Ordering::Acquire))
        else {
            report(&self.dir, "chatgpt-attempt", NOT_READY);
            return;
        };
        if self.capturing.swap(true, Ordering::AcqRel) {
            report(
                &self.dir,
                "chatgpt-attempt",
                "ChatGPT занят. Повторите позже.",
            );
            return;
        }
        let actions = self.clone();
        if let Err(e) = thread::Builder::new().spawn(move || {
            report(
                &actions.dir,
                "chatgpt-attempt",
                "Получение выделенного текста…",
            );
            match read() {
                _ if cancelled.load(Ordering::Acquire) => {
                    report(&actions.dir, "chatgpt-attempt", "Окно потеряло фокус.")
                }
                Ok(text) if !text.trim().is_empty() => actions.queue(Request::Submit {
                    source,
                    text,
                    token,
                }),
                Ok(_) => report(&actions.dir, "chatgpt-attempt", "Нет выделенного текста."),
                Err(e) => report(&actions.dir, "chatgpt-attempt", &e.to_string()),
            }
            actions.capturing.store(false, Ordering::Release);
        }) {
            self.capturing.store(false, Ordering::Release);
            report(&self.dir, "chatgpt-attempt", &e.to_string());
        }
    }

    pub fn listen(&self) -> io::Result<()> {
        let actions = self.clone();
        let mut child = Command::new("python3")
            .args(["-u", "-c", CONTROL])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()?;
        let stdout = child.stdout.take().unwrap();
        thread::spawn(move || {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                if let Ok(revision) = serde_json::from_str(&line) {
                    actions.queue(Request::Open(revision));
                }
            }
            let _ = child.wait();
        });
        Ok(())
    }
}

// The pipe closes when the daemon exits. Never replace or queue behind a bus owner.
const CONTROL: &str = r#"
import json
from gi.repository import Gio, GLib
bus = Gio.bus_get_sync(Gio.BusType.SESSION)
loop = GLib.MainLoop()
interface = Gio.DBusNodeInfo.new_for_xml("""
<node><interface name="io.github.itulinov.AnyKeys">
<method name="OpenFirefox"><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
</interface></node>""")
def call(bus, sender, path, iface, method, params, invocation):
    print(json.dumps(params.unpack()[0]))
    invocation.return_value(GLib.Variant('(s)', ('',)))
bus.register_object('/io/github/itulinov/AnyKeys', interface.interfaces[0], call)
Gio.bus_own_name_on_connection(bus, 'io.github.itulinov.AnyKeys', Gio.BusNameOwnerFlags.DO_NOT_QUEUE,
                               None, lambda *_: loop.quit())
GLib.io_add_watch(0, GLib.IO_HUP, lambda *_: loop.quit())
loop.run()
"#;

fn selection(address: Option<&str>) -> io::Result<String> {
    let window = Window::active()?;
    if Some(window.address()) != address {
        return Err(io::Error::other("Окно потеряло фокус"));
    }
    let info: Value = serde_json::from_slice(
        &Command::new("hyprctl")
            .args(["-j", "activewindow"])
            .output()?
            .stdout,
    )?;
    if info["address"] != window.address() {
        return Err(io::Error::other("Окно потеряло фокус"));
    }
    let mut cmd = Command::new("timeout");
    cmd.args([
        "3s",
        "python3",
        "-c",
        include_str!("../../../extension/kitty-selection.py"),
    ]);
    if !["class", "initialClass"].iter().any(|k| {
        matches!(
            info[*k]
                .as_str()
                .unwrap_or_default()
                .to_ascii_lowercase()
                .as_str(),
            "kitty" | "net.kovidgoyal.kitty"
        )
    }) {
        cmd.args(["--atspi", window.address()]);
    }
    let pid = info["pid"]
        .as_u64()
        .filter(|pid| *pid > 0)
        .ok_or(io::ErrorKind::InvalidData)?;
    cmd.arg(pid.to_string());
    let output = cmd.output()?;
    if Window::active()? != window {
        return Err(io::Error::other("Окно потеряло фокус"));
    }
    if !output.status.success() {
        return Err(io::Error::other("Не удалось получить выделение."));
    }
    String::from_utf8(output.stdout).map_err(io::Error::other)
}

struct Session {
    token: Arc<AtomicBool>,
    child: Child,
    source: String,
    replies: Receiver<Value>,
}

impl Drop for Session {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Session {
    fn start(source: String) -> io::Result<Self> {
        let data = directory("XDG_DATA_HOME", ".local/share")?;
        let profile = data.join("firefox-profile");
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(&profile)?;
        Self::launch(source, &data.join("playwright-venv/bin/python"), &profile)
    }

    fn launch(source: String, python: &Path, profile: &Path) -> io::Result<Self> {
        let mut child = Command::new(python)
            .args(["-u","-c","import sys,json; exec(compile(json.loads(sys.stdin.readline()), 'AnyKeys', 'exec'))"])
            .arg(profile).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null())
            .spawn().map_err(|e| io::Error::other(format!("Проверьте окружение Playwright: {e}")))?;
        let stdout = child.stdout.take().unwrap();
        let (tx, replies) = mpsc::sync_channel(1);
        // Identity binds captures to this process. EOF invalidates it even while idle.
        let token = Arc::new(AtomicBool::new(true));
        let connected = token.clone();
        thread::spawn(move || {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                let Ok(value) = serde_json::from_str(&line) else {
                    break;
                };
                if tx.send(value).is_err() {
                    break;
                }
            }
            connected.store(false, Ordering::Release);
        });
        let mut session = Self {
            token,
            child,
            source,
            replies,
        };
        writeln!(
            session.child.stdin.as_mut().unwrap(),
            "{}",
            json!(session.source)
        )?;
        let reply = session.reply()?;
        if reply["state"] != "ready" {
            return Err(io::Error::other("Firefox не готов."));
        }
        Ok(session)
    }

    fn reply(&self) -> io::Result<Value> {
        self.replies
            .recv_timeout(Duration::from_secs(90))
            .map_err(|_| io::Error::other("Нет ответа от Python. Проверьте Playwright и Firefox."))
    }
}

fn open_firefox(session: &mut Option<Session>, source: String) -> io::Result<Session> {
    if let Some(run) = session {
        if !run.token.load(Ordering::Acquire) || run.child.try_wait()?.is_some() {
            *session = None;
        }
    }
    Ok(match session.take() {
        Some(run) if run.source == source => run,
        old => {
            drop(old);
            Session::start(source)?
        }
    })
}

fn send(session: &mut Option<Session>, source: String, text: &str) -> io::Result<String> {
    if text.trim().is_empty() {
        return Err(io::Error::other("Нет выделенного текста."));
    }
    let mut run = session.take().ok_or_else(|| io::Error::other(NOT_READY))?;
    if !run.token.load(Ordering::Acquire) || run.child.try_wait()?.is_some() {
        return Err(io::Error::other(NOT_READY));
    }
    if run.source != source {
        *session = Some(run);
        return Err(io::Error::other(NOT_READY));
    }
    writeln!(
        run.child.stdin.as_mut().unwrap(),
        "{}",
        json!({"text":text})
    )?;
    let reply = run.reply()?;
    if !matches!(reply["state"].as_str(), Some("sent" | "error")) {
        return Err(io::ErrorKind::InvalidData.into());
    }
    let message = reply["message"]
        .as_str()
        .ok_or(io::ErrorKind::InvalidData)?
        .to_owned();
    *session = Some(run);
    Ok(message)
}

#[test]
fn only_active_chat_rules_select_script() {
    let mut cfg = anykeys_core::parse(anykeys_core::DEFAULT.as_bytes()).unwrap();
    assert!(script(cfg.clone(), "example").is_none());
    cfg.rules[0].action = RuleAction::Chatgpt;
    assert_eq!(
        script(cfg.clone(), "example").as_deref(),
        Some(CHATGPT_SCRIPT)
    );
    cfg.chatgpt_script = Some("custom".into());
    assert_eq!(script(cfg.clone(), "example").as_deref(), Some("custom"));
    cfg.rules[0].enabled = false;
    assert!(script(cfg, "example").is_none());
}

#[test]
fn submit_never_starts_or_replaces_firefox() {
    let dir = tempfile::tempdir().unwrap();
    let source = r#"print(json.dumps({"state":"ready"}))"#;
    let mut session = None;
    let rejected = |session: &mut Option<Session>| {
        assert_eq!(
            send(session, source.into(), "selected")
                .unwrap_err()
                .to_string(),
            NOT_READY
        );
        assert!(session.is_none());
    };
    rejected(&mut session);
    let mut run = Session::launch(source.into(), Path::new("python3"), dir.path()).unwrap();
    run.child.wait().unwrap();
    session = Some(run);
    rejected(&mut session);
}

#[test]
fn skips_blank_and_preserves_multiline_text() {
    let mut session = None;
    assert!(send(&mut session, String::new(), " \t\n").is_err());
    let source = r#"
print(json.dumps({"state":"ready"}))
for line in sys.stdin:
    print(json.dumps({"state":"sent","message":json.loads(line)["text"]}))
"#;
    let dir = tempfile::tempdir().unwrap();
    session = Some(Session::launch(source.into(), Path::new("python3"), dir.path()).unwrap());
    assert_eq!(
        send(&mut session, "changed".into(), "selected")
            .unwrap_err()
            .to_string(),
        NOT_READY
    );
    let stale = Request::Submit {
        source: source.into(),
        text: "selected".into(),
        token: Arc::new(AtomicBool::new(true)),
    };
    assert_eq!(
        process(&mut session, dir.path(), 0, stale)
            .unwrap_err()
            .to_string(),
        NOT_READY
    );
    for text in [" первая\nвторая\n", "ещё"] {
        assert_eq!(send(&mut session, source.into(), text).unwrap(), text);
    }
}

#[test]
fn captures_before_worker_receives_request() {
    let dir = tempfile::tempdir().unwrap();
    let (worker, rx) = mpsc::sync_channel(1);
    let actions = Actions {
        ready: Arc::default(),
        worker,
        dir: dir.path().into(),
        capturing: Arc::default(),
    };
    actions.capture("script".into(), Arc::default(), || {
        panic!("unexpected selection read")
    });
    assert_eq!(
        fs::read_to_string(dir.path().join("chatgpt-attempt"))
            .unwrap()
            .trim(),
        NOT_READY
    );
    *actions.ready.lock().unwrap() = Some(Arc::new(AtomicBool::new(true)));
    let wait_for_capture = || {
        let start = std::time::Instant::now();
        while actions.capturing.load(Ordering::Acquire) {
            assert!(start.elapsed() < Duration::from_secs(3));
            thread::sleep(Duration::from_millis(1));
        }
    };

    let events =
        b"activewindowv2>>ab\nanykeys>>\"script\"\nactivewindowv2>>cd\nactivewindowv2>>ab\n";
    let barrier = Arc::new(std::sync::Barrier::new(2));
    crate::forward(&events[..], io::sink(), None, |id, address, cancelled| {
        assert_eq!(address, Some("0xab"));
        let done = barrier.clone();
        actions.capture(id.into(), cancelled, move || {
            done.wait();
            Ok("foreign".into())
        });
        Ok(id.into())
    })
    .unwrap();
    barrier.wait();
    wait_for_capture();
    assert!(rx.try_recv().is_err());
    assert!(fs::read_to_string(dir.path().join("chatgpt-attempt"))
        .unwrap()
        .contains("потеряло фокус"));

    for text in ["  ", "original"] {
        actions.capture("script".into(), Arc::default(), move || Ok(text.into()));
        wait_for_capture();
        if text.trim().is_empty() {
            assert!(rx.try_recv().is_err());
        } else {
            assert!(matches!(rx.try_recv(), Ok(Request::Submit {text, ..}) if text == "original"));
        }
    }
}

#[test]
fn terminal_requires_direct_selection_and_continuous_focus() {
    let test = r#"
from io import StringIO
from unittest.mock import patch

def capture(selection, focus):
    pid = os.getpid()
    with patch.object(sys, 'argv', ['helper', '--atspi', '0xab', str(pid)]), \
         patch.object(sys, 'stdout', StringIO()) as output, \
         patch('__main__.window_focused', side_effect=focus), \
         patch('__main__.focused_selection', side_effect=[selection]) as read, \
         patch.object(socket, 'socket') as clipboard, \
         patch.object(subprocess, 'check_output') as dispatch:
        assert main() == 0
        # No clipboard access even if OSC 52 updates it during capture.
        clipboard.assert_not_called()
        dispatch.assert_not_called()
        if focus[0]:
            read.assert_called_once_with(pid)
        else:
            read.assert_not_called()
        return output.getvalue()

assert capture('', [True]) == ''
assert capture(ImportError(), [True]) == ''
assert capture('selected', [False]) == ''
assert capture('selected', [True, False]) == ''
assert capture('one\ntwo', [True, True]) == 'one\ntwo'
"#;
    let helper = include_str!("../../../extension/kitty-selection.py");
    let source = helper.split("if __name__").next().unwrap();
    assert!(Command::new("python3")
        .args(["-c", &format!("{source}\n{test}")])
        .status()
        .unwrap()
        .success());
}
