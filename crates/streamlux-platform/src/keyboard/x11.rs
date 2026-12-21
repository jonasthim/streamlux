//! Resolve complete key plans against the active XKB layout, then emit through XTEST.
use super::{Request, Result, chord, macro_keys, typing};
use libloading::Library;
use std::{
    collections::{BTreeMap, BTreeSet},
    ffi::{CString, c_int, c_uint, c_ulong, c_void},
    ptr,
};
use x11rb::{
    connection::Connection as _,
    protocol::{
        xproto::{self, ConnectionExt as _},
        xtest,
    },
    rust_connection::RustConnection,
};

#[repr(C)]
#[derive(Default)]
struct XkbState {
    group: u8,
    locked_group: u8,
    base_group: u16,
    latched_group: u16,
    mods: u8,
    base_mods: u8,
    latched_mods: u8,
    locked_mods: u8,
    lookup: [u8; 5],
    pointer_buttons: u16,
}
struct Xlib {
    library: Library,
    display: *mut c_void,
    close: unsafe extern "C" fn(*mut c_void) -> c_int,
}
impl Xlib {
    fn open(display: &str) -> Result<Self> {
        // These are the stable Xlib C ABI functions. The library stays loaded until Display closes.
        unsafe {
            let library = Library::new("libX11.so.6").map_err(|error| error.to_string())?;
            let open = *library
                .get::<unsafe extern "C" fn(*const libc::c_char) -> *mut c_void>(b"XOpenDisplay\0")
                .map_err(|error| error.to_string())?;
            let close = *library
                .get::<unsafe extern "C" fn(*mut c_void) -> c_int>(b"XCloseDisplay\0")
                .map_err(|error| error.to_string())?;
            let name = CString::new(display).map_err(|_| "Invalid display name")?;
            let display = open(name.as_ptr());
            if display.is_null() {
                return Err("Cannot open X11 keyboard layout".into());
            }
            Ok(Self {
                library,
                display,
                close,
            })
        }
    }
    fn state(&self) -> Result<XkbState> {
        let mut state = XkbState::default();
        // XkbState matches XkbStateRec from the XKB C header.
        unsafe {
            let function = self
                .library
                .get::<unsafe extern "C" fn(*mut c_void, c_uint, *mut XkbState) -> c_int>(
                    b"XkbGetState\0",
                )
                .map_err(|error| error.to_string())?;
            if function(self.display, 0x0100, &mut state) != 0 {
                return Err("Cannot read active X11 XKB state".into());
            }
        }
        Ok(state)
    }
    fn modifier(&self, symbol: u32) -> Result<u32> {
        unsafe {
            let function = self
                .library
                .get::<unsafe extern "C" fn(*mut c_void, c_ulong) -> c_uint>(
                    b"XkbKeysymToModifiers\0",
                )
                .map_err(|error| error.to_string())?;
            Ok(function(self.display, symbol.into()))
        }
    }
    fn resolve(
        &self,
        symbol: u32,
        state: &XkbState,
        min: u8,
        max: u8,
        typing: bool,
    ) -> Result<(u8, Vec<u8>)> {
        let level3 = self.modifier(0xfe03)?;
        let locks = u32::from(state.locked_mods) & if typing { 0xff } else { !2 };
        let group = u32::from(state.group & 3) << 13;
        let mut levels = vec![(0, Vec::new()), (1, vec![0xffe1])];
        if level3 != 0 {
            levels.push((level3, vec![0xfe03]));
            levels.push((level3 | 1, vec![0xffe1, 0xfe03]));
        }
        // XkbLookupKeySym uses the core state encoding, including the active group.
        let lookup = unsafe {
            self.library.get::<unsafe extern "C" fn(*mut c_void,u8,c_uint,*mut c_uint,*mut c_ulong)->c_int>(b"XkbLookupKeySym\0").map_err(|error|error.to_string())?
        };
        let find = |symbol: u32, mask: u32| -> Option<u8> {
            (min..=max).find(|key| {
                let mut mods = 0;
                let mut result = 0;
                unsafe {
                    lookup(
                        self.display,
                        *key,
                        group | locks | mask,
                        &mut mods,
                        &mut result,
                    ) != 0
                        && result == c_ulong::from(symbol)
                }
            })
        };
        for (mask, implicit) in levels {
            if let Some(code) = find(symbol, mask) {
                let mods = implicit
                    .into_iter()
                    .map(|symbol| {
                        find(symbol, 0).ok_or("Required layout modifier is unavailable".to_owned())
                    })
                    .collect::<Result<Vec<_>>>()?;
                return Ok((code, mods));
            }
        }
        Err(format!(
            "Keysym {symbol:#x} is unavailable in the active X11 layout"
        ))
    }
}
impl Drop for Xlib {
    fn drop(&mut self) {
        if !self.display.is_null() {
            unsafe { (self.close)(self.display) };
            self.display = ptr::null_mut();
        }
    }
}

pub(super) struct Input {
    connection: RustConnection,
    layout: Xlib,
}
impl Input {
    pub fn connect(display: &str) -> Result<Self> {
        let (connection, _) = x11rb::connect(Some(display)).map_err(|error| error.to_string())?;
        let version = xtest::get_version(&connection, 2, 2)
            .map_err(|error| error.to_string())?
            .reply()
            .map_err(|error| error.to_string())?;
        if version.major_version < 2 {
            return Err("X11 XTEST is unavailable".into());
        }
        Ok(Self {
            connection,
            layout: Xlib::open(display)?,
        })
    }
    pub fn focus(&self) -> Result<u32> {
        Ok(self
            .connection
            .get_input_focus()
            .map_err(|error| error.to_string())?
            .reply()
            .map_err(|error| error.to_string())?
            .focus)
    }
    fn held(&self) -> Result<[u8; 32]> {
        Ok(self
            .connection
            .query_keymap()
            .map_err(|error| error.to_string())?
            .reply()
            .map_err(|error| error.to_string())?
            .keys)
    }
    fn resolve(&self, key: u32, state: &XkbState, typing: bool) -> Result<Vec<u8>> {
        let setup = self.connection.setup();
        let (code, mut keys) =
            self.layout
                .resolve(key, state, setup.min_keycode, setup.max_keycode, typing)?;
        if !keys.contains(&code) {
            keys.push(code);
        }
        Ok(keys)
    }
    pub fn shortcut_codes(&self, symbols: &[u32]) -> Result<Vec<u8>> {
        let state = self.layout.state()?;
        let mut result = Vec::new();
        for symbol in symbols {
            for code in self.resolve(*symbol, &state, false)? {
                if !result.contains(&code) {
                    result.push(code);
                }
            }
        }
        Ok(result)
    }
    fn fake(&self, code: u8, down: bool, button: bool) -> Result<()> {
        let event = match (button, down) {
            (false, true) => xproto::KEY_PRESS_EVENT,
            (false, false) => xproto::KEY_RELEASE_EVENT,
            (true, true) => xproto::BUTTON_PRESS_EVENT,
            (true, false) => xproto::BUTTON_RELEASE_EVENT,
        };
        xtest::fake_input(&self.connection, event, code, 0, 0, 0, 0, 0)
            .map_err(|error| error.to_string())?
            .check()
            .map_err(|error| error.to_string())
    }
    fn send(
        &self,
        events: Vec<(u8, bool)>,
        button: bool,
        canceled: &dyn Fn() -> bool,
    ) -> Result<()> {
        let mut pressed = Vec::new();
        let result = (|| {
            for (code, down) in events {
                if canceled() {
                    return Err("Keyboard action canceled".into());
                }
                if down && !pressed.contains(&code) {
                    pressed.push(code);
                }
                self.fake(code, down, button)?;
                if !down {
                    pressed.retain(|key| *key != code);
                }
            }
            Ok(())
        })();
        for code in pressed.into_iter().rev() {
            let _ = self.fake(code, false, button);
        }
        result
    }
    pub fn deliver(&self, request: &Request, canceled: &dyn Fn() -> bool) -> Result<()> {
        let held = self.held()?;
        let is_held = |code: u8| held[usize::from(code) / 8] & (1 << (code % 8)) != 0;
        let state = self.layout.state()?;
        let events = match request {
            Request::Shortcut { keys, repeat } => {
                if !(1..=64).contains(repeat) {
                    return Err("Shortcut repeat must be 1–64".into());
                }
                let mut codes = self.shortcut_codes(&chord(keys)?)?;
                let main = *codes.last().ok_or("Empty shortcut")?;
                if is_held(main) {
                    return Err("Release the shortcut key before triggering it".into());
                }
                codes.retain(|code| !is_held(*code));
                let mut events = Vec::new();
                for _ in 0..*repeat {
                    tap(&mut events, &codes);
                }
                events
            }
            Request::Type { text, enter } => {
                if held.iter().any(|byte| *byte != 0)
                    || state.base_mods != 0
                    || state.latched_mods != 0
                {
                    return Err("Release the keyboard before typing text".into());
                }
                let keys = typing(text, *enter)?;
                let mut mapping = BTreeMap::new();
                for key in &keys {
                    if !mapping.contains_key(key) {
                        mapping.insert(*key, self.resolve(*key, &state, true)?);
                    }
                }
                let mut events = Vec::new();
                for key in keys {
                    tap(&mut events, &mapping[&key]);
                }
                events
            }
            Request::Macro { events } => {
                let keys = macro_keys(events)?;
                let mut map = BTreeMap::new();
                for (key, _) in &keys {
                    if !map.contains_key(key) {
                        map.insert(*key, self.resolve(*key, &state, false)?);
                    }
                }
                plan_macro(&keys, &map, &is_held)?
            }
            Request::Scroll { axis, steps }
                if *axis <= 1 && steps.unsigned_abs() <= 128 && *steps != 0 =>
            {
                let button = match (*axis, *steps < 0) {
                    (0, true) => 4,
                    (0, false) => 5,
                    (1, true) => 6,
                    _ => 7,
                };
                return self.send(
                    (0..steps.unsigned_abs())
                        .flat_map(|_| [(button, true), (button, false)])
                        .collect(),
                    true,
                    canceled,
                );
            }
            _ => return Err("Invalid X11 keyboard action".into()),
        };
        self.send(events, false, canceled)
    }
}
fn tap(events: &mut Vec<(u8, bool)>, keys: &[u8]) {
    events.extend(keys.iter().map(|code| (*code, true)));
    events.extend(keys.iter().rev().map(|code| (*code, false)));
}
fn plan_macro(
    events: &[(u32, bool)],
    codes: &BTreeMap<u32, Vec<u8>>,
    held: &impl Fn(u8) -> bool,
) -> Result<Vec<(u8, bool)>> {
    if codes
        .values()
        .any(|keys| keys.last().is_some_and(|key| held(*key)))
    {
        return Err("Release the keys used by this macro before running it".into());
    }
    let mut owners = BTreeMap::<u8, usize>::new();
    let mut active = BTreeMap::new();
    let mut result = Vec::new();
    let mut planned = BTreeSet::new();
    for (symbol, down) in events {
        let keys = &codes[symbol];
        let main = *keys.last().ok_or("Invalid macro keycode")?;
        if *down {
            if let Some(previous) = active.get(&main) {
                if previous != symbol {
                    return Err("Two macro keys share an active X11 keycode".into());
                }
                result.push((main, true));
                continue;
            }
            active.insert(main, *symbol);
            for code in keys {
                let count = owners.entry(*code).or_default();
                if *count == 0 && !held(*code) {
                    result.push((*code, true));
                    planned.insert(*code);
                }
                *count += 1;
            }
        } else {
            if active.remove(&main) != Some(*symbol) {
                return Err("Invalid macro release".into());
            }
            for code in keys.iter().rev() {
                let count = owners
                    .get_mut(code)
                    .ok_or("Invalid macro modifier ownership")?;
                *count = count
                    .checked_sub(1)
                    .ok_or("Invalid macro modifier release")?;
                if *count == 0 && planned.remove(code) {
                    result.push((*code, false));
                }
            }
        }
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn macro_plan_preserves_shared_implicit_modifiers() {
        let codes = BTreeMap::from([(1, vec![50]), (2, vec![50, 38]), (3, vec![50, 56])]);
        let events = vec![
            (1, true),
            (2, true),
            (3, true),
            (2, false),
            (1, false),
            (3, false),
        ];
        assert_eq!(
            plan_macro(&events, &codes, &|_| false).unwrap(),
            vec![
                (50, true),
                (38, true),
                (56, true),
                (38, false),
                (56, false),
                (50, false)
            ]
        );
        assert!(plan_macro(&events, &codes, &|key| key == 38).is_err());
    }
    #[test]
    #[ignore = "requires private Xvfb display"]
    fn private_x11_keyboard_sends_ordered_events_and_preserves_held_keys() {
        use x11rb::protocol::{
            Event,
            xproto::{CreateWindowAux, EventMask, InputFocus, WindowClass},
        };
        let display = std::env::var("DISPLAY").unwrap();
        let (connection, screen) = x11rb::connect(Some(&display)).unwrap();
        let root = connection.setup().roots[screen].root;
        let window = connection.generate_id().unwrap();
        connection
            .create_window(
                0,
                window,
                root,
                0,
                0,
                100,
                100,
                0,
                WindowClass::INPUT_OUTPUT,
                0,
                &CreateWindowAux::new().event_mask(
                    EventMask::KEY_PRESS
                        | EventMask::KEY_RELEASE
                        | EventMask::BUTTON_PRESS
                        | EventMask::BUTTON_RELEASE,
                ),
            )
            .unwrap()
            .check()
            .unwrap();
        connection.map_window(window).unwrap().check().unwrap();
        connection
            .set_input_focus(InputFocus::PARENT, window, 0u32)
            .unwrap()
            .check()
            .unwrap();
        connection
            .warp_pointer(0u32, window, 0, 0, 0, 0, 20, 20)
            .unwrap()
            .check()
            .unwrap();
        let input = Input::connect(&display).unwrap();
        let codes = input.shortcut_codes(&[0xffe3, 0x61]).unwrap();
        let (ctrl, a) = (codes[0], codes[1]);
        input
            .deliver(
                &Request::Shortcut {
                    keys: vec!["Control_L".into(), "a".into()],
                    repeat: 1,
                },
                &|| false,
            )
            .unwrap();
        let mut observed = Vec::new();
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
        while observed.len() < 4 && std::time::Instant::now() < deadline {
            match connection.poll_for_event().unwrap() {
                Some(Event::KeyPress(event)) => observed.push((event.detail, true)),
                Some(Event::KeyRelease(event)) => observed.push((event.detail, false)),
                _ => std::thread::sleep(std::time::Duration::from_millis(1)),
            }
        }
        assert_eq!(
            observed,
            vec![(ctrl, true), (a, true), (a, false), (ctrl, false)]
        );
        input
            .deliver(
                &Request::Type {
                    text: "Aa!".into(),
                    enter: false,
                },
                &|| false,
            )
            .unwrap();
        let mut count = 0;
        while let Some(event) = connection.poll_for_event().unwrap() {
            if matches!(event, Event::KeyPress(_) | Event::KeyRelease(_)) {
                count += 1;
            }
        }
        assert_eq!(count, 10);
        input
            .deliver(
                &Request::Macro {
                    events: vec![
                        ("Control_L".into(), true),
                        ("a".into(), true),
                        ("a".into(), false),
                        ("Control_L".into(), false),
                    ],
                },
                &|| false,
            )
            .unwrap();
        let keys = input.held().unwrap();
        assert!(keys.iter().all(|byte| *byte == 0));
        input.fake(ctrl, true, false).unwrap();
        input
            .deliver(
                &Request::Shortcut {
                    keys: vec!["Control_L".into(), "a".into()],
                    repeat: 1,
                },
                &|| false,
            )
            .unwrap();
        assert_ne!(
            input.held().unwrap()[usize::from(ctrl) / 8] & (1 << (ctrl % 8)),
            0
        );
        input.fake(ctrl, false, false).unwrap();
        input
            .deliver(&Request::Scroll { axis: 0, steps: -1 }, &|| false)
            .unwrap();
        let mut wheel = Vec::new();
        while let Some(event) = connection.poll_for_event().unwrap() {
            match event {
                Event::ButtonPress(event) => wheel.push((event.detail, true)),
                Event::ButtonRelease(event) => wheel.push((event.detail, false)),
                _ => {}
            }
        }
        assert_eq!(wheel, vec![(4, true), (4, false)]);
    }
}
