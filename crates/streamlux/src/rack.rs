//! Temporary control pages for built-in integrations.
use crate::{ha_worker::Inventory, mixer::Mixer};
use streamlux_core::{BindingEditor, ControlAddress, DeckLayout, DialDirection};
use streamlux_platform::{
    audio::AudioSnapshot,
    home_assistant::{Room, RoomEntry},
};

pub enum Rack {
    Mixer(Mixer),
    HomeRoom(RoomRack),
}

impl Rack {
    pub fn title(&self) -> &str {
        match self {
            Self::Mixer(_) => "Application mixer",
            Self::HomeRoom(room) => &room.room.name,
        }
    }
    pub fn press_label(&self) -> &str {
        match self {
            Self::Mixer(_) => "Mute",
            Self::HomeRoom(_) => "Toggle",
        }
    }
    pub fn page(&self) -> usize {
        match self {
            Self::Mixer(mixer) => mixer.page,
            Self::HomeRoom(room) => room.page,
        }
    }
    pub fn pages(&self, layout: &DeckLayout, audio: Option<&AudioSnapshot>) -> usize {
        match self {
            Self::Mixer(mixer) => mixer.pages(layout, audio),
            Self::HomeRoom(room) => room.pages(layout),
        }
    }
    pub fn move_page(
        &mut self,
        layout: &DeckLayout,
        audio: Option<&AudioSnapshot>,
        direction: i32,
    ) {
        match self {
            Self::Mixer(mixer) => mixer.move_page(layout, audio, direction),
            Self::HomeRoom(room) => room.move_page(layout, direction),
        }
    }
    pub fn binding(
        &self,
        layout: &DeckLayout,
        address: ControlAddress,
        audio: Option<&AudioSnapshot>,
        ha: Option<&Inventory>,
    ) -> BindingEditor {
        match self {
            Self::Mixer(mixer) => mixer.binding(layout, address, audio),
            Self::HomeRoom(room) => room.binding(layout, address, ha),
        }
    }
}

pub struct RoomRack {
    room: Room,
    page: usize,
}
impl RoomRack {
    pub fn new(room: Room) -> Self {
        Self { room, page: 0 }
    }
    pub fn capacity(layout: &DeckLayout) -> usize {
        let keys = usize::from(layout.columns) * usize::from(layout.rows);
        let available = keys.saturating_sub(3);
        if layout.dials > 0 {
            available.min(usize::from(layout.dials))
        } else {
            available
        }
    }
    fn pages(&self, layout: &DeckLayout) -> usize {
        self.room
            .entries
            .len()
            .div_ceil(Self::capacity(layout).max(1))
            .max(1)
    }
    fn move_page(&mut self, layout: &DeckLayout, direction: i32) {
        let pages = self.pages(layout);
        self.page = (self.page.min(pages - 1) as i64 + i64::from(direction))
            .rem_euclid(pages as i64) as usize;
    }
    fn entry_binding(
        entry: &RoomEntry,
        direction: DialDirection,
        inventory: Option<&Inventory>,
    ) -> BindingEditor {
        let label = if !entry.alias.is_empty() {
            entry.alias.as_str()
        } else {
            inventory
                .and_then(|inventory| inventory.states.get(&entry.entity))
                .map(|state| state.name.as_str())
                .unwrap_or(&entry.entity)
        };
        let light = entry.entity.starts_with("light.");
        if direction == DialDirection::Press {
            let mut binding = BindingEditor::new("ha_toggle", label, &entry.entity);
            if light {
                binding.set_setting("ha_hold_full", serde_json::json!(true));
            }
            binding
        } else if light {
            BindingEditor::new("ha_brightness", label, &entry.entity)
        } else {
            BindingEditor::new("empty", "", "")
        }
    }
    fn binding(
        &self,
        layout: &DeckLayout,
        address: ControlAddress,
        inventory: Option<&Inventory>,
    ) -> BindingEditor {
        let empty = || BindingEditor::new("empty", "", "");
        let capacity = Self::capacity(layout);
        let keys = usize::from(layout.columns) * usize::from(layout.rows);
        if capacity == 0 {
            return empty();
        }
        let start = self.page.min(self.pages(layout) - 1) * capacity;
        let (index, direction) = match address {
            ControlAddress::Key { column, row } if column < layout.columns && row < layout.rows => {
                let index = usize::from(row) * usize::from(layout.columns) + usize::from(column);
                if index == keys - 3 {
                    return BindingEditor::new("rack_previous", "‹ Previous", "");
                }
                if index == keys - 2 {
                    return BindingEditor::new("rack_close", "Close room", "");
                }
                if index == keys - 1 {
                    return BindingEditor::new("rack_next", "Next ›", "");
                }
                (index, DialDirection::Press)
            }
            ControlAddress::Dial { index, direction }
                if usize::from(index) < capacity && layout.dials > 0 =>
            {
                (usize::from(index), direction)
            }
            _ => return empty(),
        };
        if index >= capacity {
            return empty();
        }
        self.room
            .entries
            .get(start + index)
            .map(|entry| Self::entry_binding(entry, direction, inventory))
            .unwrap_or_else(empty)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn light_and_switch_room_controls_use_their_own_capabilities() {
        let room = Room {
            id: "office".into(),
            name: "Office".into(),
            entries: vec![
                RoomEntry {
                    entity: "light.desk".into(),
                    alias: "Desk".into(),
                },
                RoomEntry {
                    entity: "switch.monitor".into(),
                    alias: "Monitor".into(),
                },
            ],
        };
        let rack = RoomRack::new(room);
        let layout = DeckLayout {
            name: "Plus".into(),
            columns: 4,
            rows: 2,
            dials: 4,
        };
        assert_eq!(
            rack.binding(
                &layout,
                ControlAddress::Dial {
                    index: 0,
                    direction: DialDirection::Counterclockwise
                },
                None
            )
            .kind,
            "ha_brightness"
        );
        assert_eq!(
            rack.binding(
                &layout,
                ControlAddress::Dial {
                    index: 0,
                    direction: DialDirection::Clockwise
                },
                None
            )
            .value,
            "light.desk"
        );
        assert_eq!(
            rack.binding(
                &layout,
                ControlAddress::Dial {
                    index: 1,
                    direction: DialDirection::Counterclockwise
                },
                None
            )
            .kind,
            "empty"
        );
        assert_eq!(
            rack.binding(
                &layout,
                ControlAddress::Dial {
                    index: 1,
                    direction: DialDirection::Press
                },
                None
            )
            .value,
            "switch.monitor"
        );
        assert_eq!(
            rack.binding(&layout, ControlAddress::Key { column: 2, row: 1 }, None)
                .kind,
            "rack_close"
        );
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct InlineRoomConfig {
    pub profile: String,
    pub page: String,
    pub slots: Vec<u8>,
    pub default: String,
}

pub struct InlineRoom {
    pub config: InlineRoomConfig,
    pub room: Option<Room>,
    page: usize,
}
impl InlineRoom {
    pub fn new(config: InlineRoomConfig) -> Self {
        Self {
            config,
            room: None,
            page: 0,
        }
    }
    pub fn show(&mut self, room: Room) {
        self.room = Some(room);
        self.page = 0;
    }
    pub fn pages(&self) -> usize {
        self.room
            .as_ref()
            .map(|room| {
                room.entries
                    .len()
                    .div_ceil(self.config.slots.len().max(1))
                    .max(1)
            })
            .unwrap_or(1)
    }
    pub fn page(&self) -> usize {
        self.page
    }
    pub fn move_page(&mut self, direction: i32) {
        self.page =
            (self.page as i64 + i64::from(direction)).rem_euclid(self.pages() as i64) as usize;
    }
    pub fn binding(
        &self,
        index: u8,
        direction: DialDirection,
        inventory: Option<&Inventory>,
    ) -> Option<BindingEditor> {
        let slot = self.config.slots.iter().position(|slot| *slot == index)?;
        let room = self.room.as_ref()?;
        let entry = room
            .entries
            .get(self.page * self.config.slots.len() + slot)?;
        Some(RoomRack::entry_binding(entry, direction, inventory))
    }
}

#[cfg(test)]
mod inline_tests {
    use super::*;
    #[test]
    fn inline_room_maps_nonadjacent_slots_and_pages() {
        let mut inline = InlineRoom::new(InlineRoomConfig {
            profile: "p".into(),
            page: "home".into(),
            slots: vec![0, 2],
            default: "office".into(),
        });
        inline.show(Room {
            id: "office".into(),
            name: "Office".into(),
            entries: (0..3)
                .map(|id| RoomEntry {
                    entity: format!("light.test{id}"),
                    alias: String::new(),
                })
                .collect(),
        });
        assert_eq!(inline.pages(), 2);
        assert_eq!(
            inline.binding(2, DialDirection::Press, None).unwrap().value,
            "light.test1"
        );
        assert!(inline.binding(1, DialDirection::Press, None).is_none());
        inline.move_page(1);
        assert_eq!(
            inline
                .binding(0, DialDirection::Counterclockwise, None)
                .unwrap()
                .value,
            "light.test2"
        );
        assert!(inline.binding(2, DialDirection::Press, None).is_none());
    }
}
