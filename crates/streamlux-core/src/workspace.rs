use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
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
    Infobar,
    Dial { index: u8, direction: DialDirection },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DialDirection {
    Counterclockwise,
    Press,
    Clockwise,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DialStackKind {
    Stack,
    Wheel,
    Routed,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DialStackInfo {
    pub kind: DialStackKind,
    pub selected: usize,
    pub count: usize,
    pub show_indicator: bool,
    pub inverted: bool,
}
impl DialStackInfo {
    pub(crate) fn from_data(stack: &Value) -> Option<Self> {
        let count = stack["layers"].as_array()?.len();
        let kind = if stack["wheel"].as_bool() == Some(true) {
            DialStackKind::Wheel
        } else if stack["routed"].as_bool() == Some(true) {
            DialStackKind::Routed
        } else {
            DialStackKind::Stack
        };
        let selected = usize::try_from(stack["selected"].as_u64().unwrap_or(0)).ok()?;
        let info = Self {
            kind,
            selected,
            count,
            show_indicator: stack["show_indicator"].as_bool() != Some(false),
            inverted: stack["inverted"].as_bool() == Some(true),
        };
        (selected < count
            && count <= info.limit()
            && stack["layers"].as_array()?.iter().all(Value::is_object))
        .then_some(info)
    }
    pub fn limit(&self) -> usize {
        if self.kind == DialStackKind::Routed {
            2
        } else {
            64
        }
    }
    pub fn position(&self) -> Option<String> {
        (self.kind == DialStackKind::Stack && self.show_indicator && self.count > 1)
            .then(|| format!("{}/{}", self.selected + 1, self.count))
    }
}

impl ControlAddress {
    pub(crate) fn location(self) -> (&'static str, String) {
        match self {
            Self::Key { column, row } => ("keys", format!("{column},{row}")),
            Self::Infobar => ("infobar", String::new()),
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

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ControlScope {
    Empty,
    Page,
    Inherited,
    Override,
}
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ScopeChange {
    Pin,
    Unpin,
    Customize,
    Restore,
}

/// Identifies a persisted action independently of page navigation and dial selection.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BindingLocation {
    pub context: (String, String),
    pub address: ControlAddress,
    pub pinned: bool,
    pub layer: Option<usize>,
    pub path: Vec<usize>,
}
impl BindingLocation {
    pub fn same_slot(&self, other: &Self) -> bool {
        self.context.0 == other.context.0
            && self.pinned == other.pinned
            && (self.pinned || self.context.1 == other.context.1)
            && self.address == other.address
            && self.layer == other.layer
            && self.path == other.path
    }
    pub fn child(&self, index: usize) -> Self {
        let mut location = self.clone();
        location.path.push(index);
        location
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DeckLayout {
    pub name: String,
    pub columns: u8,
    pub rows: u8,
    pub dials: u8,
    pub infobar: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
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

    pub(crate) fn from_data(data: Value) -> Self {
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
    /// Compare the configured action tree while ignoring runtime-owned settings.
    pub fn same_action_tree(&self, other: &Self) -> bool {
        fn without_runtime_data(mut binding: BindingEditor) -> BindingEditor {
            if binding.kind == "plugin" {
                binding.replace_settings(json!({}));
                binding.replace_resources(json!({}));
            } else if binding.kind == "clock" {
                binding.set_setting("clock_selected", json!(0));
            }
            let children = binding.steps();
            if !children.is_empty() {
                binding.replace_steps(children.into_iter().map(without_runtime_data).collect());
            }
            binding
        }
        without_runtime_data(self.clone()).to_data()
            == without_runtime_data(other.clone()).to_data()
    }
    pub fn update_plugin_child(
        &mut self,
        path: &[usize],
        action: &str,
        field: &str,
        value: Value,
    ) -> bool {
        if let Some((index, rest)) = path.split_first() {
            let mut steps = self.steps();
            if let Some(child) = steps.get_mut(*index)
                && child.update_plugin_child(rest, action, field, value)
            {
                self.replace_steps(steps);
                return true;
            }
            return false;
        }
        if self.kind != "plugin" || self.value != action {
            return false;
        }
        match field {
            "settings" => self.replace_settings(value),
            "resources" => self.replace_resources(value),
            _ => return false,
        }
        true
    }
    pub fn steps(&self) -> Vec<Self> {
        if self.data["kind"] != self.kind {
            return Vec::new();
        }
        self.data["steps"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|step| Self::from_data(step.clone()))
            .collect()
    }
    pub fn replace_steps(&mut self, steps: Vec<Self>) {
        if self.data["kind"] != self.kind {
            self.data = self.to_data();
        }
        self.data["steps"] = Value::Array(steps.into_iter().map(|step| step.to_data()).collect());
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

    pub fn settings(&self) -> Value {
        self.data
            .get("settings")
            .filter(|value| self.data["kind"] == self.kind && value.is_object())
            .cloned()
            .unwrap_or_else(|| json!({}))
    }
    pub fn resources(&self) -> Value {
        self.data
            .get("resources")
            .filter(|value| self.data["kind"] == self.kind && value.is_object())
            .cloned()
            .unwrap_or_else(|| json!({}))
    }
    pub fn replace_resources(&mut self, resources: Value) {
        if resources.is_object() {
            if self.data["kind"] != self.kind {
                self.data = self.to_data();
            }
            self.data["resources"] = resources;
        }
    }
    pub fn plugin_keypad(&self) -> bool {
        self.kind == "plugin" && self.data["dial_keypad"].as_bool() == Some(true)
    }
    pub fn set_plugin_keypad(&mut self, keypad: bool) {
        if self.kind == "plugin" {
            if self.data["kind"] != self.kind {
                self.data = self.to_data();
            }
            self.data["dial_keypad"] = json!(keypad);
        }
    }
    pub fn appearance(&self) -> crate::Appearance {
        crate::Appearance {
            title: self.title.clone(),
            image: self.image.clone(),
            show_title: self.show_title,
            style: self.title_style(),
        }
    }
    pub fn title_style(&self) -> crate::TitleStyle {
        crate::TitleStyle::from_saved(&self.data["title_style"])
    }
    pub fn set_title_style(&mut self, style: &crate::TitleStyle) {
        if self.data["kind"] != self.kind {
            self.data = self.to_data();
        }
        self.data["title_style"] = style.data();
    }
    pub fn set_appearance(&mut self, appearance: crate::Appearance) {
        self.title = appearance.title;
        self.image = appearance.image;
        self.show_title = appearance.show_title;
        self.set_title_style(&appearance.style);
    }
    pub fn plugin_alternate(&self) -> Option<crate::Appearance> {
        (self.kind == "plugin"
            && self.data["kind"] == self.kind
            && self.data["plugin_alternate"].is_object())
        .then(|| crate::Appearance::from_data(&self.data["plugin_alternate"]))
    }
    pub fn plugin_appearance(&self, state: usize) -> crate::Appearance {
        if state != self.plugin_state()
            && let Some(alternate) = self.plugin_alternate()
        {
            return alternate;
        }
        self.appearance()
    }
    pub fn set_plugin_alternate(&mut self, appearance: Option<crate::Appearance>) {
        if self.kind != "plugin" {
            return;
        }
        if self.data["kind"] != self.kind {
            self.data = self.to_data();
        }
        self.data["plugin_alternate"] = appearance.map(|face| face.data()).unwrap_or(Value::Null);
    }
    pub fn set_plugin_state(&mut self, state: usize) {
        if self.kind != "plugin" {
            return;
        }
        let state = state.min(1);
        if state != self.plugin_state()
            && let Some(alternate) = self.plugin_alternate()
        {
            let previous = self.appearance();
            self.set_appearance(alternate);
            self.set_plugin_alternate(Some(previous));
        }
        if self.data["kind"] != self.kind {
            self.data = self.to_data();
        }
        self.data["plugin_initial_state"] = json!(state);
    }
    pub fn plugin_multi_state(&self) -> usize {
        self.data["multi_state"].as_u64().unwrap_or(0).min(1) as usize
    }
    pub fn set_plugin_multi_state(&mut self, state: usize) {
        if self.kind == "plugin" {
            self.data["multi_state"] = json!(state.min(1));
        }
    }
    pub fn plugin_state(&self) -> usize {
        self.data["plugin_initial_state"]
            .as_u64()
            .unwrap_or(0)
            .min(1) as usize
    }
    pub fn replace_settings(&mut self, settings: Value) {
        if settings.is_object() {
            if self.data["kind"] != self.kind {
                self.data = self.to_data();
            }
            self.data["settings"] = settings;
        }
    }

    pub(crate) fn reversible_turn(&self) -> bool {
        match self.kind.as_str() {
            "volume" | "brightness" | "media_volume" | "media_seek" | "ha_brightness" => true,
            "audio_device" | "audio_app" => {
                self.setting("audio_operation").and_then(Value::as_str) == Some("adjust")
                    && self.setting("audio_reassign").and_then(Value::as_bool) != Some(true)
            }
            _ => false,
        }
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

pub(crate) fn walk_page_bindings(page: &mut Value, edit: &mut impl FnMut(&mut Value)) {
    fn walk(binding: &mut Value, edit: &mut impl FnMut(&mut Value)) {
        if !binding.is_object() {
            return;
        }
        edit(binding);
        if let Some(steps) = binding.get_mut("steps").and_then(Value::as_array_mut) {
            for step in steps {
                walk(step, edit);
            }
        }
    }
    for group in ["keys", "dials"] {
        if let Some(bindings) = page.get_mut(group).and_then(Value::as_object_mut) {
            for binding in bindings.values_mut() {
                walk(binding, edit);
            }
        }
    }
    if let Some(stacks) = page.get_mut("dial_stacks").and_then(Value::as_object_mut) {
        for stack in stacks.values_mut() {
            if let Some(layers) = stack.get_mut("layers").and_then(Value::as_array_mut) {
                for layer in layers {
                    if let Some(bindings) = layer.as_object_mut() {
                        for binding in bindings.values_mut() {
                            walk(binding, edit);
                        }
                    }
                }
            }
        }
    }
    if let Some(infobar) = page.get_mut("infobar") {
        walk(infobar, edit);
    }
}

pub(crate) fn has_dial(page: &Value, index: u8) -> bool {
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

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PluginProfileSource {
    pub plugin: String,
    pub name: String,
    pub device_type: u32,
    pub readonly: bool,
}
impl PluginProfileSource {
    fn matches(&self, value: &Value) -> bool {
        value["plugin"] == self.plugin
            && value["name"] == self.name
            && value["device_type"] == self.device_type
    }
    pub(crate) fn data(&self) -> Value {
        json!({"plugin":self.plugin,"name":self.name,"device_type":self.device_type,"readonly":self.readonly})
    }
}

pub struct Workspace {
    path: PathBuf,
    original: Option<Vec<u8>>,
    data: Value,
    profile: usize,
    page: usize,
    page_history: BTreeMap<String, Vec<String>>,
    pinned_origins: BTreeMap<(String, String), String>,
    plugin_views: Vec<String>,
    plugin_pages: BTreeMap<String, String>,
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
            page_history: BTreeMap::new(),
            pinned_origins: BTreeMap::new(),
            plugin_views: Vec::new(),
            plugin_pages: BTreeMap::new(),
        };
        workspace.validate()?;
        workspace.restore_selection();
        Ok(workspace)
    }
    fn validate(&self) -> Result<(), WorkspaceError> {
        Self::validate_data(&self.data)
    }
    pub(crate) fn validate_data(data: &Value) -> Result<(), WorkspaceError> {
        if data.get("version").and_then(Value::as_u64) != Some(1) {
            return Err(WorkspaceError::Invalid("Unsupported workspace version"));
        }
        let profiles = data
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
    pub(crate) fn data(&self) -> &Value {
        &self.data
    }
    pub(crate) fn restore_data(&mut self, data: Value) -> Result<(), WorkspaceError> {
        Self::validate_data(&data)?;
        self.data = data;
        self.page_history.clear();
        self.pinned_origins.clear();
        self.plugin_pages.clear();
        self.restore_selection();
        Ok(())
    }
    fn restore_selection(&mut self) {
        self.plugin_views.clear();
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
    pub(crate) fn add_imported_profile(&mut self, profile: Value) -> Result<(), WorkspaceError> {
        self.add_imported_profiles(vec![profile])
    }
    pub(crate) fn add_imported_profiles(
        &mut self,
        profiles: Vec<Value>,
    ) -> Result<(), WorkspaceError> {
        let index = self.append_imported_profiles(profiles, "Import profiles")?;
        self.select_profile(index);
        Ok(())
    }
    pub(crate) fn append_imported_profiles(
        &mut self,
        profiles: Vec<Value>,
        label: &str,
    ) -> Result<usize, WorkspaceError> {
        if profiles.is_empty() {
            return Err(WorkspaceError::Invalid("No profiles to import"));
        }
        let index = self.profiles().len();
        self.record(label);
        for mut profile in profiles {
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
            self.data["profiles"]
                .as_array_mut()
                .expect("validated profiles")
                .push(profile);
        }
        Ok(index)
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
    pub(crate) fn current_profile(&self) -> &Value {
        &self.profiles()[self.profile]
    }
    pub(crate) fn current_page(&self) -> &Value {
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
    pub fn page_position(&self) -> (usize, usize, bool) {
        let page = self.current_page();
        let parent = page["parent"].as_str().unwrap_or_default();
        let siblings = self
            .pages()
            .iter()
            .filter(|candidate| candidate["parent"].as_str().unwrap_or_default() == parent);
        let count = siblings.clone().count();
        let index = siblings
            .clone()
            .position(|candidate| candidate["id"] == page["id"])
            .unwrap_or(0);
        (
            index + 1,
            count.max(1),
            !parent.is_empty() || self.active_bundled_plugin().is_some(),
        )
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
        if let Some(profile) = self.plugin_views.last() {
            self.plugin_pages
                .insert(profile.clone(), text(self.current_page(), "id"));
        } else {
            let id = self.current_page()["id"].clone();
            self.data["profiles"][self.profile]["page_id"] = id;
        }
    }

    pub fn bundled_profile_index(&self, source: &PluginProfileSource) -> Option<usize> {
        self.profiles()
            .iter()
            .position(|profile| source.matches(&profile["plugin_source"]))
    }
    pub(crate) fn bundled_root_page(profile: &Value, page: usize) -> Option<usize> {
        profile["pages"]
            .as_array()?
            .iter()
            .enumerate()
            .filter(|(_, page)| page["parent"].as_str().unwrap_or_default().is_empty())
            .nth(page)
            .map(|(index, _)| index)
    }
    pub fn activate_bundled_profile(
        &mut self,
        index: usize,
        page: Option<usize>,
    ) -> Result<(), WorkspaceError> {
        let profile = self
            .profiles()
            .get(index)
            .filter(|profile| {
                profile["plugin_source"]["plugin"]
                    .as_str()
                    .is_some_and(|plugin| !plugin.is_empty())
            })
            .ok_or(WorkspaceError::Invalid("Bundled profile unavailable"))?;
        let id = text(profile, "id");
        let page_index = if let Some(page) = page {
            Self::bundled_root_page(profile, page).ok_or(WorkspaceError::Invalid(
                "Requested bundled profile page does not exist",
            ))?
        } else {
            let previous = self
                .plugin_pages
                .get(&id)
                .map(String::as_str)
                .unwrap_or_else(|| profile["page_id"].as_str().unwrap_or_default());
            profile["pages"]
                .as_array()
                .and_then(|pages| pages.iter().position(|page| page["id"] == previous))
                .unwrap_or(0)
        };
        if let Some(position) = self.plugin_views.iter().position(|profile| profile == &id) {
            self.plugin_views.truncate(position + 1);
        } else {
            self.plugin_views.push(id);
        }
        self.profile = index;
        self.select_page(page_index);
        Ok(())
    }
    pub fn active_bundled_plugin(&self) -> Option<&str> {
        self.plugin_views.last()?;
        self.current_profile()["plugin_source"]["plugin"].as_str()
    }
    pub fn return_from_bundled_profile(&mut self, plugin: &str) -> bool {
        if self.active_bundled_plugin() != Some(plugin) {
            return false;
        }
        self.plugin_views.pop();
        while let Some(previous) = self.plugin_views.last() {
            let index = self
                .profiles()
                .iter()
                .position(|profile| profile["id"] == *previous);
            if let Some(index) = index
                && self.activate_bundled_profile(index, None).is_ok()
            {
                return true;
            }
            self.plugin_views.pop();
        }
        self.restore_selection();
        true
    }
    pub fn clear_bundled_profiles(&mut self) -> bool {
        if self.plugin_views.is_empty() {
            return false;
        }
        self.restore_selection();
        true
    }
    pub fn navigate(&mut self, kind: &str, value: &str) -> Result<bool, WorkspaceError> {
        const PINNED_PARENT: &str = "streamlux-pinned-keys";
        let profile_id = self.current_profile()["id"]
            .as_str()
            .unwrap_or_default()
            .to_owned();
        let current = self.current_page()["id"]
            .as_str()
            .unwrap_or_default()
            .to_owned();
        let parent = self.current_page()["parent"]
            .as_str()
            .unwrap_or_default()
            .to_owned();
        let root = self
            .pages()
            .iter()
            .find(|page| page["parent"].as_str().unwrap_or_default().is_empty())
            .and_then(|page| page["id"].as_str())
            .unwrap_or(&current)
            .to_owned();
        let origin = if parent == PINNED_PARENT {
            self.pinned_origins
                .get(&(profile_id.clone(), current.clone()))
                .filter(|origin| {
                    self.pages()
                        .iter()
                        .any(|page| page["id"].as_str() == Some(origin.as_str()))
                })
                .cloned()
                .unwrap_or_else(|| root.clone())
        } else {
            parent.clone()
        };
        let target = match kind {
            "page" => value.to_owned(),
            "page_home" => root,
            "back" => origin,
            "next" | "previous" => {
                let siblings: Vec<_> = self
                    .pages()
                    .iter()
                    .filter(|page| page["parent"].as_str().unwrap_or_default() == parent)
                    .filter_map(|page| page["id"].as_str())
                    .collect();
                let index = siblings.iter().position(|id| *id == current).unwrap_or(0);
                let next = if kind == "next" {
                    index.checked_add(1)
                } else {
                    index.checked_sub(1)
                };
                next.and_then(|index| siblings.get(index))
                    .copied()
                    .unwrap_or(&current)
                    .to_owned()
            }
            "page_history" => {
                let valid: Vec<_> = self
                    .pages()
                    .iter()
                    .filter_map(|page| page["id"].as_str().map(str::to_owned))
                    .collect();
                let history = self.page_history.entry(profile_id.clone()).or_default();
                loop {
                    match history.pop() {
                        Some(target) if target != current && valid.contains(&target) => {
                            break target;
                        }
                        Some(_) => {}
                        None => return Ok(false),
                    }
                }
            }
            _ => return Err(WorkspaceError::Invalid("Unknown navigation action")),
        };
        if target.is_empty() || target == current {
            return Ok(false);
        }
        let index = self
            .pages()
            .iter()
            .position(|page| page["id"].as_str() == Some(target.as_str()))
            .ok_or(WorkspaceError::Invalid("Destination page unavailable"))?;
        if kind != "page_history" {
            let history = self.page_history.entry(profile_id.clone()).or_default();
            history.push(current.clone());
            if history.len() > 32 {
                history.remove(0);
            }
        }
        if self.pages()[index]["parent"].as_str() == Some(PINNED_PARENT) {
            let source = if matches!(kind, "next" | "previous") && parent == PINNED_PARENT {
                self.pinned_origins
                    .get(&(profile_id.clone(), current.clone()))
                    .cloned()
                    .unwrap_or(current)
            } else {
                current
            };
            // Avoid using a descendant of the target as the pinned folder's back destination.
            let mut ancestor = source.as_str();
            let mut safe = true;
            for _ in 0..self.pages().len() {
                if ancestor == target {
                    safe = false;
                    break;
                }
                let Some(page) = self
                    .pages()
                    .iter()
                    .find(|page| page["id"].as_str() == Some(ancestor))
                else {
                    break;
                };
                let parent = page["parent"].as_str().unwrap_or_default();
                if parent.is_empty() || parent == PINNED_PARENT {
                    break;
                }
                ancestor = parent;
            }
            if safe {
                self.pinned_origins.insert((profile_id, target), source);
            }
        }
        self.select_page(index);
        Ok(true)
    }

    pub fn switch_profile(&mut self, binding: &BindingEditor) -> Result<(), WorkspaceError> {
        if binding
            .setting("target_deck")
            .is_some_and(|value| value.as_str() != Some(""))
            || (binding.setting("target_deck").is_none()
                && binding
                    .setting("DeviceUUID")
                    .and_then(Value::as_str)
                    .is_some_and(|id| !id.is_empty()))
        {
            return Err(WorkspaceError::Invalid("Choose a local destination deck"));
        }
        let source_uuid = binding
            .setting("ProfileUUID")
            .and_then(Value::as_str)
            .and_then(|value| Uuid::parse_str(value).ok())
            .filter(|id| !id.is_nil());
        let mut matches = self.profiles().iter().enumerate().filter(|(_, profile)| {
            if !binding.value.is_empty() {
                profile["id"].as_str() == Some(binding.value.as_str())
            } else {
                source_uuid.is_some()
                    && profile["source_uuid"]
                        .as_str()
                        .and_then(|value| Uuid::parse_str(value).ok())
                        == source_uuid
            }
        });
        let (index, profile) = matches.next().ok_or(WorkspaceError::Invalid(
            "Choose an available destination profile",
        ))?;
        if matches.next().is_some() {
            return Err(WorkspaceError::Invalid("Destination profile is ambiguous"));
        }
        let pages = profile["pages"].as_array().expect("validated pages");
        let page = if let Some(value) = binding.setting("target_page") {
            let target = value.as_str().ok_or(WorkspaceError::Invalid(
                "Choose an available destination page",
            ))?;
            if target.is_empty() {
                None
            } else {
                Some(
                    pages
                        .iter()
                        .position(|page| page["id"].as_str() == Some(target))
                        .ok_or(WorkspaceError::Invalid("Destination page unavailable"))?,
                )
            }
        } else {
            let index = binding
                .setting("PageIndex")
                .map(|value| {
                    value
                        .as_u64()
                        .ok_or(WorkspaceError::Invalid("Destination page unavailable"))
                })
                .transpose()?
                .unwrap_or(0);
            if index == 0 {
                None
            } else {
                Some(
                    pages
                        .iter()
                        .enumerate()
                        .filter(|(_, page)| page["parent"].as_str().unwrap_or_default().is_empty())
                        .nth(
                            usize::try_from(index - 1).map_err(|_| {
                                WorkspaceError::Invalid("Destination page unavailable")
                            })?,
                        )
                        .map(|(index, _)| index)
                        .ok_or(WorkspaceError::Invalid("Destination page unavailable"))?,
                )
            }
        };
        self.select_profile(index);
        if let Some(page) = page {
            self.select_page(page);
        }
        Ok(())
    }

    pub fn create_profile(&mut self, name: &str) -> Result<(), WorkspaceError> {
        let name = name.trim();
        if name.is_empty() {
            return Err(WorkspaceError::Invalid("Enter a profile name"));
        }
        let profile = uuid();
        let page = uuid();
        let model = self.layout().name;
        self.record("Create profile");
        let index = self.profiles().len();
        self.data["profiles"].as_array_mut().expect("validated profiles").push(json!({"id":profile,"name":name,"page_id":page,"preview_model":model,"pages":[{"id":page,"name":"Home","parent":"","keys":{},"dials":{},"dial_stacks":{}}]}));
        self.select_profile(index);
        Ok(())
    }
    pub fn create_page(&mut self, name: &str) -> Result<(), WorkspaceError> {
        let name = name.trim();
        if name.is_empty() {
            return Err(WorkspaceError::Invalid("Enter a page name"));
        }
        if self.current_profile()["plugin_source"]["readonly"].as_bool() == Some(true) {
            return Err(WorkspaceError::Invalid("This plugin profile is read-only"));
        }
        let id = uuid();
        let index = self.pages().len();
        self.record("Create page");
        self.data["profiles"][self.profile]["pages"]
            .as_array_mut()
            .expect("validated pages")
            .push(json!({"id":id,"name":name,"parent":"","keys":{},"dials":{},"dial_stacks":{}}));
        self.select_page(index);
        Ok(())
    }
    pub fn create_linked_page(
        &mut self,
        address: ControlAddress,
        name: &str,
        binding: &mut BindingEditor,
    ) -> Result<(), WorkspaceError> {
        self.create_linked_page_at(address, None, name, binding)
    }
    pub fn create_linked_page_at(
        &mut self,
        address: ControlAddress,
        layer: Option<usize>,
        name: &str,
        binding: &mut BindingEditor,
    ) -> Result<(), WorkspaceError> {
        let name = name.trim();
        if name.is_empty() {
            return Err(WorkspaceError::Invalid("Enter a destination page name"));
        }
        if binding.kind != "page" {
            return Err(WorkspaceError::Invalid("Choose a page action"));
        }
        let id = uuid();
        let mut linked = binding.clone();
        linked.value = id.clone();
        if linked.title.is_empty() {
            linked.title = name.into();
        }
        self.assign_with_label(address, &linked, layer, "Create linked page")?;
        self.data["profiles"][self.profile]["pages"].as_array_mut().expect("validated pages").push(json!({"id":id,"name":name,"parent":"","keys":{"0,0":{"kind":"page_history","title":"Back","value":""}},"dials":{},"dial_stacks":{}}));
        *binding = linked;
        Ok(())
    }

    pub const PREVIEW_MODELS: &'static [&'static str] = &[
        "Stream Deck (2017)",
        "Stream Deck (2019)",
        "Stream Deck MK.2",
        "Stream Deck Mini",
        "Stream Deck XL",
        "Stream Deck +",
        "Stream Deck + XL",
        "Stream Deck Neo",
        "Stream Deck Studio",
        "Stream Deck Pedal",
        "Galleon 100 SD",
        "Galleon PRO 80 SD",
        "Vanguard 96",
        "Vanguard 96 Wireless",
        "Vanguard Pro 96",
        "Vanguard Pro 96 Gumayusi",
        "Vanguard Air 99",
        "Nightsword v2 Wireless SD",
    ];
    pub fn set_preview_model(&mut self, model: &str) -> Result<(), WorkspaceError> {
        if self.current_profile()["plugin_source"]["readonly"].as_bool() == Some(true) {
            return Err(WorkspaceError::Invalid("This plugin profile is read-only"));
        }
        if !Self::PREVIEW_MODELS.contains(&model) {
            return Err(WorkspaceError::Invalid("Unknown preview model"));
        }
        if self.current_profile()["preview_model"] == model
            && self.current_profile()["preview_grid"].is_null()
        {
            return Ok(());
        }
        self.record("Change preview deck");
        self.data["profiles"][self.profile]["preview_model"] = json!(model);
        self.data["profiles"][self.profile]
            .as_object_mut()
            .expect("validated profile")
            .remove("preview_grid");
        Ok(())
    }
    pub fn layout(&self) -> DeckLayout {
        Self::profile_layout(self.current_profile())
    }
    pub fn device_layout(&self) -> DeckLayout {
        let base = self
            .profiles()
            .iter()
            .find(|profile| profile["id"] == self.data["profile_id"])
            .unwrap_or(self.current_profile());
        Self::profile_layout(base)
    }
    fn profile_layout(profile: &Value) -> DeckLayout {
        let name = profile["preview_model"]
            .as_str()
            .filter(|v| !v.is_empty())
            .unwrap_or_else(|| match profile["source_model"].as_str().unwrap_or("") {
                "20GAA9901" => "Stream Deck (2017)",
                "20GAA9902" => "Stream Deck (2019)",
                "20GBA9901" | "20GBL9901" => "Stream Deck MK.2",
                "20GBD9901" => "Stream Deck +",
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
                _ if profile["pinned"]["infobar"].is_object()
                    || profile["pages"].as_array().is_some_and(|pages| {
                        pages.iter().any(|page| page["infobar"].is_object())
                    }) =>
                {
                    "Stream Deck Neo"
                }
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
                infobar: name == "Stream Deck Neo"
                    || grid.get("infobar").and_then(Value::as_bool) == Some(true),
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
            infobar: name == "Stream Deck Neo",
        }
    }
    pub fn control_scope(&self, address: ControlAddress) -> ControlScope {
        use crate::action_share::Control;
        let local = Control::read(self.current_page(), address).is_some();
        let pinned = Control::read(&self.current_profile()["pinned"], address).is_some();
        match (local, pinned) {
            (true, true) => ControlScope::Override,
            (true, false) => ControlScope::Page,
            (false, true) => ControlScope::Inherited,
            (false, false) => ControlScope::Empty,
        }
    }
    pub fn can_edit_control(&self) -> bool {
        self.current_profile()["plugin_source"]["readonly"].as_bool() != Some(true)
    }
    pub fn is_root_page(&self) -> bool {
        text(self.current_page(), "parent").is_empty()
    }
    pub(crate) fn validate_control_target(
        &self,
        address: ControlAddress,
    ) -> Result<(), WorkspaceError> {
        if !self.can_edit_control() {
            return Err(WorkspaceError::Invalid("This plugin profile is read-only"));
        }
        if address == ControlAddress::Infobar {
            return Err(WorkspaceError::Invalid("Select a key or a dial"));
        }
        Ok(())
    }
    pub(crate) fn place_shared_control(
        &mut self,
        address: ControlAddress,
        control: &crate::action_share::Control,
        folders: Vec<Value>,
    ) -> Result<usize, WorkspaceError> {
        self.validate_control_target(address)?;
        if !control.accepts(address) {
            return Err(WorkspaceError::Invalid(
                "Shared control does not match the destination",
            ));
        }
        let mut ids: std::collections::BTreeSet<_> =
            self.pages().iter().map(|page| text(page, "id")).collect();
        for folder in &folders {
            if text(folder, "id").is_empty() || !ids.insert(text(folder, "id")) {
                return Err(WorkspaceError::Invalid(
                    "Shared folder identity conflicts with an existing page",
                ));
            }
        }
        let count = folders.len();
        self.record("Import shared action");
        let pages = self.data["profiles"][self.profile]["pages"]
            .as_array_mut()
            .expect("validated pages");
        control.write(&mut pages[self.page], address);
        pages.extend(folders);
        Ok(count)
    }
    /// A pin moves the entire dial (including its stack) or a single key. Folder
    /// links shared across the profile retain the reserved pinned-page parent.
    pub fn change_control_scope(
        &mut self,
        address: ControlAddress,
        change: ScopeChange,
    ) -> Result<(), WorkspaceError> {
        use crate::action_share::Control;
        self.validate_control_target(address)?;
        let scope = self.control_scope(address);
        let expected = match change {
            ScopeChange::Pin => ControlScope::Page,
            ScopeChange::Unpin | ScopeChange::Customize => ControlScope::Inherited,
            ScopeChange::Restore => ControlScope::Override,
        };
        if scope != expected
            || matches!(change, ScopeChange::Pin | ScopeChange::Unpin) && !self.is_root_page()
        {
            return Err(WorkspaceError::Invalid(
                "Control scope has changed or is unavailable on this page",
            ));
        }
        let source = if change == ScopeChange::Pin {
            self.current_page()
        } else {
            &self.current_profile()["pinned"]
        };
        let control = Control::read(source, address)
            .ok_or(WorkspaceError::Invalid("Control is unavailable"))?;
        if change == ScopeChange::Pin && !control.occupied() {
            return Err(WorkspaceError::Invalid(
                "Assign an action before pinning this control",
            ));
        }
        let links = control.links();
        let page_id = text(self.current_page(), "id");
        self.record(match change {
            ScopeChange::Pin => "Pin control",
            ScopeChange::Unpin => "Unpin control",
            ScopeChange::Customize => "Customize pinned control",
            ScopeChange::Restore => "Restore pinned control",
        });
        let profile = &mut self.data["profiles"][self.profile];
        match change {
            ScopeChange::Pin => {
                Control::clear(&mut profile["pages"][self.page], address);
                control.write(&mut profile["pinned"], address);
            }
            ScopeChange::Unpin => {
                Control::clear(&mut profile["pinned"], address);
                control.write(&mut profile["pages"][self.page], address);
            }
            ScopeChange::Customize => control.write(&mut profile["pages"][self.page], address),
            ScopeChange::Restore => Control::clear(&mut profile["pages"][self.page], address),
        }
        if matches!(change, ScopeChange::Pin | ScopeChange::Unpin) {
            let mut still_pinned = std::collections::BTreeSet::new();
            walk_page_bindings(&mut profile["pinned"], &mut |binding| {
                if binding["kind"] == "page" {
                    still_pinned.insert(text(binding, "value"));
                }
            });
            for page in profile["pages"].as_array_mut().expect("validated pages") {
                if !links.contains(&text(page, "id")) || text(page, "parent").is_empty() {
                    continue;
                }
                if change == ScopeChange::Pin {
                    page["parent"] = json!("streamlux-pinned-keys");
                } else if page["parent"] == "streamlux-pinned-keys"
                    && !still_pinned.contains(&text(page, "id"))
                {
                    page["parent"] = json!(page_id);
                }
            }
        }
        Ok(())
    }

    pub fn binding(&self, address: ControlAddress) -> BindingEditor {
        let (group, key) = address.location();
        let page = self.current_page();
        let pinned = &self.current_profile()["pinned"];
        let value = match address {
            ControlAddress::Infobar => page
                .get("infobar")
                .filter(|binding| binding.is_object())
                .or_else(|| pinned.get("infobar").filter(|binding| binding.is_object())),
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

    pub fn binding_location(&self, address: ControlAddress) -> BindingLocation {
        Self::location_in(self.current_profile(), self.current_page(), address)
    }

    fn location_in(profile: &Value, page: &Value, address: ControlAddress) -> BindingLocation {
        let (group, key) = address.location();
        let pinned = match address {
            ControlAddress::Infobar => !page["infobar"].is_object(),
            ControlAddress::Key { .. } => page[group].get(&key).is_none(),
            ControlAddress::Dial { index, .. } => !has_dial(page, index),
        };
        let source = if pinned { &profile["pinned"] } else { page };
        let layer = match address {
            ControlAddress::Dial { index, .. } => source["dial_stacks"]
                .get(index.to_string())
                .map(|stack| stack["selected"].as_u64().unwrap_or(0) as usize),
            _ => None,
        };
        BindingLocation {
            context: (text(profile, "id"), text(page, "id")),
            address,
            pinned,
            layer,
            path: Vec::new(),
        }
    }

    pub fn binding_at(&self, location: &BindingLocation) -> Option<BindingEditor> {
        let profile = self
            .profiles()
            .iter()
            .find(|p| p["id"] == location.context.0)?;
        let page = profile["pages"]
            .as_array()?
            .iter()
            .find(|p| p["id"] == location.context.1)?;
        let source = if location.pinned {
            &profile["pinned"]
        } else {
            page
        };
        let (group, key) = location.address.location();
        let mut slot = match (location.address, location.layer) {
            (ControlAddress::Infobar, _) => source
                .get("infobar")
                .filter(|binding| binding.is_object())?,
            (ControlAddress::Dial { index, .. }, Some(layer)) => source["dial_stacks"]
                .get(index.to_string())?["layers"]
                .get(layer)?
                .get(key.split_once(':')?.1)?,
            _ => source[group].get(key)?,
        };
        for index in &location.path {
            slot = slot["steps"].get(*index)?;
        }
        Some(BindingEditor::from_data(slot.clone()))
    }

    fn binding_at_mut(&mut self, location: &BindingLocation) -> Option<&mut Value> {
        let profile = self.data["profiles"]
            .as_array_mut()?
            .iter_mut()
            .find(|p| p["id"] == location.context.0)?;
        let page_index = profile["pages"]
            .as_array()?
            .iter()
            .position(|p| p["id"] == location.context.1)?;
        let source = if location.pinned {
            &mut profile["pinned"]
        } else {
            &mut profile["pages"][page_index]
        };
        let (group, key) = location.address.location();
        let mut slot = match (location.address, location.layer) {
            (ControlAddress::Infobar, _) => source
                .get_mut("infobar")
                .filter(|binding| binding.is_object())?,
            (ControlAddress::Dial { index, .. }, Some(layer)) => source["dial_stacks"]
                .get_mut(index.to_string())?["layers"]
                .get_mut(layer)?
                .get_mut(key.split_once(':')?.1)?,
            _ => source[group].get_mut(key)?,
        };
        for index in &location.path {
            slot = slot["steps"].get_mut(*index)?;
        }
        Some(slot)
    }

    fn dial_source(&self, index: u8) -> &Value {
        if has_dial(self.current_page(), index) {
            self.current_page()
        } else {
            &self.current_profile()["pinned"]
        }
    }
    pub fn dial_stack(&self, index: u8) -> Option<DialStackInfo> {
        DialStackInfo::from_data(self.dial_source(index)["dial_stacks"].get(index.to_string())?)
    }
    pub fn dial_wheel(&self, index: u8) -> bool {
        self.dial_stack(index)
            .is_some_and(|stack| stack.kind == DialStackKind::Wheel)
    }
    pub fn dial_has_stack(&self, index: u8) -> bool {
        self.dial_source(index)["dial_stacks"]
            .get(index.to_string())
            .is_some()
    }
    pub fn dial_layer_binding(&self, address: ControlAddress, layer: usize) -> BindingEditor {
        let mut location = self.binding_location(address);
        location.layer = Some(layer);
        self.binding_at(&location)
            .unwrap_or_else(|| BindingEditor::new("empty", "", ""))
    }
    pub fn dial_layer_location(
        &self,
        address: ControlAddress,
        layer: Option<usize>,
    ) -> BindingLocation {
        let mut location = self.binding_location(address);
        if layer.is_some() {
            location.layer = layer;
        }
        location
    }
    fn edit_dial_stack(
        &mut self,
        index: u8,
        stack: Value,
        label: &str,
    ) -> Result<(), WorkspaceError> {
        if self.current_profile()["plugin_source"]["readonly"].as_bool() == Some(true) {
            return Err(WorkspaceError::Invalid("This plugin profile is read-only"));
        }
        self.record(label);
        let page = &mut self.data["profiles"][self.profile]["pages"][self.page];
        if !page["dials"].is_object() {
            page["dials"] = json!({});
        }
        if !page["dial_stacks"].is_object() {
            page["dial_stacks"] = json!({});
        }
        for mode in ["press", "cw", "ccw"] {
            page["dials"]
                .as_object_mut()
                .expect("dial map")
                .remove(&format!("{index}:{mode}"));
        }
        let layers = stack["layers"].as_array().expect("validated layers");
        if layers.is_empty() || (layers.len() == 1 && stack["wheel"] != true) {
            page["dial_stacks"]
                .as_object_mut()
                .expect("stack map")
                .remove(&index.to_string());
            if let Some(first) = layers.first().and_then(Value::as_object) {
                for (mode, binding) in first {
                    page["dials"][format!("{index}:{mode}")] = binding.clone();
                }
            }
            if !has_dial(page, index) {
                // An explicitly emptied page stays empty even if a pinned dial exists.
                page["dials"][format!("{index}:press")] = json!({"kind":"empty"});
            }
        } else {
            page["dial_stacks"][index.to_string()] = stack;
        }
        Ok(())
    }
    pub fn add_dial_layer(
        &mut self,
        index: u8,
        kind: DialStackKind,
    ) -> Result<usize, WorkspaceError> {
        let source = self.dial_source(index);
        let (mut stack, selected) = if let Some(existing) =
            source["dial_stacks"].get(index.to_string())
        {
            let info = DialStackInfo::from_data(existing)
                .ok_or(WorkspaceError::Invalid("Invalid dial stack"))?;
            if info.count == info.limit() {
                return Err(WorkspaceError::Invalid("Dial stack is full"));
            }
            let mut stack = existing.clone();
            stack["layers"]
                .as_array_mut()
                .expect("validated layers")
                .push(json!({}));
            (stack, info.count)
        } else {
            let mut first = serde_json::Map::new();
            for mode in ["press", "cw", "ccw"] {
                if let Some(binding) = source["dials"].get(format!("{index}:{mode}")) {
                    if binding["kind"] == "empty" {
                        continue;
                    }
                    if kind == DialStackKind::Wheel && mode != "press" {
                        return Err(WorkspaceError::Invalid(
                            "Clear the turn bindings to create an action wheel",
                        ));
                    }
                    first.insert(mode.to_owned(), binding.clone());
                }
            }
            let mut layers = vec![Value::Object(first)];
            // A new stack needs two layers to switch between, even when both are empty.
            if kind != DialStackKind::Wheel
                || !layers[0].as_object().expect("dial layer").is_empty()
            {
                layers.push(json!({}));
            }
            let selected = layers.len() - 1;
            (
                json!({"selected":0,"layers":layers,"wheel":kind == DialStackKind::Wheel,"routed":kind == DialStackKind::Routed,"show_indicator":true,"inverted":false}),
                selected,
            )
        };
        // The editing selection is separate from the live deck selection.
        if stack["selected"].is_null() {
            stack["selected"] = json!(0);
        }
        self.edit_dial_stack(index, stack, "Add dial layer")?;
        Ok(selected)
    }
    pub fn remove_dial_layer(&mut self, index: u8, layer: usize) -> Result<(), WorkspaceError> {
        let info = self
            .dial_stack(index)
            .ok_or(WorkspaceError::Invalid("Invalid dial stack"))?;
        if layer >= info.count {
            return Err(WorkspaceError::Invalid("Invalid dial layer"));
        }
        let mut stack = self.dial_source(index)["dial_stacks"][index.to_string()].clone();
        stack["layers"]
            .as_array_mut()
            .expect("validated layers")
            .remove(layer);
        stack["selected"] = json!(
            (info.selected - usize::from(layer < info.selected)).min(info.count.saturating_sub(2))
        );
        self.edit_dial_stack(index, stack, "Remove dial layer")
    }
    pub fn move_dial_layer(
        &mut self,
        index: u8,
        from: usize,
        to: usize,
    ) -> Result<(), WorkspaceError> {
        let info = self
            .dial_stack(index)
            .ok_or(WorkspaceError::Invalid("Invalid dial stack"))?;
        if from >= info.count || to >= info.count || from.abs_diff(to) != 1 {
            return Err(WorkspaceError::Invalid("Invalid dial layer move"));
        }
        let mut stack = self.dial_source(index)["dial_stacks"][index.to_string()].clone();
        stack["layers"]
            .as_array_mut()
            .expect("validated layers")
            .swap(from, to);
        stack["selected"] = json!(if info.selected == from {
            to
        } else if info.selected == to {
            from
        } else {
            info.selected
        });
        self.edit_dial_stack(index, stack, "Reorder dial layers")
    }
    pub fn configure_dial_stack(
        &mut self,
        index: u8,
        indicator: bool,
        inverted: bool,
    ) -> Result<(), WorkspaceError> {
        let info = self
            .dial_stack(index)
            .ok_or(WorkspaceError::Invalid("Invalid dial stack"))?;
        if info.show_indicator == indicator && info.inverted == inverted {
            return Ok(());
        }
        let mut stack = self.dial_source(index)["dial_stacks"][index.to_string()].clone();
        stack["show_indicator"] = json!(indicator);
        stack["inverted"] = json!(inverted);
        self.edit_dial_stack(index, stack, "Configure dial stack")
    }
    /// Deck selection is runtime state, like page navigation. It is persisted without undo.
    pub fn activate_dial_layer(&mut self, index: u8, layer: usize) -> Result<bool, WorkspaceError> {
        let info = self
            .dial_stack(index)
            .ok_or(WorkspaceError::Invalid("Invalid dial stack"))?;
        if layer >= info.count {
            return Err(WorkspaceError::Invalid("Invalid dial layer"));
        }
        if layer == info.selected {
            return Ok(false);
        }
        let pinned = !has_dial(self.current_page(), index);
        let profile = &mut self.data["profiles"][self.profile];
        let source = if pinned {
            &mut profile["pinned"]
        } else {
            &mut profile["pages"][self.page]
        };
        source["dial_stacks"][index.to_string()]["selected"] = json!(layer);
        Ok(true)
    }
    pub fn step_dial_layer(&mut self, index: u8, ticks: i32) -> Result<bool, WorkspaceError> {
        let info = self
            .dial_stack(index)
            .ok_or(WorkspaceError::Invalid("Invalid dial stack"))?;
        let delta = if info.kind == DialStackKind::Wheel && info.inverted {
            -i64::from(ticks)
        } else {
            i64::from(ticks)
        };
        let next = (info.selected as i64 + delta).rem_euclid(info.count as i64) as usize;
        self.activate_dial_layer(index, next)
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
        let reversible = other.reversible_turn();
        if reversible { other } else { binding }
    }

    pub fn assign(
        &mut self,
        address: ControlAddress,
        binding: &BindingEditor,
    ) -> Result<(), WorkspaceError> {
        self.assign_with_label(address, binding, None, "Edit control")
    }

    pub fn assign_dial_layer(
        &mut self,
        address: ControlAddress,
        layer: usize,
        binding: &BindingEditor,
    ) -> Result<(), WorkspaceError> {
        if !matches!(address, ControlAddress::Dial { .. }) {
            return Err(WorkspaceError::Invalid("Expected a dial address"));
        }
        self.assign_with_label(address, binding, Some(layer), "Edit dial layer")
    }

    pub fn assign_infobar(
        &mut self,
        binding: &BindingEditor,
        pinned: bool,
    ) -> Result<(), WorkspaceError> {
        if self.current_profile()["plugin_source"]["readonly"].as_bool() == Some(true) {
            return Err(WorkspaceError::Invalid("This plugin profile is read-only"));
        }
        if !matches!(
            binding.kind.as_str(),
            "empty" | "clock" | "page_indicator" | "plugin"
        ) || !binding.steps().is_empty()
        {
            return Err(WorkspaceError::Invalid(
                "The Infobar requires a display action",
            ));
        }
        if binding.kind == "clock"
            && (crate::clock::zones(&binding.value).map_or(true, |zones| zones.len() != 1)
                || crate::clock::format(&binding.settings()) == "analog")
        {
            return Err(WorkspaceError::Invalid(
                "Choose one time zone and a digital Infobar clock",
            ));
        }
        let next = if binding.kind == "empty" {
            Value::Null
        } else {
            binding.to_data()
        };
        let clear_override =
            pinned && !next.is_null() && self.current_page()["infobar"].is_object();
        let existing = if pinned {
            &self.current_profile()["pinned"]["infobar"]
        } else {
            &self.current_page()["infobar"]
        };
        if existing == &next && !clear_override {
            return Ok(());
        }
        self.record("Edit Infobar");
        let profile = &mut self.data["profiles"][self.profile];
        if pinned {
            if !profile["pinned"].is_object() {
                profile["pinned"] = json!({});
            }
            profile["pinned"]["infobar"] = next;
            if clear_override {
                profile["pages"][self.page]["infobar"] = Value::Null;
            }
        } else {
            profile["pages"][self.page]["infobar"] = next;
        }
        Ok(())
    }
    fn assign_with_label(
        &mut self,
        address: ControlAddress,
        binding: &BindingEditor,
        layer: Option<usize>,
        label: &str,
    ) -> Result<(), WorkspaceError> {
        if self.current_profile()["plugin_source"]["readonly"].as_bool() == Some(true) {
            return Err(WorkspaceError::Invalid("This plugin profile is read-only"));
        }
        if address == ControlAddress::Infobar {
            return self.assign_infobar(binding, false);
        }
        if binding.kind == "clock" && crate::clock::zones(&binding.value).is_err() {
            return Err(WorkspaceError::Invalid("Choose valid clock time zones"));
        }
        let (group, key) = address.location();
        let next = binding.to_data();
        let previous = layer.map_or_else(
            || self.binding(address),
            |layer| self.dial_layer_binding(address, layer),
        );
        if previous.to_data() == next {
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
                let info = DialStackInfo::from_data(stack).ok_or(WorkspaceError::Invalid(
                    "Dial stack has an invalid selected layer",
                ))?;
                if layer.is_some_and(|layer| layer >= info.count) {
                    return Err(WorkspaceError::Invalid("Invalid dial layer"));
                }
                if stack["wheel"].as_bool() == Some(true) && !key.ends_with(":press") {
                    return Err(WorkspaceError::Invalid("Wheel-stack turns select a layer"));
                }
            } else if layer.is_some() {
                return Err(WorkspaceError::Invalid("Dial stack is unavailable"));
            }
        }
        self.record(label);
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
            let selected = layer.unwrap_or(stack["selected"].as_u64().unwrap_or(0) as usize);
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
    pub fn plugin_globals(&self, plugin: &str) -> Value {
        self.data["plugin_settings"]
            .get(plugin)
            .filter(|value| value.is_object())
            .cloned()
            .unwrap_or_else(|| json!({}))
    }
    pub fn set_plugin_globals(&mut self, plugin: &str, settings: Value) -> bool {
        if !settings.is_object() || self.plugin_globals(plugin) == settings {
            return false;
        }
        if !self.data["plugin_settings"].is_object() {
            self.data["plugin_settings"] = json!({});
        }
        self.data["plugin_settings"][plugin] = settings;
        true
    }
    /// SDK settings are plugin-owned runtime data. Update the original slot, including
    /// a pinned or stacked binding, without creating an editor undo entry.
    pub fn set_plugin_settings(
        &mut self,
        address: ControlAddress,
        action: &str,
        settings: Value,
    ) -> bool {
        self.set_plugin_field(address, action, "settings", settings)
    }
    pub fn set_plugin_resources(
        &mut self,
        address: ControlAddress,
        action: &str,
        resources: Value,
    ) -> bool {
        self.set_plugin_field(address, action, "resources", resources)
    }
    fn set_plugin_field(
        &mut self,
        address: ControlAddress,
        action: &str,
        field: &str,
        value: Value,
    ) -> bool {
        let location = self.binding_location(address);
        self.set_plugin_field_at(&location, action, field, value)
    }

    pub fn set_plugin_field_at(
        &mut self,
        location: &BindingLocation,
        action: &str,
        field: &str,
        value: Value,
    ) -> bool {
        if !matches!(field, "settings" | "resources") || !value.is_object() {
            return false;
        }
        let Some(binding) = self.binding_at_mut(location) else {
            return false;
        };
        if binding["kind"] != "plugin" || binding["value"] != action || binding[field] == value {
            return false;
        }
        binding[field] = value;
        true
    }

    /// Store the successful result of a runtime switch or random selection in the originating binding.
    pub fn update_macro_state(
        &mut self,
        context: &(String, String),
        address: ControlAddress,
        steps: &[usize],
        expected: &BindingEditor,
        key: &str,
        value: Value,
    ) -> bool {
        let Some(profile) = self.profiles().iter().find(|p| p["id"] == context.0) else {
            return false;
        };
        let Some(page) = profile["pages"]
            .as_array()
            .and_then(|pages| pages.iter().find(|p| p["id"] == context.1))
        else {
            return false;
        };
        let mut location = Self::location_in(profile, page, address);
        location.path = steps.to_vec();
        self.update_macro_state_at(&location, expected, key, value)
    }
    pub fn update_macro_state_at(
        &mut self,
        location: &BindingLocation,
        expected: &BindingEditor,
        key: &str,
        value: Value,
    ) -> bool {
        let Some(binding) = self.binding_at_mut(location) else {
            return false;
        };
        if !BindingEditor::from_data(binding.clone()).same_action_tree(expected) {
            return false;
        }
        if !binding["settings"].is_object() {
            binding["settings"] = json!({});
        }
        binding["settings"][key] = value;
        true
    }
    pub fn cycle_clock(
        &mut self,
        location: &BindingLocation,
        expected: &BindingEditor,
        delta: i32,
    ) -> Result<(BindingEditor, bool), String> {
        let mut current = self
            .binding_at(location)
            .filter(|binding| binding.kind == "clock" && binding.same_action_tree(expected))
            .ok_or("Apply the clock binding before switching its time zone")?;
        let zones = crate::clock::zones(&current.value)?;
        let previous = crate::clock::selected(&current.settings(), &zones);
        let target = (previous as i64 + i64::from(delta)).rem_euclid(zones.len() as i64) as usize;
        if target == previous {
            return Ok((current, false));
        }
        let slot = self
            .binding_at_mut(location)
            .ok_or("Clock is no longer available")?;
        if !slot["settings"].is_object() {
            slot["settings"] = json!({});
        }
        slot["settings"]["clock_selected"] = json!(target);
        current.set_setting("clock_selected", json!(target));
        Ok((current, true))
    }
    pub fn page_mixer_settings(&self) -> Value {
        self.current_page()
            .get("mixer_settings")
            .filter(|value| value.is_object())
            .cloned()
            .unwrap_or_else(|| json!({}))
    }

    pub fn assign_mixer_channel(
        &mut self,
        address: ControlAddress,
        binding: &BindingEditor,
        settings: Value,
    ) -> Result<(), WorkspaceError> {
        if binding.kind != "audio_mixer_channel" || !settings.is_object() {
            return Err(WorkspaceError::Invalid("Invalid mixer channel settings"));
        }
        let changed = self.binding(address).to_data() != binding.to_data();
        let settings_changed = self.page_mixer_settings() != settings;
        self.assign(address, binding)?;
        if settings_changed {
            if !changed {
                self.record("Edit page mixer settings");
            }
            self.data["profiles"][self.profile]["pages"][self.page]["mixer_settings"] = settings;
        }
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
