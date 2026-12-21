//! Home Assistant WebSocket authentication, entity state, rooms and service calls.
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::{self, Read, Write},
    net::{TcpStream, ToSocketAddrs},
    path::Path,
    time::{Duration, Instant},
};
use tungstenite::{
    Message, WebSocket, client_tls_with_config, protocol::WebSocketConfig, stream::MaybeTlsStream,
};
use url::Url;

const MAX_MESSAGE: usize = 8 * 1024 * 1024;
const REQUEST_TIMEOUT: Duration = Duration::from_secs(8);
type Result<T> = std::result::Result<T, String>;

#[derive(Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct ConnectionConfig {
    pub url: String,
    pub token: String,
    pub dashboard: String,
}

impl ConnectionConfig {
    pub fn configured(&self) -> bool {
        !self.url.is_empty() && !self.token.is_empty()
    }

    pub fn validate(&self) -> Result<Self> {
        let config = Self {
            url: self.url.trim().into(),
            token: self.token.trim().into(),
            dashboard: self.dashboard.trim().into(),
        };
        if config.url.is_empty() && config.token.is_empty() {
            return Ok(Self::default());
        }
        websocket_url(&config.url)?;
        if config.token.is_empty()
            || config.token.len() > 4096
            || config.token.chars().any(char::is_whitespace)
        {
            return Err("Enter a Home Assistant long-lived access token".into());
        }
        Ok(config)
    }

    pub fn load(path: &Path) -> Result<Self> {
        let mut bytes = Vec::new();
        match File::open(path) {
            Ok(file) => {
                file.take(65_537)
                    .read_to_end(&mut bytes)
                    .map_err(|_| "Cannot read Home Assistant settings")?;
            }
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Self::default()),
            Err(_) => return Err("Cannot read Home Assistant settings".into()),
        }
        if bytes.len() > 65_536 {
            return Err("Home Assistant settings are too large".into());
        }
        let config: Self =
            serde_json::from_slice(&bytes).map_err(|_| "Invalid Home Assistant settings")?;
        config.validate()
    }

    pub fn save(&self, path: &Path) -> Result<()> {
        let config = self.validate()?;
        let directory = path.parent().unwrap_or(Path::new("."));
        fs::create_dir_all(directory)
            .map_err(|_| "Cannot create Home Assistant settings folder")?;
        let mut file = tempfile::NamedTempFile::new_in(directory)
            .map_err(|_| "Cannot create Home Assistant settings")?;
        serde_json::to_writer(file.as_file_mut(), &config)
            .map_err(|_| "Cannot encode Home Assistant settings")?;
        file.flush()
            .map_err(|_| "Cannot save Home Assistant settings")?;
        file.as_file()
            .sync_all()
            .map_err(|_| "Cannot save Home Assistant settings")?;
        file.persist(path)
            .map_err(|_| "Cannot replace Home Assistant settings")?;
        Ok(())
    }
}

pub fn websocket_url(value: &str) -> Result<Url> {
    let invalid = "Enter a valid Home Assistant server URL";
    let value = value.trim();
    if value.chars().any(char::is_whitespace) {
        return Err(invalid.into());
    }
    let mut url = Url::parse(value).map_err(|_| invalid)?;
    let scheme = match url.scheme() {
        "http" | "ws" => "ws",
        "https" | "wss" => "wss",
        _ => return Err(invalid.into()),
    };
    if !url.has_host()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.port() == Some(0)
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err(invalid.into());
    }
    url.set_scheme(scheme).map_err(|_| invalid)?;
    let path = url.path().trim_end_matches('/');
    let path = if path.ends_with("/api/websocket") {
        path.to_owned()
    } else {
        format!("{path}/api/websocket")
    };
    url.set_path(&path);
    Ok(url)
}

fn text(value: &Value) -> &str {
    value.as_str().unwrap_or_default()
}

pub fn entity_domain(entity: &str) -> Option<&str> {
    let (domain, name) = entity.split_once('.')?;
    if domain.is_empty() || name.is_empty() || !domain.as_bytes()[0].is_ascii_lowercase() {
        return None;
    }
    let valid = |value: &str| {
        value
            .bytes()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'_')
    };
    (valid(domain) && valid(name)).then_some(domain)
}

fn room_domain(entity: &str) -> bool {
    matches!(entity_domain(entity), Some("light" | "switch"))
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RoomEntry {
    pub entity: String,
    pub alias: String,
}
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Room {
    pub id: String,
    pub name: String,
    pub entries: Vec<RoomEntry>,
}

fn card_slug(title: &str) -> String {
    let mut slug = String::new();
    for character in title.to_lowercase().chars() {
        if character.is_ascii_alphanumeric() {
            slug.push(character);
        } else if !slug.is_empty() && !slug.ends_with('_') {
            slug.push('_');
        }
    }
    let slug = slug.trim_end_matches('_');
    if slug.is_empty() {
        "card".into()
    } else {
        slug.into()
    }
}

pub fn matching_room<'a>(rooms: &'a [Room], target: &str) -> Option<&'a Room> {
    if let Some(exact) = rooms
        .iter()
        .find(|room| room.id.eq_ignore_ascii_case(target) || room.name.eq_ignore_ascii_case(target))
    {
        return Some(exact);
    }
    let slug = target.strip_prefix("card:")?;
    let mut candidates = rooms.iter().filter(|room| card_slug(&room.name) == slug);
    let first = candidates.next()?;
    candidates.next().is_none().then_some(first)
}

fn collect_entities(value: &Value, depth: usize, entities: &mut Vec<RoomEntry>) {
    if depth > 12 {
        return;
    }
    if let Some(entity) = value.as_str().filter(|entity| room_domain(entity)) {
        if !entities.iter().any(|entry| entry.entity == entity) {
            entities.push(RoomEntry {
                entity: entity.into(),
                alias: String::new(),
            });
        }
    } else if let Some(items) = value.as_array() {
        for item in items {
            collect_entities(item, depth + 1, entities);
        }
    } else if value.is_object() {
        if let Some(entity) = value["entity"]
            .as_str()
            .filter(|entity| room_domain(entity))
        {
            let alias = text(&value["name"])
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ");
            if let Some(existing) = entities.iter_mut().find(|entry| entry.entity == entity) {
                if existing.alias.is_empty() {
                    existing.alias = alias;
                }
            } else {
                entities.push(RoomEntry {
                    entity: entity.into(),
                    alias,
                });
            }
        }
        for key in ["entities", "cards", "sections"] {
            collect_entities(&value[key], depth + 1, entities);
        }
    }
}

fn collect_cards(
    cards: &Value,
    depth: usize,
    titled: bool,
    selected_view: bool,
    rooms: &mut Vec<Room>,
) {
    if depth > 12 {
        return;
    }
    let Some(cards) = cards.as_array() else {
        return;
    };
    for card in cards {
        if !card.is_object() {
            continue;
        }
        let title = text(&card["title"]).trim();
        if titled && !title.is_empty() && !rooms.iter().any(|room| room.id == title) {
            let mut entries = Vec::new();
            collect_entities(card, 0, &mut entries);
            if !entries.is_empty() {
                rooms.push(Room {
                    id: title.into(),
                    name: title.into(),
                    entries,
                });
            }
        }
        collect_cards(&card["cards"], depth + 1, true, selected_view, rooms);
        collect_cards(
            &card["sections"],
            depth + 1,
            !selected_view,
            selected_view,
            rooms,
        );
    }
}

pub fn dashboard_rooms(document: &Value, view: &str) -> Result<Vec<Room>> {
    let views = document["views"]
        .as_array()
        .ok_or("Home Assistant returned an invalid dashboard")?;
    let selected: Vec<_> = views
        .iter()
        .filter(|entry| entry.is_object() && (view.is_empty() || entry["path"] == view))
        .cloned()
        .collect();
    if !view.is_empty() && selected.is_empty() {
        return Err(format!("Home Assistant dashboard has no view named {view}"));
    }
    let mut rooms = Vec::new();
    collect_cards(
        &json!(selected),
        0,
        view.is_empty(),
        !view.is_empty(),
        &mut rooms,
    );
    Ok(rooms)
}

fn registry_rooms(areas: &Value, devices: &Value, entities: &Value) -> Result<Vec<Room>> {
    let areas = areas
        .as_array()
        .ok_or("Home Assistant returned an invalid area registry")?;
    let devices = devices
        .as_array()
        .ok_or("Home Assistant returned an invalid device registry")?;
    let entities = entities
        .as_array()
        .ok_or("Home Assistant returned an invalid entity registry")?;
    let device_areas: BTreeMap<_, _> = devices
        .iter()
        .filter_map(|device| Some((device["id"].as_str()?, device["area_id"].as_str()?)))
        .collect();
    let mut rooms = Vec::new();
    for area in areas {
        let Some(id) = area["area_id"].as_str().filter(|id| !id.is_empty()) else {
            continue;
        };
        let name = area["name"].as_str().unwrap_or(id);
        let mut entries = Vec::new();
        for entity in entities {
            if !entity["disabled_by"].is_null() {
                continue;
            }
            let Some(name) = entity["entity_id"]
                .as_str()
                .filter(|entity| room_domain(entity))
            else {
                continue;
            };
            let location = entity["area_id"]
                .as_str()
                .filter(|area| !area.is_empty())
                .or_else(|| {
                    entity["device_id"]
                        .as_str()
                        .and_then(|device| device_areas.get(device).copied())
                });
            if location == Some(id) && !entries.iter().any(|entry: &RoomEntry| entry.entity == name)
            {
                entries.push(RoomEntry {
                    entity: name.into(),
                    alias: String::new(),
                });
            }
        }
        rooms.push(Room {
            id: id.into(),
            name: name.into(),
            entries,
        });
    }
    Ok(rooms)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EntityState {
    pub id: String,
    pub name: String,
    pub state: String,
    pub unit: String,
    pub brightness: Option<u8>,
}
impl EntityState {
    fn parse(value: &Value) -> Option<Self> {
        let id = value["entity_id"].as_str()?;
        entity_domain(id)?;
        let state = value["state"].as_str()?;
        let attributes = &value["attributes"];
        let name = attributes["friendly_name"]
            .as_str()
            .filter(|name| !name.is_empty())
            .unwrap_or(id);
        let brightness = if state == "on" && entity_domain(id) == Some("light") {
            attributes["brightness"]
                .as_u64()
                .filter(|value| *value <= 255)
                .map(|value| ((value * 100 + 127) / 255) as u8)
        } else {
            None
        };
        Some(Self {
            id: id.into(),
            name: name.into(),
            state: state.into(),
            unit: text(&attributes["unit_of_measurement"]).into(),
            brightness,
        })
    }
    pub fn reading(&self) -> String {
        if !self.unit.is_empty() {
            format!("{} {}", self.state, self.unit)
        } else if let Some(brightness) = self.brightness {
            format!("{} · {brightness}%", self.state)
        } else {
            self.state.clone()
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Action {
    Toggle,
    On,
    Off,
    BrightnessStep(i32),
    BrightnessFull,
    Cycle,
    Scene,
    Sensor,
    RoomToggle,
}

impl Action {
    pub fn accepts(&self, entity: &str) -> bool {
        let Some(domain) = entity_domain(entity) else {
            return false;
        };
        match self {
            Self::Toggle | Self::On | Self::Off => {
                matches!(domain, "light" | "switch" | "fan" | "input_boolean")
            }
            Self::BrightnessStep(_) | Self::BrightnessFull | Self::Cycle => domain == "light",
            Self::Scene => domain == "scene",
            Self::Sensor => true,
            Self::RoomToggle => false,
        }
    }
}

pub struct Session {
    socket: WebSocket<MaybeTlsStream<TcpStream>>,
    next_id: u64,
    pub states: BTreeMap<String, EntityState>,
    pub rooms: Vec<Room>,
    dashboard: String,
}

impl Session {
    pub fn connect(config: &ConnectionConfig) -> Result<Self> {
        let config = config.validate()?;
        if !config.configured() {
            return Err("Connect Home Assistant in Settings".into());
        }
        let url = websocket_url(&config.url)?;
        let host = url
            .host_str()
            .ok_or("Invalid Home Assistant host")?
            .trim_matches(['[', ']']);
        let port = url
            .port_or_known_default()
            .ok_or("Invalid Home Assistant port")?;
        let addresses = (host, port)
            .to_socket_addrs()
            .map_err(|_| "Cannot resolve Home Assistant server")?;
        let deadline = Instant::now() + REQUEST_TIMEOUT;
        let mut stream = None;
        for address in addresses {
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                break;
            }
            if let Ok(socket) =
                TcpStream::connect_timeout(&address, remaining.min(Duration::from_secs(3)))
            {
                stream = Some(socket);
                break;
            }
        }
        let stream = stream.ok_or("Cannot connect to Home Assistant")?;
        stream
            .set_read_timeout(Some(REQUEST_TIMEOUT))
            .map_err(|_| "Cannot configure Home Assistant connection")?;
        stream
            .set_write_timeout(Some(REQUEST_TIMEOUT))
            .map_err(|_| "Cannot configure Home Assistant connection")?;
        let limits = WebSocketConfig::default()
            .max_message_size(Some(MAX_MESSAGE))
            .max_frame_size(Some(MAX_MESSAGE));
        crate::init_tls();
        let (socket, _) = client_tls_with_config(url.as_str(), stream, Some(limits), None)
            .map_err(|_| "Cannot open Home Assistant WebSocket")?;
        let mut session = Self {
            socket,
            next_id: 1,
            states: BTreeMap::new(),
            rooms: Vec::new(),
            dashboard: config.dashboard,
        };
        match session.socket.get_mut() {
            MaybeTlsStream::Plain(socket) => {
                socket.set_read_timeout(Some(Duration::from_millis(250)))
            }
            MaybeTlsStream::Rustls(socket) => socket
                .sock
                .set_read_timeout(Some(Duration::from_millis(250))),
            _ => return Err("Unsupported Home Assistant socket".into()),
        }
        .map_err(|_| "Cannot configure Home Assistant connection")?;
        let hello = session.wait_message()?;
        if hello["type"] != "auth_required" {
            return Err("Home Assistant did not request authentication".into());
        }
        session.send(&json!({"type":"auth","access_token":config.token}))?;
        let auth = session.wait_message()?;
        if auth["type"] != "auth_ok" {
            return Err("Home Assistant rejected the access token".into());
        }
        session.request(json!({"type":"subscribe_events","event_type":"state_changed"}))?;
        session.refresh_states()?;
        Ok(session)
    }

    fn send(&mut self, payload: &Value) -> Result<()> {
        self.socket
            .send(Message::Text(payload.to_string().into()))
            .map_err(|_| "Home Assistant connection write failed".into())
    }

    fn receive(&mut self) -> Result<Option<Value>> {
        match self.socket.read() {
            Ok(Message::Text(message)) => serde_json::from_str(&message)
                .map(Some)
                .map_err(|_| "Home Assistant returned an invalid message".into()),
            Ok(Message::Ping(_)) => {
                self.socket
                    .flush()
                    .map_err(|_| "Home Assistant connection write failed")?;
                Ok(None)
            }
            Ok(Message::Close(_)) => Err("Home Assistant disconnected".into()),
            Ok(_) => Ok(None),
            Err(tungstenite::Error::Io(error))
                if matches!(
                    error.kind(),
                    io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
                ) =>
            {
                Ok(None)
            }
            Err(_) => Err("Home Assistant connection lost".into()),
        }
    }

    fn wait_message(&mut self) -> Result<Value> {
        let deadline = Instant::now() + REQUEST_TIMEOUT;
        while Instant::now() < deadline {
            if let Some(message) = self.receive()? {
                return Ok(message);
            }
        }
        Err("Home Assistant authentication timed out".into())
    }

    fn update_event(&mut self, message: &Value) {
        if message["type"] != "event" || message["event"]["event_type"] != "state_changed" {
            return;
        }
        let data = &message["event"]["data"];
        let Some(entity) = data["entity_id"].as_str() else {
            return;
        };
        if data["new_state"].is_null() {
            self.states.remove(entity);
        } else if let Some(state) = EntityState::parse(&data["new_state"])
            && state.id == entity
        {
            self.states.insert(entity.into(), state);
        }
    }

    pub fn poll(&mut self) -> Result<()> {
        if let Some(message) = self.receive()? {
            self.update_event(&message);
        }
        Ok(())
    }

    fn request(&mut self, mut payload: Value) -> Result<Value> {
        let id = self.next_id;
        self.next_id = self
            .next_id
            .checked_add(1)
            .ok_or("Home Assistant request counter exhausted")?;
        payload["id"] = json!(id);
        self.send(&payload)?;
        let deadline = Instant::now() + REQUEST_TIMEOUT;
        while Instant::now() < deadline {
            if let Some(message) = self.receive()? {
                if message["type"] == "result" && message["id"].as_u64() == Some(id) {
                    return if message["success"].as_bool() == Some(true) {
                        Ok(message["result"].clone())
                    } else {
                        Err("Home Assistant rejected the request".into())
                    };
                }
                self.update_event(&message);
            }
        }
        Err("Home Assistant did not confirm the request".into())
    }

    pub fn refresh_states(&mut self) -> Result<()> {
        let result = self.request(json!({"type":"get_states"}))?;
        let states = result
            .as_array()
            .ok_or("Home Assistant returned invalid states")?;
        self.states = states
            .iter()
            .filter_map(EntityState::parse)
            .map(|state| (state.id.clone(), state))
            .collect();
        Ok(())
    }

    pub fn refresh_rooms(&mut self) -> Result<()> {
        let rooms = if self.dashboard.is_empty() {
            let areas = self.request(json!({"type":"config/area_registry/list"}))?;
            let devices = self.request(json!({"type":"config/device_registry/list"}))?;
            let entities = self.request(json!({"type":"config/entity_registry/list"}))?;
            registry_rooms(&areas, &devices, &entities)?
        } else {
            let dashboard = self.dashboard.trim_matches('/');
            let (path, view) = dashboard.split_once('/').unwrap_or((dashboard, ""));
            let view = view.to_owned();
            let result = self.request(json!({"type":"lovelace/config","url_path":path}))?;
            dashboard_rooms(&result, &view)?
        };
        self.rooms = rooms;
        Ok(())
    }

    fn service(&mut self, domain: &str, service: &str, targets: Value, data: Value) -> Result<()> {
        self.request(json!({"type":"call_service","domain":domain,"service":service,"target":{"entity_id":targets},"service_data":data}))?;
        Ok(())
    }

    pub fn execute(&mut self, action: Action, target: &str) -> Result<String> {
        if action == Action::RoomToggle {
            self.refresh_rooms()?;
            let room = matching_room(&self.rooms, target)
                .filter(|room| !room.entries.is_empty())
                .ok_or("No lights or switches found in that room")?;
            let entities: Vec<_> = room
                .entries
                .iter()
                .map(|entry| entry.entity.clone())
                .collect();
            self.refresh_states()?;
            let any_on = entities.iter().any(|entity| {
                self.states
                    .get(entity)
                    .is_some_and(|state| state.state == "on")
            });
            self.service(
                "homeassistant",
                if any_on { "turn_off" } else { "turn_on" },
                json!(entities),
                json!({}),
            )?;
            return Ok("Home Assistant room updated".into());
        }
        if !action.accepts(target) {
            return Err("The entity type does not support this Home Assistant action".into());
        }
        let domain = entity_domain(target).expect("validated entity domain");
        let (service, data) = match action {
            Action::Toggle => ("toggle", json!({})),
            Action::On | Action::Scene => ("turn_on", json!({})),
            Action::Off => ("turn_off", json!({})),
            Action::BrightnessStep(step) => (
                "turn_on",
                json!({"brightness_step_pct":step.clamp(-100,100)}),
            ),
            Action::BrightnessFull => ("turn_on", json!({"brightness_pct":100})),
            Action::Cycle => {
                self.refresh_states()?;
                let state = self
                    .states
                    .get(target)
                    .ok_or("Home Assistant entity is unavailable")?;
                let current = state.brightness.unwrap_or(0);
                let next = [25, 50, 75, 100]
                    .into_iter()
                    .find(|level| *level > current)
                    .unwrap_or(25);
                ("turn_on", json!({"brightness_pct":next}))
            }
            Action::Sensor => {
                self.refresh_states()?;
                let state = self
                    .states
                    .get(target)
                    .ok_or("Home Assistant entity is unavailable")?;
                return Ok(format!("{} · {}", state.name, state.reading()));
            }
            Action::RoomToggle => unreachable!(),
        };
        self.service(domain, service, json!(target), data)?;
        Ok("Home Assistant updated".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        net::TcpListener,
        os::unix::fs::PermissionsExt,
        sync::{Arc, Mutex},
    };
    use tungstenite::accept_hdr;

    #[test]
    fn original_dashboard_view_and_area_mappings_preserve_room_entities() {
        let dashboard = json!({"views":[{"path":"all","cards":[{"title":"Office","entity":"switch.all"}]},{"path":"lights","title":"Lighting","sections":[{"cards":[null,{"title":"Office","entities":["light.desk",{"entity":"switch.monitor"},{"entity":"light.desk","name":"Desk light"},"sensor.temp"]}]}]}]});
        let rooms = dashboard_rooms(&dashboard, "lights").unwrap();
        assert_eq!(rooms.len(), 1);
        let room = matching_room(&rooms, "card:office").unwrap();
        assert_eq!(
            room.entries,
            vec![
                RoomEntry {
                    entity: "light.desk".into(),
                    alias: "Desk light".into()
                },
                RoomEntry {
                    entity: "switch.monitor".into(),
                    alias: String::new()
                }
            ]
        );
        assert!(dashboard_rooms(&dashboard, "missing").is_err());
        let rooms=registry_rooms(&json!([{"area_id":"office","name":"Office"}]),&json!([{"id":"device","area_id":"office"}]),&json!([{"entity_id":"light.desk","device_id":"device"},{"entity_id":"switch.disabled","area_id":"office","disabled_by":"user"},{"entity_id":"light.other","area_id":"elsewhere","device_id":"device"}])).unwrap();
        assert_eq!(
            matching_room(&rooms, "Office").unwrap().entries,
            vec![RoomEntry {
                entity: "light.desk".into(),
                alias: String::new()
            }]
        );
    }

    #[test]
    fn websocket_url_and_secret_storage_are_validated() {
        assert_eq!(
            websocket_url("https://example.test/ha/").unwrap().as_str(),
            "wss://example.test/ha/api/websocket"
        );
        assert_eq!(
            websocket_url("ws://127.0.0.1:8123/api/websocket/")
                .unwrap()
                .as_str(),
            "ws://127.0.0.1:8123/api/websocket"
        );
        for url in [
            "https://name:secret@example.test",
            "https://example.test/?token=secret",
            "file:///tmp/test",
            "http://example.test:0",
        ] {
            assert!(websocket_url(url).is_err());
        }
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("home-assistant.json");
        let config = ConnectionConfig {
            url: "http://127.0.0.1:8123".into(),
            token: "fixture-token".into(),
            dashboard: String::new(),
        };
        config.save(&path).unwrap();
        assert!(ConnectionConfig::load(&path).unwrap() == config);
        assert_eq!(
            fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            0o600
        );
        assert!(Action::Toggle.accepts("light.desk"));
        assert!(!Action::Toggle.accepts("lock.door"));
        assert!(!Action::BrightnessStep(5).accepts("switch.monitor"));
    }

    #[test]
    fn real_websocket_authentication_room_commands_signed_brightness_and_events() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let calls = Arc::new(Mutex::new(Vec::new()));
        let received = Arc::clone(&calls);
        let server = std::thread::spawn(move || {
            let (stream, _) = listener.accept().unwrap();
            stream
                .set_read_timeout(Some(Duration::from_secs(3)))
                .unwrap();
            let mut socket = accept_hdr(
                stream,
                |request: &tungstenite::handshake::server::Request,
                 response: tungstenite::handshake::server::Response| {
                    assert_eq!(request.uri().path(), "/api/websocket");
                    Ok(response)
                },
            )
            .unwrap();
            let send = |socket: &mut WebSocket<TcpStream>, message: Value| {
                socket
                    .send(Message::Text(message.to_string().into()))
                    .unwrap()
            };
            send(&mut socket, json!({"type":"auth_required"}));
            let auth: Value =
                serde_json::from_str(socket.read().unwrap().to_text().unwrap()).unwrap();
            assert_eq!(auth, json!({"type":"auth","access_token":"fixture-token"}));
            send(&mut socket, json!({"type":"auth_ok"}));
            let mut light = json!({"entity_id":"light.desk","state":"off","attributes":{"friendly_name":"Desk"}});
            while let Ok(message) = socket.read() {
                let Ok(text) = message.to_text() else {
                    continue;
                };
                let request: Value = serde_json::from_str(text).unwrap();
                let kind = request["type"].as_str().unwrap();
                let result = match kind {
                    "get_states" => {
                        json!([light,{"entity_id":"sensor.temp","state":"22.5","attributes":{"friendly_name":"Temperature","unit_of_measurement":"°C"}}])
                    }
                    "subscribe_events" => Value::Null,
                    "config/area_registry/list" => json!([{"area_id":"office","name":"Office"}]),
                    "config/device_registry/list" => json!([{"id":"device","area_id":"office"}]),
                    "config/entity_registry/list" => {
                        json!([{"entity_id":"light.desk","device_id":"device"},{"entity_id":"switch.monitor","area_id":"office"}])
                    }
                    "call_service" => {
                        received.lock().unwrap().push(request.clone());
                        if request["service_data"]["brightness_pct"].as_u64().is_some() {
                            let pct = request["service_data"]["brightness_pct"].as_u64().unwrap();
                            light = json!({"entity_id":"light.desk","state":"on","attributes":{"friendly_name":"Desk","brightness":(pct*255+50)/100}});
                            send(
                                &mut socket,
                                json!({"type":"event","event":{"event_type":"state_changed","data":{"entity_id":"light.desk","new_state":light}}}),
                            );
                        }
                        Value::Null
                    }
                    _ => panic!("unexpected request {kind}"),
                };
                send(
                    &mut socket,
                    json!({"type":"result","id":request["id"],"success":true,"result":result}),
                );
            }
        });
        let config = ConnectionConfig {
            url: format!("http://{address}"),
            token: "fixture-token".into(),
            dashboard: String::new(),
        };
        let mut session = Session::connect(&config).unwrap();
        assert_eq!(session.states["light.desk"].state, "off");
        session.execute(Action::Cycle, "light.desk").unwrap();
        assert_eq!(session.states["light.desk"].brightness, Some(25));
        session.execute(Action::Cycle, "light.desk").unwrap();
        assert_eq!(session.states["light.desk"].brightness, Some(50));
        session
            .execute(Action::BrightnessStep(-15), "light.desk")
            .unwrap();
        assert_eq!(
            session.execute(Action::Sensor, "sensor.temp").unwrap(),
            "Temperature · 22.5 °C"
        );
        session.execute(Action::RoomToggle, "Office").unwrap();
        drop(session);
        server.join().unwrap();
        let calls = calls.lock().unwrap();
        assert_eq!(calls.len(), 4);
        assert_eq!(calls[0]["service_data"], json!({"brightness_pct":25}));
        assert_eq!(calls[1]["service_data"], json!({"brightness_pct":50}));
        assert_eq!(calls[2]["service_data"], json!({"brightness_step_pct":-15}));
        assert_eq!(calls[3]["service"], "turn_off");
        assert_eq!(
            calls[3]["target"]["entity_id"],
            json!(["light.desk", "switch.monitor"])
        );
    }
}
