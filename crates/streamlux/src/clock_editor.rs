use eframe::egui;
use streamlux_core::{BindingEditor, clock};

pub fn edit(ui: &mut egui::Ui, binding: &mut BindingEditor, infobar: bool) {
    ui.label(if infobar {
        "Time zone"
    } else {
        "Time zones (comma separated)"
    });
    if ui
        .add(egui::TextEdit::singleline(&mut binding.value).hint_text("Local or Europe/Stockholm"))
        .changed()
    {
        binding.set_setting("clock_selected", serde_json::json!(0));
    }
    let settings = binding.settings();
    let mut format = clock::format(&settings).to_owned();
    if infobar && format == "analog" {
        format = "24h".into();
    }
    egui::ComboBox::from_id_salt("clock-format")
        .selected_text(match format.as_str() {
            "12h" => "12-hour",
            "analog" => "Analog",
            _ => "24-hour",
        })
        .show_ui(ui, |ui| {
            ui.selectable_value(&mut format, "24h".into(), "24-hour");
            ui.selectable_value(&mut format, "12h".into(), "12-hour");
            if !infobar {
                ui.selectable_value(&mut format, "analog".into(), "Analog");
            }
        });
    if format != clock::format(&settings) {
        binding.set_setting("clock_format", serde_json::json!(format));
    }
    if format != "analog" {
        let mut seconds = binding
            .setting("clock_seconds")
            .and_then(serde_json::Value::as_bool)
            == Some(true);
        if ui.checkbox(&mut seconds, "Show seconds").changed() {
            binding.set_setting("clock_seconds", serde_json::json!(seconds));
        }
    }
    match clock::zones(&binding.value) {
        Ok(zones) if !infobar || zones.len() == 1 => {
            let reading = clock::reading(binding);
            ui.label(format!("{} · {}", reading.caption, reading.text));
        }
        Ok(_) => {
            ui.colored_label(
                egui::Color32::LIGHT_RED,
                "Choose one time zone for the Infobar",
            );
        }
        Err(error) => {
            ui.colored_label(egui::Color32::LIGHT_RED, error);
        }
    }
}
