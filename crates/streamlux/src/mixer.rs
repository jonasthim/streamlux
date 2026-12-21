//! A temporary deck surface for the current PipeWire mixer. It never writes workspace profiles.
use serde_json::Value;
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
    roster: Vec<(String, String)>,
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
            roster: Vec::new(),
        }
    }

    pub fn update(&mut self, inventory: Option<&AudioSnapshot>) {
        let Some(inventory) = inventory else {
            return;
        };
        let mut apps: Vec<_> = inventory.applications.iter().collect();
        apps.sort_by_key(|app| (app.label.to_lowercase(), app.identity.clone()));
        for app in apps {
            if let Some((_, label)) = self
                .roster
                .iter_mut()
                .find(|(identity, _)| identity == &app.identity)
            {
                *label = app.label.clone();
            } else {
                self.roster.push((app.identity.clone(), app.label.clone()));
            }
        }
    }

    fn channel_pages(
        &self,
        layout: &DeckLayout,
        inventory: Option<&AudioSnapshot>,
    ) -> Vec<Vec<Option<Channel>>> {
        let capacity = Self::capacity(layout).max(1);
        let flag = |name| self.options.setting(name).and_then(Value::as_bool);
        let device = |kind, label: &str| Channel {
            target: AudioTarget::Device {
                kind,
                name: String::new(),
            },
            label: label.into(),
        };
        let output = flag("mixer_include_system")
            .unwrap_or(true)
            .then(|| Some(device(DeviceKind::Output, "System volume")));
        let mic = flag("mixer_include_microphone")
            .unwrap_or(true)
            .then(|| Some(device(DeviceKind::Input, "Microphone")));
        let active_only = flag("mixer_active_only").unwrap_or(false);
        let preferences = self.options.setting("mixer_channels");
        let mut roster = self.roster.clone();
        if let Some(inventory) = inventory {
            let mut apps: Vec<_> = inventory.applications.iter().collect();
            apps.sort_by_key(|app| (app.label.to_lowercase(), app.identity.clone()));
            for app in apps {
                if !roster.iter().any(|(identity, _)| identity == &app.identity) {
                    roster.push((app.identity.clone(), app.label.clone()));
                }
            }
        }
        if let Some(preferences) = preferences.and_then(Value::as_object) {
            for (identity, preference) in preferences {
                if matches!(preference["mode"].as_str(), Some("first" | "last"))
                    && !roster.iter().any(|(id, _)| id == identity)
                {
                    roster.push((
                        identity.clone(),
                        preference["label"].as_str().unwrap_or(identity).into(),
                    ));
                }
            }
        }
        let mut first = Vec::new();
        let mut flow = Vec::new();
        let mut last = Vec::new();
        for (identity, label) in roster {
            let preference = preferences.and_then(|preferences| preferences.get(&identity));
            let mode = preference
                .and_then(|value| value["mode"].as_str())
                .unwrap_or("flow");
            if mode == "hidden" {
                continue;
            }
            let playing = inventory
                .and_then(|graph| graph.application(&identity))
                .is_some_and(|app| app.playing);
            let custom = preference
                .and_then(|value| value["label"].as_str())
                .filter(|label| !label.trim().is_empty())
                .unwrap_or(&label)
                .to_owned();
            let channel = (!active_only || playing).then_some(Channel {
                target: AudioTarget::Application(identity),
                label: custom,
            });
            match mode {
                "first" => first.push(channel),
                "last" => last.push(channel),
                _ if channel.is_some() => flow.push(channel),
                _ => {}
            }
        }
        let devices = usize::from(output.is_some()) + usize::from(mic.is_some());
        let mut leading = Vec::new();
        let mut trailing = Vec::new();
        if layout.dials > 0 && devices < capacity {
            if let Some(channel) = mic.clone().or_else(|| output.clone()) {
                leading.push(channel);
            }
            let remaining = capacity - devices - 1;
            let first_count = remaining.min(first.len());
            leading.extend(first.drain(..first_count));
            let last_count = (remaining - first_count).min(last.len());
            trailing.extend(last.drain(..last_count));
            if mic.is_some()
                && let Some(channel) = output
            {
                trailing.push(channel);
            }
        } else {
            if let Some(channel) = output {
                first.insert(0, channel);
            }
            if let Some(channel) = mic {
                last.push(channel);
            }
        }
        first.append(&mut flow);
        first.append(&mut last);
        let per_page = capacity - leading.len() - trailing.len();
        let pages = first.len().div_ceil(per_page).max(1);
        (0..pages)
            .map(|page| {
                let mut channels = leading.clone();
                channels.extend(first.iter().skip(page * per_page).take(per_page).cloned());
                channels.resize(leading.len() + per_page, None);
                channels.extend(trailing.clone());
                channels
            })
            .collect()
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
        self.channel_pages(layout, inventory).len()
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
        let pages = self.channel_pages(layout, inventory);
        let channels = &pages[self.page.min(pages.len() - 1)];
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
        let Some(Some(channel)) = channels.get(slot) else {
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

pub struct InlineMixer {
    pub context: (String, String),
    pub slots: Vec<u8>,
    pub settings: Value,
    pub mixer: Mixer,
}
impl InlineMixer {
    pub fn new(
        context: (String, String),
        slots: Vec<u8>,
        settings: Value,
        inventory: Option<&AudioSnapshot>,
    ) -> Self {
        let mut options = BindingEditor::new("audio_mixer", "", "");
        if let Some(settings) = settings.as_object() {
            for (key, value) in settings {
                options.set_setting(key, value.clone());
            }
        }
        let mut mixer = Mixer::new(options);
        mixer.update(inventory);
        Self {
            context,
            slots,
            settings,
            mixer,
        }
    }
    fn layout(&self) -> DeckLayout {
        let count = self.slots.len() as u8;
        DeckLayout {
            name: "Inline mixer".into(),
            columns: count + 3,
            rows: 1,
            dials: count,
            infobar: false,
        }
    }
    pub fn pages(&self, inventory: Option<&AudioSnapshot>) -> usize {
        self.mixer.pages(&self.layout(), inventory)
    }
    pub fn move_page(&mut self, inventory: Option<&AudioSnapshot>, direction: i32) {
        self.mixer.move_page(&self.layout(), inventory, direction);
    }
    pub fn select_page(&mut self, inventory: Option<&AudioSnapshot>, page: usize) {
        self.mixer.page = page.min(self.pages(inventory) - 1);
    }
    pub fn binding(
        &self,
        index: u8,
        direction: DialDirection,
        inventory: Option<&AudioSnapshot>,
    ) -> Option<BindingEditor> {
        let slot = self.slots.iter().position(|slot| *slot == index)? as u8;
        Some(self.mixer.binding(
            &self.layout(),
            ControlAddress::Dial {
                index: slot,
                direction,
            },
            inventory,
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use streamlux_platform::audio::AudioApplication;

    #[test]
    fn inline_mixer_preserves_nonadjacent_slots_pins_and_roster() {
        let inventory = AudioSnapshot {
            applications: (0..5)
                .map(|index| AudioApplication {
                    identity: format!("id:{index}"),
                    label: format!("App {index}"),
                    detail: String::new(),
                    streams: Vec::new(),
                    playing: true,
                })
                .collect(),
            ..Default::default()
        };
        let settings = serde_json::json!({
            "mixer_include_system": false, "mixer_include_microphone": false, "mixer_step": 7,
            "mixer_channels": {
                "id:0": {"mode":"first","label":"Pinned"},
                "id:4": {"mode":"last","label":"Last"},
                "id:2": {"mode":"hidden","label":"Hidden"}
            }
        });
        let mut group = InlineMixer::new(
            ("p".into(), "page".into()),
            vec![0, 2, 5],
            settings,
            Some(&inventory),
        );
        let target = |group: &InlineMixer, index, graph| {
            group
                .binding(index, DialDirection::Press, graph)
                .and_then(|binding| {
                    binding
                        .setting("audio_target")
                        .and_then(Value::as_str)
                        .map(str::to_owned)
                })
        };
        assert_eq!(group.pages(Some(&inventory)), 2);
        assert!(
            group
                .binding(1, DialDirection::Press, Some(&inventory))
                .is_none()
        );
        assert_eq!(target(&group, 0, Some(&inventory)).as_deref(), Some("id:0"));
        assert_eq!(target(&group, 2, Some(&inventory)).as_deref(), Some("id:1"));
        assert_eq!(target(&group, 5, Some(&inventory)).as_deref(), Some("id:4"));
        group.move_page(Some(&inventory), 1);
        assert_eq!(target(&group, 2, Some(&inventory)).as_deref(), Some("id:3"));
        assert_eq!(target(&group, 0, Some(&inventory)).as_deref(), Some("id:0"));
        assert_eq!(target(&group, 5, Some(&inventory)).as_deref(), Some("id:4"));
        // App 3 can stop playing without moving the other channels.
        let mut reduced = inventory.clone();
        reduced.applications.retain(|app| app.identity != "id:3");
        group.mixer.update(Some(&reduced));
        assert_eq!(target(&group, 2, Some(&reduced)).as_deref(), Some("id:3"));
        let turn = group
            .binding(2, DialDirection::Counterclockwise, Some(&reduced))
            .unwrap();
        assert_eq!(turn.value, "7");
        assert_eq!(
            turn.setting("audio_operation"),
            Some(&serde_json::json!("adjust"))
        );
    }

    #[test]
    fn mixer_paginates_and_maps_signed_turns_without_editing_a_profile() {
        let layout = DeckLayout {
            name: "Plus".into(),
            columns: 4,
            rows: 2,
            dials: 4,
            infobar: false,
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
        assert_eq!(mixer.pages(&layout, Some(&inventory)), 3);
        let left = mixer.binding(
            &layout,
            ControlAddress::Dial {
                index: 1,
                direction: DialDirection::Counterclockwise,
            },
            Some(&inventory),
        );
        let right = mixer.binding(
            &layout,
            ControlAddress::Dial {
                index: 1,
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
                        index: 1,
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
