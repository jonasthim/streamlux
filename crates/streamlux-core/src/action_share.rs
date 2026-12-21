//! Share a single key or complete dial, including the folder graph it opens.
use crate::{
    ControlAddress, DialDirection, Workspace, WorkspaceError,
    backup::{self, ARCHIVE_LIMIT, ASSET_COUNT},
    profile_import::{Archive, Assets, MANIFEST_LIMIT, import_elgato},
    workspace::{has_dial, walk_page_bindings},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::File,
    io::Read,
    path::Path,
};
use uuid::Uuid;

type Result<T> = std::result::Result<T, WorkspaceError>;
const FORMAT: &str = "streamlux-action";
const MODES: [&str; 3] = ["press", "cw", "ccw"];
const MAX_PAGES: usize = 512;
fn invalid(message: &'static str) -> WorkspaceError {
    WorkspaceError::Invalid(message)
}
fn uid() -> String {
    Uuid::new_v4().to_string()
}
fn empty_page(id: &str, name: &str) -> Value {
    json!({"id":id,"name":name,"parent":"","keys":{},"dials":{},"dial_stacks":{}})
}
fn occupied(binding: &Value) -> bool {
    binding["kind"]
        .as_str()
        .is_some_and(|kind| kind != "empty" && !kind.is_empty())
}

/// The stored form uses coordinate zero for portability and preserves raw binding fields.
#[derive(Clone, Debug)]
pub(crate) struct Control {
    pub(crate) data: Value,
    dial: bool,
}
impl Control {
    pub(crate) fn read(page: &Value, address: ControlAddress) -> Option<Self> {
        let mut data = empty_page("", "");
        match address {
            ControlAddress::Key { .. } => {
                let (_, key) = address.location();
                let binding = page["keys"].get(key)?;
                data["keys"]["0,0"] = binding.clone();
            }
            ControlAddress::Dial { index, .. } => {
                if !has_dial(page, index) {
                    return None;
                }
                if let Some(stack) = page["dial_stacks"].get(index.to_string()) {
                    data["dial_stacks"]["0"] = stack.clone();
                } else {
                    for mode in MODES {
                        if let Some(binding) = page["dials"].get(format!("{index}:{mode}")) {
                            data["dials"][format!("0:{mode}")] = binding.clone();
                        }
                    }
                }
            }
            ControlAddress::Infobar => return None,
        }
        Some(Self {
            data,
            dial: matches!(address, ControlAddress::Dial { .. }),
        })
    }
    pub(crate) fn occupied(&self) -> bool {
        if self.dial {
            self.data["dial_stacks"].get("0").is_some()
                || self.data["dials"]
                    .as_object()
                    .is_some_and(|map| map.values().any(occupied))
        } else {
            occupied(&self.data["keys"]["0,0"])
        }
    }
    pub(crate) fn accepts(&self, address: ControlAddress) -> bool {
        matches!(
            (self.dial, address),
            (true, ControlAddress::Dial { .. }) | (false, ControlAddress::Key { .. })
        )
    }
    pub(crate) fn clear(page: &mut Value, address: ControlAddress) {
        match address {
            ControlAddress::Key { .. } => {
                if let Some(keys) = page.get_mut("keys").and_then(Value::as_object_mut) {
                    keys.remove(&address.location().1);
                }
            }
            ControlAddress::Dial { index, .. } => {
                if let Some(dials) = page.get_mut("dials").and_then(Value::as_object_mut) {
                    for mode in MODES {
                        dials.remove(&format!("{index}:{mode}"));
                    }
                }
                if let Some(stacks) = page.get_mut("dial_stacks").and_then(Value::as_object_mut) {
                    stacks.remove(&index.to_string());
                }
            }
            ControlAddress::Infobar => {}
        }
    }
    pub(crate) fn write(&self, page: &mut Value, address: ControlAddress) {
        debug_assert!(self.accepts(address));
        Self::clear(page, address);
        if !page.is_object() {
            *page = json!({});
        }
        match address {
            ControlAddress::Key { .. } => {
                if !page["keys"].is_object() {
                    page["keys"] = json!({});
                }
                page["keys"][address.location().1] = self.data["keys"]["0,0"].clone();
            }
            ControlAddress::Dial { index, .. } => {
                if let Some(stack) = self.data["dial_stacks"].get("0") {
                    if !page["dial_stacks"].is_object() {
                        page["dial_stacks"] = json!({});
                    }
                    page["dial_stacks"][index.to_string()] = stack.clone();
                } else {
                    if !page["dials"].is_object() {
                        page["dials"] = json!({});
                    }
                    for mode in MODES {
                        if let Some(binding) = self.data["dials"].get(format!("0:{mode}")) {
                            page["dials"][format!("{index}:{mode}")] = binding.clone();
                        }
                    }
                }
            }
            ControlAddress::Infobar => unreachable!(),
        }
    }
    pub(crate) fn links(&self) -> BTreeSet<String> {
        let mut data = self.data.clone();
        let mut links = BTreeSet::new();
        walk_page_bindings(&mut data, &mut |binding| {
            if binding["kind"] == "page"
                && let Some(target) = binding["value"].as_str()
            {
                links.insert(target.to_owned());
            }
        });
        links
    }
}

fn visible_control(profile: &Value, page: &Value, address: ControlAddress) -> Option<Control> {
    Control::read(page, address).or_else(|| {
        let control = Control::read(&profile["pinned"], address)?;
        let key = &control.data["keys"]["0,0"];
        if key["kind"] == "page" && key["value"] == page["id"] {
            return None;
        }
        Some(control)
    })
}

/// Copy reachable folders once, including cycles or several links to the same folder.
fn linked_pages(source: &Value, source_id: &str, root: Value) -> Result<Vec<Value>> {
    let source_pages = source["pages"]
        .as_array()
        .ok_or_else(|| invalid("Invalid shared-action pages"))?;
    let mut folders = BTreeMap::new();
    for page in source_pages {
        let id = page["id"]
            .as_str()
            .ok_or_else(|| invalid("Invalid shared-action page identity"))?;
        if id != source_id
            && !page["parent"].as_str().unwrap_or_default().is_empty()
            && folders.insert(id, page).is_some()
        {
            return Err(invalid("Duplicate shared folder identity"));
        }
    }
    let mut ids = BTreeMap::from([(
        source_id.to_owned(),
        root["id"].as_str().expect("root identity").to_owned(),
    )]);
    let mut pages = vec![root];
    let mut index = 0;
    while index < pages.len() {
        let parent = pages[index]["id"].clone();
        let mut children = Vec::new();
        walk_page_bindings(&mut pages[index], &mut |binding| {
            if binding["kind"] != "page" {
                return;
            }
            let target = binding["value"].as_str().unwrap_or_default();
            if let Some(id) = ids.get(target) {
                binding["value"] = json!(id);
            } else if let Some(folder) = folders.get(target) {
                let id = uid();
                ids.insert(target.to_owned(), id.clone());
                let mut child = (*folder).clone();
                child["id"] = json!(id);
                child["parent"] = parent.clone();
                binding["value"] = json!(id);
                children.push(child);
            }
        });
        pages.extend(children);
        if pages.len() > MAX_PAGES {
            return Err(invalid("Shared action has too many linked pages"));
        }
        index += 1;
    }
    Ok(pages)
}

/// A reusable, self-contained selection of one control and its reachable folders.
#[derive(Clone, Debug)]
pub struct ActionClip {
    pub(crate) profile: Value,
    address: ControlAddress,
}
impl ActionClip {
    pub fn capture(workspace: &Workspace, address: ControlAddress) -> Result<Self> {
        let profile = workspace.current_profile();
        let page = workspace.current_page();
        let control = visible_control(profile, page, address)
            .filter(Control::occupied)
            .ok_or_else(|| invalid("Assign an action before sharing this control"))?;
        Self::from_control(profile, page, &control)
    }
    fn from_control(profile: &Value, page: &Value, control: &Control) -> Result<Self> {
        if let Some(stack) = control.data["dial_stacks"].get("0") {
            let info = crate::DialStackInfo::from_data(stack)
                .ok_or_else(|| invalid("Invalid shared dial stack"))?;
            if stack["routed"] == true && stack["wheel"] == true
                || stack["layers"]
                    .as_array()
                    .expect("validated layers")
                    .iter()
                    .any(|layer| {
                        layer
                            .as_object()
                            .expect("validated layer")
                            .keys()
                            .any(|mode| {
                                !MODES.contains(&mode.as_str())
                                    || info.kind == crate::DialStackKind::Wheel && mode != "press"
                            })
                    })
            {
                return Err(invalid("Invalid shared dial layer"));
            }
        }
        let id = uid();
        let address = if control.dial {
            ControlAddress::Dial {
                index: 0,
                direction: DialDirection::Press,
            }
        } else {
            ControlAddress::Key { column: 0, row: 0 }
        };
        let mut root = empty_page(&id, "Shared action");
        control.write(&mut root, address);
        let source = page["id"]
            .as_str()
            .ok_or_else(|| invalid("Invalid action source page"))?;
        let pages = linked_pages(profile, source, root)?;
        Ok(Self {
            profile: json!({"id":uid(),"name":"Shared action","page_id":id,"pages":pages}),
            address,
        })
    }
    pub fn accepts(&self, address: ControlAddress) -> bool {
        matches!(
            (self.address, address),
            (ControlAddress::Dial { .. }, ControlAddress::Dial { .. })
                | (ControlAddress::Key { .. }, ControlAddress::Key { .. })
        )
    }
    fn from_profiles(profiles: &[Value]) -> Result<Self> {
        let [profile] = profiles else {
            return Err(invalid("Expected one shared-action profile"));
        };
        let pages = profile["pages"]
            .as_array()
            .ok_or_else(|| invalid("Invalid action profile pages"))?;
        let mut selected = None;
        for page in pages
            .iter()
            .filter(|page| page["parent"].as_str().unwrap_or_default().is_empty())
        {
            if page["infobar"].is_object() || profile["pinned"]["infobar"].is_object() {
                return Err(invalid("Select an action archive for a key or a dial"));
            }
            let mut keys = BTreeSet::new();
            let mut dials = BTreeSet::new();
            for source in [page, &profile["pinned"]] {
                if let Some(items) = source["keys"].as_object() {
                    keys.extend(items.keys());
                }
                if let Some(items) = source["dials"].as_object() {
                    for key in items.keys() {
                        let (index, mode) = key
                            .split_once(':')
                            .ok_or_else(|| invalid("Invalid shared dial address"))?;
                        if !MODES.contains(&mode) {
                            return Err(invalid("Invalid shared dial trigger"));
                        }
                        dials.insert(index.to_owned());
                    }
                }
                if let Some(items) = source["dial_stacks"].as_object() {
                    dials.extend(items.keys().cloned());
                }
            }
            let addresses = keys
                .into_iter()
                .map(|key| -> Result<ControlAddress> {
                    let (x, y) = key
                        .split_once(',')
                        .ok_or_else(|| invalid("Invalid shared key address"))?;
                    let column = x
                        .parse::<u8>()
                        .map_err(|_| invalid("Invalid shared key address"))?;
                    let row = y
                        .parse::<u8>()
                        .map_err(|_| invalid("Invalid shared key address"))?;
                    if key != &format!("{column},{row}") {
                        return Err(invalid("Invalid shared key address"));
                    }
                    Ok(ControlAddress::Key { column, row })
                })
                .chain(dials.into_iter().map(|index| {
                    let slot = index
                        .parse::<u8>()
                        .map_err(|_| invalid("Invalid shared dial address"))?;
                    if slot.to_string() != index {
                        return Err(invalid("Invalid shared dial address"));
                    }
                    Ok(ControlAddress::Dial {
                        index: slot,
                        direction: DialDirection::Press,
                    })
                }));
            for address in addresses {
                if let Some(control) =
                    visible_control(profile, page, address?).filter(Control::occupied)
                {
                    if selected.is_some() {
                        return Err(invalid("Expected exactly one shared key or dial"));
                    }
                    selected = Some((page, control));
                }
            }
        }
        let (page, control) = selected.ok_or_else(|| invalid("No shared key or dial found"))?;
        Self::from_control(profile, page, &control)
    }
    fn placement(
        &self,
        workspace: &Workspace,
        address: ControlAddress,
    ) -> Result<(Control, Vec<Value>)> {
        workspace.validate_control_target(address)?;
        if !self.accepts(address) {
            return Err(invalid("This share belongs on a different control type"));
        }
        let source = &self.profile["pages"][0];
        let control =
            Control::read(source, self.address).ok_or_else(|| invalid("Missing shared control"))?;
        let current = workspace.current_page();
        let id = current["id"].as_str().expect("validated page");
        let mut root = empty_page(id, "Shared action");
        control.write(&mut root, address);
        let mut pages = linked_pages(
            &self.profile,
            source["id"].as_str().expect("clip identity"),
            root,
        )?;
        let root = pages.remove(0);
        let control =
            Control::read(&root, address).ok_or_else(|| invalid("Missing shared control"))?;
        Ok((control, pages))
    }
    pub fn paste(&self, workspace: &mut Workspace, address: ControlAddress) -> Result<usize> {
        let (control, folders) = self.placement(workspace, address)?;
        workspace.place_shared_control(address, &control, folders)
    }
}

fn embed_audio(profile: &mut Value) -> Result<BTreeMap<String, Vec<u8>>> {
    let mut staged = BTreeMap::new();
    let mut known = BTreeMap::new();
    let mut total = 0;
    let mut result = Ok(());
    for page in profile["pages"].as_array_mut().expect("clip pages") {
        walk_page_bindings(page, &mut |binding| {
            if result.is_err()
                || binding["settings"]["sound_asset"]
                    .as_str()
                    .is_some_and(|value| !value.is_empty())
            {
                return;
            }
            let timer =
                binding["kind"] == "countdown" && binding["settings"]["timer_alarm"] == "custom";
            let value = if timer {
                &binding["settings"]["timer_file"]
            } else if binding["kind"] == "sound" {
                &binding["value"]
            } else {
                return;
            };
            let Some(value) = value.as_str().filter(|value| !value.is_empty()) else {
                return;
            };
            let expanded = if let Some(rest) = value.strip_prefix("~/") {
                std::env::var_os("HOME")
                    .map(|home| Path::new(&home).join(rest))
                    .unwrap_or_else(|| Path::new(value).to_path_buf())
            } else {
                Path::new(value).to_path_buf()
            };
            let path = expanded.as_path();
            let extension = path
                .extension()
                .and_then(|ext| ext.to_str())
                .unwrap_or_default()
                .to_ascii_lowercase();
            if !path.is_absolute()
                || !path.is_file()
                || !["wav", "flac", "mp3", "m4a", "ogg", "opus", "aiff", "aif"]
                    .contains(&extension.as_str())
            {
                return;
            }
            result = (|| -> Result<()> {
                let name = if let Some(name) = known.get(path) {
                    String::clone(name)
                } else {
                    let mut data = Vec::new();
                    File::open(path)?
                        .take(32 * 1024 * 1024 + 1)
                        .read_to_end(&mut data)?;
                    if data.is_empty() || data.len() > 32 * 1024 * 1024 {
                        return Err(invalid("Audio clip exceeds sharing limits"));
                    }
                    let name = format!("{:x}.{extension}", Sha256::digest(&data));
                    let reference = format!("sounds/{name}");
                    if !staged.contains_key(&reference) {
                        total += data.len() as u64;
                        if total > ARCHIVE_LIMIT || staged.len() >= ASSET_COUNT {
                            return Err(invalid("Shared audio exceeds archive limits"));
                        }
                        staged.insert(reference, data);
                    }
                    known.insert(path.to_path_buf(), name.clone());
                    name
                };
                if !binding["settings"].is_object() {
                    binding["settings"] = json!({});
                }
                binding["settings"]["sound_asset"] = json!(name);
                if timer {
                    binding["settings"]["timer_file"] = json!("");
                } else {
                    binding["value"] = json!("");
                }
                Ok(())
            })();
        });
    }
    result?;
    Ok(staged)
}

// The v1 reader rejects unknown binding keys. Keep Rust-specific source records
// in an optional workspace-level extension which the previous reader ignores.
const V1_BINDING_FIELDS: &[&str] = &[
    "kind",
    "title",
    "value",
    "image",
    "settings",
    "show_title",
    "steps",
    "resources",
    "folder_exit_ms",
    "plugin_source",
    "dial_keypad",
    "multi_state",
    "title_style",
    "plugin_alternate",
    "plugin_initial_state",
];
fn extract_native_fields(profile: &mut Value) -> Value {
    let mut fields = serde_json::Map::new();
    let mut ordinal = 0usize;
    for page in profile["pages"].as_array_mut().expect("clip pages") {
        walk_page_bindings(page, &mut |binding| {
            let object = binding.as_object_mut().expect("binding object");
            let names: Vec<_> = object
                .keys()
                .filter(|name| !V1_BINDING_FIELDS.contains(&name.as_str()))
                .cloned()
                .collect();
            if !names.is_empty() {
                let extra: serde_json::Map<_, _> = names
                    .into_iter()
                    .filter_map(|name| object.remove(&name).map(|value| (name, value)))
                    .collect();
                fields.insert(ordinal.to_string(), Value::Object(extra));
            }
            ordinal += 1;
        });
    }
    Value::Object(fields)
}
fn restore_native_fields(profiles: &mut [Value], fields: &Value) -> Result<()> {
    if fields.is_null() {
        return Ok(());
    }
    let [profile] = profiles else {
        return Err(invalid("Invalid native action extensions"));
    };
    let mut fields = fields
        .as_object()
        .ok_or_else(|| invalid("Invalid native action extensions"))?
        .clone();
    let mut ordinal = 0usize;
    let mut valid = true;
    for page in profile["pages"]
        .as_array_mut()
        .ok_or_else(|| invalid("Invalid shared action pages"))?
    {
        walk_page_bindings(page, &mut |binding| {
            if let Some(extra) = fields.remove(&ordinal.to_string()) {
                let object = binding.as_object_mut().expect("binding object");
                if let Some(extra) = extra.as_object().filter(|extra| {
                    extra.keys().all(|key| {
                        !V1_BINDING_FIELDS.contains(&key.as_str()) && !object.contains_key(key)
                    })
                }) {
                    object.extend(extra.clone());
                } else {
                    valid = false;
                }
            }
            ordinal += 1;
        });
    }
    if !valid || !fields.is_empty() {
        return Err(invalid("Invalid native action extension fields"));
    }
    Ok(())
}

pub fn has_shareable_control(workspace: &Workspace, address: ControlAddress) -> bool {
    visible_control(
        workspace.current_profile(),
        workspace.current_page(),
        address,
    )
    .is_some_and(|control| control.occupied())
}
pub fn export_action(workspace: &Workspace, address: ControlAddress, path: &Path) -> Result<()> {
    if !path
        .extension()
        .and_then(|ext| ext.to_str())
        .is_some_and(|ext| ext.eq_ignore_ascii_case("streamlux-action"))
    {
        return Err(invalid("Choose a .streamlux-action export filename"));
    }
    let mut clip = ActionClip::capture(workspace, address)?;
    let staged = embed_audio(&mut clip.profile)?;
    let fields = extract_native_fields(&mut clip.profile);
    backup::write_backup(
        workspace,
        path,
        json!({"version":1,"profile_id":clip.profile["id"],"brightness":workspace.brightness(),"profiles":[clip.profile],"streamlux_action_fields":fields,"plugin_settings":{},"undo":[],"redo":[]}),
        FORMAT,
        false,
        &staged,
    )
}
pub fn import_action(
    workspace: &mut Workspace,
    address: ControlAddress,
    path: &Path,
) -> Result<usize> {
    let mut archive = Archive::open(path)?;
    let (profiles, assets) = if path
        .extension()
        .and_then(|ext| ext.to_str())
        .is_some_and(|ext| ext.eq_ignore_ascii_case("streamdeckaction"))
    {
        if archive.total > ARCHIVE_LIMIT || archive.names.len() > ASSET_COUNT {
            return Err(invalid("Elgato action archive exceeds limits"));
        }
        let metadata: Value =
            serde_json::from_slice(&archive.read("package.json", MANIFEST_LIMIT)?)?;
        if metadata["FormatVersion"].as_u64() != Some(1) {
            return Err(invalid("Expected Elgato action FormatVersion 1"));
        }
        let mut assets = Assets::default();
        let profiles = import_elgato(&mut archive, &mut assets, "Shared action")?;
        (profiles, assets)
    } else {
        let (data, assets) = backup::read_backup(archive, FORMAT)?;
        let mut profiles = data["profiles"]
            .as_array()
            .expect("validated profiles")
            .clone();
        restore_native_fields(&mut profiles, &data["streamlux_action_fields"])?;
        (profiles, assets)
    };
    let clip = ActionClip::from_profiles(&profiles)?;
    let (control, folders) = clip.placement(workspace, address)?;
    assets.persist(workspace)?;
    workspace.place_shared_control(address, &control, folders)
}
