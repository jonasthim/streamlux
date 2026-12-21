//! The version-one Streamlux backup and profile bundle archive format.
use crate::{
    Workspace, WorkspaceError,
    profile_import::{Archive, Assets, safe_path},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File},
    io::{Cursor, Read, Write},
    path::{Path, PathBuf},
};
use uuid::Uuid;
use zip::{ZipWriter, write::SimpleFileOptions};

type Result<T> = std::result::Result<T, WorkspaceError>;
const WORKSPACE: &str = "streamlux-workspace";
const PROFILES: &str = "streamlux-profiles";
const MANIFEST_LIMIT: u64 = 8 * 1024 * 1024;
const HISTORY_LIMIT: u64 = 24 * 1024 * 1024;
const ARCHIVE_LIMIT: u64 = 128 * 1024 * 1024;
const ASSET_COUNT: usize = 2048;
fn invalid(message: &'static str) -> WorkspaceError {
    WorkspaceError::Invalid(message)
}
fn str_value(value: &Value) -> &str {
    value.as_str().unwrap_or_default()
}
fn digest(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
}
fn file_digest(name: &str, extensions: &[&str]) -> bool {
    name.split_once('.')
        .is_some_and(|(hash, ext)| digest(hash) && extensions.contains(&ext))
}
#[derive(Clone, Copy)]
pub(crate) enum AssetKind {
    Image,
    Sound,
    Resource,
    Screensaver,
}
impl AssetKind {
    fn limit(self) -> u64 {
        match self {
            Self::Image => 8 * 1024 * 1024,
            Self::Sound | Self::Resource => 32 * 1024 * 1024,
            Self::Screensaver => 16 * 1024 * 1024,
        }
    }
    fn folder(self) -> &'static str {
        match self {
            Self::Image => "images",
            Self::Sound => "sounds",
            Self::Resource => "plugin-resources",
            Self::Screensaver => "screensavers",
        }
    }
    fn valid(self, name: &str) -> bool {
        match self {
            Self::Image => file_digest(name, &["png"]),
            Self::Sound => file_digest(
                name,
                &["wav", "flac", "mp3", "m4a", "ogg", "opus", "aiff", "aif"],
            ),
            Self::Screensaver => file_digest(name, &["saver"]),
            Self::Resource => name.split_once('/').is_some_and(|(hash, file)| {
                digest(hash)
                    && safe_path(file)
                    && !file.contains('/')
                    && file.len() <= 255
                    && !file.chars().any(char::is_control)
            }),
        }
    }
    fn verify(self, name: &str, data: &[u8]) -> Result<()> {
        let expected = name.split(['.', '/']).next().unwrap_or_default();
        if !self.valid(name)
            || data.len() as u64 > self.limit()
            || format!("{:x}", Sha256::digest(data)) != expected
        {
            return Err(invalid("Backup asset reference or checksum is invalid"));
        }
        if matches!(self, Self::Image) {
            let mut reader =
                image::ImageReader::with_format(Cursor::new(data), image::ImageFormat::Png);
            let mut limits = image::Limits::default();
            limits.max_image_width = Some(512);
            limits.max_image_height = Some(512);
            limits.max_alloc = Some(8 * 1024 * 1024);
            reader.limits(limits);
            reader
                .decode()
                .map_err(|_| invalid("Invalid backup key artwork"))?;
        }
        Ok(())
    }
}
#[derive(Default)]
struct References(BTreeMap<String, AssetKind>);
impl References {
    fn add(&mut self, kind: AssetKind, value: &Value) -> Result<()> {
        if value.is_null() || value.as_str() == Some("") {
            return Ok(());
        }
        let name = value
            .as_str()
            .filter(|name| kind.valid(name))
            .ok_or_else(|| invalid("Invalid workspace asset reference"))?;
        self.0.insert(format!("{}/{}", kind.folder(), name), kind);
        if self.0.len() > ASSET_COUNT {
            return Err(invalid("Too many workspace assets"));
        }
        Ok(())
    }
    fn binding(&mut self, binding: &Value, depth: usize) -> Result<()> {
        if depth > 64 {
            return Err(invalid("Workspace action nesting exceeds limit"));
        }
        if binding.is_null() {
            return Ok(());
        }
        if !binding.is_object() {
            return Err(invalid("Invalid workspace action"));
        }
        self.add(AssetKind::Image, &binding["image"])?;
        self.add(AssetKind::Image, &binding["plugin_alternate"]["image"])?;
        self.add(AssetKind::Sound, &binding["settings"]["sound_asset"])?;
        if let Some(resources) = binding["resources"].as_object() {
            for value in resources.values() {
                self.add(AssetKind::Resource, value)?;
            }
        }
        for step in binding["steps"].as_array().into_iter().flatten() {
            self.binding(step, depth + 1)?;
        }
        Ok(())
    }
    fn page(&mut self, page: &Value) -> Result<()> {
        self.add(AssetKind::Image, &page["icon"])?;
        for group in ["keys", "dials"] {
            if let Some(bindings) = page[group].as_object() {
                for binding in bindings.values() {
                    self.binding(binding, 0)?;
                }
            }
        }
        if let Some(stacks) = page["dial_stacks"].as_object() {
            for stack in stacks.values() {
                for layer in stack["layers"].as_array().into_iter().flatten() {
                    if let Some(bindings) = layer.as_object() {
                        for binding in bindings.values() {
                            self.binding(binding, 0)?;
                        }
                    }
                }
            }
        }
        self.binding(&page["infobar"], 0)?;
        Ok(())
    }
    fn profiles(&mut self, profiles: &Value) -> Result<()> {
        let profiles = profiles
            .as_array()
            .filter(|profiles| !profiles.is_empty())
            .ok_or_else(|| invalid("Backup needs at least one profile"))?;
        let mut ids = BTreeSet::new();
        for profile in profiles {
            let id = profile["id"]
                .as_str()
                .filter(|id| !id.is_empty())
                .ok_or_else(|| invalid("Invalid profile identity"))?;
            if !ids.insert(id) {
                return Err(invalid("Duplicate backup profile identity"));
            }
            let pages = profile["pages"]
                .as_array()
                .filter(|pages| !pages.is_empty())
                .ok_or_else(|| invalid("Backup needs at least one page per profile"))?;
            let mut page_ids = BTreeSet::new();
            for page in pages {
                let id = page["id"]
                    .as_str()
                    .filter(|id| !id.is_empty())
                    .ok_or_else(|| invalid("Invalid page identity"))?;
                if !page_ids.insert(id) {
                    return Err(invalid("Duplicate backup page identity"));
                }
                self.page(page)?;
            }
            self.page(&profile["pinned"])?;
        }
        Ok(())
    }
    fn workspace(data: &Value, history: bool) -> Result<Self> {
        Workspace::validate_data(data)?;
        let mut references = Self::default();
        references.add(AssetKind::Screensaver, &data["screensaver"]["asset"])?;
        references.profiles(&data["profiles"])?;
        if history {
            for name in ["undo", "redo"] {
                let entries = data[name]
                    .as_array()
                    .ok_or_else(|| invalid("Invalid backup edit history"))?;
                if entries.len() > 25 {
                    return Err(invalid("Backup edit history exceeds limit"));
                }
                for entry in entries {
                    references.profiles(&entry["state"]["profiles"])?;
                }
            }
        }
        Ok(references)
    }
}
pub(crate) fn local_asset(root: &Path, relative: &str, kind: AssetKind) -> Result<Vec<u8>> {
    let name = relative
        .strip_prefix(kind.folder())
        .and_then(|path| path.strip_prefix('/'))
        .filter(|name| kind.valid(name))
        .ok_or_else(|| invalid("Invalid workspace asset reference"))?;
    let mut path = root.to_path_buf();
    for component in Path::new(relative).components() {
        path.push(component);
        if fs::symlink_metadata(&path)?.is_symlink() {
            return Err(invalid("Backup asset is a symbolic link"));
        }
    }
    if !path.is_file() {
        return Err(invalid("Backup asset is missing or is not a file"));
    }
    let mut bytes = Vec::new();
    File::open(path)?
        .take(kind.limit() + 1)
        .read_to_end(&mut bytes)?;
    kind.verify(name, &bytes)?;
    Ok(bytes)
}
pub(crate) fn path_parent(path: &Path) -> &Path {
    path.parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."))
}
pub(crate) fn destination(path: &Path, workspace: &Workspace) -> Result<()> {
    let resolved = |path: &Path| {
        path.canonicalize().ok().or_else(|| {
            path_parent(path)
                .canonicalize()
                .ok()
                .and_then(|parent| path.file_name().map(|name| parent.join(name)))
        })
    };
    let same = path == workspace.path()
        || resolved(path).is_some_and(|path| Some(path) == resolved(workspace.path()));
    if same {
        return Err(invalid(
            "Choose an export path outside the active workspace file",
        ));
    }
    Ok(())
}
fn write_backup(
    workspace: &Workspace,
    path: &Path,
    data: Value,
    format: &str,
    history: bool,
) -> Result<()> {
    destination(path, workspace)?;
    let refs = References::workspace(&data, history)?;
    let manifest = json!({"format":format,"workspace":data,"includes_history":history});
    let manifest = serde_json::to_vec(&manifest)?;
    let mut total = manifest.len() as u64;
    if total
        > if history {
            HISTORY_LIMIT
        } else {
            MANIFEST_LIMIT
        }
    {
        return Err(invalid("Backup manifest exceeds limit"));
    }
    let mut temporary = tempfile::NamedTempFile::new_in(path_parent(path))?;
    {
        let mut zip = ZipWriter::new(temporary.as_file_mut());
        let options =
            SimpleFileOptions::default().compression_method(zip::CompressionMethod::Deflated);
        zip.start_file("workspace.json", options)
            .map_err(|_| invalid("Cannot create backup archive"))?;
        zip.write_all(&manifest)?;
        for (reference, kind) in refs.0 {
            let bytes = local_asset(path_parent(workspace.path()), &reference, kind)?;
            total = total.saturating_add(bytes.len() as u64);
            if total > ARCHIVE_LIMIT {
                return Err(invalid("Backup exceeds 128 MB"));
            }
            zip.start_file(reference, options)
                .map_err(|_| invalid("Cannot write backup entry"))?;
            zip.write_all(&bytes)?;
        }
        zip.finish()
            .map_err(|_| invalid("Cannot finish backup archive"))?;
    }
    temporary.as_file().sync_all()?;
    temporary.persist(path).map_err(|e| e.error)?;
    Ok(())
}
pub fn export_backup(workspace: &Workspace, path: &Path, include_history: bool) -> Result<()> {
    let mut data = workspace.data().clone();
    if !include_history {
        data["undo"] = json!([]);
        data["redo"] = json!([]);
    } else {
        for key in ["undo", "redo"] {
            if data[key].is_null() {
                data[key] = json!([]);
            }
        }
    }
    write_backup(workspace, path, data, WORKSPACE, include_history)
}
fn walk_bindings(profile: &mut Value, mut edit: impl FnMut(&mut Value)) {
    fn walk(binding: &mut Value, edit: &mut impl FnMut(&mut Value)) {
        if !binding.is_object() {
            return;
        }
        edit(binding);
        if let Some(steps) = binding["steps"].as_array_mut() {
            for step in steps {
                walk(step, edit);
            }
        }
    }
    fn page(page: &mut Value, edit: &mut impl FnMut(&mut Value)) {
        for group in ["keys", "dials"] {
            if let Some(bindings) = page[group].as_object_mut() {
                for binding in bindings.values_mut() {
                    walk(binding, edit);
                }
            }
        }
        if let Some(stacks) = page["dial_stacks"].as_object_mut() {
            for stack in stacks.values_mut() {
                if let Some(layers) = stack["layers"].as_array_mut() {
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
    if let Some(pages) = profile["pages"].as_array_mut() {
        for p in pages {
            page(p, &mut edit);
        }
    }
    if let Some(pinned) = profile.get_mut("pinned") {
        page(pinned, &mut edit);
    }
}
fn profile_target(binding: &Value, all: &[Value]) -> Option<usize> {
    let value = str_value(&binding["value"]);
    let source = str_value(&binding["settings"]["ProfileUUID"]);
    let mut matches = all.iter().enumerate().filter(|(_, p)| {
        if value.is_empty() {
            !source.is_empty() && str_value(&p["source_uuid"]).eq_ignore_ascii_case(source)
        } else {
            p["id"] == value
        }
    });
    let (index, _) = matches.next()?;
    matches.next().is_none().then_some(index)
}
/// Share the selected profile and its linked local profile destinations.
pub fn export_profile_bundle(workspace: &Workspace, path: &Path) -> Result<()> {
    let all = workspace.profiles();
    let first = workspace.active_profile();
    let mut selected = BTreeSet::from([first]);
    let mut queue = vec![first];
    while let Some(index) = queue.pop() {
        let mut profile = all[index].clone();
        walk_bindings(&mut profile, |binding| {
            if binding["kind"] == "switch_profile"
                && let Some(target) = profile_target(binding, all)
                && selected.insert(target)
            {
                queue.push(target);
            }
        });
    }
    let mut profiles = vec![all[first].clone()];
    profiles.extend(
        selected
            .into_iter()
            .filter(|index| *index != first)
            .map(|index| all[index].clone()),
    );
    let active = all[first]["id"].clone();
    for profile in &mut profiles {
        walk_bindings(profile, |binding| {
            if binding["kind"] == "switch_profile"
                && let Some(index) = profile_target(binding, all)
            {
                binding["value"] = all[index]["id"].clone();
                // A portable bundle can resolve a destination on its receiving deck.
                if !binding["settings"].is_object() {
                    binding["settings"] = json!({});
                }
                binding["settings"]["target_deck"] = json!("");
            }
        });
    }
    write_backup(
        workspace,
        path,
        json!({"version":1,"brightness":workspace.brightness(),"profile_id":active,"profiles":profiles,"plugin_settings":{},"undo":[],"redo":[]}),
        PROFILES,
        false,
    )
}
fn read_backup(mut archive: Archive, format: &str) -> Result<(Value, Assets)> {
    if archive.total > ARCHIVE_LIMIT || archive.names.len() > ASSET_COUNT + 1 {
        return Err(invalid("Backup archive exceeds limits"));
    }
    let bytes = archive.read("workspace.json", HISTORY_LIMIT)?;
    let manifest: Value = serde_json::from_slice(&bytes)?;
    if manifest["format"] != format {
        return Err(invalid("Unexpected Streamlux backup format"));
    }
    let history = format == WORKSPACE && manifest["includes_history"].as_bool() == Some(true);
    if !history && bytes.len() as u64 > MANIFEST_LIMIT {
        return Err(invalid("Backup manifest exceeds limit"));
    }
    let mut data = manifest["workspace"].clone();
    Workspace::validate_data(&data)?;
    if !history {
        data["undo"] = json!([]);
        data["redo"] = json!([]);
    }
    let refs = References::workspace(&data, history)?;
    let mut expected: BTreeSet<_> = refs.0.keys().cloned().collect();
    expected.insert("workspace.json".into());
    if archive.names != expected {
        return Err(invalid("Backup has missing or unexpected entries"));
    }
    let mut assets = Assets::default();
    for (reference, kind) in refs.0 {
        let bytes = archive.read(&reference, kind.limit())?;
        kind.verify(reference.split_once('/').expect("asset folder").1, &bytes)?;
        assets.add(PathBuf::from(reference), bytes)?;
    }
    Ok((data, assets))
}
/// A restore keeps a recovery archive of the previous workspace.
pub struct RestoreReport {
    pub recovery: PathBuf,
    pub history_included: bool,
}
/// Restore a complete workspace in memory; the editor saves it explicitly.
pub fn restore_backup(workspace: &mut Workspace, path: &Path) -> Result<RestoreReport> {
    destination(path, workspace)?;
    let (data, assets) = read_backup(Archive::open(path)?, WORKSPACE)?;
    let recovery_directory = path_parent(workspace.path()).join("backups");
    fs::create_dir_all(&recovery_directory)?;
    let recovery = recovery_directory.join(format!("before-restore-{}.streamlux", Uuid::new_v4()));
    let history_included = export_backup(workspace, &recovery, true).is_ok();
    if !history_included {
        export_backup(workspace, &recovery, false)?;
    }
    assets.persist(workspace)?;
    workspace.restore_data(data)?;
    Ok(RestoreReport {
        recovery,
        history_included,
    })
}
pub(crate) fn import_bundle(workspace: &mut Workspace, archive: Archive) -> Result<()> {
    let (data, assets) = read_backup(archive, PROFILES)?;
    let mut profiles = data["profiles"]
        .as_array()
        .expect("validated profiles")
        .clone();
    let identities: BTreeMap<_, _> = profiles
        .iter()
        .map(|p| (str_value(&p["id"]).to_owned(), Uuid::new_v4().to_string()))
        .collect();
    let original_profiles = profiles.clone();
    for profile in &mut profiles {
        let original = str_value(&profile["id"]).to_owned();
        profile["id"] = json!(identities[&original]);
        walk_bindings(profile, |binding| {
            if binding["kind"] == "switch_profile"
                && let Some(index) = profile_target(binding, &original_profiles)
                && let Some(id) = identities.get(str_value(&original_profiles[index]["id"]))
            {
                binding["value"] = json!(id);
            }
        });
    }
    if let Some(active) = identities.get(str_value(&data["profile_id"]))
        && let Some(index) = profiles.iter().position(|p| p["id"] == *active)
    {
        let profile = profiles.remove(index);
        profiles.insert(0, profile);
    }
    assets.persist(workspace)?;
    workspace.add_imported_profiles(profiles)
}
