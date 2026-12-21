//! Native desktop keyboard delivery. The worker exclusively owns the input session.
mod portal;
mod portal_clipboard;
mod x11;
mod x11_clipboard;
use std::{collections::BTreeSet, env, time::Duration};
use xkbcommon_dl::{xkb_keysym_flags, xkbcommon_option};
use xkeysym::Keysym;

type Result<T> = std::result::Result<T, String>;
#[derive(Debug, Clone)]
pub enum Request {
    Shortcut {
        keys: Vec<String>,
        repeat: u32,
    },
    Type {
        text: String,
        enter: bool,
    },
    Paste {
        text: String,
        keys: Vec<String>,
        enter: bool,
    },
    Macro {
        events: Vec<(String, bool)>,
    },
    Scroll {
        axis: u32,
        steps: i32,
    },
    Enable,
    Disable,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Edge {
    Key(u32, bool),
    Scroll(u32, i32),
}
fn symbol(name: &str) -> Result<u32> {
    if name.is_empty() || name.len() > 48 || name.chars().any(char::is_control) {
        return Err("Invalid keyboard key name".into());
    }
    if name.chars().count() == 1 {
        return Ok(Keysym::from_char(name.chars().next().unwrap()).raw());
    }
    let xkb = xkbcommon_option().ok_or("libxkbcommon is required for keyboard actions")?;
    let name_c = std::ffi::CString::new(name).map_err(|_| "Invalid keyboard key name")?;
    // libxkbcommon accepts a NUL-terminated keysym name and returns zero for unknown names.
    let value = unsafe {
        (xkb.xkb_keysym_from_name)(name_c.as_ptr(), xkb_keysym_flags::XKB_KEYSYM_NO_FLAGS)
    };
    let value = if value == 0 {
        unsafe {
            (xkb.xkb_keysym_from_name)(
                name_c.as_ptr(),
                xkb_keysym_flags::XKB_KEYSYM_CASE_INSENSITIVE,
            )
        }
    } else {
        value
    };
    if value == 0 || value == 0xffffff {
        return Err(format!("Unknown keyboard key {name}"));
    }
    Ok(value)
}
fn chord(keys: &[String]) -> Result<Vec<u32>> {
    if keys.is_empty() || keys.len() > 9 {
        return Err("Choose one to nine shortcut keys".into());
    }
    let keys = keys
        .iter()
        .map(|name| symbol(name))
        .collect::<Result<Vec<_>>>()?;
    if keys.iter().copied().collect::<BTreeSet<_>>().len() != keys.len() {
        return Err("A shortcut cannot contain the same key twice".into());
    }
    Ok(keys)
}
fn typing(text: &str, enter: bool) -> Result<Vec<u32>> {
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    if text.is_empty() || text.chars().count() > 4096 {
        return Err("Type text requires 1–4096 characters".into());
    }
    let mut keys = Vec::new();
    for ch in text.chars() {
        let key = match ch {
            '\n' => 0xff0d,
            '\t' => 0xff09,
            _ if ch.is_control() => {
                return Err("Type text supports printable characters, line breaks and tabs".into());
            }
            _ => Keysym::from_char(ch).raw(),
        };
        if key == 0 {
            return Err("Text includes an unavailable Unicode keysym".into());
        }
        keys.push(key);
    }
    if enter {
        keys.push(0xff0d);
    }
    Ok(keys)
}
fn macro_keys(events: &[(String, bool)]) -> Result<Vec<(u32, bool)>> {
    if events.is_empty() || events.len() > 1023 {
        return Err("A key macro requires 1–1023 events".into());
    }
    let mut held = BTreeSet::new();
    let mut result = Vec::new();
    for (name, down) in events {
        let key = symbol(name)?;
        if *down {
            held.insert(key);
        } else if !held.remove(&key) {
            return Err(format!("Macro releases {name} before pressing it"));
        }
        result.push((key, *down));
    }
    if !held.is_empty() {
        return Err("Release every pressed macro key".into());
    }
    Ok(result)
}
fn edges(request: &Request) -> Result<Vec<Edge>> {
    Ok(match request {
        Request::Shortcut { keys, repeat } => {
            let keys = chord(keys)?;
            if !(1..=64).contains(repeat) {
                return Err("Shortcut repeat must be 1–64".into());
            }
            let mut events = Vec::new();
            for _ in 0..*repeat {
                events.extend(keys.iter().map(|key| Edge::Key(*key, true)));
                events.extend(keys.iter().rev().map(|key| Edge::Key(*key, false)));
            }
            events
        }
        Request::Type { text, enter } => typing(text, *enter)?
            .into_iter()
            .flat_map(|key| [Edge::Key(key, true), Edge::Key(key, false)])
            .collect(),
        Request::Macro { events } => macro_keys(events)?
            .into_iter()
            .map(|(key, down)| Edge::Key(key, down))
            .collect(),
        Request::Scroll { axis, steps }
            if *axis <= 1 && steps.unsigned_abs() <= 128 && *steps != 0 =>
        {
            vec![Edge::Scroll(*axis, *steps)]
        }
        Request::Scroll { .. } => {
            return Err("Choose a nonzero scroll amount of at most 128 steps".into());
        }
        _ => return Err("Unsupported keyboard event request".into()),
    })
}
fn wayland() -> bool {
    env::var("XDG_SESSION_TYPE").as_deref() == Ok("wayland")
        || (env::var("XDG_SESSION_TYPE").as_deref() != Ok("x11")
            && env::var_os("WAYLAND_DISPLAY").is_some_and(|display| !display.is_empty()))
}
fn local_display(display: &str) -> bool {
    display.starts_with(':') || display.starts_with("unix:")
}
#[derive(Default)]
pub struct Controller {
    portal: Option<portal::Session>,
    clipboard_portal: Option<portal::Session>,
    clipboard: Option<x11_clipboard::X11TextClipboard>,
}
impl Controller {
    pub fn enabled(&self) -> bool {
        self.portal.is_some()
            || self.clipboard_portal.is_some()
            || (!wayland() && env::var("DISPLAY").is_ok_and(|display| local_display(&display)))
    }
    pub fn poll(&mut self) {
        for session in [&mut self.portal, &mut self.clipboard_portal] {
            if session
                .as_mut()
                .is_some_and(|session| session.poll().is_err())
            {
                *session = None;
            }
        }
        if let Some(clipboard) = self.clipboard.as_mut()
            && clipboard.dispatch_pending().is_err()
        {
            self.clipboard = None;
        }
    }
    pub fn execute(&mut self, request: Request, canceled: &dyn Fn() -> bool) -> Result<String> {
        if canceled() {
            return Err("Keyboard action canceled".into());
        }
        if matches!(request, Request::Disable) {
            self.portal = None;
            self.clipboard_portal = None;
            return Ok("Desktop input session closed".into());
        }
        if wayland() {
            // Validate the request before prompting for access.
            if let Request::Paste { text, keys, enter } = request {
                if text.is_empty() || text.contains('\0') || text.len() > 256 * 1024 {
                    return Err("Paste requires nonempty UTF-8 within 256 KiB".into());
                }
                let keys = chord(&keys)?;
                if self.clipboard_portal.is_none() {
                    let session =
                        futures_lite::future::block_on(portal::Session::open(1, true, canceled))?;
                    // Keep an existing pointer grant only when the clipboard session lacks it.
                    if session.supports(2)
                        || self.portal.as_ref().is_some_and(|old| !old.supports(2))
                    {
                        self.portal = None;
                    }
                    self.clipboard_portal = Some(session);
                }
                return self
                    .clipboard_portal
                    .as_mut()
                    .expect("granted clipboard portal")
                    .paste(&text, &keys, enter, canceled);
            }
            let events = if matches!(request, Request::Enable) {
                Vec::new()
            } else {
                edges(&request)?
            };
            let devices = if matches!(request, Request::Scroll { .. }) {
                2
            } else {
                1
            };
            if let Some(session) = self
                .clipboard_portal
                .as_ref()
                .filter(|session| session.supports(devices))
            {
                session.deliver(&events, canceled)?;
            } else {
                if self
                    .portal
                    .as_ref()
                    .is_none_or(|session| !session.supports(devices))
                {
                    self.portal = Some(futures_lite::future::block_on(portal::Session::open(
                        devices, false, canceled,
                    ))?);
                }
                let result = self
                    .portal
                    .as_ref()
                    .expect("granted input portal")
                    .deliver(&events, canceled);
                if result.is_err() {
                    self.portal = None;
                }
                result?;
            }
            return Ok(if matches!(request, Request::Enable) {
                "Desktop input session enabled"
            } else {
                "Desktop input delivered"
            }
            .into());
        }
        let display = env::var("DISPLAY")
            .ok()
            .filter(|display| local_display(display))
            .ok_or("No local X11 display or Wayland session is available")?;
        if matches!(request, Request::Enable) {
            x11::Input::connect(&display)?;
            return Ok("X11 keyboard available".into());
        }
        if let Request::Paste { text, keys, enter } = request {
            if text.is_empty() || text.contains('\0') || text.len() > 65536 {
                return Err("Paste requires nonempty UTF-8 within 64 KiB".into());
            }
            let symbols = chord(&keys)?;
            let input = x11::Input::connect(&display)?;
            let focus = input.focus()?;
            let codes = input.shortcut_codes(&symbols)?;
            if self.clipboard.is_none() {
                self.clipboard = Some(
                    x11_clipboard::X11TextClipboard::connect(&display)
                        .map_err(|error| error.to_string())?,
                );
            }
            let clipboard = self.clipboard.as_mut().expect("clipboard");
            clipboard
                .prepare_with_keys(&text, codes)
                .map_err(|error| error.to_string())?;
            if canceled() {
                clipboard.discard_prepared_paste();
                return Err("Paste canceled".into());
            }
            clipboard
                .commit_paste()
                .map_err(|error| error.to_string())?;
            if enter && !canceled() {
                if input.focus()? != focus {
                    return Err("Paste target lost focus before Enter".into());
                }
                input.deliver(
                    &Request::Shortcut {
                        keys: vec!["Return".into()],
                        repeat: 1,
                    },
                    canceled,
                )?;
            }
            return Ok("Text pasted; clipboard restored".into());
        }
        x11::Input::connect(&display)?.deliver(&request, canceled)?;
        Ok("Desktop input delivered".into())
    }
}
// All portal calls and keyboard delivery execute on the dedicated worker, never the UI thread.
const PORTAL_CALL_TIMEOUT: Duration = Duration::from_secs(5);

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn input_plans_validate_all_keys_text_and_macro_releases_before_io() {
        assert_eq!(
            edges(&Request::Shortcut {
                keys: vec!["Control_R".into(), "a".into()],
                repeat: 1
            })
            .unwrap(),
            vec![
                Edge::Key(0xffe4, true),
                Edge::Key(0x61, true),
                Edge::Key(0x61, false),
                Edge::Key(0xffe4, false)
            ]
        );
        assert_eq!(
            typing("å\r\n\t", true).unwrap(),
            vec![0xe5, 0xff0d, 0xff09, 0xff0d]
        );
        assert!(typing("bad\0text", false).is_err());
        assert!(macro_keys(&[("a".into(), true)]).is_err());
        assert!(chord(&["Control_L".into(), "Control_L".into()]).is_err());
    }
}
