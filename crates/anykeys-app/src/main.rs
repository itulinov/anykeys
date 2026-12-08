use anykeys_core::{self as core, Config, Rule};
use eframe::egui::{self, Key};
use std::collections::BTreeMap;
use std::path::PathBuf;
use std::process::Command;
use std::sync::mpsc::{self, Receiver};
use std::time::Duration;

struct Editor {
    icon: egui::TextureHandle,
    dir: PathBuf,
    cfg: Config,
    original: Option<Vec<u8>>,
    selected: Option<usize>,
    recording: Option<Vec<String>>,
    overrides: String,
    message: String,
    extension_active: Option<bool>,
    check: Option<Receiver<Option<bool>>>,
    last_check: f64,
    status_path: Option<PathBuf>,
}

fn xdg(var: &str) -> Option<PathBuf> {
    std::env::var_os(var)
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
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
            dir,
            cfg: core::parse(core::DEFAULT.as_bytes()).expect("bundled config"),
            original: None,
            selected: None,
            recording: None,
            overrides: String::new(),
            message: String::new(),
            extension_active: None,
            check: None,
            last_check: -10.0,
            status_path: xdg("XDG_RUNTIME_DIR").map(|p| p.join("anykeys/status.json")),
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
                    ui.label(format!("Применена редакция: {}", self.cfg.revision));
                } else {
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
        ui.label("Название");
        ui.text_edit_singleline(&mut rule.name);
        ui.checkbox(&mut rule.enabled, "Правило включено");
        ui.label(format!("Цепочка: {}", display_keys(&rule.sequence)));
        if let Some(seq) = &self.recording {
            ui.label(format!(
                "Запись: {}   Enter — принять, Esc — отменить",
                display_keys(seq)
            ));
        } else if ui.button("Записать цепочку").clicked() {
            ui.memory_mut(|m| m.stop_text_input());
            self.recording = Some(Vec::new());
        }
        ui.label("Текст для вставки");
        ui.add(
            egui::TextEdit::multiline(&mut rule.text)
                .desired_rows(5)
                .desired_width(f32::INFINITY),
        );
        if ui.button("Удалить правило").clicked() {
            self.cfg.rules.remove(i);
            self.selected = (!self.cfg.rules.is_empty()).then(|| i.min(self.cfg.rules.len() - 1));
            self.recording = None;
        }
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
            .show(ctx, |ui| {
                ui.horizontal_centered(|ui| {
                    ui.image((self.icon.id(), egui::vec2(20.0, 20.0)));
                    ui.label("AnyKeys");
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        ui.spacing_mut().item_spacing.x = 0.0;
                        for (label, hint, command) in [
                            ("×", "Закрыть", Cmd::Close),
                            ("□", "Изменить размер окна", Cmd::Maximized(!maximized)),
                            ("−", "Свернуть", Cmd::Minimized(true)),
                        ] {
                            let response = ui
                                .add_sized([28.0, 20.0], egui::Button::new(label))
                                .on_hover_text(hint);
                            if response.clicked() {
                                ctx.send_viewport_cmd(command);
                            }
                        }
                    });
                });
                let bar = ui.interact(
                    ui.max_rect().shrink2(egui::vec2(90.0, 0.0)),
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
        egui::TopBottomPanel::bottom("status").show(ctx, |ui| {
            ui.horizontal(|ui| {
                if ui
                    .add_enabled(self.recording.is_none(), egui::Button::new("Сохранить"))
                    .clicked()
                {
                    self.message = self.save().err().unwrap_or_else(|| "Файл сохранён".into());
                }
                if ui.button("Загрузить с диска").clicked() {
                    self.load();
                }
                ui.label(&self.message);
            });
            self.status(ui);
        });
        egui::SidePanel::left("rules")
            .resizable(true)
            .show(ctx, |ui| {
                ui.heading("Фрагменты");
                if ui.button("Добавить").clicked() {
                    self.selected = Some(self.cfg.rules.len());
                    self.recording = None;
                    self.cfg.rules.push(Rule {
                        id: core::new_id(),
                        name: "Новый фрагмент".into(),
                        sequence: vec![],
                        text: String::new(),
                        enabled: true,
                    });
                }
                egui::ScrollArea::vertical().show(ui, |ui| {
                    for (i, r) in self.cfg.rules.iter().enumerate() {
                        if ui
                            .selectable_label(self.selected == Some(i), &r.name)
                            .clicked()
                        {
                            self.selected = Some(i);
                            self.recording = None;
                        }
                    }
                });
            });
        egui::CentralPanel::default().show(ctx, |ui| {
            egui::ScrollArea::vertical().show(ui, |ui| {
                if let Some(i) = self.selected {
                    self.rule(ui, i);
                }
                ui.separator();
                ui.heading("Настройки вставки");
                ui.checkbox(&mut self.cfg.enabled, "AnyKeys включён");
                ui.horizontal(|ui| {
                    ui.label("Лидер");
                    ui.text_edit_singleline(&mut self.cfg.leader)
                        .on_hover_text("F1–F12, например Ctrl+F8");
                });
                ui.horizontal(|ui| {
                    ui.label("Интервал, мс");
                    ui.add(egui::DragValue::new(&mut self.cfg.timeout_ms).range(1..=10000));
                });
                ui.label("Сочетания приложений · ID = Ctrl+V или Ctrl+Shift+V");
                ui.add(
                    egui::TextEdit::multiline(&mut self.overrides)
                        .desired_rows(2)
                        .desired_width(f32::INFINITY),
                );
            });
        });
    }
}

fn main() -> eframe::Result {
    let icon = eframe::icon_data::from_png_bytes(include_bytes!("../../../icon/anykeys.png"))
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
            Ok(Box::new(Editor::new(cc.egui_ctx.load_texture(
                "anykeys",
                image,
                Default::default(),
            ))))
        }),
    )
}
