//! Build a modern Stream Deck profile archive from a native workspace.
use crate::{
    Workspace, WorkspaceError,
    backup::{AssetKind, destination, local_asset, path_parent},
};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    io::Write,
    path::Path,
};
use uuid::Uuid;
use zip::{ZipWriter, write::SimpleFileOptions};

type Result<T> = std::result::Result<T, WorkspaceError>;
const LIMIT: usize = 128 * 1024 * 1024;
const SYSTEM: &str = "com.elgato.streamdeck.system.";
const MULTIMEDIA: &str = "com.elgato.streamdeck.system.multimedia";
const BRIGHTNESS: &str = "com.elgato.streamdeck.system.keybrightness";
const VOLUME: &str = "com.elgato.volume-controller";
const OUTPUT: &str = "com.elgato.volume-controller.output-device-control";
const INPUT: &str = "com.elgato.volume-controller.input-device-control";
const OPEN_CHILD: &str = "com.elgato.streamdeck.profile.openchild";
const GOTO: &str = "com.elgato.streamdeck.page.goto";
const ADAPTOR: &str = "com.elgato.streamdeck.keys.adaptor";
const STACK: &str = "com.elgato.streamdeck.dial.stack";
const WHEEL: &str = "com.elgato.streamdeck.keys.stack";
fn invalid(message: &'static str) -> WorkspaceError {
    WorkspaceError::Invalid(message)
}
fn text(value: &Value) -> &str {
    value.as_str().unwrap_or_default()
}
fn uid() -> String {
    Uuid::new_v4().to_string().to_uppercase()
}
fn occupied(binding: &Value) -> bool {
    binding.is_object() && binding["kind"].as_str().is_some_and(|kind| kind != "empty")
}
fn positive_step(binding: &Value) -> Option<i64> {
    text(&binding["value"])
        .parse::<i64>()
        .ok()
        .filter(|n| (1..=100).contains(n))
}
fn windows_path(path: &str) -> bool {
    let bytes = path.as_bytes();
    (bytes.len() > 3
        && bytes[0].is_ascii_alphabetic()
        && bytes[1] == b':'
        && matches!(bytes[2], b'\\' | b'/'))
        || path.starts_with("\\\\")
}
fn map_model(name: &str) -> Option<&'static str> {
    Some(match name {
        "Stream Deck +" => "20GBD9901",
        "Stream Deck + XL" => "20GBX9901",
        "Stream Deck (2017)" => "20GAA9901",
        "Stream Deck (2019)" => "20GAA9902",
        "Stream Deck MK.2" => "20GBA9901",
        "Stream Deck Mini" => "20GAI9901",
        "Stream Deck XL" => "20GAT9902",
        "Stream Deck Neo" => "20GBJ9901",
        "Stream Deck Studio" => "20GBO9901",
        "Stream Deck Pedal" => "20GBF9901",
        "Galleon 100 SD" => "GRETSCH",
        "Galleon PRO 80 SD" => "MARSHALL",
        "Vanguard 96" => "CORSAIR_NORD_KBD",
        "Vanguard 96 Wireless" => "CORSAIR_NUMARK_KBD",
        "Vanguard Pro 96" => "CORSAIR_NOVATION_KBD",
        "Vanguard Pro 96 Gumayusi" => "CORSAIR_NOVATION_GUMA_KBD",
        "Vanguard Air 99" => "CORSAIR_ROLAND_KBD",
        "Nightsword v2 Wireless SD" => "CORSAIR_ANCIENT_MICE",
        _ => return None,
    })
}
#[derive(Debug, Clone)]
pub struct PluginExportInfo {
    pub owner: Value,
    pub name: String,
    pub keypad: bool,
    pub encoder: bool,
    pub neo: bool,
}
/// A prepared archive and its exact per-control compatibility report.
pub struct ElgatoExport {
    files: BTreeMap<String, Vec<u8>>,
    pub omissions: Vec<String>,
    pub model: String,
    pub required_plugins: BTreeSet<String>,
    action: bool,
}
impl ElgatoExport {
    /// A caller must explicitly allow a partial compatible export when omissions exist.
    pub fn save(&self, workspace: &Workspace, path: &Path, allow_omissions: bool) -> Result<()> {
        if !self.omissions.is_empty() && (!allow_omissions || self.action) {
            return Err(invalid("Review incompatible controls before exporting"));
        }
        destination(path, workspace)?;
        let extension = if self.action {
            "streamDeckAction"
        } else {
            "streamDeckProfile"
        };
        if !path
            .extension()
            .and_then(|ext| ext.to_str())
            .is_some_and(|ext| ext.eq_ignore_ascii_case(extension))
        {
            return Err(invalid(if self.action {
                "Choose a .streamDeckAction export filename"
            } else {
                "Choose a .streamDeckProfile export filename"
            }));
        }
        let mut temporary = tempfile::NamedTempFile::new_in(path_parent(path))?;
        {
            let mut zip = ZipWriter::new(temporary.as_file_mut());
            let options =
                SimpleFileOptions::default().compression_method(zip::CompressionMethod::Deflated);
            for (name, data) in &self.files {
                zip.start_file(name, options)
                    .map_err(|_| invalid("Cannot write Elgato archive entry"))?;
                zip.write_all(data)?;
            }
            zip.finish()
                .map_err(|_| invalid("Cannot finish Elgato archive"))?;
        }
        temporary.as_file().sync_all()?;
        temporary.persist(path).map_err(|error| error.error)?;
        Ok(())
    }
}
struct Exporter<'a> {
    workspace: &'a Workspace,
    plugins: &'a BTreeMap<String, PluginExportInfo>,
    profile_id: String,
    source_profile_id: String,
    root: String,
    page_path: String,
    page_ids: BTreeMap<String, String>,
    root_indices: BTreeMap<String, usize>,
    parents: BTreeMap<String, String>,
    resources: Value,
    resource_ids: BTreeMap<String, String>,
    required: BTreeSet<String>,
    files: BTreeMap<String, Vec<u8>>,
    added: Vec<String>,
    blocked_pins: BTreeSet<(String, String)>,
    total: usize,
    omissions: Vec<String>,
}
impl Exporter<'_> {
    fn add(&mut self, path: String, bytes: Vec<u8>) -> Result<()> {
        if let Some(previous) = self.files.get(&path) {
            if previous == &bytes {
                return Ok(());
            }
            return Err(invalid("Conflicting archive entries"));
        }
        self.total = self
            .total
            .checked_add(bytes.len())
            .filter(|size| *size <= LIMIT)
            .ok_or_else(|| invalid("Elgato archive exceeds 128 MB"))?;
        if self.files.len() >= 4096 {
            return Err(invalid("Elgato archive contains too many files"));
        }
        self.added.push(path.clone());
        self.files.insert(path, bytes);
        Ok(())
    }
    fn control(&mut self, build: impl FnOnce(&mut Self) -> Result<Value>) -> Result<Value> {
        let count = self.added.len();
        let total = self.total;
        let resources = self.resources.clone();
        let resource_ids = self.resource_ids.clone();
        let required = self.required.clone();
        let result = build(self);
        if result.is_err() {
            for path in self.added.drain(count..) {
                self.files.remove(&path);
            }
            self.total = total;
            self.resources = resources;
            self.resource_ids = resource_ids;
            self.required = required;
        }
        result
    }
    fn json(&mut self, path: String, data: &Value) -> Result<()> {
        let bytes = serde_json::to_vec(data)?;
        if bytes.len() > 4 * 1024 * 1024 {
            return Err(invalid("Elgato manifest exceeds 4 MB"));
        }
        self.add(path, bytes)
    }
    fn image(&mut self, name: &str) -> Result<String> {
        if name.is_empty() {
            return Ok(String::new());
        }
        let relative = format!("Images/{name}");
        let archive_path = format!("{}/{}", self.page_path, relative);
        if !self.files.contains_key(&archive_path) {
            let bytes = local_asset(
                path_parent(self.workspace.path()),
                &format!("images/{name}"),
                AssetKind::Image,
            )?;
            self.add(archive_path, bytes)?;
        }
        Ok(relative)
    }
    fn state(&mut self, face: &Value) -> Result<Value> {
        let style = &face["title_style"];
        let mut result = json!({"Title":text(&face["title"]),"Image":self.image(text(&face["image"]))?,"ShowTitle":face["show_title"].as_bool()!=Some(false)});
        for (from, to) in [
            ("position", "TitleAlignment"),
            ("color", "TitleColor"),
            ("size", "FontSize"),
            ("family", "FontFamily"),
            ("font_style", "FontStyle"),
            ("underline", "FontUnderline"),
            ("outline", "OutlineThickness"),
        ] {
            if !style[from].is_null() {
                result[to] = style[from].clone();
            }
        }
        Ok(result)
    }
    fn attachments(&mut self, binding: &Value) -> Result<Value> {
        let mut result = json!({});
        if let Some(resources) = binding["resources"].as_object() {
            if resources.len() > 32 {
                return Err(invalid("Too many attached plugin resources"));
            }
            let mut total = 0usize;
            for (key, value) in resources {
                let reference = value
                    .as_str()
                    .ok_or_else(|| invalid("Invalid attached resource"))?;
                let bytes = local_asset(
                    path_parent(self.workspace.path()),
                    &format!("plugin-resources/{reference}"),
                    AssetKind::Resource,
                )?;
                total += bytes.len();
                if total > 64 * 1024 * 1024 {
                    return Err(invalid("Attached resources exceed 64 MB"));
                }
                let identity = if let Some(id) = self.resource_ids.get(reference) {
                    id.clone()
                } else {
                    let id = uid();
                    let filename = reference
                        .rsplit('/')
                        .next()
                        .ok_or_else(|| invalid("Invalid resource name"))?;
                    let path = format!("{id}/{filename}");
                    self.add(format!("Resources/{path}"), bytes)?;
                    self.resources[&id] = json!({"file":path});
                    self.resource_ids.insert(reference.to_owned(), id.clone());
                    id
                };
                result[key] = json!(identity);
            }
        }
        Ok(result)
    }
    fn record(
        &mut self,
        uuid: &str,
        binding: &Value,
        settings: Value,
        owner: Option<Value>,
        name: &str,
    ) -> Result<Value> {
        let default_owner = match uuid {
            ADAPTOR | WHEEL | "com.elgato.streamdeck.keys.logic" => "com.elgato.streamdeck.keys",
            STACK => "com.elgato.streamdeck.dial",
            GOTO | "com.elgato.streamdeck.page.next" | "com.elgato.streamdeck.page.previous" => {
                "com.elgato.streamdeck.page"
            }
            OUTPUT | INPUT => VOLUME,
            "com.elgato.streamdeck.multiactions.routine"
            | "com.elgato.streamdeck.multiactions.routine2"
            | "com.elgato.streamdeck.multiactions.random"
            | "com.elgato.streamdeck.multiactions.delay" => "com.elgato.streamdeck.multiactions",
            _ => uuid,
        };
        let owner =
            owner.unwrap_or_else(|| json!({"UUID":default_owner,"Name":name,"Version":"1.0"}));
        if text(&owner["UUID"]).is_empty() {
            return Err(invalid("Plugin owner identity is missing"));
        }
        self.required.insert(text(&owner["UUID"]).to_owned());
        let mut states = vec![self.state(binding)?];
        let mut index = 0;
        if binding["plugin_alternate"].is_object() {
            states.push(self.state(&binding["plugin_alternate"])?);
            if binding["plugin_initial_state"].as_u64() == Some(1) {
                states.swap(0, 1);
                index = 1;
            }
        }
        let attachments = self.attachments(binding)?;
        let mut result = json!({"ActionID":uid(),"UUID":uuid,"Name":name,"Plugin":owner,"Settings":settings,"States":states,"State":index,"LinkedTitle":true,"Resources":if attachments.as_object().is_some_and(|map|map.is_empty()){Value::Null}else{attachments}});
        if let Some(ms) = binding["folder_exit_ms"].as_u64() {
            if ms % 1000 != 0 {
                return Err(invalid("Windows folder exit requires whole seconds"));
            }
            result["AutoExit"] = json!({"Enabled":ms!=0,"Delay":ms/1000});
        }
        Ok(result)
    }
    fn volume(&mut self, binding: &Value, step: Option<i64>) -> Result<Value> {
        let settings = &binding["settings"];
        let kind = text(&binding["kind"]);
        let uuid = if kind == "volume" {
            OUTPUT
        } else if text(&settings["audio_kind"]) == "input" {
            INPUT
        } else {
            OUTPUT
        };
        let imported = text(&settings["elgato_volume_action"]);
        let device = if imported == uuid && !text(&settings["deviceId"]).is_empty() {
            text(&settings["deviceId"])
        } else if text(&settings["audio_target"]).is_empty()
            && settings["audio_reassign"].as_bool() != Some(true)
        {
            "default"
        } else {
            return Err(invalid("Choose a portable audio device"));
        };
        let mut source = json!({"deviceId":device,"friendlyName":text(&settings["friendlyName"]),"style":"vertical","volume":"50","volumeStep":"5"});
        if let Some(step) = step {
            source["volumeStep"] = json!(step.to_string());
        } else {
            let action = if kind == "volume" {
                "adjust"
            } else {
                text(&settings["audio_operation"])
            };
            match action {
                "adjust" => {
                    let amount = text(&binding["value"])
                        .parse::<i64>()
                        .ok()
                        .filter(|n| (-100..=100).contains(n) && *n != 0)
                        .ok_or_else(|| invalid("Invalid volume step"))?;
                    source["action"] = json!("adjust");
                    source["volumeStep"] = json!(amount.to_string());
                }
                "set" => {
                    let amount = text(&binding["value"])
                        .parse::<u8>()
                        .ok()
                        .filter(|n| *n <= 100)
                        .ok_or_else(|| invalid("Invalid volume preset"))?;
                    source["action"] = json!("set");
                    source["volume"] = json!(amount.to_string());
                }
                "toggle" => source["action"] = json!("mute"),
                _ => return Err(invalid("Audio operation needs Windows reassignment")),
            }
        }
        self.record(
            uuid,
            binding,
            source,
            Some(json!({"UUID":VOLUME,"Name":"Volume Controller","Version":"2.0.0.25"})),
            if uuid == INPUT {
                "Input Device Control"
            } else {
                "Output Device Control"
            },
        )
    }
    fn hotkeys(&mut self, binding: &Value, values: &[&str], switch: bool) -> Result<Value> {
        let mut slots = Vec::new();
        for value in values {
            slots.push(
                crate::keyboard::windows_hotkey(value)
                    .ok_or_else(|| invalid("Shortcut uses keys that Windows cannot represent"))?,
            );
        }
        while slots.len() < 4 {
            slots.push(crate::keyboard::windows_hotkey("").expect("unassigned key"));
        }
        let mut record=self.record(if switch{"com.elgato.streamdeck.system.hotkeyswitch"}else{"com.elgato.streamdeck.system.hotkey"},binding,json!({"Hotkeys":slots,"Coalesce":binding["settings"]["Coalesce"].as_bool().unwrap_or(false)}),None,if switch{"Hotkey Switch"}else{"Hotkey"})?;
        if switch {
            let faces = binding["steps"]
                .as_array()
                .filter(|items| items.len() == 2)
                .ok_or_else(|| invalid("Shortcut switch requires two faces"))?;
            record["States"] = json!([self.state(&faces[0])?, self.state(&faces[1])?]);
            record["State"] = json!(
                binding["settings"]["shortcut_next"]
                    .as_u64()
                    .unwrap_or(0)
                    .min(1)
            );
        }
        Ok(record)
    }
    fn action(&mut self, binding: &Value, current: &str, controller: &str) -> Result<Value> {
        if !occupied(binding) {
            return Ok(Value::Null);
        }
        let kind = text(&binding["kind"]);
        let value = text(&binding["value"]);
        let source = &binding["elgato_source"];
        if kind == "hotkey" {
            return self.hotkeys(binding, &[value], false);
        }
        if kind == "hotkey_switch" {
            let faces = binding["steps"]
                .as_array()
                .filter(|items| items.len() == 2)
                .ok_or_else(|| invalid("Shortcut switch requires two actions"))?;
            return self.hotkeys(
                binding,
                &[text(&faces[0]["value"]), text(&faces[1]["value"])],
                true,
            );
        }
        let settings = &binding["settings"];
        if matches!(
            kind,
            "sequence" | "sequence_switch" | "random_action" | "key_gestures"
        ) {
            return self.container(binding, current, controller);
        }
        if kind == "plugin" {
            let info = self.plugins.get(value);
            if info.is_some_and(|info| match controller {
                "Encoder" => !info.encoder,
                "Neo" => !info.neo,
                _ => !info.keypad,
            }) {
                return Err(invalid("Plugin does not support this controller"));
            }
            let owner = info
                .map(|info| info.owner.clone())
                .or_else(|| {
                    binding["plugin_source"]
                        .is_object()
                        .then(|| binding["plugin_source"].clone())
                })
                .or_else(|| {
                    source["Plugin"]
                        .is_object()
                        .then(|| source["Plugin"].clone())
                })
                .ok_or_else(|| {
                    invalid("Install the plugin or retain its original package identity")
                })?;
            return self.record(
                value,
                binding,
                if settings.is_object() {
                    settings.clone()
                } else {
                    json!({})
                },
                Some(owner),
                info.map(|info| info.name.as_str()).unwrap_or(value),
            );
        }
        if kind == "clock" {
            let (uuid, config) = crate::clock::export_elgato(value, settings)
                .map_err(|_| invalid("Clock requires portable local or named time zones"))?;
            return self.record(
                uuid,
                binding,
                config,
                Some(json!({"UUID":"com.elgato.clocks","Name":"Clocks","Version":"1.2.0.44"})),
                if uuid == crate::clock::WORLD_CLOCK {
                    "World Clock"
                } else {
                    "Clock"
                },
            );
        }
        let media = match kind {
            "prev_track" => Some(0),
            "play" => Some(1),
            "next_track" => Some(2),
            "media_stop" => Some(3),
            "mute" => Some(4),
            "volume" if value == "5" => Some(5),
            "volume" if value == "-5" => Some(6),
            _ => None,
        };
        if let Some(operation) = media {
            if !text(&settings["media_player"]).is_empty() {
                return Err(invalid("Choose Automatic media player for Windows export"));
            }
            return self.record(
                MULTIMEDIA,
                binding,
                json!({"actionIdx":operation}),
                None,
                "Multimedia",
            );
        }
        if kind == "volume" || kind == "audio_device" {
            return self.volume(binding, None);
        }
        if kind == "brightness" || kind == "set_brightness" {
            let operation = match (kind, value) {
                ("brightness", "10") => 0,
                ("brightness", "-10") => 1,
                ("set_brightness", "100") => 2,
                ("set_brightness", "75") => 3,
                ("set_brightness", "50") => 4,
                ("set_brightness", "25") => 5,
                ("set_brightness", "0") => 6,
                _ => {
                    return Err(invalid(
                        "Windows brightness keys require ten-percent steps or fixed presets",
                    ));
                }
            };
            return self.record(
                BRIGHTNESS,
                binding,
                json!({"actionIdx":operation}),
                None,
                "Brightness",
            );
        }
        let (uuid, record_settings, name) = match kind {
            "url"
                if (value.starts_with("http://") || value.starts_with("https://"))
                    && text(&settings["browser_id"]).is_empty() =>
            {
                (
                    format!("{SYSTEM}website"),
                    json!({"path":value,"openInBrowser":true}),
                    "Website",
                )
            }
            "file" | "app"
                if source["UUID"] == format!("{SYSTEM}open")
                    && !value.is_empty()
                    && value == text(&settings["path"]) =>
            {
                (format!("{SYSTEM}open"), settings.clone(), "Open")
            }
            "file" | "app" if windows_path(value) || windows_path(text(&settings["path"])) => (
                format!("{SYSTEM}open"),
                json!({"path":if windows_path(value){value}else{text(&settings["path"])}}),
                "Open",
            ),
            "app" if source["UUID"] == format!("{SYSTEM}openapp") && value.is_empty() => (
                format!("{SYSTEM}openapp"),
                settings.clone(),
                "Open Application",
            ),
            "paste_text" | "type_text" => (
                format!("{SYSTEM}text"),
                json!({"pastedText":value,"isTypingMode":kind=="type_text","isSendingEnter":settings["send_enter"].as_bool()==Some(true)}),
                "Text",
            ),
            "delay" if value.parse::<u64>().is_ok() => (
                "com.elgato.streamdeck.multiactions.delay".into(),
                json!({"delay":value.parse::<u64>().expect("validated delay")}),
                "Delay",
            ),
            "back" => (
                "com.elgato.streamdeck.profile.backtoparent".into(),
                json!({}),
                "Back",
            ),
            "next" => (
                "com.elgato.streamdeck.page.next".into(),
                json!({}),
                "Next Page",
            ),
            "previous" => (
                "com.elgato.streamdeck.page.previous".into(),
                json!({}),
                "Previous Page",
            ),
            "page"
                if self
                    .parents
                    .get(value)
                    .is_some_and(|parent| parent == current) =>
            {
                (
                    OPEN_CHILD.into(),
                    json!({"ProfileUUID":self.page_ids[value]}),
                    "Folder",
                )
            }
            "page" if self.root_indices.contains_key(value) => (
                GOTO.into(),
                json!({"PageIndex":self.root_indices[value]}),
                "Go To Page",
            ),
            "page_home" => (GOTO.into(), json!({"PageIndex":1}), "Go To Page"),
            "switch_profile" if value == self.source_profile_id => {
                let page = text(&settings["target_page"]);
                let index = if page.is_empty() {
                    0
                } else {
                    *self
                        .root_indices
                        .get(page)
                        .ok_or_else(|| invalid("Profile switch destination must be a root page"))?
                };
                (
                    "com.elgato.streamdeck.profile.rotate".into(),
                    json!({"ProfileUUID":self.profile_id,"PageIndex":index,"DeviceUUID":""}),
                    "Switch Profile",
                )
            }
            "unavailable"
                if source["UUID"].as_str() == Some(value)
                    && !value.is_empty()
                    && source["Actions"]
                        .as_array()
                        .is_none_or(|actions| actions.is_empty())
                    && source["Resources"]
                        .as_object()
                        .is_none_or(|resources| resources.is_empty()) =>
            {
                return self.record(
                    value,
                    binding,
                    settings.clone(),
                    source["Plugin"]
                        .is_object()
                        .then(|| source["Plugin"].clone()),
                    text(&source["Name"]),
                );
            }
            _ => return Err(invalid("Control needs Windows reassignment")),
        };
        self.record(&uuid, binding, record_settings, None, name)
    }
    fn container(&mut self, binding: &Value, current: &str, controller: &str) -> Result<Value> {
        let kind = text(&binding["kind"]);
        if controller != "Keypad" {
            return Err(invalid("Sequence or gesture needs a keypad action"));
        }
        let steps = binding["steps"]
            .as_array()
            .filter(|items| !items.is_empty() && items.len() <= 32)
            .ok_or_else(|| invalid("Assign container actions before exporting"))?;
        let switch = kind == "sequence_switch";
        if switch && steps.len() != 2 {
            return Err(invalid("Sequence switch needs two branches"));
        }
        if kind == "key_gestures" && steps.len() > 3 {
            return Err(invalid("Key Logic supports three gestures"));
        }
        if kind == "random_action" && binding["settings"]["avoid_repeat"].as_bool() == Some(true) {
            return Err(invalid(
                "Windows Random Action does not support avoiding repeats",
            ));
        }
        let (uuid, name) = match kind {
            "sequence" => ("com.elgato.streamdeck.multiactions.routine", "Multi Action"),
            "sequence_switch" => (
                "com.elgato.streamdeck.multiactions.routine2",
                "Multi Action Switch",
            ),
            "random_action" => ("com.elgato.streamdeck.multiactions.random", "Random Action"),
            _ => ("com.elgato.streamdeck.keys.logic", "Key Logic"),
        };
        let mut record = self.record(uuid, binding, json!({}), None, name)?;
        let mut groups = Vec::new();
        if kind == "key_gestures" {
            for i in 0..3 {
                let action =
                    self.action(steps.get(i).unwrap_or(&Value::Null), current, "Keypad")?;
                if action["UUID"] == "com.elgato.streamdeck.multiactions.delay" {
                    return Err(invalid("Key Logic cannot contain a delay"));
                }
                groups.push(action);
            }
        } else {
            let branches: Vec<_> = if switch {
                steps.iter().collect()
            } else {
                vec![binding]
            };
            let mut faces = Vec::new();
            for branch in branches {
                let children = branch["steps"]
                    .as_array()
                    .filter(|items| items.len() <= 32)
                    .ok_or_else(|| invalid("Invalid sequence steps"))?;
                let mut actions = Vec::new();
                for child in children {
                    let mut action = self.action(child, current, "Keypad")?;
                    if action.is_null() {
                        return Err(invalid("Assign each sequence step before exporting"));
                    }
                    if child["kind"] == "plugin"
                        && let Some(state) = child["multi_state"].as_u64()
                    {
                        action["State"] = json!(state.min(1));
                    }
                    actions.push(action);
                }
                groups.push(json!({"Actions":actions}));
                if switch {
                    faces.push(self.state(branch)?);
                }
            }
            if switch {
                record["States"] = json!(faces);
                record["State"] = json!(
                    binding["settings"]["sequence_next"]
                        .as_u64()
                        .unwrap_or(0)
                        .min(1)
                );
            }
        }
        record["Actions"] = json!(groups);
        Ok(record)
    }
    fn dial_layer(&mut self, layer: &Value, current: &str) -> Result<Value> {
        let mut layer = layer.clone();
        for (mode, other) in [("cw", "ccw"), ("ccw", "cw")] {
            if !occupied(&layer[mode])
                && occupied(&layer[other])
                && crate::BindingEditor::from_data(layer[other].clone()).reversible_turn()
            {
                layer[mode] = layer[other].clone();
            }
        }
        let press = &layer["press"];
        let cw = &layer["cw"];
        let ccw = &layer["ccw"];
        let turns = occupied(cw) || occupied(ccw);
        if !turns && !occupied(press) {
            return Ok(Value::Null);
        }
        if press["kind"] == "clock" {
            if turns {
                return Err(invalid(
                    "A clock encoder cannot export separate turn actions",
                ));
            }
            return self.action(press, current, "Encoder");
        }
        if press["kind"] == "plugin" && press["dial_keypad"].as_bool() != Some(true) {
            if turns {
                return Err(invalid(
                    "Encoder plugins cannot share separate turn actions",
                ));
            }
            return self.action(press, current, "Encoder");
        }
        let same_face = |a: &Value, b: &Value| {
            ["title", "image", "show_title", "title_style"]
                .iter()
                .all(|key| a[*key] == b[*key])
        };
        let assigned: Vec<_> = [press, cw, ccw]
            .into_iter()
            .filter(|binding| occupied(binding))
            .collect();
        if assigned.iter().all(|binding| {
            binding["kind"] == "hotkey"
                && same_face(binding, assigned[0])
                && binding["settings"]["Coalesce"] == assigned[0]["settings"]["Coalesce"]
        }) {
            return self.hotkeys(
                assigned[0],
                &[
                    text(&ccw["value"]),
                    text(&cw["value"]),
                    text(&press["value"]),
                ],
                false,
            );
        }
        if !occupied(press)
            && cw["kind"] == "scroll"
            && ccw["kind"] == "scroll"
            && cw["value"] == "up"
            && ccw["value"] == "down"
            && cw["settings"]["wheel_held_direction"] == "right"
            && ccw["settings"]["wheel_held_direction"] == "left"
            && cw["settings"]["wheel_steps"].as_u64().unwrap_or(1) == 1
            && ccw["settings"]["wheel_steps"].as_u64().unwrap_or(1) == 1
            && same_face(cw, ccw)
        {
            return self.record(
                "com.elgato.streamdeck.system.mouse-wheel",
                cw,
                json!({}),
                None,
                "Mouse Wheel",
            );
        }
        if press["kind"] == "mute"
            && cw["kind"] == "volume"
            && ccw["kind"] == "volume"
            && positive_step(cw) == positive_step(ccw)
            && same_face(press, cw)
            && same_face(press, ccw)
            && let Some(step) = positive_step(cw)
        {
            if step == 5 {
                return self.record(
                    MULTIMEDIA,
                    press,
                    json!({"actionIdx":18}),
                    None,
                    "Multimedia",
                );
            }
            let mut binding = cw.clone();
            binding["kind"] = json!("volume");
            return self.volume(&binding, Some(step));
        }
        if !occupied(press)
            && cw["kind"] == "brightness"
            && ccw["kind"] == "brightness"
            && cw["value"] == "5"
            && ccw["value"] == "5"
            && same_face(cw, ccw)
        {
            return self.record(BRIGHTNESS, cw, json!({"actionIdx":0}), None, "Brightness");
        }
        if press["kind"] == "audio_device"
            && cw["kind"] == "audio_device"
            && ccw["kind"] == "audio_device"
            && press["settings"]["audio_operation"] == "toggle"
            && cw["settings"]["audio_operation"] == "adjust"
            && ccw["settings"]["audio_operation"] == "adjust"
            && positive_step(cw) == positive_step(ccw)
            && same_face(press, cw)
            && same_face(press, ccw)
            && [
                "audio_kind",
                "audio_target",
                "deviceId",
                "elgato_volume_action",
                "audio_reassign",
            ]
            .iter()
            .all(|key| {
                press["settings"][*key] == cw["settings"][*key]
                    && press["settings"][*key] == ccw["settings"][*key]
            })
            && let Some(step) = positive_step(cw)
        {
            return self.volume(press, Some(step));
        }
        let mut children = Vec::new();
        for mode in ["ccw", "press", "cw"] {
            let mut binding = layer[mode].clone();
            if mode == "ccw"
                && occupied(&binding)
                && matches!(
                    text(&binding["kind"]),
                    "volume" | "brightness" | "audio_device"
                )
                && let Ok(value) = text(&binding["value"]).parse::<i64>()
            {
                binding["value"] = json!(
                    value
                        .checked_neg()
                        .ok_or_else(|| invalid("Invalid dial step"))?
                        .to_string()
                );
            }
            children.push(self.action(&binding, current, "Keypad")?);
        }
        let mut record = self.record(ADAPTOR, &json!({}), json!({}), None, "Action Trigger")?;
        record["Actions"] = json!(children);
        Ok(record)
    }
    fn dial(&mut self, page: &Value, index: &str, current: &str) -> Result<Value> {
        let stack = &page["dial_stacks"][index];
        if let Some(layers) = stack["layers"].as_array() {
            if layers.is_empty() || layers.len() > 64 {
                return Err(invalid("Invalid dial stack layer count"));
            }
            let wheel = stack["wheel"].as_bool() == Some(true);
            let mut children = Vec::new();
            for layer in layers {
                children.push(if wheel {
                    self.action(&layer["press"], current, "Keypad")?
                } else {
                    self.dial_layer(layer, current)?
                });
            }
            let selected = stack["selected"]
                .as_u64()
                .filter(|index| *index < layers.len() as u64)
                .unwrap_or(0);
            let mut record=self.record(if wheel{WHEEL}else{STACK},&json!({}),json!({"CurrentIdx":selected,"ShowStackIcon":stack["show_indicator"].as_bool()!=Some(false),"InvertRotation":stack["inverted"].as_bool()==Some(true)}),None,if wheel{"Action Wheel"}else{"Dial Stack"})?;
            record["Actions"] = json!(children);
            return Ok(record);
        }
        let layer = json!({"press":page["dials"][format!("{index}:press")],"cw":page["dials"][format!("{index}:cw")],"ccw":page["dials"][format!("{index}:ccw")]});
        self.dial_layer(&layer, current)
    }
    fn omit(&mut self, page: &Value, location: &str, error: impl std::fmt::Display) {
        self.omissions
            .push(format!("{} · {location}. {error}", text(&page["name"])));
    }
    fn infobar(
        &mut self,
        binding: &Value,
        current: &str,
        layout: &crate::DeckLayout,
    ) -> Result<Value> {
        if !layout.infobar {
            return Err(invalid("The target deck has no Neo Infobar"));
        }
        let settings = json!(binding["settings"].as_object().cloned().unwrap_or_default());
        match text(&binding["kind"]) {
            "clock" => {
                let mode = text(&settings["clock_format"]);
                if !crate::clock::zones(text(&binding["value"]))
                    .is_ok_and(|zones| zones.len() == 1 && zones[0] == crate::clock::LOCAL)
                    || !matches!(mode, "" | "24h" | "12h")
                {
                    return Err(invalid(
                        "The Neo Infobar can export a digital local-time clock",
                    ));
                }
                let mut config = json!({"layout":"digital_time_07","theme":"white"});
                if let Some(fields) = settings.as_object() {
                    for (key, value) in fields {
                        config[key] = value.clone();
                    }
                }
                config["24HourFormat"] = json!(mode != "12h");
                config["location"] = json!("");
                self.record(
                    crate::clock::NEO_CLOCK,
                    binding,
                    config,
                    None,
                    "Digital time",
                )
            }
            "page_indicator" => self.record(
                crate::clock::NEO_PAGINATION,
                binding,
                settings,
                None,
                "Page indicator",
            ),
            "plugin" => self.action(binding, current, "Neo"),
            _ => Err(invalid("Unsupported Neo Infobar action")),
        }
    }
    fn page(&mut self, page: &Value, layout: &crate::DeckLayout) -> Result<()> {
        let id = text(&page["id"]);
        self.page_path = format!("{}/Profiles/{}", self.root, self.page_ids[id]);
        let mut keys = json!({});
        let mut dials = json!({});
        let mut routes = json!({});
        if let Some(bindings) = page["keys"].as_object() {
            for (address, binding) in bindings {
                if !occupied(binding) {
                    if id != "streamlux-pinned-keys" {
                        self.blocked_pins.insert(("keys".into(), address.clone()));
                    }
                    continue;
                }
                let valid = address
                    .split_once(',')
                    .and_then(|(x, y)| Some((x.parse::<u8>().ok()?, y.parse::<u8>().ok()?)))
                    .is_some_and(|(x, y)| x < layout.columns && y < layout.rows);
                if !valid {
                    self.omit(page, &format!("Key {address}"), "Outside target key grid");
                    continue;
                }
                match self.control(|exporter| exporter.action(binding, id, "Keypad")) {
                    Ok(record) => keys[address] = record,
                    Err(error) => {
                        self.blocked_pins.insert(("keys".into(), address.clone()));
                        self.omit(page, &format!("Key {address}"), error)
                    }
                }
            }
        }
        let indices: BTreeSet<_> = page["dials"]
            .as_object()
            .into_iter()
            .flat_map(|map| {
                map.keys()
                    .filter_map(|key| key.split_once(':').map(|(index, _)| index.to_owned()))
            })
            .chain(
                page["dial_stacks"]
                    .as_object()
                    .into_iter()
                    .flat_map(|map| map.keys().cloned()),
            )
            .collect();
        for index in indices {
            if !index.parse::<u8>().is_ok_and(|index| index < layout.dials) {
                self.omit(
                    page,
                    &format!("Dial {index}"),
                    "Outside target encoder range",
                );
                continue;
            }
            let stack = &page["dial_stacks"][&index];
            if layout.name == "Galleon 100 SD" && stack["routed"] == true {
                match self.control(|exporter| {
                    let layers = stack["layers"]
                        .as_array()
                        .filter(|layers| layers.len() == 2)
                        .ok_or_else(|| invalid("Invalid routed dial set"))?;
                    let mut records = Vec::new();
                    for layer in layers {
                        let mut record = exporter.dial_layer(layer, id)?;
                        if record.is_null() {
                            record = exporter.record(
                                ADAPTOR,
                                &json!({}),
                                json!({}),
                                None,
                                "Action Trigger",
                            )?;
                            record["Actions"] = json!([null, null, null]);
                        }
                        records.push(record);
                    }
                    Ok(json!(records))
                }) {
                    Ok(records) => {
                        dials[format!("{index},0")] = records[0].clone();
                        dials[format!("{index},1")] = records[1].clone();
                        let selected = stack["selected"]
                            .as_u64()
                            .filter(|selected| *selected < 2)
                            .unwrap_or(0);
                        routes[format!("{index},0")] = json!(format!("{index},{selected}"));
                    }
                    Err(error) => {
                        self.blocked_pins.insert(("dials".into(), index.clone()));
                        self.omit(page, &format!("Dial {index}"), error);
                    }
                }
                continue;
            }
            match self.control(|exporter| exporter.dial(page, &index, id)) {
                Ok(record) if !record.is_null() => {
                    dials[format!("{index},0")] = record;
                    if layout.name == "Galleon 100 SD" {
                        routes[format!("{index},0")] = json!(format!("{index},0"));
                    }
                }
                Ok(_) => {
                    self.blocked_pins.insert(("dials".into(), index.clone()));
                }
                Err(error) => {
                    self.blocked_pins.insert(("dials".into(), index.clone()));
                    self.omit(page, &format!("Dial {index}"), error);
                }
            }
        }
        let icon = match self.image(text(&page["icon"])) {
            Ok(icon) => icon,
            Err(error) => {
                self.omit(page, "Page icon", error);
                String::new()
            }
        };
        let mut neo = json!({});
        if occupied(&page["infobar"]) {
            match self.control(|exporter| exporter.infobar(&page["infobar"], id, layout)) {
                Ok(record) => neo["1,0"] = record,
                Err(error) => {
                    if id != "streamlux-pinned-keys" {
                        self.blocked_pins.insert(("infobar".into(), String::new()));
                    }
                    self.omit(page, "Neo Infobar", error);
                }
            }
        }
        if page["elgato_controllers"].as_array().is_some_and(|items| {
            items.iter().any(|controller| {
                controller["Actions"]
                    .as_object()
                    .is_some_and(|actions| actions.values().any(|value| !value.is_null()))
            })
        }) {
            self.omit(
                page,
                "Additional controller",
                "Vendor-specific controls require reassignment",
            );
        }
        let mut encoder = json!({"Type":"Encoder","Actions":dials});
        if routes.as_object().is_some_and(|routes| !routes.is_empty()) {
            encoder["Routers"] = routes;
        }
        let mut controllers = vec![json!({"Type":"Keypad","Actions":keys}), encoder];
        if layout.infobar {
            controllers.push(json!({"Type":"Neo","Actions":neo}));
        }
        self.json(
            format!("{}/manifest.json", self.page_path),
            &json!({"Name":text(&page["name"]),"Icon":icon,"Controllers":controllers}),
        )
    }
}
/// Prepare a single profile for its current preview device model.
pub fn prepare_elgato_export(
    workspace: &Workspace,
    plugins: &BTreeMap<String, PluginExportInfo>,
) -> Result<ElgatoExport> {
    let profile = &workspace.profiles()[workspace.active_profile()];
    let layout = workspace.layout();
    let model = map_model(&layout.name)
        .ok_or_else(|| invalid("Choose a supported Stream Deck preview model for Windows export"))?
        .to_owned();
    prepare_collection(workspace, plugins, profile, &layout, model, false)
}

/// Produce Elgato's device-independent action package without fitting it to a deck.
pub fn prepare_elgato_action(
    workspace: &Workspace,
    address: crate::ControlAddress,
    plugins: &BTreeMap<String, PluginExportInfo>,
) -> Result<ElgatoExport> {
    let clip = crate::ActionClip::capture(workspace, address)?;
    let layout = crate::DeckLayout {
        name: "Shared action".into(),
        columns: u8::MAX,
        rows: u8::MAX,
        dials: u8::MAX,
        infobar: true,
    };
    prepare_collection(
        workspace,
        plugins,
        &clip.profile,
        &layout,
        "Fake/Storage".into(),
        true,
    )
}
fn prepare_collection(
    workspace: &Workspace,
    plugins: &BTreeMap<String, PluginExportInfo>,
    profile: &Value,
    layout: &crate::DeckLayout,
    model: String,
    action: bool,
) -> Result<ElgatoExport> {
    let pages = profile["pages"].as_array().expect("validated pages");
    if pages.len() > 509 {
        return Err(invalid("Elgato profile exceeds 509 pages"));
    }
    let profile_id = uid();
    let root = format!("Profiles/{profile_id}.sdProfile");
    let mut page_ids = BTreeMap::new();
    let mut root_indices = BTreeMap::new();
    let mut parents = BTreeMap::new();
    let mut order = Vec::new();
    for page in pages {
        let id = text(&page["id"]);
        if id.is_empty() || page_ids.insert(id.to_owned(), uid()).is_some() {
            return Err(invalid("Invalid or duplicated profile page ID"));
        }
        let parent = text(&page["parent"]);
        parents.insert(id.to_owned(), parent.to_owned());
        if parent.is_empty() {
            order.push(page_ids[id].clone());
            root_indices.insert(id.to_owned(), order.len());
        }
    }
    if order.is_empty() {
        return Err(invalid("Profile requires at least one root page"));
    }
    let pinned_id = "streamlux-pinned-keys";
    let default = uid();
    if page_ids.insert(pinned_id.into(), default.clone()).is_some() {
        return Err(invalid("Reserved pinned page identity"));
    }
    let mut exporter = Exporter {
        workspace,
        plugins,
        profile_id: profile_id.clone(),
        source_profile_id: text(&profile["id"]).into(),
        root: root.clone(),
        page_path: String::new(),
        page_ids,
        root_indices,
        parents,
        resources: json!({}),
        resource_ids: BTreeMap::new(),
        required: BTreeSet::new(),
        files: BTreeMap::new(),
        added: Vec::new(),
        blocked_pins: BTreeSet::new(),
        total: 0,
        omissions: Vec::new(),
    };
    let mut pinned = profile["pinned"].clone();
    if !pinned.is_object() {
        pinned = json!({});
    }
    pinned["id"] = json!(pinned_id);
    pinned["name"] = json!("Pinned keys");
    for page in pages {
        exporter.page(page, layout)?;
    }
    for (group, address) in std::mem::take(&mut exporter.blocked_pins) {
        if group == "keys" {
            if let Some(keys) = pinned["keys"].as_object_mut()
                && keys.remove(&address).is_some()
            {
                exporter.omit(
                    &pinned,
                    &format!("Pinned key {address}"),
                    "Omitted because a page override cannot be exported",
                );
            }
        } else if group == "infobar" {
            if occupied(&pinned["infobar"]) {
                pinned["infobar"] = Value::Null;
                exporter.omit(
                    &pinned,
                    "Pinned Infobar",
                    "Omitted because a page override cannot be exported",
                );
            }
        } else {
            let mut removed = false;
            if let Some(dials) = pinned["dials"].as_object_mut() {
                for mode in ["ccw", "press", "cw"] {
                    removed |= dials.remove(&format!("{address}:{mode}")).is_some();
                }
            }
            if let Some(stacks) = pinned["dial_stacks"].as_object_mut() {
                removed |= stacks.remove(&address).is_some();
            }
            if removed {
                exporter.omit(
                    &pinned,
                    &format!("Pinned dial {address}"),
                    "Omitted because a page override cannot be exported",
                );
            }
        }
    }
    exporter.page(&pinned, layout)?;
    let current = if action {
        "00000000-0000-0000-0000-000000000000".into()
    } else {
        exporter
            .page_ids
            .get(text(&profile["page_id"]))
            .cloned()
            .unwrap_or_else(|| order[0].clone())
    };
    let mut manifest = json!({"Name":text(&profile["name"]),"Version":"3.0","Device":{"Model":model,"UUID":uid()},"Pages":{"Current":current,"Default":default,"Pages":order}});
    let app = text(&profile["windows_application"]);
    let original = text(&profile["elgato_manifest"]["AppIdentifier"]);
    if windows_path(app) {
        manifest["AppIdentifier"] = json!(app);
    } else if windows_path(original) {
        manifest["AppIdentifier"] = json!(original);
    } else if !text(&profile["application_id"]).is_empty() {
        exporter
            .omissions
            .push("Profile application assignment requires a Windows application".into());
    }
    exporter.json(format!("{root}/manifest.json"), &manifest)?;
    exporter.json("package.json".into(),&json!({"FormatVersion":1,"AppVersion":"8.0.0.24582","DeviceModel":model,"DeviceSettings":null,"OSType":"Windows","OSVersion":"","RequiredPlugins":exporter.required}))?;
    if exporter
        .resources
        .as_object()
        .is_some_and(|resources| !resources.is_empty())
    {
        exporter.json(
            "Resources/manifest.json".into(),
            &json!({"resources":exporter.resources}),
        )?;
    }
    Ok(ElgatoExport {
        files: exporter.files,
        omissions: exporter.omissions,
        model,
        required_plugins: exporter.required,
        action,
    })
}
