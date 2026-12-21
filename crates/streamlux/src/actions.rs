use crate::claude_worker::Request as ClaudeRequest;
use std::process::Command;
use streamlux_core::{BindingEditor, DialDirection, Workspace};
use streamlux_platform::{
    audio::{AudioOperation, AudioRequest, AudioTarget, DeviceKind},
    home_assistant::Action as HaAction,
    media::MediaAction,
};

pub struct Action {
    pub kind: &'static str,
    pub label: &'static str,
    pub category: &'static str,
    pub default: &'static str,
}

pub const ACTIONS: &[Action] = &[
    Action {
        kind: "empty",
        label: "Unassigned",
        category: "General",
        default: "",
    },
    Action {
        kind: "volume",
        label: "Adjust volume",
        category: "Audio mixer",
        default: "5",
    },
    Action {
        kind: "mute",
        label: "Toggle mute",
        category: "Audio mixer",
        default: "",
    },
    Action {
        kind: "audio_device",
        label: "Control audio device",
        category: "Audio mixer",
        default: "5",
    },
    Action {
        kind: "audio_app",
        label: "Control application audio",
        category: "Audio mixer",
        default: "5",
    },
    Action {
        kind: "audio_output_cycle",
        label: "Cycle audio output",
        category: "Audio mixer",
        default: "",
    },
    Action {
        kind: "audio_mixer",
        label: "Open application mixer",
        category: "Audio mixer",
        default: "",
    },
    Action {
        kind: "play",
        label: "Play / pause",
        category: "Media controls",
        default: "",
    },
    Action {
        kind: "next_track",
        label: "Next track",
        category: "Media controls",
        default: "",
    },
    Action {
        kind: "prev_track",
        label: "Previous track",
        category: "Media controls",
        default: "",
    },
    Action {
        kind: "media_stop",
        label: "Stop playback",
        category: "Media controls",
        default: "",
    },
    Action {
        kind: "media_seek",
        label: "Seek in track",
        category: "Media controls",
        default: "5",
    },
    Action {
        kind: "media_restart",
        label: "Restart track",
        category: "Media controls",
        default: "",
    },
    Action {
        kind: "media_volume",
        label: "Adjust player volume",
        category: "Media controls",
        default: "5",
    },
    Action {
        kind: "media_mute",
        label: "Toggle player mute",
        category: "Media controls",
        default: "",
    },
    Action {
        kind: "media_shuffle",
        label: "Toggle shuffle",
        category: "Media controls",
        default: "",
    },
    Action {
        kind: "media_repeat",
        label: "Cycle repeat mode",
        category: "Media controls",
        default: "",
    },
    Action {
        kind: "media_now_playing",
        label: "Now playing",
        category: "Media controls",
        default: "",
    },
    Action {
        kind: "media_cover",
        label: "Album artwork",
        category: "Media controls",
        default: "",
    },
    Action {
        kind: "ha_toggle",
        label: "Toggle entity",
        category: "Home Assistant",
        default: "",
    },
    Action {
        kind: "ha_on",
        label: "Turn on entity",
        category: "Home Assistant",
        default: "",
    },
    Action {
        kind: "ha_off",
        label: "Turn off entity",
        category: "Home Assistant",
        default: "",
    },
    Action {
        kind: "ha_brightness",
        label: "Adjust light brightness",
        category: "Home Assistant",
        default: "",
    },
    Action {
        kind: "ha_cycle",
        label: "Cycle light brightness",
        category: "Home Assistant",
        default: "",
    },
    Action {
        kind: "ha_scene",
        label: "Activate scene",
        category: "Home Assistant",
        default: "",
    },
    Action {
        kind: "ha_sensor",
        label: "Read entity state",
        category: "Home Assistant",
        default: "",
    },
    Action {
        kind: "ha_room",
        label: "Open room controls",
        category: "Home Assistant",
        default: "",
    },
    Action {
        kind: "ha_room_channel",
        label: "Home Assistant room channel",
        category: "Home Assistant",
        default: "",
    },
    Action {
        kind: "ha_room_toggle",
        label: "Toggle room",
        category: "Home Assistant",
        default: "",
    },
    Action {
        kind: "claude_session",
        label: "Open Claude Code session",
        category: "Claude Code",
        default: "",
    },
    Action {
        kind: "claude_continue",
        label: "Open waiting session",
        category: "Claude Code",
        default: "",
    },
    Action {
        kind: "claude_usage",
        label: "Claude Code usage",
        category: "Claude Code",
        default: "",
    },
    Action {
        kind: "claude_rack",
        label: "Open session browser",
        category: "Claude Code",
        default: "",
    },
    Action {
        kind: "claude_session_channel",
        label: "Claude Code session channel",
        category: "Claude Code",
        default: "",
    },
    Action {
        kind: "brightness",
        label: "Adjust brightness",
        category: "Deck and utilities",
        default: "5",
    },
    Action {
        kind: "set_brightness",
        label: "Set deck brightness",
        category: "Deck and utilities",
        default: "70",
    },
    Action {
        kind: "page",
        label: "Go to page",
        category: "Profiles and pages",
        default: "",
    },
    Action {
        kind: "page_home",
        label: "Home page",
        category: "Profiles and pages",
        default: "",
    },
    Action {
        kind: "next",
        label: "Next page",
        category: "Profiles and pages",
        default: "",
    },
    Action {
        kind: "previous",
        label: "Previous page",
        category: "Profiles and pages",
        default: "",
    },
    Action {
        kind: "back",
        label: "Back to parent",
        category: "Profiles and pages",
        default: "",
    },
    Action {
        kind: "url",
        label: "Open website",
        category: "Desktop",
        default: "https://",
    },
    Action {
        kind: "file",
        label: "Open file or folder",
        category: "Desktop",
        default: "",
    },
];

pub fn category(kind: &str) -> &'static str {
    ACTIONS
        .iter()
        .find(|action| action.kind == kind && kind != "empty")
        .map(|action| action.category)
        .unwrap_or_default()
}

pub fn label(binding: &BindingEditor) -> &str {
    ACTIONS
        .iter()
        .find(|action| action.kind == binding.kind)
        .map(|action| action.label)
        .unwrap_or(&binding.kind)
}

pub enum Outcome {
    Done(String),
    Desktop(Command),
    Audio(AudioRequest),
    ShowMixer,
    Claude(ClaudeRequest),
    ShowClaude,
    HomeAssistant {
        action: HaAction,
        target: String,
    },
    HomeRoom(String),
    Media {
        preference: String,
        action: MediaAction,
    },
}

pub fn is_media(kind: &str) -> bool {
    matches!(
        kind,
        "play"
            | "prev_track"
            | "next_track"
            | "media_stop"
            | "media_seek"
            | "media_restart"
            | "media_volume"
            | "media_mute"
            | "media_shuffle"
            | "media_repeat"
            | "media_now_playing"
            | "media_cover"
    )
}

pub fn audio_target(binding: &BindingEditor) -> Result<AudioTarget, String> {
    let target = binding
        .setting("audio_target")
        .and_then(serde_json::Value::as_str)
        .unwrap_or_default();
    match binding.kind.as_str() {
        "volume" | "mute" => Ok(AudioTarget::Device {
            kind: DeviceKind::Output,
            name: String::new(),
        }),
        "audio_device"
            if binding
                .setting("audio_reassign")
                .and_then(serde_json::Value::as_bool)
                != Some(true) =>
        {
            let kind = match binding
                .setting("audio_kind")
                .and_then(serde_json::Value::as_str)
            {
                None | Some("output") => DeviceKind::Output,
                Some("input") => DeviceKind::Input,
                _ => return Err("Choose an audio input or output".into()),
            };
            Ok(AudioTarget::Device {
                kind,
                name: target.into(),
            })
        }
        "audio_app" if !target.is_empty() => Ok(AudioTarget::Application(target.into())),
        "audio_output_cycle" => Ok(AudioTarget::OutputCycle),
        _ => Err("Choose an available audio target".into()),
    }
}

pub fn is_audio(kind: &str) -> bool {
    matches!(
        kind,
        "volume" | "mute" | "audio_device" | "audio_app" | "audio_output_cycle"
    )
}

fn audio_request(
    binding: &BindingEditor,
    direction: i32,
    ticks: i32,
) -> Result<AudioRequest, String> {
    let target = audio_target(binding)?;
    let operation = match binding.kind.as_str() {
        "volume" => "adjust",
        "mute" => "toggle",
        "audio_output_cycle" => "cycle",
        _ => binding
            .setting("audio_operation")
            .and_then(serde_json::Value::as_str)
            .unwrap_or("adjust"),
    };
    let amount = || {
        if binding.value.trim().is_empty() {
            Ok(5_i32)
        } else {
            binding
                .value
                .trim()
                .parse::<i32>()
                .map_err(|_| "Enter a valid audio volume or step")
        }
    };
    let operation = match operation {
        "adjust" => {
            let value = amount()?;
            if value == 0 || value.unsigned_abs() > 100 {
                return Err("Enter a volume step from -100 to 100".into());
            }
            AudioOperation::Adjust(value.saturating_mul(direction).saturating_mul(ticks))
        }
        "set" => AudioOperation::Set(
            u8::try_from(amount()?)
                .ok()
                .filter(|value| *value <= 100)
                .ok_or("Set volume between 0 and 100")?,
        ),
        "toggle" => AudioOperation::Toggle,
        "mute" => AudioOperation::Mute,
        "unmute" => AudioOperation::Unmute,
        "cycle" => AudioOperation::Cycle(direction.saturating_mul(ticks)),
        _ => return Err("Choose an audio operation".into()),
    };
    Ok(AudioRequest { target, operation })
}

pub fn is_ha(kind: &str) -> bool {
    matches!(
        kind,
        "ha_toggle"
            | "ha_on"
            | "ha_off"
            | "ha_brightness"
            | "ha_cycle"
            | "ha_scene"
            | "ha_sensor"
            | "ha_room"
            | "ha_room_channel"
            | "ha_room_toggle"
    )
}

pub fn ha_action(binding: &BindingEditor, direction: i32, ticks: i32) -> Result<HaAction, String> {
    let action = match binding.kind.as_str() {
        "ha_toggle" => HaAction::Toggle,
        "ha_on" => HaAction::On,
        "ha_off" => HaAction::Off,
        "ha_scene" => HaAction::Scene,
        "ha_cycle" => HaAction::Cycle,
        "ha_sensor" => HaAction::Sensor,
        "ha_room_toggle" => HaAction::RoomToggle,
        "ha_brightness"
            if binding
                .setting("ha_brightness_pct")
                .and_then(serde_json::Value::as_u64)
                == Some(100) =>
        {
            HaAction::BrightnessFull
        }
        "ha_brightness" => {
            let step = binding
                .setting("ha_step")
                .and_then(serde_json::Value::as_i64)
                .unwrap_or(10);
            if !(1..=100).contains(&step) {
                return Err("Set a brightness step from 1 to 100 percent".into());
            }
            HaAction::BrightnessStep(
                (step as i32)
                    .saturating_mul(direction)
                    .saturating_mul(ticks)
                    .clamp(-100, 100),
            )
        }
        _ => return Err("Choose a Home Assistant action".into()),
    };
    Ok(action)
}

pub fn is_claude(kind: &str) -> bool {
    matches!(
        kind,
        "claude_session"
            | "claude_continue"
            | "claude_usage"
            | "claude_rack"
            | "claude_session_channel"
    )
}
pub fn claude_selection(binding: &BindingEditor) -> (bool, Option<usize>, bool) {
    let waiting = binding.kind == "claude_continue";
    let slot = binding
        .setting("claude_slot")
        .and_then(serde_json::Value::as_u64)
        .and_then(|slot| usize::try_from(slot).ok())
        .filter(|slot| *slot > 0);
    let running_only = binding
        .setting("claude_running_only")
        .and_then(serde_json::Value::as_bool)
        == Some(true);
    (waiting, slot, running_only)
}

pub fn execute(
    workspace: &mut Workspace,
    binding: &BindingEditor,
    direction: DialDirection,
    ticks: i32,
) -> Result<Outcome, String> {
    let direction = if direction == DialDirection::Counterclockwise {
        -1
    } else {
        1
    };
    let amount = || {
        binding
            .value
            .parse::<i32>()
            .map_err(|_| "Enter a valid integer".to_string())
    };
    let command = match binding.kind.as_str() {
        "empty" => return Ok(Outcome::Done("Unassigned control".into())),
        "page" => {
            let index = workspace
                .pages()
                .iter()
                .position(|page| page["id"].as_str() == Some(binding.value.as_str()))
                .ok_or("Destination page unavailable")?;
            workspace.select_page(index);
            return Ok(Outcome::Done(workspace.page_name().into()));
        }
        "page_home" => {
            let index = workspace
                .pages()
                .iter()
                .position(|page| page["parent"].as_str().unwrap_or_default().is_empty())
                .unwrap_or(0);
            workspace.select_page(index);
            return Ok(Outcome::Done(workspace.page_name().into()));
        }
        "next" | "previous" => {
            let count = workspace.pages().len();
            let index = if binding.kind == "next" {
                (workspace.active_page() + 1) % count
            } else {
                (workspace.active_page() + count - 1) % count
            };
            workspace.select_page(index);
            return Ok(Outcome::Done(workspace.page_name().into()));
        }
        "back" => {
            let parent = workspace.pages()[workspace.active_page()]["parent"]
                .as_str()
                .unwrap_or_default();
            let index = workspace
                .pages()
                .iter()
                .position(|page| page["id"].as_str() == Some(parent))
                .unwrap_or(0);
            workspace.select_page(index);
            return Ok(Outcome::Done(workspace.page_name().into()));
        }
        "brightness" => {
            let value = i32::from(workspace.brightness())
                .saturating_add(amount()?.saturating_mul(direction).saturating_mul(ticks));
            workspace.set_brightness(value.clamp(0, 100) as u8);
            return Ok(Outcome::Done(format!(
                "Brightness {}%",
                workspace.brightness()
            )));
        }
        "set_brightness" => {
            let percent = amount()?;
            if !(0..=100).contains(&percent) {
                return Err("Brightness must be between 0 and 100".into());
            }
            workspace.set_brightness(percent as u8);
            return Ok(Outcome::Done(format!("Brightness {percent}%")));
        }
        kind if is_audio(kind) => {
            return Ok(Outcome::Audio(audio_request(binding, direction, ticks)?));
        }
        "ha_room_channel" => {
            return Err(
                "Assign the room channel to a dial's press action and choose a room".into(),
            );
        }
        "ha_room" => {
            if binding.value.trim().is_empty() {
                return Err("Choose a Home Assistant room".into());
            }
            return Ok(Outcome::HomeRoom(binding.value.trim().into()));
        }
        kind if is_ha(kind) => {
            let action = ha_action(binding, direction, ticks)?;
            let target = binding.value.trim();
            if action == HaAction::RoomToggle {
                if target.is_empty() {
                    return Err("Choose a Home Assistant room".into());
                }
            } else if !action.accepts(target) {
                return Err("Choose a supported Home Assistant entity".into());
            }
            return Ok(Outcome::HomeAssistant {
                action,
                target: target.into(),
            });
        }
        "claude_rack" => return Ok(Outcome::ShowClaude),
        "claude_session_channel" => {
            return Err("Assign the session channel to a dial's press action".into());
        }
        "claude_usage" => return Ok(Outcome::Claude(ClaudeRequest::Usage(binding.value.clone()))),
        "claude_session" | "claude_continue" => {
            let (waiting, slot, running_only) = claude_selection(binding);
            if !binding.value.is_empty() && !streamlux_platform::claude::valid_id(&binding.value) {
                return Err("Choose a valid Claude Code session".into());
            }
            return Ok(Outcome::Claude(ClaudeRequest::Open {
                identity: binding.value.clone(),
                waiting,
                slot,
                running_only,
            }));
        }
        "audio_mixer" => return Ok(Outcome::ShowMixer),
        kind if is_media(kind) => {
            let step = |maximum: i32| -> Result<i32, String> {
                let value = if binding.value.trim().is_empty() {
                    5
                } else {
                    amount()?
                };
                if value == 0 || value.unsigned_abs() > maximum as u32 {
                    return Err(format!("Enter a nonzero step from -{maximum} to {maximum}"));
                }
                Ok(value.saturating_mul(direction).saturating_mul(ticks))
            };
            let action = match kind {
                "play" | "media_now_playing" | "media_cover" => MediaAction::PlayPause,
                "next_track" => MediaAction::Next,
                "prev_track" => MediaAction::Previous,
                "media_stop" => MediaAction::Stop,
                "media_seek" => MediaAction::Seek(i64::from(step(600)?) * 1_000_000),
                "media_restart" => MediaAction::Restart,
                "media_volume" => MediaAction::Volume(step(100)?),
                "media_mute" => MediaAction::Mute,
                "media_shuffle" => MediaAction::Shuffle,
                "media_repeat" => MediaAction::Repeat(direction.saturating_mul(ticks)),
                _ => unreachable!(),
            };
            let preference = binding
                .setting("media_player")
                .and_then(serde_json::Value::as_str)
                .unwrap_or_default()
                .into();
            return Ok(Outcome::Media { preference, action });
        }
        "url" => {
            if !binding.value.starts_with("https://") && !binding.value.starts_with("http://") {
                return Err("Enter an HTTP or HTTPS website".into());
            }
            let mut cmd = Command::new("xdg-open");
            cmd.arg(&binding.value);
            cmd
        }
        "file" => {
            let path = std::path::Path::new(&binding.value);
            if !path.is_absolute() || !path.exists() {
                return Err("Choose an existing absolute file path".into());
            }
            let mut cmd = Command::new("xdg-open");
            cmd.arg(path);
            cmd
        }
        _ => {
            return Err(format!(
                "Action {} has not been migrated to the Rust runtime yet",
                binding.kind
            ));
        }
    };
    Ok(Outcome::Desktop(command))
}
