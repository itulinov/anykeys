//! Run from the event consumer, outside the compositor's keyboard callback.
#[path = "clipboard.rs"]
mod clipboard;
#[path = "window.rs"]
mod window;
pub use window::Window;

use crate::TextInserter;
use anykeys_core::Config;
use std::io;

#[derive(Default)]
pub struct WaylandPaste {
    guard: clipboard::ReplacementGuard,
}

impl WaylandPaste {
    pub fn insert(&mut self, window: &Window, text: &str, config: &Config) -> io::Result<()> {
        self.paste(window, text, shortcut(window, config, foot_layout))
    }
}

fn foot_layout() -> Option<String> {
    let devices: serde_json::Value =
        serde_json::from_str(&window::hyprctl(&["-j", "devices"]).ok()?).ok()?;
    main_layout(&devices)
}

fn main_layout(devices: &serde_json::Value) -> Option<String> {
    let keyboard = devices["keyboards"]
        .as_array()?
        .iter()
        .find(|k| k["main"] == true)?;
    // Virtual keyboards may supply a keymap unrelated to the configured layout.
    let layout = keyboard["layout"].as_str()?;
    let active = keyboard["active_keymap"].as_str()?;
    if active.starts_with("English (US)")
        || (active.starts_with("Russian") && layout.split(',').any(|l| l.trim() == "ru"))
    {
        Some(layout.to_owned())
    } else {
        None
    }
}

fn shortcut<'a>(
    window: &Window,
    config: &'a Config,
    layout: impl FnOnce() -> Option<String>,
) -> &'a str {
    let ids = [&window.class, &window.initial];
    for id in ids {
        if let Some(value) = config.paste_overrides.get(id) {
            return value;
        }
    }
    if ids
        .iter()
        .any(|id| matches!(id.to_ascii_lowercase().as_str(), "foot" | "footclient"))
    {
        return if layout().is_some_and(|s| s.split(',').any(|l| l.trim() == "us")) {
            "Ctrl+Shift+V"
        } else {
            "XF86Paste"
        };
    }
    if ids.iter().any(|id| {
        matches!(
            id.to_ascii_lowercase().as_str(),
            "kitty"
                | "net.kovidgoyal.kitty"
                | "org.gnome.ptyxis"
                | "ptyxis"
                | "org.gnome.terminal"
                | "gnome-terminal"
                | "gnome-terminal-server"
                | "org.gnome.console"
                | "kgx"
                | "org.kde.konsole"
                | "konsole"
                | "alacritty"
                | "com.mitchellh.ghostty"
                | "ghostty"
                | "org.wezfurlong.wezterm"
                | "wezterm"
                | "xterm"
                | "xfce4-terminal"
                | "tilix"
        )
    }) {
        "Ctrl+Shift+V"
    } else {
        "Ctrl+V"
    }
}

impl TextInserter for WaylandPaste {
    type Window = Window;

    fn paste(&mut self, window: &Window, text: &str, shortcut: &str) -> io::Result<()> {
        let sibling = std::env::current_exe()?.with_file_name("anykeys-paste.so");
        let module = if sibling.is_file() {
            sibling.to_str().ok_or(io::ErrorKind::InvalidInput)?
        } else {
            "/usr/lib/anykeys/anykeys-paste.so"
        };
        let request = paste_request(window, shortcut, module)?;
        self.guard.paste(text, window, request, clipboard::publish)
    }
}

#[test]
fn overrides_precede_terminal_defaults() {
    let mut cfg = anykeys_core::parse(anykeys_core::DEFAULT.as_bytes()).unwrap();
    cfg.paste_overrides.clear();
    let mut w = Window::parse(&serde_json::json!({"address":"0xab","class":"Editor"})).unwrap();
    assert_eq!(shortcut(&w, &cfg, || panic!()), "Ctrl+V");
    w.initial = "Alacritty".into();
    assert_eq!(shortcut(&w, &cfg, || panic!()), "Ctrl+Shift+V");
    cfg.paste_overrides
        .insert(w.initial.clone(), "Ctrl+V".into());
    assert_eq!(shortcut(&w, &cfg, || panic!()), "Ctrl+V");
    cfg.paste_overrides
        .insert(w.class.clone(), "Ctrl+Shift+V".into());
    assert_eq!(shortcut(&w, &cfg, || panic!()), "Ctrl+Shift+V");
    assert!(Window::parse(&serde_json::json!({})).is_err());
}

// Hyprland 0.57.2 resolves symbols in the active layout. AB04 is V/М on US/RU.
fn paste_request(window: &Window, shortcut: &str, module: &str) -> io::Result<String> {
    let (mods, key) = match shortcut {
        "Ctrl+V" => ("CTRL", 55),
        "Ctrl+Shift+V" => ("CTRL SHIFT", 55),
        // XKB <PAST> (evdev KEY_PASTE + 8) reads CLIPBOARD, unlike Shift+Insert.
        "XF86Paste" => ("", 143),
        _ => return Err(io::ErrorKind::InvalidInput.into()),
    };
    // JSON string escaping is valid Lua for paths without control characters.
    if module.chars().any(char::is_control) {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let path = serde_json::to_string(module)?;
    Ok(format!(
        r#"/eval assert(package.loadlib({path},"anykeys_paste"))("{}","{mods}",{key})"#,
        window.address
    ))
}

#[test]
fn paste_targets_physical_v_in_both_modes() {
    let w = Window::parse(&serde_json::json!({"address":"0xab","class":"Editor"})).unwrap();
    for (binding, mods) in [("Ctrl+V", "CTRL"), ("Ctrl+Shift+V", "CTRL SHIFT")] {
        let request = paste_request(&w, binding, "/test.so").unwrap();
        assert_eq!(
            request,
            format!(
                r#"/eval assert(package.loadlib("/test.so","anykeys_paste"))("0xab","{mods}",55)"#
            )
        );
    }
    assert!(paste_request(&w, "Ctrl+X", "/test.so").is_err());
}

#[test]
fn foot_pastes_once_from_clipboard_without_switching_layout() {
    let mut cfg = anykeys_core::parse(anykeys_core::DEFAULT.as_bytes()).unwrap();
    cfg.paste_overrides.clear();
    let w = Window::parse(&serde_json::json!({"address":"0xab","class":"foot"})).unwrap();
    for (layout, active, mods, code) in [
        ("ru", "Russian", "", 143),
        ("us", "Russian", "", 143),
        ("us", "English (US)", "CTRL SHIFT", 55),
        ("us,ru", "English (US)", "CTRL SHIFT", 55),
        ("us,ru", "Russian", "CTRL SHIFT", 55),
    ] {
        let devices = serde_json::json!({"keyboards":[
            {"main":false, "layout":"us", "active_keymap":"English (US)"},
            {"main":true, "layout":layout, "active_keymap":active}
        ]});
        let binding = shortcut(&w, &cfg, || main_layout(&devices));
        assert_eq!(
            paste_request(&w, binding, "/test.so").unwrap(),
            format!(
                r#"/eval assert(package.loadlib("/test.so","anykeys_paste"))("0xab","{mods}",{code})"#
            )
        );
    }
    assert_eq!(shortcut(&w, &cfg, || None), "XF86Paste");
    cfg.paste_overrides.insert("foot".into(), "Ctrl+V".into());
    assert_eq!(shortcut(&w, &cfg, || panic!()), "Ctrl+V");
}
