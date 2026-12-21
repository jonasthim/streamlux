use serde_json::{Value, json};
use std::{
    error::Error,
    fmt, fs,
    io::{self, Write},
    path::{Path, PathBuf},
};
use uuid::Uuid;

#[derive(Debug)]
pub enum WorkspaceError {
    Io(io::Error),
    Json(serde_json::Error),
    Invalid(&'static str),
    ChangedOnDisk,
}
impl fmt::Display for WorkspaceError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(error) => write!(f, "Workspace: {error}"),
            Self::Json(error) => write!(f, "Workspace JSON: {error}"),
            Self::Invalid(message) => f.write_str(message),
            Self::ChangedOnDisk => {
                f.write_str("The workspace changed on disk. Reload it before saving.")
            }
        }
    }
}
impl Error for WorkspaceError {}
impl From<io::Error> for WorkspaceError {
    fn from(error: io::Error) -> Self {
        Self::Io(error)
    }
}
impl From<serde_json::Error> for WorkspaceError {
    fn from(error: serde_json::Error) -> Self {
        Self::Json(error)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ControlAddress {
    Key { column: u8, row: u8 },
    Dial { index: u8, direction: DialDirection },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DialDirection {
    Counterclockwise,
    Press,
    Clockwise,
}

impl ControlAddress {
    fn location(self) -> (&'static str, String) {
        match self {
            Self::Key { column, row } => ("keys", format!("{column},{row}")),
            Self::Dial { index, direction } => (
                "dials",
                format!(
                    "{index}:{}",
                    match direction {
                        DialDirection::Counterclockwise => "ccw",
                        DialDirection::Press => "press",
                        DialDirection::Clockwise => "cw",
                    }
                ),
            ),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DeckLayout {
    pub name: String,
    pub columns: u8,
    pub rows: u8,
    pub dials: u8,
}

#[derive(Debug, Clone)]
pub struct BindingEditor {
    pub kind: String,
    pub title: String,
    pub value: String,
    pub image: String,
    pub show_title: bool,
    data: Value,
}

fn text(value: &Value, key: &str) -> String {
    value
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or_default()
        .into()
}

impl BindingEditor {
    pub fn new(kind: &str, title: &str, value: &str) -> Self {
        Self::from_data(
            json!({"kind":kind,"title":title,"value":value,"settings":{},"steps":[],"resources":{}}),
        )
    }

    fn from_data(data: Value) -> Self {
        Self {
            kind: data
                .get("kind")
                .and_then(Value::as_str)
                .unwrap_or("empty")
                .into(),
            title: text(&data, "title"),
            value: text(&data, "value"),
            image: text(&data, "image"),
            show_title: data
                .get("show_title")
                .and_then(Value::as_bool)
                .unwrap_or(true),
            data,
        }
    }
    pub fn setting(&self, key: &str) -> Option<&Value> {
        if self.data["kind"].as_str() == Some(self.kind.as_str()) {
            self.data["settings"].get(key)
        } else {
            None
        }
    }

    pub fn set_setting(&mut self, key: &str, value: Value) {
        if self.data["kind"].as_str() != Some(self.kind.as_str()) {
            self.data = json!({"kind":self.kind,"settings":{},"steps":[],"resources":{}});
        }
        if !self.data["settings"].is_object() {
            self.data["settings"] = json!({});
        }
        self.data["settings"][key] = value;
    }

    fn to_data(&self) -> Value {
        let same_kind = self.data.get("kind").and_then(Value::as_str) == Some(self.kind.as_str());
        let mut data = if same_kind {
            self.data.clone()
        } else {
            json!({"settings":{}, "steps":[], "resources":{}})
        };
        data["kind"] = json!(self.kind);
        data["title"] = json!(self.title);
        data["value"] = json!(self.value);
        data["image"] = json!(self.image);
        data["show_title"] = json!(self.show_title);
        data
    }
}

fn has_dial(page: &Value, index: u8) -> bool {
    page["dial_stacks"].get(index.to_string()).is_some()
        || ["press", "cw", "ccw"]
            .iter()
            .any(|mode| page["dials"].get(format!("{index}:{mode}")).is_some())
}

fn selected_layer(stack: &Value) -> Option<&Value> {
    let index = usize::try_from(stack["selected"].as_u64().unwrap_or(0)).ok()?;
    stack["layers"]
        .as_array()?
        .get(index)
        .filter(|layer| layer.is_object())
}

fn dial_binding<'a>(page: &'a Value, index: u8, address: &str) -> Option<&'a Value> {
    if let Some(stack) = page["dial_stacks"].get(index.to_string()) {
        return selected_layer(stack)?.get(address.split_once(':')?.1);
    }
    page["dials"].get(address)
}

pub struct Workspace {
    path: PathBuf,
    original: Option<Vec<u8>>,
    data: Value,
    profile: usize,
    page: usize,
}

fn uuid() -> String {
    Uuid::new_v4().to_string()
}
fn new_workspace() -> Value {
    let profile = uuid();
    let page = uuid();
    json!({"version":1,"brightness":70,"profile_id":profile,"plugin_settings":{},"undo":[],"redo":[],
        "profiles":[{"id":profile,"name":"Default","page_id":page,"preview_model":"Stream Deck +","pages":[{"id":page,"name":"Home","parent":"","keys":{},"dials":{},"dial_stacks":{}}]}]})
}

impl Workspace {
    pub fn open(path: PathBuf) -> Result<Self, WorkspaceError> {
        let original = match fs::read(&path) {
            Ok(bytes) => Some(bytes),
            Err(error) if error.kind() == io::ErrorKind::NotFound => None,
            Err(error) => return Err(error.into()),
        };
        let data = match &original {
            Some(bytes) => serde_json::from_slice(bytes)?,
            None => new_workspace(),
        };
        let mut workspace = Self {
            path,
            original,
            data,
            profile: 0,
            page: 0,
        };
        workspace.validate()?;
        workspace.restore_selection();
        Ok(workspace)
    }
    fn validate(&self) -> Result<(), WorkspaceError> {
        if self.data.get("version").and_then(Value::as_u64) != Some(1) {
            return Err(WorkspaceError::Invalid("Unsupported workspace version"));
        }
        let profiles = self
            .data
            .get("profiles")
            .and_then(Value::as_array)
            .filter(|items| !items.is_empty())
            .ok_or(WorkspaceError::Invalid("Workspace requires a profile"))?;
        for profile in profiles {
            if profile.get("id").and_then(Value::as_str).is_none()
                || profile.get("name").and_then(Value::as_str).is_none()
            {
                return Err(WorkspaceError::Invalid("Invalid profile"));
            }
            let pages = profile
                .get("pages")
                .and_then(Value::as_array)
                .filter(|items| !items.is_empty())
                .ok_or(WorkspaceError::Invalid("Profile requires a page"))?;
            for page in pages {
                if page.get("id").and_then(Value::as_str).is_none()
                    || page.get("name").and_then(Value::as_str).is_none()
                    || !page.get("keys").is_none_or(Value::is_object)
                    || !page.get("dials").is_none_or(Value::is_object)
                {
                    return Err(WorkspaceError::Invalid("Invalid profile page"));
                }
            }
        }
        Ok(())
    }
    fn restore_selection(&mut self) {
        let id = self.data["profile_id"].as_str().unwrap_or_default();
        self.profile = self
            .profiles()
            .iter()
            .position(|item| item["id"].as_str() == Some(id))
            .unwrap_or(0);
        let id = self.current_profile()["page_id"]
            .as_str()
            .unwrap_or_default();
        self.page = self
            .pages()
            .iter()
            .position(|item| item["id"].as_str() == Some(id))
            .unwrap_or(0);
    }
    pub(crate) fn add_imported_profile(
        &mut self,
        mut profile: Value,
    ) -> Result<(), WorkspaceError> {
        let original = profile["name"]
            .as_str()
            .unwrap_or("Imported profile")
            .to_owned();
        let mut name = original.clone();
        let mut suffix = 2;
        while self
            .profiles()
            .iter()
            .any(|profile| profile["name"].as_str() == Some(&name))
        {
            name = format!("{original} ({suffix})");
            suffix += 1;
        }
        profile["name"] = json!(name);
        let index = self.profiles().len();
        self.record("Import original Stream Deck layout");
        self.data["profiles"]
            .as_array_mut()
            .expect("validated profiles")
            .push(profile);
        self.select_profile(index);
        Ok(())
    }
    pub fn path(&self) -> &Path {
        &self.path
    }
    pub fn profiles(&self) -> &[Value] {
        self.data["profiles"]
            .as_array()
            .expect("validated profiles")
    }
    pub fn pages(&self) -> &[Value] {
        self.current_profile()["pages"]
            .as_array()
            .expect("validated pages")
    }
    fn current_profile(&self) -> &Value {
        &self.profiles()[self.profile]
    }
    fn current_page(&self) -> &Value {
        &self.pages()[self.page]
    }
    pub fn active_profile(&self) -> usize {
        self.profile
    }
    pub fn active_page(&self) -> usize {
        self.page
    }
    pub fn profile_name(&self) -> &str {
        self.current_profile()["name"].as_str().unwrap_or("Profile")
    }
    pub fn page_name(&self) -> &str {
        self.current_page()["name"].as_str().unwrap_or("Page")
    }
    pub fn brightness(&self) -> u8 {
        self.data["brightness"].as_u64().unwrap_or(70).min(100) as u8
    }
    pub fn select_profile(&mut self, index: usize) {
        if index >= self.profiles().len() {
            return;
        }
        self.profile = index;
        let id = self.current_profile()["id"].clone();
        self.data["profile_id"] = id;
        self.restore_selection();
    }
    pub fn select_page(&mut self, index: usize) {
        if index >= self.pages().len() {
            return;
        }
        self.page = index;
        let id = self.current_page()["id"].clone();
        self.data["profiles"][self.profile]["page_id"] = id;
    }
    pub fn layout(&self) -> DeckLayout {
        let profile = self.current_profile();
        let name = profile["preview_model"]
            .as_str()
            .filter(|v| !v.is_empty())
            .unwrap_or_else(|| match profile["source_model"].as_str().unwrap_or("") {
                "20GAA9901" => "Stream Deck (2017)",
                "20GAA9902" => "Stream Deck (2019)",
                "20GBA9901" | "20GBL9901" => "Stream Deck MK.2",
                "20GBX9901" => "Stream Deck + XL",
                "MARSHALL" => "Galleon PRO 80 SD",
                "CORSAIR_NORD_KBD" => "Vanguard 96",
                "CORSAIR_NUMARK_KBD" => "Vanguard 96 Wireless",
                "CORSAIR_NOVATION_KBD" => "Vanguard Pro 96",
                "CORSAIR_NOVATION_GUMA_KBD" => "Vanguard Pro 96 Gumayusi",
                "CORSAIR_ROLAND_KBD" => "Vanguard Air 99",
                "CORSAIR_ANCIENT_MICE" => "Nightsword v2 Wireless SD",
                "20GAI9901" | "20GAI9902" => "Stream Deck Mini",
                "20GAT9901" | "20GAT9902" => "Stream Deck XL",
                "20GBJ9901" => "Stream Deck Neo",
                "20GBO9901" => "Stream Deck Studio",
                "20GBF9901" => "Stream Deck Pedal",
                "GRETSCH" => "Galleon 100 SD",
                _ => "Stream Deck +",
            });
        if let Some(grid) = profile["preview_grid"].as_object()
            && let (Some(columns), Some(rows)) = (
                grid.get("columns").and_then(Value::as_u64),
                grid.get("rows").and_then(Value::as_u64),
            )
            && (1..=8).contains(&columns)
            && (1..=8).contains(&rows)
        {
            return DeckLayout {
                name: "Custom key grid".into(),
                columns: columns as u8,
                rows: rows as u8,
                dials: 0,
            };
        }
        let (columns, rows, dials) = match name {
            "Stream Deck +" => (4, 2, 4),
            "Stream Deck + XL" => (9, 4, 6),
            "Stream Deck XL" => (8, 4, 0),
            "Stream Deck Mini" => (3, 2, 0),
            "Stream Deck Neo" => (4, 2, 0),
            "Stream Deck Studio" => (16, 2, 2),
            "Stream Deck Pedal" => (3, 1, 0),
            "Galleon 100 SD" => (3, 4, 2),
            "Galleon PRO 80 SD" => (2, 3, 0),
            "Vanguard 96"
            | "Vanguard 96 Wireless"
            | "Vanguard Pro 96"
            | "Vanguard Pro 96 Gumayusi" => (1, 6, 0),
            "Vanguard Air 99" => (1, 7, 0),
            "Nightsword v2 Wireless SD" => (1, 1, 0),
            _ => (5, 3, 0),
        };
        DeckLayout {
            name: name.into(),
            columns,
            rows,
            dials,
        }
    }
    pub fn binding(&self, address: ControlAddress) -> BindingEditor {
        let (group, key) = address.location();
        let page = self.current_page();
        let pinned = &self.current_profile()["pinned"];
        let value = match address {
            ControlAddress::Key { .. } => page[group].get(&key).or_else(|| {
                pinned[group].get(&key).filter(|binding| {
                    binding["kind"].as_str() != Some("page") || binding["value"] != page["id"]
                })
            }),
            ControlAddress::Dial { index, .. } => {
                let source = if has_dial(page, index) { page } else { pinned };
                dial_binding(source, index, &key)
            }
        };
        BindingEditor::from_data(value.cloned().unwrap_or_else(|| json!({"kind":"empty"})))
    }

    pub fn dial_has_stack(&self, index: u8) -> bool {
        let page = self.current_page();
        let source = if has_dial(page, index) {
            page
        } else {
            &self.current_profile()["pinned"]
        };
        source["dial_stacks"].get(index.to_string()).is_some()
    }

    /// Relative controls share the opposite turn when a single direction was configured.
    /// A separately configured turn always wins, and wheel stacks reserve turns for layers.
    pub fn runtime_binding(&self, address: ControlAddress) -> BindingEditor {
        let binding = self.binding(address);
        let ControlAddress::Dial { index, direction } = address else {
            return binding;
        };
        let other_direction = match direction {
            DialDirection::Clockwise => DialDirection::Counterclockwise,
            DialDirection::Counterclockwise => DialDirection::Clockwise,
            DialDirection::Press => return binding,
        };
        if binding.kind != "empty" {
            return binding;
        }
        let page = self.current_page();
        let source = if has_dial(page, index) {
            page
        } else {
            &self.current_profile()["pinned"]
        };
        if source["dial_stacks"][index.to_string()]["wheel"].as_bool() == Some(true) {
            return binding;
        }
        let press = self.binding(ControlAddress::Dial {
            index,
            direction: DialDirection::Press,
        });
        if press.kind == "clock"
            || (press.kind == "plugin" && press.data["dial_keypad"].as_bool() != Some(true))
        {
            return binding;
        }
        let other = self.binding(ControlAddress::Dial {
            index,
            direction: other_direction,
        });
        let reversible = match other.kind.as_str() {
            "volume" | "brightness" | "media_volume" | "media_seek" | "ha_brightness" => true,
            "audio_device" | "audio_app" => {
                other.setting("audio_operation").and_then(Value::as_str) == Some("adjust")
                    && other.setting("audio_reassign").and_then(Value::as_bool) != Some(true)
            }
            _ => false,
        };
        if reversible { other } else { binding }
    }

    pub fn assign(
        &mut self,
        address: ControlAddress,
        binding: &BindingEditor,
    ) -> Result<(), WorkspaceError> {
        if self.current_profile()["plugin_source"]["readonly"].as_bool() == Some(true) {
            return Err(WorkspaceError::Invalid("This plugin profile is read-only"));
        }
        let (group, key) = address.location();
        let next = binding.to_data();
        if self.binding(address).to_data() == next {
            return Ok(());
        }
        let inherit = match address {
            ControlAddress::Dial { index, .. } if !has_dial(self.current_page(), index) => {
                let pinned = &self.current_profile()["pinned"];
                let index_string = index.to_string();
                let stack = pinned["dial_stacks"].get(&index_string).cloned();
                let slots: Vec<_> = ["press", "cw", "ccw"]
                    .iter()
                    .filter_map(|mode| {
                        let address = format!("{index}:{mode}");
                        pinned["dials"]
                            .get(&address)
                            .cloned()
                            .map(|value| (address, value))
                    })
                    .collect();
                Some((index_string, stack, slots))
            }
            _ => None,
        };
        // Validate an existing stack before touching undo history or other fields.
        if let ControlAddress::Dial { index, .. } = address {
            let source = if has_dial(self.current_page(), index) {
                self.current_page()
            } else {
                &self.current_profile()["pinned"]
            };
            if let Some(stack) = source["dial_stacks"].get(index.to_string()) {
                selected_layer(stack).ok_or(WorkspaceError::Invalid(
                    "Dial stack has an invalid selected layer",
                ))?;
                if stack["wheel"].as_bool() == Some(true) && !key.ends_with(":press") {
                    return Err(WorkspaceError::Invalid("Wheel-stack turns select a layer"));
                }
            }
        }
        self.record("Edit control");
        let page = &mut self.data["profiles"][self.profile]["pages"][self.page];
        if let Some((index, stack, slots)) = inherit {
            if let Some(stack) = stack {
                if !page["dial_stacks"].is_object() {
                    page["dial_stacks"] = json!({});
                }
                page["dial_stacks"][index] = stack;
            }
            if !page["dials"].is_object() {
                page["dials"] = json!({});
            }
            for (address, value) in slots {
                page["dials"][address] = value;
            }
        }
        if let ControlAddress::Dial { index, .. } = address
            && let Some(stack) = page["dial_stacks"].get_mut(index.to_string())
        {
            let selected = stack["selected"].as_u64().unwrap_or(0) as usize;
            let mode = key.split_once(':').expect("dial locator").1;
            stack["layers"][selected][mode] = next;
            return Ok(());
        }
        if !page[group].is_object() {
            page[group] = json!({});
        }
        page[group][key] = next;
        Ok(())
    }
    pub fn set_brightness(&mut self, percent: u8) {
        self.data["brightness"] = json!(percent.min(100));
    }
    fn snapshot(&self) -> Value {
        json!({"profiles":self.data["profiles"],"profile_id":self.data["profile_id"]})
    }
    fn record(&mut self, label: &str) {
        let entry =
            json!({"label":label,"state":self.snapshot(),"deck":self.data["preferred_deck"]});
        let stack = self.data["undo"].as_array_mut();
        if let Some(stack) = stack {
            stack.push(entry);
            while stack.len() > 25
                || serde_json::to_vec(stack).is_ok_and(|bytes| bytes.len() > 8 * 1024 * 1024)
            {
                stack.remove(0);
            }
        } else {
            self.data["undo"] = json!([entry]);
        }
        self.data["redo"] = json!([]);
    }
    pub fn move_history(&mut self, undo: bool) -> Result<bool, WorkspaceError> {
        let (from, to) = if undo {
            ("undo", "redo")
        } else {
            ("redo", "undo")
        };
        let Some(entry) = self.data[from]
            .as_array()
            .and_then(|items| items.last())
            .cloned()
        else {
            return Ok(false);
        };
        let opposite = json!({"label":entry["label"],"state":self.snapshot(),"deck":self.data["preferred_deck"]});
        let before = self.data.clone();
        self.data["profiles"] = entry["state"]["profiles"].clone();
        self.data["profile_id"] = entry["state"]["profile_id"].clone();
        if let Err(error) = self.validate() {
            self.data = before;
            return Err(error);
        }
        self.data[from]
            .as_array_mut()
            .expect("validated history entry")
            .pop();
        if let Some(stack) = self.data[to].as_array_mut() {
            stack.push(opposite)
        } else {
            self.data[to] = json!([opposite]);
        }
        self.restore_selection();
        Ok(true)
    }
    pub fn save(&mut self) -> Result<(), WorkspaceError> {
        let current = match fs::read(&self.path) {
            Ok(bytes) => Some(bytes),
            Err(error) if error.kind() == io::ErrorKind::NotFound => None,
            Err(error) => return Err(error.into()),
        };
        if current != self.original {
            return Err(WorkspaceError::ChangedOnDisk);
        }
        let bytes = serde_json::to_vec_pretty(&self.data)?;
        let parent = self
            .path
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        fs::create_dir_all(parent)?;
        let mut temp = tempfile::NamedTempFile::new_in(parent)?;
        temp.write_all(&bytes)?;
        temp.as_file().sync_all()?;
        temp.persist(&self.path).map_err(|error| error.error)?;
        self.original = Some(bytes);
        Ok(())
    }
}
