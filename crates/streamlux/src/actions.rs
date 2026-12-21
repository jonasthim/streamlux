use std::process::Command;
use streamlux_core::{BindingEditor, DialDirection, Workspace};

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
        category: "Audio and media",
        default: "5",
    },
    Action {
        kind: "mute",
        label: "Toggle mute",
        category: "Audio and media",
        default: "",
    },
    Action {
        kind: "play",
        label: "Play / pause",
        category: "Audio and media",
        default: "",
    },
    Action {
        kind: "next_track",
        label: "Next track",
        category: "Audio and media",
        default: "",
    },
    Action {
        kind: "prev_track",
        label: "Previous track",
        category: "Audio and media",
        default: "",
    },
    Action {
        kind: "media_stop",
        label: "Stop playback",
        category: "Audio and media",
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
        "volume" => {
            let volume = amount()?
                .saturating_mul(direction)
                .saturating_mul(ticks)
                .clamp(-100, 100);
            if volume == 0 {
                return Ok(Outcome::Done("Volume unchanged".into()));
            }
            let step = format!(
                "{}%{}",
                volume.unsigned_abs(),
                if volume > 0 { "+" } else { "-" }
            );
            let mut cmd = Command::new("wpctl");
            cmd.args([
                "set-volume",
                "--limit",
                "1.0",
                "@DEFAULT_AUDIO_SINK@",
                &step,
            ]);
            cmd
        }
        "mute" => {
            let mut cmd = Command::new("wpctl");
            cmd.args(["set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"]);
            cmd
        }
        "play" | "next_track" | "prev_track" | "media_stop" => {
            let mut cmd = Command::new("playerctl");
            cmd.arg(match binding.kind.as_str() {
                "play" => "play-pause",
                "next_track" => "next",
                "prev_track" => "previous",
                _ => "stop",
            });
            cmd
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
