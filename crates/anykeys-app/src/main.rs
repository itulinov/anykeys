use anykeys_core::{self as core, Config, Rule, RuleAction};
use eframe::egui::{self, Key};
use std::collections::BTreeMap;
use std::path::PathBuf;
use std::process::Command;
use std::sync::mpsc::{self, Receiver};
use std::time::Duration;

mod appearance;
mod tray;
use appearance::{ACCENT, BACKGROUND, BORDER, DANGER, MUTED, SURFACE};

#[derive(Clone, Copy, PartialEq, Eq)]
enum Tab {
    General,
    Combinations,
    Chatgpt,
}

struct Editor {
    icon: egui::TextureHandle,
    tab: Tab,
    dir: PathBuf,
    cfg: Config,
    original: Option<Vec<u8>>,
    selected: Option<usize>,
    recording: Option<Vec<String>>,
    overrides: String,
    message: String,
    hyprland: bool,
    extension_active: Option<bool>,
    check: Option<Receiver<Option<bool>>>,
    last_check: f64,
    status_path: Option<PathBuf>,
    chatgpt_open: Option<Receiver<Result<(), String>>>,
    chatgpt_error: String,
}

fn xdg(var: &str) -> Option<PathBuf> {
    std::env::var_os(var)
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
}

#[derive(Debug, PartialEq, Eq)]
enum Helper {
    Native,
    Lua,
    Offline,
}

fn helper_status() -> Option<Helper> {
    let runtime = xdg("XDG_RUNTIME_DIR")?;
    let instance = std::env::var_os("HYPRLAND_INSTANCE_SIGNATURE")?;
    let lock =
        std::fs::read_to_string(runtime.join("hypr").join(instance).join("hyprland.lock")).ok()?;
    let pid = lock.lines().next()?.trim().parse::<u32>().ok()?;
    probe_helper(&runtime.join(format!("anykeys-{pid}.sock")))
}

fn probe_helper(path: &std::path::Path) -> Option<Helper> {
    if listener_online(path)? {
        Some(Helper::Native)
    } else if listener_online(&path.with_extension("lua.sock"))? {
        Some(Helper::Lua)
    } else {
        Some(Helper::Offline)
    }
}

fn listener_online(path: &std::path::Path) -> Option<bool> {
    // The helper names its socket after the compositor PID. A stale file
    // can survive a crash, so check the listener without sending a ticket.
    let socket = std::os::unix::net::UnixDatagram::unbound().ok()?;
    match socket.connect(path) {
        Ok(()) => Some(true),
        Err(e)
            if matches!(
                e.kind(),
                std::io::ErrorKind::NotFound | std::io::ErrorKind::ConnectionRefused
            ) =>
        {
            Some(false)
        }
        Err(_) => None,
    }
}

impl Editor {
    fn new(icon: egui::TextureHandle) -> Self {
        let dir = xdg("XDG_CONFIG_HOME")
            .unwrap_or_else(|| {
                PathBuf::from(std::env::var_os("HOME").expect("HOME")).join(".config")
            })
            .join("anykeys");
        let mut editor = Self {
            icon,
            tab: Tab::General,
            dir,
            cfg: core::parse(core::DEFAULT.as_bytes()).expect("bundled config"),
            original: None,
            selected: None,
            recording: None,
            overrides: String::new(),
            message: String::new(),
            hyprland: tray::is_hyprland(),
            extension_active: None,
            check: None,
            last_check: -10.0,
            status_path: xdg("XDG_RUNTIME_DIR").map(|p| p.join("anykeys/status.json")),
            chatgpt_open: None,
            chatgpt_error: String::new(),
        };
        editor.load();
        editor
    }

    fn load(&mut self) {
        let bytes = match core::read_optional(&self.dir.join("config.json")) {
            Ok(b) => b,
            Err(e) => {
                self.message = e.to_string();
                return;
            }
        };
        self.message.clear();
        let fallback = || {
            std::fs::read(self.dir.join("last-good.json"))
                .ok()
                .and_then(|b| core::parse(&b).ok())
                .unwrap_or_else(|| core::parse(core::DEFAULT.as_bytes()).expect("bundled config"))
        };
        self.cfg = match bytes.as_deref().map(core::parse) {
            Some(Ok(c)) => c,
            Some(Err(e)) => {
                self.message = format!("{e}. Открыта резервная конфигурация или пример.");
                fallback()
            }
            None => fallback(),
        };
        self.original = bytes;
        self.selected = (!self.cfg.rules.is_empty()).then_some(0);
        self.recording = None;
        self.overrides = self
            .cfg
            .paste_overrides
            .iter()
            .map(|(k, v)| format!("{k} = {v}"))
            .collect::<Vec<_>>()
            .join("\n");
    }

    fn save(&mut self) -> Result<(), String> {
        let mut overrides = BTreeMap::new();
        for row in self.overrides.lines().filter(|s| !s.trim().is_empty()) {
            let (id, chord) = row
                .split_once('=')
                .ok_or("Укажите ID = сочетание для каждого приложения")?;
            if overrides
                .insert(id.trim().to_owned(), chord.trim().to_owned())
                .is_some()
            {
                return Err("Повторяющийся ID приложения".into());
            }
        }
        self.cfg.paste_overrides = overrides;
        let (revision, bytes) = core::save(&self.dir, &self.cfg, self.original.as_deref())?;
        self.cfg.revision = revision;
        self.original = Some(bytes);
        Ok(())
    }

    fn status(&mut self, ui: &mut egui::Ui) {
        if self.hyprland {
            ui.label(match helper_status() {
                Some(Helper::Lua) => "anykeys-hyprland работает (Lua)",
                Some(Helper::Native) => "anykeys-hyprland работает",
                Some(Helper::Offline) => "anykeys-hyprland не запущен",
                None => "Статус anykeys-hyprland недоступен",
            });
            ui.ctx().request_repaint_after(Duration::from_secs(2));
            return;
        }
        let now = ui.input(|i| i.time);
        if let Some(rx) = &self.check {
            if let Ok(value) = rx.try_recv() {
                self.extension_active = value;
                self.check = None;
            }
        }
        if self.check.is_none() && now - self.last_check > 3.0 {
            self.last_check = now;
            let (tx, rx) = mpsc::channel();
            self.check = Some(rx);
            std::thread::spawn(move || {
                let active = Command::new("gnome-extensions")
                    .args(["list", "--active"])
                    .output()
                    .ok()
                    .filter(|o| o.status.success())
                    .map(|o| {
                        String::from_utf8_lossy(&o.stdout)
                            .lines()
                            .any(|id| id == "anykeys@anykeys.local")
                    });
                let _ = tx.send(active);
            });
        }
        let status = self.status_path.as_ref().and_then(|p| core::read_status(p));
        match (self.extension_active, status) {
            (Some(false), _) => {
                ui.label("Расширение отключено или ещё не загружено");
            }
            (Some(true), Some(s)) if s.online => {
                if !s.error.is_empty() {
                    ui.colored_label(ui.visuals().error_fg_color, s.error);
                    ui.label(format!(
                        "Запрошено: {} · Активно: {}",
                        s.requested.as_deref().unwrap_or("—"),
                        s.active.as_deref().unwrap_or("—")
                    ));
                } else if s.active.as_ref() == Some(&self.cfg.revision) {
                    appearance::copy_revision(ui, &self.cfg.revision);
                    ui.label(format!("Применена редакция: {}", self.cfg.revision));
                } else {
                    if let Some(revision) = &s.active {
                        appearance::copy_revision(ui, revision);
                    }
                    ui.label(format!(
                        "Активная редакция: {}",
                        s.active.as_deref().unwrap_or("—")
                    ));
                }
            }
            _ => {
                ui.label("Статус расширения уточняется");
            }
        }
        ui.ctx().request_repaint_after(Duration::from_millis(650));
    }

    fn record(&mut self, ctx: &egui::Context) {
        let Some(sequence) = self.recording.as_mut() else {
            return;
        };
        for event in ctx.input(|i| i.events.clone()) {
            let egui::Event::Key {
                key,
                physical_key,
                pressed: true,
                repeat: false,
                modifiers,
                ..
            } = event
            else {
                continue;
            };
            if key == Key::Escape {
                self.recording = None;
                break;
            }
            if key == Key::Enter && !sequence.is_empty() {
                self.cfg.rules[self.selected.unwrap()].sequence = sequence.clone();
                self.recording = None;
                break;
            }
            if modifiers.any() {
                continue;
            }
            if let Some(name) = physical_key.and_then(key_name) {
                if sequence.len() < 8 {
                    sequence.push(name);
                }
            }
        }
    }

    fn rule(&mut self, ui: &mut egui::Ui, i: usize) {
        let rule = &mut self.cfg.rules[i];
        ui.heading(egui::RichText::new("Настройки правила").strong());
        ui.add_space(6.0);
        appearance::checkbox(ui, &mut rule.enabled, "Правило включено");
        ui.add_space(6.0);
        ui.label("Название");
        ui.add(
            egui::TextEdit::singleline(&mut rule.name)
                .desired_width(f32::INFINITY)
                .margin(egui::Margin::symmetric(10, 7)),
        );
        ui.add_space(6.0);
        ui.horizontal_wrapped(|ui| {
            ui.label("Цепочка");
            if rule.sequence.is_empty() {
                ui.label(egui::RichText::new("—").color(MUTED));
            }
            for key in &rule.sequence {
                egui::Frame::new()
                    .fill(egui::Color32::from_gray(49))
                    .corner_radius(6)
                    .inner_margin(egui::Margin::symmetric(10, 5))
                    .show(ui, |ui| {
                        ui.label(egui::RichText::new(key.trim_start_matches("KEY_")).strong());
                    });
            }
        });
        if let Some(seq) = &self.recording {
            ui.label(format!(
                "Запись: {}   Enter — принять, Esc — отменить",
                display_keys(seq)
            ));
        } else if ui
            .add(appearance::action("Записать цепочку", SURFACE))
            .clicked()
        {
            ui.memory_mut(|m| m.stop_text_input());
            self.recording = Some(Vec::new());
        }
        ui.add_space(9.0);
        if rule.action == RuleAction::Chatgpt {
            ui.label("Отправить выделение в ChatGPT");
        } else {
            ui.label("Текст для вставки");
            ui.add(
                egui::TextEdit::multiline(&mut rule.text)
                    .desired_rows(7)
                    .margin(egui::Margin::symmetric(10, 8))
                    .desired_width(f32::INFINITY),
            );
        }
        if ui
            .add(appearance::action("Удалить правило", DANGER))
            .clicked()
        {
            self.cfg.rules.remove(i);
            self.selected = (!self.cfg.rules.is_empty()).then(|| i.min(self.cfg.rules.len() - 1));
            self.recording = None;
        }
    }

    fn chatgpt(&mut self, ui: &mut egui::Ui) {
        if let Some(result) = self.chatgpt_open.as_ref().and_then(|rx| rx.try_recv().ok()) {
            self.chatgpt_open = None;
            self.chatgpt_error = result.err().unwrap_or_default();
        }
        ui.horizontal_wrapped(|ui| {
            if ui
                .add_enabled(
                    self.chatgpt_open.is_none(),
                    appearance::action("Открыть Firefox", ACCENT),
                )
                .clicked()
            {
                self.open_firefox();
            }
            if ui
                .add(appearance::action("Добавить правило G → S", SURFACE))
                .clicked()
            {
                let i = self
                    .cfg
                    .rules
                    .iter()
                    .position(|r| r.action == RuleAction::Chatgpt)
                    .unwrap_or_else(|| {
                        self.cfg.rules.push(Rule {
                            id: core::new_id(),
                            name: "Отправить выделение в ChatGPT".into(),
                            sequence: vec!["KEY_G".into(), "KEY_S".into()],
                            text: String::new(),
                            enabled: true,
                            action: RuleAction::Chatgpt,
                        });
                        self.cfg.rules.len() - 1
                    });
                self.selected = Some(i);
                self.recording = None;
                self.tab = Tab::Combinations;
            }
        });
        if !self.chatgpt_error.is_empty() {
            ui.colored_label(ui.visuals().error_fg_color, &self.chatgpt_error);
        } else if let Some(message) = self
            .status_path
            .as_ref()
            .and_then(|path| std::fs::read_to_string(path.with_file_name("chatgpt-status")).ok())
        {
            ui.label(message);
        }
        if let Some(attempt) = self
            .status_path
            .as_ref()
            .and_then(|path| std::fs::read_to_string(path.with_file_name("chatgpt-attempt")).ok())
        {
            ui.label("Последняя попытка");
            ui.label(attempt);
        }
        ui.label("Скрипт Python");
        ui.label(
            "Сохраните изменения перед запуском. При первом запуске войдите в ChatGPT в Firefox.",
        );
        let script = self
            .cfg
            .chatgpt_script
            .get_or_insert_with(|| core::CHATGPT_SCRIPT.into());
        ui.add(
            egui::TextEdit::multiline(script)
                .code_editor()
                .desired_rows(18)
                .desired_width(f32::INFINITY),
        );
    }

    fn open_firefox(&mut self) {
        self.chatgpt_error.clear();
        let (tx, rx) = mpsc::channel();
        let revision = self.cfg.revision.clone();
        let destination = if self.hyprland {
            "io.github.itulinov.AnyKeys"
        } else {
            "org.gnome.Shell"
        };
        self.chatgpt_open = Some(rx);
        std::thread::spawn(move || {
            let result = Command::new("gdbus")
                .args([
                    "call",
                    "--session",
                    "--timeout",
                    "4",
                    "--dest",
                    destination,
                    "--object-path",
                    "/io/github/itulinov/AnyKeys",
                    "--method",
                    "io.github.itulinov.AnyKeys.OpenFirefox",
                    &revision,
                ])
                .output()
                .ok()
                .filter(|output| output.status.success())
                .ok_or("Не удалось связаться с AnyKeys.".into())
                .and_then(|output| {
                    let output = String::from_utf8_lossy(&output.stdout);
                    match output
                        .trim()
                        .strip_prefix("('")
                        .and_then(|s| s.strip_suffix("',)"))
                    {
                        Some("") => Ok(()),
                        Some(message) => Err(message.into()),
                        None => Err("Не удалось открыть Firefox.".into()),
                    }
                });
            let _ = tx.send(result);
        });
    }

    fn general(&mut self, ui: &mut egui::Ui) {
        ui.heading(egui::RichText::new("Основные настройки AnyKeys").strong());
        ui.add_space(7.0);
        appearance::card().show(ui, |ui| {
            ui.set_width(ui.available_width());
            appearance::checkbox(ui, &mut self.cfg.enabled, "AnyKeys включён");
        });
        ui.add_space(6.0);
        appearance::card().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.label(
                egui::RichText::new("Параметры управления")
                    .size(17.0)
                    .strong(),
            );
            ui.horizontal_wrapped(|ui| {
                let width = 186.0_f32.min((ui.available_width() - 8.0) / 2.0);
                ui.vertical(|ui| {
                    ui.label(egui::RichText::new("Лидер").color(MUTED));
                    ui.add_sized(
                        [width, 33.0],
                        egui::TextEdit::singleline(&mut self.cfg.leader)
                            .margin(egui::Margin::symmetric(10, 7)),
                    )
                    .on_hover_text("F1–F12, например Ctrl+F8");
                });
                ui.vertical(|ui| {
                    ui.label(egui::RichText::new("Интервал, мс").color(MUTED));
                    ui.add_sized(
                        [width, 33.0],
                        egui::DragValue::new(&mut self.cfg.timeout_ms).range(1..=10000),
                    );
                });
            });
        });
        ui.add_space(6.0);
        appearance::card().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.label(
                egui::RichText::new("Сочетания приложений")
                    .size(17.0)
                    .strong(),
            );
            ui.label(egui::RichText::new("ID = Ctrl+V или Ctrl+Shift+V").color(MUTED));
            ui.add(
                egui::TextEdit::multiline(&mut self.overrides)
                    .desired_rows(5)
                    .margin(egui::Margin::symmetric(10, 8))
                    .desired_width(f32::INFINITY),
            );
        });
        if let Some(seq) = &self.recording {
            ui.label(format!(
                "Запись: {}   Enter — принять, Esc — отменить",
                display_keys(seq)
            ));
        }
    }

    fn rules(&mut self, ui: &mut egui::Ui) {
        ui.heading(egui::RichText::new("Правила").strong());
        ui.separator();
        if ui
            .add_sized(
                [ui.available_width(), 32.0],
                appearance::action("+  Добавить", SURFACE),
            )
            .clicked()
        {
            self.selected = Some(self.cfg.rules.len());
            self.recording = None;
            self.cfg.rules.push(Rule {
                id: core::new_id(),
                name: "Новый фрагмент".into(),
                sequence: vec![],
                text: String::new(),
                enabled: true,
                action: RuleAction::Paste,
            });
        }
        egui::ScrollArea::vertical().show(ui, |ui| {
            for (i, rule) in self.cfg.rules.iter().enumerate() {
                if appearance::rule_row(ui, &rule.name, rule.enabled, self.selected == Some(i))
                    .clicked()
                {
                    self.selected = Some(i);
                    self.recording = None;
                }
            }
        });
    }
}

fn key_name(key: Key) -> Option<String> {
    let code = key.name();
    if code.len() != 1 {
        return None;
    }
    core::physical_key(code.chars().next()?)
}

fn display_keys(seq: &[String]) -> String {
    seq.iter()
        .map(|k| k.trim_start_matches("KEY_"))
        .collect::<Vec<_>>()
        .join(" → ")
}

impl eframe::App for Editor {
    fn update(&mut self, ctx: &egui::Context, _: &mut eframe::Frame) {
        use egui::ViewportCommand as Cmd;
        let maximized = ctx.input(|i| i.viewport().maximized.unwrap_or(false));
        egui::TopBottomPanel::top("title")
            .exact_height(28.0)
            .frame(
                egui::Frame::new()
                    .fill(SURFACE)
                    .inner_margin(egui::Margin::symmetric(8, 3)),
            )
            .show(ctx, |ui| {
                ui.spacing_mut().interact_size.y = 20.0;
                ui.spacing_mut().button_padding.y = 2.0;
                ui.horizontal_centered(|ui| {
                    ui.image((self.icon.id(), egui::vec2(16.0, 16.0)));
                    ui.label(egui::RichText::new("AnyKeys").strong().size(16.0));
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        let close = ui
                            .add_sized([28.0, 20.0], egui::Button::new("×"))
                            .on_hover_text("Закрыть");
                        if close.clicked() {
                            ctx.send_viewport_cmd(Cmd::Close);
                        }
                    });
                });
                let bar = ui.interact(
                    ui.max_rect().shrink2(egui::vec2(34.0, 0.0)),
                    ui.id().with("drag"),
                    egui::Sense::click_and_drag(),
                );
                if bar.double_clicked() {
                    ctx.send_viewport_cmd(Cmd::Maximized(!maximized));
                } else if bar.drag_started() {
                    ctx.send_viewport_cmd(Cmd::StartDrag);
                }
            });
        if !maximized {
            use egui::ResizeDirection::*;
            if let Some(pos) = ctx.pointer_hover_pos() {
                let rect = ctx.screen_rect();
                let direction = match (
                    pos.x < 5.0,
                    pos.x > rect.right() - 5.0,
                    pos.y < 5.0,
                    pos.y > rect.bottom() - 5.0,
                ) {
                    (true, _, true, _) => Some(NorthWest),
                    (_, true, true, _) => Some(NorthEast),
                    (true, _, _, true) => Some(SouthWest),
                    (_, true, _, true) => Some(SouthEast),
                    (true, _, _, _) => Some(West),
                    (_, true, _, _) => Some(East),
                    (_, _, true, _) => Some(North),
                    (_, _, _, true) => Some(South),
                    _ => None,
                };
                if let Some(dir) = direction {
                    if ctx.input(|i| i.pointer.primary_pressed()) {
                        ctx.send_viewport_cmd(Cmd::BeginResize(dir));
                    }
                }
            }
        }
        self.record(ctx);
        egui::TopBottomPanel::top("tabs")
            .frame(
                egui::Frame::new()
                    .fill(BACKGROUND)
                    .inner_margin(egui::Margin::symmetric(14, 8))
                    .stroke(egui::Stroke::new(1.0_f32, BORDER)),
            )
            .show(ctx, |ui| {
                ui.horizontal(|ui| {
                    for (tab, label) in [
                        (Tab::General, "Основные"),
                        (Tab::Combinations, "Комбинации"),
                        (Tab::Chatgpt, "ChatGPT"),
                    ] {
                        let fill = if self.tab == tab { ACCENT } else { SURFACE };
                        if ui.add(appearance::action(label, fill)).clicked() {
                            self.tab = tab;
                        }
                    }
                });
            });
        egui::TopBottomPanel::bottom("status")
            .frame(
                egui::Frame::new()
                    .fill(BACKGROUND)
                    .inner_margin(egui::Margin::symmetric(14, 8))
                    .stroke(egui::Stroke::new(1.0_f32, BORDER)),
            )
            .show(ctx, |ui| {
                if !self.message.is_empty() {
                    ui.label(&self.message);
                }
                ui.horizontal_wrapped(|ui| {
                    if ui
                        .add_enabled(
                            self.recording.is_none(),
                            appearance::action("Сохранить", ACCENT),
                        )
                        .clicked()
                    {
                        self.message = match self.save() {
                            Ok(()) if self.hyprland => {
                                let mode = helper_status();
                                if mode == Some(Helper::Lua)
                                    || (mode != Some(Helper::Native)
                                        && self.dir.join("capture.lua").is_file())
                                {
                                    "Сохранено. Для применения в Lua выполните: anykeys-hyprland --lua-sync && hyprctl reload".into()
                                } else {
                                    "Настройки сохранены".into()
                                }
                            }
                            Ok(()) => String::new(),
                            Err(error) => error,
                        };
                    }
                    if ui
                        .add(appearance::action("Загрузить с диска", SURFACE))
                        .clicked()
                    {
                        self.load();
                    }
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        ui.style_mut().override_text_style = Some(egui::TextStyle::Small);
                        self.status(ui);
                    });
                });
            });
        if self.tab == Tab::Combinations {
            egui::SidePanel::left("rules")
                .resizable(true)
                .default_width(195.0)
                .width_range(145.0..=280.0)
                .frame(
                    egui::Frame::new()
                        .fill(BACKGROUND)
                        .inner_margin(egui::Margin::symmetric(13, 16)),
                )
                .show(ctx, |ui| {
                    appearance::card().show(ui, |ui| {
                        ui.set_min_size(ui.available_size());
                        self.rules(ui);
                    });
                });
        }
        egui::CentralPanel::default()
            .frame(
                egui::Frame::new()
                    .fill(BACKGROUND)
                    .inner_margin(egui::Margin::symmetric(16, 16)),
            )
            .show(ctx, |ui| {
                egui::ScrollArea::vertical()
                    .auto_shrink([false, false])
                    .show(ui, |ui| match self.tab {
                        Tab::General => self.general(ui),
                        Tab::Chatgpt => self.chatgpt(ui),
                        Tab::Combinations => {
                            if let Some(i) = self.selected {
                                self.rule(ui, i);
                            }
                        }
                    });
            });
    }
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args_os().skip(1);
    match (args.next(), args.next()) {
        (None, None) if tray::is_hyprland() => return tray::run(),
        (None, None) => {
            if let Some(runtime) = xdg("XDG_RUNTIME_DIR") {
                match std::fs::remove_file(runtime.join("anykeys/stopped")) {
                    Ok(()) => {}
                    Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
                    Err(error) => {
                        let message = format!("Не удалось возобновить работу AnyKeys: {error}");
                        return Err(message.into());
                    }
                }
            }
            return Ok(());
        }
        (Some(arg), None) if arg == "--settings" => {}
        _ => return Err("Неизвестные параметры запуска AnyKeys".into()),
    }

    let icon = eframe::icon_data::from_png_bytes(include_bytes!("../../../icon/default.png"))
        .expect("bundled icon");
    let image = egui::ColorImage::from_rgba_unmultiplied(
        [icon.width as usize, icon.height as usize],
        &icon.rgba,
    );
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([840.0, 638.0])
            .with_decorations(false)
            .with_icon(icon)
            .with_app_id("anykeys"),
        ..Default::default()
    };
    eframe::run_native(
        "AnyKeys",
        options,
        Box::new(move |cc| {
            appearance::apply(&cc.egui_ctx);
            Ok(Box::new(Editor::new(cc.egui_ctx.load_texture(
                "anykeys",
                image,
                Default::default(),
            ))))
        }),
    )?;
    Ok(())
}

#[test]
#[ignore = "requires permission to bind a Unix datagram socket"]
fn distinguishes_running_helper_from_stale_socket() {
    let path = std::env::temp_dir().join(format!("anykeys-test-{}.sock", std::process::id()));
    let listener = std::os::unix::net::UnixDatagram::bind(&path).unwrap();
    assert_eq!(probe_helper(&path), Some(Helper::Native));
    drop(listener);
    assert_eq!(probe_helper(&path), Some(Helper::Offline));
    std::fs::remove_file(&path).unwrap();
    let lua = path.with_extension("lua.sock");
    let listener = std::os::unix::net::UnixDatagram::bind(&lua).unwrap();
    assert_eq!(probe_helper(&path), Some(Helper::Lua));
    drop(listener);
    assert_eq!(probe_helper(&path), Some(Helper::Offline));
    std::fs::remove_file(lua).unwrap();
}
