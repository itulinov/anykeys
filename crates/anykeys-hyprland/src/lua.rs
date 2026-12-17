// The generated file contains only validated numeric codes and a UUID.
// Socket2 custom messages must never select scripts or carry clipboard data.
use super::*;
use anykeys_hyprland::{physical, ConfigSource};
use std::io::Write;

fn directory() -> io::Result<PathBuf> {
    let dir = env::var_os("XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .or_else(|| env::var_os("HOME").map(|h| PathBuf::from(h).join(".config")))
        .ok_or(io::ErrorKind::NotFound)?;
    Ok(dir.join("anykeys"))
}

fn config() -> io::Result<Config> {
    let path = directory()?.join("config.json");
    match path.symlink_metadata() {
        Err(err) if err.kind() == io::ErrorKind::NotFound => {
            anykeys_core::parse(anykeys_core::DEFAULT.as_bytes())
        }
        Err(err) => return Err(err),
        Ok(_) => path.load(),
    }
    .map_err(io::Error::other)
}

fn generate(cfg: &Config) -> io::Result<String> {
    anykeys_core::validate(cfg).map_err(io::Error::other)?;
    let n: u32 = cfg
        .leader
        .strip_prefix('F')
        .and_then(|s| s.parse().ok())
        .ok_or_else(|| io::Error::other("Lua поддерживает F1–F12 без модификаторов"))?;
    let leader = n + if n <= 10 { 66 } else { 84 };
    let mut rules = String::new();
    for (i, r) in cfg.rules.iter().enumerate() {
        if !cfg.enabled || !r.enabled {
            continue;
        }
        if r.action != RuleAction::Paste {
            return Err(io::Error::other(
                "Для действий ChatGPT выберите обычный плагин",
            ));
        }
        let codes = r
            .sequence
            .iter()
            .map(|k| {
                (2..=50)
                    .find(|c| physical(*c).as_ref() == Some(k))
                    .map(|c| (c + 8).to_string())
                    .ok_or(io::ErrorKind::InvalidInput)
            })
            .collect::<Result<Vec<_>, _>>()?;
        rules.push_str(&format!("[{i}]={{{}}},\n", codes.join(",")));
    }
    Ok(format!(
        "return dofile('/usr/share/anykeys/capture.lua')(hl, {leader}, {}, '{}', {{\n{rules}}})\n",
        cfg.timeout_ms, cfg.revision
    ))
}

pub fn sync() -> io::Result<()> {
    let data = generate(&config()?)?;
    let dir = directory()?;
    std::fs::create_dir_all(&dir)?;
    let mut tmp = tempfile::NamedTempFile::new_in(&dir)?;
    tmp.write_all(data.as_bytes())?;
    tmp.persist(dir.join("capture.lua"))?;
    println!(
        "dofile({})",
        serde_json::to_string(
            dir.join("capture.lua")
                .to_str()
                .ok_or(io::ErrorKind::InvalidInput)?
        )?
    );
    Ok(())
}

pub fn selected() -> io::Result<bool> {
    let output = Command::new("hyprctl").args(["-j", "binds"]).output()?;
    if !output.status.success() {
        return Err(io::Error::other("hyprctl binds failed"));
    }
    let binds: Vec<serde_json::Value> = serde_json::from_slice(&output.stdout)?;
    Ok(binds
        .iter()
        .any(|b| b["description"] == "AnyKeys Lua 1.1" || b["submap"] == "anykeys-lua"))
}

fn resolve<'a>(cfg: &'a Config, data: &str, focus: Option<&str>) -> Option<&'a anykeys_core::Rule> {
    let mut parts = data.split(',');
    let revision = parts.next()?;
    let index = parts.next()?.parse::<usize>().ok()?;
    let address = parts.next()?;
    if !cfg.enabled || cfg.revision != revision || Some(address) != focus || parts.next().is_some()
    {
        return None;
    }
    cfg.rules
        .get(index)
        .filter(|r| r.enabled && r.action == RuleAction::Paste)
}

pub fn listen(reader: impl BufRead, mut focus: Option<String>) -> io::Result<()> {
    let mut paste = WaylandPaste::default();
    for line in reader.lines() {
        let line = line?;
        if let Some(raw) = line.strip_prefix("activewindowv2>>") {
            focus = super::focus_address(raw);
        } else if let Some(data) = line.strip_prefix("custom>>anykeys.lua.v1,") {
            let mut run = || -> io::Result<()> {
                let cfg = config()?;
                let rule = resolve(&cfg, data, focus.as_deref()).ok_or_else(|| {
                    io::Error::other("Проверьте фокус и обновите карту --lua-sync")
                })?;
                let window = Window::active()?;
                if Some(window.address()) != focus.as_deref() {
                    return Ok(());
                }
                paste.insert(&window, &rule.text, &cfg)
            };
            if let Err(e) = run() {
                eprintln!("AnyKeys Lua: {e}");
            }
        }
    }
    Ok(())
}

#[test]
fn generated_map_and_routing() {
    let mut c = anykeys_core::parse(anykeys_core::DEFAULT.as_bytes()).unwrap();
    let map = generate(&c).unwrap();
    assert!(map.contains("hl, 74, 2000,") && map.contains("[0]={25,58}"));
    assert!(!map.contains(&c.rules[0].text));
    let msg = format!("{},0,0xab", c.revision);
    let focus = Some("0xab");
    assert_eq!(resolve(&c, &msg, focus).unwrap().id, "example");
    assert!(resolve(&c, &msg, None).is_none());
    assert!(resolve(&c, &msg, Some("0xff")).is_none());
    assert!(resolve(&c, &format!("{msg},extra"), focus).is_none());
    c.rules[0].enabled = false;
    assert!(resolve(&c, &msg, focus).is_none());
    c.rules[0].enabled = true;
    c.rules[0].action = RuleAction::Chatgpt;
    assert!(resolve(&c, &msg, focus).is_none());
    assert!(generate(&c).is_err());
    c.rules[0].action = RuleAction::Paste;
    c.revision = anykeys_core::new_id();
    assert!(resolve(&c, &msg, focus).is_none());
}
