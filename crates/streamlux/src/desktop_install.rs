//! Register a portable Streamlux copy in the current user's application menu.
use std::{
    env, fs,
    io::{self, Read, Write},
    os::unix::fs::{MetadataExt, PermissionsExt},
    path::{Path, PathBuf},
    process::{Command, Stdio},
};

const ID: &str = "dev.streamlux.Streamlux";
const PORTABLE: &str = "dev.streamlux.Streamlux.Portable";
const NATIVE: &str = "/usr/bin/streamlux";
const TEMPLATE: &str = include_str!("../../../packaging/dev.streamlux.Streamlux.desktop");
const ICON: &[u8] = include_bytes!("../../../packaging/dev.streamlux.Streamlux.svg");
const MIME: &[u8] = include_bytes!("../../../packaging/dev.streamlux.Streamlux.mime.xml");

pub struct Registration {
    pub entry: PathBuf,
    pub backup: Option<PathBuf>,
}
fn fail(message: impl std::fmt::Display) -> io::Error {
    io::Error::other(message.to_string())
}
fn data_home() -> io::Result<PathBuf> {
    env::var_os("XDG_DATA_HOME")
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
        .or_else(|| env::var_os("HOME").map(|home| PathBuf::from(home).join(".local/share")))
        .ok_or_else(|| fail("Cannot find the user application directory"))
}
fn regular_read(path: &Path) -> Option<String> {
    let info = path.symlink_metadata().ok()?;
    if !info.is_file() || info.len() > 64 * 1024 {
        return None;
    }
    let mut text = String::new();
    fs::File::open(path)
        .ok()?
        .take(64 * 1024 + 1)
        .read_to_string(&mut text)
        .ok()?;
    (text.len() <= 64 * 1024).then_some(text)
}
fn field<'a>(text: &'a str, name: &str) -> Option<&'a str> {
    let mut active = false;
    for line in text.lines() {
        if line.starts_with('[') {
            active = line == "[Desktop Entry]";
        } else if active
            && let Some((key, value)) = line.split_once('=')
            && key == name
        {
            return Some(value);
        }
    }
    None
}
fn escaped(value: &str) -> String {
    value.replace('\\', "\\\\")
}
fn exec_argument(path: &Path) -> io::Result<String> {
    let value = path
        .to_str()
        .filter(|value| !value.chars().any(char::is_control))
        .ok_or_else(|| fail("Launcher path must be printable UTF-8"))?;
    let mut command = String::from("\"");
    for ch in value.chars() {
        match ch {
            '\\' | '"' | '`' | '$' => {
                command.push('\\');
                command.push(ch);
            }
            '%' => command.push_str("%%"),
            _ => command.push(ch),
        }
    }
    command.push('"');
    // Desktop-entry value escaping applies before Exec argument escaping.
    let command = escaped(&command);
    Ok(if value.contains('%') {
        format!("env -- {command}")
    } else {
        command
    })
}
fn managed(path: &Path, data: &Path) -> bool {
    let Some(text) = regular_read(path) else {
        return false;
    };
    if field(&text, "X-Streamlux-Managed") == Some("true") {
        return true;
    }
    let legacy = data.join("streamlux/launch");
    field(&text, "Name") == Some("Streamlux")
        && field(&text, "Icon") == Some(ID)
        && field(&text, "StartupWMClass") == Some(ID)
        && field(&text, "TryExec") == legacy.to_str()
        && exec_argument(&legacy)
            .ok()
            .is_some_and(|expected| field(&text, "Exec") == Some(&expected))
}
fn exists(path: &Path) -> bool {
    path.symlink_metadata().is_ok()
}
fn archive(path: &Path, data: &Path) -> io::Result<Option<PathBuf>> {
    if !exists(path) {
        return Ok(None);
    }
    if !managed(path, data) {
        return Err(fail(format!(
            "{} is a custom application entry",
            path.display()
        )));
    }
    let base = data.join("streamlux/launcher-backups");
    fs::create_dir_all(&base)?;
    let directory = tempfile::Builder::new()
        .prefix("previous-")
        .tempdir_in(base)?;
    let saved = directory.path().join(
        path.file_name()
            .ok_or_else(|| fail("Missing launcher filename"))?,
    );
    fs::rename(path, &saved)?;
    let _ = directory.keep();
    Ok(Some(saved))
}
fn install_file(path: &Path, bytes: &[u8]) -> io::Result<()> {
    let parent = path
        .parent()
        .ok_or_else(|| fail("Missing application directory"))?;
    fs::create_dir_all(parent)?;
    let mut temp = tempfile::NamedTempFile::new_in(parent)?;
    temp.write_all(bytes)?;
    temp.as_file()
        .set_permissions(fs::Permissions::from_mode(0o644))?;
    temp.as_file().sync_all()?;
    temp.persist(path).map_err(|error| error.error)?;
    Ok(())
}
fn existing_appimage(applications: &Path, executable: &Path) -> Option<PathBuf> {
    let entries = fs::read_dir(applications).ok()?;
    entries.flatten().map(|entry| entry.path()).find(|path| {
        if path.extension().and_then(|ext| ext.to_str()) != Some("desktop")
            || path.file_name().is_some_and(|name| {
                name == format!("{ID}.desktop").as_str()
                    || name == format!("{PORTABLE}.desktop").as_str()
            })
        {
            return false;
        }
        let Some(text) = regular_read(path) else {
            return false;
        };
        if field(&text, "StartupWMClass") != Some(ID)
            || field(&text, "Hidden") == Some("true")
            || field(&text, "NoDisplay") == Some("true")
        {
            return false;
        }
        let Some(command) = field(&text, "Exec") else {
            return false;
        };
        // Decode the desktop-entry backslash layer, then the quoted Exec argument.
        let command = command.replace("\\\\", "\\");
        let Some(args) = shlex::split(&command) else {
            return false;
        };
        let command = if args.starts_with(&["env".into(), "--".into()]) {
            args.get(2)
        } else {
            args.first()
        };
        command.is_some_and(|command| {
            Path::new(&command.replace("%%", "%"))
                .canonicalize()
                .is_ok_and(|path| path == executable)
        })
    })
}
fn portable_entry(executable: &Path) -> io::Result<String> {
    let command = exec_argument(executable)?;
    let literal = escaped(
        executable
            .to_str()
            .ok_or_else(|| fail("Invalid launcher path"))?,
    );
    let mut text = String::new();
    for line in TEMPLATE.lines() {
        match line {
            "Name=Streamlux" => text.push_str("Name=Streamlux (Portable)\n"),
            "Exec=streamlux %u" => text.push_str(&format!(
                "Exec={command} %u\nTryExec={literal}\nX-Streamlux-Managed=true\n"
            )),
            "Icon=dev.streamlux.Streamlux" => text.push_str(&format!("Icon={PORTABLE}\n")),
            "Exec=streamlux --panel" => text.push_str(&format!("Exec={command} --panel\n")),
            "Exec=streamlux --mixer" => text.push_str(&format!("Exec={command} --mixer\n")),
            _ => {
                text.push_str(line);
                text.push('\n');
            }
        }
    }
    Ok(text)
}
fn register(
    executable: &Path,
    data: &Path,
    appimage: bool,
    native_entry: Option<&Path>,
) -> io::Result<Registration> {
    let executable = executable.canonicalize()?;
    let info = executable.metadata()?;
    if !info.is_file() || info.mode() & 0o111 == 0 {
        return Err(fail("Make the Streamlux launcher executable first"));
    }
    let applications = data.join("applications");
    let old = applications.join(format!("{ID}.desktop"));
    if let Some(native) = native_entry {
        if !native.is_file() {
            return Err(fail("The installed Streamlux desktop entry is missing"));
        }
        return Ok(Registration {
            entry: native.to_owned(),
            backup: archive(&old, data)?,
        });
    }
    let target = applications.join(format!("{PORTABLE}.desktop"));
    if exists(&target) && !managed(&target, data) {
        return Err(fail(format!(
            "{} is a custom application entry",
            target.display()
        )));
    }
    // A package manager or AppImage manager may already have registered this image.
    let integrated = if appimage && !exists(&target) {
        existing_appimage(&applications, &executable)
    } else {
        None
    };
    install_file(
        &data.join("mime/packages").join(format!("{ID}.mime.xml")),
        MIME,
    )?;
    let entry = if let Some(integrated) = integrated {
        integrated
    } else {
        install_file(
            &data
                .join("icons/hicolor/scalable/apps")
                .join(format!("{PORTABLE}.svg")),
            ICON,
        )?;
        install_file(&target, portable_entry(&executable)?.as_bytes())?;
        target
    };
    let backup = if managed(&old, data) {
        archive(&old, data)?
    } else {
        None
    };
    Ok(Registration { entry, backup })
}
fn refresh(command: &str, path: &Path) -> io::Result<()> {
    match Command::new(command)
        .arg(path)
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
    {
        Ok(status) if status.success() => Ok(()),
        Ok(_) => Err(fail(format!(
            "{command} could not refresh the desktop database"
        ))),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error),
    }
}
pub fn install() -> io::Result<Registration> {
    let data = data_home()?;
    let appimage = env::var_os("APPIMAGE").map(PathBuf::from);
    let executable = appimage.clone().unwrap_or(env::current_exe()?);
    let system = PathBuf::from(format!("/usr/share/applications/{ID}.desktop"));
    let native = appimage.is_none()
        && executable
            .canonicalize()
            .is_ok_and(|path| path == Path::new(NATIVE));
    let result = register(
        &executable,
        &data,
        appimage.is_some(),
        native.then_some(system.as_path()),
    )?;
    if !native {
        refresh("update-mime-database", &data.join("mime"))?;
    }
    if data.join("applications").is_dir() {
        refresh("update-desktop-database", &data.join("applications"))?;
    }
    Ok(result)
}
/// Refresh a managed entry after an installed upgrade, or repair MIME registration
/// for an AppImage that a desktop package manager has already integrated.
pub fn repair_on_launch() -> io::Result<()> {
    let data = data_home()?;
    if let Some(appimage) = env::var_os("APPIMAGE").map(PathBuf::from) {
        let applications = data.join("applications");
        let executable = appimage.canonicalize()?;
        if existing_appimage(&applications, &executable).is_some() {
            let mime = data.join("mime/packages").join(format!("{ID}.mime.xml"));
            if fs::read(&mime).ok().as_deref() != Some(MIME) {
                install_file(&mime, MIME)?;
                refresh("update-mime-database", &data.join("mime"))?;
            }
        }
    } else if env::current_exe()?.canonicalize()? == Path::new(NATIVE) {
        let old = data.join("applications").join(format!("{ID}.desktop"));
        if managed(&old, &data) {
            install()?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn portable_registration_preserves_existing_entries_and_archives_owned_launcher() {
        let temp = tempfile::tempdir().unwrap();
        let data = temp.path().join("share");
        let app = temp.path().join("Stream lux %$.AppImage");
        fs::write(&app, b"fixture").unwrap();
        fs::set_permissions(&app, fs::Permissions::from_mode(0o755)).unwrap();
        let old = data.join("applications").join(format!("{ID}.desktop"));
        install_file(
            &old,
            b"[Desktop Entry]\nName=Streamlux\nX-Streamlux-Managed=true\n",
        )
        .unwrap();
        let result = register(&app, &data, true, None).unwrap();
        assert!(!old.exists());
        assert!(result.backup.unwrap().is_file());
        let text = fs::read_to_string(&result.entry).unwrap();
        assert!(text.contains("Exec=env -- "));
        assert!(text.contains("%%"));
        assert!(text.contains(" --panel"));
        assert!(text.contains(" --mixer"));
        assert!(
            data.join("mime/packages")
                .join(format!("{ID}.mime.xml"))
                .is_file()
        );
        assert_eq!(
            register(&app, &data, true, None).unwrap().entry,
            result.entry
        );
        fs::write(&result.entry, b"[Desktop Entry]\nName=Custom\n").unwrap();
        assert!(register(&app, &data, true, None).is_err());
        assert_eq!(
            fs::read_to_string(&result.entry).unwrap(),
            "[Desktop Entry]\nName=Custom\n"
        );
    }
    #[test]
    fn existing_appimage_registration_is_reused_and_native_upgrade_archives_old_entry() {
        let temp = tempfile::tempdir().unwrap();
        let data = temp.path().join("share");
        let app = temp.path().join("Streamlux.AppImage");
        fs::write(&app, b"fixture").unwrap();
        fs::set_permissions(&app, fs::Permissions::from_mode(0o755)).unwrap();
        let manager = data.join("applications/cachyos-managed.desktop");
        install_file(
            &manager,
            format!(
                "[Desktop Entry]\nName=Streamlux\nStartupWMClass={ID}\nExec={} %u\n",
                exec_argument(&app).unwrap()
            )
            .as_bytes(),
        )
        .unwrap();
        assert_eq!(register(&app, &data, true, None).unwrap().entry, manager);
        let old = data.join("applications").join(format!("{ID}.desktop"));
        install_file(
            &old,
            b"[Desktop Entry]\nName=Streamlux\nX-Streamlux-Managed=true\n",
        )
        .unwrap();
        let native = temp.path().join("installed.desktop");
        fs::write(&native, TEMPLATE).unwrap();
        let result = register(&app, &data, false, Some(&native)).unwrap();
        assert_eq!(result.entry, native);
        assert!(result.backup.unwrap().is_file());
        assert!(!old.exists());
    }
}
