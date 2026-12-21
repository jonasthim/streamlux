//! A temporary deck surface for the current PipeWire mixer. It never writes workspace profiles.
use std::sync::atomic::{AtomicU64, Ordering};
use streamlux_core::{BindingEditor, ControlAddress, DeckLayout, DialDirection};
use streamlux_platform::audio::{AudioSnapshot, AudioTarget, DeviceKind};

#[derive(Clone)]
struct Channel {
    target: AudioTarget,
    label: String,
}

static NEXT_OWNER: AtomicU64 = AtomicU64::new(1);

pub struct Mixer {
    pub owner: u64,
    options: BindingEditor,
    pub page: usize,
    step: u8,
}

impl Mixer {
    pub fn new(options: BindingEditor) -> Self {
        let step = options
            .setting("mixer_step")
            .and_then(serde_json::Value::as_u64)
            .filter(|step| (1..=25).contains(step))
            .unwrap_or(5) as u8;
        Self {
            owner: NEXT_OWNER.fetch_add(1, Ordering::Relaxed),
            options,
            page: 0,
            step,
        }
    }

    fn channels(&self, inventory: Option<&AudioSnapshot>) -> Vec<Channel> {
        let flag = |name| {
            self.options
                .setting(name)
                .and_then(serde_json::Value::as_bool)
        };
        let mut channels = Vec::new();
        if flag("mixer_include_system").unwrap_or(true) {
            channels.push(Channel {
                target: AudioTarget::Device {
                    kind: DeviceKind::Output,
                    name: String::new(),
                },
                label: "System volume".into(),
            });
        }
        if flag("mixer_include_microphone").unwrap_or(true) {
            channels.push(Channel {
                target: AudioTarget::Device {
                    kind: DeviceKind::Input,
                    name: String::new(),
                },
                label: "Microphone".into(),
            });
        }
        if let Some(inventory) = inventory {
            let active_only = flag("mixer_active_only").unwrap_or(false);
            let preferences = self.options.setting("mixer_channels");
            let mut apps: Vec<_> = inventory
                .applications
                .iter()
                .filter(|app| !active_only || app.playing)
                .filter_map(|app| {
                    let preference =
                        preferences.and_then(|preferences| preferences.get(&app.identity));
                    let mode = preference
                        .and_then(|preference| preference["mode"].as_str())
                        .unwrap_or_default();
                    if mode == "hidden" {
                        return None;
                    }
                    let rank = match mode {
                        "first" => 0,
                        "last" => 2,
                        _ => 1,
                    };
                    let label = preference
                        .and_then(|preference| preference["label"].as_str())
                        .filter(|label| !label.trim().is_empty())
                        .unwrap_or(&app.label)
                        .to_owned();
                    Some((
                        rank,
                        label.to_lowercase(),
                        Channel {
                            target: AudioTarget::Application(app.identity.clone()),
                            label,
                        },
                    ))
                })
                .collect();
            apps.sort_by(|a, b| (a.0, &a.1).cmp(&(b.0, &b.1)));
            channels.extend(apps.into_iter().map(|(_, _, channel)| channel));
        }
        channels
    }

    fn key_slots(layout: &DeckLayout) -> usize {
        usize::from(layout.columns) * usize::from(layout.rows)
    }

    pub fn capacity(layout: &DeckLayout) -> usize {
        let available = Self::key_slots(layout).saturating_sub(3);
        if layout.dials > 0 {
            available.min(usize::from(layout.dials))
        } else {
            available / 3
        }
    }

    pub fn pages(&self, layout: &DeckLayout, inventory: Option<&AudioSnapshot>) -> usize {
        self.channels(inventory)
            .len()
            .div_ceil(Self::capacity(layout).max(1))
            .max(1)
    }

    pub fn move_page(
        &mut self,
        layout: &DeckLayout,
        inventory: Option<&AudioSnapshot>,
        direction: i32,
    ) {
        let pages = self.pages(layout, inventory);
        self.page = (self.page.min(pages - 1) as i64 + i64::from(direction))
            .rem_euclid(pages as i64) as usize;
    }

    fn channel_binding(&self, channel: &Channel, operation: &str, value: &str) -> BindingEditor {
        let mut binding = match &channel.target {
            AudioTarget::Device { kind, name } => {
                let mut binding = BindingEditor::new("audio_device", &channel.label, value);
                binding.set_setting(
                    "audio_kind",
                    serde_json::json!(if *kind == DeviceKind::Output {
                        "output"
                    } else {
                        "input"
                    }),
                );
                binding.set_setting("audio_target", serde_json::json!(name));
                binding
            }
            AudioTarget::Application(identity) => {
                let mut binding = BindingEditor::new("audio_app", &channel.label, value);
                binding.set_setting("audio_target", serde_json::json!(identity));
                if operation == "toggle" {
                    binding.set_setting("mixer_hold_solo", serde_json::json!(true));
                }
                binding
            }
            AudioTarget::OutputCycle => unreachable!(),
        };
        binding.set_setting("audio_operation", serde_json::json!(operation));
        binding
    }

    pub fn binding(
        &self,
        layout: &DeckLayout,
        address: ControlAddress,
        inventory: Option<&AudioSnapshot>,
    ) -> BindingEditor {
        let empty = || BindingEditor::new("empty", "", "");
        let capacity = Self::capacity(layout);
        let keys = Self::key_slots(layout);
        if keys < 3 || capacity == 0 {
            return empty();
        }
        let position = self.page.min(self.pages(layout, inventory) - 1) * capacity;
        let channels = self.channels(inventory);
        let (slot, operation, value) = match address {
            ControlAddress::Key { column, row } if column < layout.columns && row < layout.rows => {
                let key = usize::from(row) * usize::from(layout.columns) + usize::from(column);
                if key == keys - 3 {
                    return BindingEditor::new("rack_previous", "‹ Previous", "");
                }
                if key == keys - 2 {
                    return BindingEditor::new("rack_close", "Close mixer", "");
                }
                if key == keys - 1 {
                    return BindingEditor::new("rack_next", "Next ›", "");
                }
                if layout.dials > 0 {
                    (key, "toggle", String::new())
                } else {
                    match key % 3 {
                        0 => (key / 3, "adjust", format!("-{}", self.step)),
                        1 => (key / 3, "toggle", String::new()),
                        _ => (key / 3, "adjust", self.step.to_string()),
                    }
                }
            }
            ControlAddress::Dial { index, direction }
                if usize::from(index) < capacity && layout.dials > 0 =>
            {
                match direction {
                    DialDirection::Press => (usize::from(index), "toggle", String::new()),
                    _ => (usize::from(index), "adjust", self.step.to_string()),
                }
            }
            _ => return empty(),
        };
        if slot >= capacity {
            return empty();
        }
        let Some(channel) = channels.get(position + slot) else {
            return empty();
        };
        let mut binding = self.channel_binding(channel, operation, &value);
        if operation == "adjust" && matches!(address, ControlAddress::Key { .. }) {
            binding.title = if value.starts_with('-') {
                "−".into()
            } else {
                "+".into()
            };
            binding.set_setting("mixer_step_key", serde_json::json!(true));
        }
        binding
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use streamlux_platform::audio::AudioApplication;

    #[test]
    fn mixer_paginates_and_maps_signed_turns_without_editing_a_profile() {
        let layout = DeckLayout {
            name: "Plus".into(),
            columns: 4,
            rows: 2,
            dials: 4,
        };
        let inventory = AudioSnapshot {
            applications: (0..5)
                .map(|index| AudioApplication {
                    identity: format!("id:{index}"),
                    label: format!("Player {index}"),
                    detail: String::new(),
                    streams: Vec::new(),
                    playing: true,
                })
                .collect(),
            ..Default::default()
        };
        let mut mixer = Mixer::new(BindingEditor::new("audio_mixer", "", ""));
        assert_eq!(Mixer::capacity(&layout), 4);
        assert_eq!(mixer.pages(&layout, Some(&inventory)), 2);
        let left = mixer.binding(
            &layout,
            ControlAddress::Dial {
                index: 2,
                direction: DialDirection::Counterclockwise,
            },
            Some(&inventory),
        );
        let right = mixer.binding(
            &layout,
            ControlAddress::Dial {
                index: 2,
                direction: DialDirection::Clockwise,
            },
            Some(&inventory),
        );
        assert_eq!(left.kind, "audio_app");
        assert_eq!(left.value, right.value);
        assert_eq!(
            left.setting("audio_target"),
            Some(&serde_json::json!("id:0"))
        );
        mixer.move_page(&layout, Some(&inventory), 1);
        assert_eq!(
            mixer
                .binding(
                    &layout,
                    ControlAddress::Dial {
                        index: 0,
                        direction: DialDirection::Press
                    },
                    Some(&inventory)
                )
                .setting("audio_target"),
            Some(&serde_json::json!("id:2"))
        );
        assert_eq!(
            mixer
                .binding(
                    &layout,
                    ControlAddress::Key { column: 2, row: 1 },
                    Some(&inventory)
                )
                .kind,
            "rack_close"
        );
    }
}
