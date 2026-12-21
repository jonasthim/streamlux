//! SDK action contexts, launch management, runtime feedback and persistent settings delivery.
use crate::sdk_feedback::Layout;
use base64::Engine as _;
use image::{ImageReader, RgbImage};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    path::{Path, PathBuf},
    sync::{Arc, mpsc},
    time::{Duration, Instant},
};
use streamlux_core::{BindingEditor, BindingLocation, ControlAddress, DeckLayout, DialDirection};
use streamlux_platform::{
    applications::RunningApps,
    sdk_inspector::{self, Inspector},
    sdk_package::{BundledProfile, Catalog, Package, StagedPackage},
    sdk_resources,
    sdk_transport::{Event, Runtime, View, registration_info},
};
const MAX_IMAGE: usize = 8 * 1024 * 1024;
type Result<T> = std::result::Result<T, String>;
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Controller {
    Keypad,
    Encoder,
}
impl Controller {
    fn name(self) -> &'static str {
        match self {
            Self::Keypad => "Keypad",
            Self::Encoder => "Encoder",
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
struct Slot {
    device: String,
    desired: Desired,
    plugin: String,
    context: String,
    state: usize,
    resource_paths: Value,
    defaults: Vec<Face>,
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
        let default = &self.defaults[self.state.min(self.defaults.len() - 1)];
        let default_title = if self.desired.binding.title.is_empty() {
            default.title.as_deref().unwrap_or(&self.action_name)
        } else {
            &self.desired.binding.title
        };
        let draw = |hardware| {
            let face = self.faces.get(&(self.state, hardware));
            Arc::new(layout.render(
                self.background.as_deref(),
                face.and_then(|face| face.title.as_deref()),
                default_title,
                self.desired.binding.show_title,
                face.and_then(|face| face.image.as_deref()),
                |reference, width, height| {
                    let bytes = image_bytes(package, reference, &self.resource_paths)?;
                    decode_pixmap(&bytes, width, height)
                },
            ))
        };
        self.frames = Some((draw(false), draw(true)));
    }
    fn set_layout(&mut self, package: &Package, reference: &str) -> Result<()> {
        let mut layout = Layout::load(package, reference)?;
        layout.with_icon(self.encoder_icon.as_deref());
        self.layout = Some(layout);
        self.render_layout(package);
        Ok(())
    }
    fn face(&self, hardware: bool) -> Face {
        let default = &self.defaults[self.state.min(self.defaults.len() - 1)];
        let live = self.faces.get(&(self.state, hardware));
        Face {
            title: live.and_then(|face| face.title.clone()).or_else(|| {
                if self.desired.binding.title.is_empty() {
                    default.title.clone()
                } else {
                    Some(self.desired.binding.title.clone())
                }
            }),
            image: live.and_then(|face| face.image.clone()).or_else(|| {
                self.desired
                    .binding
                    .image
                    .is_empty()
                    .then(|| default.image.clone())
                    .flatten()
            }),
        }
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
    Status(String),
    Feedback,
}
struct Session {
    runtime: Runtime,
    view: View,
    connected: bool,
    monitored: BTreeSet<String>,
    receiver: mpsc::Receiver<Event>,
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
pub struct Host {
    directory: PathBuf,
    inspector: Option<InspectorSession>,
    pub catalog: Catalog,
    slots: Vec<Slot>,
    retired: VecDeque<Retired>,
    sessions: BTreeMap<String, Session>,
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
    if name.contains("+ xl") || name.contains("plus xl") {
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
        let catalog = Catalog::scan(&directory);
        Self {
            directory,
            inspector: None,
            catalog,
            slots: Vec::new(),
            retired: VecDeque::new(),
            sessions: BTreeMap::new(),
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
        if let Some(error) = self.failures.get(id) {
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
    pub fn restart(&mut self, id: &str) {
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
    pub fn install(&mut self, path: &Path) -> Result<(Package, bool)> {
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
        self.restart(&id);
        self.slots.retain(|slot| slot.plugin != id);
        self.retired.retain(|slot| slot.plugin != id);
        let package = staged.install(previous.as_ref())?;
        self.catalog = Catalog::scan(&self.directory);
        Ok((package, previous.is_none()))
    }
    pub fn uninstall(&mut self, id: &str) -> Result<String> {
        let package = self
            .catalog
            .packages
            .iter()
            .find(|package| package.id == id)
            .cloned()
            .ok_or("Plugin is not installed")?;
        self.restart(id);
        self.slots.retain(|slot| slot.plugin != id);
        self.retired.retain(|slot| slot.plugin != id);
        let path = streamlux_platform::sdk_package::archive_installed(&self.directory, &package)?;
        self.catalog = Catalog::scan(&self.directory);
        Ok(format!("{} archived at {}", package.name, path.display()))
    }
    pub fn rescan(&mut self) {
        let updated = Catalog::scan(&self.directory);
        let affected: Vec<_> = self
            .catalog
            .packages
            .iter()
            .filter(|old| !updated.packages.contains(old))
            .map(|old| old.id.clone())
            .collect();
        for id in affected {
            self.restart(&id);
            self.slots.retain(|slot| slot.plugin != id);
            self.retired.retain(|slot| slot.plugin != id);
        }
        self.catalog = updated;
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
                if !action.supports(choice.controller.name())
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
                    let visual_changed = resources_changed
                        || slot.desired.binding.title != choice.binding.title
                        || slot.desired.binding.show_title != choice.binding.show_title;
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
                            Face {
                                title: text(state, "Title").map(str::to_owned),
                                image: text(state, "Image")
                                    .and_then(|reference| load_image(package, reference))
                                    .map(Arc::new),
                            }
                        })
                        .collect::<Vec<_>>();
                    let state = choice.binding.plugin_state().min(defaults.len() - 1);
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
                let (events, receiver) = mpsc::sync_channel(256);
                let runtime = Runtime::start(package.clone(), view.clone(), events);
                self.sessions.insert(
                    plugin,
                    Session {
                        runtime,
                        view,
                        connected: false,
                        monitored: BTreeSet::new(),
                        receiver,
                    },
                );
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
        };
        self.emit(address, event, json!({}))
    }
    pub fn tap(&self, address: ControlAddress) -> Result<()> {
        self.press(address, true)?;
        self.press(address, false)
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
    pub fn face(&self, address: ControlAddress, hardware: bool) -> Option<Face> {
        self.slots
            .iter()
            .find(|slot| {
                slot.desired.location.path.is_empty() && slot.desired.location.address == address
            })
            .map(|slot| slot.face(hardware))
    }
    pub fn feedback(&self, index: u8, hardware: bool) -> Option<&Arc<RgbImage>> {
        let slot = self.slots.iter().find(|slot| {
            slot.desired.location.path.is_empty()
                && slot.desired.location.address
                    == ControlAddress::Dial {
                        index,
                        direction: DialDirection::Press,
                    }
                && slot.desired.controller == Controller::Encoder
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
        for event in events {
            match event {
                Event::Connected(id) => {
                    if let Some(session) = self.sessions.get_mut(&id) {
                        session.connected = true;
                    }
                }
                Event::Log(id, log) => self.append_log(&id, log),
                Event::Stopped(id, error) => {
                    if self
                        .sessions
                        .get(&id)
                        .is_some_and(|session| !session.runtime.running())
                    {
                        self.sessions.remove(&id);
                        self.failures.insert(id.clone(), error.clone());
                        changes.push(Update::Status(format!("{id}: {error}")));
                    }
                }
                Event::Message(id, body) => {
                    if let Err(error) = self.message(&id, body, &mut changes) {
                        changes.push(Update::Status(error));
                    }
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
            "setTitle" | "setImage" => {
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
            "setState" => {
                if let Some(state) = payload["state"]
                    .as_u64()
                    .filter(|state| *state < slot.defaults.len() as u64)
                {
                    slot.state = state as usize;
                    changes.push(Update::Feedback);
                }
            }
            "setFeedbackLayout" if slot.desired.controller == Controller::Encoder => {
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
            "setFeedback" if slot.desired.controller == Controller::Encoder => {
                let package = self
                    .catalog
                    .packages
                    .iter()
                    .find(|package| package.id == id)
                    .ok_or("Plugin package unavailable")?;
                if slot.layout.is_none() {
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
            "showAlert" | "showOk" => {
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

impl Drop for Host {
    fn drop(&mut self) {
        self.close_inspector();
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
}
