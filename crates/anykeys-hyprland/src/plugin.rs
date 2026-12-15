use super::{physical, ConfigSource, Decision, Input, KeyHandler, Recognizer};
use anykeys_core::{parse, Config, DEFAULT};
use std::{
    collections::HashMap,
    env, fs,
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
    sync::{mpsc, Arc, Mutex},
    thread,
    time::{Duration, Instant},
};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
fn config_path() -> Result<PathBuf> {
    let dir = env::var_os("XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .unwrap_or(PathBuf::from(env::var("HOME")?).join(".config"));
    Ok(dir.join("anykeys/config.json"))
}

type Stamp = (u64, u64, i64, i64);

fn stamp(path: &Path) -> std::io::Result<Option<Stamp>> {
    match fs::metadata(path) {
        Ok(m) => Ok(Some((m.dev(), m.ino(), m.ctime(), m.ctime_nsec()))),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

type Occupied = extern "C" fn(u32, u8) -> bool;
type Reload = std::result::Result<Adapter, ()>;

struct Plugin {
    pending: Arc<Mutex<Option<Reload>>>,
    stop: mpsc::Sender<()>,
    worker: Option<thread::JoinHandle<()>>,
    event_clock: Option<(u32, Instant)>,
    adapter: Adapter,
    deferred: Option<Adapter>,
}

impl Drop for Plugin {
    fn drop(&mut self) {
        // No worker may still be executing plugin code after dlclose.
        let _ = self.stop.send(());
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

impl Plugin {
    fn open(path: PathBuf, occupied: Occupied) -> Result<Self> {
        let mut seen = stamp(&path).ok().flatten();
        let backup = path.with_file_name("last-good.json");
        let mut deferred = None;
        let primary = Self::load(&path).and_then(|adapter| {
            if adapter.conflicts(occupied) {
                deferred = Some(adapter);
                return Err("leader already bound in Hyprland".into());
            }
            Ok(adapter)
        });
        let adapter = match primary {
            Ok(adapter) => adapter,
            Err(primary) => {
                let (fallback, saved) = match Self::load(&backup) {
                    Ok(adapter) => (adapter, true),
                    Err(_) if !path.try_exists()? && !backup.try_exists()? => {
                        (Adapter::new(parse(DEFAULT.as_bytes())?)?, false)
                    }
                    Err(err) => {
                        return Err(format!("config.json: {primary}, last-good.json: {err}").into())
                    }
                };
                if fallback.conflicts(occupied) {
                    return Err(format!(
                        "config.json: {primary}, fallback leader already bound in Hyprland"
                    )
                    .into());
                }
                if saved {
                    eprintln!("AnyKeys: config.json: {primary}, using last-good.json");
                }
                fallback
            }
        };
        let pending = Arc::new(Mutex::new(None));
        let updates = Arc::clone(&pending);
        let (stop, shutdown) = mpsc::channel();
        let worker = thread::Builder::new()
            .name("anykeys-config".into())
            .spawn(move || {
                while let Err(mpsc::RecvTimeoutError::Timeout) =
                    shutdown.recv_timeout(Duration::from_millis(50))
                {
                    let Ok(current) = stamp(&path) else { continue };
                    if current == seen {
                        continue;
                    }
                    seen = current;
                    let next = Self::load(&path).map_err(|err| eprintln!("AnyKeys: {err}"));
                    *updates.lock().unwrap() = Some(next);
                }
            })?;
        Ok(Self {
            pending,
            stop,
            worker: Some(worker),
            event_clock: None,
            deferred,
            adapter,
        })
    }

    fn load(path: &Path) -> Result<Adapter> {
        Adapter::new(path.load()?)
    }

    // Never wait for filesystem I/O or parsing in the keyboard callback.
    fn refresh(&mut self, occupied: Occupied) {
        let Ok(mut slot) = self.pending.try_lock() else {
            return;
        };
        let update = slot.take();
        drop(slot);
        let fresh = update.is_some();
        if let Some(update) = update {
            self.adapter.keys.handle(Input::Cancel);
            self.deferred = update.ok();
        }
        // A temporary submap can reserve the leader until the next key event.
        let Some(next) = &self.deferred else {
            return;
        };
        if next.conflicts(occupied) {
            if fresh {
                eprintln!("AnyKeys: leader already bound in Hyprland, deferring configuration");
            }
            return;
        }
        let mut next = self.deferred.take().unwrap();
        next.physical_mods = self.adapter.physical_mods;
        next.swallowed = std::mem::take(&mut self.adapter.swallowed);
        self.adapter = next;
    }
}

enum LayoutWait {
    Pressed(u32),
    Released,
}

struct SwallowedKey {
    end: Instant,
    release_only: bool,
}

// Owned exclusively by the compositor's event loop.
struct Adapter {
    keys: Recognizer,
    leader: u32,
    mods: u8,
    physical_mods: [u8; 2],
    held_mods: u8,
    extra_mods: [u8; 2],
    layout_candidate: bool,
    awaiting_layout: Option<LayoutWait>,
    swallowed: HashMap<u32, SwallowedKey>,
}

// XKB Lock (Caps Lock) and Mod2 (Num Lock).
const LOCK_MODS: u8 = (1 << 1) | (1 << 4);

impl Adapter {
    fn conflicts(&self, occupied: Occupied) -> bool {
        self.keys.has_active_rules() && occupied(self.leader, self.mods)
    }

    fn new(cfg: Config) -> Result<Self> {
        let mut keys = Recognizer::default();
        keys.apply(cfg.clone())?;
        let mut parts = cfg.leader.rsplit('+');
        let leader = match parts.next().unwrap()[1..].parse::<u32>()? {
            n @ 1..=10 => 58 + n,
            n => 76 + n,
        };
        // Input::eKeyboardModifiers, ignoring Caps Lock and Num Lock.
        let mods = parts.fold(0, |mask, part| {
            mask | match part {
                "Shift" => 1,
                "Ctrl" => 4,
                "Alt" => 8,
                "Super" => 64,
                _ => unreachable!(),
            }
        });
        Ok(Self {
            keys,
            leader,
            mods,
            physical_mods: [0; 2],
            held_mods: 0,
            extra_mods: [0; 2],
            layout_candidate: false,
            awaiting_layout: None,
            swallowed: HashMap::new(),
        })
    }

    #[cfg(test)]
    fn key(&mut self, code: u32, down: bool, mods: u8, emit: impl FnOnce(&str)) -> bool {
        self.key_at(code, down, mods, Instant::now(), emit)
    }

    fn key_at(
        &mut self,
        code: u32,
        down: bool,
        mods: u8,
        now: Instant,
        emit: impl FnOnce(&str),
    ) -> bool {
        self.swallowed.retain(|_, key| now < key.end);
        // Track both sides even before the leader. Hyprland combines them in mods.
        let (side, modifier) = match code {
            42 => (0, 1),
            54 => (1, 1),
            29 => (0, 4),
            97 => (1, 4),
            56 => (0, 8),
            100 => (1, 8),
            125 => (0, 64),
            126 => (1, 64),
            _ => (0, 0),
        };
        let was_held = self.physical_mods[side] & modifier != 0;
        // Hyprland runs release bindings after our callback. Give the matching
        // release its own chance to signal a change, but never a new shortcut.
        match self.awaiting_layout.take() {
            Some(LayoutWait::Pressed(key)) if !down && code == key => {
                self.awaiting_layout = Some(LayoutWait::Released);
            }
            // The binding key can be released after its modifiers.
            Some(wait @ LayoutWait::Pressed(_)) if !down && was_held => {
                self.awaiting_layout = Some(wait);
            }
            // Paired releases still update the recognizer below.
            Some(wait) if !down && self.swallowed.contains_key(&code) => {
                self.awaiting_layout = Some(wait);
            }
            Some(_) => {
                self.keys.at(Input::Cancel, now);
            }
            None => {}
        }
        self.keys.expire(now);
        let hard = self.keys.hard_deadline();
        let active = hard.is_some();
        // After cancellation only paired releases belong to the old capture.
        if down
            && (!active
                || self
                    .swallowed
                    .get(&code)
                    .is_some_and(|key| key.release_only))
        {
            self.swallowed.remove(&code);
        }
        if modifier != 0 {
            if down {
                self.physical_mods[side] |= modifier;
            } else {
                self.physical_mods[side] &= !modifier;
            }
        }
        if active && modifier != 0 {
            // Let Hyprland resolve the user's layout binding. Only its
            // layout signal confirms that this was a switch.
            if down {
                if !was_held {
                    self.extra_mods[side] |= modifier;
                    self.layout_candidate = true;
                }
                self.held_mods |= modifier;
                self.keys.hold_modifiers();
            } else {
                self.extra_mods[side] &= !modifier;
                if self.physical_mods[1 - side] & modifier == 0 {
                    self.held_mods &= !modifier;
                }
                if self.layout_candidate && self.extra_mods == [0; 2] {
                    self.awaiting_layout.get_or_insert(LayoutWait::Released);
                }
                if self.held_mods == 0 {
                    if let Decision::Execute(rule) =
                        self.keys.at(Input::Release("KEY_MODIFIERS"), now)
                    {
                        if self.awaiting_layout.is_none() {
                            emit(&rule.id);
                        }
                    }
                }
            }
            return false;
        }
        if modifier != 0 {
            return false;
        }
        // Escape takes priority over any possible layout shortcut.
        if active && down && code == 1 {
            self.keys.at(Input::Cancel, now);
            self.swallowed.insert(
                code,
                SwallowedKey {
                    end: hard.unwrap(),
                    release_only: true,
                },
            );
            return true;
        }
        if active
            && down
            && !self.swallowed.contains_key(&code)
            && (self.extra_mods != [0; 2]
                || mods & !LOCK_MODS & !self.held_mods != 0
                || (self.held_mods != 0 && physical(code).is_none()))
        {
            // A binding such as Super+Space also needs its non-modifier
            // key delivered to Hyprland before it can signal a layout change.
            if self.held_mods != 0 {
                self.awaiting_layout = Some(LayoutWait::Pressed(code));
            } else {
                self.keys.handle(Input::Cancel);
            }
            return false;
        }
        let name;
        let event = if !down {
            // Pass releases of keys held before activation to their original client.
            if self.swallowed.remove(&code).is_none() {
                return false;
            }
            name = physical(code);
            Input::Release(if code == self.leader {
                "KEY_LEADER"
            } else {
                name.as_deref().unwrap_or("KEY_UNKNOWN")
            })
        } else if self.swallowed.contains_key(&code) {
            return true;
        } else if !active {
            if code != self.leader || mods & !LOCK_MODS != self.mods {
                return false;
            }
            // Keep late releases paired without treating fresh presses as repeats.
            for key in self.swallowed.values_mut() {
                key.release_only = true;
            }
            self.held_mods = self.mods;
            self.extra_mods = [0; 2];
            self.layout_candidate = false;
            Input::Leader
        } else {
            name = physical(code);
            // Any key outside the current prefix can be a Hyprland binding.
            // Pass it through so the compositor can confirm a layout switch.
            if code != self.leader && !name.as_deref().is_some_and(|key| self.keys.accepts(key)) {
                self.awaiting_layout = Some(LayoutWait::Pressed(code));
                return false;
            }
            Input::Press(name.as_deref().unwrap_or("KEY_UNKNOWN"))
        };
        match self.keys.at(event, now) {
            Decision::PassThrough => return !down,
            Decision::Execute(rule) => {
                if self.awaiting_layout.is_none() {
                    emit(&rule.id);
                }
            }
            Decision::Consume if down && code == self.leader && self.mods != 0 => {
                self.keys.hold_modifiers()
            }
            Decision::Consume => (),
        }
        if down {
            // An invalid press can cancel capture while still consuming the key.
            if let Some(end) = hard.or_else(|| self.keys.hard_deadline()) {
                self.swallowed.insert(
                    code,
                    SwallowedKey {
                        end,
                        release_only: false,
                    },
                );
            }
        }
        true
    }
}

#[no_mangle]
extern "C" fn anykeys_init(occupied: Occupied) -> *mut Plugin {
    match config_path().and_then(|path| Plugin::open(path, occupied)) {
        Ok(adapter) => Box::into_raw(Box::new(adapter)),
        Err(err) => {
            eprintln!("AnyKeys: {err}");
            std::ptr::null_mut()
        }
    }
}

#[no_mangle]
unsafe extern "C" fn anykeys_key(
    plugin: &mut Plugin,
    time_ms: u32,
    code: u32,
    down: bool,
    mods: u8,
    occupied: Occupied,
    emit: extern "C" fn(*const u8, usize),
) -> bool {
    // Anchor once, then advance only by keyboard timestamps, even when
    // callbacks run back-to-back. Hyprland's millisecond counter wraps.
    let now = match plugin.event_clock {
        Some((last, instant)) => instant + Duration::from_millis(time_ms.wrapping_sub(last) as u64),
        None => Instant::now(),
    };
    plugin.event_clock = Some((time_ms, now));
    plugin.refresh(occupied);
    // Hyprland bindings can change independently of the AnyKeys file.
    if down
        && code == plugin.adapter.leader
        && mods & !LOCK_MODS == plugin.adapter.mods
        && plugin.adapter.keys.has_active_rules()
        && occupied(code, plugin.adapter.mods)
    {
        plugin.adapter.keys.handle(Input::Cancel);
        plugin.adapter.swallowed.remove(&code);
        return false;
    }
    plugin.adapter.key_at(code, down, mods, now, |id| {
        let json = serde_json::to_string(id).unwrap();
        emit(json.as_ptr(), json.len());
    })
}

#[no_mangle]
extern "C" fn anykeys_waiting_layout(plugin: &Plugin) -> bool {
    plugin.adapter.layout_candidate || plugin.adapter.awaiting_layout.is_some()
}

#[no_mangle]
extern "C" fn anykeys_layout(plugin: &mut Plugin) {
    plugin.adapter.layout_candidate = false;
    plugin.adapter.awaiting_layout = None;
}

#[no_mangle]
extern "C" fn anykeys_layout_idle(plugin: &mut Plugin) {
    // A held key may still switch layouts on release.
    if matches!(plugin.adapter.awaiting_layout, Some(LayoutWait::Released)) {
        anykeys_cancel(plugin);
    }
}

#[no_mangle]
extern "C" fn anykeys_pointer_press(plugin: &mut Plugin) {
    anykeys_cancel(plugin);
}

#[no_mangle]
extern "C" fn anykeys_lock(plugin: &mut Plugin) {
    anykeys_cancel(plugin);
    // Key releases while locked are invisible to the adapter.
    plugin.adapter.swallowed.clear();
    plugin.adapter.physical_mods = [0; 2];
}

#[no_mangle]
extern "C" fn anykeys_cancel(plugin: &mut Plugin) {
    // Focus changes still deliver paired releases until the original deadline.
    plugin.adapter.keys.handle(Input::Cancel);
    plugin.adapter.awaiting_layout = None;
    plugin.adapter.layout_candidate = false;
}

#[no_mangle]
unsafe extern "C" fn anykeys_free(adapter: *mut Plugin) {
    drop(Box::from_raw(adapter));
}

#[cfg(test)]
mod tests {
    use super::*;

    extern "C" fn free_binding(_: u32, _: u8) -> bool {
        false
    }

    #[test]
    fn startup_defers_occupied_leader_and_uses_saved_rules() {
        extern "C" fn occupied(code: u32, mods: u8) -> bool {
            (code, mods) == (67, 0)
        }
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("config.json");
        let mut cfg = parse(DEFAULT.as_bytes()).unwrap();
        cfg.leader = "F9".into();
        cfg.rules[0].sequence[1] = "KEY_A".into();
        fs::write(&path, serde_json::to_vec(&cfg).unwrap()).unwrap();
        fs::write(dir.path().join("last-good.json"), DEFAULT).unwrap();
        let mut plugin = Plugin::open(path, occupied).unwrap();
        let mut matched = false;
        for code in [67, 66, 17, 50] {
            for down in [true, false] {
                plugin.refresh(occupied);
                assert_eq!(
                    plugin.adapter.key(code, down, 0, |_| matched = true),
                    code != 67
                );
            }
        }
        assert!(matched);
        plugin.refresh(free_binding);
        assert_eq!(plugin.adapter.leader, 67);
    }

    fn wait_for_reload(plugin: &Plugin) {
        let start = Instant::now();
        while plugin.pending.lock().unwrap().is_none() {
            assert!(start.elapsed() < Duration::from_secs(3));
            thread::sleep(Duration::from_millis(5));
        }
    }

    #[test]
    fn external_layout_change_cannot_confirm_tab() {
        let dir = tempfile::tempdir().unwrap();
        let mut plugin = Plugin::open(dir.path().join("config.json"), free_binding).unwrap();
        for code in [66, 17, 15] {
            for down in [true, false] {
                assert_eq!(
                    plugin.adapter.key(code, down, 0, |_| unreachable!()),
                    code != 15
                );
            }
        }
        anykeys_layout_idle(&mut plugin);
        anykeys_layout(&mut plugin);
        for down in [true, false] {
            assert!(!plugin.adapter.key(50, down, 0, |_| unreachable!()));
        }
    }

    #[test]
    fn unknown_key_cancels_held_final_key() {
        let dir = tempfile::tempdir().unwrap();
        let mut plugin = Plugin::open(dir.path().join("config.json"), free_binding).unwrap();
        let unexpected = |_: &str| panic!("unexpected match");
        for code in [66, 17] {
            assert!(plugin.adapter.key(code, true, 0, unexpected));
            assert!(plugin.adapter.key(code, false, 0, unexpected));
        }
        assert!(plugin.adapter.key(50, true, 0, unexpected));
        assert!(!plugin.adapter.key(15, true, 0, unexpected));
        assert!(plugin.adapter.key(50, false, 0, unexpected));
        assert!(!plugin.adapter.key(15, false, 0, unexpected));
        assert!(!plugin.adapter.key(17, true, 0, unexpected));
    }

    #[test]
    fn layout_binding_on_space_release() {
        let dir = tempfile::tempdir().unwrap();
        for super_first in [false, true] {
            for (confirmed, hold_w) in [(false, false), (true, false), (false, true), (true, true)]
            {
                let mut plugin =
                    Plugin::open(dir.path().join("config.json"), free_binding).unwrap();
                let unexpected = |_: &str| panic!("unexpected match");
                assert!(plugin.adapter.key(66, true, 0, unexpected));
                assert!(plugin.adapter.key(66, false, 0, unexpected));
                assert!(plugin.adapter.key(17, true, 0, unexpected));
                if !hold_w {
                    assert!(plugin.adapter.key(17, false, 0, unexpected));
                }
                assert!(!plugin.adapter.key(125, true, 0, unexpected));
                assert!(!plugin.adapter.key(57, true, 64, unexpected));
                if hold_w {
                    assert!(plugin.adapter.key(17, false, 64, unexpected));
                    assert!(!plugin.adapter.swallowed.contains_key(&17));
                }
                if super_first {
                    assert!(!plugin.adapter.key(125, false, 64, unexpected));
                }
                let mods = if super_first { 0 } else { 64 };
                assert!(!plugin.adapter.key(57, false, mods, unexpected));
                if confirmed {
                    anykeys_layout(&mut plugin);
                }
                if !super_first {
                    assert!(!plugin.adapter.key(125, false, 64, unexpected));
                }
                let mut matched = false;
                for down in [true, false] {
                    assert_eq!(
                        plugin
                            .adapter
                            .key(50, down, 0, |id| matched = id == "example"),
                        confirmed
                    );
                }
                assert_eq!(matched, confirmed);
            }
        }
    }

    #[test]
    fn layout_signal_only_confirms_the_current_shortcut() {
        let dir = tempfile::tempdir().unwrap();
        for ordinary in [true, false] {
            let mut plugin = Plugin::open(dir.path().join("config.json"), free_binding).unwrap();
            let unexpected = |_: &str| panic!("unexpected match");
            for code in [66, 17] {
                for down in [true, false] {
                    assert!(plugin.adapter.key(code, down, 0, unexpected));
                }
            }
            assert!(!plugin.adapter.key(29, true, 0, unexpected));
            if ordinary {
                assert!(!plugin.adapter.key(46, true, 4, unexpected)); // Ctrl+C
                assert!(!plugin.adapter.key(46, false, 4, unexpected));
            }
            let switch = if ordinary { 42 } else { 57 }; // Shift or Space
            assert!(!plugin.adapter.key(switch, true, 4, unexpected));
            anykeys_layout(&mut plugin);
            assert!(!plugin.adapter.key(switch, false, 4, unexpected));
            assert!(!plugin.adapter.key(29, false, 4, unexpected));
            let mut matched = false;
            for down in [true, false] {
                assert_eq!(
                    plugin.adapter.key(50, down, 0, |_| matched = true),
                    !ordinary
                );
            }
            assert_eq!(matched, !ordinary);
        }
    }

    #[test]
    fn unconfirmed_shift_release_restores_ctrl_w_while_leader_ctrl_is_held() {
        let mut cfg = parse(DEFAULT.as_bytes()).unwrap();
        cfg.leader = "Ctrl+F8".into();
        let mut adapter = Adapter::new(cfg).unwrap();
        let mut send = |code, down, mods| adapter.key(code, down, mods, |_| unreachable!());
        assert!(!send(29, true, 0));
        assert!(send(66, true, 4));
        assert!(send(66, false, 4));
        assert!(!send(42, true, 4));
        assert!(!send(42, false, 5));
        assert!(!send(17, true, 4));
        assert!(!send(17, false, 4));
        assert!(!send(29, false, 4));
    }

    #[test]
    fn layout_switch_with_held_leader_ctrl_needs_confirmation() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("config.json");
        let mut cfg = parse(DEFAULT.as_bytes()).unwrap();
        cfg.leader = "Ctrl+F8".into();
        fs::write(&path, serde_json::to_vec(&cfg).unwrap()).unwrap();
        for confirmed in [false, true] {
            let mut plugin = Plugin::open(path.clone(), free_binding).unwrap();
            let unexpected = |_: &str| panic!("unexpected match");
            assert!(!plugin.adapter.key(29, true, 0, unexpected));
            for code in [66, 17] {
                for down in [true, false] {
                    assert!(plugin.adapter.key(code, down, 4, unexpected));
                }
            }
            assert!(!plugin.adapter.key(57, true, 4, unexpected));
            if confirmed {
                anykeys_layout(&mut plugin);
            }
            assert!(!plugin.adapter.key(57, false, 4, unexpected));
            assert!(!plugin.adapter.key(29, false, 4, unexpected));
            let mut matched = false;
            for down in [true, false] {
                assert_eq!(
                    plugin.adapter.key(50, down, 0, |_| matched = true),
                    confirmed
                );
            }
            assert_eq!(matched, confirmed);
        }
    }

    #[test]
    fn disabled_reload_ignores_occupied_leader() {
        extern "C" fn occupied(_: u32, _: u8) -> bool {
            true
        }
        let dir = tempfile::tempdir().unwrap();
        for enabled in [false, true] {
            let mut plugin = Plugin::open(dir.path().join("config.json"), free_binding).unwrap();
            assert!(plugin.adapter.key(66, true, 0, |_| unreachable!()));
            let mut cfg = parse(DEFAULT.as_bytes()).unwrap();
            cfg.leader = "F9".into();
            cfg.enabled = enabled;
            if enabled {
                for rule in &mut cfg.rules {
                    rule.enabled = false;
                }
            }
            *plugin.pending.lock().unwrap() = Some(Ok(Adapter::new(cfg).unwrap()));
            plugin.refresh(occupied);
            assert!(plugin.adapter.key(66, false, 0, |_| unreachable!()));
            for code in [66, 67] {
                assert!(!plugin.adapter.key(code, true, 0, |_| unreachable!()));
            }
        }
    }

    #[test]
    fn standalone_layout_key_requires_confirmation() {
        let dir = tempfile::tempdir().unwrap();
        // Menu, Caps Lock, F7 and an unbound letter (A).
        for key in [127, 58, 65, 30] {
            for switched in [false, true] {
                let mut plugin =
                    Plugin::open(dir.path().join("config.json"), free_binding).unwrap();
                let unexpected = |_: &str| panic!("unexpected match");
                for code in [66, 17] {
                    for down in [true, false] {
                        assert!(plugin.adapter.key(code, down, 0, unexpected));
                    }
                }

                assert!(!plugin.adapter.key(key, true, 0, unexpected));
                if switched {
                    anykeys_layout(&mut plugin);
                }
                assert!(!plugin.adapter.key(key, false, 0, unexpected));
                let mut matched = false;
                for down in [true, false] {
                    assert_eq!(
                        plugin.adapter.key(50, down, 0, |_| matched = true),
                        switched
                    );
                }
                assert_eq!(matched, switched);
            }
        }
    }
    #[test]
    fn mod3_and_mod5_pass_through_on_leader_and_sequence_keys() {
        for modifier in [0x20, 0x80] {
            let mut adapter = Adapter::new(parse(DEFAULT.as_bytes()).unwrap()).unwrap();
            for down in [true, false] {
                assert!(!adapter.key(66, down, modifier, |_| unreachable!()));
            }
            assert!(!adapter.key(17, true, 0, |_| unreachable!()));
            assert!(!adapter.key(17, false, 0, |_| unreachable!()));
            for down in [true, false] {
                assert!(adapter.key(66, down, 0, |_| unreachable!()));
            }
            assert!(!adapter.key(17, true, modifier, |_| unreachable!()));
            assert!(!adapter.key(50, true, 0, |_| unreachable!()));
        }
    }

    #[test]
    fn caps_and_num_lock_allow_sequence() {
        let mut adapter = Adapter::new(parse(DEFAULT.as_bytes()).unwrap()).unwrap();
        let mut matched = false;
        for code in [66, 17, 50] {
            for down in [true, false] {
                assert!(adapter.key(code, down, 0x12, |id| matched = id == "example"));
            }
        }
        assert!(matched);
    }

    #[test]
    fn opposite_modifier_after_leader_requires_layout_confirmation() {
        for (leader, first, second, mask) in [
            ("Ctrl+F8", 29, 97, 4),
            ("Shift+F8", 54, 42, 1),
            ("Alt+F8", 56, 100, 8),
            ("Super+F8", 126, 125, 64),
        ] {
            for release in [false, true] {
                let mut cfg = parse(DEFAULT.as_bytes()).unwrap();
                cfg.leader = leader.into();
                let mut adapter = Adapter::new(cfg).unwrap();
                let mut send = |code, down, mods| {
                    adapter.key(code, down, mods, |_| panic!("unexpected match"))
                };
                assert!(!send(first, true, 0));
                assert!(send(66, true, mask));
                assert!(send(66, false, mask));
                assert!(!send(second, true, mask));
                if release {
                    assert!(!send(second, false, mask));
                }
                for code in [17, 50] {
                    assert!(!send(code, true, mask));
                    assert!(!send(code, false, mask));
                }
            }
        }
    }

    #[test]
    fn occupied_reload_preserves_previous_leader_and_rules() {
        extern "C" fn occupied(code: u32, mods: u8) -> bool {
            (code, mods) == (67, 4)
        }
        let dir = tempfile::tempdir().unwrap();
        let mut plugin = Plugin::open(dir.path().join("config.json"), free_binding).unwrap();
        let mut cfg = parse(DEFAULT.as_bytes()).unwrap();
        cfg.leader = "Ctrl+F9".into();
        cfg.rules[0].sequence[1] = "KEY_A".into();
        *plugin.pending.lock().unwrap() = Some(Ok(Adapter::new(cfg).unwrap()));
        plugin.refresh(occupied);
        let mut matched = false;
        for code in [66, 17, 50] {
            for down in [true, false] {
                plugin.refresh(occupied);
                assert!(plugin.adapter.key(code, down, 0, |_| matched = true));
            }
        }
        assert!(matched);

        extern "C" fn free(_: u32, _: u8) -> bool {
            false
        }
        plugin.refresh(free);
        let mut matched = false;
        for (code, mods) in [(67, 4), (17, 0), (30, 0)] {
            if code == 17 {
                assert!(!plugin.adapter.key(29, false, 4, |_| unreachable!()));
            }
            for down in [true, false] {
                assert!(plugin.adapter.key(code, down, mods, |_| matched = true));
            }
        }
        assert!(matched);
    }

    #[test]
    fn modified_escape_cancels_before_layout_signal() {
        let dir = tempfile::tempdir().unwrap();
        let mut plugin = Plugin::open(dir.path().join("config.json"), free_binding).unwrap();
        let unexpected = |_: &str| panic!("unexpected match");
        for code in [66, 17] {
            for down in [true, false] {
                assert!(plugin.adapter.key(code, down, 0, unexpected));
            }
        }
        assert!(!plugin.adapter.key(29, true, 0, unexpected));
        assert!(plugin.adapter.key(1, true, 4, unexpected));
        assert!(plugin.adapter.keys.deadline().is_none());
        anykeys_layout(&mut plugin);
        assert!(plugin.adapter.key(1, false, 4, unexpected));
        assert!(!plugin.adapter.key(29, false, 4, unexpected));
        assert!(!plugin.adapter.key(50, true, 0, unexpected));
    }

    #[test]
    fn startup_recovers_saved_leader_and_sequence() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("config.json");
        let backup = dir.path().join("last-good.json");
        let mut cfg = parse(DEFAULT.as_bytes()).unwrap();
        cfg.leader = "F9".into();
        cfg.rules[0].sequence[1] = "KEY_A".into();
        fs::write(&backup, serde_json::to_vec(&cfg).unwrap()).unwrap();

        for primary in [None, Some("{")] {
            if let Some(data) = primary {
                fs::write(&path, data).unwrap();
            }
            let mut plugin = Plugin::open(path.clone(), free_binding).unwrap();
            let mut matches = Vec::new();
            for code in [67, 17, 30] {
                for down in [true, false] {
                    assert!(plugin
                        .adapter
                        .key(code, down, 0, |id| matches.push(id.to_owned())));
                }
            }
            assert_eq!(matches, ["example"]);
        }
        fs::write(&path, DEFAULT).unwrap();
        assert_eq!(
            Plugin::open(path.clone(), free_binding)
                .unwrap()
                .adapter
                .leader,
            66
        );
        fs::write(&path, "{").unwrap();
        fs::write(&backup, "{").unwrap();
        assert!(Plugin::open(path, free_binding).is_err());
    }

    #[test]
    fn live_reload_cancels_capture_and_keeps_last_valid_bindings() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("config.json");
        let save = |bytes: &[u8]| {
            let tmp = dir.path().join("new");
            fs::write(&tmp, bytes).unwrap();
            fs::rename(tmp, &path).unwrap();
        };
        let mut plugin = Plugin::open(path.clone(), free_binding).unwrap();

        extern "C" fn ignore(_: *const u8, _: usize) {}
        let tap = |plugin: &mut Plugin, code, expected| {
            for down in [true, false] {
                assert_eq!(
                    unsafe { anykeys_key(plugin, 0, code, down, 0, free_binding, ignore) },
                    expected
                );
            }
        };
        tap(&mut plugin, 66, true);
        tap(&mut plugin, 17, true);
        let mut cfg = parse(DEFAULT.as_bytes()).unwrap();
        cfg.leader = "F9".into();
        cfg.rules[0].sequence[1] = "KEY_A".into();
        save(&serde_json::to_vec(&cfg).unwrap());
        wait_for_reload(&plugin);
        tap(&mut plugin, 50, false);
        tap(&mut plugin, 66, false);
        tap(&mut plugin, 67, true);
        tap(&mut plugin, 17, true);
        assert!(std::process::Command::new("mkfifo")
            .arg(dir.path().join("pipe"))
            .status()
            .unwrap()
            .success());
        fs::rename(dir.path().join("pipe"), &path).unwrap();
        wait_for_reload(&plugin);
        tap(&mut plugin, 30, false);
        tap(&mut plugin, 67, true);
        tap(&mut plugin, 17, true);
        save(b"{");
        wait_for_reload(&plugin);
        tap(&mut plugin, 30, false);
        tap(&mut plugin, 67, true);
        tap(&mut plugin, 17, true);
        cfg.rules[0].enabled = false;
        save(&serde_json::to_vec(&cfg).unwrap());
        wait_for_reload(&plugin);
        tap(&mut plugin, 30, false);
        tap(&mut plugin, 67, false);
        fs::remove_file(&path).unwrap();
        wait_for_reload(&plugin);
        tap(&mut plugin, 66, false);
        tap(&mut plugin, 67, false);
        save(DEFAULT.as_bytes());
        wait_for_reload(&plugin);
        tap(&mut plugin, 66, true);
    }

    #[test]
    fn cancelled_capture_only_pairs_releases_until_original_limit() {
        let mut adapter = Adapter::new(parse(DEFAULT.as_bytes()).unwrap()).unwrap();
        let start = Instant::now();
        let mut send = |code, down, seconds| {
            adapter.key_at(
                code,
                down,
                0,
                start + std::time::Duration::from_secs(seconds),
                |_| panic!("unexpected match"),
            )
        };
        assert!(send(66, true, 0));
        assert!(send(66, false, 8));
        assert!(send(17, true, 9));
        assert!(send(1, true, 9));
        assert!(send(1, false, 9));
        assert!(!send(17, false, 10));
    }

    #[test]
    fn lost_release_does_not_block_next_capture() {
        for cancel in [false, true] {
            let mut adapter = Adapter::new(parse(DEFAULT.as_bytes()).unwrap()).unwrap();
            let start = Instant::now();
            let mut send = |code, down| {
                assert!(adapter.key_at(code, down, 0, start, |_| panic!("unexpected match")));
            };
            send(66, true);
            send(66, false);
            send(17, true); // W release lost
            let next = if cancel {
                send(1, true);
                send(1, false);
                start
            } else {
                start + std::time::Duration::from_secs(3)
            };
            let mut matches = 0;
            for code in [66, 17, 50] {
                for down in [true, false] {
                    assert!(adapter.key_at(code, down, 0, next, |_| matches += 1));
                }
            }
            assert_eq!(matches, 1);
        }
    }

    #[test]
    fn lost_release_does_not_block_ordinary_input() {
        for cancel in [false, true] {
            let mut adapter = Adapter::new(parse(DEFAULT.as_bytes()).unwrap()).unwrap();
            let start = Instant::now();
            let mut send = |code, down, now| {
                adapter.key_at(code, down, 0, now, |_| panic!("unexpected match"))
            };
            assert!(send(66, true, start));
            assert!(send(66, false, start));
            assert!(send(17, true, start));
            if cancel {
                assert!(send(1, true, start));
                assert!(send(1, false, start));
            }
            let later = start + std::time::Duration::from_secs(10);
            assert!(!send(17, true, later));
            assert!(!send(17, false, later));
        }
    }

    #[test]
    fn repressed_leader_modifier_starts_an_ordinary_shortcut() {
        for (leader, code, mask) in [("Shift+F8", 42, 1), ("Alt+F8", 56, 8)] {
            let mut cfg = parse(DEFAULT.as_bytes()).unwrap();
            cfg.leader = leader.into();
            let mut adapter = Adapter::new(cfg).unwrap();
            let mut send =
                |code, down, mods| adapter.key(code, down, mods, |_| panic!("unexpected match"));
            assert!(send(66, true, mask));
            assert!(send(66, false, mask));
            assert!(!send(code, false, mask));
            assert!(!send(code, true, 0));
            assert!(!send(17, true, mask));
            assert!(!send(17, false, mask));
            assert!(!send(code, false, mask));
            assert!(!send(50, true, 0));
        }
    }

    #[test]
    fn ordinary_modifiers_cancel_and_restore_shortcuts() {
        for (code, mask) in [(29, 4), (97, 4), (125, 64), (42, 1), (56, 8)] {
            let mut adapter = Adapter::new(parse(DEFAULT.as_bytes()).unwrap()).unwrap();
            let mut send =
                |code, down, mods| adapter.key(code, down, mods, |_| panic!("unexpected match"));
            for key in [66, 17] {
                assert!(send(key, true, 0));
                assert!(send(key, false, 0));
            }
            assert!(!send(code, true, 0));
            assert!(!send(50, true, mask));
            assert!(!send(50, false, mask));
            assert!(!send(code, false, mask));
        }
    }

    #[test]
    fn waits_for_both_ctrl_keys_in_either_release_order() {
        for (first, last) in [(29, 97), (97, 29)] {
            let mut cfg = parse(DEFAULT.as_bytes()).unwrap();
            cfg.leader = "Ctrl+F8".into();
            let mut adapter = Adapter::new(cfg).unwrap();
            let mut send =
                |code, down, mods| adapter.key(code, down, mods, |_| panic!("early match"));
            assert!(!send(29, true, 0));
            assert!(!send(97, true, 4));
            for code in [66, 17, 50] {
                assert!(send(code, true, 4));
                assert!(send(code, false, 4));
            }
            assert!(!send(first, false, 4));
            let mut matched = false;
            assert!(!adapter.key(last, false, 4, |id| matched = id == "example"));
            assert!(matched);
        }
    }

    #[test]
    fn waits_for_all_leader_modifiers() {
        let mut cfg = parse(DEFAULT.as_bytes()).unwrap();
        cfg.leader = "Ctrl+Shift+F8".into();
        let mut adapter = Adapter::new(cfg).unwrap();
        for code in [66, 17, 50] {
            for down in [true, false] {
                assert!(adapter.key(code, down, 5, |_| panic!("early match")));
            }
        }
        assert!(!adapter.key(29, false, 5, |_| panic!("Shift still held")));
        let mut matched = false;
        assert!(!adapter.key(42, false, 1, |id| matched = id == "example"));
        assert!(matched);
    }

    #[test]
    fn modified_leader_and_shared_prefix() {
        let mut cfg = parse(DEFAULT.as_bytes()).unwrap();
        cfg.leader = "Ctrl+F12".into();
        let mut custom = cfg.rules[0].clone();
        custom.id = "custom".into();
        custom.sequence[1] = "KEY_0".into();
        cfg.rules.push(custom);
        let mut adapter = Adapter::new(cfg).unwrap();
        let mut matches = Vec::new();
        let mut send =
            |code, down, mods| adapter.key(code, down, mods, |id| matches.push(id.to_owned()));
        assert!(!send(88, true, 0));
        assert!(send(88, true, 4));
        assert!(!send(29, false, 0)); // Ctrl was pressed before capture
        assert!(send(88, false, 0));
        assert!(send(17, true, 0));
        assert!(send(17, false, 0));
        assert!(send(11, true, 0));
        assert!(send(11, false, 0));
        assert!(!send(11, true, 0));
        assert_eq!(matches, ["custom"]);
    }
}
