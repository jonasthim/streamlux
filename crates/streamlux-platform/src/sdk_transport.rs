//! An isolated loopback WebSocket and process lifecycle for each SDK plugin.
use crate::sdk_package::Package;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    io::{ErrorKind, Read},
    net::{TcpListener, TcpStream},
    process::{Child, Stdio},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};
use tungstenite::{Message, WebSocket, accept_with_config, protocol::WebSocketConfig};
const MAX_PACKET: usize = 12 * 1024 * 1024;
const START_TIMEOUT: Duration = Duration::from_secs(8);
const INPUT_TIMEOUT: Duration = Duration::from_secs(2);
type Result<T> = std::result::Result<T, String>;
#[derive(Clone, Debug, PartialEq)]
pub struct View {
    pub devices: Vec<Value>,
    pub slots: BTreeMap<String, Value>,
}
#[derive(Debug)]
pub enum Event {
    Connected(String),
    Message(String, Value),
    Log(String, String),
    Stopped(String, String),
}
enum Command {
    Sync(View),
    Packets(Vec<Value>, Instant),
}
pub struct Runtime {
    commands: mpsc::SyncSender<Command>,
    stopped: Arc<AtomicBool>,
    running: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
}
fn err(error: impl std::fmt::Display) -> String {
    error.to_string()
}
fn event(sender: &mpsc::SyncSender<Event>, event: Event) -> Result<()> {
    sender
        .try_send(event)
        .map_err(|_| "Plugin event queue is full or disconnected".into())
}
impl Runtime {
    pub fn start(package: Package, view: View, events: mpsc::SyncSender<Event>) -> Self {
        let (commands, receiver) = mpsc::sync_channel(128);
        let stopped = Arc::new(AtomicBool::new(false));
        let running = Arc::new(AtomicBool::new(true));
        let cancel = Arc::clone(&stopped);
        let live = Arc::clone(&running);
        let thread = thread::spawn(move || {
            let result = run(&package, view, &receiver, &events, &cancel);
            live.store(false, Ordering::Release);
            let _ = event(
                &events,
                Event::Stopped(
                    package.id,
                    result.err().unwrap_or_else(|| "Plugin stopped".into()),
                ),
            );
        });
        Self {
            commands,
            stopped,
            running,
            thread: Some(thread),
        }
    }
    pub fn sync(&self, view: View) -> Result<()> {
        self.commands
            .try_send(Command::Sync(view))
            .map_err(|_| "Plugin command queue is full or disconnected".into())
    }
    pub fn send(&self, packet: Value) -> Result<()> {
        self.send_packets(vec![packet])
    }
    pub fn send_packets(&self, packets: Vec<Value>) -> Result<()> {
        self.commands
            .try_send(Command::Packets(packets, Instant::now()))
            .map_err(|_| "Plugin command queue is full or disconnected".into())
    }
    pub fn running(&self) -> bool {
        self.running.load(Ordering::Acquire)
    }
}
impl Drop for Runtime {
    fn drop(&mut self) {
        self.stopped.store(true, Ordering::Release);
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}
struct Process(Child);
impl Drop for Process {
    fn drop(&mut self) {
        if self.0.try_wait().ok().flatten().is_none() {
            let _ = self.0.kill();
        }
        let _ = self.0.wait();
    }
}
fn log_output(mut reader: impl Read + Send + 'static, id: String, events: mpsc::SyncSender<Event>) {
    thread::spawn(move || {
        let mut bytes = [0; 4096];
        while let Ok(count) = reader.read(&mut bytes) {
            if count == 0 {
                break;
            }
            let _ = events.try_send(Event::Log(
                id.clone(),
                String::from_utf8_lossy(&bytes[..count]).into_owned(),
            ));
        }
    });
}
pub fn registration_info(package: &Package, devices: &[Value]) -> Value {
    json!({
        "application":{"font":"Inter","language":"en","platform":"linux","platformVersion":std::env::consts::OS,"version":"8.0.0"},
        "plugin":{"uuid":package.id,"version":package.version},
        "colors":{"buttonMouseOverBackgroundColor":"#222226","buttonPressedBackgroundColor":"#222711","buttonPressedBorderColor":"#d2f65a","buttonPressedTextColor":"#f4f4f5","highlightColor":"#d2f65a"},
        "devicePixelRatio":1,"devices":devices
    })
}
fn send(socket: &mut WebSocket<TcpStream>, body: &Value) -> Result<()> {
    socket
        .send(Message::Text(body.to_string().into()))
        .map_err(err)
}
fn named(packet: &Value, name: &str) -> Value {
    let mut packet = packet.clone();
    packet["event"] = json!(name);
    packet
}
fn idle(error: &tungstenite::Error) -> bool {
    matches!(error,tungstenite::Error::Io(error) if matches!(error.kind(),ErrorKind::WouldBlock|ErrorKind::TimedOut))
}
fn accept_registration(
    listener: &TcpListener,
    token: &str,
) -> Result<Option<WebSocket<TcpStream>>> {
    let (stream, peer) = match listener.accept() {
        Ok(connected) => connected,
        Err(error) if error.kind() == ErrorKind::WouldBlock => return Ok(None),
        Err(error) => return Err(err(error)),
    };
    if !peer.ip().is_loopback() {
        return Ok(None);
    }
    stream
        .set_read_timeout(Some(Duration::from_millis(750)))
        .map_err(err)?;
    stream
        .set_write_timeout(Some(Duration::from_millis(750)))
        .map_err(err)?;
    let config = WebSocketConfig::default()
        .max_message_size(Some(MAX_PACKET))
        .max_frame_size(Some(MAX_PACKET))
        .max_write_buffer_size(MAX_PACKET * 2);
    let Ok(mut socket) = accept_with_config(stream, Some(config)) else {
        return Ok(None);
    };
    let registered = match socket.read() {
        Ok(Message::Text(text)) => serde_json::from_str::<Value>(&text)
            .ok()
            .is_some_and(|body| {
                body["event"].as_str() == Some("registerPlugin")
                    && body["uuid"].as_str() == Some(token)
            }),
        _ => false,
    };
    if !registered {
        let _ = socket.close(None);
        return Ok(None);
    }
    socket
        .get_mut()
        .set_read_timeout(Some(Duration::from_millis(20)))
        .map_err(err)?;
    Ok(Some(socket))
}

fn apply_view(
    socket: &mut WebSocket<TcpStream>,
    previous: &mut View,
    next: View,
    pressed: &mut BTreeSet<String>,
) -> Result<()> {
    for (context, slot) in &previous.slots {
        if next.slots.contains_key(context) {
            continue;
        }
        if pressed.remove(context) {
            let release = if slot["payload"]["controller"] == "Encoder" {
                "dialUp"
            } else {
                "keyUp"
            };
            send(socket, &named(slot, release))?;
        }
        send(socket, &named(slot, "willDisappear"))?;
    }
    for device in &previous.devices {
        if !next.devices.contains(device) {
            send(
                socket,
                &json!({"event":"deviceDidDisconnect","device":device["id"]}),
            )?;
        }
    }
    for device in &next.devices {
        if !previous.devices.contains(device) {
            send(
                socket,
                &json!({"event":"deviceDidConnect","device":device["id"],"deviceInfo":device}),
            )?;
        }
    }
    for (context, slot) in &next.slots {
        if !previous.slots.contains_key(context) {
            send(socket, slot)?;
        }
    }
    *previous = next;
    Ok(())
}
fn packet_allowed(view: &View, packet: &Value) -> bool {
    match packet.get("context").and_then(Value::as_str) {
        Some(context) => view.slots.contains_key(context),
        None => true,
    }
}
fn send_packet(
    socket: &mut WebSocket<TcpStream>,
    view: &View,
    packet: &Value,
    pressed: &mut BTreeSet<String>,
) -> Result<()> {
    if !packet_allowed(view, packet) {
        return Ok(());
    }
    if let Some(context) = packet["context"].as_str() {
        match packet["event"].as_str() {
            Some("keyDown" | "dialDown") => {
                pressed.insert(context.into());
            }
            Some("keyUp" | "dialUp") if !pressed.remove(context) => return Ok(()),
            _ => {}
        }
    }
    send(socket, packet)
}
fn run(
    package: &Package,
    mut desired: View,
    commands: &mpsc::Receiver<Command>,
    events: &mpsc::SyncSender<Event>,
    stopped: &AtomicBool,
) -> Result<()> {
    let listener = TcpListener::bind(("127.0.0.1", 0)).map_err(err)?;
    listener.set_nonblocking(true).map_err(err)?;
    let port = listener.local_addr().map_err(err)?.port().to_string();
    let token = uuid::Uuid::new_v4().simple().to_string();
    let mut command = package.command()?;
    let initial_devices = desired.devices.clone();
    command.args([
        "-port",
        &port,
        "-pluginUUID",
        &token,
        "-registerEvent",
        "registerPlugin",
        "-info",
        &registration_info(package, &initial_devices).to_string(),
    ]);
    let mut process = Process(
        command
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(err)?,
    );
    if let Some(stdout) = process.0.stdout.take() {
        log_output(stdout, package.id.clone(), events.clone());
    }
    if let Some(stderr) = process.0.stderr.take() {
        log_output(stderr, package.id.clone(), events.clone());
    }
    let mut pending = VecDeque::new();
    let deadline = Instant::now() + START_TIMEOUT;
    let mut socket = loop {
        if stopped.load(Ordering::Acquire) {
            return Ok(());
        }
        if let Some(status) = process.0.try_wait().map_err(err)? {
            return Err(format!("Plugin exited: {status}"));
        }
        for command in commands.try_iter().take(128) {
            match command {
                Command::Sync(view) => {
                    desired = view;
                    pending.retain(|(packet, _)| packet_allowed(&desired, packet));
                }
                Command::Packets(packets, at)
                    if pending.len() + packets.len() <= 32
                        && packets
                            .iter()
                            .all(|packet| packet_allowed(&desired, packet)) =>
                {
                    pending.extend(packets.into_iter().map(|packet| (packet, at)));
                }
                Command::Packets(_, _) => {}
            }
        }
        if let Some(socket) = accept_registration(&listener, &token)? {
            break socket;
        }
        if Instant::now() >= deadline {
            return Err("Plugin did not register within eight seconds".into());
        }
        thread::sleep(Duration::from_millis(10));
    };
    drop(listener);
    let mut announced = View {
        devices: initial_devices,
        slots: BTreeMap::new(),
    };
    let mut pressed = BTreeSet::new();
    apply_view(&mut socket, &mut announced, desired, &mut pressed)?;
    event(events, Event::Connected(package.id.clone()))?;
    while let Some((packet, at)) = pending.pop_front() {
        if at.elapsed() <= INPUT_TIMEOUT {
            send_packet(&mut socket, &announced, &packet, &mut pressed)?;
        }
    }
    while !stopped.load(Ordering::Acquire) {
        for command in commands.try_iter().take(128) {
            match command {
                Command::Sync(view) => apply_view(&mut socket, &mut announced, view, &mut pressed)?,
                Command::Packets(packets, _) => {
                    for packet in packets {
                        send_packet(&mut socket, &announced, &packet, &mut pressed)?;
                    }
                }
            }
        }
        match socket.read() {
            Ok(Message::Text(text)) => {
                if let Ok(body) = serde_json::from_str::<Value>(&text)
                    && body.is_object()
                {
                    event(events, Event::Message(package.id.clone(), body))?;
                }
            }
            Ok(Message::Close(_)) => return Err("Plugin closed its SDK connection".into()),
            Ok(Message::Ping(_)) => {
                socket.flush().map_err(err)?;
            }
            Ok(_) => {}
            Err(error) if idle(&error) => {}
            Err(error) => return Err(err(error)),
        }
        if let Some(status) = process.0.try_wait().map_err(err)? {
            return Err(format!("Plugin exited: {status}"));
        }
    }
    let empty = View {
        devices: Vec::new(),
        slots: BTreeMap::new(),
    };
    let _ = apply_view(&mut socket, &mut announced, empty, &mut pressed);
    let _ = socket.close(None);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    #[ignore = "requires Node.js 22+ for a disposable WebSocket plugin"]
    fn private_sdk_process_registration_input_and_retirement() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("dev.streamlux.fixture.sdPlugin");
        std::fs::create_dir(&root).unwrap();
        std::fs::write(root.join("manifest.json"),json!({"UUID":"dev.streamlux.fixture","CodePath":"plugin.mjs","Nodejs":{"Version":"22"},"Actions":[{"UUID":"dev.streamlux.fixture.key","Name":"Key"},{"UUID":"dev.streamlux.fixture.dial","Name":"Dial","Controllers":["Encoder"]}]}).to_string()).unwrap();
        std::fs::write(root.join("plugin.mjs"),r#"
const arg = key => process.argv[process.argv.indexOf(key)+1];
const url='ws://127.0.0.1:'+arg('-port');
const stranger=new WebSocket(url);
stranger.addEventListener('open',()=>stranger.send(JSON.stringify({event:'registerPlugin',uuid:'incorrect'})));
stranger.addEventListener('close',()=>{
 const socket=new WebSocket(url);
 socket.addEventListener('open',()=>socket.send(JSON.stringify({event:arg('-registerEvent'),uuid:arg('-pluginUUID')})));
 socket.addEventListener('message',ev=>{
   const body=JSON.parse(ev.data);
   socket.send(JSON.stringify({event:'fixtureEcho',payload:body}));
 });
});
"#).unwrap();
        let package = Package::load(&root).unwrap();
        let device = json!({"id":"fixture","type":7,"name":"Plus","size":{"columns":4,"rows":2}});
        let slot = |context: &str, controller: &str| json!({"context":context,"event":"willAppear","action":format!("dev.streamlux.fixture.{}",if controller=="Keypad"{"key"}else{"dial"}),"device":"fixture","payload":{"controller":controller,"coordinates":{"column":0,"row":0},"settings":{}}});
        let key = slot("key", "Keypad");
        let dial = slot("dial", "Encoder");
        let initial = View {
            devices: vec![device.clone()],
            slots: BTreeMap::from([("key".into(), key.clone()), ("dial".into(), dial.clone())]),
        };
        let (events, receiver) = mpsc::sync_channel(64);
        let runtime = Runtime::start(package, initial, events);
        let recv = || loop {
            match receiver.recv_timeout(Duration::from_secs(10)).unwrap() {
                Event::Message(_, payload) => break payload["payload"].clone(),
                Event::Stopped(_, message) => panic!("{message}"),
                _ => {}
            }
        };
        let first = recv();
        let second = recv();
        assert_eq!(first["event"], "willAppear");
        assert_eq!(second["event"], "willAppear");
        runtime.send(named(&key, "keyDown")).unwrap();
        runtime.send(named(&key, "keyUp")).unwrap();
        let mut rotate = named(&dial, "dialRotate");
        rotate["payload"]["ticks"] = json!(-3);
        rotate["payload"]["pressed"] = json!(true);
        runtime.send(rotate).unwrap();
        assert_eq!(recv()["event"], "keyDown");
        assert_eq!(recv()["event"], "keyUp");
        let rotation = recv();
        assert_eq!(rotation["payload"]["ticks"], -3);
        assert_eq!(rotation["payload"]["pressed"], true);
        runtime.send(named(&dial, "dialDown")).unwrap();
        assert_eq!(recv()["event"], "dialDown");
        runtime
            .sync(View {
                devices: vec![device],
                slots: BTreeMap::from([("key".into(), key)]),
            })
            .unwrap();
        assert_eq!(recv()["event"], "dialUp");
        assert_eq!(recv()["event"], "willDisappear");
        drop(runtime);
    }
}
