use crate::macro_runner::{Reply, canceled, complete};
use std::{
    collections::BTreeMap,
    path::PathBuf,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    time::{Duration, Instant},
};
use streamlux_platform::home_assistant::{
    Action, ConnectionConfig, EntityState, Room, Session, matching_room,
};

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Inventory {
    pub states: BTreeMap<String, EntityState>,
    pub rooms: Vec<Room>,
}

pub enum Event {
    Inventory(Option<Inventory>),
    Status(String),
    Configured(Result<(), String>),
    RoomOpened(u64, Result<Room, String>),
}

enum Request {
    Control(Action, String, Option<Reply>),
    Configure(ConnectionConfig),
    OpenRoom(u64, String),
    RefreshRooms,
}

pub struct Worker {
    sender: mpsc::SyncSender<Request>,
    receiver: mpsc::Receiver<Event>,
    stopped: Arc<AtomicBool>,
}

fn connect(config: &ConnectionConfig, strict_dashboard: bool) -> Result<Session, String> {
    let mut session = Session::connect(config)?;
    if strict_dashboard && !config.dashboard.is_empty() {
        session.refresh_rooms()?;
    } else {
        let _ = session.refresh_rooms();
    }
    Ok(session)
}

impl Worker {
    pub fn start(path: PathBuf, mut config: ConnectionConfig) -> Self {
        let (sender, commands) = mpsc::sync_channel::<Request>(32);
        let (events, receiver) = mpsc::channel();
        let stopped = Arc::new(AtomicBool::new(false));
        let cancel = Arc::clone(&stopped);
        std::thread::spawn(move || {
            let mut session = None;
            let mut last: Option<Inventory> = None;
            let mut retry_at = Instant::now();
            let mut last_connection_error = String::new();
            while !cancel.load(Ordering::Acquire) {
                if session.is_none() && config.configured() && Instant::now() >= retry_at {
                    match connect(&config, false) {
                        Ok(client) => {
                            session = Some(client);
                            last_connection_error.clear();
                            let _ = events.send(Event::Status("Home Assistant connected".into()));
                        }
                        Err(error) => {
                            if error != last_connection_error {
                                let _ = events.send(Event::Status(error.clone()));
                                last_connection_error = error;
                            }
                            retry_at = Instant::now() + Duration::from_secs(10);
                        }
                    }
                }
                let request = if session.is_some() {
                    match commands.try_recv() {
                        Ok(request) => Some(request),
                        Err(mpsc::TryRecvError::Disconnected) => break,
                        Err(mpsc::TryRecvError::Empty) => None,
                    }
                } else {
                    match commands.recv_timeout(Duration::from_millis(250)) {
                        Ok(request) => Some(request),
                        Err(mpsc::RecvTimeoutError::Disconnected) => break,
                        Err(mpsc::RecvTimeoutError::Timeout) => None,
                    }
                };
                if cancel.load(Ordering::Acquire) {
                    break;
                }
                match request {
                    Some(Request::Configure(candidate)) => {
                        // Probe a replacement before changing the active connection or credential file.
                        let result = candidate.validate().and_then(|candidate| {
                            let client = if candidate.configured() {
                                Some(connect(&candidate, true)?)
                            } else {
                                None
                            };
                            if cancel.load(Ordering::Acquire) {
                                return Err("Home Assistant configuration was canceled".into());
                            }
                            candidate.save(&path)?;
                            config = candidate;
                            session = client;
                            last_connection_error.clear();
                            retry_at = Instant::now();
                            Ok(())
                        });
                        if events.send(Event::Configured(result)).is_err() {
                            break;
                        }
                    }
                    Some(Request::Control(action, target, reply)) => {
                        if canceled(&reply) {
                            continue;
                        }
                        let result = session
                            .as_mut()
                            .ok_or_else(|| {
                                "Home Assistant is disconnected. Connect it in Settings.".into()
                            })
                            .and_then(|client| client.execute(action, &target));
                        let _ = events.send(Event::Status(complete(reply, result)));
                    }
                    Some(Request::OpenRoom(id, target)) => {
                        let result = session
                            .as_mut()
                            .ok_or_else(|| {
                                "Home Assistant is disconnected. Connect it in Settings.".into()
                            })
                            .and_then(|client| {
                                client.refresh_rooms()?;
                                matching_room(&client.rooms, &target)
                                    .filter(|room| !room.entries.is_empty())
                                    .cloned()
                                    .ok_or("No lights or switches found in that room".into())
                            });
                        let _ = events.send(Event::RoomOpened(id, result));
                    }
                    Some(Request::RefreshRooms) => {
                        if let Some(client) = session.as_mut() {
                            match client.refresh_rooms() {
                                Ok(()) => {
                                    let _ = events.send(Event::Status(
                                        "Home Assistant rooms refreshed".into(),
                                    ));
                                }
                                Err(error) => {
                                    let _ = events.send(Event::Status(error));
                                }
                            }
                        }
                    }
                    None => {
                        if let Some(client) = session.as_mut()
                            && let Err(error) = client.poll()
                        {
                            session = None;
                            retry_at = Instant::now() + Duration::from_secs(10);
                            let _ = events.send(Event::Status(error));
                        }
                    }
                }
                let changed = match (&last, &session) {
                    (Some(previous), Some(client)) => {
                        previous.states != client.states || previous.rooms != client.rooms
                    }
                    (None, None) => false,
                    _ => true,
                };
                if changed {
                    last = session.as_ref().map(|client| Inventory {
                        states: client.states.clone(),
                        rooms: client.rooms.clone(),
                    });
                    if events.send(Event::Inventory(last.clone())).is_err() {
                        break;
                    }
                }
            }
        });
        Self {
            sender,
            receiver,
            stopped,
        }
    }

    fn send(&self, request: Request) -> Result<(), String> {
        self.sender.try_send(request).map_err(|error| match error {
            mpsc::TrySendError::Full(_) => "Home Assistant action queue is full".into(),
            mpsc::TrySendError::Disconnected(_) => "Home Assistant controller disconnected".into(),
        })
    }
    pub fn control(&self, action: Action, target: String) -> Result<(), String> {
        self.control_with_reply(action, target, None)
    }
    pub fn control_with_reply(
        &self,
        action: Action,
        target: String,
        reply: Option<Reply>,
    ) -> Result<(), String> {
        self.send(Request::Control(action, target, reply))
    }
    pub fn configure(&self, config: ConnectionConfig) -> Result<(), String> {
        self.send(Request::Configure(config))
    }
    pub fn open_room(&self, id: u64, target: String) -> Result<(), String> {
        self.send(Request::OpenRoom(id, target))
    }
    pub fn refresh_rooms(&self) -> Result<(), String> {
        self.send(Request::RefreshRooms)
    }
    pub fn events(&self) -> impl Iterator<Item = Event> + '_ {
        self.receiver.try_iter()
    }
}
impl Drop for Worker {
    fn drop(&mut self) {
        self.stopped.store(true, Ordering::Release);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};
    use std::{
        fs,
        net::{TcpListener, TcpStream},
    };
    use tungstenite::{Message, WebSocket, accept};

    fn fixture(stream: TcpStream) {
        stream
            .set_read_timeout(Some(Duration::from_secs(5)))
            .unwrap();
        let mut socket = accept(stream).unwrap();
        let send = |socket: &mut WebSocket<TcpStream>, message: Value| {
            socket
                .send(Message::Text(message.to_string().into()))
                .unwrap()
        };
        send(&mut socket, json!({"type":"auth_required"}));
        let authentication: Value =
            serde_json::from_str(socket.read().unwrap().to_text().unwrap()).unwrap();
        if authentication["access_token"] != "fixture-token" {
            send(&mut socket, json!({"type":"auth_invalid"}));
            return;
        }
        send(&mut socket, json!({"type":"auth_ok"}));
        while let Ok(message) = socket.read() {
            let Ok(text) = message.to_text() else {
                continue;
            };
            let request: Value = serde_json::from_str(text).unwrap();
            let result = match request["type"].as_str().unwrap() {
                "subscribe_events" => Value::Null,
                "get_states" => {
                    json!([{"entity_id":"sensor.temp","state":"22","attributes":{"friendly_name":"Temperature","unit_of_measurement":"°C"}}])
                }
                "config/area_registry/list"
                | "config/device_registry/list"
                | "config/entity_registry/list" => json!([]),
                _ => panic!("unexpected fixture request"),
            };
            send(
                &mut socket,
                json!({"type":"result","id":request["id"],"success":true,"result":result}),
            );
        }
    }

    fn configured(worker: &Worker) -> Result<(), String> {
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            for event in worker.events() {
                if let Event::Configured(result) = event {
                    return result;
                }
            }
            assert!(Instant::now() < deadline, "configuration result timed out");
            std::thread::sleep(Duration::from_millis(10));
        }
    }

    #[test]
    fn invalid_connection_does_not_replace_a_verified_token_or_active_session() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let server = std::thread::spawn(move || {
            let mut workers = Vec::new();
            for _ in 0..2 {
                let (stream, _) = listener.accept().unwrap();
                workers.push(std::thread::spawn(move || fixture(stream)));
            }
            for worker in workers {
                worker.join().unwrap();
            }
        });
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("home-assistant.json");
        let worker = Worker::start(path.clone(), ConnectionConfig::default());
        let valid = ConnectionConfig {
            url: url.clone(),
            token: "fixture-token".into(),
            dashboard: String::new(),
        };
        worker.configure(valid.clone()).unwrap();
        configured(&worker).unwrap();
        let original = fs::read(&path).unwrap();
        worker
            .configure(ConnectionConfig {
                url,
                token: "wrong-token".into(),
                dashboard: String::new(),
            })
            .unwrap();
        assert_eq!(
            configured(&worker).unwrap_err(),
            "Home Assistant rejected the access token"
        );
        assert_eq!(fs::read(&path).unwrap(), original);
        assert!(ConnectionConfig::load(&path).unwrap() == valid);
        worker
            .control(Action::Sensor, "sensor.temp".into())
            .unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            let mut complete = false;
            for event in worker.events() {
                if let Event::Status(status) = event
                    && status == "Temperature · 22 °C"
                {
                    complete = true;
                }
            }
            if complete {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "the original Home Assistant session did not respond"
            );
            std::thread::sleep(Duration::from_millis(10));
        }
        drop(worker);
        server.join().unwrap();
    }
}
