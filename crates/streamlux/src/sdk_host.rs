//! SDK action contexts, launch management, runtime feedback and persistent settings delivery.
use base64::Engine as _;
use image::{ImageReader, RgbImage};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, VecDeque},
    path::{Path, PathBuf},
    sync::{Arc, mpsc},
    time::{Duration, Instant},
};
use streamlux_core::{BindingEditor, ControlAddress, DeckLayout, DialDirection};
use streamlux_platform::{
    sdk_package::{Catalog, Package, StagedPackage},
    sdk_transport::{Event, Runtime, View},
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
    pub address: ControlAddress,
    pub binding: BindingEditor,
    pub controller: Controller,
}
#[derive(Clone, Default)]
pub struct Face {
    pub title: Option<String>,
    pub image: Option<Arc<RgbImage>>,
}
struct Slot {
    scope: (String, String),
    device: String,
    desired: Desired,
    plugin: String,
    context: String,
    state: usize,
    defaults: Vec<Face>,
    faces: BTreeMap<(usize, bool), Face>,
    feedback: Value,
    layout: String,
    status: Option<(bool, Instant)>,
}
impl Slot {
    fn packet(&self, event: &str, extra: Value) -> Value {
        let coordinates = match self.desired.address {
            ControlAddress::Key { column, row } => json!({"column":column,"row":row}),
            ControlAddress::Dial { index, .. } => json!({"column":index,"row":0}),
        };
        let mut payload = json!({"settings":self.desired.binding.settings(),"controller":self.desired.controller.name(),"isInMultiAction":false,"resources":{},"state":self.state,"coordinates":coordinates});
        if let Some(extra) = extra.as_object() {
            for (key, value) in extra {
                payload[key] = value.clone();
            }
        }
        json!({"event":event,"action":self.desired.binding.value,"context":self.context,"device":self.device,"payload":payload})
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
        scope: (String, String),
        address: ControlAddress,
        action: String,
        settings: Value,
    },
    Globals {
        plugin: String,
        settings: Value,
    },
    Status(String),
    Feedback,
}
struct Session {
    runtime: Runtime,
    view: View,
    connected: bool,
    receiver: mpsc::Receiver<Event>,
}
pub struct Host {
    directory: PathBuf,
    pub catalog: Catalog,
    slots: Vec<Slot>,
    sessions: BTreeMap<String, Session>,
    failures: BTreeMap<String, String>,
    logs: BTreeMap<String, VecDeque<String>>,
    globals: BTreeMap<String, Value>,
    devices: Vec<Value>,
}
fn text<'a>(value: &'a Value, key: &str) -> Option<&'a str> {
    value.get(key).and_then(Value::as_str)
}
pub fn device(id: &str, layout: &DeckLayout) -> Value {
    let name = layout.name.to_lowercase();
    let kind = if name.contains("+ xl") || name.contains("plus xl") {
        13
    } else if name.contains("studio") {
        10
    } else if name.contains("galleon") {
        12
    } else if name.contains("neo") {
        9
    } else if name.contains("pedal") {
        5
    } else if name.contains("mini") {
        1
    } else if name.contains("xl") {
        2
    } else if layout.dials > 0 {
        7
    } else {
        0
    };
    json!({"id":id,"name":layout.name,"type":kind,"size":{"columns":layout.columns,"rows":layout.rows}})
}
impl Host {
    pub fn new(directory: PathBuf) -> Self {
        let catalog = Catalog::scan(&directory);
        Self {
            directory,
            catalog,
            slots: Vec::new(),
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
    pub fn restart(&mut self, id: &str) {
        self.sessions.remove(id);
        self.failures.remove(id);
    }
    pub fn install(&mut self, path: &Path) -> Result<String> {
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
        let name = staged.package.name.clone();
        self.restart(&id);
        self.slots.retain(|slot| slot.plugin != id);
        staged.install(previous.as_ref())?;
        self.catalog = Catalog::scan(&self.directory);
        Ok(format!("{name} installed"))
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
        }
        self.catalog = updated;
    }
    pub fn sync(
        &mut self,
        scope: (String, String),
        device: Option<Value>,
        desired: Vec<Desired>,
    ) -> Result<()> {
        self.devices = device.into_iter().collect();
        let id = self
            .devices
            .first()
            .and_then(|device| text(device, "id"))
            .unwrap_or_default()
            .to_owned();
        let mut incoming = Vec::new();
        let mut failure = None;
        if !id.is_empty() {
            for choice in desired {
                let Some((package, action)) = self.catalog.find(&choice.binding.value) else {
                    continue;
                };
                if !action.supports(choice.controller.name()) {
                    continue;
                }
                let position = self.slots.iter().position(|slot| {
                    slot.scope == scope
                        && slot.device == id
                        && slot.desired.address == choice.address
                        && slot.desired.binding.value == choice.binding.value
                        && slot.desired.controller == choice.controller
                        && slot.plugin == package.id
                });
                if let Some(position) = position {
                    let mut slot = self.slots.remove(position);
                    if slot.desired.binding.settings() != choice.binding.settings() {
                        slot.desired.binding = choice.binding.clone();
                        if let Some(session) = self.sessions.get(&slot.plugin)
                            && let Err(error) = session
                                .runtime
                                .send(slot.packet("didReceiveSettings", json!({})))
                        {
                            failure = Some(error);
                        }
                    }
                    slot.desired = choice;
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
                    let layout = text(&action.definition["Encoder"], "layout")
                        .unwrap_or("$B1")
                        .to_owned();
                    incoming.push(Slot {
                        scope: scope.clone(),
                        device: id.clone(),
                        desired: choice,
                        plugin: package.id.clone(),
                        context: uuid::Uuid::new_v4().simple().to_string(),
                        state,
                        defaults,
                        faces: BTreeMap::new(),
                        feedback: json!({}),
                        layout,
                        status: None,
                    });
                }
            }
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
                        receiver,
                    },
                );
            }
        }
        failure.map_or(Ok(()), Err)
    }
    pub fn encoder(&self, index: u8) -> bool {
        self.slots.iter().any(|slot| {
            slot.desired.address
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
            .find(|slot| slot.desired.address == address)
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
            .find(|slot| slot.desired.address == address)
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
            .find(|slot| slot.desired.address == address)
            .map(|slot| slot.face(hardware))
    }
    pub fn feedback(&self, index: u8) -> Option<(&str, &Value)> {
        self.slots
            .iter()
            .find(|slot| {
                slot.desired.address
                    == ControlAddress::Dial {
                        index,
                        direction: DialDirection::Press,
                    }
                    && slot.desired.controller == Controller::Encoder
                    && slot
                        .feedback
                        .as_object()
                        .is_some_and(|values| !values.is_empty())
            })
            .map(|slot| (slot.layout.as_str(), &slot.feedback))
    }
    pub fn feedback_status(&self, address: ControlAddress) -> Option<bool> {
        self.slots
            .iter()
            .find(|slot| slot.desired.address == address)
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
    pub fn poll(&mut self) -> Vec<Update> {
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
        let now = Instant::now();
        for slot in &mut self.slots {
            if slot.status.is_some_and(|(_, end)| now >= end) {
                slot.status = None;
                changes.push(Update::Feedback);
            }
        }
        changes
    }
    fn message(&mut self, id: &str, body: Value, changes: &mut Vec<Update>) -> Result<()> {
        let Some(event) = text(&body, "event") else {
            return Ok(());
        };
        let payload = body.get("payload").cloned().unwrap_or_else(|| json!({}));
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
            if let Some(url) = text(&payload, "url").filter(|url| {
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
            }
            return Ok(());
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
            }
            return Ok(());
        }
        let Some(context) = text(&body, "context") else {
            return Ok(());
        };
        let Some(slot) = self
            .slots
            .iter_mut()
            .find(|slot| slot.plugin == id && slot.context == context)
        else {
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
                    scope: slot.scope.clone(),
                    address: slot.desired.address,
                    action: slot.desired.binding.value.clone(),
                    settings: payload,
                });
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
                                .and_then(|package| load_image(package, reference))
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
                if let Some(layout) = text(&payload, "layout").filter(|layout| layout.len() < 1024)
                {
                    slot.layout = layout.into();
                    slot.feedback = json!({});
                    changes.push(Update::Feedback);
                }
            }
            "setFeedback" if slot.desired.controller == Controller::Encoder => {
                if let Some(items) = payload.as_object() {
                    for (key, value) in items.iter().take(64) {
                        if key.len() <= 128
                            && value.to_string().len() <= 256 * 1024
                            && (slot.feedback.get(key).is_some()
                                || slot
                                    .feedback
                                    .as_object()
                                    .is_some_and(|values| values.len() < 64))
                        {
                            slot.feedback[key] = value.clone();
                        }
                    }
                }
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
        Ok(())
    }
}

fn load_image(package: &Package, reference: &str) -> Option<RgbImage> {
    let bytes = if let Some((prefix, encoded)) = reference
        .split_once(',')
        .filter(|(prefix, _)| prefix.starts_with("data:image/") && prefix.ends_with(";base64"))
    {
        if prefix.len() > 80 || encoded.len() > MAX_IMAGE * 4 / 3 + 4 {
            return None;
        }
        base64::engine::general_purpose::STANDARD
            .decode(encoded)
            .ok()?
    } else {
        package.image(reference).ok()?
    };
    decode_image(&bytes)
}
fn decode_image(bytes: &[u8]) -> Option<RgbImage> {
    if bytes.len() > MAX_IMAGE {
        return None;
    }
    if bytes.starts_with(b"<") || bytes.starts_with(b"\xef\xbb\xbf") {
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
        let mut pixmap = resvg::tiny_skia::Pixmap::new(192, 192)?;
        let scale = (192.0 / size.width()).min(192.0 / size.height());
        let transform = resvg::tiny_skia::Transform::from_scale(scale, scale).post_translate(
            (192.0 - size.width() * scale) * 0.5,
            (192.0 - size.height() * scale) * 0.5,
        );
        resvg::render(&tree, transform, &mut pixmap.as_mut());
        let mut output = RgbImage::new(192, 192);
        for (pixel, rgba) in output
            .pixels_mut()
            .zip(pixmap.data().as_chunks::<4>().0.iter())
        {
            *pixel = image::Rgb([rgba[0], rgba[1], rgba[2]]);
        }
        return Some(output);
    }
    let reader = || {
        ImageReader::new(std::io::Cursor::new(bytes))
            .with_guessed_format()
            .ok()
    };
    let (width, height) = reader()?.into_dimensions().ok()?;
    if width == 0 || height == 0 || u64::from(width) * u64::from(height) > 4096 * 4096 {
        return None;
    }
    let mut reader = reader()?;
    let mut limits = image::Limits::default();
    limits.max_image_width = Some(4096);
    limits.max_image_height = Some(4096);
    limits.max_alloc = Some(96 * 1024 * 1024);
    reader.limits(limits);
    let image = reader
        .decode()
        .ok()?
        .resize(192, 192, image::imageops::FilterType::Lanczos3)
        .to_rgba8();
    let mut background = image::RgbaImage::from_pixel(192, 192, image::Rgba([0, 0, 0, 255]));
    image::imageops::overlay(
        &mut background,
        &image,
        i64::from((192 - image.width()) / 2),
        i64::from((192 - image.height()) / 2),
    );
    Some(image::DynamicImage::ImageRgba8(background).to_rgb8())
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
