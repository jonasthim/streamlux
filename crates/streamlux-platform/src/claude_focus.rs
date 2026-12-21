//! Focus a verified running Claude session, or open a saved session in a terminal.
use crate::claude::{Session, session_pids, valid_id};
use std::{
    env,
    fs::OpenOptions,
    io::{Read, Write},
    os::{
        fd::AsRawFd,
        unix::{
            fs::{MetadataExt, OpenOptionsExt, PermissionsExt},
            net::UnixStream,
        },
    },
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    time::Duration,
};
use x11rb::{
    connection::Connection as _,
    protocol::xproto::{Atom, AtomEnum, ClientMessageEvent, ConnectionExt, EventMask, Window},
};
use zbus::{
    blocking::{Connection, Proxy, connection::Builder, fdo::DBusProxy},
    message::Header,
};

const NO_WINDOW: &str = "no-application-window";
type Result<T> = std::result::Result<T, String>;

#[derive(Debug)]
struct Candidate {
    window: Window,
    title: String,
    pid: Option<u32>,
}
fn select_window(windows: &[Candidate], session: &Session, pids: &[u32]) -> Option<Window> {
    let title = session.title.to_lowercase();
    let identity = session.identity.to_ascii_lowercase();
    let mut exact = Vec::new();
    let mut titled = Vec::new();
    let mut owned = Vec::new();
    for window in windows {
        let caption = window.title.to_lowercase();
        let owns = window.pid.is_some_and(|pid| pids.contains(&pid));
        if owns {
            owned.push(window.window);
        }
        if caption.contains(&identity) {
            exact.push(window.window);
        } else if title.chars().count() >= 4
            && caption.contains(&title)
            && (owns || caption.contains("claude"))
        {
            titled.push(window.window);
        }
    }
    let named = if exact.is_empty() { &titled } else { &exact };
    let preferred: Vec<_> = named
        .iter()
        .filter(|window| owned.contains(window))
        .copied()
        .collect();
    let matches = if !preferred.is_empty() {
        &preferred
    } else if !exact.is_empty() {
        &exact
    } else if !owned.is_empty() {
        &owned
    } else {
        &titled
    };
    if matches.len() == 1 {
        Some(matches[0])
    } else {
        None
    }
}

fn x11_focus(session: &Session, pids: &[u32]) -> Result<bool> {
    let (connection, screen) = x11rb::connect(None).map_err(|_| "Cannot connect to X11")?;
    let root = connection.setup().roots[screen].root;
    let atom = |name: &str| -> Result<Atom> {
        connection
            .intern_atom(false, name.as_bytes())
            .map_err(|_| "Cannot query X11 atom")?
            .reply()
            .map(|reply| reply.atom)
            .map_err(|_| "Cannot query X11 atom".into())
    };
    let clients = atom("_NET_CLIENT_LIST")?;
    let active = atom("_NET_ACTIVE_WINDOW")?;
    let pid = atom("_NET_WM_PID")?;
    let name = atom("_NET_WM_NAME")?;
    let wm_name = atom("WM_NAME")?;
    let property = |window: Window, property: Atom, count: u32| {
        connection
            .get_property(false, window, property, AtomEnum::ANY, 0, count)
            .ok()?
            .reply()
            .ok()
    };
    let windows = property(root, clients, 4096)
        .and_then(|reply| Some(reply.value32()?.collect::<Vec<_>>()))
        .unwrap_or_default();
    let mut candidates = Vec::new();
    for window in windows {
        let title = property(window, name, 1024)
            .filter(|reply| !reply.value.is_empty())
            .or_else(|| property(window, wm_name, 1024))
            .map(|reply| {
                String::from_utf8_lossy(&reply.value)
                    .trim_end_matches('\0')
                    .into()
            })
            .unwrap_or_default();
        let owner = property(window, pid, 1).and_then(|reply| reply.value32()?.next());
        candidates.push(Candidate {
            window,
            title,
            pid: owner,
        });
    }
    let Some(window) = select_window(&candidates, session, pids) else {
        return Ok(false);
    };
    let previous = property(root, active, 1)
        .and_then(|reply| reply.value32()?.next())
        .unwrap_or(0);
    if previous == window {
        return Ok(true);
    }
    let event = ClientMessageEvent::new(32, window, active, [2, 0, previous, 0, 0]);
    connection
        .send_event(
            false,
            root,
            EventMask::SUBSTRUCTURE_REDIRECT | EventMask::SUBSTRUCTURE_NOTIFY,
            event,
        )
        .map_err(|_| "Cannot request X11 window activation")?
        .check()
        .map_err(|_| "X11 window activation failed")?;
    connection
        .flush()
        .map_err(|_| "Cannot flush X11 focus request")?;
    Ok(true)
}

fn runtime_dir() -> Result<PathBuf> {
    env::var_os("XDG_RUNTIME_DIR")
        .map(PathBuf::from)
        .ok_or_else(|| "The desktop runtime directory is unavailable".into())
}
pub(crate) fn desktop_bus() -> Result<Connection> {
    Builder::session()
        .map_err(|_| "Cannot connect to the desktop session bus")?
        .method_timeout(Duration::from_secs(3))
        .build()
        .map_err(|_| "Cannot connect to the desktop session bus".into())
}

pub(crate) fn gnome_token(display: &str) -> Result<String> {
    let basename = Path::new(display)
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or("Invalid Wayland display")?;
    let token_path = runtime_dir()?.join(format!("streamlux-window-{basename}.token"));
    let missing =
        "Install or reload Streamlux App Profiles in GNOME to control application windows";
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(token_path)
        .map_err(|_| missing)?;
    let metadata = file.metadata().map_err(|_| missing)?;
    if !metadata.is_file() || metadata.uid() != unsafe { libc::getuid() } || metadata.len() > 4096 {
        return Err(missing.into());
    }
    let mut token = String::new();
    file.take(4097)
        .read_to_string(&mut token)
        .map_err(|_| missing)?;
    if token.is_empty() || token.len() > 4096 {
        return Err(missing.into());
    }
    Ok(token)
}

fn gnome_focus(display: &str, session: &Session, pids: &[u32]) -> Result<bool> {
    if pids.is_empty() {
        return Ok(false);
    }
    let token = gnome_token(display)?;
    let missing = "GNOME window control is unavailable";
    let bus = desktop_bus()?;
    let proxy = Proxy::new(
        &bus,
        "org.gnome.Shell",
        "/dev/streamlux/GnomeFocus",
        "dev.streamlux.GnomeFocus",
    )
    .map_err(|_| missing)?;
    let result: String = proxy
        .call(
            "FocusClaudeSession",
            &(
                display,
                token.as_str(),
                session.identity.as_str(),
                session.title.as_str(),
                pids,
            ),
        )
        .map_err(|_| missing)?;
    match result.as_str() {
        "" => Ok(true),
        NO_WINDOW => Ok(false),
        _ => Err(result),
    }
}

fn compositor_pid(display: &str) -> Result<u32> {
    let path = Path::new(display);
    let path = if path.is_absolute() {
        path.to_path_buf()
    } else {
        runtime_dir()?.join(path)
    };
    let socket = UnixStream::connect(path).map_err(|_| "Cannot identify the Wayland compositor")?;
    let mut credentials: libc::ucred = unsafe { std::mem::zeroed() };
    let mut length = std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    let result = unsafe {
        libc::getsockopt(
            socket.as_raw_fd(),
            libc::SOL_SOCKET,
            libc::SO_PEERCRED,
            (&mut credentials as *mut libc::ucred).cast(),
            &mut length,
        )
    };
    if result != 0 || credentials.pid <= 0 || credentials.uid != unsafe { libc::getuid() } {
        return Err("Cannot verify the Wayland compositor".into());
    }
    Ok(credentials.pid as u32)
}

struct Callback {
    owner: String,
    stopped: Arc<AtomicBool>,
    result: mpsc::SyncSender<String>,
}
impl Callback {
    fn verified(&self, header: &Header<'_>) -> zbus::fdo::Result<()> {
        if header
            .sender()
            .is_some_and(|sender| sender.as_str() == self.owner)
        {
            Ok(())
        } else {
            Err(zbus::fdo::Error::AccessDenied(
                "Only the verified KWin owner may respond".into(),
            ))
        }
    }
}
#[zbus::interface(name = "dev.streamlux.WindowPlacement")]
impl Callback {
    fn ready(&self, #[zbus(header)] header: Header<'_>) -> zbus::fdo::Result<bool> {
        self.verified(&header)?;
        Ok(!self.stopped.load(Ordering::Acquire))
    }
    fn result(&self, result: String, #[zbus(header)] header: Header<'_>) -> zbus::fdo::Result<()> {
        self.verified(&header)?;
        let _ = self.result.try_send(result);
        Ok(())
    }
}

const KWIN_FOCUS: &str = r#"
function complete(message) { callDBus(@BUS@, @PATH@, "dev.streamlux.WindowPlacement", "Result", message); }
function focusSession(ready) {
    if (!ready) return;
    try {
        const [identity, title, pids] = @SESSION@;
        const windows = workspace.windowList().filter(w => w.normalWindow);
        const caption = w => String(w.caption || "").toLowerCase();
        const exact = windows.filter(w => caption(w).includes(identity));
        const owned = windows.filter(w => pids.includes(w.pid));
        const titles = windows.filter(w => title.length >= 4 && caption(w).includes(title) && (owned.includes(w) || caption(w).includes("claude")));
        const named = exact.length ? exact : titles;
        const preferred = named.filter(w => owned.includes(w));
        const matches = preferred.length ? preferred : exact.length ? exact : owned.length ? owned : titles;
        if (matches.length !== 1) { complete("no-application-window"); return; }
        const target = matches[0];
        if (workspace.activeWindow === target) { complete(""); return; }
        let finished = false;
        function activated(window) {
            if (!finished && window === target) {
                finished = true;
                workspace.windowActivated.disconnect(activated);
                complete("");
            }
        }
        workspace.windowActivated.connect(activated);
        target.minimized = false;
        workspace.activeWindow = target;
        activated(workspace.activeWindow);
    } catch (error) { complete("KDE could not bring the Claude Code session forward"); }
}
callDBus(@BUS@, @PATH@, "dev.streamlux.WindowPlacement", "Ready", focusSession);
"#;

fn kde_focus(
    display: &str,
    session: &Session,
    pids: &[u32],
    stopped: &Arc<AtomicBool>,
) -> Result<bool> {
    let source = KWIN_FOCUS.replace(
        "@SESSION@",
        &serde_json::json!([
            session.identity.to_ascii_lowercase(),
            session.title.to_lowercase(),
            pids
        ])
        .to_string(),
    );
    run_kwin_script(display, &source, stopped)
}

pub(crate) fn run_kwin_script(
    display: &str,
    source: &str,
    stopped: &Arc<AtomicBool>,
) -> Result<bool> {
    let expected = compositor_pid(display)?;
    let bus = desktop_bus()?;
    let dbus = DBusProxy::new(&bus).map_err(|_| "Cannot inspect the KDE compositor")?;
    let owner = match dbus.get_name_owner("org.kde.KWin".try_into().unwrap()) {
        Ok(owner) => owner,
        Err(_) => return Ok(false),
    };
    let actual = dbus
        .get_connection_unix_process_id(
            owner
                .as_str()
                .try_into()
                .map_err(|_| "Invalid KWin owner")?,
        )
        .map_err(|_| "Cannot verify the KDE compositor")?;
    if actual != expected {
        return Err("KDE window control belongs to a different display".into());
    }
    let token = uuid::Uuid::new_v4().simple().to_string();
    let path = format!("/dev/streamlux/WindowPlacement/{token}");
    let name = format!("streamlux-window-{token}");
    let (sender, receiver) = mpsc::sync_channel(1);
    bus.object_server()
        .at(
            path.as_str(),
            Callback {
                owner: owner.to_string(),
                stopped: Arc::clone(stopped),
                result: sender,
            },
        )
        .map_err(|_| "Cannot register the KDE focus callback")?;
    let source = source
        .replace(
            "@BUS@",
            &serde_json::json!(bus.unique_name().ok_or("Missing D-Bus identity")?.as_str())
                .to_string(),
        )
        .replace("@PATH@", &serde_json::json!(path).to_string());
    let mut file = tempfile::Builder::new()
        .prefix("streamlux-window-")
        .suffix(".js")
        .tempfile()
        .map_err(|_| "Cannot create KDE window control script")?;
    file.write_all(source.as_bytes())
        .map_err(|_| "Cannot write KDE window control script")?;
    file.flush()
        .map_err(|_| "Cannot write KDE window control script")?;
    let script_path = file.path().to_str().ok_or("Invalid KDE script path")?;
    let scripting = Proxy::new(&bus, owner.as_str(), "/Scripting", "org.kde.kwin.Scripting")
        .map_err(|_| "Cannot access KDE scripting")?;
    let result = (|| {
        let script: i32 = scripting
            .call("loadScript", &(script_path, name.as_str()))
            .map_err(|_| "KDE could not load the window control script")?;
        if script < 0 {
            return Err("KDE declined the window control script".into());
        }
        let script_path = format!("/Scripting/Script{script}");
        let proxy = Proxy::new(
            &bus,
            owner.as_str(),
            script_path.as_str(),
            "org.kde.kwin.Script",
        )
        .map_err(|_| "Cannot access KDE window script")?;
        proxy
            .call::<_, _, ()>("run", &())
            .map_err(|_| "KDE could not start the window control script")?;
        let result = receiver
            .recv_timeout(Duration::from_secs(3))
            .map_err(|_| "KDE did not confirm the window control request")?;
        match result.as_str() {
            "" => Ok(true),
            NO_WINDOW => Ok(false),
            _ => Err(result),
        }
    })();
    let _ = scripting.call::<_, _, bool>("unloadScript", &(name.as_str(),));
    let _ = bus.object_server().remove::<Callback, _>(path.as_str());
    result
}

fn executable(path: &Path) -> bool {
    path.metadata()
        .is_ok_and(|info| info.is_file() && info.permissions().mode() & 0o111 != 0)
}
fn find_program(name: &str) -> Option<PathBuf> {
    env::var_os("PATH").and_then(|value| {
        env::split_paths(&value)
            .map(|path| path.join(name))
            .find(|file| executable(file))
    })
}
fn resume_command(identity: &str) -> Result<Command> {
    if !valid_id(identity) {
        return Err("Invalid Claude Code session ID".into());
    }
    let cli = find_program("claude")
        .or_else(|| {
            env::var_os("HOME")
                .map(PathBuf::from)
                .map(|home| home.join(".local/bin/claude"))
                .filter(|path| executable(path))
        })
        .ok_or("Install Claude Code to open a session")?;
    for (terminal, arguments) in [
        ("xdg-terminal-exec", &[][..]),
        ("konsole", &["-e"][..]),
        ("gnome-terminal", &["--"][..]),
        ("ghostty", &["-e"][..]),
        ("kitty", &[][..]),
        ("alacritty", &["-e"][..]),
        ("xterm", &["-e"][..]),
    ] {
        if let Some(program) = find_program(terminal) {
            let mut command = Command::new(program);
            command
                .args(arguments)
                .arg(&cli)
                .args(["--resume", identity]);
            return Ok(command);
        }
    }
    Err("Install a supported terminal to open a Claude Code session".into())
}

pub fn open(session: &Session, focus_only: bool, stopped: &Arc<AtomicBool>) -> Result<String> {
    if stopped.load(Ordering::Acquire) {
        return Err("Claude Code session request canceled".into());
    }
    if !valid_id(&session.identity) {
        return Err("Invalid Claude Code session ID".into());
    }
    let pids = session_pids(session, Path::new("/proc"));
    let session_type = env::var("XDG_SESSION_TYPE").unwrap_or_default();
    let wayland = env::var("WAYLAND_DISPLAY")
        .ok()
        .filter(|value| !value.is_empty() && session_type != "x11");
    let focused = if let Some(display) = wayland {
        if env::var("XDG_CURRENT_DESKTOP")
            .unwrap_or_default()
            .to_ascii_lowercase()
            .contains("gnome")
        {
            gnome_focus(&display, session, &pids)?
        } else {
            kde_focus(&display, session, &pids, stopped)?
        }
    } else if env::var_os("DISPLAY").is_some() {
        x11_focus(session, &pids)?
    } else {
        false
    };
    if focused {
        return Ok(format!("Focused Claude Code session · {}", session.title));
    }
    if !session_pids(session, Path::new("/proc")).is_empty() {
        return Err(
            "This Claude Code session is running. Streamlux could not identify its terminal window"
                .into(),
        );
    }
    if focus_only {
        return Err("That Claude Code session is no longer running".into());
    }
    if stopped.load(Ordering::Acquire) {
        return Err("Claude Code session request canceled".into());
    }
    let mut command = resume_command(&session.identity)?;
    if !session.directory.is_empty() && Path::new(&session.directory).is_dir() {
        command.current_dir(&session.directory);
    }
    let mut child = command
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| "Could not open Claude Code in a terminal")?;
    std::thread::spawn(move || {
        let _ = child.wait();
    });
    Ok(format!("Opened Claude Code session · {}", session.title))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::claude::State;
    fn session() -> Session {
        Session {
            identity: "30458b02-a38e-4e78-9ff2-b2b1ef349070".into(),
            title: "Project".into(),
            directory: "/tmp".into(),
            state: State::Working,
            question: String::new(),
            tokens: 0,
            modified: 0,
            processes: Vec::new(),
            input_tokens: None,
            timestamped_input: None,
        }
    }
    #[test]
    #[ignore = "requires isolated X11 window fixture"]
    fn private_x11_focus_sends_ewmh_activation_to_the_selected_window() {
        use x11rb::{
            protocol::{
                Event,
                xproto::{ChangeWindowAttributesAux, CreateWindowAux, WindowClass},
            },
            wrapper::ConnectionExt as _,
        };
        assert_eq!(
            env::var("STREAMLUX_PRIVATE_FOCUS_FIXTURE").as_deref(),
            Ok("1")
        );
        let (connection, screen) = x11rb::connect(None).unwrap();
        let root = connection.setup().roots[screen].root;
        connection
            .change_window_attributes(
                root,
                &ChangeWindowAttributesAux::new().event_mask(EventMask::SUBSTRUCTURE_NOTIFY),
            )
            .unwrap()
            .check()
            .unwrap();
        let atom = |name: &str| {
            connection
                .intern_atom(false, name.as_bytes())
                .unwrap()
                .reply()
                .unwrap()
                .atom
        };
        let target = connection.generate_id().unwrap();
        let other = connection.generate_id().unwrap();
        for (window, title, pid) in [(target, "Project", 81), (other, "Unrelated", 81)] {
            connection
                .create_window(
                    x11rb::COPY_DEPTH_FROM_PARENT,
                    window,
                    root,
                    0,
                    0,
                    100,
                    100,
                    0,
                    WindowClass::INPUT_OUTPUT,
                    0,
                    &CreateWindowAux::new(),
                )
                .unwrap()
                .check()
                .unwrap();
            connection
                .change_property8(
                    x11rb::protocol::xproto::PropMode::REPLACE,
                    window,
                    atom("_NET_WM_NAME"),
                    atom("UTF8_STRING"),
                    title.as_bytes(),
                )
                .unwrap()
                .check()
                .unwrap();
            connection
                .change_property32(
                    x11rb::protocol::xproto::PropMode::REPLACE,
                    window,
                    atom("_NET_WM_PID"),
                    AtomEnum::CARDINAL,
                    &[pid],
                )
                .unwrap()
                .check()
                .unwrap();
            connection.map_window(window).unwrap().check().unwrap();
        }
        connection
            .change_property32(
                x11rb::protocol::xproto::PropMode::REPLACE,
                root,
                atom("_NET_CLIENT_LIST"),
                AtomEnum::WINDOW,
                &[target, other],
            )
            .unwrap()
            .check()
            .unwrap();
        connection
            .change_property32(
                x11rb::protocol::xproto::PropMode::REPLACE,
                root,
                atom("_NET_ACTIVE_WINDOW"),
                AtomEnum::WINDOW,
                &[other],
            )
            .unwrap()
            .check()
            .unwrap();
        assert!(x11_focus(&session(), &[81]).unwrap());
        let deadline = std::time::Instant::now() + Duration::from_secs(2);
        loop {
            if let Some(Event::ClientMessage(message)) = connection.poll_for_event().unwrap() {
                assert_eq!(message.window, target);
                assert_eq!(message.type_, atom("_NET_ACTIVE_WINDOW"));
                break;
            }
            assert!(
                std::time::Instant::now() < deadline,
                "activation message not delivered"
            );
            std::thread::sleep(Duration::from_millis(10));
        }
    }

    #[test]
    #[ignore = "requires isolated KDE Wayland window fixture"]
    fn private_kwin_activates_the_matching_session_window() {
        assert_eq!(
            env::var("STREAMLUX_PRIVATE_FOCUS_FIXTURE").as_deref(),
            Ok("1")
        );
        let display = env::var("WAYLAND_DISPLAY").unwrap();
        assert_eq!(display, "wayland-streamlux-claude-test");
        let stopped = Arc::new(AtomicBool::new(false));
        assert!(kde_focus(&display, &session(), &[], &stopped).unwrap());
        let mut missing = session();
        missing.identity = "00000000-0000-0000-0000-000000000001".into();
        missing.title = "Nonexistent local fixture window".into();
        assert!(!kde_focus(&display, &missing, &[], &stopped).unwrap());
    }

    #[test]
    fn owned_windows_win_and_ambiguous_titles_are_not_activated() {
        let mut windows = vec![
            Candidate {
                window: 10,
                title: "Project".into(),
                pid: Some(81),
            },
            Candidate {
                window: 20,
                title: "Unrelated tab".into(),
                pid: Some(81),
            },
            Candidate {
                window: 30,
                title: "Claude Project".into(),
                pid: Some(71),
            },
        ];
        assert_eq!(select_window(&windows, &session(), &[81]), Some(10));
        for window in &mut windows {
            window.title = "Claude Project".into();
        }
        assert_eq!(select_window(&windows, &session(), &[81]), None);
        windows[2].title = session().identity;
        assert_eq!(select_window(&windows, &session(), &[81]), Some(30));
    }
}
