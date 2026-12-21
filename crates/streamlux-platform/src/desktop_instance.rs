//! Desktop launch routing over the user's session bus.
use sha2::{Digest, Sha256};
use std::{
    os::unix::ffi::OsStrExt,
    path::{Path, PathBuf},
    sync::mpsc,
};
use zbus::{blocking::Connection, fdo::RequestNameFlags};
const OBJECT: &str = "/dev/streamlux/Streamlux";
const INTERFACE: &str = "dev.streamlux.Streamlux.Launch";
type Result<T> = std::result::Result<T, String>;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DeepLink {
    pub plugin: String,
    pub relative: String,
    pub passive: bool,
}
impl DeepLink {
    pub fn parse(value: &str) -> Result<Self> {
        let invalid = || "Expected a Stream Deck plugin link".to_owned();
        if value.is_empty()
            || value.len() > 8192
            || value
                .chars()
                .any(|ch| ch == '\\' || ch.is_control() || ch.is_whitespace())
        {
            return Err(invalid());
        }
        let (scheme, rest) = value.split_once("://").ok_or_else(invalid)?;
        let (host, rest) = rest.split_once('/').ok_or_else(invalid)?;
        if !scheme.eq_ignore_ascii_case("streamdeck") || !host.eq_ignore_ascii_case("plugins") {
            return Err(invalid());
        }
        let target = rest.strip_prefix("message/").ok_or_else(invalid)?;
        let end = target.find(['/', '?', '#']).unwrap_or(target.len());
        let plugin = &target[..end];
        if plugin.is_empty()
            || matches!(plugin, "." | "..")
            || plugin.len() > 255
            || !plugin
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-'))
        {
            return Err(invalid());
        }
        let relative = &target[end..];
        let query = relative
            .split('#')
            .next()
            .unwrap_or_default()
            .split_once('?')
            .map(|(_, query)| query)
            .unwrap_or_default();
        let passive = url::form_urlencoded::parse(query.as_bytes())
            .find(|(key, _)| key == "streamdeck")
            .is_some_and(|(_, value)| value == "hidden");
        Ok(Self {
            plugin: plugin.into(),
            relative: relative.into(),
            passive,
        })
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Request {
    Activate,
    Panel,
    TogglePanel,
    Mixer,
    Background,
    PluginLink(DeepLink),
    File(PathBuf),
}
impl Request {
    pub fn parse(argument: &str) -> Result<Self> {
        match argument {
            "" => return Ok(Self::Activate),
            "--panel" => return Ok(Self::Panel),
            "--toggle-panel" => return Ok(Self::TogglePanel),
            "--mixer" => return Ok(Self::Mixer),
            "--background" => return Ok(Self::Background),
            _ => {}
        }
        if argument
            .get(..13)
            .is_some_and(|prefix| prefix.eq_ignore_ascii_case("streamdeck://"))
        {
            return DeepLink::parse(argument).map(Self::PluginLink);
        }
        let path = if argument.contains("://") || argument.starts_with("file:") {
            let url = url::Url::parse(argument).map_err(|_| "Invalid desktop launch URI")?;
            url.to_file_path()
                .map_err(|_| "Choose a local profile or plugin package")?
        } else {
            std::path::absolute(argument).map_err(|error| error.to_string())?
        };
        let extension = path
            .extension()
            .and_then(|ext| ext.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        if !matches!(
            extension.as_str(),
            "iic"
                | "streamdeckprofile"
                | "streamdeckprofiles"
                | "streamdeckprofilesbackup"
                | "streamdeckplugin"
                | "scpage"
                | "json"
                | "zip"
                | "streamlux-profiles"
        ) {
            return Err("Choose a supported profile archive or plugin package".into());
        }
        if !path.is_file() {
            return Err("Profile or plugin package could not be opened".into());
        }
        Ok(Self::File(path))
    }
    fn argument(&self) -> Result<String> {
        match self {
            Self::Activate => Ok(String::new()),
            Self::Panel => Ok("--panel".into()),
            Self::TogglePanel => Ok("--toggle-panel".into()),
            Self::Mixer => Ok("--mixer".into()),
            Self::Background => Ok("--background".into()),
            Self::PluginLink(link) => Ok(format!(
                "streamdeck://plugins/message/{}{}",
                link.plugin, link.relative
            )),
            Self::File(path) => url::Url::from_file_path(path)
                .map(|url| url.to_string())
                .map_err(|_| "Invalid local path".into()),
        }
    }
    pub fn passive(&self) -> bool {
        matches!(self, Self::Background) || matches!(self, Self::PluginLink(link) if link.passive)
    }
}

/// Canonicalize as much of a new workspace path as already exists.
fn workspace_identity(path: &Path) -> Result<PathBuf> {
    let path = std::path::absolute(path).map_err(|error| error.to_string())?;
    if let Ok(canonical) = path.canonicalize() {
        return Ok(canonical);
    }
    let mut existing = path.as_path();
    let mut missing = Vec::new();
    while existing.canonicalize().is_err() {
        let name = existing
            .file_name()
            .ok_or("Cannot resolve workspace path")?;
        missing.push(name);
        existing = existing.parent().ok_or("Cannot resolve workspace parent")?;
    }
    let mut resolved = existing.canonicalize().map_err(|error| error.to_string())?;
    for name in missing.into_iter().rev() {
        resolved.push(name);
    }
    Ok(resolved)
}

struct LaunchService {
    sender: mpsc::SyncSender<Request>,
}
#[zbus::interface(name = "dev.streamlux.Streamlux.Launch")]
impl LaunchService {
    fn open(&self, argument: String) -> zbus::fdo::Result<()> {
        let request = Request::parse(&argument).map_err(zbus::fdo::Error::InvalidArgs)?;
        self.sender.try_send(request).map_err(|_| {
            zbus::fdo::Error::LimitsExceeded(
                "Streamlux launch queue is full or disconnected".into(),
            )
        })
    }
}

pub struct Instance {
    identity: PathBuf,
    _connection: Option<Connection>,
    receiver: mpsc::Receiver<Request>,
}
impl Instance {
    /// Returns None when the existing instance accepted the launch request.
    pub fn acquire(workspace: &Path, request: Request) -> Result<Option<Self>> {
        let identity = workspace_identity(workspace)?;
        let name = format!(
            "dev.streamlux.Streamlux.Workspace.H{:x}",
            Sha256::digest(identity.as_os_str().as_bytes())
        );
        let (sender, receiver) = mpsc::sync_channel(32);
        let connection = match Connection::session() {
            Ok(connection) => connection,
            // A standalone session can still open a workspace without desktop IPC.
            Err(_) => {
                sender
                    .try_send(request)
                    .map_err(|error| error.to_string())?;
                return Ok(Some(Self {
                    identity,
                    _connection: None,
                    receiver,
                }));
            }
        };
        connection
            .object_server()
            .at(
                OBJECT,
                LaunchService {
                    sender: sender.clone(),
                },
            )
            .map_err(|error| error.to_string())?;
        match connection.request_name_with_flags(name.as_str(), RequestNameFlags::DoNotQueue.into())
        {
            Ok(_) => {
                sender
                    .try_send(request)
                    .map_err(|error| error.to_string())?;
                Ok(Some(Self {
                    identity,
                    _connection: Some(connection),
                    receiver,
                }))
            }
            Err(zbus::Error::NameTaken) => {
                connection
                    .call_method(
                        Some(name.as_str()),
                        OBJECT,
                        Some(INTERFACE),
                        "Open",
                        &(request.argument()?,),
                    )
                    .map_err(|error| error.to_string())?;
                Ok(None)
            }
            Err(error) => Err(error.to_string()),
        }
    }
    pub fn matches(&self, workspace: &Path) -> bool {
        workspace_identity(workspace).is_ok_and(|identity| identity == self.identity)
    }
    pub fn requests(&self) -> impl Iterator<Item = Request> + '_ {
        self.receiver.try_iter()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn plugin_links_keep_the_exact_callback_and_detect_passive_requests() {
        let link = DeepLink::parse("streamdeck://plugins/message/dev.test/login%2Fcallback?code=a%2Bb&streamdeck=hidden#state").unwrap();
        assert_eq!(link.plugin, "dev.test");
        assert_eq!(
            link.relative,
            "/login%2Fcallback?code=a%2Bb&streamdeck=hidden#state"
        );
        assert!(link.passive);
        assert!(
            DeepLink::parse("STREAMDECK://PLUGINS/message/dev.test?streamdeck=hidden")
                .unwrap()
                .passive
        );
        for invalid in [
            "streamdeck://plugins/message/../x",
            "streamdeck://plugins/message/dev%2etest/x",
            "streamdeck://plugins/message/dev.test/x y",
            "streamdeck://other/message/dev.test/x",
            "streamdeck://plugins/message/dev.test/a\\b",
        ] {
            // Dots are allowed in plugin UUIDs; a standalone traversal component is rejected below.
            assert!(DeepLink::parse(invalid).is_err(), "{invalid}");
        }
        assert!(
            !DeepLink::parse("streamdeck://plugins/message/dev.test#?streamdeck=hidden")
                .unwrap()
                .passive
        );
    }

    #[test]
    #[ignore = "requires an isolated session D-Bus"]
    fn private_desktop_instance_routes_launches_by_workspace() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("config/workspace.json");
        let primary = Instance::acquire(&path, Request::Activate)
            .unwrap()
            .unwrap();
        assert_eq!(
            primary.requests().collect::<Vec<_>>(),
            vec![Request::Activate]
        );
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        let request =
            Request::parse("streamdeck://plugins/message/dev.test/callback?streamdeck=hidden")
                .unwrap();
        assert!(Instance::acquire(&path, request.clone()).unwrap().is_none());
        assert_eq!(primary.requests().collect::<Vec<_>>(), vec![request]);
        let other = Instance::acquire(&temp.path().join("other.json"), Request::Activate).unwrap();
        assert!(other.is_some());
        drop(primary);
        assert!(
            Instance::acquire(&path, Request::Activate)
                .unwrap()
                .is_some()
        );
    }
}
