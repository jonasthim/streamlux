//! Application window operations use the desktop's compositor and graceful close protocols.
use crate::{
    applications::{Application, Catalog, desktop_key},
    claude_focus::{desktop_bus, gnome_token, run_kwin_script},
};
use std::{
    env,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};
use x11rb::{
    connection::Connection,
    protocol::xproto::{AtomEnum, ClientMessageEvent, ConnectionExt, EventMask},
};
use zbus::blocking::Proxy;

const KWIN: &str = r#"
function complete(message) { callDBus(@BUS@, @PATH@, "dev.streamlux.WindowPlacement", "Result", message); }
function control(ready) {
    if (!ready) return;
    try {
        const [id, aliases, close] = @APP@;
        const key = value => String(value || "").split("/").pop().replace(/\.desktop$/, "").toLowerCase();
        const matches = workspace.windowList().filter(w => w.normalWindow &&
            (key(w.desktopFileName) ? key(w.desktopFileName) === id :
             aliases.includes(key(w.resourceClass)) || aliases.includes(key(w.resourceName))));
        if (!matches.length) { complete("no-application-window"); return; }
        if (close) {
            const windows = matches.filter(w => w.closeable);
            if (!windows.length) { complete("No closable application windows"); return; }
            windows.forEach(w => w.closeWindow());
            complete(""); return;
        }
        if (matches.includes(workspace.activeWindow)) { complete(""); return; }
        const target = matches[matches.length - 1];
        let finished = false;
        function activated(window) {
            if (!finished && matches.includes(window)) {
                finished = true;
                workspace.windowActivated.disconnect(activated);
                complete("");
            }
        }
        workspace.windowActivated.connect(activated);
        target.minimized = false;
        workspace.activeWindow = target;
        activated(workspace.activeWindow);
    } catch (error) { complete("KDE could not control the application window"); }
}
callDBus(@BUS@, @PATH@, "dev.streamlux.WindowPlacement", "Ready", control);
"#;

fn x11_control(
    catalog: &Catalog,
    app: &Application,
    close: bool,
    stopped: &AtomicBool,
) -> Result<bool, String> {
    let (connection, screen) = x11rb::connect(None).map_err(|_| "Cannot connect to X11")?;
    let root = connection.setup().roots[screen].root;
    let atom = |name: &str| -> Result<u32, String> {
        connection
            .intern_atom(false, name.as_bytes())
            .map_err(|_| "Cannot query X11 atom")?
            .reply()
            .map(|reply| reply.atom)
            .map_err(|_| "Cannot query X11 atom".into())
    };
    let property = |window, property, count| {
        connection
            .get_property(false, window, property, AtomEnum::ANY, 0, count)
            .ok()?
            .reply()
            .ok()
    };
    let values = |window, atom, count| -> Vec<u32> {
        property(window, atom, count)
            .and_then(|reply| Some(reply.value32()?.collect()))
            .unwrap_or_default()
    };
    let clients = values(root, atom("_NET_CLIENT_LIST_STACKING")?, 4096);
    let clients = if clients.is_empty() {
        values(root, atom("_NET_CLIENT_LIST")?, 4096)
    } else {
        clients
    };
    let gtk = atom("_GTK_APPLICATION_ID")?;
    let kde = atom("_KDE_NET_WM_DESKTOP_FILE")?;
    let class = atom("WM_CLASS")?;
    let window_type = atom("_NET_WM_WINDOW_TYPE")?;
    let normal = atom("_NET_WM_WINDOW_TYPE_NORMAL")?;
    let aliases = catalog.aliases(app);
    let id = desktop_key(&app.id);
    let targets: Vec<_> = clients
        .into_iter()
        .rev()
        .filter(|window| {
            let types = values(*window, window_type, 16);
            if !types.is_empty() && !types.contains(&normal) {
                return false;
            }
            for prop in [gtk, kde] {
                if let Some(reply) = property(*window, prop, 2048) {
                    let key =
                        desktop_key(String::from_utf8_lossy(&reply.value).trim_end_matches('\0'));
                    if !key.is_empty() {
                        return key == id;
                    }
                }
            }
            property(*window, class, 2048).is_some_and(|reply| {
                reply
                    .value
                    .split(|byte| *byte == 0)
                    .any(|value| aliases.contains(&desktop_key(&String::from_utf8_lossy(value))))
            })
        })
        .collect();
    if targets.is_empty() {
        return Ok(false);
    }
    let active = atom("_NET_ACTIVE_WINDOW")?;
    let event_atom = if close {
        atom("_NET_CLOSE_WINDOW")?
    } else {
        active
    };
    if !values(root, atom("_NET_SUPPORTED")?, 4096).contains(&event_atom) {
        return Err("The X11 window manager does not support this request".into());
    }
    let previous = values(root, active, 1).first().copied().unwrap_or_default();
    if !close && targets.contains(&previous) {
        return Ok(true);
    }
    let protocols = atom("WM_PROTOCOLS")?;
    let delete = atom("WM_DELETE_WINDOW")?;
    let mut sent = false;
    for window in targets.iter().copied() {
        if stopped.load(Ordering::Acquire) {
            return Err("Window request canceled".into());
        }
        if close && !values(window, protocols, 32).contains(&delete) {
            continue;
        }
        let data = if close {
            [0, 2, 0, 0, 0]
        } else {
            [2, 0, previous, 0, 0]
        };
        connection
            .send_event(
                false,
                root,
                EventMask::SUBSTRUCTURE_REDIRECT | EventMask::SUBSTRUCTURE_NOTIFY,
                ClientMessageEvent::new(32, window, event_atom, data),
            )
            .map_err(|_| "Cannot send X11 window request")?
            .check()
            .map_err(|_| "X11 window request failed")?;
        sent = true;
        if !close {
            break;
        }
    }
    if !sent {
        return Err("No closable application windows".into());
    }
    connection
        .flush()
        .map_err(|_| "Cannot flush X11 window request")?;
    if close {
        return Ok(true);
    }
    let deadline = Instant::now() + Duration::from_millis(1200);
    while Instant::now() < deadline {
        if targets
            .iter()
            .any(|target| values(root, active, 1).contains(target))
        {
            return Ok(true);
        }
        if stopped.load(Ordering::Acquire) {
            break;
        }
        std::thread::sleep(Duration::from_millis(40));
    }
    Err("X11 did not confirm application focus".into())
}

pub fn control(
    catalog: &Catalog,
    app: &Application,
    close: bool,
    stopped: &Arc<AtomicBool>,
) -> Result<bool, String> {
    if stopped.load(Ordering::Acquire) {
        return Err("Window request canceled".into());
    }
    let wayland = env::var("WAYLAND_DISPLAY")
        .ok()
        .filter(|value| !value.is_empty() && env::var("XDG_SESSION_TYPE").as_deref() != Ok("x11"));
    if let Some(display) = wayland {
        if env::var("XDG_CURRENT_DESKTOP")
            .unwrap_or_default()
            .to_lowercase()
            .contains("gnome")
        {
            let token = gnome_token(&display)?;
            let bus = desktop_bus()?;
            let proxy = Proxy::new(
                &bus,
                "org.gnome.Shell",
                "/dev/streamlux/GnomeFocus",
                "dev.streamlux.GnomeFocus",
            )
            .map_err(|error| error.to_string())?;
            let method = if close {
                "CloseWindows"
            } else {
                "FocusApplication"
            };
            let result: String = proxy
                .call(method, &(display, app.id.as_str(), token))
                .map_err(|error| error.to_string())?;
            return match result.as_str() {
                "" => Ok(true),
                "no-application-window" => Ok(false),
                _ => Err(result),
            };
        }
        let source = KWIN.replace(
            "@APP@",
            &serde_json::json!([desktop_key(&app.id), catalog.aliases(app), close]).to_string(),
        );
        return run_kwin_script(&display, &source, stopped);
    }
    if env::var_os("DISPLAY").is_some() {
        return x11_control(catalog, app, close, stopped);
    }
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    #[ignore = "requires isolated KDE Wayland desktop fixture"]
    fn private_kwin_application_windows() {
        assert_eq!(
            env::var("STREAMLUX_PRIVATE_APP_FIXTURE").as_deref(),
            Ok("1")
        );
        assert_eq!(
            env::var("WAYLAND_DISPLAY").as_deref(),
            Ok("wayland-streamlux-app-test")
        );
        let catalog = Catalog::discover();
        let app = catalog.get("dev.streamlux.Fixture.desktop").unwrap();
        let stopped = Arc::new(AtomicBool::new(false));
        assert!(control(&catalog, app, false, &stopped).unwrap());
        assert!(control(&catalog, app, true, &stopped).unwrap());
        let deadline = Instant::now() + Duration::from_secs(3);
        loop {
            if !control(&catalog, app, false, &stopped).unwrap() {
                break;
            }
            assert!(Instant::now() < deadline, "fixture window did not close");
            std::thread::sleep(Duration::from_millis(100));
        }
        let other = catalog.get("dev.streamlux.Other.desktop").unwrap();
        assert!(control(&catalog, other, false, &stopped).unwrap());
    }
}
