use eframe::egui;
use streamlux_core::TitleStyle;

pub fn edit(ui: &mut egui::Ui, style: &mut TitleStyle) {
    egui::ComboBox::from_id_salt("title-position")
        .selected_text(style.position.as_deref().unwrap_or("Automatic position"))
        .show_ui(ui, |ui| {
            ui.selectable_value(&mut style.position, None, "Automatic position");
            for (value, label) in [("top", "Top"), ("middle", "Middle"), ("bottom", "Bottom")] {
                ui.selectable_value(&mut style.position, Some(value.into()), label);
            }
        });
    let mut font_size = style.size.unwrap_or(12);
    let mut custom_size = style.size.is_some();
    ui.horizontal(|ui| {
        if ui.checkbox(&mut custom_size, "Font size").changed() {
            style.size = custom_size.then_some(font_size);
        }
        if ui
            .add_enabled(
                custom_size,
                egui::DragValue::new(&mut font_size).range(4..=72),
            )
            .changed()
        {
            style.size = Some(font_size);
        }
    });
    let original = style.family.clone().unwrap_or_default();
    let draft_id = ui.scope_id().with("title-family-draft");
    let mut family = ui
        .data_mut(|data| data.get_temp::<(String, String)>(draft_id))
        .filter(|(_, previous)| previous == &original)
        .map(|(draft, _)| draft)
        .unwrap_or(original);
    if ui
        .add(egui::TextEdit::singleline(&mut family).hint_text("Automatic font family"))
        .changed()
    {
        style.family =
            (!family.trim().is_empty()).then(|| family.trim().chars().take(128).collect());
    }
    ui.data_mut(|data| {
        data.insert_temp(draft_id, (family, style.family.clone().unwrap_or_default()))
    });
    egui::ComboBox::from_id_salt("title-typography")
        .selected_text(
            style
                .font_style
                .as_deref()
                .unwrap_or("Automatic font style"),
        )
        .show_ui(ui, |ui| {
            ui.selectable_value(&mut style.font_style, None, "Automatic font style");
            for value in ["Regular", "Bold", "Italic", "Bold Italic"] {
                ui.selectable_value(&mut style.font_style, Some(value.into()), value);
            }
        });
    ui.horizontal(|ui| {
        let mut custom = style.color.is_some();
        let mut color = style.rgb();
        if ui.checkbox(&mut custom, "Text color").changed() {
            style.color =
                custom.then(|| format!("#{:02x}{:02x}{:02x}", color[0], color[1], color[2]));
        }
        if custom && ui.color_edit_button_srgb(&mut color).changed() {
            style.color = Some(format!("#{:02x}{:02x}{:02x}", color[0], color[1], color[2]));
        }
    });
    egui::ComboBox::from_id_salt("title-underline")
        .selected_text(match style.underline {
            None => "Automatic underline",
            Some(true) => "Underline",
            Some(false) => "No underline",
        })
        .show_ui(ui, |ui| {
            ui.selectable_value(&mut style.underline, None, "Automatic underline");
            ui.selectable_value(&mut style.underline, Some(true), "Underline");
            ui.selectable_value(&mut style.underline, Some(false), "No underline");
        });
    let mut outline = style.outline.unwrap_or(0);
    let mut custom_outline = style.outline.is_some();
    ui.horizontal(|ui| {
        if ui.checkbox(&mut custom_outline, "Outline").changed() {
            style.outline = custom_outline.then_some(outline);
        }
        if ui
            .add_enabled(
                custom_outline,
                egui::DragValue::new(&mut outline).range(0..=8),
            )
            .changed()
        {
            style.outline = Some(outline);
        }
    });
    if ui.button("Reset styling").clicked() {
        *style = TitleStyle::default();
    }
}
