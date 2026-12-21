//! Installed Stream Deck SDK packages and confined, transactional archive extraction.
use crate::applications;
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, OpenOptions},
    io::{Read, Write},
    os::fd::AsRawFd,
    os::unix::{
        ffi::OsStrExt,
        fs::{MetadataExt, OpenOptionsExt, PermissionsExt},
    },
    path::{Component, Path, PathBuf},
    process::{Command, Stdio},
};
type Result<T> = std::result::Result<T, String>;
const MAX_ARCHIVE: u64 = 128 * 1024 * 1024;
const MAX_ENTRIES: usize = 4000;
const MAX_MANIFEST: u64 = 1024 * 1024;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Action {
    pub id: String,
    pub name: String,
    pub definition: Value,
}
impl Action {
    pub fn supports(&self, controller: &str) -> bool {
        self.definition
            .get("Controllers")
            .and_then(Value::as_array)
            .map_or(controller == "Keypad", |controllers| {
                controllers
                    .iter()
                    .any(|value| value.as_str() == Some(controller))
            })
    }
    pub fn states(&self) -> usize {
        self.definition["States"]
            .as_array()
            .map(|states| states.len().clamp(1, 2))
            .unwrap_or(1)
    }
}
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MonitoredApplications {
    pub linux: BTreeSet<String>,
    pub windows: BTreeSet<String>,
}
impl MonitoredApplications {
    fn from_manifest(manifest: &Value) -> Self {
        let names = |platform: &str| {
            manifest["ApplicationsToMonitor"][platform]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .filter(|name| {
                    !name.trim().is_empty()
                        && name.len() <= 255
                        && !name.contains(['/', '\\', '\0'])
                })
                .map(str::to_owned)
                .collect()
        };
        Self {
            linux: names("linux"),
            windows: names("windows"),
        }
    }
    pub fn is_empty(&self) -> bool {
        self.linux.is_empty() && self.windows.is_empty()
    }
    pub fn running(&self, snapshot: &applications::RunningApps) -> BTreeSet<String> {
        let mut active: BTreeSet<_> = self.linux.intersection(&snapshot.native).cloned().collect();
        if !self.windows.is_empty() {
            let native: BTreeSet<_> = snapshot
                .native
                .iter()
                .map(|name| name.to_lowercase())
                .collect();
            for name in &self.windows {
                let executable = name.to_lowercase();
                let stem = executable.strip_suffix(".exe").unwrap_or(&executable);
                if snapshot.wine.contains(&executable)
                    || native.contains(&executable)
                    || native.contains(stem)
                    || (executable == "obs64.exe" && native.contains("obs"))
                {
                    active.insert(name.clone());
                }
            }
        }
        active
    }
}
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BundledProfile {
    pub name: String,
    pub device_type: u32,
    pub readonly: bool,
    pub auto_install: bool,
    pub auto_switch: bool,
}
impl BundledProfile {
    fn from_manifest(manifest: &Value) -> Result<Vec<Self>> {
        let Some(entries) = manifest.get("Profiles").filter(|value| !value.is_null()) else {
            return Ok(Vec::new());
        };
        let entries = entries
            .as_array()
            .ok_or("Plugin Profiles must be an array")?;
        if entries.len() > MAX_ENTRIES {
            return Err("Too many bundled profiles".into());
        }
        let mut profiles = Vec::new();
        let mut seen = BTreeSet::new();
        for entry in entries {
            let name = entry["Name"]
                .as_str()
                .filter(|name| !name.is_empty())
                .ok_or("Bundle profile name is missing")?;
            relative_path(&name.replace('\\', "/"))?;
            let device_type = entry["DeviceType"]
                .as_u64()
                .and_then(|kind| u32::try_from(kind).ok())
                .ok_or("Bundled profile device type is invalid")?;
            if !seen.insert((name, device_type)) {
                return Err("Duplicate bundled profile declaration".into());
            }
            profiles.push(Self {
                name: name.into(),
                device_type,
                readonly: entry["Readonly"].as_bool() == Some(true)
                    || entry["ReadOnly"].as_bool() == Some(true),
                auto_install: entry["AutoInstall"].as_bool() != Some(false),
                auto_switch: entry["DontAutoSwitchWhenInstalled"].as_bool() != Some(true),
            });
        }
        Ok(profiles)
    }
    /// Resolve the declared archive within the package, accepting extension case differences.
    pub fn path(&self, package: &Package) -> Result<PathBuf> {
        let reference = format!("{}.streamDeckProfile", self.name.replace('\\', "/"));
        let path = relative_path(&reference)?;
        let target = contained_path(&package.root, &reference).or_else(|_| {
            let parent = path.parent().ok_or("Bundled profile path is missing")?;
            let directory = if parent.as_os_str().is_empty() {
                package.root.clone()
            } else {
                contained_path(&package.root, parent.to_str().ok_or("Invalid bundle path")?)?
            };
            let mut candidates = fs::read_dir(directory)
                .map_err(report)?
                .filter_map(|entry| entry.ok())
                .filter(|entry| {
                    entry.path().file_stem() == path.file_stem()
                        && entry
                            .path()
                            .extension()
                            .and_then(|ext| ext.to_str())
                            .is_some_and(|ext| ext.eq_ignore_ascii_case("streamDeckProfile"))
                });
            let candidate = candidates
                .next()
                .ok_or("Bundled profile archive is missing")?;
            if candidates.next().is_some() {
                return Err("Ambiguous bundled profile archive".into());
            }
            let relative = parent.join(candidate.file_name());
            contained_path(
                &package.root,
                relative.to_str().ok_or("Invalid bundle path")?,
            )
        })?;
        let info = target.metadata().map_err(report)?;
        if !info.is_file() || info.len() > MAX_ARCHIVE {
            return Err("Bundled profile archive is invalid or too large".into());
        }
        Ok(target)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Package {
    pub root: PathBuf,
    pub entry: PathBuf,
    pub id: String,
    pub name: String,
    pub version: String,
    pub category: String,
    pub actions: Vec<Action>,
    pub profiles: Vec<BundledProfile>,
    pub monitored_applications: MonitoredApplications,
    pub manifest: Value,
    pub node_major: Option<u32>,
}
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Catalog {
    pub packages: Vec<Package>,
    pub problems: Vec<String>,
}
fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value.get(key).and_then(Value::as_str).unwrap_or_default()
}
fn report(error: impl std::fmt::Display) -> String {
    error.to_string()
}
fn valid_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 255
        && id
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-'))
}
pub fn relative_path(reference: &str) -> Result<PathBuf> {
    let path = Path::new(reference);
    if reference.is_empty() || reference.contains(['\\', '\0', ':']) || path.is_absolute() {
        return Err("Invalid plugin package path".into());
    }
    let mut normalized = PathBuf::new();
    for component in path.components() {
        match component {
            Component::Normal(name) => normalized.push(name),
            Component::CurDir => {}
            _ => return Err("Invalid plugin package path".into()),
        }
    }
    if normalized.as_os_str().is_empty() {
        return Err("Invalid plugin package path".into());
    }
    Ok(normalized)
}
pub fn contained_path(root: &Path, reference: &str) -> Result<PathBuf> {
    let root = root.canonicalize().map_err(report)?;
    let target = root
        .join(relative_path(reference)?)
        .canonicalize()
        .map_err(report)?;
    if !target.starts_with(&root) {
        return Err("Plugin path escapes its package".into());
    }
    Ok(target)
}
pub(crate) fn read_bounded(path: &Path, limit: u64) -> Result<Vec<u8>> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW)
        .open(path)
        .map_err(report)?;
    let metadata = file.metadata().map_err(report)?;
    if !metadata.is_file() || metadata.len() > limit {
        return Err("Plugin file is invalid or too large".into());
    }
    let mut bytes = Vec::new();
    file.take(limit + 1)
        .read_to_end(&mut bytes)
        .map_err(report)?;
    if bytes.len() as u64 > limit {
        return Err("Plugin file is too large".into());
    }
    Ok(bytes)
}
impl Package {
    pub fn load(root: &Path) -> Result<Self> {
        if root.symlink_metadata().map_err(report)?.is_symlink() || !root.is_dir() {
            return Err("Expected a local plugin directory".into());
        }
        let root = root.canonicalize().map_err(report)?;
        let manifest: Value =
            serde_json::from_slice(&read_bounded(&root.join("manifest.json"), MAX_MANIFEST)?)
                .map_err(report)?;
        if !manifest.is_object() {
            return Err("Plugin manifest must be an object".into());
        }
        let id = manifest["UUID"]
            .as_str()
            .or_else(|| root.file_stem().and_then(|name| name.to_str()))
            .filter(|id| valid_id(id))
            .ok_or("Invalid plugin UUID")?
            .to_owned();
        let entry_reference = manifest["CodePathLinux"]
            .as_str()
            .or_else(|| manifest["CodePath"].as_str())
            .ok_or("Plugin has no Linux or JavaScript entry point")?;
        let entry = contained_path(&root, entry_reference)?;
        let mut file = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK)
            .open(&entry)
            .map_err(report)?;
        if !file.metadata().map_err(report)?.is_file() {
            return Err("Plugin entry point is not a regular file".into());
        }
        let mut header = [0; 4];
        let count = file.read(&mut header).map_err(report)?;
        if !is_js(&entry)
            && !(count >= 4 && header == *b"\x7fELF" || count >= 2 && header[..2] == *b"#!")
        {
            return Err("Plugin entry requires a Linux executable or JavaScript".into());
        }
        let entries = manifest["Actions"]
            .as_array()
            .ok_or("Plugin Actions must be an array")?;
        if entries.len() > MAX_ENTRIES {
            return Err("Too many plugin actions".into());
        }
        let mut ids = BTreeSet::new();
        let mut actions = Vec::new();
        for definition in entries {
            let action_id = text(definition, "UUID");
            if !valid_id(action_id) || !ids.insert(action_id.to_owned()) {
                return Err("Invalid or duplicate plugin action UUID".into());
            }
            actions.push(Action {
                id: action_id.into(),
                name: definition["Name"]
                    .as_str()
                    .filter(|name| !name.is_empty())
                    .unwrap_or(action_id)
                    .into(),
                definition: definition.clone(),
            });
        }
        if actions.is_empty() {
            return Err("Plugin has no actions".into());
        }
        let node_major = match &manifest["Nodejs"]["Version"] {
            Value::String(value) => value.parse::<u32>().ok(),
            Value::Number(value) => value.as_u64().and_then(|value| u32::try_from(value).ok()),
            _ => None,
        };
        Ok(Self {
            id: id.clone(),
            name: manifest["Name"]
                .as_str()
                .filter(|name| !name.is_empty())
                .unwrap_or(&id)
                .into(),
            version: manifest["Version"].as_str().unwrap_or("1.0.0").into(),
            category: text(&manifest, "Category").into(),
            root,
            entry,
            actions,
            profiles: BundledProfile::from_manifest(&manifest)?,
            monitored_applications: MonitoredApplications::from_manifest(&manifest),
            manifest,
            node_major,
        })
    }
    pub fn action(&self, id: &str) -> Option<&Action> {
        self.actions.iter().find(|action| action.id == id)
    }
    pub fn file(&self, reference: &str, limit: u64) -> Result<Vec<u8>> {
        read_bounded(&contained_path(&self.root, reference)?, limit)
    }
    pub fn image(&self, reference: &str) -> Result<Vec<u8>> {
        let path = contained_path(&self.root, reference)
            .or_else(|_| contained_path(&self.root, &format!("{reference}.png")))
            .or_else(|_| contained_path(&self.root, &format!("{reference}.svg")))?;
        read_bounded(&path, 8 * 1024 * 1024)
    }
    pub fn command(&self) -> Result<Command> {
        let mut command = if is_js(&self.entry) {
            let mut command = Command::new(node_program(self.node_major)?);
            command.arg(&self.entry);
            command
        } else {
            if self.entry.metadata().map_err(report)?.permissions().mode() & 0o111 == 0 {
                return Err("Plugin entry point is not executable".into());
            }
            Command::new(&self.entry)
        };
        command.current_dir(&self.root).stdin(Stdio::null());
        Ok(command)
    }
}
fn is_js(path: &Path) -> bool {
    path.extension()
        .and_then(|ext| ext.to_str())
        .is_some_and(|ext| matches!(ext.to_ascii_lowercase().as_str(), "js" | "cjs" | "mjs"))
}
fn node_program(required: Option<u32>) -> Result<PathBuf> {
    // Resolve Node from the user's PATH or NVM-managed installations, as the stable build does.
    let mut candidates = Vec::new();
    if let Some(node) = applications::program("node") {
        candidates.push(node);
    }
    let mut roots = Vec::new();
    if let Some(path) = std::env::var_os("NVM_DIR") {
        roots.push(PathBuf::from(path));
    }
    if let Some(path) = std::env::var_os("XDG_DATA_HOME") {
        roots.push(PathBuf::from(path).join("nvm"));
    }
    if let Some(home) = std::env::var_os("HOME") {
        let home = PathBuf::from(home);
        roots.push(home.join(".local/share/nvm"));
        roots.push(home.join(".nvm"));
    }
    for root in roots {
        if let Ok(versions) = fs::read_dir(root.join("versions/node")) {
            for version in versions.flatten() {
                let file = version.path().join("bin/node");
                if file
                    .metadata()
                    .is_ok_and(|info| info.is_file() && info.permissions().mode() & 0o111 != 0)
                {
                    candidates.push(file);
                }
            }
        }
    }
    if required.is_none() {
        return candidates
            .into_iter()
            .next()
            .ok_or("Install Node.js to run this plugin".into());
    }
    let needed = required.unwrap_or_default();
    for candidate in candidates {
        // Node installations are explicitly supplied by the user. Bound version queries.
        let mut command = Command::new(&candidate);
        command
            .arg("--version")
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        let Ok(mut child) = command.spawn() else {
            continue;
        };
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(1);
        let status = loop {
            match child.try_wait() {
                Ok(Some(status)) => break Some(status),
                Ok(None) if std::time::Instant::now() < deadline => {
                    std::thread::sleep(std::time::Duration::from_millis(10))
                }
                _ => {
                    let _ = child.kill();
                    let _ = child.wait();
                    break None;
                }
            }
        };
        if status.is_some_and(|status| status.success()) {
            let mut output = String::new();
            if child
                .stdout
                .take()
                .is_some_and(|stdout| stdout.take(128).read_to_string(&mut output).is_ok())
                && output
                    .trim()
                    .strip_prefix('v')
                    .and_then(|value| value.split('.').next())
                    .and_then(|value| value.parse::<u32>().ok())
                    .is_some_and(|version| version >= needed)
            {
                return Ok(candidate);
            }
        }
    }
    Err(format!("Install Node.js {needed} or newer"))
}
impl Catalog {
    pub fn scan(directory: &Path) -> Self {
        let mut catalog = Self::default();
        let mut ids = BTreeSet::new();
        let mut actions = BTreeSet::new();
        let Ok(entries) = fs::read_dir(directory) else {
            return catalog;
        };
        let mut paths: Vec<_> = entries
            .flatten()
            .map(|entry| entry.path())
            .filter(|path| {
                path.extension()
                    .and_then(|ext| ext.to_str())
                    .is_some_and(|ext| ext.eq_ignore_ascii_case("sdPlugin"))
            })
            .collect();
        paths.sort();
        for path in paths {
            match Package::load(&path) {
                Ok(package)
                    if !ids.contains(&package.id)
                        && package
                            .actions
                            .iter()
                            .all(|action| !actions.contains(&action.id)) =>
                {
                    ids.insert(package.id.clone());
                    actions.extend(package.actions.iter().map(|action| action.id.clone()));
                    catalog.packages.push(package);
                }
                Ok(package) => catalog.problems.push(format!(
                    "Duplicate plugin or action UUID in {}",
                    package.name
                )),
                Err(error) => catalog.problems.push(format!(
                    "{}: {error}",
                    path.file_name().unwrap_or_default().to_string_lossy()
                )),
            }
        }
        catalog
            .packages
            .sort_by_key(|package| package.name.to_lowercase());
        catalog
    }
    pub fn find(&self, action: &str) -> Option<(&Package, &Action)> {
        self.packages
            .iter()
            .find_map(|package| package.action(action).map(|action| (package, action)))
    }
}
fn rename(source: &Path, target: &Path, flags: u32) -> Result<()> {
    let source = std::ffi::CString::new(source.as_os_str().as_bytes()).map_err(report)?;
    let target = std::ffi::CString::new(target.as_os_str().as_bytes()).map_err(report)?;
    if unsafe {
        libc::renameat2(
            libc::AT_FDCWD,
            source.as_ptr(),
            libc::AT_FDCWD,
            target.as_ptr(),
            flags,
        )
    } != 0
    {
        return Err(report(std::io::Error::last_os_error()));
    }
    Ok(())
}
fn archive_destination(directory: &Path, id: &str) -> Result<PathBuf> {
    let archive = directory.join("removed");
    fs::create_dir_all(&archive).map_err(report)?;
    if archive.symlink_metadata().map_err(report)?.is_symlink() || !archive.is_dir() {
        return Err("Expected a local plugin archive directory".into());
    }
    Ok(archive.join(format!("{}-{}.sdPlugin", id, uuid::Uuid::new_v4().simple())))
}
pub fn archive_installed(directory: &Path, package: &Package) -> Result<PathBuf> {
    if package.root.parent() != Some(directory.canonicalize().map_err(report)?.as_path())
        || Package::load(&package.root)? != *package
    {
        return Err("The installed plugin changed before removal".into());
    }
    let backup = archive_destination(directory, &package.id)?;
    rename(&package.root, &backup, libc::RENAME_NOREPLACE)?;
    Ok(backup)
}

pub struct StagedPackage {
    staging: tempfile::TempDir,
    pub package: Package,
}
impl StagedPackage {
    pub fn extract(archive: &Path, directory: &Path) -> Result<Self> {
        fs::create_dir_all(directory).map_err(report)?;
        let staging = tempfile::Builder::new()
            .prefix(".streamlux-plugin-")
            .tempdir_in(directory)
            .map_err(report)?;
        let file = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK)
            .open(archive)
            .map_err(report)?;
        if !file.metadata().map_err(report)?.is_file()
            || file.metadata().map_err(report)?.len() > MAX_ARCHIVE
        {
            return Err("Plugin archive exceeds the install limit".into());
        }
        let mut zip = zip::ZipArchive::new(file).map_err(report)?;
        if zip.len() > MAX_ENTRIES {
            return Err("Plugin archive contains too many entries".into());
        }
        let mut root = None::<String>;
        let mut total = 0_u64;
        let mut paths = BTreeMap::new();
        for index in 0..zip.len() {
            let entry = zip.by_index(index).map_err(report)?;
            let name = entry.name().trim_end_matches('/');
            let path = relative_path(name)?;
            let top = path
                .components()
                .next()
                .and_then(|component| component.as_os_str().to_str())
                .ok_or("Invalid plugin archive root")?;
            let id = top
                .strip_suffix(".sdPlugin")
                .filter(|id| valid_id(id))
                .ok_or("Expected one .sdPlugin folder")?;
            if !valid_id(id) || root.as_deref().is_some_and(|root| root != top) {
                return Err("Expected one .sdPlugin folder".into());
            }
            root = Some(top.into());
            let mode = entry.unix_mode().unwrap_or(0);
            let kind = mode & libc::S_IFMT;
            if kind != 0 && kind != libc::S_IFREG && kind != libc::S_IFDIR {
                return Err("Unsupported plugin archive file type".into());
            }
            if paths.insert(path, entry.is_dir()).is_some() {
                return Err("Duplicate plugin archive path".into());
            }
            total = total
                .checked_add(entry.size())
                .ok_or("Plugin archive is too large")?;
            if total > MAX_ARCHIVE {
                return Err("Plugin archive exceeds the install limit".into());
            }
        }
        let root = root.ok_or("Empty plugin archive")?;
        for index in 0..zip.len() {
            let mut entry = zip.by_index(index).map_err(report)?;
            let path = staging
                .path()
                .join(relative_path(entry.name().trim_end_matches('/'))?);
            if entry.is_dir() {
                fs::create_dir_all(&path).map_err(report)?;
                continue;
            }
            fs::create_dir_all(path.parent().ok_or("Invalid plugin path")?).map_err(report)?;
            let expected = entry.size();
            let mode = entry.unix_mode().unwrap_or(0);
            let mut output = OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&path)
                .map_err(report)?;
            let copied = std::io::copy(&mut entry.by_ref().take(expected + 1), &mut output)
                .map_err(report)?;
            if copied != expected {
                return Err("Plugin archive entry size differs from its manifest".into());
            }
            output.flush().map_err(report)?;
            if mode & 0o111 != 0 {
                fs::set_permissions(&path, fs::Permissions::from_mode(0o700)).map_err(report)?;
            }
        }
        let package = Package::load(&staging.path().join(root))?;
        if !is_js(&package.entry) {
            fs::set_permissions(&package.entry, fs::Permissions::from_mode(0o700))
                .map_err(report)?;
        }
        Ok(Self { staging, package })
    }
    pub fn install(self, previous: Option<&Package>) -> Result<Package> {
        if let Some(previous) = previous {
            let update = self.begin_update(previous)?;
            match update.commit() {
                Ok(package) => Ok(package),
                Err(error) => {
                    update.rollback()?;
                    Err(error)
                }
            }
        } else {
            let directory = self.staging.path().parent().ok_or("Missing destination")?;
            let final_path = directory.join(
                self.package
                    .root
                    .file_name()
                    .ok_or("Missing package name")?,
            );
            rename(&self.package.root, &final_path, libc::RENAME_NOREPLACE)?;
            Package::load(&final_path)
        }
    }

    pub fn begin_update(self, previous: &Package) -> Result<PendingUpdate> {
        let directory = self.staging.path().parent().ok_or("Missing destination")?;
        if previous.id != self.package.id
            || previous.root.parent() != Some(directory.canonicalize().map_err(report)?.as_path())
            || Package::load(&previous.root)? != *previous
        {
            return Err("The installed plugin changed before replacement".into());
        }
        // Reserve a local archive before changing the installed package.
        archive_destination(directory, &previous.id)?;
        let journal = UpdateJournal {
            installed: previous
                .root
                .file_name()
                .ok_or("Missing installed name")?
                .to_string_lossy()
                .into_owned(),
            staged: self
                .package
                .root
                .file_name()
                .ok_or("Missing staged name")?
                .to_string_lossy()
                .into_owned(),
            previous: identity(&previous.root)?,
            candidate: identity(&self.package.root)?,
        };
        let marker = self.staging.path().join("update.json");
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&marker)
            .map_err(report)?;
        lock_journal(&file)?;
        serde_json::to_writer(&mut file, &journal).map_err(report)?;
        file.sync_all().map_err(report)?;
        fs::File::open(self.staging.path())
            .and_then(|dir| dir.sync_all())
            .map_err(report)?;
        fs::File::open(directory)
            .and_then(|dir| dir.sync_all())
            .map_err(report)?;
        rename(&self.package.root, &previous.root, libc::RENAME_EXCHANGE)?;
        // The staging directory now contains the last working package. Never let
        // TempDir delete it, even if subsequent package validation fails.
        let staging = self.staging.keep();
        let pending = PendingUpdate {
            staging,
            journal,
            _lock: file,
        };
        if let Err(error) = pending.package() {
            pending.rollback()?;
            return Err(error);
        }
        Ok(pending)
    }
}

#[derive(serde::Serialize, serde::Deserialize)]
struct UpdateJournal {
    installed: String,
    staged: String,
    previous: (u64, u64),
    candidate: (u64, u64),
}
fn identity(path: &Path) -> Result<(u64, u64)> {
    let metadata = path.symlink_metadata().map_err(report)?;
    if !metadata.is_dir() {
        return Err("Expected a local plugin directory".into());
    }
    Ok((metadata.dev(), metadata.ino()))
}

/// The directory exchange is pending until the candidate registers. The journal
/// survives an interrupted host process and identifies both directories by inode.
pub struct PendingUpdate {
    staging: PathBuf,
    journal: UpdateJournal,
    _lock: fs::File,
}
fn lock_journal(file: &fs::File) -> Result<()> {
    if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0 {
        Ok(())
    } else {
        Err(report(std::io::Error::last_os_error()))
    }
}
impl PendingUpdate {
    fn paths(&self) -> Result<(PathBuf, PathBuf)> {
        let directory = self.staging.parent().ok_or("Missing destination")?;
        for name in [&self.journal.installed, &self.journal.staged] {
            if !name
                .rsplit_once('.')
                .is_some_and(|(id, ext)| valid_id(id) && ext.eq_ignore_ascii_case("sdplugin"))
            {
                return Err("Invalid plugin update journal path".into());
            }
        }
        Ok((
            directory.join(&self.journal.installed),
            self.staging.join(&self.journal.staged),
        ))
    }
    pub fn package(&self) -> Result<Package> {
        let (installed, _) = self.paths()?;
        if identity(&installed)? != self.journal.candidate {
            return Err("The candidate plugin directory changed".into());
        }
        Package::load(&installed)
    }
    pub fn commit(&self) -> Result<Package> {
        let package = self.package()?;
        let (_, staged) = self.paths()?;
        if identity(&staged)? != self.journal.previous {
            return Err("The previous plugin directory changed".into());
        }
        self.archive_staged(&staged)?;
        Ok(package)
    }
    pub fn rollback(&self) -> Result<(Package, Option<String>)> {
        let (installed, staged) = self.paths()?;
        let actual = identity(&installed)?;
        if actual == self.journal.candidate && identity(&staged)? == self.journal.previous {
            rename(&installed, &staged, libc::RENAME_EXCHANGE)?;
        } else if actual != self.journal.previous || identity(&staged)? != self.journal.candidate {
            return Err(format!(
                "Plugin update directories changed; recovery files retained at {}",
                self.staging.display()
            ));
        }
        let package = Package::load(&installed)?;
        // Restoration has succeeded even if archiving the failed candidate fails.
        let warning = self
            .archive_staged(&staged)
            .err()
            .map(|error| format!("Failed candidate retained at {}: {error}", staged.display()));
        Ok((package, warning))
    }
    fn archive_staged(&self, staged: &Path) -> Result<()> {
        let directory = self.staging.parent().ok_or("Missing destination")?;
        // A broken candidate can have an unreadable manifest. Its directory still
        // belongs to this transaction and must be retained for diagnosis.
        let name = self
            .journal
            .installed
            .rsplit_once('.')
            .ok_or("Invalid plugin name")?
            .0;
        let backup = archive_destination(directory, name)?;
        rename(staged, &backup, libc::RENAME_NOREPLACE)?;
        // The transaction is committed or rolled back once the staged directory
        // has moved. A leftover marker after a crash is harmless.
        let _ = fs::remove_file(self.staging.join("update.json"));
        let _ = fs::remove_dir(&self.staging);
        Ok(())
    }
}

pub fn recover_updates(directory: &Path) -> Vec<String> {
    let Ok(entries) = fs::read_dir(directory) else {
        return Vec::new();
    };
    let mut messages = Vec::new();
    for entry in entries.flatten().filter(|entry| {
        entry
            .file_name()
            .to_string_lossy()
            .starts_with(".streamlux-plugin-")
    }) {
        if !entry.file_type().is_ok_and(|kind| kind.is_dir()) {
            continue;
        }
        let staging = entry.path();
        let marker = staging.join("update.json");
        let Ok(file) = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(&marker)
        else {
            continue;
        };
        // Another workspace may share the same plugin directory. Leave a live
        // transaction with its owning host until that host finishes registration.
        if lock_journal(&file).is_err() {
            continue;
        }
        let result = (|| -> Result<Option<(Package, Option<String>)>> {
            let journal = serde_json::from_reader((&file).take(8192)).map_err(report)?;
            let pending = PendingUpdate {
                staging: staging.clone(),
                journal,
                _lock: file,
            };
            let (installed, staged) = pending.paths()?;
            // Archiving was completed before the process stopped.
            if !staged.exists()
                && matches!(identity(&installed), Ok(id) if id == pending.journal.previous || id == pending.journal.candidate)
            {
                let _ = fs::remove_file(&marker);
                let _ = fs::remove_dir(&staging);
                return Ok(None);
            }
            pending.rollback().map(Some)
        })();
        match result {
            Ok(Some((package, warning))) => {
                messages.push(format!(
                    "Recovered {} version {} after an interrupted update",
                    package.name, package.version
                ));
                messages.extend(warning);
            }
            Ok(None) => {}
            Err(error) => messages.push(format!(
                "Could not recover plugin update at {}: {error}",
                staging.display()
            )),
        }
    }
    messages
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::fs::File;
    use zip::write::SimpleFileOptions;
    fn manifest(version: &str) -> Value {
        json!({"UUID":"dev.streamlux.fixture","Name":"Fixture","Version":version,"CodePath":"plugin.mjs","Actions":[{"UUID":"dev.streamlux.fixture.key","Name":"Key"},{"UUID":"dev.streamlux.fixture.dial","Name":"Dial","Controllers":["Encoder"]}]})
    }
    fn archive(path: &Path, version: &str, invalid: Option<&str>) {
        let mut zip = zip::ZipWriter::new(File::create(path).unwrap());
        let opts =
            SimpleFileOptions::default().compression_method(zip::CompressionMethod::Deflated);
        zip.start_file("dev.streamlux.fixture.sdPlugin/manifest.json", opts)
            .unwrap();
        zip.write_all(manifest(version).to_string().as_bytes())
            .unwrap();
        zip.start_file("dev.streamlux.fixture.sdPlugin/plugin.mjs", opts)
            .unwrap();
        zip.write_all(b"console.log('fixture');").unwrap();
        if let Some(name) = invalid {
            zip.start_file(name, opts).unwrap();
            zip.write_all(b"invalid").unwrap();
        }
        zip.finish().unwrap();
    }
    #[test]
    fn interrupted_update_recovers_previous_directory_even_at_same_version() {
        let temp = tempfile::tempdir().unwrap();
        let directory = temp.path().join("plugins");
        let path = temp.path().join("package.streamDeckPlugin");
        archive(&path, "1.0", None);
        let installed = StagedPackage::extract(&path, &directory)
            .unwrap()
            .install(None)
            .unwrap();
        fs::write(installed.root.join("original.txt"), "previous files").unwrap();
        // Same-version reinstall must still be distinguishable after a crash.
        let pending = StagedPackage::extract(&path, &directory)
            .unwrap()
            .begin_update(&installed)
            .unwrap();
        assert!(!installed.root.join("original.txt").exists());
        assert!(recover_updates(&directory).is_empty());
        assert!(!installed.root.join("original.txt").exists());
        drop(pending); // Simulate process loss before the registration result.
        let recovered = recover_updates(&directory);
        assert_eq!(recovered.len(), 1, "{recovered:?}");
        assert_eq!(
            fs::read_to_string(installed.root.join("original.txt")).unwrap(),
            "previous files"
        );
        assert!(recover_updates(&directory).is_empty());
        assert_eq!(fs::read_dir(directory.join("removed")).unwrap().count(), 1);
    }

    #[test]
    fn archive_install_validates_manifest_and_atomically_replaces_same_plugin() {
        let temp = tempfile::tempdir().unwrap();
        let directory = temp.path().join("plugins");
        let path = temp.path().join("package.streamDeckPlugin");
        archive(&path, "1.0", None);
        let installed = StagedPackage::extract(&path, &directory)
            .unwrap()
            .install(None)
            .unwrap();
        assert_eq!(installed.version, "1.0");
        assert!(
            installed
                .action("dev.streamlux.fixture.key")
                .unwrap()
                .supports("Keypad")
        );
        assert!(
            !installed
                .action("dev.streamlux.fixture.key")
                .unwrap()
                .supports("Encoder")
        );
        assert!(
            installed
                .action("dev.streamlux.fixture.dial")
                .unwrap()
                .supports("Encoder")
        );
        archive(&path, "2.0", None);
        let updated = StagedPackage::extract(&path, &directory)
            .unwrap()
            .install(Some(&installed))
            .unwrap();
        assert_eq!(updated.version, "2.0");
        assert!(
            StagedPackage::extract(&path, &directory)
                .unwrap()
                .install(Some(&installed))
                .is_err()
        );
        assert_eq!(Catalog::scan(&directory).packages[0].version, "2.0");
        let backups: Vec<_> = fs::read_dir(directory.join("removed"))
            .unwrap()
            .flatten()
            .collect();
        assert_eq!(backups.len(), 1);
        assert_eq!(Package::load(&backups[0].path()).unwrap().version, "1.0");
        archive(
            &path,
            "3.0",
            Some("dev.streamlux.fixture.sdPlugin/../../escape"),
        );
        assert!(StagedPackage::extract(&path, &directory).is_err());
        assert!(!temp.path().join("escape").exists());
        let removed = archive_installed(&directory, &updated).unwrap();
        assert_eq!(Package::load(&removed).unwrap().version, "2.0");
        assert!(Catalog::scan(&directory).packages.is_empty());
    }
    #[test]
    fn bundled_profiles_and_monitored_names_are_confined_and_compatible() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("dev.streamlux.fixture.sdPlugin");
        fs::create_dir_all(root.join("bundles")).unwrap();
        fs::write(root.join("plugin.mjs"), "").unwrap();
        fs::write(root.join("bundles/Panel.STREAMDECKPROFILE"), b"fixture").unwrap();
        let mut data = manifest("1.0");
        data["Profiles"] = json!([{"Name":"bundles\\Panel","DeviceType":7,"ReadOnly":true,"AutoInstall":false,"DontAutoSwitchWhenInstalled":true}]);
        data["ApplicationsToMonitor"] = json!({"linux":["obs","valid","bad/name","valid"],"windows":["OBS64.exe","Example.exe","WineApp.exe","bad\\name"]});
        fs::write(root.join("manifest.json"), data.to_string()).unwrap();
        let package = Package::load(&root).unwrap();
        let profile = &package.profiles[0];
        assert_eq!(
            profile.path(&package).unwrap(),
            root.join("bundles/Panel.STREAMDECKPROFILE")
                .canonicalize()
                .unwrap()
        );
        assert!(profile.readonly && !profile.auto_install && !profile.auto_switch);
        let snapshot = applications::RunningApps {
            native: BTreeSet::from(["obs".into(), "example".into(), "valid".into()]),
            wine: BTreeSet::from(["wineapp.exe".into()]),
            ..Default::default()
        };
        assert_eq!(
            package.monitored_applications.running(&snapshot),
            BTreeSet::from([
                "obs".into(),
                "valid".into(),
                "OBS64.exe".into(),
                "Example.exe".into(),
                "WineApp.exe".into()
            ])
        );
        let outside = temp.path().join("outside.streamDeckProfile");
        fs::write(&outside, b"outside").unwrap();
        std::os::unix::fs::symlink(&outside, root.join("bundles/Outside.streamDeckProfile"))
            .unwrap();
        let mut escaped = profile.clone();
        escaped.name = "bundles/Outside".into();
        assert!(escaped.path(&package).is_err());
        data["Profiles"][0]["Name"] = json!("../outside");
        fs::write(root.join("manifest.json"), data.to_string()).unwrap();
        assert!(Package::load(&root).is_err());
    }
}
