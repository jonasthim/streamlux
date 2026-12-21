//! Keyboard actions can be entered directly or captured while the editor has focus.
use eframe::egui::{self, Key, Modifiers};
use serde_json::{Value, json};
use std::collections::BTreeSet;
use streamlux_core::BindingEditor;

pub fn supported(kind: &str) -> bool {
    matches!(
        kind,
        "hotkey" | "hotkey_switch" | "key_macro" | "paste_text" | "type_text" | "scroll"
    )
}
fn key_name(key: Key) -> Option<String> {
    let name = match key {
        Key::ArrowUp => "Up",
        Key::ArrowDown => "Down",
        Key::ArrowLeft => "Left",
        Key::ArrowRight => "Right",
        Key::Enter => "Return",
        Key::Backspace => "BackSpace",
        Key::PageUp => "Page_Up",
        Key::PageDown => "Page_Down",
        Key::Space => "space",
        Key::Colon => "colon",
        Key::Comma => "comma",
        Key::Backslash => "backslash",
        Key::Slash => "slash",
        Key::Pipe => "bar",
        Key::Questionmark => "question",
        Key::Exclamationmark => "exclam",
        Key::OpenBracket => "bracketleft",
        Key::CloseBracket => "bracketright",
        Key::OpenCurlyBracket => "braceleft",
        Key::CloseCurlyBracket => "braceright",
        Key::Backtick => "grave",
        Key::Minus => "minus",
        Key::Period => "period",
        Key::Plus => "plus",
        Key::Equals => "equal",
        Key::Semicolon => "semicolon",
        Key::Quote => "apostrophe",
        Key::Copy | Key::Cut | Key::Paste => return None,
        _ => key.name(),
    }
    .to_owned();
    Some(
        if name.len() == 1 && name.as_bytes()[0].is_ascii_alphabetic() {
            name.to_ascii_lowercase()
        } else {
            name
        },
    )
}
fn modifier_names(mods: Modifiers) -> Vec<&'static str> {
    [
        (mods.ctrl, "Ctrl"),
        (mods.shift, "Shift"),
        (mods.alt, "Alt"),
        (mods.mac_cmd, "Super"),
    ]
    .into_iter()
    .filter_map(|(down, name)| down.then_some(name))
    .collect()
}
fn shortcut(ui: &mut egui::Ui, value: &mut String) {
    let id = ui.scope_id().with("shortcut-capture");
    let mut capture = ui
        .data_mut(|data| data.get_temp::<bool>(id))
        .unwrap_or(false);
    if capture {
        let event = ui.input_mut(|input| {
            let event = input.events.iter().find_map(|event| match event {
                egui::Event::Key {
                    key,
                    pressed: true,
                    repeat: false,
                    modifiers,
                    ..
                } => Some((*key, *modifiers)),
                _ => None,
            });
            input
                .events
                .retain(|event| !matches!(event, egui::Event::Key { .. } | egui::Event::Text(_)));
            event
        });
        if let Some((key, mods)) = event
            && let Some(key) = key_name(key)
        {
            let mut parts: Vec<String> = modifier_names(mods)
                .into_iter()
                .map(str::to_owned)
                .collect();
            parts.push(key);
            *value = parts.join("+");
            capture = false;
        }
        if !ui.input(|input| input.focused) {
            capture = false;
        }
    }
    ui.horizontal(|ui| {
        let editor = ui.add(
            egui::TextEdit::singleline(value)
                .hint_text("Ctrl+Shift+S")
                .desired_width((ui.available_width() - 85.0).max(100.0)),
        );
        if ui
            .button(if capture { "Cancel" } else { "Capture" })
            .clicked()
        {
            capture = !capture;
            if capture {
                editor.request_focus();
            }
        }
    });
    if capture {
        ui.label("Press the desired key combination");
    }
    ui.data_mut(|data| data.insert_temp(id, capture));
    if !value.is_empty() && streamlux_core::keyboard::shortcut_keys(value).is_err() {
        ui.colored_label(
            egui::Color32::LIGHT_RED,
            "Enter a key combination using + between modifiers",
        );
    }
}

#[derive(Clone, Default)]
struct Recording {
    active: bool,
    events: Vec<(String, bool)>,
    held: Vec<String>,
    modifiers: BTreeSet<String>,
}
impl Recording {
    fn key(&mut self, key: String, down: bool) {
        if down {
            if !self.held.contains(&key) {
                self.held.push(key.clone());
                self.events.push((key, true));
            }
        } else if let Some(index) = self.held.iter().position(|held| held == &key) {
            self.held.remove(index);
            self.events.push((key, false));
        }
    }
    fn sync_modifiers(&mut self, mods: Modifiers) {
        let next: BTreeSet<_> = [
            (mods.ctrl, "Control_L"),
            (mods.shift, "Shift_L"),
            (mods.alt, "Alt_L"),
            (mods.mac_cmd, "Super_L"),
        ]
        .into_iter()
        .filter_map(|(down, key)| down.then_some(key.to_owned()))
        .collect();
        let released: Vec<_> = self.modifiers.difference(&next).cloned().collect();
        let pressed: Vec<_> = next.difference(&self.modifiers).cloned().collect();
        for key in released {
            self.key(key, false);
        }
        for key in pressed {
            self.key(key, true);
        }
        self.modifiers = next;
    }
    fn finish(&mut self) -> Value {
        for key in self.held.drain(..).rev() {
            self.events.push((key, false));
        }
        self.active = false;
        json!(self.events)
    }
}
fn macro_keys(ui: &mut egui::Ui, binding: &mut BindingEditor) {
    let id = ui.scope_id().with("macro-capture");
    let mut recording = ui
        .data_mut(|data| data.get_temp::<Recording>(id))
        .unwrap_or_default();
    if recording.active {
        let events = ui.input_mut(|input| {
            let events = input.events.clone();
            input
                .events
                .retain(|event| !matches!(event, egui::Event::Key { .. } | egui::Event::Text(_)));
            events
        });
        for event in events {
            if recording.events.len() + recording.held.len() >= 960 {
                binding.set_setting("macro_events", recording.finish());
                break;
            }
            if let egui::Event::Key {
                key,
                pressed,
                repeat: false,
                modifiers,
                ..
            } = event
                && let Some(name) = key_name(key)
            {
                recording.sync_modifiers(modifiers);
                recording.key(name, pressed);
            }
        }
        if recording.active {
            recording.sync_modifiers(ui.input(|input| input.modifiers));
            if !ui.input(|input| input.focused) {
                binding.set_setting("macro_events", recording.finish());
            }
        }
    }
    let response = ui.button(if recording.active {
        "Stop recording"
    } else {
        "Record keyboard macro"
    });
    if response.clicked() {
        if recording.active {
            binding.set_setting("macro_events", recording.finish());
        } else {
            recording = Recording {
                active: true,
                ..Default::default()
            };
        }
    }
    if recording.active {
        let focus = ui.add(
            egui::Label::new(
                "Keys are recorded while this editor has focus. Click Stop recording to finish.",
            )
            .sense(egui::Sense::focusable_noninteractive()),
        );
        if response.clicked() {
            focus.request_focus();
        }
        ui.label(format!("{} key events", recording.events.len()));
    } else {
        let events = binding
            .setting("macro_events")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        ui.label(format!("{} recorded events", events.len()));
        egui::CollapsingHeader::new("Recorded keys").show(ui, |ui| {
            egui::ScrollArea::vertical()
                .max_height(150.0)
                .show(ui, |ui| {
                    for event in &events {
                        ui.label(format!(
                            "{} {}",
                            event[0].as_str().unwrap_or("Unknown"),
                            if event[1].as_bool() == Some(true) {
                                "Down"
                            } else {
                                "Up"
                            }
                        ));
                    }
                });
            if ui.button("Clear recording").clicked() {
                binding.set_setting("macro_events", json!([]));
            }
        });
    }
    ui.data_mut(|data| data.insert_temp(id, recording));
}
pub fn edit(ui: &mut egui::Ui, binding: &mut BindingEditor) {
    match binding.kind.as_str() {
        "hotkey" => shortcut(ui, &mut binding.value),
        "hotkey_switch" => {
            let mut steps = binding.steps();
            steps.resize_with(2, || BindingEditor::new("hotkey", "", ""));
            for (index, face) in steps.iter_mut().enumerate() {
                ui.push_id(index, |ui| {
                    ui.label(if index == 0 {
                        "First shortcut"
                    } else {
                        "Second shortcut"
                    });
                    shortcut(ui, &mut face.value);
                    ui.add(
                        egui::TextEdit::singleline(&mut face.title)
                            .hint_text("Optional face title")
                            .desired_width(f32::INFINITY),
                    );
                });
            }
            binding.replace_steps(steps);
        }
        "key_macro" => macro_keys(ui, binding),
        "paste_text" | "type_text" => {
            ui.add(
                egui::TextEdit::multiline(&mut binding.value)
                    .hint_text("Text to send")
                    .desired_rows(5)
                    .desired_width(f32::INFINITY),
            );
            let mut enter = binding.setting("send_enter").and_then(Value::as_bool) == Some(true);
            if ui.checkbox(&mut enter, "Press Enter after text").changed() {
                binding.set_setting("send_enter", json!(enter));
            }
            if binding.kind == "paste_text" {
                ui.label("Paste shortcut");
                let mut value = binding
                    .setting("paste_shortcut")
                    .and_then(Value::as_str)
                    .unwrap_or("Ctrl+V")
                    .to_owned();
                shortcut(ui, &mut value);
                binding.set_setting("paste_shortcut", json!(value));
            }
        }
        "scroll" => {
            egui::ComboBox::from_id_salt("wheel-direction")
                .selected_text(&binding.value)
                .show_ui(ui, |ui| {
                    for direction in ["up", "down", "left", "right"] {
                        ui.selectable_value(&mut binding.value, direction.into(), direction);
                    }
                });
            let mut steps = binding
                .setting("wheel_steps")
                .and_then(Value::as_u64)
                .unwrap_or(1)
                .clamp(1, 20);
            ui.horizontal(|ui| {
                ui.label("Wheel steps");
                if ui
                    .add(egui::DragValue::new(&mut steps).range(1..=20))
                    .changed()
                {
                    binding.set_setting("wheel_steps", json!(steps));
                }
            });
            let mut held = binding
                .setting("wheel_held_direction")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_owned();
            egui::ComboBox::from_id_salt("held-wheel-direction")
                .selected_text(if held.is_empty() {
                    "Same direction when held"
                } else {
                    &held
                })
                .show_ui(ui, |ui| {
                    ui.selectable_value(&mut held, String::new(), "Same direction when held");
                    for direction in ["up", "down", "left", "right"] {
                        ui.selectable_value(&mut held, direction.into(), direction);
                    }
                });
            binding.set_setting("wheel_held_direction", json!(held));
        }
        _ => {}
    }
}
