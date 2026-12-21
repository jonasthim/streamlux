use crate::application_worker::Request as ApplicationRequest;
use crate::claude_worker::Request as ClaudeRequest;
use std::process::Command;
use streamlux_core::{BindingEditor, DialDirection, Workspace};
use streamlux_platform::{
    audio::{AudioOperation, AudioRequest, AudioTarget, DeviceKind},
    home_assistant::Action as HaAction,
    media::MediaAction,
    system::Action as SystemAction,
};

pub struct Action {
    pub kind: &'static str,
    pub label: &'static str,
    pub category: &'static str,
    pub default: &'static str,
}

pub const ACTIONS: &[Action] = &[
    Action {
        kind: "plugin",
        label: "SDK plugin action",
        category: "Plugins",
        default: "",
    },
    Action {
        kind: "empty",
        label: "Unassigned",
        category: "General",
        default: "",
    },
    Action {
        kind: "clock",
        label: "World clock",
        category: "System",
        default: "Local",
    },
    Action {
        kind: "page_indicator",
        label: "Page number",
        category: "Navigation",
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
        kind: "audio_mixer_channel",
        label: "Application mixer channel",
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
        kind: "media_dial",
        label: "Media encoder",
        category: "Media controls",
        default: "5",
    },
    Action {
        kind: "media_rack",
        label: "Open media controls",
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
        kind: "session_lock",
        label: "Lock screen",
        category: "System",
        default: "",
    },
    Action {
        kind: "screen_off",
        label: "Blank screen",
        category: "System",
        default: "",
    },
    Action {
        kind: "keep_awake",
        label: "Keep computer awake",
        category: "System",
        default: "",
    },
    Action {
        kind: "session_sleep",
        label: "Suspend computer",
        category: "System",
        default: "",
    },
    Action {
        kind: "session_logout",
        label: "Log out",
        category: "System",
        default: "",
    },
    Action {
        kind: "session_restart",
        label: "Restart computer",
        category: "System",
        default: "",
    },
    Action {
        kind: "session_shutdown",
        label: "Shut down computer",
        category: "System",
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
        kind: "page_history",
        label: "Previous visited page",
        category: "Profiles and pages",
        default: "",
    },
    Action {
        kind: "switch_profile",
        label: "Switch profile",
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
        kind: "app",
        label: "Launch application",
        category: "Desktop",
        default: "",
    },
    Action {
        kind: "close_app",
        label: "Close application windows",
        category: "Desktop",
        default: "",
    },
    Action {
        kind: "sequence",
        label: "Multi action",
        category: "Multi actions",
        default: "",
    },
    Action {
        kind: "sequence_switch",
        label: "Multi action switch",
        category: "Multi actions",
        default: "",
    },
    Action {
        kind: "random_action",
        label: "Random action",
        category: "Multi actions",
        default: "",
    },
    Action {
        kind: "key_gestures",
        label: "Key logic (press, double press, hold)",
        category: "Multi actions",
        default: "",
    },
    Action {
        kind: "delay",
        label: "Delay",
        category: "Multi actions",
        default: "500",
    },
    Action {
        kind: "hotkey",
        label: "Keyboard shortcut",
        category: "Keyboard & mouse",
        default: "Ctrl+S",
    },
    Action {
        kind: "hotkey_switch",
        label: "Keyboard shortcut switch",
        category: "Keyboard & mouse",
        default: "",
    },
    Action {
        kind: "key_macro",
        label: "Keyboard macro",
        category: "Keyboard & mouse",
        default: "",
    },
    Action {
        kind: "paste_text",
        label: "Paste text",
        category: "Keyboard & mouse",
        default: "",
    },
    Action {
        kind: "type_text",
        label: "Type text",
        category: "Keyboard & mouse",
        default: "",
    },
    Action {
        kind: "scroll",
        label: "Mouse wheel",
        category: "Keyboard & mouse",
        default: "up",
    },
    Action {
        kind: "command",
        label: "Run program",
        category: "Desktop",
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
    Keyboard(streamlux_platform::keyboard::Request),
    Application(ApplicationRequest),
    Audio(AudioRequest),
    ShowMixer,
    ShowMedia,
    System(SystemAction),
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

fn imported_app(binding: &BindingEditor) -> bool {
    binding
        .setting("elgato_open_app")
        .and_then(serde_json::Value::as_bool)
        == Some(true)
        || (binding
            .setting("app_name")
            .is_some_and(serde_json::Value::is_string)
            && (binding.setting("long_press").is_some()
                || binding.setting("bring_to_front").is_some()))
}
pub fn app_focus(binding: &BindingEditor) -> bool {
    binding
        .setting("focus_existing")
        .map(|value| value.as_bool() == Some(true))
        .unwrap_or_else(|| {
            imported_app(binding)
                && binding
                    .setting("bring_to_front")
                    .and_then(serde_json::Value::as_bool)
                    == Some(true)
        })
}
pub fn app_hold_close(binding: &BindingEditor) -> bool {
    binding
        .setting("hold_to_close")
        .map(|value| value.as_bool() == Some(true))
        .unwrap_or_else(|| {
            imported_app(binding)
                && binding
                    .setting("long_press")
                    .and_then(serde_json::Value::as_str)
                    == Some("quit")
        })
}
pub fn keyboard_request(
    binding: &BindingEditor,
    ticks: i32,
) -> Result<streamlux_platform::keyboard::Request, String> {
    use streamlux_core::keyboard::shortcut_keys;
    use streamlux_platform::keyboard::Request;
    let enter = binding
        .setting("send_enter")
        .and_then(serde_json::Value::as_bool)
        == Some(true);
    Ok(match binding.kind.as_str() {
        "hotkey" => Request::Shortcut {
            keys: shortcut_keys(&binding.value)?,
            repeat: ticks.unsigned_abs().clamp(1, 64),
        },
        "type_text" => Request::Type {
            text: binding.value.clone(),
            enter,
        },
        "paste_text" => Request::Paste {
            text: binding.value.clone(),
            keys: shortcut_keys(
                binding
                    .setting("paste_shortcut")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or("Ctrl+V"),
            )?,
            enter,
        },
        "key_macro" => {
            let events = binding
                .setting("macro_events")
                .and_then(serde_json::Value::as_array)
                .filter(|events| !events.is_empty() && events.len() <= 1023)
                .ok_or("Record between 1 and 1023 keyboard events")?;
            let events = events
                .iter()
                .map(|event| {
                    let pair = event
                        .as_array()
                        .filter(|pair| pair.len() == 2)
                        .ok_or("Invalid recorded key event")?;
                    Ok((
                        pair[0].as_str().ok_or("Invalid key name")?.to_owned(),
                        pair[1].as_bool().ok_or("Invalid key state")?,
                    ))
                })
                .collect::<Result<Vec<_>, String>>()?;
            Request::Macro { events }
        }
        "scroll" => {
            let (axis, sign) = match binding.value.as_str() {
                "up" => (0, -1),
                "down" => (0, 1),
                "left" => (1, -1),
                "right" => (1, 1),
                _ => return Err("Choose a scroll direction".into()),
            };
            let steps = binding
                .setting("wheel_steps")
                .and_then(serde_json::Value::as_u64)
                .unwrap_or(1)
                .clamp(1, 20) as i32;
            Request::Scroll {
                axis,
                steps: sign
                    * steps
                        .saturating_mul(ticks.unsigned_abs().min(128) as i32)
                        .clamp(1, 128),
            }
        }
        _ => return Err("Unsupported keyboard action".into()),
    })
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
        "hotkey" | "type_text" | "paste_text" | "key_macro" | "scroll" => {
            return Ok(Outcome::Keyboard(keyboard_request(binding, ticks)?));
        }
        "page" | "page_home" | "next" | "previous" | "back" | "page_history" => {
            let changed = workspace
                .navigate(&binding.kind, &binding.value)
                .map_err(|error| error.to_string())?;
            if !changed && binding.kind == "page_history" {
                return Ok(Outcome::Done("No previous page in this profile".into()));
            }
            return Ok(Outcome::Done(workspace.page_name().into()));
        }
        "switch_profile" => {
            workspace
                .switch_profile(binding)
                .map_err(|error| error.to_string())?;
            return Ok(Outcome::Done(format!(
                "{} · {}",
                workspace.profile_name(),
                workspace.page_name()
            )));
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
        kind if SystemAction::from_kind(kind).is_some() => {
            let action = SystemAction::from_kind(kind).expect("validated system action");
            if action.requires_hold() {
                return Err("Hold and release the assigned control to confirm".into());
            }
            return Ok(Outcome::System(action));
        }
        "audio_mixer" => return Ok(Outcome::ShowMixer),
        "audio_mixer_channel" => return Err("Assign the mixer channel to a dial press".into()),
        "media_rack" => return Ok(Outcome::ShowMedia),
        "media_dial" => return Err("Assign the media encoder to a dial press".into()),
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
        "app" | "close_app" => {
            if binding.value.trim().is_empty() {
                return Err("Choose an installed application".into());
            }
            return Ok(Outcome::Application(ApplicationRequest {
                id: binding.value.clone(),
                focus: app_focus(binding),
                close: binding.kind == "close_app",
            }));
        }
        "command" => {
            let args = shlex::split(&binding.value).ok_or("Invalid program arguments")?;
            let (program, args) = args.split_first().ok_or("Enter a program and arguments")?;
            let mut command = Command::new(program);
            command.args(args);
            command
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

#[cfg(test)]
mod launcher_tests {
    use super::*;
    #[test]
    fn imported_launcher_gestures_preserve_explicit_overrides() {
        let mut binding = BindingEditor::new("app", "", "sample.desktop");
        binding.set_setting("elgato_open_app", serde_json::json!(true));
        binding.set_setting("bring_to_front", serde_json::json!(true));
        binding.set_setting("long_press", serde_json::json!("quit"));
        assert!(app_focus(&binding));
        assert!(app_hold_close(&binding));
        binding.set_setting("hold_to_close", serde_json::json!(false));
        binding.set_setting("focus_existing", serde_json::json!(false));
        assert!(!app_focus(&binding));
        assert!(!app_hold_close(&binding));
    }
}
