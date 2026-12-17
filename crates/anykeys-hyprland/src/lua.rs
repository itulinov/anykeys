// The generated file contains only validated numeric codes and a UUID.
// Socket2 custom messages must never select scripts or carry clipboard data.
use super::*;
use anykeys_hyprland::{physical, ConfigSource};
use std::{collections::BTreeSet, io::Write};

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

struct Capture {
    revision: String,
    leader: u32,
    codes: BTreeSet<u32>,
    source: String,
}

fn capture(cfg: &Config) -> io::Result<Capture> {
    anykeys_core::validate(cfg).map_err(io::Error::other)?;
    let n: u32 = cfg
        .leader
        .strip_prefix('F')
        .and_then(|s| s.parse().ok())
        .ok_or_else(|| io::Error::other("Lua поддерживает F1–F12 без модификаторов"))?;
    let leader = n + if n <= 10 { 66 } else { 84 };
    let mut keys = BTreeSet::new();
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
                    .map(|c| {
                        keys.insert(c + 8);
                        (c + 8).to_string()
                    })
                    .ok_or(io::ErrorKind::InvalidInput)
            })
            .collect::<Result<Vec<_>, _>>()?;
        rules.push_str(&format!("[{i}]={{{}}},\n", codes.join(",")));
    }
    let source = format!(
        "return dofile('/usr/share/anykeys/capture.lua')(hl, {leader}, {}, '{}', {{\n{rules}}})\n",
        cfg.timeout_ms, cfg.revision
    );
    Ok(Capture {
        revision: cfg.revision.clone(),
        leader,
        codes: keys,
        source,
    })
}

fn generate(cfg: &Config) -> io::Result<String> {
    Ok(capture(cfg)?.source)
}

fn checked(cfg: &Config) -> io::Result<Capture> {
    let map = capture(cfg)?;
    use std::{io::Read, os::unix::fs::OpenOptionsExt};
    let file = std::fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK | libc::O_NOCTTY)
        .open(directory()?.join("capture.lua"))?;
    let mut bytes = Vec::new();
    if !file.metadata()?.is_file() {
        return Err(io::Error::other("Invalid AnyKeys Lua map"));
    }
    file.take(map.source.len() as u64 + 1)
        .read_to_end(&mut bytes)?;
    if bytes != map.source.as_bytes() {
        return Err(io::Error::other("Stale AnyKeys Lua map"));
    }
    Ok(map)
}

pub fn expected() -> io::Result<()> {
    let cfg = config()?;
    let map = checked(&cfg)?;
    println!(
        "{}",
        serde_json::json!({
            "active": !map.codes.is_empty(), "leader": map.leader,
            "codes": map.codes, "revision": cfg.revision
        })
    );
    Ok(())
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
    validate_binds(&binds, || checked(&config()?))
}

fn validate_binds(
    binds: &[serde_json::Value],
    expected: impl FnOnce() -> io::Result<Capture>,
) -> io::Result<bool> {
    let mut markers = binds
        .iter()
        .filter_map(|b| b["description"].as_str())
        .filter(|s| s.starts_with("AnyKeys Lua"));
    let marker = markers.next();
    let mapped = binds.iter().any(|b| b["submap"] == "anykeys-lua");
    if binds.iter().any(|b| {
        let map = b["submap"].as_str().unwrap_or_default();
        map.starts_with("anykeys-") && map != "anykeys-lua"
    }) {
        return Err(io::Error::other("Unknown AnyKeys Lua binding"));
    }
    if marker.is_none() && !mapped {
        return Ok(false);
    }
    let map = expected()?;
    let description = format!("AnyKeys Lua 1.1 {}", map.revision);
    if marker != Some(description.as_str()) || markers.next().is_some() {
        return Err(io::Error::other("Unconfirmed AnyKeys Lua revision"));
    }
    let paired = |code: u32, map: &str| {
        let mut pair: Vec<_> = binds
            .iter()
            .filter(|b| {
                b["submap"].as_str().unwrap_or_default() == map
                    && b["keycode"] == code
                    && b["modmask"] == 0
            })
            .map(|b| b["release"].as_bool())
            .collect();
        pair.sort();
        pair == [Some(false), Some(true)]
    };
    if !mapped && map.codes.is_empty() {
        return Ok(true);
    }
    let mut actual = BTreeSet::new();
    for bind in binds.iter().filter(|b| b["submap"] == "anykeys-lua") {
        match bind["keycode"].as_u64() {
            Some(0) => continue, // catchall and mouse reset bindings
            Some(code)
                if code <= u32::MAX as u64
                    && bind["modmask"] == 0
                    && paired(code as u32, "anykeys-lua") =>
            {
                actual.insert(code as u32);
            }
            _ => return Err(io::Error::other("Incomplete AnyKeys Lua key pair")),
        }
    }
    if map.codes.is_empty()
        || !paired(map.leader, "")
        || actual != map.codes.into_iter().chain([9, map.leader]).collect()
    {
        return Err(io::Error::other("Incomplete AnyKeys Lua bindings"));
    }
    Ok(true)
}

#[test]
fn incomplete_lua_bindings() {
    use serde_json::json;
    let validate = |items: &[serde_json::Value]| {
        validate_binds(items, || {
            Ok(Capture {
                revision: "B".into(),
                leader: 67,
                codes: [38, 39].into(),
                source: String::new(),
            })
        })
    };
    assert!(!validate_binds(&[], || panic!()).unwrap());
    assert!(validate(&[json!({"description": "AnyKeys Lua 0"})]).is_err());
    let mut binds = vec![json!({"submap":"anykeys-lua","keycode":0})];
    assert!(validate(&binds).is_err());
    binds.push(json!({"description":"AnyKeys Lua 1.1 B"}));
    assert!(validate(&binds[1..]).is_err());
    assert!(validate_binds(&binds[1..], || Ok(Capture {
        revision: "B".into(),
        leader: 67,
        codes: BTreeSet::new(),
        source: String::new()
    }))
    .unwrap());
    assert!(validate(&binds).is_err());
    for release in [true, false] {
        binds.push(json!({"keycode":67,"modmask":0,"release":release}));
    }
    assert!(validate(&binds).is_err());
    for release in [true, false] {
        binds.push(json!({"submap":"anykeys-lua","keycode":67,"modmask":0,"release":release}));
    }
    for code in [9, 39, 38] {
        for release in [false, true] {
            binds
                .push(json!({"submap":"anykeys-lua","keycode":code,"modmask":0,"release":release}));
            if !release {
                assert!(validate(&binds).is_err());
            }
        }
    }
    assert!(validate(&binds).unwrap());
    for stale in ["AnyKeys Lua 1.1", "AnyKeys Lua 1.1 A"] {
        let mut old = binds.clone();
        old[1]["description"] = json!(stale);
        assert!(validate(&old).is_err());
    }
    for missing in [vec![38], vec![38, 39]] {
        let partial: Vec<_> = binds
            .iter()
            .filter(|b| !missing.iter().any(|&code| b["keycode"] == code))
            .cloned()
            .collect();
        assert!(validate(&partial).is_err());
    }
    let mut other = binds.clone();
    for b in &mut other {
        if b["keycode"] == 67 {
            b["keycode"] = json!(68);
        }
    }
    assert!(validate(&other).is_err());
    for code in [38, 40] {
        let mut extra = binds.clone();
        for release in [true, false] {
            extra
                .push(json!({"submap":"anykeys-lua","keycode":code,"modmask":0,"release":release}));
        }
        assert!(validate(&extra).is_err());
    }
    binds.push(binds[1].clone());
    assert!(validate(&binds).is_err());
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

#[test]
fn shared_and_disabled_keys() {
    let mut cfg = anykeys_core::parse(anykeys_core::DEFAULT.as_bytes()).unwrap();
    cfg.rules.truncate(1);
    cfg.rules[0].sequence = vec!["KEY_A".into(), "KEY_S".into()];
    let mut second = cfg.rules[0].clone();
    second.id = "second".into();
    second.sequence[1] = "KEY_A".into();
    cfg.rules.push(second);
    let map = capture(&cfg).unwrap();
    assert_eq!(map.codes, [38, 39].into());
    assert!(map.source.contains("[0]={38,39},\n[1]={38,38}"));
    cfg.rules[0].enabled = false;
    assert_eq!(capture(&cfg).unwrap().codes, [38].into());
    cfg.enabled = false;
    assert!(capture(&cfg).unwrap().codes.is_empty());
    cfg.enabled = true;
    cfg.rules.clear();
    assert!(capture(&cfg).unwrap().codes.is_empty());
}
