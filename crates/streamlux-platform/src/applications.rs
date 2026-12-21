//! XDG application discovery, desktop launching and process monitoring.
use std::{
    collections::{BTreeMap, BTreeSet},
    env,
    fs::{self, OpenOptions},
    io::Read,
    os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    process::{Command, Stdio},
};

const MAX_ENTRY: u64 = 256 * 1024;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Application {
    pub id: String,
    pub name: String,
    pub comment: String,
    pub keywords: String,
    pub icon: String,
    pub startup_class: String,
    pub executable: Option<PathBuf>,
    pub path: PathBuf,
    pub visible: bool,
}
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Catalog {
    pub entries: Vec<Application>,
}

fn text_value(value: &str) -> String {
    let mut result = String::new();
    let mut chars = value.chars();
    while let Some(ch) = chars.next() {
        if ch == '\\' {
            match chars.next() {
                Some('s') => result.push(' '),
                Some('n') => result.push('\n'),
                Some('t') => result.push('\t'),
                Some('r') => result.push('\r'),
                Some('\\') => result.push('\\'),
                Some(other) => {
                    result.push('\\');
                    result.push(other)
                }
                None => result.push('\\'),
            }
        } else {
            result.push(ch)
        }
    }
    result
}
fn read_entry(path: &Path) -> Option<BTreeMap<String, String>> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    if !file.metadata().ok()?.is_file() {
        return None;
    }
    let mut text = String::new();
    file.take(MAX_ENTRY + 1).read_to_string(&mut text).ok()?;
    if text.len() as u64 > MAX_ENTRY {
        return None;
    }
    let mut values = BTreeMap::new();
    let mut group = false;
    for line in text.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if line.starts_with('[') {
            group = line == "[Desktop Entry]";
            continue;
        }
        if !group {
            continue;
        }
        if let Some((key, value)) = line.split_once('=') {
            values
                .entry(key.trim().to_owned())
                .or_insert_with(|| value.trim().to_owned());
        }
    }
    Some(values)
}
fn locale_candidates(locale: &str) -> Vec<String> {
    let mut locale = locale
        .split_once('.')
        .map(|(before, after)| {
            let modifier = after.split_once('@').map(|(_, modifier)| modifier);
            if let Some(modifier) = modifier {
                format!("{before}@{modifier}")
            } else {
                before.into()
            }
        })
        .unwrap_or_else(|| locale.into());
    let mut values = Vec::new();
    if locale.is_empty() || locale == "C" || locale == "POSIX" {
        return values;
    }
    values.push(locale.clone());
    if let Some((base, modifier)) = locale.split_once('@') {
        if let Some((language, _)) = base.split_once('_') {
            values.push(format!("{language}@{modifier}"));
        }
        locale = base.into();
        values.push(locale.clone());
    }
    if let Some((language, _)) = locale.split_once('_') {
        values.push(language.into());
    }
    values.dedup();
    values
}
fn localized(entry: &BTreeMap<String, String>, key: &str, locales: &[String]) -> String {
    for locale in locales {
        if let Some(value) = entry.get(&format!("{key}[{locale}]")) {
            return text_value(value);
        }
    }
    entry
        .get(key)
        .map(|value| text_value(value))
        .unwrap_or_default()
}
fn executable(path: &Path) -> bool {
    path.metadata()
        .is_ok_and(|info| info.is_file() && info.permissions().mode() & 0o111 != 0)
}
pub fn program(name: &str) -> Option<PathBuf> {
    let path = Path::new(name);
    if path.is_absolute() {
        return executable(path).then(|| path.to_path_buf());
    }
    if name.contains('/') || name.is_empty() {
        return None;
    }
    env::var_os("PATH").and_then(|value| {
        env::split_paths(&value)
            .map(|directory| directory.join(name))
            .find(|path| executable(path))
    })
}
fn shared_executable(name: &str) -> bool {
    matches!(
        name,
        "env"
            | "sh"
            | "bash"
            | "dash"
            | "fish"
            | "zsh"
            | "flatpak"
            | "snap"
            | "gtk-launch"
            | "xdg-open"
            | "steam"
            | "perl"
            | "ruby"
            | "node"
            | "java"
            | "dotnet"
            | "gio"
    ) || name.starts_with("wine")
        || name.starts_with("python")
        || name.starts_with("electron")
}
fn launcher_executable(command: &str) -> Option<PathBuf> {
    let args = shlex::split(command)?;
    let first = args.first()?.replace("%%", "%");
    if shared_executable(Path::new(&first).file_name()?.to_str()?) {
        return None;
    }
    let resolved = program(&first)?.canonicalize().ok()?;
    (!shared_executable(resolved.file_name()?.to_str()?)).then_some(resolved)
}
fn entry_id(path: &Path, root: &Path) -> Option<String> {
    let relative = path.strip_prefix(root).ok()?;
    Some(
        relative
            .components()
            .map(|component| component.as_os_str().to_str())
            .collect::<Option<Vec<_>>>()?
            .join("-"),
    )
}
fn desktop_paths(root: &Path, paths: &mut Vec<PathBuf>) {
    if let Ok(entries) = fs::read_dir(root) {
        for entry in entries.flatten() {
            let path = entry.path();
            if entry.file_type().is_ok_and(|kind| kind.is_dir()) {
                desktop_paths(&path, paths);
            } else if path.extension().and_then(|extension| extension.to_str()) == Some("desktop") {
                paths.push(path);
            }
        }
    }
}
fn truth(entry: &BTreeMap<String, String>, key: &str) -> bool {
    entry
        .get(key)
        .is_some_and(|value| value.eq_ignore_ascii_case("true"))
}
fn appears_on(entry: &BTreeMap<String, String>, desktop: &str) -> bool {
    let desktops: Vec<_> = desktop
        .split(':')
        .filter(|desktop| !desktop.is_empty())
        .collect();
    let includes = |key: &str| {
        entry
            .get(key)
            .is_some_and(|value| value.split(';').any(|name| desktops.contains(&name)))
    };
    (!entry.contains_key("OnlyShowIn") || includes("OnlyShowIn")) && !includes("NotShowIn")
}
impl Catalog {
    pub fn discover() -> Self {
        let data = env::var_os("XDG_DATA_HOME")
            .filter(|value| !value.is_empty())
            .map(PathBuf::from)
            .or_else(|| {
                env::var_os("HOME")
                    .map(PathBuf::from)
                    .map(|home| home.join(".local/share"))
            });
        let dirs = env::var_os("XDG_DATA_DIRS")
            .filter(|value| !value.is_empty())
            .unwrap_or_else(|| "/usr/local/share:/usr/share".into());
        let mut roots = Vec::new();
        if let Some(data) = data {
            roots.push(data.join("applications"));
        }
        roots.extend(env::split_paths(&dirs).map(|path| path.join("applications")));
        let locale = ["LC_ALL", "LC_MESSAGES", "LANG"]
            .into_iter()
            .find_map(|name| env::var(name).ok().filter(|value| !value.is_empty()))
            .unwrap_or_default();
        Self::scan(
            &roots,
            &env::var("XDG_CURRENT_DESKTOP").unwrap_or_default(),
            &locale,
        )
    }
    pub fn scan(roots: &[PathBuf], desktop: &str, locale: &str) -> Self {
        let locales = locale_candidates(locale);
        let mut ids = BTreeSet::new();
        let mut entries = Vec::new();
        for root in roots {
            let mut paths = Vec::new();
            desktop_paths(root, &mut paths);
            paths.sort();
            for path in paths {
                let Some(id) = entry_id(&path, root) else {
                    continue;
                };
                if ids.contains(&id) {
                    continue;
                }
                let Some(entry) = read_entry(&path) else {
                    continue;
                };
                ids.insert(id.clone());
                // A higher-priority hidden entry masks the system desktop file.
                if truth(&entry, "Hidden")
                    || entry.get("Type").is_none_or(|value| value != "Application")
                {
                    continue;
                }
                if entry
                    .get("TryExec")
                    .is_some_and(|value| program(&text_value(value)).is_none())
                {
                    continue;
                }
                let name = localized(&entry, "Name", &locales);
                if name.is_empty() {
                    continue;
                }
                if !entry.contains_key("Exec") && !truth(&entry, "DBusActivatable") {
                    continue;
                }
                let executable = entry
                    .get("Exec")
                    .and_then(|value| launcher_executable(&text_value(value)));
                entries.push(Application {
                    id,
                    name,
                    comment: localized(&entry, "Comment", &locales),
                    keywords: localized(&entry, "Keywords", &locales),
                    icon: entry
                        .get("Icon")
                        .map(|value| text_value(value))
                        .unwrap_or_default(),
                    startup_class: entry
                        .get("StartupWMClass")
                        .map(|value| text_value(value))
                        .unwrap_or_default(),
                    executable,
                    path,
                    visible: !truth(&entry, "NoDisplay") && appears_on(&entry, desktop),
                });
            }
        }
        entries.sort_by(|a, b| (a.name.to_lowercase(), &a.id).cmp(&(b.name.to_lowercase(), &b.id)));
        Self { entries }
    }
    pub fn get(&self, id: &str) -> Option<&Application> {
        self.entries.iter().find(|app| app.id == id)
    }
    pub fn aliases(&self, app: &Application) -> BTreeSet<String> {
        let aliases = |app: &Application| {
            [desktop_key(&app.id), app.startup_class.to_lowercase()]
                .into_iter()
                .filter(|value| !value.is_empty())
                .collect::<BTreeSet<_>>()
        };
        let mut unique = aliases(app);
        for other in self.entries.iter().filter(|other| other.id != app.id) {
            unique.retain(|alias| !aliases(other).contains(alias));
        }
        unique
    }
    pub fn running(&self, snapshot: &RunningApps) -> BTreeSet<String> {
        let mut counts = BTreeMap::new();
        for entry in &self.entries {
            if let Some(path) = &entry.executable {
                *counts.entry(path).or_insert(0_u32) += 1;
            }
        }
        self.entries
            .iter()
            .filter(|entry| {
                snapshot.desktop_ids.contains(&entry.id)
                    || entry.executable.as_ref().is_some_and(|path| {
                        counts.get(path) == Some(&1) && snapshot.executables.contains(path)
                    })
            })
            .map(|entry| entry.id.clone())
            .collect()
    }
}

pub fn desktop_key(value: &str) -> String {
    let value = value.rsplit('/').next().unwrap_or(value);
    value
        .strip_suffix(".desktop")
        .unwrap_or(value)
        .to_lowercase()
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct RunningApps {
    pub native: BTreeSet<String>,
    pub wine: BTreeSet<String>,
    pub executables: BTreeSet<PathBuf>,
    pub desktop_ids: BTreeSet<String>,
}
fn unescape_unit(value: &str) -> Option<String> {
    let mut bytes = Vec::new();
    let mut source = value.as_bytes().iter().copied();
    while let Some(byte) = source.next() {
        if byte == b'\\' {
            if source.next() != Some(b'x') {
                return None;
            }
            let a = source.next()?;
            let b = source.next()?;
            let hex = |byte: u8| char::from(byte).to_digit(16).map(|value| value as u8);
            bytes.push(hex(a)? * 16 + hex(b)?);
        } else {
            bytes.push(byte);
        }
    }
    String::from_utf8(bytes)
        .ok()
        .filter(|value| !value.is_empty() && !value.contains(['/', '\0']))
}
fn unit_application(component: &str) -> Option<String> {
    let component = component.strip_prefix("app-")?;
    let component = ["flatpak-", "gnome-", "KDE-"]
        .into_iter()
        .find_map(|prefix| component.strip_prefix(prefix))
        .unwrap_or(component);
    let id = if let Some(service) = component.strip_suffix(".service") {
        service.split_once('@').map(|(id, _)| id).unwrap_or(service)
    } else {
        let scope = component.strip_suffix(".scope")?;
        scope.rsplit_once('-')?.0
    };
    let id = unescape_unit(id)?;
    Some(format!("{id}.desktop"))
}
pub fn process_snapshot(proc: &Path) -> Option<RunningApps> {
    let mut running = RunningApps::default();
    for process in fs::read_dir(proc).ok()?.flatten() {
        if !process
            .file_name()
            .to_str()
            .is_some_and(|name| !name.is_empty() && name.bytes().all(|byte| byte.is_ascii_digit()))
        {
            continue;
        }
        if !process
            .metadata()
            .is_ok_and(|info| info.uid() == unsafe { libc::getuid() })
        {
            continue;
        }
        let path = process.path();
        if let Ok(file) = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(path.join("cgroup"))
        {
            let mut text = String::new();
            if file.take(16384).read_to_string(&mut text).is_ok() {
                for component in text.lines().flat_map(|line| line.split('/')) {
                    if let Some(id) = unit_application(component) {
                        running.desktop_ids.insert(id);
                    }
                }
            }
        }
        if let Ok(pathname) = fs::read_link(path.join("exe")) {
            let pathname = pathname.to_string_lossy();
            let pathname = PathBuf::from(
                pathname
                    .strip_suffix(" (deleted)")
                    .unwrap_or(pathname.as_ref()),
            );
            let Some(name) = pathname.file_name().and_then(|name| name.to_str()) else {
                continue;
            };
            if matches!(
                name,
                "wine" | "wine64" | "wine-preloader" | "wine64-preloader"
            ) {
                if let Ok(file) = OpenOptions::new()
                    .read(true)
                    .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
                    .open(path.join("cmdline"))
                {
                    let mut bytes = Vec::new();
                    if file.take(4096).read_to_end(&mut bytes).is_ok() {
                        let name = String::from_utf8_lossy(
                            bytes.split(|byte| *byte == 0).next().unwrap_or_default(),
                        );
                        let name = name
                            .rsplit(['\\', '/'])
                            .next()
                            .unwrap_or_default()
                            .to_lowercase();
                        if name.ends_with(".exe") {
                            running.wine.insert(name);
                        }
                    }
                }
            } else {
                running.native.insert(name.into());
                running.executables.insert(pathname);
            }
        }
    }
    Some(running)
}

pub fn launch(app: &Application) -> Result<(), String> {
    // GIO applies the installed desktop entry's field-code, terminal, and D-Bus activation semantics.
    let status = Command::new("gio")
        .arg("launch")
        .arg(&app.path)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map_err(|error| format!("Cannot launch {}: {error}", app.name))?;
    if status.success() {
        Ok(())
    } else {
        Err(format!("The desktop declined to launch {}", app.name))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn catalog_obeys_desktop_visibility_priority_and_unique_executables() {
        let temp = tempfile::tempdir().unwrap();
        let user = temp.path().join("user");
        let system = temp.path().join("system");
        fs::create_dir_all(user.join("nested")).unwrap();
        fs::create_dir_all(&system).unwrap();
        let entry = |path: &Path, body: &str| {
            fs::write(path, format!("[Desktop Entry]\nType=Application\n{body}")).unwrap()
        };
        entry(
            &system.join("hidden.desktop"),
            "Name=System hidden\nExec=/bin/true",
        );
        entry(&user.join("hidden.desktop"), "Hidden=true");
        entry(
            &user.join("nested/example.desktop"),
            "Name=Example\nName[sv]=Exempel\nExec=/bin/true\nStartupWMClass=Fixture",
        );
        entry(
            &system.join("other.desktop"),
            "Name=Other\nExec=/bin/true\nStartupWMClass=Fixture\nOnlyShowIn=GNOME;",
        );
        entry(
            &system.join("unavailable.desktop"),
            "Name=Unavailable\nExec=/bin/true\nTryExec=/no-such-streamlux-command",
        );
        let catalog = Catalog::scan(&[user, system], "KDE", "sv_SE.UTF-8");
        assert_eq!(catalog.entries.len(), 2);
        let app = catalog.get("nested-example.desktop").unwrap();
        assert_eq!(app.name, "Exempel");
        assert!(app.visible);
        assert!(!catalog.get("other.desktop").unwrap().visible);
        assert!(!catalog.aliases(app).contains("fixture"));
        let mut running = RunningApps::default();
        running.executables.insert(app.executable.clone().unwrap());
        assert!(catalog.running(&running).is_empty());
        running.desktop_ids.insert(app.id.clone());
        assert_eq!(catalog.running(&running), BTreeSet::from([app.id.clone()]));
    }

    #[test]
    #[ignore = "requires installed GIO desktop launcher"]
    fn launches_desktop_entry_with_quoted_arguments() {
        let temp = tempfile::tempdir().unwrap();
        let marker = temp.path().join("launched with spaces");
        let desktop = temp.path().join("launch.desktop");
        fs::write(
            &desktop,
            format!(
                "[Desktop Entry]\nType=Application\nName=Fixture\nExec=/usr/bin/touch \"{}\"\n",
                marker.display()
            ),
        )
        .unwrap();
        let catalog = Catalog::scan(&[temp.path().into()], "KDE", "C");
        let app = catalog.get("launch.desktop").unwrap();
        launch(app).unwrap();
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
        while !marker.is_file() {
            assert!(std::time::Instant::now() < deadline);
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
    }

    #[test]
    fn recognizes_systemd_application_units() {
        assert_eq!(
            unit_application("app-org.example.App@abc.service").as_deref(),
            Some("org.example.App.desktop")
        );
        assert_eq!(
            unit_application(r"app-gnome-my\x2dapp-123.scope").as_deref(),
            Some("my-app.desktop")
        );
        assert_eq!(
            unit_application("app-flatpak-org.mozilla.firefox-123.scope").as_deref(),
            Some("org.mozilla.firefox.desktop")
        );
        assert_eq!(unit_application("session-4.scope"), None);
    }
}
