//! Bounded readers for saved configurations. Importing never runs actions or plugins.
use crate::{Workspace, WorkspaceError};
use image::{ImageFormat, ImageReader};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File},
    io::{Cursor, Read, Write},
    path::{Path, PathBuf},
};
use uuid::Uuid;
use zip::ZipArchive;

type Result<T> = std::result::Result<T, WorkspaceError>;
pub(crate) const MANIFEST_LIMIT: u64 = 4 * 1024 * 1024;
const ARCHIVE_LIMIT: u64 = 256 * 1024 * 1024;
const ASSET_LIMIT: u64 = 32 * 1024 * 1024;
const MAX_PAGES: usize = 512;
fn invalid(message: &'static str) -> WorkspaceError {
    WorkspaceError::Invalid(message)
}
fn object(value: &Value) -> Map<String, Value> {
    value.as_object().cloned().unwrap_or_default()
}
fn string(value: &Value) -> &str {
    value.as_str().unwrap_or_default()
}
fn setting_number(value: &Value) -> String {
    value
        .as_i64()
        .or_else(|| string(value).parse().ok())
        .map(|n| n.to_string())
        .unwrap_or_default()
}
fn read_json(path: &Path) -> Result<Value> {
    let mut bytes = Vec::new();
    File::open(path)?
        .take(MANIFEST_LIMIT + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MANIFEST_LIMIT {
        return Err(invalid("Page exceeds the import limit"));
    }
    Ok(serde_json::from_slice(&bytes)?)
}
pub(crate) fn safe_path(path: &str) -> bool {
    !path.is_empty()
        && path.len() <= 1024
        && !path.contains(['\\', ':', '\0'])
        && path.split('/').all(|part| !matches!(part, "" | "." | ".."))
}
pub(crate) struct Archive {
    zip: ZipArchive<File>,
    pub(crate) names: BTreeSet<String>,
    pub(crate) total: u64,
}
impl Archive {
    pub(crate) fn open(path: &Path) -> Result<Self> {
        let file = File::open(path)?;
        if file.metadata()?.len() > ARCHIVE_LIMIT {
            return Err(invalid("Profile archive exceeds 256 MB"));
        }
        let mut zip = ZipArchive::new(file).map_err(|_| invalid("Invalid profile ZIP archive"))?;
        if zip.len() > 8192 {
            return Err(invalid("Profile archive contains too many files"));
        }
        let mut names = BTreeSet::new();
        let mut total = 0u64;
        for index in 0..zip.len() {
            let item = zip
                .by_index(index)
                .map_err(|_| invalid("Invalid profile archive entry"))?;
            if !safe_path(item.name().trim_end_matches('/')) || item.is_symlink() {
                return Err(invalid("Unsafe path in profile archive"));
            }
            total = total.saturating_add(item.size());
            if total > ARCHIVE_LIMIT {
                return Err(invalid("Expanded profile archive exceeds 256 MB"));
            }
            if !item.is_dir() && !names.insert(item.name().to_owned()) {
                return Err(invalid("Duplicate file in profile archive"));
            }
        }
        Ok(Self { zip, names, total })
    }
    pub(crate) fn read(&mut self, name: &str, limit: u64) -> Result<Vec<u8>> {
        let item = self
            .zip
            .by_name(name)
            .map_err(|_| invalid("Missing file in profile archive"))?;
        if item.size() > limit {
            return Err(invalid("Profile archive member exceeds import limit"));
        }
        let mut bytes = Vec::new();
        item.take(limit + 1).read_to_end(&mut bytes)?;
        if bytes.len() as u64 > limit {
            return Err(invalid("Profile archive member exceeds import limit"));
        }
        Ok(bytes)
    }
    fn json(&mut self, name: &str) -> Result<Value> {
        Ok(serde_json::from_slice(&self.read(name, MANIFEST_LIMIT)?)?)
    }
}
#[derive(Default)]
pub(crate) struct Assets {
    files: BTreeMap<PathBuf, Vec<u8>>,
    bytes: u64,
}
impl Assets {
    pub(crate) fn add(&mut self, path: PathBuf, data: Vec<u8>) -> Result<()> {
        if !self.files.contains_key(&path) {
            self.bytes = self.bytes.saturating_add(data.len() as u64);
            if self.bytes > ARCHIVE_LIMIT {
                return Err(invalid("Imported artwork and resources exceed 256 MB"));
            }
            self.files.insert(path, data);
        }
        Ok(())
    }
    fn image(&mut self, bytes: Vec<u8>) -> Result<String> {
        let mut reader = ImageReader::new(Cursor::new(bytes)).with_guessed_format()?;
        let mut limits = image::Limits::default();
        limits.max_image_width = Some(4096);
        limits.max_image_height = Some(4096);
        limits.max_alloc = Some(80 * 1024 * 1024);
        reader.limits(limits);
        let Ok(image) = reader.decode() else {
            return Ok(String::new());
        };
        let mut encoded = Cursor::new(Vec::new());
        image
            .thumbnail(512, 512)
            .write_to(&mut encoded, ImageFormat::Png)
            .map_err(|_| invalid("Cannot encode imported image"))?;
        let bytes = encoded.into_inner();
        let name = format!("{:x}.png", Sha256::digest(&bytes));
        self.add(Path::new("images").join(&name), bytes)?;
        Ok(name)
    }
    pub(crate) fn persist(self, workspace: &Workspace) -> Result<()> {
        let root = workspace
            .path()
            .parent()
            .filter(|path| !path.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        fs::create_dir_all(root)?;
        for (relative, bytes) in self.files {
            let path = root.join(relative);
            let parent = path.parent().expect("asset parent");
            // Every component beneath the workspace must be an ordinary local directory.
            let mut directory = root.to_path_buf();
            for component in parent
                .strip_prefix(root)
                .expect("asset under workspace")
                .components()
            {
                directory.push(component);
                match fs::symlink_metadata(&directory) {
                    Ok(meta) if !meta.is_dir() || meta.is_symlink() => {
                        return Err(invalid("Invalid import asset directory"));
                    }
                    Ok(_) => {}
                    Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                        fs::create_dir(&directory)?
                    }
                    Err(error) => return Err(error.into()),
                }
            }
            if path
                .symlink_metadata()
                .is_ok_and(|meta| !meta.is_file() || meta.is_symlink())
            {
                return Err(invalid("Invalid import asset destination"));
            }
            let mut temporary = tempfile::NamedTempFile::new_in(parent)?;
            temporary.write_all(&bytes)?;
            temporary.persist(path).map_err(|error| error.error)?;
        }
        Ok(())
    }
}
fn coordinate(value: &str) -> Option<(u8, u8)> {
    let (x, y) = value.split_once(',')?;
    let (x, y) = (x.parse::<u8>().ok()?, y.parse::<u8>().ok()?);
    (x < 100 && y < 100).then_some((x, y))
}
// Older versions use base32hex directory names with Elgato's modified alphabet.
fn page_identity(value: &str) -> String {
    let Ok(id) = Uuid::parse_str(value) else {
        return value.to_ascii_uppercase();
    };
    const ALPHABET: &[u8] = b"0123456789ABCDEFGHIJKLMNOPQRSTVW";
    let mut buffer = 0u32;
    let mut bits = 0;
    let mut result = String::new();
    for &byte in id.as_bytes() {
        buffer = (buffer << 8) | u32::from(byte);
        bits += 8;
        while bits >= 5 {
            bits -= 5;
            result.push(ALPHABET[((buffer >> bits) & 31) as usize] as char);
        }
    }
    if bits > 0 {
        result.push(ALPHABET[((buffer << (5 - bits)) & 31) as usize] as char);
    }
    result.push('Z');
    result
}
fn page(name: &str, id: &str) -> Value {
    json!({"id":id,"name":name,"parent":"","keys":{},"dials":{},"dial_stacks":{}})
}
fn title_style(face: &Value) -> Value {
    json!({"color":face["TitleColor"],"position":face["TitleAlignment"],"family":face["FontFamily"],"size":face["FontSize"],"font_style":face["FontStyle"],"underline":face["FontUnderline"],"outline":face["OutlineThickness"]})
}
fn binding(kind: &str, value: &str, title: &str, settings: Value) -> Value {
    json!({"kind":kind,"value":value,"title":title,"settings":settings,"image":"","show_title":true})
}
struct Elgato<'a> {
    archive: &'a mut Archive,
    assets: &'a mut Assets,
    catalog: Value,
    root: String,
    source_deck: String,
    neo: bool,
    galleon: bool,
    ids: BTreeMap<String, String>,
    roots: Vec<String>,
    images: BTreeMap<String, String>,
}
impl Elgato<'_> {
    fn image(&mut self, parent: &str, reference: &str) -> Result<String> {
        let reference = reference.replace('\\', "/");
        if !safe_path(&reference) {
            return Ok(String::new());
        }
        for file in [
            format!("{parent}/{reference}"),
            format!("{}/{reference}", self.root),
        ] {
            if let Some(name) = self.images.get(&file) {
                return Ok(name.clone());
            }
            if !self.archive.names.contains(&file) {
                continue;
            }
            let bytes = self.archive.read(&file, 8 * 1024 * 1024)?;
            // Unknown image formats remain in the retained source action metadata.
            let name = self.assets.image(bytes)?;
            self.images.insert(file, name.clone());
            return Ok(name);
        }
        Ok(String::new())
    }
    fn resources(&mut self, raw: &Value) -> Result<Value> {
        let mut result = json!({});
        let mut remaining = 64 * 1024 * 1024;
        for (key, identity) in object(&raw["Resources"]).into_iter().take(32) {
            if key.is_empty() || key.len() > 255 || key.chars().any(char::is_control) {
                continue;
            }
            let source = string(&self.catalog[string(&identity)]["file"]).replace('\\', "/");
            if !safe_path(&source) {
                continue;
            }
            let file = format!("Resources/{source}");
            if !self.archive.names.contains(&file) {
                continue;
            }
            let bytes = self.archive.read(&file, ASSET_LIMIT.min(remaining))?;
            remaining -= bytes.len() as u64;
            let name = source.rsplit('/').next().expect("nonempty path");
            let reference = format!("{:x}/{name}", Sha256::digest(&bytes));
            self.assets
                .add(Path::new("plugin-resources").join(&reference), bytes)?;
            result[key] = json!(reference);
        }
        Ok(result)
    }
    fn action(&mut self, raw: &Value, parent: &str) -> Result<Value> {
        self.action_inner(raw, parent, 0)
    }
    fn action_inner(&mut self, raw: &Value, parent: &str, depth: usize) -> Result<Value> {
        if depth > 16 {
            return Err(invalid("Imported action nesting exceeds limit"));
        }
        let uuid = string(&raw["UUID"]);
        let mut settings = json!(object(&raw["Settings"]));
        let index = raw["State"].as_u64().unwrap_or(0);
        let face = raw["States"].get(index as usize).unwrap_or(&Value::Null);
        let mut title = string(&face["Title"]);
        if title.is_empty() {
            title = string(&raw["Name"]);
        }
        let op = settings["actionIdx"].as_i64();
        let (kind, value) = match uuid {
            crate::clock::CLOCK | crate::clock::WORLD_CLOCK => {
                if let Some((zones, config)) = crate::clock::import_elgato(uuid, &settings) {
                    settings = config;
                    ("clock", zones)
                } else {
                    ("plugin", uuid.into())
                }
            }
            "com.elgato.streamdeck.system.website"
                if settings["openInBrowser"].as_bool() != Some(false) =>
            {
                ("url", string(&settings["path"]).to_owned())
            }
            "com.elgato.streamdeck.system.open" => ("file", string(&settings["path"]).to_owned()),
            "com.elgato.streamdeck.system.openapp" => ("app", String::new()),
            "com.elgato.streamdeck.profile.openchild" => (
                "page",
                self.ids
                    .get(&page_identity(string(&settings["ProfileUUID"])))
                    .cloned()
                    .unwrap_or_default(),
            ),
            "com.elgato.streamdeck.page.goto" => {
                let target = settings["PageIndex"]
                    .as_u64()
                    .and_then(|index| index.checked_sub(1))
                    .and_then(|index| self.roots.get(index as usize));
                ("page", target.cloned().unwrap_or_default())
            }
            "com.elgato.streamdeck.system.hotkey" => {
                if let Some(shortcut) = crate::keyboard::elgato_shortcut(&settings, "press", false)
                    .filter(|shortcut| !shortcut.is_empty())
                {
                    ("hotkey", shortcut)
                } else {
                    ("unavailable", uuid.into())
                }
            }
            "com.elgato.streamdeck.system.hotkeyswitch" => ("hotkey_switch", String::new()),
            "com.elgato.streamdeck.system.text" if settings["pastedText"].is_string() => {
                let value = string(&settings["pastedText"]).to_owned();
                let kind = if settings["isTypingMode"].as_bool() == Some(true) {
                    "type_text"
                } else {
                    "paste_text"
                };
                settings["send_enter"] = json!(settings["isSendingEnter"].as_bool() == Some(true));
                (kind, value)
            }
            "com.elgato.volume-controller.output-device-control"
            | "com.elgato.volume-controller.input-device-control" => {
                let (operation, amount) = match settings["action"].as_str() {
                    Some("mute") => ("toggle", String::new()),
                    Some("set") => ("set", setting_number(&settings["volume"])),
                    Some("adjust") | None => ("adjust", setting_number(&settings["volumeStep"])),
                    _ => ("", String::new()),
                };
                if operation.is_empty() {
                    ("unavailable", uuid.into())
                } else {
                    let device = string(&settings["deviceId"]).to_owned();
                    settings["elgato_volume_action"] = json!(uuid);
                    settings["audio_kind"] = json!(if uuid.ends_with("input-device-control") {
                        "input"
                    } else {
                        "output"
                    });
                    settings["audio_target"] = json!("");
                    settings["audio_reassign"] = json!(!device.is_empty() && device != "default");
                    settings["audio_operation"] = json!(operation);
                    (
                        "audio_device",
                        if operation == "adjust" && amount.is_empty() {
                            "5".into()
                        } else {
                            amount
                        },
                    )
                }
            }
            "com.elgato.streamdeck.profile.backtoparent" => ("back", String::new()),
            "com.elgato.streamdeck.profile.rotate" => {
                if !self.source_deck.is_empty()
                    && string(&settings["DeviceUUID"]).eq_ignore_ascii_case(&self.source_deck)
                {
                    settings["target_deck"] = json!("");
                }
                ("switch_profile", String::new())
            }
            "com.elgato.streamdeck.page.next" => ("next", String::new()),
            "com.elgato.streamdeck.page.previous" => ("previous", String::new()),
            "com.elgato.streamdeck.system.multimedia" => match op {
                Some(0) => ("prev_track", String::new()),
                Some(1) => ("play", String::new()),
                Some(2) => ("next_track", String::new()),
                Some(3) => ("media_stop", String::new()),
                Some(4) => ("mute", String::new()),
                Some(5) => ("volume", "5".into()),
                Some(6) => ("volume", "-5".into()),
                _ => ("unavailable", uuid.into()),
            },
            "com.elgato.streamdeck.system.keybrightness" => match op {
                Some(0) => ("brightness", "10".into()),
                Some(1) => ("brightness", "-10".into()),
                Some(n @ 2..=6) => ("set_brightness", ((6 - n) * 25).to_string()),
                _ => ("unavailable", uuid.into()),
            },
            "com.elgato.streamdeck.multiactions.delay"
                if raw["Settings"]["delay"].as_u64().is_some() =>
            {
                ("delay", setting_number(&settings["delay"]))
            }
            _ if uuid.starts_with("com.elgato.streamdeck.") => ("unavailable", uuid.into()),
            _ if uuid.is_empty() => ("empty", String::new()),
            _ => ("plugin", uuid.into()),
        };
        let mut result = binding(kind, &value, title, settings);
        result["elgato_source"] = raw.clone();
        result["show_title"] = json!(face["ShowTitle"].as_bool() != Some(false));
        result["image"] = json!(self.image(parent, string(&face["Image"]))?);
        result["title_style"] = title_style(face);
        if matches!(kind, "plugin" | "unavailable") {
            let initial = usize::from(index == 1);
            if let Some(states) = raw["States"]
                .as_array()
                .filter(|items| items.len() == 2 && items.iter().all(Value::is_object))
            {
                let alternate = &states[1 - initial];
                result["plugin_alternate"] = json!({"title":string(&alternate["Title"]),"image":self.image(parent,string(&alternate["Image"]))?,"show_title":alternate["ShowTitle"].as_bool()!=Some(false),"title_style":title_style(alternate)});
                result["plugin_initial_state"] = json!(initial);
            }
            if kind == "plugin" {
                result["plugin_source"] = json!(object(&raw["Plugin"]));
                result["resources"] = self.resources(raw)?;
            }
        }
        if kind == "hotkey_switch" {
            let mut steps = Vec::new();
            for (i, mode) in ["state1", "state2"].into_iter().enumerate() {
                let shortcut = crate::keyboard::elgato_shortcut(&result["settings"], mode, false)
                    .unwrap_or_default();
                let face = raw["States"].get(i).unwrap_or(&Value::Null);
                steps.push(json!({"kind":"hotkey","value":shortcut,"title":string(&face["Title"]),"image":self.image(parent,string(&face["Image"]))?,"show_title":face["ShowTitle"].as_bool()!=Some(false),"title_style":title_style(face)}));
            }
            result["steps"] = json!(steps);
            result["settings"]["shortcut_next"] = json!(usize::from(index == 1));
        }
        if uuid == "com.elgato.streamdeck.keys.logic" {
            if let Some(children) = raw["Actions"]
                .as_array()
                .filter(|items| items.len() <= 3 && items.iter().any(|item| item.is_object()))
            {
                let mut steps = Vec::new();
                for i in 0..3 {
                    steps.push(self.action_inner(
                        children.get(i).unwrap_or(&Value::Null),
                        parent,
                        depth + 1,
                    )?);
                }
                result["kind"] = json!("key_gestures");
                result["value"] = json!("");
                result["steps"] = json!(steps);
            }
        } else if matches!(
            uuid,
            "com.elgato.streamdeck.multiactions.routine"
                | "com.elgato.streamdeck.multiactions.routine2"
                | "com.elgato.streamdeck.multiactions.random"
        ) {
            let switch = uuid.ends_with("routine2");
            let count = if switch { 2 } else { 1 };
            let groups: Vec<_> = if let Some(groups) = raw["Actions"].as_array() {
                groups
                    .iter()
                    .map(|group| group["Actions"].clone())
                    .collect()
            } else {
                vec![
                    raw["Settings"]["Routine"].clone(),
                    raw["Settings"]["RoutineAlt"].clone(),
                ]
            };
            let valid = groups.iter().take(count).all(|group| {
                group.is_null()
                    || group.as_array().is_some_and(|items| {
                        items.len() <= 32 && items.iter().all(Value::is_object)
                    })
            }) && groups
                .iter()
                .skip(count)
                .all(|group| group.is_null() || group.as_array().is_some_and(Vec::is_empty))
                && groups
                    .iter()
                    .take(count)
                    .any(|group| group.as_array().is_some_and(|items| !items.is_empty()));
            if valid {
                let mut branches = Vec::new();
                for i in 0..count {
                    let mut steps = Vec::new();
                    for child in groups
                        .get(i)
                        .and_then(Value::as_array)
                        .into_iter()
                        .flatten()
                    {
                        let mut step = self.action_inner(child, parent, depth + 1)?;
                        if step["kind"] == "plugin" {
                            step["multi_state"] =
                                json!(usize::from(child["State"].as_u64() == Some(1)));
                        }
                        steps.push(step);
                    }
                    if switch {
                        let face = raw["States"].get(i).unwrap_or(&Value::Null);
                        branches.push(json!({"kind":"sequence","value":"","title":string(&face["Title"]),"image":self.image(parent,string(&face["Image"]))?,"show_title":face["ShowTitle"].as_bool()!=Some(false),"title_style":title_style(face),"steps":steps}));
                    } else {
                        branches = steps;
                    }
                }
                result["kind"] = json!(if switch {
                    "sequence_switch"
                } else if uuid.ends_with("random") {
                    "random_action"
                } else {
                    "sequence"
                });
                result["value"] = json!("");
                result["steps"] = json!(branches);
                if switch {
                    result["settings"]["sequence_next"] = json!(usize::from(index == 1));
                    result["title"] = json!("");
                }
                if let Some(object) = result.as_object_mut() {
                    object.remove("plugin_alternate");
                    object.remove("plugin_initial_state");
                }
            }
        }
        Ok(result)
    }
    fn dial(&mut self, raw: &Value, parent: &str) -> Result<Value> {
        let uuid = string(&raw["UUID"]);
        if uuid == "com.elgato.streamdeck.keys.adaptor" {
            let mut layer = json!({});
            for (mode, child) in ["ccw", "press", "cw"]
                .into_iter()
                .zip(raw["Actions"].as_array().into_iter().flatten())
            {
                if !child.is_object() || string(&child["UUID"]).is_empty() {
                    continue;
                }
                let mut action = self.action(child, parent)?;
                if action["kind"] == "plugin" {
                    action["dial_keypad"] = json!(true);
                } else if mode == "ccw"
                    && (matches!(string(&action["kind"]), "volume" | "brightness")
                        || action["kind"] == "audio_device"
                            && action["settings"]["audio_operation"] == "adjust")
                    && let Ok(value) = string(&action["value"]).parse::<i64>()
                {
                    action["value"] = json!(
                        value
                            .checked_neg()
                            .ok_or_else(|| invalid("Invalid imported dial step"))?
                            .to_string()
                    );
                }
                layer[mode] = action;
            }
            return Ok(layer);
        }
        let mut action = self.action(raw, parent)?;
        if uuid == "com.elgato.streamdeck.system.hotkey" {
            let mut layer = json!({});
            for (mode, name) in [
                ("ccw", "rotate_left"),
                ("cw", "rotate_right"),
                ("press", "press"),
            ] {
                if let Some(shortcut) =
                    crate::keyboard::elgato_shortcut(&raw["Settings"], name, true)
                        .filter(|shortcut| !shortcut.is_empty())
                {
                    let mut binding = action.clone();
                    binding["kind"] = json!("hotkey");
                    binding["value"] = json!(shortcut);
                    layer[mode] = binding;
                }
            }
            if layer.as_object().is_some_and(|items| !items.is_empty()) {
                return Ok(layer);
            }
        }
        if uuid == "com.elgato.streamdeck.system.mouse-wheel" {
            let mut cw = action.clone();
            cw["kind"] = json!("scroll");
            cw["value"] = json!("up");
            cw["settings"] = json!({"wheel_held_direction":"right","wheel_steps":1});
            let mut ccw = cw.clone();
            ccw["value"] = json!("down");
            ccw["settings"]["wheel_held_direction"] = json!("left");
            return Ok(json!({"cw":cw,"ccw":ccw}));
        }
        if uuid == "com.elgato.streamdeck.system.multimedia"
            && raw["Settings"]["actionIdx"].as_i64() == Some(18)
        {
            action["kind"] = json!("mute");
            action["value"] = json!("");
            let mut turn = action.clone();
            turn["kind"] = json!("volume");
            turn["value"] = json!("5");
            return Ok(json!({"press":action,"cw":turn,"ccw":turn}));
        }
        if action["kind"] == "brightness" && action["value"] == "10" {
            action["value"] = json!("5");
            return Ok(json!({"cw":action,"ccw":action}));
        }
        if action["kind"] == "audio_device" && action["settings"]["audio_operation"] == "adjust" {
            let mut press = action.clone();
            press["settings"]["audio_operation"] = json!("toggle");
            press["value"] = json!("");
            return Ok(json!({"press":press,"cw":action,"ccw":action}));
        }
        Ok(json!({"press":action}))
    }
    fn infobar(&mut self, raw: &Value, legacy: bool) -> Result<Option<Value>> {
        let uuid = string(&raw["UUID"]);
        if uuid.is_empty()
            || !raw.is_object()
            || raw
                .get("Settings")
                .is_some_and(|settings| !settings.is_object() && !settings.is_null())
        {
            return Ok(None);
        }
        let mut settings = json!(object(&raw["Settings"]));
        let mut result = match uuid {
            crate::clock::NEO_CLOCK => {
                settings["clock_format"] =
                    json!(if settings["24HourFormat"].as_bool() == Some(false) {
                        "12h"
                    } else {
                        "24h"
                    });
                binding("clock", "Local", "", settings)
            }
            crate::clock::NEO_PAGINATION => binding("page_indicator", "", "", settings),
            _ if !legacy => {
                let mut action = binding("plugin", uuid, string(&raw["Name"]), settings);
                action["plugin_source"] = json!(object(&raw["Plugin"]));
                action["resources"] = self.resources(raw)?;
                action
            }
            _ => return Ok(None),
        };
        result["elgato_source"] = raw.clone();
        Ok(Some(result))
    }
    fn populate(&mut self, data: &Value, parent: &str, id: &str) -> Result<Value> {
        let mut result = page(string(&data["Name"]), id);
        result["icon"] = json!(self.image(parent, string(&data["Icon"]))?);
        let controllers = data["Controllers"]
            .as_array()
            .cloned()
            .unwrap_or_else(|| vec![json!({"Type":"Keypad","Actions":data["Actions"]})]);
        for controller in controllers {
            let actions = object(&controller["Actions"]);
            if controller["Type"] == "Keypad" {
                for (address, action) in actions {
                    if let Some((x, y)) = coordinate(&address)
                        && action.is_object()
                    {
                        result["keys"][format!("{x},{y}")] = self.action(&action, parent)?;
                    }
                }
            } else if controller["Type"] == "Encoder" {
                let mut slots = BTreeMap::new();
                for (address, action) in &actions {
                    if let Some((x, y)) = coordinate(address)
                        && action.is_object()
                    {
                        let entry = slots.entry(x).or_insert((y, action));
                        if y < entry.0 {
                            *entry = (y, action);
                        }
                    }
                }
                for (address, route) in object(&controller["Routers"]) {
                    if let Some((x, 0)) = coordinate(&address)
                        && let Some(action) = actions.get(string(&route))
                    {
                        slots.insert(x, (0, action));
                    }
                }
                for (x, (_, action)) in slots {
                    if self.galleon {
                        let top = format!("{x},0");
                        let bottom = format!("{x},1");
                        let route = controller["Routers"].get(&top).and_then(Value::as_str);
                        let rows = [actions.get(&top), actions.get(&bottom)];
                        if (rows[1].is_some() || route == Some(bottom.as_str()))
                            && rows.iter().flatten().any(|raw| raw.is_object())
                            && rows.iter().flatten().all(|raw| {
                                !matches!(
                                    string(&raw["UUID"]),
                                    "com.elgato.streamdeck.dial.stack"
                                        | "com.elgato.streamdeck.keys.stack"
                                )
                            })
                        {
                            let mut layers = Vec::new();
                            for raw in rows {
                                layers.push(
                                    match raw.filter(|raw| {
                                        raw.is_object() && !string(&raw["UUID"]).is_empty()
                                    }) {
                                        Some(raw) => self.dial(raw, parent)?,
                                        None => json!({}),
                                    },
                                );
                            }
                            let selected = if route == Some(bottom.as_str())
                                || (route.is_none() && rows[0].is_none())
                            {
                                1
                            } else {
                                0
                            };
                            result["dial_stacks"][x.to_string()] = json!({"selected":selected,"layers":layers,"routed":true,"show_indicator":false});
                            continue;
                        }
                    }
                    let stack = matches!(
                        string(&action["UUID"]),
                        "com.elgato.streamdeck.dial.stack" | "com.elgato.streamdeck.keys.stack"
                    );
                    if stack
                        && let Some(children) = action["Actions"]
                            .as_array()
                            .filter(|items| !items.is_empty() && items.len() <= 64)
                    {
                        let mut layers = Vec::new();
                        for child in children {
                            if !child.is_object() || string(&child["UUID"]).is_empty() {
                                layers.push(json!({}));
                            } else if action["UUID"] == "com.elgato.streamdeck.keys.stack" {
                                let mut binding = self.action(child, parent)?;
                                if binding["kind"] == "plugin" {
                                    binding["dial_keypad"] = json!(true);
                                }
                                layers.push(json!({"press":binding}));
                            } else {
                                layers.push(self.dial(child, parent)?);
                            }
                        }
                        let selected = action["Settings"]["CurrentIdx"]
                            .as_u64()
                            .filter(|n| *n < layers.len() as u64)
                            .unwrap_or(0);
                        result["dial_stacks"][x.to_string()] = json!({"selected":selected,"layers":layers,"show_indicator":action["Settings"]["ShowStackIcon"].as_bool()!=Some(false),"wheel":action["UUID"]=="com.elgato.streamdeck.keys.stack","inverted":action["Settings"]["InvertRotation"].as_bool()==Some(true),"elgato_source":action});
                    } else {
                        for (mode, binding) in object(&self.dial(action, parent)?) {
                            result["dials"][format!("{x}:{mode}")] = binding;
                        }
                    }
                }
            } else if matches!(controller["Type"].as_str(), Some("Neo" | "Infobar"))
                || (self.neo && controller["Type"] == "{Invalid}")
            {
                let legacy = controller["Type"] == "{Invalid}";
                let mut remaining = actions;
                if result["infobar"].is_null() {
                    let keys: Vec<_> = remaining.keys().cloned().collect();
                    // The single canonical SDK coordinate takes precedence over older aliases.
                    let ordered = keys
                        .iter()
                        .filter(|key| key.as_str() == "1,0")
                        .chain(keys.iter().filter(|key| key.as_str() != "1,0"));
                    for key in ordered {
                        if let Some(binding) = self.infobar(&remaining[key], legacy)? {
                            result["infobar"] = binding;
                            remaining.remove(key);
                            break;
                        }
                    }
                }
                if remaining.values().any(|value| !value.is_null()) {
                    let mut controller = controller.clone();
                    controller["Actions"] = json!(remaining);
                    if let Some(items) = result["elgato_controllers"].as_array_mut() {
                        items.push(controller);
                    } else {
                        result["elgato_controllers"] = json!([controller]);
                    }
                }
            } else if controller["Actions"]
                .as_object()
                .is_some_and(|actions| actions.values().any(|value| !value.is_null()))
            {
                if let Some(items) = result["elgato_controllers"].as_array_mut() {
                    items.push(controller);
                } else {
                    result["elgato_controllers"] = json!([controller]);
                }
            }
        }
        Ok(result)
    }
}

pub(crate) fn import_elgato(
    archive: &mut Archive,
    assets: &mut Assets,
    name: &str,
) -> Result<Vec<Value>> {
    let manifests: Vec<_> = archive
        .names
        .iter()
        .filter(|name| name.ends_with("/manifest.json"))
        .cloned()
        .collect();
    if manifests.is_empty() || manifests.len() > MAX_PAGES {
        return Err(invalid("Invalid number of profile manifests"));
    }
    let roots: Vec<_> = manifests
        .iter()
        .filter(|name| {
            name.to_ascii_lowercase()
                .ends_with(".sdprofile/manifest.json")
        })
        .cloned()
        .collect();
    if roots.is_empty() {
        return Err(invalid("No Stream Deck profiles found"));
    }
    let package = if archive.names.contains("package.json") {
        archive.json("package.json")?
    } else {
        json!({})
    };
    let catalog = if archive.names.contains("Resources/manifest.json") {
        archive.json("Resources/manifest.json")?["resources"].clone()
    } else {
        json!({})
    };
    let mut profiles = Vec::new();
    for member in roots {
        let root = member
            .strip_suffix("/manifest.json")
            .expect("root manifest");
        let manifest = archive.json(&member)?;
        let metadata = &manifest["Pages"];
        let mut sources = BTreeMap::new();
        if manifest.get("Controllers").is_some() || manifest.get("Actions").is_some() {
            sources.insert("HOME".to_owned(), (root.to_owned(), manifest.clone()));
        }
        let prefix = format!("{root}/Profiles/");
        for path in &manifests {
            if let Some(folder) = path
                .strip_prefix(&prefix)
                .and_then(|path| path.strip_suffix("/manifest.json"))
                && !folder.contains('/')
            {
                let key = page_identity(folder);
                if sources
                    .insert(key, (format!("{prefix}{folder}"), archive.json(path)?))
                    .is_some()
                {
                    return Err(invalid("Duplicate Stream Deck page identity"));
                }
            }
        }
        if sources.is_empty() {
            sources.insert("HOME".into(), (root.into(), json!({"Name":"Home"})));
        }
        let ids: BTreeMap<_, _> = sources
            .keys()
            .map(|key| (key.clone(), Uuid::new_v4().to_string()))
            .collect();
        let roots = metadata["Pages"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .filter_map(|value| ids.get(&page_identity(value)).cloned())
            .collect();
        let mut importer = Elgato {
            archive,
            assets,
            catalog: catalog.clone(),
            root: root.into(),
            source_deck: string(&manifest["Device"]["UUID"]).into(),
            neo: matches!(
                string(&manifest["Device"]["Model"]),
                "20GBJ9901" | "Stream Deck Neo"
            ) || (string(&manifest["Device"]["Model"]).is_empty()
                && string(&package["DeviceModel"]) == "20GBJ9901"),
            galleon: matches!(
                string(&manifest["Device"]["Model"]),
                "GRETSCH" | "Galleon 100 SD"
            ) || (string(&manifest["Device"]["Model"]).is_empty()
                && string(&package["DeviceModel"]) == "GRETSCH"),
            ids,
            roots,
            images: BTreeMap::new(),
        };
        let mut pages = BTreeMap::new();
        for (key, (parent, data)) in sources {
            pages.insert(
                key.clone(),
                importer.populate(&data, &parent, &importer.ids[&key].clone())?,
            );
        }
        let mut order: Vec<_> = metadata["Pages"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .map(page_identity)
            .filter(|key| pages.contains_key(key))
            .collect();
        let mut seen = BTreeSet::new();
        order.retain(|key| seen.insert(key.clone()));
        let default = page_identity(string(&metadata["Default"]));
        let pinned = (!order.is_empty() && !order.contains(&default))
            .then(|| pages.remove(&default))
            .flatten();
        let mut links = Vec::new();
        for p in pages.values().chain(pinned.iter()) {
            let mut bindings: Vec<_> = p["keys"]
                .as_object()
                .into_iter()
                .flat_map(|map| map.values())
                .chain(
                    p["dials"]
                        .as_object()
                        .into_iter()
                        .flat_map(|map| map.values()),
                )
                .collect();
            for stack in p["dial_stacks"]
                .as_object()
                .into_iter()
                .flat_map(|map| map.values())
            {
                for layer in stack["layers"].as_array().into_iter().flatten() {
                    bindings.extend(layer.as_object().into_iter().flat_map(|map| map.values()));
                }
            }
            while let Some(action) = bindings.pop() {
                bindings.extend(action["steps"].as_array().into_iter().flatten());
                if action["kind"] == "page"
                    && action["elgato_source"]["UUID"] == "com.elgato.streamdeck.profile.openchild"
                {
                    links.push((
                        string(&action["value"]).to_owned(),
                        string(&p["id"]).to_owned(),
                        string(&action["title"]).to_owned(),
                    ));
                }
            }
        }
        for (target, parent, title) in links {
            if let Some(p) = pages.values_mut().find(|p| p["id"] == target) {
                if pinned.as_ref().is_some_and(|p| p["id"] == parent) {
                    p["parent"] = json!("streamlux-pinned-keys");
                } else if target != parent {
                    p["parent"] = json!(parent);
                }
                if string(&p["name"]).is_empty() {
                    p["name"] = json!(title);
                }
            }
        }
        if order.is_empty() {
            order.extend(
                pages
                    .iter()
                    .filter(|(_, p)| string(&p["parent"]).is_empty())
                    .map(|(key, _)| key.clone()),
            );
        }
        for key in pages.keys() {
            if !order.contains(key) {
                order.push(key.clone());
            }
        }
        let mut ordered: Vec<_> = order.iter().filter_map(|key| pages.remove(key)).collect();
        if ordered.is_empty() {
            ordered.push(page("Home", &Uuid::new_v4().to_string()));
        }
        for (i, p) in ordered.iter_mut().enumerate() {
            if string(&p["name"]).is_empty() {
                p["name"] = json!(format!("Page {}", i + 1));
            }
        }
        let current = importer
            .ids
            .get(&page_identity(string(&metadata["Current"])))
            .filter(|id| ordered.iter().any(|p| p["id"] == **id))
            .cloned()
            .unwrap_or_else(|| string(&ordered[0]["id"]).into());
        let mut model = string(&manifest["Device"]["Model"]);
        if model.is_empty() {
            model = string(&package["DeviceModel"]);
        }
        let source_id = root
            .rsplit('/')
            .next()
            .unwrap_or(root)
            .split('.')
            .next()
            .unwrap_or_default();
        let profile_name = manifest["Name"]
            .as_str()
            .filter(|name| !name.is_empty())
            .unwrap_or(name);
        let mut profile = json!({"id":Uuid::new_v4().to_string(),"name":profile_name,"source_uuid":source_id,"source_model":model,"page_id":current,"pages":ordered,"elgato_manifest":manifest,"elgato_package":package});
        if let Some(mut pinned) = pinned {
            pinned["id"] = json!("streamlux-pinned-keys");
            pinned["name"] = json!("Pinned keys");
            profile["pinned"] = pinned;
        }
        profiles.push(profile);
    }
    Ok(profiles)
}

fn sc_page(value: &Value) -> bool {
    ["keys", "dials", "touchscreens"]
        .iter()
        .any(|key| value[key].is_object())
}
fn sc_state(control: &Value) -> Value {
    let states = object(&control["states"]);
    states
        .get("0")
        .or_else(|| states.values().next())
        .cloned()
        .unwrap_or_default()
}
fn sc_actions(state: &Value) -> Vec<&Value> {
    state["actions"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|action| !string(&action["id"]).is_empty())
        .collect()
}
fn sc_action(
    action: &Value,
    ids: &BTreeMap<String, String>,
    room: &str,
    position: usize,
    dial: bool,
) -> Value {
    let identity = string(&action["id"]);
    let (plugin, name) = identity
        .strip_prefix("com_jonasthim_")
        .and_then(|id| id.split_once("::"))
        .unwrap_or(("", ""));
    let source = &action["settings"];
    let mut settings = json!({});
    let (kind, value) = match (plugin, name) {
        ("DeckNavigation", "GoToPage") => {
            let target = string(&source["page"])
                .rsplit(['/', '\\'])
                .next()
                .unwrap_or_default()
                .trim_end_matches(".json");
            ("page", ids.get(target).cloned().unwrap_or_default())
        }
        ("DeckNavigation", "GoBack") => ("page_history", String::new()),
        ("DeckNavigation", "Home") => ("page_home", String::new()),
        ("VolumeStreamDeckPlus", "VolumeUp") => ("volume", "5".into()),
        ("VolumeStreamDeckPlus", "VolumeDown") => ("volume", "-5".into()),
        ("VolumeStreamDeckPlus", "MuteMaster") => ("mute", String::new()),
        ("VolumeStreamDeckPlus", "OutputCycle") => ("audio_output_cycle", String::new()),
        ("VolumeStreamDeckPlus", "MuteMic") => {
            settings = json!({"audio_kind":"input","audio_target":"","audio_operation":"toggle"});
            ("audio_device", String::new())
        }
        ("VolumeStreamDeckPlus", "MixerDial") if dial => ("audio_mixer_channel", String::new()),
        ("VolumeStreamDeckPlus", "MixerRack") => {
            settings = json!({"mixer_include_system":true,"mixer_include_microphone":true});
            ("audio_mixer", String::new())
        }
        ("SpotifyDeck", name) => {
            settings["media_player"] = json!("spotify");
            let kind = match name {
                "PlayPause" => "play",
                "NextTrack" => "next_track",
                "PrevTrack" => "prev_track",
                "Shuffle" => "media_shuffle",
                "Repeat" => "media_repeat",
                "NowPlaying" => "media_now_playing",
                "SpotifyRack" => "media_rack",
                "SpotifyDial" if dial => {
                    let roles = ["track", "seek", "vol", "mode"];
                    let role = string(&source["role"]);
                    settings["media_dial_role"] = json!(if roles.contains(&role) {
                        role
                    } else {
                        roles[position % 4]
                    });
                    "media_dial"
                }
                _ => "unavailable",
            };
            (
                kind,
                if kind == "unavailable" {
                    identity.into()
                } else {
                    String::new()
                },
            )
        }
        ("HomeAssistantDeck", name) => {
            let kind = match name {
                "RoomKey" => "ha_room",
                "SceneKey" => "ha_scene",
                "ToggleKey" => "ha_toggle",
                "SensorKey" => "ha_sensor",
                "CycleKey" => "ha_cycle",
                "RoomDial" if dial => "ha_room_channel",
                "RoomRack" => "ha_room_channel",
                _ => "unavailable",
            };
            let target = match kind {
                "ha_room" => string(&source["area"]),
                "ha_room_channel" => room,
                "unavailable" => identity,
                _ => string(&source["entity"]),
            };
            (kind, target.into())
        }
        ("ClaudeCodeDeck", name) => {
            settings["claude_running_only"] = json!(true);
            let kind = match name {
                "ContinueKey" => "claude_continue",
                "UsageKey" => "claude_usage",
                "SessionRack" => "claude_rack",
                "SessionDial" if dial => "claude_session_channel",
                "SessionKey" => {
                    settings["claude_slot"] = json!(
                        source["slot"]
                            .as_u64()
                            .or_else(|| string(&source["slot"]).parse().ok())
                            .unwrap_or(1)
                            .clamp(1, 4)
                    );
                    "claude_session"
                }
                _ => "unavailable",
            };
            (
                kind,
                if kind == "unavailable" {
                    identity.into()
                } else {
                    String::new()
                },
            )
        }
        ("SystemDeck", name) => {
            let kind = match name {
                "Lock" => "session_lock",
                "ScreenOff" => "screen_off",
                "KeepAwake" => "keep_awake",
                "Sleep" => "session_sleep",
                "LogOut" => "session_logout",
                "Restart" => "session_restart",
                "ShutDown" => "session_shutdown",
                "LaunchApp" => "app",
                _ => "unavailable",
            };
            if kind == "app" {
                settings["focus_existing"] = json!(true);
            }
            let app = string(&source["app"]);
            let value =
                if kind == "app" && app.ends_with(".desktop") && !app.contains(['/', '\\', '\0']) {
                    app
                } else if kind == "unavailable" {
                    identity
                } else {
                    ""
                };
            (kind, value.into())
        }
        _ => ("unavailable", identity.into()),
    };
    let mut result = binding(
        kind,
        &value,
        if kind == "unavailable" { identity } else { "" },
        settings,
    );
    result["streamcontroller_source"] = action.clone();
    result
}
fn sc_event_enabled(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::String(value) => !value.is_empty(),
        Value::Array(items) => !items.is_empty(),
        Value::Object(items) => !items.is_empty(),
        Value::Number(number) => number.as_f64() != Some(0.0),
    }
}
fn sc_group(mut steps: Vec<Value>) -> Value {
    match steps.len() {
        0 => binding("empty", "", "", json!({})),
        1 => steps.remove(0),
        _ => {
            let mut result = binding("sequence", "", "", json!({}));
            result["steps"] = json!(steps);
            result
        }
    }
}
fn sc_key_actions(actions: &[&Value], ids: &BTreeMap<String, String>) -> Result<Value> {
    if actions.len() > 32 {
        return Err(invalid("StreamController key contains too many actions"));
    }
    let mut press = Vec::new();
    let mut hold = Vec::new();
    for action in actions {
        let converted = sc_action(action, ids, "", 0, false);
        let source = &action["settings"];
        if action["id"] == "com_jonasthim_SpotifyDeck::NowPlaying" {
            let event = string(&source["page-link-gesture"]);
            if matches!(event, "press" | "hold") {
                let target = string(&source["page-link"])
                    .rsplit(['/', '\\'])
                    .next()
                    .unwrap_or_default()
                    .trim_end_matches(".json");
                let link = binding(
                    "page",
                    ids.get(target).map(String::as_str).unwrap_or_default(),
                    target,
                    json!({}),
                );
                if event == "press" {
                    press.push(link);
                    continue;
                } else {
                    hold.push(link);
                }
            }
        }
        let remaps = object(&action["event-assignments"]);
        if remaps.is_empty()
            || ["Key Down", "Key Up", "Key Short Up"]
                .iter()
                .any(|key| remaps.get(*key).is_some_and(sc_event_enabled))
        {
            press.push(converted.clone());
        }
        if ["Key Hold Start", "Key Hold Stop"]
            .iter()
            .any(|key| remaps.get(*key).is_some_and(sc_event_enabled))
        {
            hold.push(converted);
        }
    }
    let power = |action: &Value| {
        matches!(
            string(&action["kind"]),
            "session_sleep" | "session_logout" | "session_restart" | "session_shutdown"
        )
    };
    if press.iter().chain(&hold).any(power) {
        if actions.len() == 1 {
            return Ok(sc_action(actions[0], ids, "", 0, false));
        }
        return Ok(binding(
            "unavailable",
            "",
            "Review combined power action",
            json!({}),
        ));
    }
    if hold.is_empty() {
        return Ok(sc_group(press));
    }
    let mut result = binding("key_gestures", "", "", json!({}));
    result["steps"] = json!([
        sc_group(press),
        binding("empty", "", "", json!({})),
        sc_group(hold)
    ]);
    Ok(result)
}
fn import_sc(
    documents: BTreeMap<String, Value>,
    mut archive: Option<&mut Archive>,
    assets: &mut Assets,
    name: &str,
) -> Result<Vec<Value>> {
    if documents.is_empty()
        || documents.len() > MAX_PAGES
        || documents.values().any(|data| !sc_page(data))
    {
        return Err(invalid("Expected StreamController page exports"));
    }
    let ids: BTreeMap<_, _> = documents
        .keys()
        .map(|name| (name.clone(), Uuid::new_v4().to_string()))
        .collect();
    let mut pages = Vec::new();
    for (name, data) in documents {
        let mut current = page(&name, &ids[&name]);
        for (address, control) in object(&data["keys"]) {
            let (x, y) = coordinate(&address.replace('x', ","))
                .ok_or_else(|| invalid("Invalid StreamController key address"))?;
            let state = sc_state(&control);
            let actions = sc_actions(&state);
            if actions.is_empty() {
                continue;
            }
            let mut item = sc_key_actions(&actions, &ids)?;
            let labels = &state["labels"];
            let label = labels["bottom"]["text"]
                .as_str()
                .filter(|s| !s.is_empty())
                .unwrap_or(string(&labels["center"]["text"]));
            if !label.is_empty() {
                item["title"] = json!(label);
            }
            let reference = string(&state["media"]["path"]);
            if let Some(archive) = archive.as_deref_mut()
                && reference.starts_with("assets/")
                && safe_path(reference)
                && archive.names.contains(reference)
            {
                item["image"] = json!(assets.image(archive.read(reference, 8 * 1024 * 1024)?)?);
            }
            item["streamcontroller_control"] = control;
            current["keys"][format!("{x},{y}")] = item;
        }
        let room = {
            let mut bindings: Vec<_> = current["keys"]
                .as_object()
                .into_iter()
                .flat_map(|map| map.values().rev())
                .collect();
            let mut room = String::new();
            while let Some(binding) = bindings.pop() {
                if binding["kind"] == "ha_room" && !string(&binding["value"]).is_empty() {
                    room = string(&binding["value"]).into();
                    break;
                }
                bindings.extend(binding["steps"].as_array().into_iter().flatten().rev());
            }
            room
        };
        let mut dials = Vec::new();
        for (index, control) in object(&data["dials"]) {
            let index = index
                .parse::<u8>()
                .ok()
                .filter(|n| *n < 100)
                .ok_or_else(|| invalid("Invalid StreamController dial index"))?;
            dials.push((index, control));
        }
        dials.sort_by_key(|(index, _)| *index);
        let mut spotify = 0;
        for (index, control) in dials {
            let state = sc_state(&control);
            let actions = sc_actions(&state);
            if actions.is_empty() {
                continue;
            }
            let mut item = if actions.len() == 1 {
                sc_action(actions[0], &ids, &room, spotify, true)
            } else {
                binding("unavailable", "", "Review combined dial actions", json!({}))
            };
            if item["kind"] == "media_dial" {
                spotify += 1;
            }
            item["streamcontroller_control"] = control;
            current["dials"][format!("{index}:press")] = item;
        }
        // Inline channels already provide live touch-strip controls. A separate
        // page exposes otherwise unassigned native racks without replacing keys.
        let dial_kinds: BTreeSet<_> = object(&current["dials"])
            .values()
            .map(|binding| string(&binding["kind"]).to_owned())
            .collect();
        let mut racks = BTreeMap::new();
        for control in object(&data["touchscreens"]).values() {
            let state = sc_state(control);
            for action in sc_actions(&state) {
                let binding = sc_action(action, &ids, &room, 0, false);
                let kind = string(&binding["kind"]);
                let inline = match kind {
                    "audio_mixer" => "audio_mixer_channel",
                    "media_rack" => "media_dial",
                    "claude_rack" => "claude_session_channel",
                    _ => continue,
                };
                if !dial_kinds.contains(kind) && !dial_kinds.contains(inline) {
                    racks.entry(kind.to_owned()).or_insert(binding);
                }
            }
        }
        current["streamcontroller_touchscreens"] = data["touchscreens"].clone();
        pages.push(current);
        if !racks.is_empty() {
            let mut extra = page(
                &format!("{name} · Native controls"),
                &Uuid::new_v4().to_string(),
            );
            for (index, binding) in racks.into_values().enumerate() {
                extra["keys"][format!("{index},0")] = binding;
            }
            pages.push(extra);
        }
    }
    if let Some(home) = pages.iter().position(|page| {
        matches!(
            string(&page["name"]).to_ascii_lowercase().as_str(),
            "home" | "default"
        )
    }) {
        let first = pages.remove(home);
        pages.insert(0, first);
    }
    Ok(vec![
        json!({"id":Uuid::new_v4().to_string(),"name":name,"page_id":pages[0]["id"],"preview_model":"Stream Deck +","pages":pages}),
    ])
}
fn sc_documents(document: Value, name: &str) -> BTreeMap<String, Value> {
    if sc_page(&document) {
        BTreeMap::from([(name.to_owned(), document)])
    } else {
        object(&document).into_iter().collect()
    }
}
fn sc_archive(archive: &mut Archive) -> Result<BTreeMap<String, Value>> {
    let manifest = if archive.names.contains("manifest.json") {
        archive.json("manifest.json")?
    } else {
        json!({})
    };
    let kind = string(&manifest["format"]);
    let mut documents = BTreeMap::new();
    if matches!(kind, "streamcontroller-page" | "streamcontroller-pages") {
        if manifest["version"] != 1 {
            return Err(invalid("Unsupported StreamController bundle version"));
        }
        let names = manifest["pages"]
            .as_array()
            .filter(|names| {
                !names.is_empty()
                    && names.len() <= MAX_PAGES
                    && (kind != "streamcontroller-page" || names.len() == 1)
            })
            .ok_or_else(|| invalid("Invalid StreamController bundle page list"))?;
        for name in names {
            let name = string(name);
            if !safe_path(name) || name.contains('/') || documents.contains_key(name) {
                return Err(invalid("Invalid StreamController page name"));
            }
            let path = if kind == "streamcontroller-page" {
                "page.json".into()
            } else {
                format!("pages/{name}.json")
            };
            documents.insert(name.to_owned(), archive.json(&path)?);
        }
    } else {
        let names: Vec<_> = archive.names.iter().cloned().collect();
        if names.len() > MAX_PAGES {
            return Err(invalid("Too many StreamController pages"));
        }
        for name in names {
            if name.contains('/') || !name.ends_with(".json") {
                return Err(invalid("Expected StreamController page backup"));
            }
            documents.insert(name.trim_end_matches(".json").into(), archive.json(&name)?);
        }
    }
    Ok(documents)
}
/// Import classic layouts, current Elgato archives and StreamController page exports.
pub fn import_profile(workspace: &mut Workspace, source: &Path) -> Result<()> {
    let ext = source
        .extension()
        .and_then(|ext| ext.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    if ext == "iic" {
        return super::import_classic(workspace, source);
    }
    let name = source
        .file_stem()
        .and_then(|name| name.to_str())
        .unwrap_or("Imported profile");
    let mut assets = Assets::default();
    let profiles = if source.is_dir() {
        let mut documents = BTreeMap::new();
        let mut total = 0u64;
        for entry in fs::read_dir(source)? {
            let entry = entry?;
            let path = entry.path();
            if entry.file_type()?.is_file() && path.extension().is_some_and(|ext| ext == "json") {
                total = total.saturating_add(entry.metadata()?.len());
                if total > 32 * 1024 * 1024 || documents.len() >= MAX_PAGES {
                    return Err(invalid("StreamController directory exceeds import limits"));
                }
                let name = path
                    .file_stem()
                    .and_then(|name| name.to_str())
                    .ok_or_else(|| invalid("Invalid page filename"))?;
                documents.insert(name.to_owned(), read_json(&path)?);
            }
        }
        import_sc(documents, None, &mut assets, name)?
    } else if matches!(ext.as_str(), "json" | "scpage") {
        // A .scpage may be a JSON export or a ZIP bundle.
        let mut signature = [0; 4];
        let mut file = File::open(source)?;
        let count = file.read(&mut signature)?;
        if count == 4 && signature == *b"PK\x03\x04" {
            let mut archive = Archive::open(source)?;
            let documents = sc_archive(&mut archive)?;
            import_sc(documents, Some(&mut archive), &mut assets, name)?
        } else {
            import_sc(
                sc_documents(read_json(source)?, name),
                None,
                &mut assets,
                name,
            )?
        }
    } else {
        let mut archive = Archive::open(source)?;
        if archive.names.contains("workspace.json") {
            return crate::backup::import_bundle(workspace, archive);
        }
        if archive.names.iter().any(|name| {
            name.to_ascii_lowercase()
                .ends_with(".sdprofile/manifest.json")
        }) {
            import_elgato(&mut archive, &mut assets, name)?
        } else {
            let documents = sc_archive(&mut archive)?;
            import_sc(documents, Some(&mut archive), &mut assets, name)?
        }
    };
    assets.persist(workspace)?;
    workspace.add_imported_profiles(profiles)
}

/// Import exactly one manifest-declared plugin profile and retain its stable source identity.
/// The existing user selection is retained until the SDK explicitly activates the profile.
pub fn import_bundled_profile(
    workspace: &mut Workspace,
    archive_path: &Path,
    source: &crate::PluginProfileSource,
    page: Option<usize>,
) -> Result<(usize, bool)> {
    if let Some(index) = workspace.bundled_profile_index(source) {
        if page.is_some_and(|page| {
            Workspace::bundled_root_page(&workspace.profiles()[index], page).is_none()
        }) {
            return Err(invalid("Requested bundled profile page does not exist"));
        }
        return Ok((index, false));
    }
    let mut archive = Archive::open(archive_path)?;
    let mut assets = Assets::default();
    let mut profiles = import_elgato(&mut archive, &mut assets, &source.name)?;
    if profiles.len() != 1 {
        return Err(invalid("A plugin bundle must contain exactly one profile"));
    }
    if page.is_some_and(|page| Workspace::bundled_root_page(&profiles[0], page).is_none()) {
        return Err(invalid("Requested bundled profile page does not exist"));
    }
    profiles[0]["plugin_source"] = source.data();
    assets.persist(workspace)?;
    let index = workspace.append_imported_profiles(profiles, "Install bundled profile")?;
    Ok((index, true))
}
