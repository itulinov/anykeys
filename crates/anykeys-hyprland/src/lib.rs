//! Интерфейсы фонового процесса Hyprland.
//!
//! В GNOME extension.js регистрирует лидер через Meta и Main.wm, а capture.js
//! захватывает ввод через Main.pushModal и Clutter. В Hyprland адаптер ввода
//! передаёт обработчику физические клавиши и отменяет захват при потере
//! фокуса, блокировке сеанса или истечении timeout_ms.
//!
//! paste.js использует global.display, St.Clipboard и виртуальную клавиатуру
//! Clutter. Адаптер вставки должен проверить фокус и состояние сеанса перед
//! отправкой сочетания. Панель Shell и жизненный цикл Extension остаются в GNOME.
//!
//! Как в config.js, процесс читает anykeys/config.json из каталога настроек,
//! при ошибке сохраняет активную ревизию и публикует anykeys/status.json
//! в каталоге времени выполнения. При остановке публикуется Status::default().

use anykeys_core::{parse, Config, Rule, Status};
use std::fs;
use std::io;
use std::path::Path;
use tempfile::NamedTempFile;

pub enum Input<'a> {
    Leader,
    /// Физический код из Rule::sequence, например KEY_W.
    Press(&'a str),
    Release(&'a str),
    Cancel,
}

pub enum Decision<'a> {
    PassThrough,
    Consume,
    Execute(&'a Rule),
}

pub trait KeyHandler {
    /// При ошибке регистрации лидера прежняя конфигурация остаётся активной.
    fn apply(&mut self, config: Config) -> Result<(), String>;
    fn handle(&mut self, event: Input<'_>) -> Decision<'_>;
}

pub trait TextInserter {
    /// Окно фиксируется при нажатии лидера.
    type Window;
    /// Сочетание выбирается с учётом Config::paste_overrides.
    fn paste(&mut self, window: &Self::Window, text: &str, shortcut: &str) -> io::Result<()>;
}

pub trait ConfigSource {
    fn load(&self) -> Result<Config, String>;
}

impl ConfigSource for Path {
    fn load(&self) -> Result<Config, String> {
        use std::io::Read;
        use std::os::unix::fs::OpenOptionsExt;

        // A FIFO can replace the file between the path check and open.
        let mut file = fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK | libc::O_NOCTTY)
            .open(self)
            .map_err(|e| format!("{}: {e}", self.display()))?;
        if !file.metadata().map_err(|e| e.to_string())?.is_file() {
            return Err(format!("{}: нужен обычный файл", self.display()));
        }
        let mut data = Vec::new();
        file.read_to_end(&mut data).map_err(|e| e.to_string())?;
        parse(&data)
    }
}

pub trait StatusPublisher {
    fn publish(&self, status: &Status) -> io::Result<()>;
}

impl StatusPublisher for Path {
    /// Атомарная замена в заранее созданном приватном каталоге процесса.
    fn publish(&self, status: &Status) -> io::Result<()> {
        let dir = self.parent().ok_or(io::ErrorKind::InvalidInput)?;
        let mut file = NamedTempFile::new_in(dir)?;
        serde_json::to_writer(&mut file, status)?;
        file.persist(self)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use anykeys_core::{read_status, DEFAULT};

    #[test]
    fn loads_existing_config_and_validates_reloads() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("config.json");
        fs::write(&path, DEFAULT).unwrap();
        let mut config = path.load().unwrap();
        assert_eq!(config.revision, parse(DEFAULT.as_bytes()).unwrap().revision);
        config.rules[0].sequence.clear();
        fs::write(&path, serde_json::to_vec(&config).unwrap()).unwrap();
        assert!(path.load().is_err());
    }

    #[test]
    fn editor_reads_reload_error_and_shutdown() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("status.json");
        let status = Status {
            online: true,
            active: Some("previous".into()),
            requested: Some("next".into()),
            error: "Лидер занят".into(),
        };
        path.publish(&status).unwrap();
        let result = read_status(&path).unwrap();
        assert!(result.online);
        assert_eq!(result.active, status.active);
        assert_eq!(result.requested, status.requested);
        assert_eq!(result.error, status.error);
        path.publish(&Status::default()).unwrap();
        assert!(!read_status(&path).unwrap().online);
    }
}

mod sequence;
pub use sequence::{physical, Recognizer};

pub mod paste;

// A private companion channel carries the accepted rule. Socket2 only
// authorizes execution when the adapter actually emits the matching ticket.
pub fn paste_socket(pid: u32) -> Option<std::path::PathBuf> {
    Some(
        std::path::PathBuf::from(std::env::var_os("XDG_RUNTIME_DIR")?)
            .join(format!("anykeys-{pid}.sock")),
    )
}

// Each adapter has its own open file description. Its byte-range lock
// disappears automatically when the adapter is replaced or unloaded.
struct Applied {
    file: fs::File,
    offset: libc::off_t,
}

impl Applied {
    fn open(path: &Path, config: &Config) -> io::Result<Self> {
        use std::hash::{DefaultHasher, Hash, Hasher};
        let mut hash = DefaultHasher::new();
        config.revision.hash(&mut hash);
        config.chatgpt_script.hash(&mut hash);
        let file = fs::File::options()
            .create(true)
            .truncate(false)
            .write(true)
            .open(path)?;
        Ok(Self {
            file,
            offset: (hash.finish() >> 1) as libc::off_t,
        })
    }

    fn lock(&self, command: libc::c_int) -> io::Result<bool> {
        use std::os::fd::AsRawFd;
        // SAFETY: zero initializes padding and l_pid as required for OFD locks.
        let mut range: libc::flock = unsafe { std::mem::zeroed() };
        range.l_type = libc::F_WRLCK as _;
        range.l_whence = libc::SEEK_SET as _;
        range.l_start = self.offset;
        range.l_len = 1;
        // SAFETY: both OFD commands take a live, writable flock pointer.
        if unsafe { libc::fcntl(self.file.as_raw_fd(), command, &mut range) } < 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(range.l_type == libc::F_WRLCK as i16)
    }
}

fn applied(pid: u32, config: &Config) -> io::Result<Applied> {
    let path = paste_socket(pid)
        .ok_or(io::ErrorKind::NotFound)?
        .with_extension("applied");
    Applied::open(&path, config)
}

pub fn is_applied(pid: u32, config: &Config) -> io::Result<bool> {
    applied(pid, config)?.lock(libc::F_OFD_GETLK)
}

pub const INTERNAL: &str = "anykeys:";
pub const TICKET: &str = "anykeys:paste:";
pub const ESCAPE: &str = "anykeys:id:";
const TICKET_LEN: usize = TICKET.len() + 36;

// Linux SCM_RIGHTS keeps the anonymous snapshot alive across config reloads.
// Each message carries one descriptor and a fixed-size correlation ID.
pub struct Snapshot {
    file: fs::File,
    offset: u64,
    len: u64,
}

mod transport {
    const PACKET_LEN: usize = super::TICKET_LEN + 16;
    use super::*;
    use std::mem::size_of;
    use std::os::{
        fd::{AsRawFd, FromRawFd, RawFd},
        unix::net::UnixDatagram,
    };

    const FD_SIZE: u32 = size_of::<RawFd>() as u32;
    const SPACE: usize = unsafe { libc::CMSG_SPACE(FD_SIZE) } as usize;

    #[repr(C)]
    struct Control {
        _alignment: [libc::cmsghdr; 0],
        bytes: [u8; SPACE],
    }

    fn transfer(
        socket: &UnixDatagram,
        key: &mut [u8; PACKET_LEN],
        send: Option<&fs::File>,
    ) -> io::Result<Option<fs::File>> {
        let mut control = Control {
            _alignment: [],
            bytes: [0; SPACE],
        };
        let mut data = libc::iovec {
            iov_base: key.as_mut_ptr().cast(),
            iov_len: key.len(),
        };
        // SAFETY: the aligned control buffer and iovec remain live for both
        // syscalls. Only take ownership of descriptors installed by recvmsg.
        unsafe {
            let mut msg: libc::msghdr = std::mem::zeroed();
            msg.msg_iov = &mut data;
            msg.msg_iovlen = 1;
            msg.msg_control = control.bytes.as_mut_ptr().cast();
            msg.msg_controllen = SPACE;
            if let Some(file) = send {
                let header = libc::CMSG_FIRSTHDR(&msg);
                (*header).cmsg_level = libc::SOL_SOCKET;
                (*header).cmsg_type = libc::SCM_RIGHTS;
                (*header).cmsg_len = libc::CMSG_LEN(FD_SIZE) as usize;
                libc::CMSG_DATA(header)
                    .cast::<RawFd>()
                    .write(file.as_raw_fd());
                if libc::sendmsg(socket.as_raw_fd(), &msg, 0) < 0 {
                    return Err(io::Error::last_os_error());
                }
                return Ok(None);
            }
            let n = libc::recvmsg(socket.as_raw_fd(), &mut msg, libc::MSG_CMSG_CLOEXEC);
            if n < 0 {
                return Err(io::Error::last_os_error());
            }
            let header = libc::CMSG_FIRSTHDR(&msg);
            if !header.is_null()
                && (*header).cmsg_level == libc::SOL_SOCKET
                && (*header).cmsg_type == libc::SCM_RIGHTS
            {
                let count = ((*header).cmsg_len - libc::CMSG_LEN(0) as usize) / size_of::<RawFd>();
                let mut file = None;
                for i in 0..count {
                    file = Some(fs::File::from_raw_fd(
                        libc::CMSG_DATA(header).cast::<RawFd>().add(i).read(),
                    ));
                }
                if count == 1
                    && n == key.len() as isize
                    && msg.msg_flags & (libc::MSG_TRUNC | libc::MSG_CTRUNC) == 0
                {
                    return Ok(file);
                }
            }
            Err(io::ErrorKind::InvalidData.into())
        }
    }

    pub(super) fn send(
        socket: &UnixDatagram,
        id: &str,
        file: &fs::File,
        (offset, len): (u64, u64),
    ) -> io::Result<()> {
        let mut key = [0; PACKET_LEN];
        key[..TICKET_LEN].copy_from_slice(id.as_bytes());
        key[TICKET_LEN..TICKET_LEN + 8].copy_from_slice(&offset.to_le_bytes());
        key[TICKET_LEN + 8..].copy_from_slice(&len.to_le_bytes());
        transfer(socket, &mut key, Some(file)).map(drop)
    }

    pub fn receive(socket: &UnixDatagram) -> io::Result<(String, Snapshot)> {
        let mut key = [0; PACKET_LEN];
        let file = transfer(socket, &mut key, None)?.ok_or(io::ErrorKind::InvalidData)?;
        let offset = u64::from_le_bytes(key[TICKET_LEN..TICKET_LEN + 8].try_into().unwrap());
        let len = u64::from_le_bytes(key[TICKET_LEN + 8..].try_into().unwrap());
        Ok((
            String::from_utf8(key[..TICKET_LEN].to_vec()).map_err(io::Error::other)?,
            Snapshot { file, offset, len },
        ))
    }
}
pub use transport::receive;

mod bridge {
    use super::*;
    use std::{collections::HashMap, os::unix::net::UnixDatagram, time::Instant};

    pub(super) mod plugin {
        include!("plugin.rs");
    }

    fn snapshot() -> io::Result<fs::File> {
        use std::os::fd::FromRawFd;
        // SAFETY: the name is NUL-terminated and a successful call returns a new fd.
        let fd = unsafe { libc::memfd_create(c"anykeys".as_ptr(), libc::MFD_CLOEXEC) };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        let file = unsafe { fs::File::from_raw_fd(fd) };
        Ok(file)
    }

    type Span = (u64, u64);
    use std::sync::{mpsc, Arc, Mutex, Weak};
    use std::time::Duration;

    struct Packet {
        socket: Arc<UnixDatagram>,
        id: String,
        file: Arc<fs::File>,
        span: Span,
    }

    struct Queue {
        tx: Option<mpsc::Sender<Packet>>,
        stop: Arc<std::sync::atomic::AtomicBool>,
        worker: Option<std::thread::JoinHandle<()>>,
    }

    impl Queue {
        // Reload builds the next adapter before releasing the old one.
        // Share the FIFO so queued snapshots survive that handoff.
        fn shared() -> io::Result<Arc<Self>> {
            static CURRENT: Mutex<Weak<Queue>> = Mutex::new(Weak::new());
            let mut current = CURRENT.lock().unwrap();
            if let Some(queue) = current.upgrade() {
                return Ok(queue);
            }
            let (tx, rx) = mpsc::channel::<Packet>();
            let stop = Arc::new(std::sync::atomic::AtomicBool::new(false));
            let stopping = stop.clone();
            let worker = std::thread::Builder::new()
                .name("anykeys-paste".into())
                .spawn(move || {
                    for packet in rx {
                        loop {
                            if stopping.load(std::sync::atomic::Ordering::Acquire) {
                                return;
                            }
                            match transport::send(
                                &packet.socket,
                                &packet.id,
                                &packet.file,
                                packet.span,
                            ) {
                                Ok(()) => break,
                                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                                Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                                    std::thread::park_timeout(Duration::from_millis(5));
                                }
                                Err(e) => {
                                    eprintln!("AnyKeys: {e}");
                                    break;
                                }
                            }
                        }
                    }
                })?;
            let queue = Arc::new(Self {
                tx: Some(tx),
                stop,
                worker: Some(worker),
            });
            *current = Arc::downgrade(&queue);
            Ok(queue)
        }
    }

    impl Drop for Queue {
        fn drop(&mut self) {
            // Stop even if a stalled consumer still owns a full socket.
            let worker = self.worker.take().unwrap();
            self.stop.store(true, std::sync::atomic::Ordering::Release);
            self.tx.take();
            worker.thread().unpark();
            let _ = worker.join();
        }
    }

    type SendPacket =
        std::sync::Arc<dyn Fn(&str, Arc<fs::File>, Span) -> io::Result<()> + Send + Sync>;

    // plugin.rs borrows the ID as &str only inside the layout-confirmed
    // emit branch. Dropping an unconfirmed decision must perform no IPC.
    struct Match {
        id: std::cell::LazyCell<String, Box<dyn FnOnce() -> String>>,
    }

    enum Decision {
        PassThrough,
        Consume,
        Execute(Match),
    }

    #[derive(Default)]
    struct Recognizer {
        inner: sequence::Recognizer,
        marker: Option<Applied>,
        active: bool,
        channel: Option<SendPacket>,
        file: Option<std::sync::Arc<fs::File>>,
        packets: HashMap<String, Span>,
    }

    impl std::ops::Deref for Recognizer {
        type Target = sequence::Recognizer;
        fn deref(&self) -> &Self::Target {
            &self.inner
        }
    }
    impl std::ops::DerefMut for Recognizer {
        fn deref_mut(&mut self) -> &mut Self::Target {
            &mut self.inner
        }
    }

    impl Recognizer {
        // apply() also runs for speculative adapters. Only the installed
        // adapter receives keyboard ticks or focus/pointer cancellations.
        fn mark_active(&mut self) {
            if !self.active {
                if let Some(marker) = &self.marker {
                    self.active = marker.lock(libc::F_OFD_SETLK).is_ok();
                }
            }
        }

        fn expire(&mut self, now: Instant) {
            self.mark_active();
            self.inner.expire(now);
        }

        fn at(&mut self, event: Input<'_>, now: Instant) -> Decision {
            let rule = match self.inner.at(event, now) {
                super::Decision::Execute(rule) => rule,
                super::Decision::PassThrough => return Decision::PassThrough,
                super::Decision::Consume => return Decision::Consume,
            };
            let packet = self
                .channel
                .clone()
                .zip(self.file.clone())
                .zip(self.packets.get(&rule.id).copied());
            let fallback = rule.id.clone();
            Decision::Execute(Match {
                id: std::cell::LazyCell::new(Box::new(move || {
                    if let Some(((send, file), span)) = packet {
                        let id = format!("{TICKET}{}", anykeys_core::new_id());
                        match send(&id, file, span) {
                            Ok(()) => return id,
                            Err(e)
                                if matches!(
                                    e.kind(),
                                    io::ErrorKind::NotFound | io::ErrorKind::ConnectionRefused
                                ) => {}
                            Err(e) => eprintln!("AnyKeys: {e}"),
                        }
                    }
                    fallback
                })),
            })
        }
    }

    impl KeyHandler for Recognizer {
        fn apply(&mut self, config: Config) -> Result<(), String> {
            let mut inner = config.clone();
            anykeys_core::validate(&inner)?;
            for rule in &mut inner.rules {
                if rule.id.starts_with(INTERNAL) {
                    rule.id.insert_str(0, ESCAPE);
                }
            }
            let mut packets = HashMap::new();
            let channel = UnixDatagram::unbound()
                .and_then(|s| {
                    s.set_nonblocking(true)?;
                    Ok(s)
                })
                .ok()
                .zip(paste_socket(std::process::id()))
                .map(|(socket, path)| {
                    let queue = Queue::shared()?;
                    let socket = Arc::new(socket);
                    Ok::<_, io::Error>(Arc::new(move |id: &str, file, span| {
                        socket.connect(&path)?;
                        queue
                            .tx
                            .as_ref()
                            .unwrap()
                            .send(Packet {
                                socket: socket.clone(),
                                id: id.into(),
                                file,
                                span,
                            })
                            .map_err(|_| io::Error::from(io::ErrorKind::BrokenPipe))
                    }) as SendPacket)
                })
                .transpose()
                .map_err(|e| e.to_string())?;

            // Serialize off the input path, including overrides from this adapter.
            let mut single = config;
            let script = single.chatgpt_script.take();
            let rules = std::mem::take(&mut single.rules);
            use std::io::Write;
            let mut file = None;
            let mut offset = 0;
            for (rule, wire) in rules.into_iter().zip(&inner.rules) {
                if !rule.enabled {
                    continue;
                }
                // Bind Python code to the same accepted revision as the shortcut.
                single.chatgpt_script = match rule.action {
                    anykeys_core::RuleAction::Chatgpt => script.clone(),
                    anykeys_core::RuleAction::Paste => None,
                };
                single.rules = vec![rule];
                if file.is_none() {
                    file = Some(snapshot().map_err(|e| e.to_string())?);
                }
                let bytes = serde_json::to_vec(&single).map_err(|e| e.to_string())?;
                file.as_mut()
                    .unwrap()
                    .write_all(&bytes)
                    .map_err(|e| e.to_string())?;
                let len = bytes.len() as u64;
                packets.insert(wire.id.clone(), (offset, len));
                offset += len;
            }
            let marker = applied(std::process::id(), &inner).ok();
            self.inner.apply(inner)?;
            self.active = false;
            self.marker = marker;
            self.channel = channel;
            self.file = file.map(std::sync::Arc::new);
            self.packets = packets;
            Ok(())
        }

        fn handle(&mut self, event: Input<'_>) -> super::Decision<'_> {
            self.mark_active();
            self.inner.handle(event)
        }
    }

    #[test]
    fn speculative_adapter_cannot_authorize_firefox() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("applied");
        let check = |cfg: &Config| Applied::open(&path, cfg).unwrap().lock(libc::F_OFD_GETLK);
        let mut cfg = parse(anykeys_core::DEFAULT.as_bytes()).unwrap();
        cfg.revision = anykeys_core::new_id();
        let mut current = Recognizer::default();
        current.apply(cfg.clone()).unwrap();
        current.marker = Some(Applied::open(&path, &cfg).unwrap());
        current.expire(Instant::now());
        let mut next = Recognizer::default();
        let mut edited = cfg.clone();
        edited.chatgpt_script = Some("edited".into());
        next.apply(edited.clone()).unwrap();
        next.marker = Some(Applied::open(&path, &edited).unwrap());
        assert!(check(&cfg).unwrap());
        assert!(!check(&edited).unwrap());
        drop(current);
        next.handle(Input::Cancel);
        assert!(!check(&cfg).unwrap());
        assert!(check(&edited).unwrap());
        drop(next);
        assert!(!check(&edited).unwrap());
    }

    #[test]
    fn full_socket_defers_packets_in_order() {
        let (sender, receiver) = UnixDatagram::pair().unwrap();
        receiver.set_nonblocking(true).unwrap();
        let socket = Arc::new(sender);
        socket.set_nonblocking(true).unwrap();
        let mut count = 0;
        let e = loop {
            match socket.send(b"x") {
                Ok(_) => count += 1,
                Err(e) => break e,
            }
        };
        assert_eq!(e.kind(), io::ErrorKind::WouldBlock);
        let queue = Queue::shared().unwrap();
        let file = Arc::new(snapshot().unwrap());
        let ids: Vec<_> = (0..64)
            .map(|_| format!("{TICKET}{}", anykeys_core::new_id()))
            .collect();
        for id in &ids {
            queue
                .tx
                .as_ref()
                .unwrap()
                .send(Packet {
                    socket: socket.clone(),
                    id: id.clone(),
                    file: file.clone(),
                    span: (0, 0),
                })
                .unwrap();
        }
        drop(file);
        for _ in 0..count {
            receiver.recv(&mut [0]).unwrap();
        }
        for id in ids {
            let start = Instant::now();
            loop {
                match receive(&receiver) {
                    Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                        assert!(start.elapsed() < Duration::from_secs(2));
                        std::thread::sleep(Duration::from_millis(1));
                    }
                    result => {
                        assert_eq!(result.unwrap().0, id);
                        break;
                    }
                }
            }
        }
    }

    #[test]
    fn chat_ticket_keeps_applied_script_across_failed_and_successful_reloads() {
        let (sender, receiver) = UnixDatagram::pair().unwrap();
        receiver.set_nonblocking(true).unwrap();
        let mut active = Recognizer::default();
        let mut cfg = parse(anykeys_core::DEFAULT.as_bytes()).unwrap();
        cfg.rules[0].action = anykeys_core::RuleAction::Chatgpt;
        cfg.chatgpt_script = Some("accepted".into());
        active.apply(cfg.clone()).unwrap();
        cfg.chatgpt_script = Some("edited".into());
        let mut invalid = cfg.clone();
        invalid.rules[0].sequence.clear();
        assert!(active.apply(invalid).is_err());
        active.channel = Some(Arc::new(move |id, file, span| {
            transport::send(&sender, id, &file, span)
        }));
        use Input::*;
        let now = Instant::now();
        for event in [
            Leader,
            Release("KEY_LEADER"),
            Press("KEY_W"),
            Release("KEY_W"),
            Press("KEY_M"),
        ] {
            active.at(event, now);
        }
        let Decision::Execute(ticket) = active.at(Release("KEY_M"), now) else {
            panic!()
        };
        let expected = ticket.id.to_string();
        active.apply(cfg).unwrap();
        let (key, file) = receive(&receiver).unwrap();
        assert_eq!(key, expected);
        let received = read_snapshot(&file).unwrap();
        assert!(received.rules[0].action == anykeys_core::RuleAction::Chatgpt);
        assert_eq!(received.chatgpt_script.as_deref(), Some("accepted"));
    }

    #[test]
    fn ticket_carries_only_the_selected_adapters_rule() {
        let (sender, receiver) = UnixDatagram::pair().unwrap();
        receiver.set_nonblocking(true).unwrap();
        let mut active = Recognizer::default();
        let mut cfg = parse(anykeys_core::DEFAULT.as_bytes()).unwrap();
        cfg.rules[0].text = "Первая\nВторая\n".repeat(100_000);
        cfg.paste_overrides.insert("kitty".into(), "Ctrl+V".into());
        let mut first = cfg.rules[0].clone();
        first.id = "first".into();
        first.action = anykeys_core::RuleAction::Chatgpt;
        cfg.chatgpt_script = Some("custom".into());
        first.sequence = vec!["KEY_A".into()];
        first.text = "other".into();
        cfg.rules.insert(0, first);
        active.apply(cfg.clone()).unwrap();
        assert_eq!(active.packets.len(), 2);
        assert!(active.packets["example"].0 > 0);
        active.channel = Some(std::sync::Arc::new(move |id, file, span| {
            transport::send(&sender, id, &file, span)
        }));
        cfg.rules[1].text = "conflicting leader".into();
        cfg.paste_overrides.clear();
        let mut deferred = Recognizer::default();
        deferred.apply(cfg).unwrap();
        let now = Instant::now();
        use Input::*;
        let mut recognize = || {
            for event in [
                Leader,
                Release("KEY_LEADER"),
                Press("KEY_W"),
                Release("KEY_W"),
                Press("KEY_M"),
            ] {
                active.at(event, now);
            }
            let Decision::Execute(ticket) = active.at(Release("KEY_M"), now) else {
                panic!()
            };
            ticket
        };
        for _ in 0..512 {
            drop(recognize());
        }
        let ticket = recognize();
        assert_eq!(
            receive(&receiver).err().unwrap().kind(),
            io::ErrorKind::WouldBlock
        );
        let expected = ticket.id.to_string();
        drop(ticket);
        active
            .apply(parse(anykeys_core::DEFAULT.as_bytes()).unwrap())
            .unwrap();
        let (key, file) = receive(&receiver).unwrap();
        assert_eq!(key, expected);
        assert!(key.starts_with(TICKET));
        assert_eq!(read_snapshot(&file).unwrap().rules[0].id, "example");
        let received = read_snapshot(&file).unwrap();
        assert_eq!(received.rules[0].text, "Первая\nВторая\n".repeat(100_000));
        assert!(received.chatgpt_script.is_none());
        assert_eq!(received.paste_overrides["kitty"], "Ctrl+V");
    }
}

// SCM_RIGHTS shares the offset with the sender and every repeated paste.
pub fn read_snapshot(snapshot: &Snapshot) -> io::Result<Config> {
    use std::os::unix::fs::FileExt;
    let Snapshot {
        ref file,
        offset,
        len,
    } = *snapshot;
    let size = file.metadata()?.len();
    if offset.checked_add(len).is_none_or(|end| end > size) {
        return Err(io::ErrorKind::InvalidData.into());
    }
    let mut bytes = vec![0; usize::try_from(len).map_err(io::Error::other)?];
    file.read_exact_at(&mut bytes, offset)?;
    parse(&bytes).map_err(io::Error::other)
}
