use eframe::egui::{self, Color32, CornerRadius, FontFamily, FontId, Stroke, TextStyle};

pub const BACKGROUND: Color32 = Color32::from_rgb(25, 25, 26);
pub const SURFACE: Color32 = Color32::from_rgb(35, 35, 36);
pub const BORDER: Color32 = Color32::from_rgb(57, 57, 59);
pub const MUTED: Color32 = Color32::from_rgb(183, 183, 187);
pub const ACCENT: Color32 = Color32::from_rgb(195, 79, 0);
pub const DANGER: Color32 = Color32::from_rgb(103, 37, 34);

pub fn apply(ctx: &egui::Context) {
    let mut style = egui::Style::default();
    style.visuals = egui::Visuals::dark();
    style.visuals.panel_fill = BACKGROUND;
    style.visuals.window_fill = SURFACE;
    style.visuals.extreme_bg_color = Color32::from_rgb(19, 19, 20);
    style.visuals.override_text_color = Some(Color32::from_rgb(246, 246, 247));
    style.visuals.selection.bg_fill = ACCENT;
    style.visuals.selection.stroke = Stroke::new(1.0_f32, Color32::WHITE);
    style.spacing.item_spacing = egui::vec2(8.0, 7.0);
    style.spacing.button_padding = egui::vec2(11.0, 6.0);
    style.spacing.interact_size.y = 25.0;
    for (kind, size) in [
        (TextStyle::Small, 12.0),
        (TextStyle::Body, 14.0),
        (TextStyle::Button, 14.0),
        (TextStyle::Heading, 21.0),
    ] {
        style
            .text_styles
            .insert(kind, FontId::new(size, FontFamily::Proportional));
    }

    let widgets = &mut style.visuals.widgets;
    for (widget, surface, border) in [
        (&mut widgets.noninteractive, BACKGROUND, BORDER),
        (&mut widgets.inactive, SURFACE, BORDER),
        (
            &mut widgets.hovered,
            Color32::from_gray(49),
            Color32::from_gray(94),
        ),
        (
            &mut widgets.active,
            Color32::from_gray(51),
            Color32::from_rgb(255, 142, 65),
        ),
    ] {
        widget.corner_radius = CornerRadius::same(7);
        widget.bg_fill = surface;
        widget.weak_bg_fill = surface;
        widget.bg_stroke = Stroke::new(1.0_f32, border);
    }
    ctx.set_style(style);
}

pub fn card() -> egui::Frame {
    egui::Frame::new()
        .fill(SURFACE)
        .stroke(Stroke::new(1.0_f32, BORDER))
        .corner_radius(10)
        .inner_margin(egui::Margin::symmetric(16, 11))
}

pub fn action(label: &str, fill: Color32) -> egui::Button<'_> {
    egui::Button::new(egui::RichText::new(label).strong())
        .fill(fill)
        .min_size(egui::vec2(0.0, 32.0))
}

pub fn checkbox(ui: &mut egui::Ui, checked: &mut bool, label: &str) {
    ui.scope(|ui| {
        ui.spacing_mut().icon_width = 22.0;
        ui.spacing_mut().icon_width_inner = 5.0;
        if *checked {
            let widgets = &mut ui.visuals_mut().widgets;
            for widget in [
                &mut widgets.inactive,
                &mut widgets.hovered,
                &mut widgets.active,
            ] {
                widget.bg_fill = ACCENT;
                widget.bg_stroke = Stroke::new(1.0_f32, ACCENT);
                widget.fg_stroke = Stroke::new(1.8_f32, Color32::WHITE);
            }
        }
        ui.checkbox(checked, label);
    });
}

pub fn rule_row(ui: &mut egui::Ui, name: &str, enabled: bool, selected: bool) -> egui::Response {
    let (rect, response) =
        ui.allocate_exact_size(egui::vec2(ui.available_width(), 32.0), egui::Sense::click());
    response.widget_info(|| {
        egui::WidgetInfo::selected(
            egui::WidgetType::SelectableLabel,
            ui.is_enabled(),
            selected,
            name,
        )
    });
    let surface = if selected {
        ACCENT
    } else {
        ui.style().interact(&response).weak_bg_fill
    };
    let color = if enabled || selected {
        Color32::WHITE
    } else {
        MUTED
    };
    let painter = ui.painter();
    painter.rect_filled(rect, 7, surface);
    let center = egui::pos2(rect.left() + 16.0, rect.center().y);
    let stroke = Stroke::new(1.3_f32, color);
    if enabled {
        painter.circle_stroke(center, 6.5, stroke);
        painter.add(egui::Shape::line(
            vec![
                center + egui::vec2(-3.0, 0.0),
                center + egui::vec2(-1.0, 2.0),
                center + egui::vec2(3.0, -2.0),
            ],
            stroke,
        ));
    } else {
        for slope in [-1.0, 1.0] {
            let offset = egui::vec2(4.0, 4.0 * slope);
            painter.line_segment([center - offset, center + offset], stroke);
        }
    }

    let mut text = egui::text::LayoutJob::simple_singleline(
        name.to_owned(),
        TextStyle::Button.resolve(ui.style()),
        color,
    );
    text.wrap.max_width = (rect.width() - 40.0).max(0.0);
    text.wrap.max_rows = 1;
    text.wrap.break_anywhere = true;
    let galley = ui.fonts(|fonts| fonts.layout_job(text));
    painter.galley(
        egui::pos2(rect.left() + 31.0, rect.center().y - galley.size().y / 2.0),
        galley,
        color,
    );
    response
}

pub fn copy_revision(ui: &mut egui::Ui, revision: &str) {
    let label = "Скопировать идентификатор редакции";
    let button = ui
        .add(egui::Button::new("").min_size(egui::vec2(28.0, 26.0)))
        .on_hover_text(label);
    button.widget_info(|| {
        egui::WidgetInfo::labeled(egui::WidgetType::Button, ui.is_enabled(), label)
    });
    let center = button.rect.center();
    let size = egui::vec2(9.0, 11.0);
    for offset in [egui::vec2(-2.0, -2.0), egui::vec2(2.0, 2.0)] {
        let rect = egui::Rect::from_center_size(center + offset, size);
        ui.painter().rect(
            rect,
            1,
            ui.style().interact(&button).weak_bg_fill,
            Stroke::new(1.0_f32, Color32::WHITE),
            egui::StrokeKind::Inside,
        );
    }
    if button.clicked() {
        ui.ctx().copy_text(revision.to_owned());
    }
}
