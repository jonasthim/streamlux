//! Native desktop session actions with a long-lived logind sleep inhibitor.
use std::{
    env,
    process::{Command, Stdio},
    time::Duration,
};
use zbus::{
    blocking::{Connection, Proxy, connection::Builder},
    zvariant::{OwnedFd, OwnedObjectPath},
};

const LOGIN: &str = "org.freedesktop.login1";
const LOGIN_PATH: &str = "/org/freedesktop/login1";
const MANAGER: &str = "org.freedesktop.login1.Manager";
const SESSION: &str = "org.freedesktop.login1.Session";
type Result<T> = std::result::Result<T, String>;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Action {
    Lock,
    Blank,
    KeepAwake,
    Suspend,
    Logout,
    Restart,
    Shutdown,
}
impl Action {
    pub fn from_kind(kind: &str) -> Option<Self> {
        Some(match kind {
            "session_lock" => Self::Lock,
            "screen_off" => Self::Blank,
            "keep_awake" => Self::KeepAwake,
            "session_sleep" => Self::Suspend,
            "session_logout" => Self::Logout,
            "session_restart" => Self::Restart,
            "session_shutdown" => Self::Shutdown,
            _ => return None,
        })
    }
    pub const fn requires_hold(self) -> bool {
        matches!(
            self,
            Self::Suspend | Self::Logout | Self::Restart | Self::Shutdown
        )
    }
    pub fn label(self) -> &'static str {
        match self {
            Self::Lock => "Lock screen",
            Self::Blank => "Blank screen",
            Self::KeepAwake => "Keep computer awake",
            Self::Suspend => "Suspend computer",
            Self::Logout => "Log out",
            Self::Restart => "Restart computer",
            Self::Shutdown => "Shut down computer",
        }
    }
    fn manager_method(self) -> Option<&'static str> {
        match self {
            Self::Suspend => Some("Suspend"),
            Self::Restart => Some("Reboot"),
            Self::Shutdown => Some("PowerOff"),
            _ => None,
        }
    }
}

fn system_bus() -> Result<Connection> {
    Builder::system()
        .map_err(|_| "Cannot connect to systemd-logind")?
        .method_timeout(Duration::from_secs(5))
        .build()
        .map_err(|_| "Cannot connect to systemd-logind".into())
}
fn manager(bus: &Connection) -> Result<Proxy<'_>> {
    Proxy::new(bus, LOGIN, LOGIN_PATH, MANAGER).map_err(|_| "systemd-logind is unavailable".into())
}
fn graphical_session(bus: &Connection) -> Result<OwnedObjectPath> {
    let manager = manager(bus)?;
    let mut candidates = Vec::new();
    if let Ok(path) =
        manager.call::<_, _, OwnedObjectPath>("GetSessionByPID", &(std::process::id(),))
    {
        candidates.push(path);
    }
    if let Ok(id) = env::var("XDG_SESSION_ID")
        && !id.is_empty()
        && let Ok(path) = manager.call::<_, _, OwnedObjectPath>("GetSession", &(id.as_str(),))
    {
        candidates.push(path);
    }
    if let Ok(path) = manager.call::<_, _, OwnedObjectPath>("GetSession", &("auto",)) {
        candidates.push(path);
    }
    candidates.dedup();
    for path in candidates {
        let Ok(session) = Proxy::new(bus, LOGIN, path.as_str(), SESSION) else {
            continue;
        };
        let user: Option<(u32, OwnedObjectPath)> = session.get_property("User").ok();
        let kind: Option<String> = session.get_property("Type").ok();
        if user.is_some_and(|(uid, _)| uid == unsafe { libc::getuid() })
            && kind
                .as_deref()
                .is_some_and(|kind| matches!(kind, "x11" | "wayland"))
        {
            drop(session);
            return Ok(path);
        }
    }
    Err("Could not identify your graphical desktop session".into())
}

fn blank_command(wayland: bool, desktop: &str) -> Result<Command> {
    let mut command = if !wayland {
        let mut command = Command::new("xset");
        command.args(["dpms", "force", "off"]);
        command
    } else if desktop
        .split(':')
        .any(|item| item.eq_ignore_ascii_case("KDE"))
    {
        let mut command = Command::new("kscreen-doctor");
        command.args(["--dpms", "off"]);
        command
    } else {
        return Err("Blank screen is available on X11 and KDE Wayland".into());
    };
    command
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    Ok(command)
}

struct Inhibitor {
    _fd: OwnedFd,
    screensaver: Option<(Connection, u32)>,
}
impl Inhibitor {
    fn acquire() -> Result<Self> {
        let bus = system_bus()?;
        let manager = manager(&bus)?;
        let fd: OwnedFd = manager
            .call(
                "Inhibit",
                &(
                    "idle:sleep",
                    "Streamlux",
                    "Keep computer awake action",
                    "block",
                ),
            )
            .map_err(|_| "The desktop did not accept the keep-awake request")?;
        // Desktop screen savers may implement idle detection independently of logind.
        let screensaver = (|| {
            let bus = Builder::session()
                .ok()?
                .method_timeout(Duration::from_secs(2))
                .build()
                .ok()?;
            let proxy = Proxy::new(
                &bus,
                "org.freedesktop.ScreenSaver",
                "/ScreenSaver",
                "org.freedesktop.ScreenSaver",
            )
            .ok()?;
            let cookie: u32 = proxy
                .call("Inhibit", &("Streamlux", "Keep computer awake action"))
                .ok()?;
            Some((bus, cookie))
        })();
        Ok(Self {
            _fd: fd,
            screensaver,
        })
    }
}
impl Drop for Inhibitor {
    fn drop(&mut self) {
        if let Some((bus, cookie)) = self.screensaver.take()
            && let Ok(proxy) = Proxy::new(
                &bus,
                "org.freedesktop.ScreenSaver",
                "/ScreenSaver",
                "org.freedesktop.ScreenSaver",
            )
        {
            let _ = proxy.call::<_, _, ()>("UnInhibit", &(cookie,));
        }
    }
}

#[derive(Default)]
pub struct Controller {
    inhibitor: Option<Inhibitor>,
}
impl Controller {
    pub fn awake(&self) -> bool {
        self.inhibitor.is_some()
    }
    /// A hold-required action is accepted only from the caller's validated release event.
    pub fn execute(&mut self, action: Action, confirmed: bool) -> Result<String> {
        if action.requires_hold() && !confirmed {
            return Err("Hold and release the assigned control to confirm".into());
        }
        match action {
            Action::KeepAwake => {
                if self.inhibitor.is_some() {
                    self.inhibitor = None;
                    return Ok("Automatic sleep restored".into());
                }
                self.inhibitor = Some(Inhibitor::acquire()?);
                return Ok("Keeping the computer awake".into());
            }
            Action::Blank => {
                let wayland = env::var("XDG_SESSION_TYPE").as_deref() != Ok("x11")
                    && env::var_os("WAYLAND_DISPLAY").is_some();
                let status = blank_command(
                    wayland,
                    &env::var("XDG_CURRENT_DESKTOP").unwrap_or_default(),
                )?
                .status()
                .map_err(|error| format!("Blank screen: {error}"))?;
                if !status.success() {
                    return Err("The desktop declined the blank screen request".into());
                }
            }
            Action::Lock | Action::Logout => {
                let bus = system_bus()?;
                let path = graphical_session(&bus)?;
                let session = Proxy::new(&bus, LOGIN, path.as_str(), SESSION)
                    .map_err(|_| "The graphical session is unavailable")?;
                session
                    .call::<_, _, ()>(
                        if action == Action::Lock {
                            "Lock"
                        } else {
                            "Terminate"
                        },
                        &(),
                    )
                    .map_err(|_| "The desktop declined the session action")?;
            }
            _ => {
                let bus = system_bus()?;
                let manager = manager(&bus)?;
                manager
                    .call::<_, _, ()>(
                        action.manager_method().ok_or("Invalid system action")?,
                        &(true,),
                    )
                    .map_err(|_| "The desktop declined the power action")?;
            }
        }
        Ok(format!("{} requested", action.label()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn hold_required_system_actions_cannot_reach_the_system_without_confirmation() {
        let mut controller = Controller::default();
        for action in [
            Action::Suspend,
            Action::Logout,
            Action::Restart,
            Action::Shutdown,
        ] {
            assert!(action.requires_hold());
            assert_eq!(
                controller.execute(action, false).unwrap_err(),
                "Hold and release the assigned control to confirm"
            );
        }
        assert_eq!(Action::Restart.manager_method(), Some("Reboot"));
        assert_eq!(Action::Shutdown.manager_method(), Some("PowerOff"));
        assert!(!Action::Lock.requires_hold());
    }
    #[test]
    fn blank_screen_uses_the_matching_desktop_backend() {
        let x11 = blank_command(false, "KDE").unwrap();
        assert_eq!(x11.get_program(), "xset");
        assert_eq!(x11.get_args().collect::<Vec<_>>(), ["dpms", "force", "off"]);
        let kde = blank_command(true, "KDE").unwrap();
        assert_eq!(kde.get_program(), "kscreen-doctor");
        assert_eq!(kde.get_args().collect::<Vec<_>>(), ["--dpms", "off"]);
        assert!(blank_command(true, "GNOME").is_err());
    }
}
