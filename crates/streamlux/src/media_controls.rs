//! Built-in media rack and inline encoder roles.
use serde_json::json;
use std::time::{Duration, Instant};
use streamlux_core::{BindingEditor, ControlAddress, DeckLayout, DialDirection};
use streamlux_platform::media::{MediaAction, MediaPlayer};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Role {
    Track,
    Seek,
    Volume,
    Mode,
}
impl Role {
    pub const ALL: [Self; 4] = [Self::Track, Self::Seek, Self::Volume, Self::Mode];
    pub fn id(self) -> &'static str {
        match self {
            Self::Track => "track",
            Self::Seek => "seek",
            Self::Volume => "vol",
            Self::Mode => "mode",
        }
    }
    pub fn label(self) -> &'static str {
        match self {
            Self::Track => "Track",
            Self::Seek => "Seek",
            Self::Volume => "Volume",
            Self::Mode => "Mode",
        }
    }
    pub fn from_binding(binding: &BindingEditor) -> Option<Self> {
        let role = binding.setting("media_dial_role")?.as_str()?;
        Self::ALL
            .into_iter()
            .find(|candidate| candidate.id() == role)
    }
    pub fn reading(self, player: Option<&MediaPlayer>, position: Option<i64>) -> String {
        let Some(player) = player else {
            return self.label().into();
        };
        match self {
            Self::Track => format!("Track · {}", player.playback),
            Self::Seek => position
                .map(|pos| format!("Seek · {}:{:02}", pos / 60_000_000, pos / 1_000_000 % 60))
                .unwrap_or_else(|| "Seek".into()),
            Self::Volume => player
                .volume
                .map(|vol| {
                    if vol <= 0.0 {
                        "Volume · Muted".into()
                    } else {
                        format!("Volume · {:.0}%", vol * 100.0)
                    }
                })
                .unwrap_or_else(|| "Volume".into()),
            Self::Mode => {
                let shuffle = player
                    .shuffle
                    .map(|enabled| if enabled { "Shuffle on" } else { "Shuffle off" });
                let repeat = player.repeat.as_deref().map(|mode| match mode {
                    "Track" => "Repeat track",
                    "Playlist" => "Repeat all",
                    _ => "Repeat off",
                });
                let parts: Vec<_> = [shuffle, repeat].into_iter().flatten().collect();
                if parts.is_empty() {
                    "Mode".into()
                } else {
                    parts.join(" · ")
                }
            }
        }
    }
    pub fn binding(
        self,
        options: &BindingEditor,
        direction: DialDirection,
        rack: bool,
    ) -> BindingEditor {
        let (kind, default) = match (self, direction) {
            (Self::Track, DialDirection::Counterclockwise) => ("prev_track", ""),
            (Self::Track, DialDirection::Clockwise) => ("next_track", ""),
            (Self::Track, DialDirection::Press) => {
                (if rack { "media_now_playing" } else { "play" }, "")
            }
            (Self::Seek, DialDirection::Press) => (if rack { "play" } else { "media_restart" }, ""),
            (Self::Seek, _) => ("media_seek", if rack { "10" } else { "5" }),
            (Self::Volume, DialDirection::Press) => ("media_mute", ""),
            (Self::Volume, _) => ("media_volume", "5"),
            (Self::Mode, DialDirection::Press) => ("media_shuffle", ""),
            (Self::Mode, _) => ("media_repeat", ""),
        };
        let value = if !rack && !default.is_empty() {
            options
                .value
                .parse::<i32>()
                .ok()
                .map(i32::unsigned_abs)
                .filter(|value| *value > 0 && *value <= if self == Self::Seek { 600 } else { 100 })
                .map(|value| value.to_string())
                .unwrap_or_else(|| default.to_owned())
        } else {
            default.into()
        };
        let mut binding = action(options, kind, self.label(), &value);
        binding.set_setting("media_dial_role", json!(self.id()));
        if !rack && direction == DialDirection::Press {
            if !options.title.is_empty() {
                binding.title = options.title.clone();
            }
            binding.image = options.image.clone();
            binding.show_title = options.show_title;
        }
        binding
    }
}
pub fn preference(binding: &BindingEditor) -> &str {
    binding
        .setting("media_player")
        .and_then(serde_json::Value::as_str)
        .unwrap_or_default()
}
fn action(options: &BindingEditor, kind: &str, title: &str, value: &str) -> BindingEditor {
    let mut binding = BindingEditor::new(kind, title, value);
    for key in [
        "media_player",
        "media_title",
        "media_artist",
        "media_scroll",
    ] {
        if let Some(value) = options.setting(key) {
            binding.set_setting(key, value.clone());
        }
    }
    binding
}

pub struct MediaRack {
    options: BindingEditor,
    pub page: usize,
}
impl MediaRack {
    pub fn new(options: BindingEditor) -> Self {
        Self { options, page: 0 }
    }
    fn keys(layout: &DeckLayout) -> usize {
        usize::from(layout.columns) * usize::from(layout.rows)
    }
    fn entries(layout: &DeckLayout) -> Vec<(&'static str, &'static str, &'static str)> {
        let mut entries = vec![
            ("media_now_playing", "Now playing", ""),
            ("prev_track", "Previous track", ""),
            ("next_track", "Next track", ""),
            ("media_shuffle", "Shuffle", ""),
            ("media_repeat", "Repeat", ""),
            ("media_mute", "Toggle player mute", ""),
            ("media_seek", "Seek forward", "10"),
            ("media_seek", "Seek back", "-10"),
        ];
        if Self::keys(layout) < 4 {
            entries.insert(1, ("media_cover", "Album artwork", ""));
        }
        entries
    }
    fn capacity(layout: &DeckLayout) -> usize {
        Self::keys(layout).saturating_sub(3).max(1)
    }
    pub fn pages(&self, layout: &DeckLayout) -> usize {
        Self::entries(layout)
            .len()
            .div_ceil(Self::capacity(layout))
            .max(1)
    }
    pub fn move_page(&mut self, layout: &DeckLayout, direction: i32) {
        let pages = self.pages(layout);
        self.page = (self.page.min(pages - 1) as i64 + i64::from(direction))
            .rem_euclid(pages as i64) as usize;
    }
    pub fn binding(&self, layout: &DeckLayout, address: ControlAddress) -> BindingEditor {
        let empty = || BindingEditor::new("empty", "", "");
        match address {
            ControlAddress::Dial { index, direction } if index < layout.dials => Role::ALL
                .get(usize::from(index))
                .map(|role| role.binding(&self.options, direction, true))
                .unwrap_or_else(empty),
            ControlAddress::Key { column, row } if column < layout.columns && row < layout.rows => {
                let key = usize::from(row) * usize::from(layout.columns) + usize::from(column);
                let keys = Self::keys(layout);
                let page = self.page.min(self.pages(layout) - 1);
                if key == keys - 1 {
                    return BindingEditor::new("rack_close", "Exit controls", "");
                }
                if keys >= 3 && key == keys - 2 {
                    return BindingEditor::new("rack_next", "Next ›", "");
                }
                if keys >= 4 && key == keys - 3 {
                    return if page == 0 {
                        action(&self.options, "media_cover", "Album artwork", "")
                    } else {
                        BindingEditor::new("rack_previous", "‹ Previous", "")
                    };
                }
                let index = page * Self::capacity(layout) + key;
                Self::entries(layout)
                    .get(index)
                    .map(|(kind, title, value)| action(&self.options, kind, title, value))
                    .unwrap_or_else(empty)
            }
            _ => empty(),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Group {
    pub preference: String,
    pub slots: Vec<(u8, Role)>,
    pub title: bool,
    pub artist: bool,
    pub scroll: bool,
}
impl Group {
    pub fn new(binding: &BindingEditor) -> Self {
        let enabled =
            |key| binding.setting(key).and_then(serde_json::Value::as_bool) != Some(false);
        Self {
            preference: preference(binding).to_owned(),
            slots: Vec::new(),
            title: enabled("media_title"),
            artist: enabled("media_artist"),
            scroll: enabled("media_scroll"),
        }
    }
}
#[derive(Clone, Debug)]
pub struct Scrub {
    pub group: Group,
    pub owner: String,
    pub track: String,
    pub target: i64,
    pub deadline: Instant,
}
impl Scrub {
    pub fn update(
        previous: Option<&Self>,
        group: Group,
        player: &MediaPlayer,
        offset: i64,
        elapsed: Duration,
        now: Instant,
    ) -> Option<Self> {
        let track = player.track.as_ref()?;
        let length = player.length?;
        if !player.can_seek {
            return None;
        }
        let base = previous
            .filter(|old| old.group == group && old.owner == player.owner && &old.track == track)
            .map(|old| old.target)
            .or_else(|| player.position_after(elapsed))?;
        Some(Self {
            group,
            owner: player.owner.clone(),
            track: track.clone(),
            target: base.saturating_add(offset).clamp(0, length),
            deadline: now + Duration::from_millis(300),
        })
    }
    pub fn matches(&self, player: &MediaPlayer) -> bool {
        self.owner == player.owner && player.track.as_deref() == Some(&self.track)
    }
    pub fn action(self) -> MediaAction {
        MediaAction::SetPosition {
            owner: self.owner,
            track: self.track,
            position: self.target,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn scrub_accumulates_both_directions_clamps_and_rejects_replaced_tracks() {
        let binding = BindingEditor::new("media_dial", "", "10");
        let mut group = Group::new(&binding);
        group.slots = vec![(1, Role::Seek)];
        let mut player = MediaPlayer {
            name: "fixture".into(),
            family: "fixture".into(),
            owner: ":1.83".into(),
            playback: "Paused".into(),
            can_control: true,
            recent: false,
            volume: Some(0.65),
            title: Some("Track".into()),
            artist: None,
            artwork: None,
            track: Some("/track/1".into()),
            length: Some(120_000_000),
            position: Some(45_000_000),
            rate: 1.0,
            can_seek: true,
            shuffle: Some(false),
            repeat: Some("None".into()),
        };
        let now = Instant::now();
        let first = Scrub::update(
            None,
            group.clone(),
            &player,
            10_000_000,
            Duration::ZERO,
            now,
        )
        .unwrap();
        assert_eq!(first.target, 55_000_000);
        let second = Scrub::update(
            Some(&first),
            group.clone(),
            &player,
            -20_000_000,
            Duration::ZERO,
            now,
        )
        .unwrap();
        assert_eq!(second.target, 35_000_000);
        let third = Scrub::update(
            Some(&second),
            group.clone(),
            &player,
            120_000_000,
            Duration::ZERO,
            now,
        )
        .unwrap();
        assert_eq!(third.target, 120_000_000);
        player.track = Some("/track/2".into());
        player.position = Some(2_000_000);
        assert!(!third.matches(&player));
        let next = Scrub::update(
            Some(&third),
            group,
            &player,
            -10_000_000,
            Duration::ZERO,
            now,
        )
        .unwrap();
        assert_eq!(next.target, 0);
        assert_eq!(
            next.action(),
            MediaAction::SetPosition {
                owner: ":1.83".into(),
                track: "/track/2".into(),
                position: 0
            }
        );
    }

    #[test]
    fn rack_and_inline_controls_preserve_signed_roles_and_player() {
        let mut binding = BindingEditor::new("media_rack", "", "");
        binding.set_setting("media_player", json!("spotify"));
        let layout = DeckLayout {
            name: "Plus".into(),
            columns: 4,
            rows: 2,
            dials: 4,
            infobar: false,
        };
        let rack = MediaRack::new(binding);
        assert_eq!(rack.pages(&layout), 2);
        let turn = rack.binding(
            &layout,
            ControlAddress::Dial {
                index: 1,
                direction: DialDirection::Counterclockwise,
            },
        );
        assert_eq!(turn.kind, "media_seek");
        assert_eq!(turn.value, "10");
        assert_eq!(preference(&turn), "spotify");
        assert_eq!(Role::from_binding(&turn), Some(Role::Seek));
        assert_eq!(
            rack.binding(&layout, ControlAddress::Key { column: 1, row: 1 })
                .kind,
            "media_cover"
        );
        assert_eq!(
            rack.binding(&layout, ControlAddress::Key { column: 3, row: 1 })
                .kind,
            "rack_close"
        );
    }
}
