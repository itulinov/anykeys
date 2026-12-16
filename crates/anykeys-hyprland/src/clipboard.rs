use std::{
    collections::VecDeque,
    fs::File,
    io::{self, Write},
    os::{
        fd::{AsRawFd, FromRawFd},
        unix::net::UnixStream,
    },
    path::PathBuf,
    sync::{mpsc, Arc},
    time::{Duration, Instant},
};

// A Wayland send event has no indication of what prompted the read.
// Even the focused client may prefetch the selection. Keep the entire
// former read timeout, charging only a replacement for the wait.
pub(super) struct ReplacementGuard<W = UnixStream, R = UnixStream> {
    protected_until: Option<Instant>,
    current: Option<Selection<W, R>>,
}

impl<W, R> Default for ReplacementGuard<W, R> {
    fn default() -> Self {
        Self {
            protected_until: None,
            current: None,
        }
    }
}

impl<W: Write, R: io::Read> ReplacementGuard<W, R> {
    pub(super) fn paste(
        &mut self,
        text: &str,
        target: &super::Window,
        request: String,
        publish: impl FnOnce(Arc<str>, &super::Window) -> io::Result<Selection<W, R>>,
    ) -> io::Result<()> {
        let mut selection = match self.current.take() {
            Some(active) if active.data.as_ref() == text && active.connected() => active,
            _ => {
                self.wait();
                publish(Arc::from(text), target)?
            }
        };
        // One outstanding command at a time. Never reuse a channel after
        // timeout: a late response must not be attributed to the next paste.
        let dispatch = match selection.submit(target, request) {
            Ok(socket) => socket,
            Err(error) => {
                self.protect();
                return Err(error);
            }
        };
        self.current = Some(selection);
        self.finish_dispatch(dispatch)
    }

    fn protect(&mut self) {
        self.protected_until = Some(Instant::now() + Duration::from_secs(3));
    }

    fn finish_dispatch(&mut self, socket: impl io::Read) -> io::Result<()> {
        let reply = super::window::check_reply(socket);
        self.protect();
        reply
    }

    fn wait(&mut self) {
        if let Some(deadline) = self.protected_until.take() {
            std::thread::sleep(deadline.saturating_duration_since(Instant::now()));
        }
    }
}

pub(super) struct Selection<W = UnixStream, R = UnixStream> {
    data: Arc<str>,
    socket: W,
    commands: mpsc::Sender<(super::Window, String, Instant)>,
    result: mpsc::Receiver<io::Result<R>>,
}

impl<W: Write, R> Selection<W, R> {
    fn connected(&self) -> bool {
        matches!(self.result.try_recv(), Err(mpsc::TryRecvError::Empty))
    }

    fn submit(&mut self, target: &super::Window, request: String) -> io::Result<R> {
        self.commands
            .send((target.clone(), request, Instant::now()))
            .map_err(|_| io::ErrorKind::BrokenPipe)?;
        // The clipboard thread is the sole reader. Its sync callback follows
        // all earlier send/cancelled events on this selection's connection.
        request_sync(&mut self.socket)?;
        self.result
            .recv_timeout(Duration::from_secs(3))
            .map_err(channel_error)?
    }
}

fn channel_error(error: mpsc::RecvTimeoutError) -> io::Error {
    match error {
        mpsc::RecvTimeoutError::Disconnected => io::ErrorKind::BrokenPipe.into(),
        mpsc::RecvTimeoutError::Timeout => io::ErrorKind::TimedOut.into(),
    }
}

pub(super) fn publish(data: Arc<str>, window: &super::Window) -> io::Result<Selection> {
    let mut connection = Connection::open()?;
    window.check_focus()?;
    let (ready, result) = mpsc::channel();
    let (commands, incoming) = mpsc::channel();
    let (sent, outcome) = mpsc::channel();
    let selection = Selection {
        data: data.clone(),
        socket: connection.socket.try_clone()?,
        commands,
        result: outcome,
    };
    // The compositor cancels the previous source when this one takes over.
    // Its detached thread serves queued requests until then.
    std::thread::Builder::new()
        .name("clipboard".into())
        .spawn(move || {
            let status = connection.serve(data, &ready, incoming, sent);
            // The cache holds a duplicate fd. Close the protocol connection
            // even if no subsequent paste observes the disconnected channel.
            let _ = connection.socket.shutdown(std::net::Shutdown::Both);
            if let Err(error) = status {
                let _ = ready.send(Err(error));
            }
        })?;
    result.recv().map_err(|_| io::ErrorKind::BrokenPipe)??;
    Ok(selection)
}

fn write_payload(mut file: File, mut bytes: &[u8]) -> io::Result<()> {
    while !bytes.is_empty() {
        match file.write(bytes) {
            Ok(0) => return Err(io::ErrorKind::WriteZero.into()),
            Ok(n) => bytes = &bytes[n..],
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                let mut fd = libc::pollfd {
                    fd: file.as_raw_fd(),
                    events: libc::POLLOUT,
                    revents: 0,
                };
                // SAFETY: fd is a single live pollfd and file owns its descriptor.
                if unsafe { libc::poll(&mut fd, 1, -1) } < 0 {
                    let error = io::Error::last_os_error();
                    if error.kind() != io::ErrorKind::Interrupted {
                        return Err(error);
                    }
                }
            }
            Err(e) => return Err(e),
        }
    }
    Ok(())
}

fn send(file: File, data: Arc<str>) -> io::Result<()> {
    // The fd now pins this exact payload even if the selection changes.
    std::thread::Builder::new()
        .name("clipboard-write".into())
        .spawn(move || {
            if let Err(e) = write_payload(file, data.as_bytes()) {
                eprintln!("AnyKeys: {e}");
            }
        })?;
    Ok(())
}

// Minimal data-control v1 client. Each selection owns a separate connection,
// so object IDs are fixed and closing the socket releases all its objects.
const DISPLAY: u32 = 1;
const REGISTRY: u32 = 2;
const GLOBALS_DONE: u32 = 3;
const SEAT: u32 = 4;
const MANAGER: u32 = 5;
const DEVICE: u32 = 6;
const SOURCE: u32 = 7;
const PUBLISHED: u32 = 8;
const BEFORE_KEY: u32 = 9;

fn request_sync(socket: &mut impl Write) -> io::Result<()> {
    socket.write_all(
        &[
            DISPLAY.to_ne_bytes(),
            (12u32 << 16).to_ne_bytes(),
            BEFORE_KEY.to_ne_bytes(),
        ]
        .concat(),
    )
}

#[derive(Default)]
enum SyncState {
    #[default]
    Waiting,
    Done,
    Draining,
}

impl SyncState {
    fn should_dispatch(
        &mut self,
        id: u32,
        opcode: u16,
        body: &[u8],
        pending: impl FnOnce() -> io::Result<bool>,
    ) -> io::Result<bool> {
        match (id, opcode) {
            (SOURCE, 1) | (DEVICE, 2) => return Err(io::ErrorKind::BrokenPipe.into()),
            (BEFORE_KEY, 0) => *self = Self::Done,
            // Only reuse the callback ID after wl_display.delete_id.
            (DISPLAY, 1) if matches!(self, Self::Done) && body == BEFORE_KEY.to_ne_bytes() => {
                *self = Self::Draining;
            }
            _ => {}
        }
        if matches!(self, Self::Draining) && !pending()? {
            *self = Self::Waiting;
            return Ok(true);
        }
        Ok(false)
    }
}

fn dispatch_checked(
    request: &str,
    started: Instant,
    check_focus: impl FnOnce() -> io::Result<()>,
    connect: impl FnOnce() -> io::Result<UnixStream>,
    pending: impl FnOnce() -> io::Result<bool>,
) -> io::Result<Option<UnixStream>> {
    check_focus()?;
    let mut socket = connect()?;
    // A selection cancellation may have arrived during the Hyprland queries.
    if started.elapsed() >= Duration::from_secs(3) {
        return Err(io::ErrorKind::TimedOut.into());
    }
    if pending()? {
        return Ok(None);
    }
    socket.write_all(request.as_bytes())?;
    Ok(Some(socket))
}

struct Connection {
    socket: UnixStream,
    fds: VecDeque<File>,
}

fn string(value: &str) -> Vec<u8> {
    let mut bytes = ((value.len() + 1) as u32).to_ne_bytes().to_vec();
    bytes.extend(value.as_bytes());
    bytes.push(0);
    bytes.resize(bytes.len().next_multiple_of(4), 0);
    bytes
}

impl Connection {
    fn open() -> io::Result<Self> {
        let mut path = PathBuf::from(
            std::env::var_os("WAYLAND_DISPLAY").unwrap_or_else(|| "wayland-0".into()),
        );
        if !path.is_absolute() {
            path =
                PathBuf::from(std::env::var_os("XDG_RUNTIME_DIR").ok_or(io::ErrorKind::NotFound)?)
                    .join(path);
        }
        let socket = UnixStream::connect(path)?;
        socket.set_read_timeout(Some(Duration::from_secs(3)))?;
        socket.set_write_timeout(Some(Duration::from_secs(3)))?;
        Self::initialize(socket)
    }

    fn initialize(socket: UnixStream) -> io::Result<Self> {
        let mut client = Self {
            socket,
            fds: VecDeque::new(),
        };
        client.request(DISPLAY, 1, &REGISTRY.to_ne_bytes())?;
        client.request(DISPLAY, 0, &GLOBALS_DONE.to_ne_bytes())?;
        let mut seat = false;
        let mut manager = false;
        loop {
            match client.event()? {
                (GLOBALS_DONE, 0, _) => break,
                (REGISTRY, 0, body) if body.len() >= 12 => {
                    let name = &body[8..body.len() - 4];
                    let id = match name.split(|b| *b == 0).next().unwrap_or_default() {
                        b"wl_seat" if !seat => {
                            seat = true;
                            SEAT
                        }
                        b"zwlr_data_control_manager_v1" | b"ext_data_control_manager_v1"
                            if !manager =>
                        {
                            manager = true;
                            MANAGER
                        }
                        _ => continue,
                    };
                    let mut bind = body;
                    bind.truncate(bind.len() - 4);
                    bind.extend(1u32.to_ne_bytes());
                    bind.extend(id.to_ne_bytes());
                    client.request(REGISTRY, 0, &bind)?;
                }
                _ => {}
            }
        }
        if !seat || !manager {
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "Wayland data-control недоступен",
            ));
        }
        Ok(client)
    }

    fn serve(
        &mut self,
        data: Arc<str>,
        ready: &mpsc::Sender<io::Result<()>>,
        incoming: mpsc::Receiver<(super::Window, String, Instant)>,
        sent: mpsc::Sender<io::Result<UnixStream>>,
    ) -> io::Result<()> {
        self.request(
            MANAGER,
            1,
            &[DEVICE.to_ne_bytes(), SEAT.to_ne_bytes()].concat(),
        )?;
        self.request(MANAGER, 0, &SOURCE.to_ne_bytes())?;
        for mime in [
            "text/plain;charset=utf-8",
            "text/plain",
            "UTF8_STRING",
            "TEXT",
            "STRING",
        ] {
            self.request(SOURCE, 0, &string(mime))?;
        }
        self.request(DEVICE, 0, &SOURCE.to_ne_bytes())?;
        self.request(DISPLAY, 0, &PUBLISHED.to_ne_bytes())?;
        let mut sync = SyncState::default();
        let mut deferred = None;
        loop {
            let (id, opcode, body) = self.event()?;
            match (id, opcode) {
                (PUBLISHED, 0) => {
                    self.socket.set_read_timeout(None)?;
                    ready.send(Ok(())).map_err(|_| io::ErrorKind::BrokenPipe)?;
                }
                (SOURCE, 0) => {
                    let file = self.fds.pop_front().ok_or(io::ErrorKind::InvalidData)?;
                    send(file, data.clone())?;
                }
                _ => {}
            }
            if sync.should_dispatch(id, opcode, &body, || self.events_pending())? {
                let (target, request, started) = match deferred.take() {
                    Some(command) => command,
                    None => incoming.try_recv().map_err(|_| io::ErrorKind::BrokenPipe)?,
                };
                let result = dispatch_checked(
                    &request,
                    started,
                    || target.check_focus(),
                    super::window::dispatch_socket,
                    || self.events_pending(),
                );
                match result {
                    Ok(None) => {
                        deferred = Some((target, request, started));
                        sync = SyncState::Draining;
                    }
                    Ok(Some(socket)) => {
                        sent.send(Ok(socket))
                            .map_err(|_| io::ErrorKind::BrokenPipe)?;
                    }
                    Err(error) => {
                        // Earlier pastes may still need this source.
                        let _ = sent.send(Err(error));
                    }
                }
            }
        }
    }

    fn events_pending(&self) -> io::Result<bool> {
        let mut fd = libc::pollfd {
            fd: self.socket.as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        };
        // SAFETY: fd is a single live pollfd.
        match unsafe { libc::poll(&mut fd, 1, 0) } {
            -1 => Err(io::Error::last_os_error()),
            count => Ok(count != 0),
        }
    }

    fn request(&mut self, id: u32, opcode: u16, body: &[u8]) -> io::Result<()> {
        let header = ((body.len() + 8) as u32) << 16 | opcode as u32;
        self.socket
            .write_all(&[&id.to_ne_bytes()[..], &header.to_ne_bytes(), body].concat())
    }

    fn receive(&mut self, mut bytes: &mut [u8]) -> io::Result<()> {
        // SCM_RIGHTS descriptors are ordered independently of event bytes.
        while !bytes.is_empty() {
            let mut control = [0usize; 64];
            let mut iov = libc::iovec {
                iov_base: bytes.as_mut_ptr().cast(),
                iov_len: bytes.len(),
            };
            // SAFETY: all buffers live through recvmsg, control is word-aligned,
            // and each received fd is transferred into exactly one File.
            unsafe {
                let mut msg: libc::msghdr = std::mem::zeroed();
                msg.msg_iov = &mut iov;
                msg.msg_iovlen = 1;
                msg.msg_control = control.as_mut_ptr().cast();
                msg.msg_controllen = std::mem::size_of_val(&control);
                let count = libc::recvmsg(
                    self.socket.as_raw_fd(),
                    &mut msg,
                    libc::MSG_CMSG_CLOEXEC | libc::MSG_WAITALL,
                );
                if count < 0 {
                    return Err(io::Error::last_os_error());
                }
                let mut c = libc::CMSG_FIRSTHDR(&msg);
                while !c.is_null() {
                    if (*c).cmsg_level == libc::SOL_SOCKET && (*c).cmsg_type == libc::SCM_RIGHTS {
                        let n = ((*c).cmsg_len - libc::CMSG_LEN(0) as usize) / 4;
                        for i in 0..n {
                            self.fds.push_back(File::from_raw_fd(
                                *libc::CMSG_DATA(c).cast::<i32>().add(i),
                            ));
                        }
                    }
                    c = libc::CMSG_NXTHDR(&msg, c);
                }
                if count == 0 || msg.msg_flags & libc::MSG_CTRUNC != 0 {
                    return Err(io::ErrorKind::UnexpectedEof.into());
                }
                bytes = &mut bytes[count as usize..];
            }
        }
        Ok(())
    }

    fn event(&mut self) -> io::Result<(u32, u16, Vec<u8>)> {
        let mut id = [0; 4];
        let mut word = [0; 4];
        self.receive(&mut id)?;
        self.receive(&mut word)?;
        let header = [u32::from_ne_bytes(id), u32::from_ne_bytes(word)];
        let size = (header[1] >> 16) as usize;
        if size < 8 || size % 4 != 0 {
            return Err(io::ErrorKind::InvalidData.into());
        }
        let mut body = vec![0; size - 8];
        self.receive(&mut body)?;
        let opcode = header[1] as u16;
        if header[0] == DISPLAY && opcode == 0 {
            return Err(io::Error::other("Wayland protocol error"));
        }
        Ok((header[0], opcode, body))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::fd::OwnedFd;

    #[test]
    fn same_process_prefetch_cannot_release_next_paste() {
        use std::io::Read;

        let mut guard: ReplacementGuard = Default::default();
        guard.finish_dispatch(&b"ok"[..]).unwrap();
        let first: Arc<str> = "Первый\nтекст".into();
        let (replace, next) = mpsc::channel();
        let consumer = std::thread::spawn(move || {
            guard.wait();
            replace.send("Второй").unwrap();
        });

        // Both pipes belong to this process. The selection notification
        // triggers the first read before the shortcut triggers the second.
        for _ in 0..2 {
            let (mut reader, writer) = io::pipe().unwrap();
            send(OwnedFd::from(writer).into(), first.clone()).unwrap();
            let mut saved = String::new();
            reader.read_to_string(&mut saved).unwrap();
            assert_eq!(saved, &*first);
            assert_eq!(
                next.recv_timeout(Duration::from_millis(50)),
                Err(mpsc::RecvTimeoutError::Timeout)
            );
        }
        assert_eq!(next.recv_timeout(Duration::from_secs(4)).unwrap(), "Второй");
        consumer.join().unwrap();
    }

    #[test]
    fn replacement_preserves_in_flight_transfer() {
        use std::io::Read;

        fn start(data: Arc<str>) -> io::PipeReader {
            let (reader, writer) = io::pipe().unwrap();
            send(File::from(OwnedFd::from(writer)), data).unwrap();
            reader
        }

        let original = "Первый текст 🦀\n".repeat(200_000);
        let mut selection: Arc<str> = original.as_str().into();
        let mut slow = start(selection.clone());
        let mut received = vec![0];
        slow.read_exact(&mut received).unwrap();
        let replacement = "Второй\nтекст";
        selection = replacement.into();
        let mut fast = start(selection);
        let mut current = String::new();
        fast.read_to_string(&mut current).unwrap();
        assert_eq!(current, replacement);
        slow.read_to_end(&mut received).unwrap();
        assert_eq!(received, original.as_bytes());
    }

    #[test]
    fn events_during_focus_check_defer_write() {
        use std::io::Read;
        let (socket, mut peer) = UnixStream::pair().unwrap();
        let result = dispatch_checked(
            "paste",
            Instant::now(),
            || Ok(()),
            || Ok(socket),
            || Ok(true),
        )
        .unwrap();
        assert!(result.is_none());
        assert_eq!(peer.read(&mut [0]).unwrap(), 0);
    }

    #[test]
    fn stale_focus_or_lock_after_sync_prevents_dispatch() {
        for reason in [io::ErrorKind::Other, io::ErrorKind::PermissionDenied] {
            let result = dispatch_checked(
                "paste",
                Instant::now(),
                || Err(reason.into()),
                || panic!("stale target reached dispatch socket"),
                || Ok(false),
            );
            assert_eq!(result.unwrap_err().kind(), reason);
        }
    }

    #[test]
    fn cancellation_around_sync_suppresses_ipc_write() {
        for cancellation in [(SOURCE, 1), (DEVICE, 2)] {
            for index in 0..=2 {
                let mut events = vec![(BEFORE_KEY, 0), (DISPLAY, 1)];
                events.insert(index, cancellation);
                let mut sync = SyncState::default();
                for (i, (id, opcode)) in events.into_iter().enumerate() {
                    let result =
                        sync.should_dispatch(id, opcode, &BEFORE_KEY.to_ne_bytes(), || Ok(i < 2));
                    if i == index {
                        assert_eq!(result.unwrap_err().kind(), io::ErrorKind::BrokenPipe);
                        break;
                    }
                    assert!(!result.unwrap());
                }
            }
        }
    }

    #[test]
    fn sync_waits_for_delete_id_and_drains_each_time() {
        let mut sync = SyncState::default();
        for _ in 0..20 {
            assert!(!sync
                .should_dispatch(BEFORE_KEY, 0, &[], || Ok(false))
                .unwrap());
            assert!(!sync
                .should_dispatch(DISPLAY, 1, &PUBLISHED.to_ne_bytes(), || Ok(false))
                .unwrap());
            assert!(!sync
                .should_dispatch(DISPLAY, 1, &BEFORE_KEY.to_ne_bytes(), || Ok(true))
                .unwrap());
            assert!(sync.should_dispatch(SOURCE, 0, &[], || Ok(false)).unwrap());
            assert!(!sync.should_dispatch(SOURCE, 0, &[], || Ok(false)).unwrap());
        }
    }

    #[test]
    fn twenty_pastes_use_one_source_and_twenty_distinct_requests() {
        use std::io::Read;
        let target = super::super::Window::parse(&serde_json::json!({"address":"0xab"})).unwrap();
        let (mut peer, socket) = io::pipe().unwrap();
        let (commands, incoming) = mpsc::channel();
        let (sent, result) = mpsc::channel();
        let mut source = Some(Selection {
            data: "текст".into(),
            socket,
            commands,
            result,
        });
        let worker = std::thread::spawn(move || {
            for i in 0..=20 {
                let mut sync = [0; 12];
                peer.read_exact(&mut sync).unwrap();
                assert_eq!(sync[8..], BEFORE_KEY.to_ne_bytes());
                let (_, request, _) = incoming.recv().unwrap();
                assert_eq!(request, format!("paste {i}"));
                let (dispatch, mut reply) = io::pipe().unwrap();
                reply
                    .write_all(if i == 20 { b"??" } else { b"ok" })
                    .unwrap();
                sent.send(Ok(dispatch)).unwrap();
            }
            assert!(incoming.try_recv().is_err());
        });
        let mut guard = ReplacementGuard::default();
        let start = Instant::now();
        for i in 0..=20 {
            let result = guard.paste("текст", &target, format!("paste {i}"), |_, _| {
                Ok(source.take().expect("unexpected replacement"))
            });
            // Twenty acknowledged requests, then an ambiguous reply with no retry.
            if i == 20 {
                assert_eq!(result.unwrap_err().to_string(), "Hyprland dispatch: ??");
            } else {
                result.unwrap_or_else(|error| panic!("request {i}: {error}"));
            }
        }
        worker.join().unwrap();
        assert!(start.elapsed() < Duration::from_secs(3));
        assert!(!guard.current.as_ref().unwrap().connected());
        assert!(guard.protected_until.unwrap() > Instant::now());
    }

    #[test]
    fn nonblocking_writer_preserves_large_utf8_payload() {
        use std::io::Read;
        let (mut reader, writer) = std::io::pipe().unwrap();
        // SAFETY: writer owns a live pipe descriptor.
        assert_eq!(
            unsafe { libc::fcntl(writer.as_raw_fd(), libc::F_SETFL, libc::O_NONBLOCK) },
            0
        );
        let text: Arc<str> = "Язык 🦀\n".repeat(200_000).into();
        send(File::from(OwnedFd::from(writer)), text.clone()).unwrap();
        let mut received = Vec::new();
        reader.read_to_end(&mut received).unwrap();
        assert_eq!(received.len(), text.len());
        assert_eq!(received, text.as_bytes());
    }
}
