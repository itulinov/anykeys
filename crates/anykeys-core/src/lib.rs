use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashSet};
use std::fs::{self, File, Permissions};
use std::io::{self, Write};
use std::os::unix::fs::PermissionsExt;
use std::path::Path;
use tempfile::NamedTempFile;
use uuid::Uuid;

pub const DEFAULT: &str = include_str!("../../../extension/default.json");
pub const CHATGPT_SCRIPT: &str = include_str!("../../../extension/chatgpt.py");
pub const MODS: [&str; 4] = ["Ctrl", "Shift", "Alt", "Super"];

#[derive(Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RuleAction {
    #[default]
    Paste,
    Chatgpt,
}

impl RuleAction {
    fn is_paste(&self) -> bool {
        *self == Self::Paste
    }
}

#[derive(Clone, Serialize, Deserialize)]
pub struct Rule {
    pub id: String,
    pub name: String,
    pub sequence: Vec<String>,
    pub text: String,
    pub enabled: bool,
    #[serde(default, skip_serializing_if = "RuleAction::is_paste")]
    pub action: RuleAction,
}

#[derive(Clone, Serialize, Deserialize)]
pub struct Config {
    pub version: u32,
    pub revision: String,
    pub enabled: bool,
    pub leader: String,
    pub timeout_ms: u32,
    pub paste_overrides: BTreeMap<String, String>,
    pub rules: Vec<Rule>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub chatgpt_script: Option<String>,
}

pub fn new_id() -> String {
    Uuid::new_v4().to_string()
}

pub fn physical_key(letter: char) -> Option<String> {
    (letter.is_ascii_uppercase() || letter.is_ascii_digit()).then(|| format!("KEY_{letter}"))
}

pub fn validate(config: &Config) -> Result<(), String> {
    if config.version != 1
        || config.revision.len() != 36
        || Uuid::parse_str(&config.revision).is_err()
    {
        return Err("Неизвестная версия или неверная редакция файла".into());
    }
    let mut parts: Vec<_> = config.leader.split('+').collect();
    let function_key = parts.pop().unwrap_or("");
    if !(1..=12).any(|n| function_key == format!("F{n}"))
        || parts.iter().any(|m| !MODS.contains(m))
        || parts.iter().collect::<HashSet<_>>().len() != parts.len()
    {
        return Err("Выберите лидер F1–F12 и допустимые модификаторы".into());
    }
    if !(1..=10000).contains(&config.timeout_ms) {
        return Err("Интервал должен быть от 1 до 10000 мс".into());
    }
    if config
        .chatgpt_script
        .as_ref()
        .is_some_and(|s| s.contains('\0'))
    {
        return Err("Нулевой символ в скрипте Python".into());
    }
    for (app, chord) in &config.paste_overrides {
        if app.trim().is_empty() || !matches!(chord.as_str(), "Ctrl+V" | "Ctrl+Shift+V") {
            return Err("Укажите ID приложения и Ctrl+V или Ctrl+Shift+V".into());
        }
    }
    let mut ids = HashSet::new();
    let mut active = Vec::new();
    for r in &config.rules {
        if r.id.trim().is_empty() || !ids.insert(&r.id) || r.text.contains('\0') {
            return Err("Неверный ID правила или нулевой символ в тексте".into());
        }
        if !(1..=8).contains(&r.sequence.len())
            || r.sequence.iter().any(|s| {
                let b = s.as_bytes();
                b.len() != 5
                    || !s.starts_with("KEY_")
                    || !(b[4].is_ascii_uppercase() || b[4].is_ascii_digit())
            })
        {
            return Err(format!("«{}»: запишите от 1 до 8 букв или цифр", r.name));
        }
        if r.enabled {
            active.push(r);
        }
    }
    active.sort_unstable_by(|a, b| a.sequence.cmp(&b.sequence));
    for pair in active.windows(2) {
        if pair[1].sequence.starts_with(&pair[0].sequence) {
            return Err(format!(
                "Конфликт цепочек «{}» и «{}»",
                pair[0].name, pair[1].name
            ));
        }
    }
    Ok(())
}

pub fn read_optional(path: &Path) -> io::Result<Option<Vec<u8>>> {
    match fs::read(path) {
        Ok(data) => Ok(Some(data)),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

// Compare the original bytes under the directory lock so two editor windows
// cannot silently overwrite one another's saves.
pub fn save(
    dir: &Path,
    config: &Config,
    expected: Option<&[u8]>,
) -> Result<(String, Vec<u8>), String> {
    validate(config)?;
    let commit = || -> io::Result<_> {
        fs::create_dir_all(dir)?;
        fs::set_permissions(dir, Permissions::from_mode(0o700))?;
        let directory = File::open(dir)?;
        directory.lock()?;
        let path = dir.join("config.json");
        if read_optional(&path)?.as_deref() != expected {
            return Err(io::Error::other(
                "Файл изменился. Загрузите его заново перед сохранением",
            ));
        }
        let mut next = config.clone();
        next.revision = new_id();
        let data = serde_json::to_vec_pretty(&next)?;
        let mut temp = NamedTempFile::new_in(dir)?;
        temp.write_all(&data)?;
        temp.as_file().sync_all()?;
        temp.persist(path)?;
        directory.sync_all()?;
        Ok((next.revision, data))
    };
    commit().map_err(|e| e.to_string())
}

pub fn parse(data: &[u8]) -> Result<Config, String> {
    let conf: Config = serde_json::from_slice(data)
        .map_err(|e| format!("Ошибка JSON в строке {}, столбце {}", e.line(), e.column()))?;
    validate(&conf)?;
    Ok(conf)
}

#[derive(Default, Deserialize, Serialize)]
pub struct Status {
    pub online: bool,
    pub active: Option<String>,
    pub requested: Option<String>,
    pub error: String,
}

pub fn read_status(path: &Path) -> Option<Status> {
    serde_json::from_slice(&fs::read(path).ok()?).ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rules_match_shared_cases() {
        let cases: serde_json::Value =
            serde_json::from_str(include_str!("../../../tests/fixtures/sequences.json")).unwrap();
        for case in cases.as_array().unwrap() {
            let mut cfg = parse(DEFAULT.as_bytes()).unwrap();
            let base = cfg.rules.remove(0);
            for (i, seq) in case["rules"].as_array().unwrap().iter().enumerate() {
                let mut rule = base.clone();
                rule.id = i.to_string();
                rule.sequence = serde_json::from_value(seq.clone()).unwrap();
                cfg.rules.push(rule);
            }
            assert_eq!(
                validate(&cfg).is_ok(),
                case["ok"].as_bool().unwrap(),
                "{case}"
            );
        }
    }
    #[test]
    fn private_atomic_save_and_conflict() {
        let dir = tempfile::tempdir().unwrap();
        let config = parse(DEFAULT.as_bytes()).unwrap();
        let (_, data) = save(dir.path(), &config, None).unwrap();
        assert!(save(dir.path(), &config, None).is_err());
        assert!(save(dir.path(), &config, Some(&data)).is_ok());
        assert_eq!(
            fs::metadata(dir.path().join("config.json"))
                .unwrap()
                .permissions()
                .mode()
                & 0o777,
            0o600
        );
    }
}
