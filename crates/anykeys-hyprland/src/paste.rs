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
        self.paste(window, text, shortcut(window, config))
    }
}

fn shortcut<'a>(window: &Window, config: &'a Config) -> &'a str {
    let ids = [&window.class, &window.initial];
    for id in ids {
        if let Some(value) = config.paste_overrides.get(id) {
            return value;
        }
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
                | "foot"
                | "footclient"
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
        let mods = match shortcut {
            "Ctrl+V" => "CTRL",
            "Ctrl+Shift+V" => "CTRL SHIFT",
            _ => return Err(io::ErrorKind::InvalidInput.into()),
        };
        let selection = clipboard::copy(&mut self.guard, text, window)?;
        let request = format!(
            r#"/dispatch hl.dsp.send_shortcut({{mods="{mods}", key="V", window="address:{}"}})"#,
            window.address
        );
        selection.submit(&mut self.guard, window, request)
    }
}

#[test]
fn overrides_precede_terminal_defaults() {
    let mut cfg = anykeys_core::parse(anykeys_core::DEFAULT.as_bytes()).unwrap();
    cfg.paste_overrides.clear();
    let mut w = Window::parse(&serde_json::json!({"address":"0xab","class":"Editor"})).unwrap();
    assert_eq!(shortcut(&w, &cfg), "Ctrl+V");
    w.initial = "Alacritty".into();
    assert_eq!(shortcut(&w, &cfg), "Ctrl+Shift+V");
    cfg.paste_overrides
        .insert(w.initial.clone(), "Ctrl+V".into());
    assert_eq!(shortcut(&w, &cfg), "Ctrl+V");
    cfg.paste_overrides
        .insert(w.class.clone(), "Ctrl+Shift+V".into());
    assert_eq!(shortcut(&w, &cfg), "Ctrl+Shift+V");
    assert!(Window::parse(&serde_json::json!({})).is_err());
}
