mod chatgpt;
mod lua;
#[cfg(test)]
use anykeys_core::parse;
use anykeys_core::{Config, RuleAction};
use anykeys_hyprland::{
    paste::{WaylandPaste, Window},
    paste_socket, read_snapshot, receive, ESCAPE, TICKET,
};
use std::{
    env,
    io::{self, BufRead, BufReader},
    os::{
        fd::AsRawFd,
        unix::net::{UnixDatagram, UnixStream},
    },
    path::{Path, PathBuf},
    process::Command,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let exe = env::current_exe()?;
    match env::args().nth(1).as_deref() {
        Some("--lua-expected") => return Ok(lua::expected()?),
        Some("--lua-sync") => return Ok(lua::sync()?),
        Some("--binding") => {
            let cmd = format!(
                "'{}' --start",
                exe.display().to_string().replace('\'', "'\\''")
            );
            println!(
                "hl.on(\"hyprland.start\", function() hl.exec_cmd({}) end)",
                serde_json::to_string(&cmd)?
            );
            return Ok(());
        }
        Some("--launch") => {
            if !Command::new(&exe).arg("--start").status()?.success() {
                eprintln!("Не удалось запустить фоновые службы AnyKeys");
            }
            use std::os::unix::process::CommandExt;
            return Err(Command::new(exe.with_file_name("anykeys"))
                .arg("--settings")
                .exec()
                .into());
        }
        Some("--start") => {
            if env::var_os("HYPRLAND_INSTANCE_SIGNATURE").is_none() {
                return Ok(());
            }
            for key in ["HYPRLAND_INSTANCE_SIGNATURE", "WAYLAND_DISPLAY"] {
                if env::var(key)?.is_empty() {
                    return Err(format!("Missing {key}").into());
                }
            }
            if exe == Path::new("/usr/bin/anykeys-hyprland")
                && Path::new("/usr/lib/anykeys/session").is_file()
            {
                use std::os::unix::process::CommandExt;
                return Err(Command::new("/usr/bin/timeout")
                    .args(["-k", "1", "100", "/usr/lib/anykeys/session", "login"])
                    .exec()
                    .into());
            }
            let migrate = Path::new("/usr/lib/anykeys/migrate-user");
            if migrate.is_file() && !Command::new(migrate).status()?.success() {
                return Err("AnyKeys migration failed".into());
            }
            // The compositor can start before systemd has the session environment.
            let mut import = vec![
                "import-environment",
                "HYPRLAND_INSTANCE_SIGNATURE",
                "WAYLAND_DISPLAY",
            ];
            for key in ["XDG_CONFIG_HOME", "XDG_DATA_HOME"] {
                if env::var_os(key).is_some_and(|path| Path::new(&path).is_absolute()) {
                    import.push(key);
                }
            }
            for args in [
                import.as_slice(),
                &["start", "anykeys.service", "anykeys-tray.service"],
            ] {
                if !Command::new("systemctl")
                    .arg("--user")
                    .args(args)
                    .status()?
                    .success()
                {
                    return Err(format!("systemctl {} failed", args[0]).into());
                }
            }
            return Ok(());
        }
        Some(arg) => return Err(format!("Unknown option: {arg}").into()),
        None => {}
    }
    let socket = PathBuf::from(env::var("XDG_RUNTIME_DIR")?)
        .join("hypr")
        .join(env::var("HYPRLAND_INSTANCE_SIGNATURE")?)
        .join(".socket2.sock");
    let stream = UnixStream::connect(socket)?;
    let mut peer: libc::ucred = unsafe { std::mem::zeroed() };
    let mut len = std::mem::size_of_val(&peer) as libc::socklen_t;
    // SAFETY: peer is writable for len bytes and stream stays open.
    if unsafe {
        libc::getsockopt(
            stream.as_raw_fd(),
            libc::SOL_SOCKET,
            libc::SO_PEERCRED,
            (&mut peer as *mut libc::ucred).cast(),
            &mut len,
        )
    } != 0
    {
        return Err(io::Error::last_os_error().into());
    }
    let path = paste_socket(peer.pid as u32).ok_or("Нет XDG_RUNTIME_DIR")?;
    let lock = std::fs::File::create(path.with_extension("lock"))?;
    match lock.try_lock() {
        Ok(()) => {}
        Err(std::fs::TryLockError::WouldBlock) => return Ok(()),
        Err(err) => return Err(err.into()),
    }
    if path.exists() {
        std::fs::remove_file(&path)?;
    }
    // Subscribe before sampling focus and enable tickets only afterwards.
    // Every subsequent change is ordered against matches on Socket2.
    let initial = initial_focus(Window::focused_address, || {
        // Leave focus events queued, but stop retrying if Hyprland exits.
        let mut fd = libc::pollfd {
            fd: stream.as_raw_fd(),
            events: libc::POLLRDHUP,
            revents: 0,
        };
        // SAFETY: fd holds one writable entry and stream remains open.
        match unsafe { libc::poll(&mut fd, 1, 250) } {
            0 => Ok(()),
            -1 => Err(io::Error::last_os_error()),
            _ => Err(io::ErrorKind::ConnectionAborted.into()),
        }
    })?;
    if lua::selected()? {
        let list = Command::new("hyprctl")
            .args(["-j", "plugin", "list"])
            .output()?;
        if !list.status.success()
            || serde_json::from_slice::<Vec<serde_json::Value>>(&list.stdout)?
                .iter()
                .any(|plugin| plugin["name"] == "anykeys")
        {
            return Err("Cannot confirm exclusive Lua capture".into());
        }
        // Advertise liveness separately so native paste tickets never reach Lua.
        let status = path.with_extension("lua.sock");
        if status.exists() {
            std::fs::remove_file(&status)?;
        }
        let _listener = UnixDatagram::bind(&status)?;
        let result = lua::listen(BufReader::new(stream), initial);
        let _ = std::fs::remove_file(status);
        return Ok(result?);
    }
    let sibling = exe.with_file_name("anykeys.so");
    let plugin = if sibling.is_file() {
        sibling.as_path()
    } else {
        Path::new("/usr/lib/anykeys/anykeys.so")
    };
    ensure_plugin(plugin, |args| Command::new("hyprctl").args(args).output())?;
    let channel = UnixDatagram::bind(&path)?;
    channel.set_read_timeout(Some(std::time::Duration::from_secs(3)))?;

    let chat = chatgpt::Actions::start(peer.pid as u32)
        .map_err(|e| eprintln!("AnyKeys: {e}"))
        .ok();
    if let Some(actions) = &chat {
        if let Err(e) = actions.listen() {
            eprintln!("AnyKeys: {e}");
        }
    }
    let result = forward(
        BufReader::new(stream),
        io::stdout(),
        initial,
        handler(channel, chat),
    );
    let _ = std::fs::remove_file(path);
    result.map_err(Into::into)
}

fn ensure_plugin(
    path: &Path,
    mut run: impl FnMut(&[&str]) -> io::Result<std::process::Output>,
) -> io::Result<()> {
    // The plugin lives in the compositor and survives helper restarts.
    for attempt in 0..=1 {
        let list = run(&["-j", "plugin", "list"])?;
        if !list.status.success() {
            return Err(io::Error::other("hyprctl plugin list failed"));
        }
        let plugins: Vec<serde_json::Value> = serde_json::from_slice(&list.stdout)?;
        let mut loaded = plugins.iter().filter(|p| p["name"] == "anykeys");
        if let Some(plugin) = loaded.next() {
            if loaded.next().is_some()
                || !matches!(plugin["version"].as_str(), Some("1.1.2" | "1.1.3"))
            {
                return Err(io::Error::other("Incompatible AnyKeys capture plugin"));
            }
            return Ok(());
        }
        if attempt == 0 {
            let load = run(&[
                "plugin",
                "load",
                path.to_str().ok_or(io::ErrorKind::InvalidInput)?,
            ])?;
            if !load.status.success() {
                return Err(io::Error::other(format!(
                    "hyprctl: {} {}",
                    String::from_utf8_lossy(&load.stderr),
                    String::from_utf8_lossy(&load.stdout)
                )));
            }
        }
    }
    Err(io::Error::other(format!(
        "Failed to load {}",
        path.display()
    )))
}

fn initial_focus(
    mut sample: impl FnMut() -> io::Result<Option<String>>,
    mut wait: impl FnMut() -> io::Result<()>,
) -> io::Result<Option<String>> {
    loop {
        match sample() {
            Ok(address) => return Ok(address),
            Err(_) => wait()?,
        }
    }
}

fn handler(
    channel: UnixDatagram,
    chat: Option<chatgpt::Actions>,
) -> impl FnMut(&str, Option<&str>, Arc<AtomicBool>) -> io::Result<String> {
    let mut pending = std::collections::HashMap::new();
    let mut paste = WaylandPaste::default();
    move |ticket, address, cancelled| {
        if !ticket.starts_with(TICKET) {
            let id = ticket.strip_prefix(ESCAPE).unwrap_or(ticket);
            // A bare ID cannot identify the script accepted by the plugin.
            return Ok(id.to_owned());
        }
        // The datagram and Socket2 streams can arrive in different orders.
        // Retain unrelated snapshots briefly in case their event follows.
        pending.retain(|_, (time, _): &mut (std::time::Instant, _)| time.elapsed().as_secs() < 30);
        let file = loop {
            if let Some((_, file)) = pending.remove(ticket) {
                break file;
            }
            let (key, file) = match receive(&channel) {
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                result => result?,
            };
            if key == ticket {
                break file;
            }
            pending.insert(key, (std::time::Instant::now(), file));
        };
        let cfg = read_snapshot(&file)?;
        let rule = cfg.rules.first().ok_or(io::ErrorKind::InvalidData)?;
        if rule.action == RuleAction::Chatgpt {
            let id = rule.id.clone();
            if let Some(actions) = &chat {
                actions.trigger(cfg, &id, address, cancelled);
            }
            return Ok(id);
        }
        if let Err(e) = execute(&cfg, &rule.id, |text| {
            let window = Window::active()?;
            if Some(window.address()) != address {
                return Err(io::Error::other("Окно потеряло фокус"));
            }
            paste.insert(&window, text, &cfg)
        }) {
            eprintln!("AnyKeys: {e}");
        }
        Ok(rule.id.clone())
    }
}

fn execute(
    config: &Config,
    id: &str,
    insert: impl FnOnce(&str) -> io::Result<()>,
) -> io::Result<()> {
    if config.enabled {
        if let Some(rule) = config
            .rules
            .iter()
            .find(|r| r.id == id && r.enabled && r.action == RuleAction::Paste)
        {
            insert(&rule.text)?;
        }
    }
    Ok(())
}

fn focus_address(raw: &str) -> Option<String> {
    u64::from_str_radix(raw.trim_start_matches("0x"), 16)
        .ok()
        .filter(|n| *n != 0)
        .map(|n| format!("0x{n:x}"))
}

fn forward(
    reader: impl BufRead,
    mut out: impl io::Write,
    mut focus: Option<String>,
    mut handle: impl FnMut(&str, Option<&str>, Arc<AtomicBool>) -> io::Result<String>,
) -> io::Result<()> {
    let mut cancelled = Arc::new(AtomicBool::new(false));
    for line in reader.lines() {
        let line = line?;
        if let Some(raw) = line.strip_prefix("activewindowv2>>") {
            // Returning to the same address must never revive an earlier capture.
            cancelled.store(true, Ordering::Release);
            cancelled = Arc::new(AtomicBool::new(false));
            focus = focus_address(raw);
        } else if let Some(id) = line.strip_prefix("anykeys>>") {
            if let Ok(id) = serde_json::from_str::<String>(id) {
                let id = match handle(&id, focus.as_deref(), cancelled.clone()) {
                    Ok(id) => id,
                    Err(err) => {
                        eprintln!("AnyKeys: {err}");
                        continue;
                    }
                };
                writeln!(out, "{}", serde_json::to_string(&id)?)?;
            }
        }
    }
    Ok(())
}

#[test]
fn only_forward_valid_rule_ids() {
    let events = b"workspace>>2\nanykeys>>invalid\nanykeys>>\"example\"\n";
    let mut out = Vec::new();
    forward(&events[..], &mut out, None, |id, _, _| {
        assert_eq!(id, "example");
        Ok(id.into())
    })
    .unwrap();
    assert_eq!(out, b"\"example\"\n");
}

#[test]
fn continues_after_failed_paste_and_filters_rules() {
    let mut cfg = parse(anykeys_core::DEFAULT.as_bytes()).unwrap();
    cfg.rules[0].text = "Первая\nВторая\n".into();
    let events = b"anykeys>>\"unknown\"\nanykeys>>\"example\"\nanykeys>>\"example\"\n";
    let mut attempts = 0;
    forward(&events[..], io::sink(), None, |id, _, _| {
        execute(&cfg, id, |text| {
            attempts += 1;
            assert_eq!(text, "Первая\nВторая\n");
            if attempts == 1 {
                return Err(io::ErrorKind::PermissionDenied.into());
            }
            Ok(())
        })?;
        Ok(id.into())
    })
    .unwrap();
    assert_eq!(attempts, 2);
    cfg.rules[0].enabled = false;
    execute(&cfg, "example", |_| panic!()).unwrap();
    cfg.rules[0].enabled = true;
    cfg.rules[0].action = RuleAction::Chatgpt;
    execute(&cfg, "example", |_| panic!()).unwrap();
}

#[test]
fn queued_focus_change_does_not_retarget_match() {
    let events = b"activewindowv2>>ab\nanykeys>>\"first\"\nactivewindowv2>>cd\nanykeys>>\"second\"\nactivewindowv2>>,\nanykeys>>\"third\"\n";
    let mut accepted = Vec::new();
    forward(&events[..], io::sink(), None, |id, target, _| {
        if target == Some("0xcd") {
            accepted.push(id.to_owned());
        }
        Ok(id.into())
    })
    .unwrap();
    assert_eq!(accepted, ["second"]);
}

#[test]
fn user_ids_do_not_consume_tickets() {
    let (sender, receiver) = UnixDatagram::pair().unwrap();
    sender.send(b"queued").unwrap();
    receiver.set_nonblocking(true).unwrap();
    let mut handle = handler(receiver.try_clone().unwrap(), None);
    let id = "paste/12345678-1234-1234-1234-123456789abc";
    assert_eq!(handle(id, None, Arc::default()).unwrap(), id);
    let reserved = format!("{TICKET}{}", anykeys_core::new_id());
    assert_eq!(
        handle(&format!("{ESCAPE}{reserved}"), None, Arc::default()).unwrap(),
        reserved
    );
    let mut buf = [0; 6];
    assert_eq!(receiver.recv(&mut buf).unwrap(), 6);
    assert_eq!(&buf, b"queued");
}

#[test]
fn retry_focus_before_accepting_tickets() {
    let mut samples = [Err(io::ErrorKind::TimedOut.into()), Ok(Some("0xab".into()))].into_iter();
    let focus = initial_focus(|| samples.next().unwrap(), || Ok(())).unwrap();
    let events = b"anykeys>>\"first\"\nactivewindowv2>>cd\nanykeys>>\"second\"\n";
    forward(&events[..], io::sink(), focus, |id, target, _| {
        assert_eq!(target, Some(if id == "first" { "0xab" } else { "0xcd" }));
        Ok(id.into())
    })
    .unwrap();
}

#[test]
fn plugin_loaded_once_across_restarts() {
    use std::os::unix::process::ExitStatusExt;
    let mut loads = 0;
    for _ in 0..2 {
        ensure_plugin(Path::new("/test/anykeys.so"), |args| {
            let response = match args {
                ["-j", "plugin", "list"] if loads == 0 => r#"[{"name":"other"}]"#,
                ["-j", "plugin", "list"] => r#"[{"name":"anykeys","version":"1.1.3"}]"#,
                ["plugin", "load", "/test/anykeys.so"] => {
                    loads += 1;
                    "ok"
                }
                _ => panic!("unexpected hyprctl args {args:?}"),
            };
            Ok(std::process::Output {
                status: std::process::ExitStatus::from_raw(0),
                stdout: response.into(),
                stderr: vec![],
            })
        })
        .unwrap();
    }
    assert_eq!(loads, 1);
    for plugins in [
        r#"[{"name":"anykeys","version":"1.0"}]"#,
        r#"[{"name":"anykeys","version":"1.1.2"},{"name":"anykeys","version":"1.1.3"}]"#,
    ] {
        assert!(ensure_plugin(Path::new("/test/anykeys.so"), |args| {
            assert_eq!(args, ["-j", "plugin", "list"]);
            Ok(std::process::Output {
                status: std::process::ExitStatus::from_raw(0),
                stdout: plugins.into(),
                stderr: vec![],
            })
        })
        .is_err());
    }
}
