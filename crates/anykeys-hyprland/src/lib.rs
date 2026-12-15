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
mod plugin;
