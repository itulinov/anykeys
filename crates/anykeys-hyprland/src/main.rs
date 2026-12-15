mod chatgpt;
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
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let dir = env::current_exe()?.parent().unwrap().to_owned();
    let plugin = dir.join("anykeys.so");
    if env::args().nth(1).as_deref() == Some("--binding") {
        println!(
            "hl.on(\"hyprland.start\", function() hl.exec_cmd({}) end)",
            serde_json::to_string(&format!(
                "hyprctl plugin load '{}'",
                plugin.display().to_string().replace('\'', "'\\''")
            ))?
        );
        return Ok(());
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
    lock.try_lock()?;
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
            focus = u64::from_str_radix(raw.trim_start_matches("0x"), 16)
                .ok()
                .filter(|n| *n != 0)
                .map(|n| format!("0x{n:x}"));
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
