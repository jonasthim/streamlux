//! SDK action contexts, launch management, runtime feedback and persistent settings delivery.
use crate::sdk_feedback::{Layout, Surface};
use base64::Engine as _;
use image::{ImageReader, RgbImage};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    path::{Path, PathBuf},
    sync::{Arc, mpsc},
    time::{Duration, Instant},
};
use streamlux_core::{
    Appearance, BindingEditor, BindingLocation, ControlAddress, DeckLayout, DialDirection,
    TitleStyle,
};
use streamlux_platform::{
    applications::RunningApps,
    desktop_instance::DeepLink,
    sdk_inspector::{self, Inspector},
    sdk_package::{self, BundledProfile, Catalog, Package, PendingUpdate, StagedPackage},
    sdk_resources,
    sdk_transport::{Event, Runtime, View, registration_info},
};
const MAX_IMAGE: usize = 8 * 1024 * 1024;
type Result<T> = std::result::Result<T, String>;
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Controller {
    Keypad,
    Encoder,
    Neo,
}
impl Controller {
    fn name(self) -> &'static str {
        match self {
            Self::Keypad => "Keypad",
            Self::Encoder => "Encoder",
            Self::Neo => "Neo",
        }
    }
    fn surface(self) -> Option<Surface> {
        match self {
            Self::Keypad => None,
            Self::Encoder => Some(Surface::Encoder),
            Self::Neo => Some(Surface::Neo),
        }
    }
}
#[derive(Clone, Debug)]
pub struct Desired {
    pub location: BindingLocation,
    pub multi: bool,
    pub binding: BindingEditor,
    pub controller: Controller,
}
impl Desired {
    pub fn collect(
        location: BindingLocation,
        binding: BindingEditor,
        controller: Controller,
        multi: bool,
        output: &mut Vec<Self>,
    ) {
        if binding.kind == "plugin" {
            if !output.iter().any(|choice| choice.location == location) {
                output.push(Self {
                    location,
                    binding,
                    controller,
                    multi,
                });
            }
        } else if crate::macro_runner::is_container(&binding.kind) || binding.kind == "key_gestures"
        {
            // Profile import validates depth, and the editor limits action trees.
            if location.path.len() >= 8 {
                return;
            }
            let multi = multi || crate::macro_runner::is_container(&binding.kind);
            for (index, child) in binding.steps().into_iter().enumerate() {
                Self::collect(
                    location.child(index),
                    child,
                    Controller::Keypad,
                    multi,
                    output,
                );
            }
        }
    }
}
#[derive(Clone, Default)]
pub struct Face {
    pub title: Option<String>,
    pub image: Option<Arc<RgbImage>>,
}
struct DefaultFace {
    face: Face,
    style: TitleStyle,
    show_title: bool,
}
pub struct DisplayFace {
    pub appearance: Appearance,
    pub image: Option<Arc<RgbImage>>,
}
fn trigger_descriptions(value: &Value, manifest: bool) -> BTreeMap<String, String> {
    [
        ("rotate", "Rotate"),
        ("push", "Push"),
        ("touch", "Touch"),
        ("longTouch", "LongTouch"),
    ]
    .into_iter()
    .filter_map(|(key, manifest_key)| {
        let text = value[if manifest { manifest_key } else { key }].as_str()?;
        let text: String = text
            .chars()
            .take(256)
            .filter(|ch| !ch.is_control() || ch.is_whitespace())
            .collect();
        let text = text.split_whitespace().collect::<Vec<_>>().join(" ");
        (!text.is_empty()).then(|| (key.to_owned(), text))
    })
    .collect()
}
struct Slot {
    device: String,
    desired: Desired,
    plugin: String,
    context: String,
    state: usize,
    resource_paths: Value,
    defaults: Vec<DefaultFace>,
    user_title_enabled: bool,
    pending_titles: BTreeSet<usize>,
    default_triggers: BTreeMap<String, String>,
    live_triggers: Option<BTreeMap<String, String>>,
    faces: BTreeMap<(usize, bool), Face>,
    layout: Option<Layout>,
    frames: Option<(Arc<RgbImage>, Arc<RgbImage>)>,
    background: Option<String>,
    encoder_icon: Option<String>,
    action_name: String,
    status: Option<(bool, Instant)>,
}
impl Slot {
    fn packet(&self, event: &str, extra: Value) -> Value {
        let coordinates = match self.desired.location.address {
            ControlAddress::Key { column, row } => json!({"column":column,"row":row}),
            ControlAddress::Dial { index, .. } => json!({"column":index,"row":0}),
            ControlAddress::Infobar => json!({"column":1,"row":0}),
        };
        let mut payload = json!({"settings":self.desired.binding.settings(),"controller":self.desired.controller.name(),"isInMultiAction":self.desired.multi,"resources":self.resource_paths,"state":self.state,"coordinates":coordinates});
        if self.desired.multi {
            payload
                .as_object_mut()
                .expect("payload object")
                .remove("coordinates");
            if matches!(event, "keyDown" | "keyUp") {
                payload["userDesiredState"] = json!(
                    self.desired
                        .binding
                        .plugin_multi_state()
                        .min(self.defaults.len() - 1)
                );
            }
        }
        if let Some(extra) = extra.as_object() {
            for (key, value) in extra {
                payload[key] = value.clone();
            }
        }
        json!({"event":event,"action":self.desired.binding.value,"context":self.context,"device":self.device,"payload":payload})
    }
    fn render_layout(&mut self, package: &Package) {
        let Some(layout) = &self.layout else {
            self.frames = None;
            return;
        };
        let default_title = self.default_title(self.state);
        let default_title = if default_title.is_empty() {
            &self.action_name
        } else {
            &default_title
        };
        let show_title = self.desired.controller == Controller::Neo || self.show_title(self.state);
        let custom_title = self.custom_title(self.state);
        let draw = |hardware| {
            let face = self.faces.get(&(self.state, hardware));
            Arc::new(
                layout.render(
                    self.background.as_deref(),
                    custom_title
                        .as_deref()
                        .or_else(|| face.and_then(|face| face.title.as_deref())),
                    default_title,
                    show_title,
                    face.and_then(|face| face.image.as_deref()),
                    |reference, width, height| {
                        let bytes = image_bytes(package, reference, &self.resource_paths)?;
                        decode_pixmap(&bytes, width, height)
                    },
                ),
            )
        };
        self.frames = Some((draw(false), draw(true)));
    }
    fn set_layout(&mut self, package: &Package, reference: &str) -> Result<()> {
        let surface = self
            .desired
            .controller
            .surface()
            .ok_or("Action has no SDK canvas")?;
        let mut layout = Layout::load(package, reference, surface)?;
        layout.with_icon(self.encoder_icon.as_deref());
        self.layout = Some(layout);
        self.render_layout(package);
        Ok(())
    }
    fn saved_face(&self, state: usize) -> Appearance {
        self.desired
            .binding
            .plugin_appearance(if self.defaults.len() == 1 {
                self.desired.binding.plugin_state()
            } else {
                state
            })
    }
    fn prefers_saved(&self) -> bool {
        self.desired.controller == Controller::Keypad
            && self.desired.binding.plugin_alternate().is_some()
    }
    fn default_title(&self, state: usize) -> String {
        let saved = self.saved_face(state);
        if self.user_title_enabled && !saved.title.is_empty() {
            saved.title
        } else {
            self.defaults[state].face.title.clone().unwrap_or_default()
        }
    }
    fn show_title(&self, state: usize) -> bool {
        if self.user_title_enabled {
            self.saved_face(state).show_title
        } else {
            self.defaults[state].show_title
        }
    }
    fn title_style(&self, state: usize) -> TitleStyle {
        let default = &self.defaults[state].style;
        let mut style = if self.user_title_enabled {
            self.saved_face(state).style.over(default)
        } else {
            default.clone()
        };
        style.position.get_or_insert_with(|| "bottom".into());
        style.family.get_or_insert_with(|| "DejaVu Sans".into());
        style.size.get_or_insert(12);
        style
    }
    fn custom_title(&self, state: usize) -> Option<String> {
        let saved = self.saved_face(state);
        let default = self.defaults[state]
            .face
            .title
            .as_deref()
            .unwrap_or(&self.action_name);
        // An imported manifest title or action name is a default; an edited or
        // alternate title is a user override and takes precedence over feedback.
        (self.user_title_enabled
            && !saved.title.is_empty()
            && (self.prefers_saved() || default != saved.title))
            .then_some(saved.title)
    }
    fn title(&self, state: usize, hardware: bool) -> String {
        self.custom_title(state)
            .or_else(|| {
                self.faces
                    .get(&(state, hardware))
                    .and_then(|face| face.title.clone())
            })
            .unwrap_or_else(|| self.default_title(state))
    }
    fn face(&self, hardware: bool) -> DisplayFace {
        let state = self.state;
        let saved = self.saved_face(state);
        let default = &self.defaults[state].face;
        let live = self
            .faces
            .get(&(state, hardware))
            .and_then(|face| face.image.clone());
        let image = if self.prefers_saved() && !saved.image.is_empty() {
            None
        } else {
            live.or_else(|| {
                saved
                    .image
                    .is_empty()
                    .then(|| default.image.clone())
                    .flatten()
            })
        };
        let title = self.title(state, hardware);
        let explicitly_empty = self
            .faces
            .get(&(state, hardware))
            .and_then(|face| face.title.as_deref())
            == Some("")
            && self.custom_title(state).is_none();
        DisplayFace {
            appearance: Appearance {
                title,
                image: if image.is_some() {
                    String::new()
                } else {
                    saved.image
                },
                show_title: self.show_title(state) && !explicitly_empty,
                style: self.title_style(state),
            },
            image,
        }
    }
    fn title_packet(&self, state: usize) -> Value {
        let style = self.title_style(state);
        let mut packet = self.packet("titleParametersDidChange",json!({
            "title":self.title(state,false),"state":state,
            "titleParameters":{"fontFamily":style.family.as_deref().unwrap_or("DejaVu Sans"),
            "fontSize":style.size.unwrap_or(12),"fontStyle":style.font_style.as_deref().unwrap_or("Regular"),
            "fontUnderline":style.underline.unwrap_or(false),"showTitle":self.show_title(state),
            "titleAlignment":style.position.as_deref().unwrap_or("bottom"),"titleColor":style.color.as_deref().unwrap_or("#ffffff")}
        }));
        let payload = packet["payload"].as_object_mut().expect("title payload");
        payload.remove("isInMultiAction");
        if self.defaults.len() == 1 {
            payload.remove("state");
        }
        packet
    }
    fn update_appearance(&mut self, choice: &Desired) -> bool {
        let mut changed = false;
        for state in 0..self.defaults.len() {
            let before = self.saved_face(state);
            let after = choice
                .binding
                .plugin_appearance(if self.defaults.len() == 1 {
                    choice.binding.plugin_state()
                } else {
                    state
                });
            changed |= before != after;
            if self.user_title_enabled
                && !self.desired.multi
                && (before.title != after.title
                    || before.show_title != after.show_title
                    || before.style != after.style)
            {
                if before.title != after.title
                    && !self.prefers_saved()
                    && choice.binding.plugin_alternate().is_none()
                {
                    for ((face_state, _), face) in &mut self.faces {
                        if *face_state == state {
                            face.title = None;
                        }
                    }
                }
                self.pending_titles.insert(state);
            }
        }
        changed
    }
}
pub enum Update {
    Settings {
        location: BindingLocation,
        action: String,
        settings: Value,
        previous: Option<Value>,
    },
    Resources {
        location: BindingLocation,
        action: String,
        resources: Value,
        previous: Option<Value>,
    },
    Globals {
        plugin: String,
        settings: Value,
    },
    SwitchProfile {
        plugin: String,
        profile: Option<BundledProfile>,
        page: Option<usize>,
    },
    Installed(Package),
    Status(String),
    Feedback,
}
struct Session {
    runtime: Runtime,
    view: View,
    connected: bool,
    monitored: BTreeSet<String>,
    pending_links: VecDeque<(String, Instant)>,
    receiver: mpsc::Receiver<Event>,
}
impl Session {
    fn start(package: &Package, view: View) -> Self {
        let (events, receiver) = mpsc::sync_channel(256);
        let runtime = Runtime::start(package.clone(), view.clone(), events);
        Self {
            runtime,
            view,
            connected: false,
            monitored: BTreeSet::new(),
            pending_links: VecDeque::new(),
            receiver,
        }
    }
}
struct InspectorSession {
    transport: Inspector,
    plugin: String,
    context: String,
    appearance: Value,
    connected: bool,
}
/// A short-lived record for SDK persistence messages in flight during disappearance.
struct Retired {
    location: BindingLocation,
    plugin: String,
    context: String,
    binding: BindingEditor,
    expires: Instant,
}
struct RememberedState {
    location: BindingLocation,
    device: String,
    plugin: String,
    action: String,
    controller: Controller,
    initial: usize,
    state: usize,
}
impl RememberedState {
    fn matches(&self, choice: &Desired, device: &str, plugin: &str) -> bool {
        self.location.same_slot(&choice.location)
            && self.device == device
            && self.plugin == plugin
            && self.action == choice.binding.value
            && self.controller == choice.controller
            && self.initial == choice.binding.plugin_state()
    }
    fn from_slot(slot: &Slot) -> Self {
        Self {
            location: slot.desired.location.clone(),
            device: slot.device.clone(),
            plugin: slot.plugin.clone(),
            action: slot.desired.binding.value.clone(),
            controller: slot.desired.controller,
            initial: slot.desired.binding.plugin_state(),
            state: slot.state,
        }
    }
}
pub struct Host {
    directory: PathBuf,
    inspector: Option<InspectorSession>,
    pub catalog: Catalog,
    slots: Vec<Slot>,
    retired: VecDeque<Retired>,
    states: VecDeque<RememberedState>,
    sessions: BTreeMap<String, Session>,
    pending: BTreeMap<String, (PendingUpdate, bool)>,
    failures: BTreeMap<String, String>,
    logs: BTreeMap<String, VecDeque<String>>,
    globals: BTreeMap<String, Value>,
    devices: Vec<Value>,
}
fn text<'a>(value: &'a Value, key: &str) -> Option<&'a str> {
    value.get(key).and_then(Value::as_str)
}
pub fn device_type(layout: &DeckLayout) -> u32 {
    let name = layout.name.to_lowercase();
    if layout.infobar {
        9
    } else if name.contains("+ xl") || name.contains("plus xl") {
        13
    } else if name.contains("studio") {
        10
    } else if name.contains("galleon") {
        12
    } else if name.contains("neo") {
        9
    } else if name.contains("pedal") {
        5
    } else if name.contains("mobile") {
        3
    } else if name.contains("scuf") {
        8
    } else if name.contains("gkeys") {
        4
    } else if name.contains("voyager") {
        6
    } else if name.contains("virtual stream deck") {
        11
    } else if name.contains("mini") {
        1
    } else if name.contains("xl") {
        2
    } else if layout.dials > 0 {
        7
    } else {
        0
    }
}
pub fn device(id: &str, layout: &DeckLayout) -> Value {
    json!({"id":id,"name":layout.name,"type":device_type(layout),"size":{"columns":layout.columns,"rows":layout.rows}})
}
impl Host {
    pub fn new(directory: PathBuf) -> Self {
        let recovered = sdk_package::recover_updates(&directory);
        let mut catalog = Catalog::scan(&directory);
        catalog.problems.extend(recovered);
        Self {
            directory,
            inspector: None,
            catalog,
            slots: Vec::new(),
            retired: VecDeque::new(),
            states: VecDeque::new(),
            sessions: BTreeMap::new(),
            pending: BTreeMap::new(),
            failures: BTreeMap::new(),
            logs: BTreeMap::new(),
            globals: BTreeMap::new(),
            devices: Vec::new(),
        }
    }
    pub fn directory(&self) -> &Path {
        &self.directory
    }
    pub fn set_globals(&mut self, values: BTreeMap<String, Value>) {
        self.globals = values;
    }
    pub fn status(&self, id: &str) -> &str {
        if self.pending.contains_key(id) {
            "Checking update registration…"
        } else if let Some(error) = self.failures.get(id) {
            error
        } else if let Some(session) = self.sessions.get(id) {
            if session.connected {
                "Connected"
            } else {
                "Connecting…"
            }
        } else {
            "Stopped"
        }
    }
    pub fn log(&self, id: &str) -> String {
        self.logs
            .get(id)
            .map(|lines| lines.iter().cloned().collect::<Vec<_>>().join("\n"))
            .unwrap_or_default()
    }
    fn resource_directory(&self) -> PathBuf {
        self.directory.with_file_name("plugin-resources")
    }
    pub fn has_inspector(&self, address: ControlAddress) -> bool {
        self.slots
            .iter()
            .find(|slot| {
                slot.desired.location.path.is_empty() && slot.desired.location.address == address
            })
            .and_then(|slot| self.catalog.find(&slot.desired.binding.value))
            .and_then(|(package, action)| sdk_inspector::entry(package, &action.id))
            .is_some()
    }
    pub fn inspector_open(&self) -> bool {
        self.inspector.is_some()
    }
    pub fn open_inspector(&mut self, address: ControlAddress) -> Result<String> {
        let location = self
            .slots
            .iter()
            .find(|slot| {
                slot.desired.location.path.is_empty() && slot.desired.location.address == address
            })
            .map(|slot| slot.desired.location.clone())
            .ok_or("Apply the SDK action before opening its settings")?;
        self.open_inspector_at(&location)
    }
    pub fn open_inspector_at(&mut self, location: &BindingLocation) -> Result<String> {
        self.close_inspector();
        let slot = self
            .slots
            .iter()
            .find(|slot| &slot.desired.location == location)
            .ok_or("Apply the SDK action before opening its settings")?;
        self.check_update(&slot.plugin)?;
        let (package, action) = self
            .catalog
            .find(&slot.desired.binding.value)
            .ok_or("SDK plugin is unavailable")?;
        let path = sdk_inspector::entry(package, &action.id)
            .ok_or("This plugin action has no bundled settings page")?;
        if !self.sessions.contains_key(&slot.plugin) {
            return Err("Start the plugin before opening its settings".into());
        }
        let appearance = slot.packet("willAppear", json!({}));
        let transport = Inspector::start(
            &package.root,
            &path,
            registration_info(package, &self.devices),
            appearance.clone(),
        )?;
        let url = transport.url.clone();
        self.inspector = Some(InspectorSession {
            transport,
            plugin: slot.plugin.clone(),
            context: slot.context.clone(),
            appearance,
            connected: false,
        });
        Ok(url)
    }
    pub fn close_inspector(&mut self) {
        if let Some(session) = self.inspector.take()
            && session.connected
            && let Some(runtime) = self.sessions.get(&session.plugin)
        {
            let mut packet = session.appearance.clone();
            packet["event"] = json!("propertyInspectorDidDisappear");
            let _ = runtime.runtime.send(packet);
        }
    }
    fn inspector_send(&self, plugin: &str, context: Option<&str>, packet: Value) {
        if let Some(inspector) = self.inspector.as_ref().filter(|inspector| {
            inspector.plugin == plugin
                && inspector.connected
                && context.is_none_or(|context| context == inspector.context)
        }) {
            let _ = inspector.transport.send(packet);
        }
    }
    fn check_update(&self, id: &str) -> Result<()> {
        if self.pending.contains_key(id) {
            Err("Wait for the plugin update to finish".into())
        } else {
            Ok(())
        }
    }
    pub fn restart(&mut self, id: &str) -> Result<()> {
        self.check_update(id)?;
        self.stop_session(id);
        Ok(())
    }
    fn stop_session(&mut self, id: &str) {
        if self
            .inspector
            .as_ref()
            .is_some_and(|session| session.plugin == id)
        {
            self.close_inspector();
        }
        self.sessions.remove(id);
        self.failures.remove(id);
    }
    pub fn install(&mut self, path: &Path) -> Result<Option<Package>> {
        let staged = StagedPackage::extract(path, &self.directory)?;
        let previous = self
            .catalog
            .packages
            .iter()
            .find(|package| package.id == staged.package.id)
            .cloned();
        if self
            .catalog
            .packages
            .iter()
            .filter(|package| package.id != staged.package.id)
            .any(|package| {
                staged
                    .package
                    .actions
                    .iter()
                    .any(|action| package.action(&action.id).is_some())
            })
        {
            return Err("Another plugin already owns one of these action UUIDs".into());
        }
        let id = staged.package.id.clone();
        self.check_update(&id)?;
        let resume = self.sessions.contains_key(&id);
        self.stop_session(&id);
        self.clear_contexts(&id);
        if let Some(previous) = previous {
            let pending = staged.begin_update(&previous)?;
            let package = pending.package()?;
            self.catalog = Catalog::scan(&self.directory);
            self.pending.insert(id.clone(), (pending, resume));
            // Validate updates even when no action is visible on the current page.
            self.start_session(&package);
            Ok(None)
        } else {
            let package = staged.install(None)?;
            self.catalog = Catalog::scan(&self.directory);
            Ok(Some(package))
        }
    }
    pub fn invalidate_dial(&mut self, index: u8) {
        self.invalidate(
            |address| matches!(address, ControlAddress::Dial {index: slot,..} if slot == index),
        );
    }
    pub fn invalidate_control(&mut self, address: ControlAddress) {
        match address {
            ControlAddress::Dial { index, .. } => self.invalidate_dial(index),
            _ => self.invalidate(|slot| slot == address),
        }
    }
    fn invalidate(&mut self, matches: impl Fn(ControlAddress) -> bool) {
        if self.inspector.as_ref().is_some_and(|inspector| {
            self.slots.iter().any(|slot| {
                slot.context == inspector.context && matches(slot.desired.location.address)
            })
        }) {
            self.close_inspector();
        }
        self.slots
            .retain(|slot| !matches(slot.desired.location.address));
        self.retired.retain(|slot| !matches(slot.location.address));
        self.states.retain(|state| !matches(state.location.address));
    }
    fn clear_contexts(&mut self, id: &str) {
        self.slots.retain(|slot| slot.plugin != id);
        self.retired.retain(|slot| slot.plugin != id);
        self.states.retain(|slot| slot.plugin != id);
    }
    fn start_session(&mut self, package: &Package) {
        let view = View {
            slots: BTreeMap::new(),
            devices: self.devices.clone(),
        };
        self.sessions
            .insert(package.id.clone(), Session::start(package, view));
    }
    fn rollback_update(&mut self, id: &str, reason: &str) -> String {
        let Some((pending, resume)) = self.pending.remove(id) else {
            return reason.into();
        };
        self.stop_session(id);
        self.clear_contexts(id);
        let result = pending.rollback();
        self.catalog = Catalog::scan(&self.directory);
        let restored = self
            .catalog
            .packages
            .iter()
            .find(|package| package.id == id)
            .cloned();
        let message = match result {
            Ok((package, warning)) => {
                if resume {
                    self.start_session(&package);
                }
                let mut status = format!(
                    "{}: {reason}. Restored version {}",
                    package.name, package.version
                );
                if let Some(warning) = warning {
                    status.push_str(&format!(". {warning}"));
                }
                status
            }
            Err(error) => {
                let message =
                    format!("{id}: {reason}. Update recovery requires attention: {error}");
                // The journal and any remaining package survive for recovery.
                self.failures.insert(id.into(), message.clone());
                message
            }
        };
        self.append_log(id, message.clone());
        if restored.is_none() {
            self.catalog.problems.push(message.clone());
        }
        message
    }
    pub fn uninstall(&mut self, id: &str) -> Result<String> {
        let package = self
            .catalog
            .packages
            .iter()
            .find(|package| package.id == id)
            .cloned()
            .ok_or("Plugin is not installed")?;
        self.restart(id)?;
        self.clear_contexts(id);
        let path = streamlux_platform::sdk_package::archive_installed(&self.directory, &package)?;
        self.catalog = Catalog::scan(&self.directory);
        Ok(format!("{} archived at {}", package.name, path.display()))
    }
    pub fn rescan(&mut self) -> Result<()> {
        if !self.pending.is_empty() {
            return Err("Wait for plugin updates to finish".into());
        }
        let updated = Catalog::scan(&self.directory);
        let affected: Vec<_> = self
            .catalog
            .packages
            .iter()
            .filter(|old| !updated.packages.contains(old))
            .map(|old| old.id.clone())
            .collect();
        for id in affected {
            self.stop_session(&id);
            self.clear_contexts(&id);
        }
        self.catalog = updated;
        Ok(())
    }
    pub fn sync(&mut self, device: Option<Value>, desired: Vec<Desired>) -> Result<()> {
        self.devices = device.into_iter().collect();
        let id = self
            .devices
            .first()
            .and_then(|device| text(device, "id"))
            .unwrap_or_default()
            .to_owned();
        let mut incoming = Vec::new();
        let resources_dir = self.resource_directory();
        let mut failure = None;
        if !id.is_empty() {
            for choice in desired {
                let Some((package, action)) = self.catalog.find(&choice.binding.value) else {
                    continue;
                };
                if (choice.location.address == ControlAddress::Infobar)
                    != (choice.controller == Controller::Neo)
                    || !action.supports(choice.controller.name())
                    || (choice.multi
                        && action.definition["SupportedInMultiActions"].as_bool() == Some(false))
                    || (!choice.multi
                        && !choice.location.path.is_empty()
                        && action.definition["SupportedInKeyLogicActions"].as_bool() == Some(false))
                {
                    continue;
                }
                let position = self.slots.iter().position(|slot| {
                    slot.desired.location == choice.location
                        && slot.desired.multi == choice.multi
                        && slot.device == id
                        && slot.desired.binding.value == choice.binding.value
                        && slot.desired.controller == choice.controller
                        && slot.plugin == package.id
                });
                if let Some(position) = position {
                    let mut slot = self.slots.remove(position);
                    let settings_changed =
                        slot.desired.binding.settings() != choice.binding.settings();
                    let paths = sdk_resources::paths(&resources_dir, &choice.binding.resources());
                    let resources_changed = slot.resource_paths != paths;
                    let appearance_changed = slot.update_appearance(&choice);
                    let state_changed =
                        slot.desired.binding.plugin_state() != choice.binding.plugin_state();
                    let visual_changed = resources_changed || appearance_changed || state_changed;
                    if state_changed {
                        self.states.retain(|state| {
                            !state.location.same_slot(&choice.location)
                                || state.device != id
                                || state.plugin != package.id
                                || state.action != choice.binding.value
                        });
                        slot.state = choice.binding.plugin_state().min(slot.defaults.len() - 1);
                    }
                    slot.desired = choice;
                    slot.resource_paths = paths;
                    for event in [
                        settings_changed.then_some("didReceiveSettings"),
                        resources_changed.then_some("didReceiveResources"),
                    ]
                    .into_iter()
                    .flatten()
                    {
                        let packet = slot.packet(event, json!({}));
                        if let Some(session) = self.sessions.get(&slot.plugin)
                            && let Err(error) = session.runtime.send(packet.clone())
                        {
                            failure = Some(error);
                        }
                        self.inspector_send(&slot.plugin, Some(&slot.context), packet);
                    }
                    if visual_changed {
                        slot.render_layout(package);
                    }
                    incoming.push(slot);
                } else {
                    let definitions = action.definition["States"].as_array();
                    let defaults = (0..action.states())
                        .map(|index| {
                            let state = definitions
                                .and_then(|states| states.get(index))
                                .unwrap_or(&Value::Null);
                            DefaultFace {
                                face: Face {
                                    title: text(state, "Title").map(str::to_owned),
                                    image: text(state, "Image")
                                        .and_then(|reference| load_image(package, reference))
                                        .map(Arc::new),
                                },
                                style: TitleStyle::from_elgato(state),
                                show_title: state["ShowTitle"].as_bool() != Some(false),
                            }
                        })
                        .collect::<Vec<_>>();
                    let state = if !choice.multi && defaults.len() > 1 {
                        self.slots
                            .iter()
                            .filter(|slot| !slot.desired.multi)
                            .map(RememberedState::from_slot)
                            .find(|state| state.matches(&choice, &id, &package.id))
                            .map(|state| state.state)
                            .or_else(|| {
                                self.states
                                    .iter()
                                    .rev()
                                    .find(|state| state.matches(&choice, &id, &package.id))
                                    .map(|state| state.state)
                            })
                            .unwrap_or_else(|| choice.binding.plugin_state())
                    } else {
                        choice.binding.plugin_state()
                    }
                    .min(defaults.len() - 1);
                    let encoder = &action.definition["Encoder"];
                    let resource_paths =
                        sdk_resources::paths(&resources_dir, &choice.binding.resources());
                    let controller = choice.controller;
                    let mut slot = Slot {
                        resource_paths,
                        device: id.clone(),
                        desired: choice,
                        plugin: package.id.clone(),
                        context: uuid::Uuid::new_v4().simple().to_string(),
                        state,
                        defaults,
                        user_title_enabled: controller != Controller::Neo
                            && action.definition["UserTitleEnabled"].as_bool() != Some(false),
                        pending_titles: BTreeSet::new(),
                        default_triggers: trigger_descriptions(
                            &encoder["TriggerDescription"],
                            true,
                        ),
                        live_triggers: None,
                        faces: BTreeMap::new(),
                        layout: None,
                        frames: None,
                        background: text(encoder, "background").map(str::to_owned),
                        encoder_icon: text(encoder, "Icon")
                            .or_else(|| text(encoder, "icon"))
                            .map(str::to_owned),
                        action_name: action.name.clone(),
                        status: None,
                    };
                    if controller == Controller::Encoder
                        && let Some(reference) = text(encoder, "layout")
                        && let Err(error) = slot.set_layout(package, reference)
                    {
                        failure = Some(format!("Plugin layout: {error}"));
                    }
                    incoming.push(slot);
                }
            }
        }
        if self.inspector.as_ref().is_some_and(|inspector| {
            !incoming
                .iter()
                .any(|slot| slot.context == inspector.context)
        }) {
            self.close_inspector();
        }
        let expires = Instant::now() + Duration::from_secs(5);
        for slot in self.slots.drain(..) {
            if !slot.desired.multi && slot.defaults.len() > 1 {
                self.states
                    .retain(|state| !state.matches(&slot.desired, &slot.device, &slot.plugin));
                self.states.push_back(RememberedState::from_slot(&slot));
            }
            if !slot.desired.location.path.is_empty() {
                self.retired.push_back(Retired {
                    location: slot.desired.location,
                    plugin: slot.plugin,
                    context: slot.context,
                    binding: slot.desired.binding,
                    expires,
                });
            }
        }
        // A newly visible context supersedes a previously retired one at the same slot.
        self.retired.retain(|retired| {
            !incoming
                .iter()
                .any(|slot| slot.desired.location.same_slot(&retired.location))
        });
        while self.states.len() > 256 {
            self.states.pop_front();
        }
        while self.retired.len() > 256 {
            self.retired.pop_front();
        }
        self.slots = incoming;
        let mut views = BTreeMap::<String, View>::new();
        for session in self.sessions.keys() {
            views.insert(
                session.clone(),
                View {
                    slots: BTreeMap::new(),
                    devices: self.devices.clone(),
                },
            );
        }
        for slot in &self.slots {
            views
                .entry(slot.plugin.clone())
                .or_insert_with(|| View {
                    slots: BTreeMap::new(),
                    devices: self.devices.clone(),
                })
                .slots
                .insert(slot.context.clone(), slot.packet("willAppear", json!({})));
        }
        for (plugin, view) in views {
            if let Some(session) = self.sessions.get_mut(&plugin) {
                if session.view != view {
                    match session.runtime.sync(view.clone()) {
                        Ok(()) => session.view = view,
                        Err(error) => failure = Some(error),
                    }
                }
            } else if !view.slots.is_empty()
                && !self.failures.contains_key(&plugin)
                && let Some(package) = self
                    .catalog
                    .packages
                    .iter()
                    .find(|package| package.id == plugin)
            {
                self.sessions.insert(plugin, Session::start(package, view));
            }
        }
        failure.map_or(Ok(()), Err)
    }
    pub fn encoder(&self, index: u8) -> bool {
        self.slots.iter().any(|slot| {
            slot.desired.location.path.is_empty()
                && slot.desired.location.address
                    == ControlAddress::Dial {
                        index,
                        direction: DialDirection::Press,
                    }
                && slot.desired.controller == Controller::Encoder
        })
    }
    fn emit(&self, address: ControlAddress, event: &str, payload: Value) -> Result<()> {
        let slot = self
            .slots
            .iter()
            .find(|slot| {
                slot.desired.location.path.is_empty() && slot.desired.location.address == address
            })
            .ok_or("Plugin action is unavailable on this control")?;
        let session = self
            .sessions
            .get(&slot.plugin)
            .ok_or("Plugin is not running")?;
        session.runtime.send(slot.packet(event, payload))
    }
    pub fn press(&self, address: ControlAddress, pressed: bool) -> Result<()> {
        let slot = self
            .slots
            .iter()
            .find(|slot| {
                slot.desired.location.path.is_empty() && slot.desired.location.address == address
            })
            .ok_or("Plugin action unavailable")?;
        let event = match (slot.desired.controller, pressed) {
            (Controller::Keypad, true) => "keyDown",
            (Controller::Keypad, false) => "keyUp",
            (Controller::Encoder, true) => "dialDown",
            (Controller::Encoder, false) => "dialUp",
            (Controller::Neo, _) => return Err("Neo Infobar is display-only".into()),
        };
        self.emit(address, event, json!({}))
    }
    pub fn tap(&self, address: ControlAddress) -> Result<()> {
        let slot = self
            .slots
            .iter()
            .find(|slot| {
                slot.desired.location.path.is_empty() && slot.desired.location.address == address
            })
            .ok_or("Plugin action unavailable")?;
        let (down, up) = match slot.desired.controller {
            Controller::Keypad => ("keyDown", "keyUp"),
            Controller::Encoder => ("dialDown", "dialUp"),
            Controller::Neo => return Err("Neo Infobar is display-only".into()),
        };
        let session = self
            .sessions
            .get(&slot.plugin)
            .ok_or("Plugin is not running")?;
        session.runtime.send_packets(vec![
            slot.packet(down, json!({})),
            slot.packet(up, json!({})),
        ])
    }
    fn nested_slot(&self, location: &BindingLocation, action: &str) -> Result<(&Slot, &Session)> {
        let slot = self
            .slots
            .iter()
            .find(|slot| &slot.desired.location == location && slot.desired.binding.value == action)
            .ok_or("Plugin action is unavailable or unsupported in this action tree")?;
        let session = self
            .sessions
            .get(&slot.plugin)
            .ok_or("Plugin is not running")?;
        if !session.runtime.running() {
            return Err("Plugin process stopped".into());
        }
        Ok((slot, session))
    }
    pub fn nested_ready(&self, location: &BindingLocation, action: &str) -> Result<bool> {
        self.nested_slot(location, action)
            .map(|(_, session)| session.connected)
    }
    pub fn nested_press(
        &self,
        location: &BindingLocation,
        action: &str,
        pressed: bool,
    ) -> Result<()> {
        let (slot, session) = self.nested_slot(location, action)?;
        session
            .runtime
            .send(slot.packet(if pressed { "keyDown" } else { "keyUp" }, json!({})))
    }
    pub fn nested_tap(&self, location: &BindingLocation, action: &str) -> Result<()> {
        let (slot, session) = self.nested_slot(location, action)?;
        session.runtime.send_packets(vec![
            slot.packet("keyDown", json!({})),
            slot.packet("keyUp", json!({})),
        ])
    }
    pub fn release_gestures(&self, address: Option<ControlAddress>) {
        for slot in &self.slots {
            if !slot.desired.multi
                && slot.desired.location.path == [2]
                && address.is_none_or(|address| slot.desired.location.address == address)
                && let Some(session) = self.sessions.get(&slot.plugin)
            {
                let _ = session.runtime.send(slot.packet("keyUp", json!({})));
            }
        }
    }
    pub fn rotate(&self, index: u8, ticks: i32, held: bool) -> Result<()> {
        self.emit(
            ControlAddress::Dial {
                index,
                direction: DialDirection::Press,
            },
            "dialRotate",
            json!({"ticks":ticks,"pressed":held}),
        )
    }
    pub fn touch(&self, index: u8, x: u16, y: u16, hold: bool) -> Result<()> {
        self.emit(
            ControlAddress::Dial {
                index,
                direction: DialDirection::Press,
            },
            "touchTap",
            json!({"tapPos":[x,y],"hold":hold}),
        )
    }
    pub fn face(&self, address: ControlAddress, hardware: bool) -> Option<DisplayFace> {
        self.slots
            .iter()
            .find(|slot| {
                slot.desired.location.path.is_empty() && slot.desired.location.address == address
            })
            .map(|slot| slot.face(hardware))
    }
    pub fn encoder_triggers(&self, index: u8) -> Option<&BTreeMap<String, String>> {
        self.slots
            .iter()
            .find(|slot| {
                slot.desired.location.path.is_empty()
                    && slot.desired.location.address
                        == ControlAddress::Dial {
                            index,
                            direction: DialDirection::Press,
                        }
                    && slot.desired.controller == Controller::Encoder
            })
            .map(|slot| {
                slot.live_triggers
                    .as_ref()
                    .unwrap_or(&slot.default_triggers)
            })
    }
    pub fn feedback(&self, index: u8, hardware: bool) -> Option<&Arc<RgbImage>> {
        self.feedback_at(
            ControlAddress::Dial {
                index,
                direction: DialDirection::Press,
            },
            Controller::Encoder,
            hardware,
        )
    }
    pub fn infobar_feedback(&self, hardware: bool) -> Option<&Arc<RgbImage>> {
        self.feedback_at(ControlAddress::Infobar, Controller::Neo, hardware)
    }
    fn feedback_at(
        &self,
        address: ControlAddress,
        controller: Controller,
        hardware: bool,
    ) -> Option<&Arc<RgbImage>> {
        let slot = self.slots.iter().find(|slot| {
            slot.desired.location.path.is_empty()
                && slot.desired.location.address == address
                && slot.desired.controller == controller
        })?;
        let frames = slot.frames.as_ref()?;
        Some(if hardware { &frames.1 } else { &frames.0 })
    }
    pub fn feedback_status(&self, address: ControlAddress) -> Option<bool> {
        self.slots
            .iter()
            .find(|slot| {
                slot.desired.location.path.is_empty() && slot.desired.location.address == address
            })
            .and_then(|slot| slot.status)
            .filter(|(_, end)| Instant::now() < *end)
            .map(|(ok, _)| ok)
    }
    fn append_log(&mut self, id: &str, value: String) {
        let lines = self.logs.entry(id.into()).or_default();
        lines.push_back(value.chars().take(2048).collect());
        if lines.len() > 64 {
            lines.pop_front();
        }
    }
    pub fn receive_deep_link(&mut self, link: DeepLink) -> Result<()> {
        let package = self
            .catalog
            .packages
            .iter()
            .find(|package| package.id == link.plugin)
            .ok_or("No installed plugin matches this Stream Deck link")?;
        if self
            .sessions
            .get(&link.plugin)
            .is_some_and(|session| !session.runtime.running())
        {
            self.sessions.remove(&link.plugin);
        }
        let session = self.sessions.entry(link.plugin.clone()).or_insert_with(|| {
            self.failures.remove(&link.plugin);
            Session::start(
                package,
                View {
                    slots: BTreeMap::new(),
                    devices: self.devices.clone(),
                },
            )
        });
        if session.pending_links.len() >= 16 {
            return Err("Plugin is waiting for too many browser callbacks".into());
        }
        session
            .pending_links
            .push_back((link.relative, Instant::now() + Duration::from_secs(8)));
        Ok(())
    }
    pub fn watches_applications(&self) -> bool {
        self.catalog.packages.iter().any(|package| {
            !package.monitored_applications.is_empty()
                && self
                    .sessions
                    .get(&package.id)
                    .is_some_and(|session| session.connected)
        })
    }
    pub fn monitor_applications(&mut self, snapshot: &RunningApps) -> Result<()> {
        let mut failure = None;
        for package in &self.catalog.packages {
            if package.monitored_applications.is_empty() {
                continue;
            }
            let Some(session) = self
                .sessions
                .get_mut(&package.id)
                .filter(|session| session.connected)
            else {
                continue;
            };
            let active = package.monitored_applications.running(snapshot);
            let terminated: Vec<_> = session.monitored.difference(&active).cloned().collect();
            let launched: Vec<_> = active.difference(&session.monitored).cloned().collect();
            for name in terminated {
                match session
                    .runtime
                    .send(json!({"event":"applicationDidTerminate","payload":{"application":name}}))
                {
                    Ok(()) => {
                        session.monitored.remove(&name);
                    }
                    Err(error) => failure = Some(error),
                }
            }
            for name in launched {
                match session
                    .runtime
                    .send(json!({"event":"applicationDidLaunch","payload":{"application":name}}))
                {
                    Ok(()) => {
                        session.monitored.insert(name);
                    }
                    Err(error) => failure = Some(error),
                }
            }
        }
        failure.map_or(Ok(()), Err)
    }
    pub fn poll(&mut self) -> Vec<Update> {
        self.retired.retain(|slot| Instant::now() < slot.expires);
        let mut changes = Vec::new();
        let events: Vec<_> = self
            .sessions
            .values()
            .flat_map(|session| session.receiver.try_iter().take(64))
            .collect();
        let mut rolled_back = BTreeSet::new();
        for event in events {
            match event {
                Event::Connected(id) => {
                    if self.pending.contains_key(&id) {
                        let result = if self
                            .sessions
                            .get(&id)
                            .is_some_and(|session| session.runtime.running())
                        {
                            self.pending[&id].0.commit()
                        } else {
                            Err("Candidate exited before registration completed".into())
                        };
                        match result {
                            Ok(package) => {
                                self.pending.remove(&id);
                                self.catalog = Catalog::scan(&self.directory);
                                changes.push(Update::Installed(package));
                            }
                            Err(error) => {
                                changes.push(Update::Status(self.rollback_update(&id, &error)));
                                changes.push(Update::Feedback);
                                rolled_back.insert(id);
                                continue;
                            }
                        }
                    }
                    if rolled_back.contains(&id) {
                        continue;
                    }
                    if let Some(session) = self.sessions.get_mut(&id) {
                        session.connected = true;
                    }
                }
                Event::Log(id, log) => self.append_log(&id, log),
                Event::Stopped(id, error) => {
                    if rolled_back.contains(&id) {
                        continue;
                    }
                    if self.pending.contains_key(&id) {
                        changes.push(Update::Status(self.rollback_update(&id, &error)));
                        changes.push(Update::Feedback);
                        rolled_back.insert(id);
                        continue;
                    }
                    if self
                        .sessions
                        .get(&id)
                        .is_some_and(|session| !session.runtime.running())
                    {
                        let pending = self
                            .sessions
                            .remove(&id)
                            .map_or(0, |session| session.pending_links.len());
                        let error = if pending > 0 {
                            format!(
                                "{error} · {pending} browser callback(s) could not be delivered"
                            )
                        } else {
                            error
                        };
                        self.failures.insert(id.clone(), error.clone());
                        changes.push(Update::Status(format!("{id}: {error}")));
                    }
                }
                Event::Message(id, body) => {
                    if rolled_back.contains(&id) || self.pending.contains_key(&id) {
                        continue;
                    }
                    if let Err(error) = self.message(&id, body, &mut changes) {
                        changes.push(Update::Status(error));
                    }
                }
            }
        }
        let now = Instant::now();
        for (id, session) in &mut self.sessions {
            while let Some((relative, deadline)) = session.pending_links.front() {
                if now >= *deadline {
                    session.pending_links.pop_front();
                    changes.push(Update::Status(format!("{id}: browser callback timed out")));
                } else if session.connected
                    && session
                        .runtime
                        .send(json!({"event":"didReceiveDeepLink","payload":{"url":relative}}))
                        .is_ok()
                {
                    session.pending_links.pop_front();
                } else {
                    break;
                }
            }
        }
        for slot in &mut self.slots {
            if let Some(session) = self
                .sessions
                .get(&slot.plugin)
                .filter(|session| session.connected)
            {
                let sent: Vec<_> = slot
                    .pending_titles
                    .iter()
                    .copied()
                    .filter(|state| session.runtime.send(slot.title_packet(*state)).is_ok())
                    .collect();
                for state in sent {
                    slot.pending_titles.remove(&state);
                }
            }
        }
        let stopped: Vec<_> = self
            .sessions
            .iter()
            .filter(|(_, session)| !session.runtime.running())
            .map(|(id, _)| id.clone())
            .collect();
        for id in stopped {
            if self.pending.contains_key(&id) {
                changes.push(Update::Status(
                    self.rollback_update(&id, "Candidate stopped before registration"),
                ));
                changes.push(Update::Feedback);
                continue;
            }
            self.sessions.remove(&id);
            self.failures
                .entry(id.clone())
                .or_insert_with(|| "Plugin runtime stopped".into());
            changes.push(Update::Status(format!("{id}: plugin stopped")));
        }
        let inspector_events: Vec<_> = self
            .inspector
            .as_ref()
            .map(|session| session.transport.events().collect())
            .unwrap_or_default();
        for event in inspector_events {
            match event {
                sdk_inspector::Event::Connected => {
                    if let Some(inspector) = &mut self.inspector {
                        inspector.connected = true;
                        if let Some(session) = self.sessions.get(&inspector.plugin) {
                            let mut packet = inspector.appearance.clone();
                            packet["event"] = json!("propertyInspectorDidAppear");
                            if let Err(error) = session.runtime.send(packet) {
                                changes.push(Update::Status(error));
                            }
                        }
                    }
                }
                sdk_inspector::Event::Message(body) => {
                    if let Err(error) = self.inspector_message(body, &mut changes) {
                        changes.push(Update::Status(error));
                    }
                }
                sdk_inspector::Event::Closed => self.close_inspector(),
            }
        }
        if self.inspector.as_ref().is_some_and(|inspector| {
            !inspector.transport.running() || !self.sessions.contains_key(&inspector.plugin)
        }) {
            self.close_inspector();
        }
        let now = Instant::now();
        for slot in &mut self.slots {
            if slot.status.is_some_and(|(_, end)| now >= end) {
                slot.status = None;
                changes.push(Update::Feedback);
            }
        }
        changes
    }
    fn global_packet(&self, plugin: &str, request: Option<&Value>) -> Value {
        let settings = self
            .globals
            .get(plugin)
            .cloned()
            .unwrap_or_else(|| json!({}));
        let mut packet =
            json!({"event":"didReceiveGlobalSettings","payload":{"settings":settings}});
        if let Some(request) = request {
            packet["id"] = request.clone();
        }
        packet
    }
    fn inspector_message(&mut self, body: Value, changes: &mut Vec<Update>) -> Result<()> {
        let Some(inspector) = self
            .inspector
            .as_ref()
            .filter(|inspector| inspector.connected)
        else {
            return Ok(());
        };
        let id = inspector.plugin.clone();
        let context = inspector.context.clone();
        let Some(event) = text(&body, "event") else {
            return Ok(());
        };
        let payload = body.get("payload").cloned().unwrap_or_else(|| json!({}));
        let request = body.get("id");
        if event == "openUrl" {
            return open_browser(&payload);
        }
        if event == "getGlobalSettings" {
            return inspector.transport.send(self.global_packet(&id, request));
        }
        if event == "setGlobalSettings" && payload.is_object() {
            if self.globals.get(&id) != Some(&payload) {
                self.globals.insert(id.clone(), payload.clone());
                changes.push(Update::Globals {
                    plugin: id.clone(),
                    settings: payload,
                });
                if let Some(runtime) = self.sessions.get(&id) {
                    runtime.runtime.send(self.global_packet(&id, None))?;
                }
            }
            return Ok(());
        }
        if !text(&body, "context")
            .is_some_and(|value| value == context || value == inspector.transport.token)
        {
            return Ok(());
        }
        let resource_directory = self.resource_directory();
        let Some(slot) = self
            .slots
            .iter_mut()
            .find(|slot| slot.context == context && slot.plugin == id)
        else {
            return Ok(());
        };
        if let Some(action) = text(&body, "action")
            && action != slot.desired.binding.value
        {
            return Ok(());
        }
        match event {
            "getSettings" | "getResources" => {
                let mut packet = slot.packet(
                    if event == "getSettings" {
                        "didReceiveSettings"
                    } else {
                        "didReceiveResources"
                    },
                    json!({}),
                );
                if let Some(request) = request {
                    packet["id"] = request.clone();
                }
                inspector.transport.send(packet)?;
            }
            "setSettings" if payload.is_object() && slot.desired.binding.settings() != payload => {
                slot.desired.binding.replace_settings(payload.clone());
                changes.push(Update::Settings {
                    location: slot.desired.location.clone(),
                    action: slot.desired.binding.value.clone(),
                    settings: payload,
                    previous: None,
                });
                if let Some(runtime) = self.sessions.get(&id) {
                    runtime
                        .runtime
                        .send(slot.packet("didReceiveSettings", json!({})))?;
                }
            }
            "setResources" if payload.is_object() => {
                let package = self
                    .catalog
                    .packages
                    .iter()
                    .find(|package| package.id == id)
                    .ok_or("Plugin package unavailable")?;
                let resources = sdk_resources::replace(
                    &resource_directory,
                    &package.root,
                    &slot.desired.binding.resources(),
                    &payload,
                    true,
                )?;
                if resources != slot.desired.binding.resources() {
                    slot.desired.binding.replace_resources(resources.clone());
                    slot.resource_paths = sdk_resources::paths(&resource_directory, &resources);
                    changes.push(Update::Resources {
                        location: slot.desired.location.clone(),
                        action: slot.desired.binding.value.clone(),
                        resources,
                        previous: None,
                    });
                    let packet = slot.packet("didReceiveResources", json!({}));
                    if let Some(runtime) = self.sessions.get(&id) {
                        runtime.runtime.send(packet.clone())?;
                    }
                    inspector.transport.send(packet)?;
                    if slot.layout.is_some() {
                        slot.render_layout(package);
                        changes.push(Update::Feedback);
                    }
                }
            }
            "sendToPlugin" => {
                let mut packet = slot.packet("sendToPlugin", json!({}));
                packet["payload"] = payload;
                if let Some(runtime) = self.sessions.get(&id) {
                    runtime.runtime.send(packet)?;
                }
            }
            _ => {}
        }
        Ok(())
    }
    fn message(&mut self, id: &str, body: Value, changes: &mut Vec<Update>) -> Result<()> {
        let Some(event) = text(&body, "event") else {
            return Ok(());
        };
        let payload = body.get("payload").cloned().unwrap_or_else(|| json!({}));
        if event == "sendToPropertyInspector" {
            if let Some(context) = text(&body, "context")
                && let Some(slot) = self
                    .slots
                    .iter()
                    .find(|slot| slot.plugin == id && slot.context == context)
            {
                let mut packet = slot.packet(event, json!({}));
                packet["payload"] = payload;
                self.inspector_send(id, Some(context), packet);
            }
            return Ok(());
        }
        if !payload.is_object() {
            return Ok(());
        }
        if event == "logMessage" {
            if let Some(message) = text(&payload, "message") {
                self.append_log(id, message.into());
            }
            return Ok(());
        }
        if event == "openUrl" {
            return open_browser(&payload);
        }
        if event == "getGlobalSettings" {
            let settings = self.globals.get(id).cloned().unwrap_or_else(|| json!({}));
            let mut response =
                json!({"event":"didReceiveGlobalSettings","payload":{"settings":settings}});
            if let Some(request) = body.get("id") {
                response["id"] = request.clone();
            }
            if let Some(session) = self.sessions.get(id) {
                session.runtime.send(response)?;
            }
            return Ok(());
        }
        if event == "setGlobalSettings" {
            if self.globals.get(id) != Some(&payload) {
                self.globals.insert(id.into(), payload.clone());
                changes.push(Update::Globals {
                    plugin: id.into(),
                    settings: payload,
                });
                self.inspector_send(id, None, self.global_packet(id, None));
            }
            return Ok(());
        }
        if event == "switchToProfile" {
            let device = text(&body, "device").ok_or("Missing SDK profile destination device")?;
            let session = self.sessions.get(id).ok_or("Plugin session unavailable")?;
            let current = self
                .devices
                .iter()
                .find(|entry| entry["id"] == device)
                .filter(|_| {
                    session
                        .view
                        .devices
                        .iter()
                        .any(|entry| entry["id"] == device)
                })
                .ok_or("SDK profile destination device is unavailable")?;
            let device_type = current["type"]
                .as_u64()
                .ok_or("Invalid SDK destination device")?;
            let page = payload
                .get("page")
                .filter(|value| !value.is_null())
                .map(|page| {
                    page.as_u64()
                        .and_then(|page| usize::try_from(page).ok())
                        .ok_or("Expected a zero-based bundled profile page")
                })
                .transpose()?;
            let profile = if let Some(name) =
                payload.get("profile").filter(|value| !value.is_null())
            {
                let name = name
                    .as_str()
                    .filter(|name| !name.is_empty())
                    .ok_or("Expected a bundled profile name")?;
                let package = self
                    .catalog
                    .packages
                    .iter()
                    .find(|package| package.id == id)
                    .ok_or("Plugin package unavailable")?;
                Some(
                    package
                        .profiles
                        .iter()
                        .find(|profile| {
                            profile.name == name && u64::from(profile.device_type) == device_type
                        })
                        .cloned()
                        .ok_or("This plugin has no matching bundled profile for the active deck")?,
                )
            } else {
                if page.is_some() {
                    return Err("A page requires a bundled profile name".into());
                }
                None
            };
            changes.push(Update::SwitchProfile {
                plugin: id.into(),
                profile,
                page,
            });
            return Ok(());
        }
        let resource_directory = self.resource_directory();
        let Some(context) = text(&body, "context") else {
            return Ok(());
        };
        let Some(slot) = self
            .slots
            .iter_mut()
            .find(|slot| slot.plugin == id && slot.context == context)
        else {
            // The final SDK input can produce persistence messages after the sequence
            // has finished and the transport has already announced disappearance.
            let Some(slot) = self
                .retired
                .iter_mut()
                .find(|slot| slot.plugin == id && slot.context == context)
            else {
                return Ok(());
            };
            if text(&body, "action").is_some_and(|action| action != slot.binding.value) {
                return Ok(());
            }
            match event {
                "setSettings" if slot.binding.settings() != payload => {
                    let previous = slot.binding.settings();
                    slot.binding.replace_settings(payload.clone());
                    changes.push(Update::Settings {
                        location: slot.location.clone(),
                        action: slot.binding.value.clone(),
                        settings: payload,
                        previous: Some(previous),
                    });
                }
                "setResources" => {
                    let package = self
                        .catalog
                        .packages
                        .iter()
                        .find(|package| package.id == id)
                        .ok_or("Plugin package unavailable")?;
                    let previous = slot.binding.resources();
                    let resources = sdk_resources::replace(
                        &resource_directory,
                        &package.root,
                        &previous,
                        &payload,
                        false,
                    )?;
                    if previous != resources {
                        slot.binding.replace_resources(resources.clone());
                        changes.push(Update::Resources {
                            location: slot.location.clone(),
                            action: slot.binding.value.clone(),
                            resources,
                            previous: Some(previous),
                        });
                    }
                }
                _ => {}
            }
            return Ok(());
        };
        if let Some(action) = body.get("action").and_then(Value::as_str)
            && action != slot.desired.binding.value
        {
            return Ok(());
        }
        match event {
            "getSettings" | "getResources" => {
                let response = if event == "getSettings" {
                    "didReceiveSettings"
                } else {
                    "didReceiveResources"
                };
                let mut packet = slot.packet(response, json!({}));
                if let Some(request) = body.get("id") {
                    packet["id"] = request.clone();
                }
                if let Some(session) = self.sessions.get(id) {
                    session.runtime.send(packet)?;
                }
            }
            "setSettings" if slot.desired.binding.settings() != payload => {
                slot.desired.binding.replace_settings(payload.clone());
                changes.push(Update::Settings {
                    location: slot.desired.location.clone(),
                    action: slot.desired.binding.value.clone(),
                    settings: payload,
                    previous: None,
                });
                if let Some(inspector) = self
                    .inspector
                    .as_ref()
                    .filter(|inspector| inspector.context == slot.context && inspector.connected)
                {
                    let _ = inspector
                        .transport
                        .send(slot.packet("didReceiveSettings", json!({})));
                }
            }
            "setResources" => {
                let package = self
                    .catalog
                    .packages
                    .iter()
                    .find(|package| package.id == id)
                    .ok_or("Plugin package unavailable")?;
                let resources = sdk_resources::replace(
                    &resource_directory,
                    &package.root,
                    &slot.desired.binding.resources(),
                    &payload,
                    false,
                )?;
                if resources != slot.desired.binding.resources() {
                    slot.desired.binding.replace_resources(resources.clone());
                    slot.resource_paths = sdk_resources::paths(&resource_directory, &resources);
                    changes.push(Update::Resources {
                        location: slot.desired.location.clone(),
                        action: slot.desired.binding.value.clone(),
                        resources,
                        previous: None,
                    });
                    if let Some(inspector) = self.inspector.as_ref().filter(|inspector| {
                        inspector.context == slot.context && inspector.connected
                    }) {
                        let _ = inspector
                            .transport
                            .send(slot.packet("didReceiveResources", json!({})));
                    }
                }
            }
            "setTitle" | "setImage" if slot.desired.controller != Controller::Neo => {
                let target = payload["target"].as_u64().unwrap_or(0);
                if target > 2 {
                    return Ok(());
                }
                let state = payload
                    .get("state")
                    .and_then(Value::as_u64)
                    .map(|state| state as usize);
                if state.is_some_and(|state| state > 1) {
                    return Ok(());
                }
                let image = if event == "setImage" {
                    text(&payload, "image")
                        .filter(|value| !value.is_empty())
                        .and_then(|reference| {
                            self.catalog
                                .packages
                                .iter()
                                .find(|package| package.id == id)
                                .and_then(|package| {
                                    sdk_resources::attached_image(&slot.resource_paths, reference)
                                        .and_then(|bytes| decode_image(&bytes))
                                        .or_else(|| load_image(package, reference))
                                })
                        })
                        .map(Arc::new)
                } else {
                    None
                };
                for index in 0..slot.defaults.len() {
                    if slot.defaults.len() > 1 && state.is_some_and(|state| state != index) {
                        continue;
                    }
                    for hardware in [false, true] {
                        if target == 1 && !hardware || target == 2 && hardware {
                            continue;
                        }
                        let face = slot.faces.entry((index, hardware)).or_default();
                        if event == "setTitle" {
                            face.title = text(&payload, "title")
                                .map(|value| value.chars().take(120).collect());
                        } else {
                            face.image = image.clone();
                        }
                    }
                }
                changes.push(Update::Feedback);
            }
            "setState" if slot.desired.controller != Controller::Neo => {
                if let Some(state) = payload["state"]
                    .as_u64()
                    .filter(|state| *state < slot.defaults.len() as u64)
                {
                    slot.state = state as usize;
                    changes.push(Update::Feedback);
                }
            }
            "setTriggerDescription" if slot.desired.controller == Controller::Encoder => {
                slot.live_triggers = if payload
                    .as_object()
                    .is_some_and(|payload| payload.is_empty())
                {
                    None
                } else {
                    Some(trigger_descriptions(&payload, false))
                };
                changes.push(Update::Feedback);
            }
            "setFeedbackLayout" if slot.desired.controller.surface().is_some() => {
                let reference = text(&payload, "layout")
                    .filter(|layout| !layout.is_empty() && layout.len() < 1024)
                    .ok_or("Expected a feedback layout reference")?;
                let package = self
                    .catalog
                    .packages
                    .iter()
                    .find(|package| package.id == id)
                    .ok_or("Plugin package unavailable")?;
                slot.set_layout(package, reference)?;
                changes.push(Update::Feedback);
            }
            "setFeedback" if slot.desired.controller.surface().is_some() => {
                let package = self
                    .catalog
                    .packages
                    .iter()
                    .find(|package| package.id == id)
                    .ok_or("Plugin package unavailable")?;
                if slot.layout.is_none() {
                    if slot.desired.controller == Controller::Neo {
                        return Err("Set a Neo Infobar layout before updating feedback".into());
                    }
                    slot.set_layout(package, "$X1")?;
                }
                let layout = slot.layout.as_mut().expect("encoder layout");
                layout.update(&payload)?;
                for ((state, _), face) in &mut slot.faces {
                    if *state == slot.state {
                        if payload.get("title").is_some() {
                            face.title = None;
                        }
                        if payload.get("icon").is_some() {
                            face.image = None;
                        }
                    }
                }
                slot.render_layout(package);
                changes.push(Update::Feedback);
            }
            "showAlert" | "showOk" if slot.desired.controller != Controller::Neo => {
                slot.status = Some((
                    event == "showOk",
                    Instant::now() + Duration::from_secs_f32(1.8),
                ));
                changes.push(Update::Feedback);
            }
            _ => {}
        }
        if matches!(event, "setTitle" | "setImage" | "setState" | "setResources")
            && slot.layout.is_some()
            && let Some(package) = self
                .catalog
                .packages
                .iter()
                .find(|package| package.id == id)
        {
            slot.render_layout(package);
            changes.push(Update::Feedback);
        }
        Ok(())
    }
}

impl Host {
    pub fn cancel_updates(&mut self) {
        for (id, (pending, _)) in std::mem::take(&mut self.pending) {
            self.stop_session(&id);
            match pending.rollback() {
                Ok((_, Some(warning))) | Err(warning) => {
                    eprintln!("{id}: plugin update recovery: {warning}")
                }
                Ok((_, None)) => {}
            }
        }
    }
}
impl Drop for Host {
    fn drop(&mut self) {
        self.close_inspector();
        self.cancel_updates();
    }
}
pub fn open_browser(payload: &Value) -> Result<()> {
    if let Some(url) = text(payload, "url").filter(|url| {
        url.len() <= 2048 && (url.starts_with("https://") || url.starts_with("http://"))
    }) {
        let mut child = std::process::Command::new("xdg-open")
            .arg(url)
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .spawn()
            .map_err(|error| error.to_string())?;
        std::thread::spawn(move || {
            let _ = child.wait();
        });
        Ok(())
    } else {
        Err("Expected an HTTP or HTTPS browser URL".into())
    }
}

fn image_bytes(package: &Package, reference: &str, resources: &Value) -> Option<Vec<u8>> {
    if reference
        .trim_start_matches('\u{feff}')
        .trim_start()
        .starts_with('<')
    {
        return (reference.len() <= 1024 * 1024).then(|| reference.as_bytes().to_vec());
    }
    if let Some((prefix, encoded)) = reference
        .split_once(',')
        .filter(|(prefix, _)| prefix.starts_with("data:image/") && prefix.ends_with(";base64"))
    {
        if prefix.len() > 80 || encoded.len() > MAX_IMAGE * 4 / 3 + 4 {
            return None;
        }
        base64::engine::general_purpose::STANDARD
            .decode(encoded)
            .ok()
    } else {
        sdk_resources::attached_image(resources, reference)
            .or_else(|| package.image(reference).ok())
    }
}
fn load_image(package: &Package, reference: &str) -> Option<RgbImage> {
    decode_image(&image_bytes(package, reference, &json!({}))?)
}
fn decode_image(bytes: &[u8]) -> Option<RgbImage> {
    let pixmap = decode_pixmap(bytes, 192, 192)?;
    let mut background = image::RgbaImage::from_pixel(192, 192, image::Rgba([0, 0, 0, 255]));
    image::imageops::overlay(&mut background, &pixmap, 0, 0);
    Some(image::DynamicImage::ImageRgba8(background).to_rgb8())
}
fn decode_pixmap(bytes: &[u8], width: u32, height: u32) -> Option<image::RgbaImage> {
    if bytes.len() > MAX_IMAGE || width == 0 || height == 0 || width > 4096 || height > 4096 {
        return None;
    }
    if bytes.trim_ascii_start().starts_with(b"<") || bytes.starts_with(b"\xef\xbb\xbf") {
        if bytes.len() > 1024 * 1024 {
            return None;
        }
        let mut options = resvg::usvg::Options::default();
        options.image_href_resolver.resolve_string = Box::new(|_, _| None);
        options.image_href_resolver.resolve_data = Box::new(|_, _, _| None);
        options
            .fontdb_mut()
            .load_font_data(include_bytes!("../../../streamlux/fonts/Inter-Variable.ttf").to_vec());
        let tree = resvg::usvg::Tree::from_data(bytes, &options).ok()?;
        let size = tree.size();
        let mut pixmap = resvg::tiny_skia::Pixmap::new(width, height)?;
        let scale = (width as f32 / size.width()).min(height as f32 / size.height());
        let transform = resvg::tiny_skia::Transform::from_scale(scale, scale).post_translate(
            (width as f32 - size.width() * scale) * 0.5,
            (height as f32 - size.height() * scale) * 0.5,
        );
        resvg::render(&tree, transform, &mut pixmap.as_mut());
        let mut output = image::RgbaImage::new(width, height);
        for (pixel, rgba) in output
            .pixels_mut()
            .zip(pixmap.data().as_chunks::<4>().0.iter())
        {
            let alpha = u32::from(rgba[3]);
            let unpremultiply = |channel: u8| {
                (u32::from(channel) * 255 + alpha / 2)
                    .checked_div(alpha)
                    .unwrap_or_default()
                    .min(255) as u8
            };
            *pixel = image::Rgba([
                unpremultiply(rgba[0]),
                unpremultiply(rgba[1]),
                unpremultiply(rgba[2]),
                rgba[3],
            ]);
        }
        return Some(output);
    }
    let reader = || {
        ImageReader::new(std::io::Cursor::new(bytes))
            .with_guessed_format()
            .ok()
    };
    let (source_width, source_height) = reader()?.into_dimensions().ok()?;
    if source_width == 0
        || source_height == 0
        || u64::from(source_width) * u64::from(source_height) > 4096 * 4096
    {
        return None;
    }
    let mut reader = reader()?;
    let mut limits = image::Limits::default();
    limits.max_image_width = Some(4096);
    limits.max_image_height = Some(4096);
    limits.max_alloc = Some(96 * 1024 * 1024);
    reader.limits(limits);
    let resized = reader
        .decode()
        .ok()?
        .resize(width, height, image::imageops::FilterType::Lanczos3)
        .to_rgba8();
    let mut output = image::RgbaImage::new(width, height);
    image::imageops::overlay(
        &mut output,
        &resized,
        i64::from((width - resized.width()) / 2),
        i64::from((height - resized.height()) / 2),
    );
    Some(output)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sdk_svg_is_rasterized_without_loading_external_files() {
        let bytes=br##"<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="64" fill="#ff0000"/></svg>"##;
        let output = decode_image(bytes).unwrap();
        assert_eq!(output.dimensions(), (192, 192));
        assert_eq!(*output.get_pixel(96, 96), image::Rgb([255, 0, 0]));
        assert!(decode_image(&vec![0; MAX_IMAGE + 1]).is_none());
    }
    #[test]
    #[ignore = "requires Node.js with its native WebSocket client"]
    fn private_sdk_update_registration_restores_working_package() {
        use std::{fs, io::Write};
        let temp = tempfile::tempdir().unwrap();
        let directory = temp.path().join("plugins");
        let id = "dev.streamlux.update";
        let action = format!("{id}.key");
        let path = temp.path().join("update.streamDeckPlugin");
        let prepare = |version: &str, code: &str| {
            let mut archive = zip::ZipWriter::new(fs::File::create(&path).unwrap());
            let options = zip::write::SimpleFileOptions::default();
            archive
                .start_file(format!("{id}.sdPlugin/manifest.json"), options)
                .unwrap();
            archive.write_all(json!({"UUID":id,"Name":"Update fixture","Version":version,"CodePath":"plugin.mjs","Actions":[{"UUID":action,"Name":"Key"}]}).to_string().as_bytes()).unwrap();
            archive
                .start_file(format!("{id}.sdPlugin/plugin.mjs"), options)
                .unwrap();
            archive.write_all(code.as_bytes()).unwrap();
            archive.finish().unwrap();
        };
        let good = r#"
const arg=key=>process.argv[process.argv.indexOf(key)+1];
const socket=new WebSocket('ws://127.0.0.1:'+arg('-port'));
const send=body=>socket.send(JSON.stringify(body));
socket.addEventListener('open',()=>send({event:arg('-registerEvent'),uuid:arg('-pluginUUID')}));
socket.addEventListener('message',ev=>{const body=JSON.parse(ev.data);if(body.event==='keyDown')send({event:'setGlobalSettings',payload:{marker:'working'}});});
"#;
        prepare("1.0", good);
        let mut host = Host::new(directory.clone());
        let original = host.install(&path).unwrap().unwrap();
        let wait = |host: &mut Host| {
            let deadline = Instant::now() + Duration::from_secs(12);
            let mut updates = Vec::new();
            while Instant::now() < deadline {
                updates.extend(host.poll());
                if host.pending.is_empty() && host.status(id) == "Connected" {
                    return updates;
                }
                std::thread::sleep(Duration::from_millis(20));
            }
            panic!("{}: {}", host.status(id), host.log(id));
        };
        let key = ControlAddress::Key { column: 0, row: 0 };
        let desired = vec![Desired {
            location: BindingLocation {
                context: ("profile".into(), "page".into()),
                address: key,
                pinned: false,
                layer: None,
                path: Vec::new(),
            },
            multi: false,
            binding: BindingEditor::new("plugin", "", &action),
            controller: Controller::Keypad,
        }];
        let device =
            json!({"id":"virtual", "name":"Virtual", "type":7, "size":{"columns":4,"rows":2}});
        host.sync(Some(device.clone()), desired.clone()).unwrap();
        wait(&mut host);
        host.set_globals(BTreeMap::from([(id.into(), json!({"retained":true}))]));
        prepare("2.0", "process.exit(17);");
        assert!(host.install(&path).unwrap().is_none());
        assert!(host.restart(id).is_err());
        assert!(host.uninstall(id).is_err());
        assert!(host.rescan().is_err());
        let updates = wait(&mut host);
        assert!(updates.iter().any(|update| matches!(update, Update::Status(message) if message.contains("Restored version 1.0"))));
        assert!(
            !updates
                .iter()
                .any(|update| matches!(update, Update::Installed(_)))
        );
        assert_eq!(host.catalog.packages[0].version, "1.0");
        assert_eq!(host.globals[id], json!({"retained":true}));
        assert_eq!(Package::load(&original.root).unwrap().version, "1.0");
        host.sync(Some(device), desired).unwrap();
        host.tap(key).unwrap();
        let deadline = Instant::now() + Duration::from_secs(3);
        while host.globals[id] != json!({"marker":"working"}) && Instant::now() < deadline {
            host.poll();
            std::thread::sleep(Duration::from_millis(20));
        }
        assert_eq!(host.globals[id], json!({"marker":"working"}));
        // A live process with an invalid registration token must time out.
        prepare(
            "2.1",
            &format!(
                "{}\nsetInterval(()=>{{}},1000);",
                good.replace("uuid:arg('-pluginUUID')", "uuid:'incorrect'")
            ),
        );
        assert!(host.install(&path).unwrap().is_none());
        let updates = wait(&mut host);
        assert!(updates.iter().any(|update| matches!(update, Update::Status(message) if message.contains("Restored version 1.0"))));
        assert!(
            host.log(id)
                .contains("did not register within eight seconds")
        );
        host.stop_session(id);
        // Even an inactive plugin must prove registration on update.
        prepare("3.0", good);
        assert!(host.install(&path).unwrap().is_none());
        let updates = wait(&mut host);
        assert!(
            updates.iter().any(
                |update| matches!(update, Update::Installed(package) if package.version=="3.0")
            )
        );
        assert_eq!(host.catalog.packages[0].version, "3.0");
        let mut versions: Vec<_> = fs::read_dir(directory.join("removed"))
            .unwrap()
            .map(|entry| Package::load(&entry.unwrap().path()).unwrap().version)
            .collect();
        versions.sort();
        assert_eq!(versions, ["1.0", "2.0", "2.1"]);
        prepare("4.0", "setInterval(()=>{},1000);");
        assert!(host.install(&path).unwrap().is_none());
        drop(host);
        let host = Host::new(directory);
        assert_eq!(host.catalog.packages[0].version, "3.0");
    }

    #[test]
    #[ignore = "requires Node.js 22+ for a disposable SDK plugin"]
    fn private_sdk_title_states_and_encoder_triggers() {
        let temp = tempfile::tempdir().unwrap();
        let directory = temp.path().join("plugins");
        let root = directory.join("dev.streamlux.appearance.sdPlugin");
        std::fs::create_dir_all(&root).unwrap();
        let key_id = "dev.streamlux.appearance.key";
        let dial_id = "dev.streamlux.appearance.dial";
        let locked_id = "dev.streamlux.appearance.locked";
        std::fs::write(root.join("manifest.json"),json!({
            "UUID":"dev.streamlux.appearance","Name":"Appearance fixture","Version":"1.0.0","SDKVersion":3,
            "Software":{"MinimumVersion":"7.1"},"CodePath":"plugin.mjs","Nodejs":{"Version":"22"},
            "Actions":[{"UUID":key_id,"Name":"Two states","Controllers":["Keypad"],"States":[{"Title":"A","FontSize":14},{"Title":"B","TitleColor":"#0000ff"}]},
                {"UUID":dial_id,"Name":"Dial","Controllers":["Encoder"],"Encoder":{"layout":"$X1","TriggerDescription":{"Rotate":"Default rotate","Push":"Default push","Touch":"Default touch","LongTouch":"Default hold"}}},
                {"UUID":locked_id,"Name":"Locked","UserTitleEnabled":false,"States":[{"Title":"Manifest","TitleColor":"#abcdef","ShowTitle":true}]}]
        }).to_string()).unwrap();
        std::fs::write(root.join("plugin.mjs"),r#"
import {appendFileSync} from 'node:fs';
const arg=key=>process.argv[process.argv.indexOf(key)+1];
const socket=new WebSocket('ws://127.0.0.1:'+arg('-port'));
const send=body=>socket.send(JSON.stringify(body));
socket.addEventListener('open',()=>send({event:arg('-registerEvent'),uuid:arg('-pluginUUID')}));
socket.addEventListener('message',ev=>{
 const body=JSON.parse(ev.data);
 if(body.event==='titleParametersDidChange')appendFileSync(new URL('title.jsonl',import.meta.url),JSON.stringify(body)+'\n');
 if(body.event==='keyDown'&&body.action==='dev.streamlux.appearance.key'){
  send({event:'setState',context:body.context,payload:{state:1}});
  send({event:'setTitle',context:body.context,payload:{title:'Plugin generated',state:1}});
 }
 if(body.event==='dialRotate'){
  send({event:'setTriggerDescription',context:body.context,payload:body.payload.ticks>0?{rotate:'  Live  turn ',longTouch:'Hold for details'}:{}});
 }
});
"#).unwrap();
        if let Some(modules) = std::env::var_os("STREAMLUX_TEST_NODE_MODULES") {
            std::os::unix::fs::symlink(modules, root.join("node_modules")).unwrap();
            std::fs::write(root.join("plugin.mjs"),r#"
import streamDeck,{SingletonAction} from '@elgato/streamdeck';
import {appendFileSync} from 'node:fs';
class Key extends SingletonAction {
 manifestId='dev.streamlux.appearance.key';
 async onKeyDown(ev){await ev.action.setState(1); await ev.action.setTitle('Plugin generated',{state:1});}
 onTitleParametersDidChange(ev){appendFileSync(new URL('title.jsonl',import.meta.url),JSON.stringify({event:'titleParametersDidChange',context:ev.action.id,payload:ev.payload})+'\n');}
}
class Dial extends SingletonAction {
 manifestId='dev.streamlux.appearance.dial';
 onDialRotate(ev){return ev.action.setTriggerDescription(ev.payload.ticks>0?{rotate:'  Live  turn ',longTouch:'Hold for details'}:undefined);}
}
streamDeck.actions.registerAction(new Key());
streamDeck.actions.registerAction(new Dial());
await streamDeck.connect();
"#).unwrap();
        }
        let mut host = Host::new(directory);
        let location = |address| BindingLocation {
            context: ("p".into(), "page".into()),
            address,
            pinned: false,
            layer: None,
            path: Vec::new(),
        };
        let key = ControlAddress::Key { column: 0, row: 0 };
        let locked = ControlAddress::Key { column: 1, row: 0 };
        let dial = ControlAddress::Dial {
            index: 0,
            direction: DialDirection::Press,
        };
        let mut binding = BindingEditor::new("plugin", "Saved A", key_id);
        binding.set_plugin_alternate(Some(Appearance {
            title: "Saved B".into(),
            style: TitleStyle {
                position: Some("bottom".into()),
                ..Default::default()
            },
            ..Default::default()
        }));
        let mut locked_binding = BindingEditor::new("plugin", "Ignored user title", locked_id);
        locked_binding.show_title = false;
        let mut desired = vec![
            Desired {
                location: location(key),
                multi: false,
                binding: binding.clone(),
                controller: Controller::Keypad,
            },
            Desired {
                location: location(locked),
                multi: false,
                binding: locked_binding,
                controller: Controller::Keypad,
            },
            Desired {
                location: location(dial),
                multi: false,
                binding: BindingEditor::new("plugin", "", dial_id),
                controller: Controller::Encoder,
            },
        ];
        let layout = DeckLayout {
            name: "Stream Deck +".into(),
            columns: 4,
            rows: 2,
            dials: 4,
            infobar: false,
        };
        let device = device("fixture", &layout);
        host.sync(Some(device.clone()), desired.clone()).unwrap();
        let pump = |host: &mut Host, condition: &dyn Fn(&Host) -> bool| {
            let deadline = Instant::now() + Duration::from_secs(10);
            while Instant::now() < deadline {
                host.poll();
                if condition(host) {
                    return;
                }
                std::thread::sleep(Duration::from_millis(10));
            }
            panic!(
                "SDK appearance fixture timed out: {} {}",
                host.status("dev.streamlux.appearance"),
                host.log("dev.streamlux.appearance")
            );
        };
        pump(&mut host, &|host| {
            host.sessions.values().any(|session| session.connected)
        });
        let first = host.face(key, false).unwrap();
        assert_eq!(first.appearance.title, "Saved A");
        assert_eq!(first.appearance.style.size, Some(14));
        assert_eq!(
            host.face(locked, false).unwrap().appearance.title,
            "Manifest"
        );
        assert!(host.face(locked, false).unwrap().appearance.show_title);
        assert_eq!(
            host.encoder_triggers(0).unwrap()["longTouch"],
            "Default hold"
        );
        host.tap(key).unwrap();
        pump(&mut host, &|host| {
            host.face(key, false).unwrap().appearance.title == "Saved B"
        });
        assert_eq!(
            host.face(key, false).unwrap().appearance.style.rgb(),
            [0, 0, 255]
        );
        let mut alternate = binding.plugin_alternate().unwrap();
        alternate.title = "Top red".into();
        alternate.style = TitleStyle {
            position: Some("top".into()),
            size: Some(16),
            color: Some("#ff2020".into()),
            family: Some("DejaVu Sans".into()),
            font_style: Some("Bold".into()),
            underline: Some(true),
            outline: Some(1),
        };
        binding.set_plugin_alternate(Some(alternate.clone()));
        desired[0].binding = binding;
        host.sync(Some(device.clone()), desired.clone()).unwrap();
        let read = || std::fs::read_to_string(root.join("title.jsonl")).unwrap_or_default();
        pump(&mut host, &|_| read().contains("Top red"));
        let events = read()
            .lines()
            .map(|line| serde_json::from_str::<Value>(line).unwrap())
            .collect::<Vec<_>>();
        let payload = &events
            .iter()
            .find(|event| event["payload"]["title"] == "Top red")
            .unwrap()["payload"];
        assert_eq!(payload["state"], 1);
        assert_eq!(payload["titleParameters"]["fontStyle"], "Bold");
        assert_eq!(payload["titleParameters"]["fontUnderline"], true);
        assert_eq!(payload["titleParameters"]["titleColor"], "#ff2020");
        assert_eq!(payload["titleParameters"]["titleAlignment"], "top");
        assert!(payload.get("isInMultiAction").is_none());
        let mut display = BindingEditor::new("plugin", "", key_id);
        display.set_appearance(host.face(key, true).unwrap().appearance);
        let image = crate::render::plugin_key(
            &display,
            temp.path(),
            streamlux_protocol::PixelSize {
                width: 96,
                height: 96,
            },
            None,
            None,
        );
        let red_pixels: Vec<_> = image
            .enumerate_pixels()
            .filter(|(_, _, pixel)| pixel.0[0] > 180 && pixel.0[1] < 70)
            .collect();
        assert!(!red_pixels.is_empty());
        assert!(red_pixels.iter().all(|(_, y, _)| *y < 48));
        host.rotate(0, 1, false).unwrap();
        pump(&mut host, &|host| {
            host.encoder_triggers(0)
                .unwrap()
                .get("rotate")
                .is_some_and(|value| value == "Live turn")
        });
        assert_eq!(
            host.encoder_triggers(0).unwrap()["longTouch"],
            "Hold for details"
        );
        host.rotate(0, -1, false).unwrap();
        pump(&mut host, &|host| {
            host.encoder_triggers(0)
                .unwrap()
                .get("rotate")
                .is_some_and(|value| value == "Default rotate")
        });
        host.sync(Some(device.clone()), Vec::new()).unwrap();
        host.sync(Some(device), desired).unwrap();
        assert_eq!(host.face(key, false).unwrap().appearance.title, "Top red");
    }
}
