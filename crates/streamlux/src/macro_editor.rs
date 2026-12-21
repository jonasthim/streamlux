//! Edit complete action trees in the native editor without losing imported settings.
use crate::actions::{self, ACTIONS};
use eframe::egui;
use serde_json::{Value, json};
use streamlux_core::{BindingEditor, Workspace};
use streamlux_platform::{applications::Catalog, system::Action as SystemAction};

fn can_select(kind: &str, gesture: bool) -> bool {
    if matches!(
        kind,
        "key_gestures"
            | "audio_mixer"
            | "audio_mixer_channel"
            | "media_rack"
            | "media_dial"
            | "ha_room_channel"
            | "ha_room"
            | "claude_rack"
            | "claude_session_channel"
            | "plugin"
    ) {
        return false;
    }
    if !gesture
        && matches!(
            kind,
            "sequence" | "sequence_switch" | "random_action" | "hotkey_switch" | "empty"
        )
    {
        return false;
    }
    if gesture && kind == "delay" {
        return false;
    }
    !SystemAction::from_kind(kind).is_some_and(SystemAction::requires_hold)
}
fn new_step() -> BindingEditor {
    BindingEditor::new("delay", "", "500")
}
fn branch() -> BindingEditor {
    BindingEditor::new("sequence", "", "")
}
fn pick_kind(ui: &mut egui::Ui, binding: &mut BindingEditor, gesture: bool) {
    let mut choice = None;
    egui::ComboBox::from_id_salt("kind")
        .selected_text(actions::label(binding))
        .width(ui.available_width())
        .show_ui(ui, |ui| {
            let mut categories: Vec<_> = ACTIONS
                .iter()
                .filter(|action| can_select(action.kind, gesture))
                .map(|action| action.category)
                .collect();
            categories.sort_unstable();
            categories.dedup();
            for category in categories {
                ui.label(egui::RichText::new(category).strong());
                for action in ACTIONS.iter().filter(|action| {
                    action.category == category && can_select(action.kind, gesture)
                }) {
                    if ui
                        .selectable_label(binding.kind == action.kind, action.label)
                        .clicked()
                    {
                        choice = Some(action);
                    }
                }
            }
        });
    if let Some(action) = choice
        && binding.kind != action.kind
    {
        *binding = BindingEditor::new(action.kind, "", action.default);
    }
}
fn settings_editor(ui: &mut egui::Ui, binding: &mut BindingEditor) {
    let id = ui.scope_id().with(("step-settings", binding.kind.as_str()));
    let original = serde_json::to_string_pretty(&binding.settings()).unwrap_or_default();
    let mut draft = ui
        .data_mut(|data| data.get_temp::<(String, String)>(id))
        .filter(|(_, previous)| previous == &original)
        .map(|(draft, _)| draft)
        .unwrap_or_else(|| original.clone());
    egui::CollapsingHeader::new("Action settings")
        .id_salt(id)
        .show(ui, |ui| {
            if ui
                .add(
                    egui::TextEdit::multiline(&mut draft)
                        .desired_rows(3)
                        .desired_width(f32::INFINITY)
                        .code_editor(),
                )
                .changed()
                && let Ok(value) = serde_json::from_str::<Value>(&draft)
                && value.is_object()
            {
                binding.replace_settings(value);
            }
            if !serde_json::from_str::<Value>(&draft).is_ok_and(|value| value.is_object()) {
                ui.colored_label(egui::Color32::LIGHT_RED, "Enter a JSON settings object");
            }
        });
    let current = serde_json::to_string_pretty(&binding.settings()).unwrap_or_default();
    ui.data_mut(|data| data.insert_temp(id, (draft, current)));
}
fn step(
    ui: &mut egui::Ui,
    binding: &mut BindingEditor,
    gesture: bool,
    apps: &Catalog,
    workspace: &Workspace,
) {
    pick_kind(ui, binding, gesture);
    if binding.kind == "empty" {
        return;
    }
    if crate::keyboard_editor::supported(&binding.kind) {
        crate::keyboard_editor::edit(ui, binding);
        return;
    }
    ui.add(
        egui::TextEdit::singleline(&mut binding.title)
            .hint_text("Optional title")
            .desired_width(f32::INFINITY),
    );
    if matches!(
        binding.kind.as_str(),
        "sequence" | "sequence_switch" | "random_action"
    ) && gesture
    {
        edit(ui, binding, apps, workspace);
        return;
    }
    if binding.kind == "delay" {
        let mut value = binding.value.parse::<u64>().unwrap_or(500).min(60_000);
        if ui
            .add(
                egui::DragValue::new(&mut value)
                    .range(0..=60_000)
                    .suffix(" ms"),
            )
            .changed()
        {
            binding.value = value.to_string();
        }
        return;
    }
    if matches!(binding.kind.as_str(), "app" | "close_app") {
        let mut value = binding.value.clone();
        egui::ComboBox::from_id_salt("application")
            .selected_text(apps.get(&value).map(|app| app.name.as_str()).unwrap_or(
                if value.is_empty() {
                    "Choose application"
                } else {
                    &value
                },
            ))
            .width(ui.available_width())
            .show_ui(ui, |ui| {
                for app in apps.entries.iter().filter(|app| app.visible) {
                    ui.selectable_value(&mut value, app.id.clone(), &app.name);
                }
            });
        binding.value = value;
    } else if matches!(binding.kind.as_str(), "page" | "switch_profile") {
        let values = if binding.kind == "page" {
            workspace.pages()
        } else {
            workspace.profiles()
        };
        let selected = values
            .iter()
            .find(|value| value["id"] == binding.value)
            .and_then(|value| value["name"].as_str())
            .unwrap_or("Choose destination");
        egui::ComboBox::from_id_salt("destination")
            .selected_text(selected)
            .width(ui.available_width())
            .show_ui(ui, |ui| {
                for value in values {
                    if let Some(id) = value["id"].as_str() {
                        ui.selectable_value(
                            &mut binding.value,
                            id.to_owned(),
                            value["name"].as_str().unwrap_or("Destination"),
                        );
                    }
                }
            });
    } else if !matches!(
        binding.kind.as_str(),
        "mute"
            | "play"
            | "prev_track"
            | "next_track"
            | "media_stop"
            | "media_mute"
            | "media_shuffle"
            | "media_repeat"
            | "media_restart"
            | "back"
            | "next"
            | "previous"
            | "page_home"
            | "page_history"
            | "session_lock"
            | "screen_off"
            | "keep_awake"
    ) {
        ui.add(
            egui::TextEdit::singleline(&mut binding.value)
                .hint_text("Action value or destination")
                .desired_width(f32::INFINITY),
        );
    }
    if matches!(binding.kind.as_str(), "audio_device" | "audio_app") {
        let mut operation = binding
            .setting("audio_operation")
            .and_then(Value::as_str)
            .unwrap_or("adjust")
            .to_owned();
        egui::ComboBox::from_id_salt("audio-operation")
            .selected_text(&operation)
            .show_ui(ui, |ui| {
                for name in ["adjust", "set", "toggle"] {
                    ui.selectable_value(&mut operation, name.into(), name);
                }
            });
        binding.set_setting("audio_operation", json!(operation));
    }
    settings_editor(ui, binding);
}
fn list(ui: &mut egui::Ui, binding: &mut BindingEditor, apps: &Catalog, workspace: &Workspace) {
    let mut steps = binding.steps();
    let mut movement = None;
    let mut remove = None;
    let count = steps.len();
    for (index, child) in steps.iter_mut().enumerate() {
        ui.push_id(index, |ui| {
            ui.horizontal(|ui| {
                ui.label(egui::RichText::new(format!("Step {}", index + 1)).strong());
                if ui.add_enabled(index > 0, egui::Button::new("↑")).clicked() {
                    movement = Some((index, index - 1));
                }
                if ui
                    .add_enabled(index + 1 < count, egui::Button::new("↓"))
                    .clicked()
                {
                    movement = Some((index, index + 1));
                }
                if ui.small_button("Remove").clicked() {
                    remove = Some(index);
                }
            });
            step(ui, child, false, apps, workspace);
            ui.separator();
        });
    }
    if let Some((from, to)) = movement
        && to < steps.len()
    {
        steps.swap(from, to);
    }
    if let Some(index) = remove {
        steps.remove(index);
    }
    if ui
        .add_enabled(steps.len() < 32, egui::Button::new("Add action"))
        .clicked()
    {
        steps.push(new_step());
    }
    binding.replace_steps(steps);
}
pub fn edit(ui: &mut egui::Ui, binding: &mut BindingEditor, apps: &Catalog, workspace: &Workspace) {
    match binding.kind.as_str() {
        "sequence" => list(ui, binding, apps, workspace),
        "random_action" => {
            let mut avoid = binding.setting("avoid_repeat").and_then(Value::as_bool) == Some(true);
            if ui
                .checkbox(&mut avoid, "Avoid repeating the previous action")
                .changed()
            {
                binding.set_setting("avoid_repeat", json!(avoid));
            }
            list(ui, binding, apps, workspace);
        }
        "sequence_switch" => {
            let mut steps = binding.steps();
            steps.resize_with(2, branch);
            for (index, branch) in steps.iter_mut().enumerate() {
                ui.push_id(("branch", index), |ui| {
                    ui.label(
                        egui::RichText::new(if index == 0 {
                            "First branch"
                        } else {
                            "Second branch"
                        })
                        .strong(),
                    );
                    ui.add(
                        egui::TextEdit::singleline(&mut branch.title)
                            .hint_text("Branch title")
                            .desired_width(f32::INFINITY),
                    );
                    list(ui, branch, apps, workspace);
                });
            }
            binding.replace_steps(steps);
        }
        "key_gestures" => {
            let mut steps = binding.steps();
            steps.resize_with(3, || BindingEditor::new("empty", "", ""));
            for (index, child) in steps.iter_mut().enumerate() {
                ui.push_id(("gesture", index), |ui| {
                    ui.label(
                        egui::RichText::new(["Press", "Double press", "Hold"][index]).strong(),
                    );
                    step(ui, child, true, apps, workspace);
                    ui.separator();
                });
            }
            binding.replace_steps(steps);
        }
        _ => {}
    }
}
