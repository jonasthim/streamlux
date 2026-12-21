//! The Qt layout format used by Stream Deck 1.0.0.708.

use crate::{Workspace, WorkspaceError};
use image::{ImageFormat, ImageReader};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::{Cursor, Read, Write},
    path::Path,
};
use uuid::Uuid;

const MAX_LAYOUT: usize = 16 * 1024 * 1024;
const MAX_IMAGE: usize = 8 * 1024 * 1024;
const MAX_STRING: usize = 65_536;
const PNG: &[u8] = b"\x89PNG\r\n\x1a\n";
type Result<T> = std::result::Result<T, WorkspaceError>;

struct Reader<'a> {
    bytes: &'a [u8],
    offset: usize,
    variants: usize,
    images: BTreeMap<String, Vec<u8>>,
}

impl<'a> Reader<'a> {
    fn take(&mut self, length: usize) -> Result<&'a [u8]> {
        let end = self
            .offset
            .checked_add(length)
            .filter(|end| *end <= self.bytes.len())
            .ok_or(WorkspaceError::Invalid("Original layout is truncated"))?;
        let value = &self.bytes[self.offset..end];
        self.offset = end;
        Ok(value)
    }

    fn uint(&mut self) -> Result<u32> {
        Ok(u32::from_be_bytes(self.take(4)?.try_into().unwrap()))
    }

    fn count(&mut self) -> Result<u32> {
        let count = self.uint()?;
        if count > 1024 {
            return Err(WorkspaceError::Invalid("Too many original layout settings"));
        }
        Ok(count)
    }

    fn string(&mut self, limit: usize) -> Result<String> {
        let size = self.uint()?;
        if size == u32::MAX {
            return Ok(String::new());
        }
        if size as usize > limit || size % 2 != 0 {
            return Err(WorkspaceError::Invalid("Invalid original layout text size"));
        }
        let units: Vec<_> = self
            .take(size as usize)?
            .as_chunks::<2>()
            .0
            .iter()
            .map(|pair| u16::from_be_bytes([pair[0], pair[1]]))
            .collect();
        String::from_utf16(&units)
            .map_err(|_| WorkspaceError::Invalid("Invalid original layout text"))
    }

    fn map(&mut self, depth: usize) -> Result<Value> {
        let mut map = Map::new();
        for _ in 0..self.count()? {
            let key = self.string(MAX_STRING)?;
            let limit = if key == "msg" { 512 * 1024 } else { MAX_STRING };
            let value = self.variant(depth, limit)?;
            if map.insert(key, value).is_some() {
                return Err(WorkspaceError::Invalid("Duplicate original layout setting"));
            }
        }
        Ok(Value::Object(map))
    }

    fn variant(&mut self, depth: usize, limit: usize) -> Result<Value> {
        self.variants += 1;
        if depth > 48 || self.variants > 65_536 {
            return Err(WorkspaceError::Invalid("Original layout is too complex"));
        }
        let kind = self.uint()?;
        if self.take(1)?[0] > 1 {
            return Err(WorkspaceError::Invalid("Invalid original layout setting"));
        }
        Ok(match kind {
            0 => Value::Null,
            1 => json!(self.take(1)?[0] != 0),
            2 => json!(i32::from_be_bytes(self.take(4)?.try_into().unwrap())),
            3 => json!(self.uint()?),
            4 => json!(i64::from_be_bytes(self.take(8)?.try_into().unwrap())),
            8 | 28 => self.map(depth + 1)?,
            10 => json!(self.string(limit)?),
            64 => self.font()?,
            65 => json!(self.pixmap()?),
            67 => {
                let color = self.take(11)?;
                if color[0] == 1 {
                    json!(format!("#{:02x}{:02x}{:02x}", color[3], color[5], color[7]))
                } else {
                    Value::Null
                }
            }
            _ => {
                return Err(WorkspaceError::Invalid(
                    "Unsupported original Qt setting type",
                ));
            }
        })
    }

    fn font(&mut self) -> Result<Value> {
        let family = self.string(MAX_STRING)?;
        self.string(MAX_STRING)?;
        let points = f64::from_be_bytes(self.take(8)?.try_into().unwrap());
        let pixels = i32::from_be_bytes(self.take(4)?.try_into().unwrap());
        self.take(4)?;
        let flags = self.take(2)?;
        self.take(13)?;
        let size = if pixels > 0 {
            pixels
        } else {
            points.round_ties_even() as i32
        };
        let style = match (flags[0] >= 63, flags[1] & 1 != 0) {
            (false, false) => "Regular",
            (false, true) => "Italic",
            (true, false) => "Bold",
            (true, true) => "Bold Italic",
        };
        Ok(json!({"family":family,"size":size,"font_style":style,"underline": flags[1] & 2 != 0}))
    }

    fn pixmap(&mut self) -> Result<String> {
        let marker = self.uint()?;
        if marker == 0 {
            return Ok(String::new());
        }
        let start = self.offset;
        if marker != 1 || self.take(8)? != PNG || self.uint()? != 13 || self.take(4)? != b"IHDR" {
            return Err(WorkspaceError::Invalid("Invalid original layout image"));
        }
        let width = self.uint()?;
        let height = self.uint()?;
        if !(1..=4096).contains(&width) || !(1..=4096).contains(&height) {
            return Err(WorkspaceError::Invalid(
                "Invalid original layout image dimensions",
            ));
        }
        self.take(9)?;
        loop {
            let length = self.uint()? as usize;
            let tag = self.take(4)?;
            if length > MAX_IMAGE || self.offset - start + length + 4 > MAX_IMAGE {
                return Err(WorkspaceError::Invalid(
                    "Original layout image is too large",
                ));
            }
            self.take(length + 4)?;
            if tag == b"IEND" && length == 0 {
                break;
            }
        }
        let mut decoder = ImageReader::with_format(
            Cursor::new(&self.bytes[start..self.offset]),
            ImageFormat::Png,
        );
        let mut limits = image::Limits::default();
        limits.max_image_width = Some(4096);
        limits.max_image_height = Some(4096);
        limits.max_alloc = Some(80 * 1024 * 1024);
        decoder.limits(limits);
        let image = decoder
            .decode()
            .map_err(|_| WorkspaceError::Invalid("Damaged original layout image"))?;
        let mut encoded = Cursor::new(Vec::new());
        image
            .thumbnail(512, 512)
            .write_to(&mut encoded, ImageFormat::Png)
            .map_err(|_| WorkspaceError::Invalid("Cannot encode original layout image"))?;
        let bytes = encoded.into_inner();
        let name = format!("{:x}.png", Sha256::digest(&bytes));
        self.images.insert(name.clone(), bytes);
        Ok(name)
    }

    fn layout(&mut self) -> Result<Value> {
        let count = self.count()?;
        let mut map = Map::new();
        let mut checksum_span = None;
        for _ in 0..count {
            let start = self.offset;
            let key = self.string(MAX_STRING)?;
            let value = self.variant(1, MAX_STRING)?;
            if key == "CHKSUM_TAG" {
                checksum_span = Some((start, self.offset));
            }
            if map.insert(key, value).is_some() {
                return Err(WorkspaceError::Invalid("Duplicate original layout setting"));
            }
        }
        let (start, end) =
            checksum_span.ok_or(WorkspaceError::Invalid("Missing original layout checksum"))?;
        if self.offset != self.bytes.len() {
            return Err(WorkspaceError::Invalid("Unexpected original layout data"));
        }
        let checksum = (count - 1)
            .to_be_bytes()
            .into_iter()
            .map(i32::from)
            .chain(
                self.bytes[4..start]
                    .iter()
                    .chain(&self.bytes[end..])
                    .map(|byte| i32::from(*byte as i8)),
            )
            .fold(0xbb, |sum, byte| sum ^ byte);
        if map["CHKSUM_TAG"].as_i64() != Some(i64::from(checksum)) {
            return Err(WorkspaceError::Invalid(
                "Original layout checksum does not match",
            ));
        }
        if map.get("SettingsVersion").and_then(Value::as_str) != Some("1.0.0.708") {
            return Err(WorkspaceError::Invalid(
                "Choose a layout from Stream Deck 1.0.0.708",
            ));
        }
        let model = map.remove("KeyItemModel").unwrap_or(Value::Null);
        let key_count = model["KeyCnt"]
            .as_u64()
            .filter(|count| *count <= 15)
            .ok_or(WorkspaceError::Invalid("Invalid original layout key count"))?;
        if model
            .as_object()
            .unwrap()
            .keys()
            .filter(|name| name.starts_with("keyMap_"))
            .count()
            > key_count as usize
        {
            return Err(WorkspaceError::Invalid(
                "Original layout has excess key records",
            ));
        }
        Ok(model)
    }
}

fn text(value: &Value) -> &str {
    value.as_str().unwrap_or_default()
}

fn page(
    name: &str,
    parent: &str,
    model: &Value,
    prefix: &str,
    pages: &mut Vec<Value>,
) -> Result<String> {
    if pages.len() >= 512 {
        return Err(WorkspaceError::Invalid("Too many original layout folders"));
    }
    let id = Uuid::new_v4().to_string();
    let page_index = pages.len();
    pages.push(json!({"id":id,"name":name,"parent":parent,"keys":{},"dials":{},"dial_stacks":{}}));
    let mut keys = Map::new();
    let mut occupied = [false; 15];
    let records = model
        .as_object()
        .ok_or(WorkspaceError::Invalid("Invalid original layout page"))?;
    for (name, record) in records {
        if !name.starts_with(prefix) {
            continue;
        }
        let index = record["keyIdx"]
            .as_u64()
            .filter(|index| *index < 15)
            .ok_or(WorkspaceError::Invalid("Invalid original key index"))?
            as usize;
        if std::mem::replace(&mut occupied[index], true) {
            return Err(WorkspaceError::Invalid("Duplicate original key position"));
        }
        let slot = record["cfIdx"]
            .as_u64()
            .filter(|slot| *slot < 2)
            .ok_or(WorkspaceError::Invalid("Invalid original key state"))?;
        let action = record["actionTypeString"]
            .as_str()
            .ok_or(WorkspaceError::Invalid("Invalid original key action"))?;
        if matches!(action, "" | "KAT_NONE" | "KAT_EMPTY") {
            continue;
        }
        let face = &record[format!("keyRenderMap_{slot}")];
        let config = &record[format!("keyActionMap_{slot}")];
        if !(face.is_null() || face.is_object()) || !(config.is_null() || config.is_object()) {
            return Err(WorkspaceError::Invalid(
                "Invalid original key face or configuration",
            ));
        }
        let mut title = text(&face["text"]).to_owned();
        let mut value = String::new();
        let mut settings = json!({});
        let kind = match action {
            "KAT_FOLDER" => {
                if title.is_empty() {
                    title = format!("Folder at key {}", index + 1);
                }
                value = page(&title, &id, config, "childMap_", pages)?;
                "page"
            }
            "KAT_LINK_BUTTON" if !parent.is_empty() => "back",
            "KAT_OPEN_WEBSITE"
                if text(&config["path"]).starts_with("https://")
                    || text(&config["path"]).starts_with("http://") =>
            {
                value = text(&config["path"]).into();
                "url"
            }
            "KAT_EXE_APP_FILE" => {
                let path = text(&config["path"]);
                settings = json!({"path":path});
                let lower = path.to_ascii_lowercase();
                if [".exe", ".lnk", ".bat", ".cmd"]
                    .iter()
                    .any(|suffix| lower.ends_with(suffix))
                {
                    "app"
                } else {
                    "file"
                }
            }
            "KAT_HOTKEY" => {
                if let Some(shortcut) = crate::keyboard::classic_shortcut(config)
                    .filter(|shortcut| !shortcut.is_empty())
                {
                    value = shortcut;
                    "hotkey"
                } else {
                    "unavailable"
                }
            }
            "KAT_HOTKEY_TOGGLE" => {
                settings["shortcut_next"] = json!(slot);
                "hotkey_switch"
            }
            "KAT_MACROKEY" => {
                if let Some(events) = crate::keyboard::classic_macro(config) {
                    settings["macro_events"] = events;
                    let other = &record[format!("keyActionMap_{}", 1 - slot)];
                    if let Some(alternate) = crate::keyboard::classic_macro(other) {
                        settings["macro_alternate_events"] = alternate;
                        settings["macro_original_slot"] = json!(slot);
                    }
                    "key_macro"
                } else {
                    "unavailable"
                }
            }
            "KAT_PAST_STRING"
                if config["msg"]
                    .as_str()
                    .is_some_and(|msg| !msg.contains('\0')) =>
            {
                value = text(&config["msg"]).into();
                "paste_text"
            }
            "KAT_MULTIMEDIA" => match config["actionIdx"].as_i64() {
                Some(0) => "prev_track",
                Some(1) => "play",
                Some(2) => "next_track",
                Some(3) => "media_stop",
                Some(4) => "mute",
                Some(5) => {
                    value = "5".into();
                    "volume"
                }
                Some(6) => {
                    value = "-5".into();
                    "volume"
                }
                _ => "unavailable",
            },
            _ => "unavailable",
        };
        if kind == "unavailable" {
            if title.is_empty() {
                title = action.trim_start_matches("KAT_").replace('_', " ");
            }
            value = action.into();
            settings["classic_record"] = record.clone();
        }
        let mut style = face["textFont"].as_object().cloned().unwrap_or_default();
        if face["textColor"].is_string() {
            style.insert("color".into(), face["textColor"].clone());
        }
        if let Some(alignment) = face["textAlign"].as_u64() {
            let position = match alignment & 0x1e0 {
                0x20 => Some("top"),
                0x80 => Some("middle"),
                0x40 => Some("bottom"),
                _ => None,
            };
            if let Some(position) = position {
                style.insert("position".into(), json!(position));
            }
        }
        let mut binding = json!({"kind":kind,"title":title,"value":value,"image":text(&face["userImg"]),"show_title":true,"settings":settings,"title_style":style});
        if kind == "hotkey_switch" {
            let mut steps = Vec::new();
            for index in 0..2 {
                let face = &record[format!("keyRenderMap_{index}")];
                let config = &record[format!("keyActionMap_{index}")];
                let shortcut = crate::keyboard::classic_shortcut(config).unwrap_or_default();
                steps.push(json!({"kind":"hotkey","value":shortcut,"title":text(&face["text"]),"image":text(&face["userImg"]),"show_title":true}));
            }
            binding["steps"] = json!(steps);
        }
        keys.insert(format!("{},{}", index % 5, index / 5), binding);
    }
    pages[page_index]["keys"] = json!(keys);
    Ok(id)
}

pub fn import_classic(workspace: &mut Workspace, source: &Path) -> Result<()> {
    let mut bytes = Vec::new();
    File::open(source)?
        .take((MAX_LAYOUT + 1) as u64)
        .read_to_end(&mut bytes)?;
    if bytes.len() > MAX_LAYOUT {
        return Err(WorkspaceError::Invalid("Original layout exceeds 16 MB"));
    }
    let mut reader = Reader {
        bytes: &bytes,
        offset: 0,
        variants: 0,
        images: BTreeMap::new(),
    };
    let model = reader.layout()?;
    let mut pages = Vec::new();
    let home = page("Home", "", &model, "keyMap_", &mut pages)?;
    let name = source
        .file_stem()
        .and_then(|name| name.to_str())
        .unwrap_or("Imported Stream Deck");
    let profile = json!({"id":Uuid::new_v4().to_string(),"name":name,"source_model":"20GAA9901","preview_model":"Stream Deck (2017)","page_id":home,"pages":pages});
    if !reader.images.is_empty() {
        let directory = workspace
            .path()
            .parent()
            .unwrap_or(Path::new("."))
            .join("images");
        fs::create_dir_all(&directory)?;
        for (name, bytes) in reader.images {
            let mut file = tempfile::NamedTempFile::new_in(&directory)?;
            file.write_all(&bytes)?;
            file.persist(directory.join(name))
                .map_err(|error| error.error)?;
        }
    }
    workspace.add_imported_profile(profile)
}
