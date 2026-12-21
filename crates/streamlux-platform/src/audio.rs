//! PipeWire audio discovery and WirePlumber mixer commands.
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    io::Read,
    process::{Command, Stdio},
    time::{Duration, Instant},
};

const MAX_GRAPH_BYTES: usize = 16 * 1024 * 1024;
const NODE: &str = "PipeWire:Interface:Node";
const CLIENT: &str = "PipeWire:Interface:Client";
const METADATA: &str = "PipeWire:Interface:Metadata";

type Result<T> = std::result::Result<T, String>;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum DeviceKind {
    Output,
    Input,
}

impl DeviceKind {
    fn default_alias(self) -> &'static str {
        match self {
            Self::Output => "@DEFAULT_AUDIO_SINK@",
            Self::Input => "@DEFAULT_AUDIO_SOURCE@",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AudioStream {
    pub id: u64,
    pub serial: String,
    pub volume: Option<u32>,
    pub muted: Option<bool>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AudioDevice {
    pub kind: DeviceKind,
    pub name: String,
    pub label: String,
    pub stream: AudioStream,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AudioApplication {
    pub identity: String,
    pub label: String,
    pub detail: String,
    pub streams: Vec<AudioStream>,
    pub playing: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct AudioSnapshot {
    pub devices: Vec<AudioDevice>,
    pub applications: Vec<AudioApplication>,
    pub default_output: String,
    pub default_input: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum AudioTarget {
    Device { kind: DeviceKind, name: String },
    Application(String),
    OutputCycle,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AudioOperation {
    Adjust(i32),
    Set(u8),
    Toggle,
    Mute,
    Unmute,
    Cycle(i32),
}

#[derive(Debug, Clone)]
pub struct AudioRequest {
    pub target: AudioTarget,
    pub operation: AudioOperation,
}

fn text(value: &Value) -> &str {
    value.as_str().unwrap_or_default()
}

fn property<'a>(key: &str, props: &'a Value, client: &'a Value) -> &'a str {
    let value = text(&props[key]).trim();
    if value.is_empty() {
        text(&client[key]).trim()
    } else {
        value
    }
}

fn stream(id: u64, info: &Value) -> AudioStream {
    let props = &info["props"];
    let serial = props["object.serial"]
        .as_str()
        .map(str::to_owned)
        .or_else(|| {
            props["object.serial"]
                .as_u64()
                .map(|value| value.to_string())
        })
        .unwrap_or_default();
    let mixer = info["params"]["Props"]
        .as_array()
        .and_then(|params| params.iter().find(|value| value["mute"].is_boolean()));
    let (volume, muted) = mixer.map_or((None, None), |mixer| {
        let volume = mixer["channelVolumes"]
            .as_array()
            .and_then(|values| values.first())
            .unwrap_or(&mixer["volume"])
            .as_f64()
            .filter(|value| value.is_finite())
            .map(|value| (100.0 * value.max(0.0).cbrt()).round() as u32);
        (volume, mixer["mute"].as_bool())
    });
    AudioStream {
        id,
        serial,
        volume,
        muted,
    }
}

impl AudioSnapshot {
    /// A snapshot can contain multiple JSON batches, including changed or removed objects.
    pub fn parse(bytes: &[u8]) -> Result<Self> {
        if bytes.is_empty() || bytes.len() > MAX_GRAPH_BYTES {
            return Err("Invalid PipeWire graph size".into());
        }
        let mut graph = BTreeMap::new();
        let mut batches = 0;
        for batch in serde_json::Deserializer::from_slice(bytes).into_iter::<Vec<Value>>() {
            batches += 1;
            for entry in batch.map_err(|error| format!("Invalid PipeWire graph: {error}"))? {
                let Some(id) = entry["id"].as_u64() else {
                    continue;
                };
                if entry.get("info").is_some_and(Value::is_null) {
                    graph.remove(&id);
                } else {
                    graph.insert(id, entry);
                }
            }
        }
        if batches == 0 {
            return Err("PipeWire returned an empty graph".into());
        }
        let mut snapshot = Self::default();
        let mut devices = BTreeMap::new();
        let mut duplicates = BTreeSet::new();
        let mut applications = BTreeMap::<String, AudioApplication>::new();
        for (id, object) in &graph {
            let info = &object["info"];
            let props = &info["props"];
            if object["type"] == METADATA && object["props"]["metadata.name"] == "default" {
                if let Some(settings) = object["metadata"].as_array() {
                    for setting in settings {
                        if setting["subject"].as_u64() != Some(0) {
                            continue;
                        }
                        let value = match setting["value"].as_str() {
                            Some(encoded) => {
                                serde_json::from_str::<Value>(encoded).unwrap_or(Value::Null)
                            }
                            None => setting["value"].clone(),
                        };
                        let name = text(&value["name"]);
                        match text(&setting["key"]) {
                            "default.audio.sink" => snapshot.default_output = name.into(),
                            "default.audio.source" => snapshot.default_input = name.into(),
                            _ => {}
                        }
                    }
                }
                continue;
            }
            if object["type"] != NODE {
                continue;
            }
            let kind = match text(&props["media.class"]) {
                "Audio/Sink" => Some(DeviceKind::Output),
                "Audio/Source" | "Audio/Source/Virtual" => Some(DeviceKind::Input),
                _ => None,
            };
            if let Some(kind) = kind {
                let name = text(&props["node.name"]);
                if name.is_empty() {
                    continue;
                }
                let label = ["node.description", "node.nick"]
                    .into_iter()
                    .map(|key| text(&props[key]))
                    .find(|label| !label.is_empty())
                    .unwrap_or(name);
                let key = (kind, name.to_owned());
                if devices
                    .insert(
                        key.clone(),
                        AudioDevice {
                            kind,
                            name: name.into(),
                            label: label.into(),
                            stream: stream(*id, info),
                        },
                    )
                    .is_some()
                {
                    duplicates.insert(key);
                }
            } else if props["media.class"] == "Stream/Output/Audio" {
                let client = props["client.id"]
                    .as_u64()
                    .and_then(|id| graph.get(&id))
                    .filter(|object| object["type"] == CLIENT)
                    .map(|object| &object["info"]["props"])
                    .unwrap_or(&Value::Null);
                let app_id = property("application.id", props, client);
                let name = property("application.name", props, client);
                let binary = property("application.process.binary", props, client);
                let identity = if !app_id.is_empty() {
                    format!("id:{app_id}")
                } else if !binary.is_empty() {
                    // Match the existing workspace identity produced by Python json.dumps.
                    format!(
                        "process:[{}, {}]",
                        serde_json::to_string(binary).unwrap(),
                        serde_json::to_string(name).unwrap()
                    )
                } else {
                    continue;
                };
                let label = [name, app_id, binary]
                    .into_iter()
                    .find(|value| !value.is_empty())
                    .unwrap_or_default();
                let detail = if app_id.is_empty() { binary } else { app_id };
                let application =
                    applications
                        .entry(identity.clone())
                        .or_insert_with(|| AudioApplication {
                            identity,
                            label: label.into(),
                            detail: detail.into(),
                            streams: Vec::new(),
                            playing: false,
                        });
                application.streams.push(stream(*id, info));
                application.playing |= info["state"] == "running";
            }
        }
        for (key, device) in devices {
            if !duplicates.contains(&key) {
                snapshot.devices.push(device);
            }
        }
        snapshot.devices.sort_by_key(|device| {
            (
                device.kind,
                device.label.to_lowercase(),
                device.name.clone(),
            )
        });
        snapshot.applications = applications.into_values().collect();
        snapshot.applications.sort_by_key(|application| {
            (
                application.label.to_lowercase(),
                application.identity.clone(),
            )
        });
        Ok(snapshot)
    }

    pub fn device(&self, kind: DeviceKind, name: &str) -> Option<&AudioDevice> {
        let name = if name.is_empty() {
            match kind {
                DeviceKind::Output => &self.default_output,
                DeviceKind::Input => &self.default_input,
            }
        } else {
            name
        };
        self.devices
            .iter()
            .find(|device| device.kind == kind && device.name == name)
    }

    pub fn application(&self, identity: &str) -> Option<&AudioApplication> {
        self.applications
            .iter()
            .find(|application| application.identity == identity)
    }

    pub fn reading(&self, target: &AudioTarget) -> Option<String> {
        match target {
            AudioTarget::Device { kind, name } => self
                .device(*kind, name)
                .and_then(|device| stream_reading(std::slice::from_ref(&device.stream))),
            AudioTarget::Application(identity) => self
                .application(identity)
                .and_then(|application| stream_reading(&application.streams)),
            AudioTarget::OutputCycle => self
                .device(DeviceKind::Output, "")
                .map(|device| device.label.clone()),
        }
    }
}

fn stream_reading(streams: &[AudioStream]) -> Option<String> {
    let levels: Option<Vec<_>> = streams.iter().map(|stream| stream.volume).collect();
    let levels = levels?;
    let low = levels.iter().min()?;
    let high = levels.iter().max()?;
    let level = if low == high {
        format!("{low}%")
    } else {
        format!("{low}–{high}%")
    };
    if streams.iter().all(|stream| stream.muted == Some(true)) {
        Some(format!("Muted\n{level}"))
    } else if streams.iter().any(|stream| stream.muted == Some(true)) {
        Some(format!("Some muted\n{level}"))
    } else {
        Some(level)
    }
}

fn run(program: &str, arguments: &[String]) -> Result<Vec<u8>> {
    let mut child = Command::new(program)
        .args(arguments)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|error| format!("{program}: {error}"))?;
    let stdout = child.stdout.take().expect("piped output");
    let reader = std::thread::spawn(move || {
        let mut bytes = Vec::new();
        stdout
            .take((MAX_GRAPH_BYTES + 1) as u64)
            .read_to_end(&mut bytes)
            .map(|_| bytes)
    });
    let start = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break Ok(status),
            Ok(None) if start.elapsed() < Duration::from_secs(5) => {
                std::thread::sleep(Duration::from_millis(10))
            }
            Ok(None) => {
                let _ = child.kill();
                let _ = child.wait();
                break Err(format!("{program} timed out"));
            }
            Err(error) => {
                let _ = child.kill();
                let _ = child.wait();
                break Err(format!("{program}: {error}"));
            }
        }
    };
    let bytes = reader
        .join()
        .map_err(|_| format!("{program} output reader failed"))?
        .map_err(|error| format!("{program}: {error}"))?;
    if !status?.success() {
        return Err(format!("{program} could not access PipeWire audio"));
    }
    if bytes.len() > MAX_GRAPH_BYTES {
        return Err(format!("{program} output exceeded its limit"));
    }
    Ok(bytes)
}

pub fn snapshot() -> Result<AudioSnapshot> {
    AudioSnapshot::parse(&run("pw-dump", &[])?)
}

fn command(identity: &str, operation: AudioOperation) -> Result<Option<Vec<String>>> {
    let parts: Vec<String> = match operation {
        AudioOperation::Adjust(0) => return Ok(None),
        AudioOperation::Adjust(step) => {
            let step = step.clamp(-100, 100);
            vec![
                "set-volume".into(),
                "--limit".into(),
                "1.0".into(),
                identity.into(),
                format!(
                    "{}%{}",
                    step.unsigned_abs(),
                    if step > 0 { "+" } else { "-" }
                ),
            ]
        }
        AudioOperation::Set(value) if value <= 100 => vec![
            "set-volume".into(),
            "--limit".into(),
            "1.0".into(),
            identity.into(),
            format!("{value}%"),
        ],
        AudioOperation::Toggle | AudioOperation::Mute | AudioOperation::Unmute => vec![
            "set-mute".into(),
            identity.into(),
            match operation {
                AudioOperation::Toggle => "toggle",
                AudioOperation::Mute => "1",
                _ => "0",
            }
            .into(),
        ],
        _ => return Err("Invalid audio operation".into()),
    };
    Ok(Some(parts))
}

pub fn execute(request: &AudioRequest) -> Result<()> {
    if let AudioTarget::Device { kind, name } = &request.target
        && name.is_empty()
    {
        if let Some(arguments) = command(kind.default_alias(), request.operation)? {
            run("wpctl", &arguments)?;
        }
        return Ok(());
    }
    let graph = snapshot()?;
    match &request.target {
        AudioTarget::Device { kind, name } => {
            let device = graph
                .device(*kind, name)
                .ok_or_else(|| format!("Audio device {name} is unavailable"))?;
            if let Some(arguments) = command(&device.stream.id.to_string(), request.operation)? {
                run("wpctl", &arguments)?;
            }
        }
        AudioTarget::Application(identity) => {
            let application = graph
                .application(identity)
                .ok_or("The selected application has no active playback")?;
            let operation = application_operation(application, request.operation)?;
            let mut applied = 0;
            let mut errors = Vec::new();
            for original in &application.streams {
                // Resolve the original stream on the current graph before every multi-stream update.
                let current = snapshot()?;
                let still_present = current.application(identity).is_some_and(|app| {
                    app.streams
                        .iter()
                        .any(|stream| stream.id == original.id && stream.serial == original.serial)
                });
                if !still_present {
                    errors.push("Playback stream disappeared".into());
                    continue;
                }
                let Some(arguments) = command(&original.id.to_string(), operation)? else {
                    continue;
                };
                match run("wpctl", &arguments) {
                    Ok(_) => applied += 1,
                    Err(error) => errors.push(error),
                }
            }
            if let Some(error) = errors.first() {
                return Err(format!(
                    "Updated {applied} of {} playback streams. {error}",
                    application.streams.len()
                ));
            }
        }
        AudioTarget::OutputCycle => {
            let AudioOperation::Cycle(steps) = request.operation else {
                return Err("Invalid output cycle operation".into());
            };
            let device = cycle_output(&graph, steps)?;
            if device.name != graph.default_output {
                run(
                    "wpctl",
                    &["set-default".into(), device.stream.id.to_string()],
                )?;
            }
        }
    }
    Ok(())
}

// A solo session owns the original mute state of each identified playback stream.
// Track the serial as well as the node ID because PipeWire may reuse IDs.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
struct StreamKey {
    application: String,
    id: u64,
    serial: String,
}
fn playback_streams(graph: &AudioSnapshot) -> BTreeMap<StreamKey, Option<bool>> {
    graph
        .applications
        .iter()
        .flat_map(|app| {
            app.streams.iter().map(|stream| {
                (
                    StreamKey {
                        application: app.identity.clone(),
                        id: stream.id,
                        serial: stream.serial.clone(),
                    },
                    stream.muted,
                )
            })
        })
        .collect()
}
fn set_stream_mute(key: &StreamKey, muted: bool) -> Result<()> {
    let graph = snapshot()?;
    if !playback_streams(&graph).contains_key(key) || key.serial.is_empty() {
        return Err("Playback stream disappeared or could not be identified".into());
    }
    run(
        "wpctl",
        &[
            "set-mute".into(),
            key.id.to_string(),
            if muted { "1" } else { "0" }.into(),
        ],
    )?;
    Ok(())
}

#[derive(Default)]
pub struct SoloController {
    target: Option<String>,
    original: BTreeMap<StreamKey, bool>,
}
impl SoloController {
    pub fn target(&self) -> Option<&str> {
        self.target.as_deref()
    }
    pub fn needs_restore(&self) -> bool {
        !self.original.is_empty()
    }

    pub fn toggle(&mut self, identity: &str) -> Result<()> {
        if self.target.as_deref() == Some(identity) {
            return self.restore();
        }
        let graph = snapshot()?;
        let streams = playback_streams(&graph);
        if !streams.keys().any(|key| key.application == identity) {
            return Err("The selected application has no active playback".into());
        }
        if streams
            .iter()
            .any(|(key, muted)| key.serial.is_empty() || muted.is_none())
        {
            return Err("Could not identify and read every playback stream's mute state".into());
        }
        self.target = Some(identity.into());
        self.apply(&streams, true)
    }

    // Register new playback streams before changing them. On partial failure retain
    // the original values and restore the whole session, including successful writes.
    fn apply(&mut self, streams: &BTreeMap<StreamKey, Option<bool>>, all: bool) -> Result<()> {
        let target = self.target.clone().expect("active solo session");
        self.original.retain(|key, _| streams.contains_key(key));
        let mut changes = Vec::new();
        for (key, muted) in streams {
            let Some(muted) = muted.filter(|_| !key.serial.is_empty()) else {
                continue;
            };
            let new = !self.original.contains_key(key);
            self.original.entry(key.clone()).or_insert(muted);
            let desired = key.application != target;
            if (new || all) && muted != desired {
                changes.push((key.clone(), desired));
            }
        }
        for (key, desired) in changes {
            if let Err(error) = set_stream_mute(&key, desired) {
                let restored = self.restore();
                return Err(match restored {
                    Ok(()) => format!("Solo canceled: {error}"),
                    Err(restore) => format!("Solo canceled: {error}. Restore pending: {restore}"),
                });
            }
        }
        Ok(())
    }

    pub fn refresh(&mut self, graph: &AudioSnapshot) -> Result<()> {
        let Some(target) = self.target.as_deref() else {
            return if self.needs_restore() {
                self.restore()
            } else {
                Ok(())
            };
        };
        let streams = playback_streams(graph);
        if !streams.keys().any(|key| key.application == target) {
            return self.restore();
        }
        self.apply(&streams, false)
    }

    pub fn restore(&mut self) -> Result<()> {
        self.target = None;
        if self.original.is_empty() {
            return Ok(());
        }
        let graph = snapshot()?;
        let streams = playback_streams(&graph);
        let mut failure = None;
        self.original.retain(|key, original| {
            let Some(current) = streams.get(key) else {
                // A vanished or replaced stream no longer owns this mute value.
                return false;
            };
            if *current == Some(*original) {
                return false;
            }
            if current.is_none() {
                failure.get_or_insert_with(|| "Playback mute state is unavailable".into());
                return true;
            }
            match set_stream_mute(key, *original) {
                Ok(()) => false,
                Err(error) => {
                    failure.get_or_insert(error);
                    true
                }
            }
        });
        failure.map_or(Ok(()), Err)
    }
}

fn application_operation(
    application: &AudioApplication,
    operation: AudioOperation,
) -> Result<AudioOperation> {
    if operation != AudioOperation::Toggle {
        return Ok(operation);
    }
    if application
        .streams
        .iter()
        .any(|stream| stream.muted.is_none())
    {
        return Err("Could not read every playback stream's mute state".into());
    }
    Ok(
        if application
            .streams
            .iter()
            .all(|stream| stream.muted == Some(true))
        {
            AudioOperation::Unmute
        } else {
            AudioOperation::Mute
        },
    )
}

fn cycle_output(snapshot: &AudioSnapshot, steps: i32) -> Result<&AudioDevice> {
    let outputs: Vec<_> = snapshot
        .devices
        .iter()
        .filter(|device| device.kind == DeviceKind::Output)
        .collect();
    if outputs.len() < 2 {
        return Err("Connect another audio output to switch".into());
    }
    let start = outputs
        .iter()
        .position(|device| device.name == snapshot.default_output)
        .map(|index| index as i64)
        .unwrap_or(if steps > 0 { -1 } else { 0 });
    Ok(outputs[(start + i64::from(steps)).rem_euclid(outputs.len() as i64) as usize])
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn node(id: u64, media_class: &str, name: &str, percent: f64, muted: bool) -> Value {
        json!({"id":id,"type":NODE,"info":{"state":"running","props":{"media.class":media_class,"node.name":name,"node.description":name,"object.serial":id+100},"params":{"Props":[{"mute":muted,"channelVolumes":[percent.powi(3)]}]}}})
    }

    #[test]
    fn graph_resolves_stable_device_names_and_grouped_playback() {
        let mut first = node(20, "Stream/Output/Audio", "stream-a", 0.7, false);
        first["info"]["props"]["client.id"] = json!(50);
        let mut second = node(21, "Stream/Output/Audio", "stream-b", 0.4, true);
        second["info"]["props"]["client.id"] = json!(50);
        let mut old = node(22, "Stream/Output/Audio", "old", 0.5, false);
        old["info"]["props"]["client.id"] = json!(50);
        let graph = json!([
            node(1,"Audio/Sink","Speakers",0.9,false),
            node(2,"Audio/Sink","Headphones",0.5,true),
            node(3,"Audio/Source","Microphone",0.4,false),
            node(4,"Audio/Sink","Duplicate",0.8,false),
            node(5,"Audio/Sink","Duplicate",0.9,false),
            first,second,old,
            {"id":50,"type":CLIENT,"info":{"props":{"application.name":"Music","application.process.binary":"music"}}},
            {"id":60,"type":METADATA,"props":{"metadata.name":"default"},"metadata":[{"subject":0,"key":"default.audio.sink","value":"{\"name\":\"Speakers\"}"},{"subject":0,"key":"default.audio.source","value":{"name":"Microphone"}}]}
        ]);
        let mut bytes = serde_json::to_vec(&graph).unwrap();
        bytes.extend(b"\n[{\"id\":22,\"info\":null}]\n");
        let snapshot = AudioSnapshot::parse(&bytes).unwrap();
        assert_eq!(snapshot.devices.len(), 3);
        assert_eq!(
            snapshot.device(DeviceKind::Output, "").unwrap().name,
            "Speakers"
        );
        assert_eq!(
            snapshot.device(DeviceKind::Input, "").unwrap().name,
            "Microphone"
        );
        assert!(snapshot.device(DeviceKind::Output, "Duplicate").is_none());
        let application = snapshot
            .application("process:[\"music\", \"Music\"]")
            .unwrap();
        assert!(application.playing);
        assert_eq!(application.streams.len(), 2);
        assert_eq!(application.streams[0].serial, "120");
        assert_eq!(
            snapshot
                .reading(&AudioTarget::Application(application.identity.clone()))
                .unwrap(),
            "Some muted\n40–70%"
        );
        assert_eq!(
            application_operation(application, AudioOperation::Toggle).unwrap(),
            AudioOperation::Mute
        );
        assert_eq!(cycle_output(&snapshot, 1).unwrap().name, "Headphones");
        assert_eq!(cycle_output(&snapshot, -1).unwrap().name, "Headphones");
    }

    #[test]
    #[ignore = "requires the isolated PipeWire fixture"]
    fn private_pipewire_controls_volume_mute_and_switches_output() {
        assert_eq!(
            std::env::var("STREAMLUX_PRIVATE_AUDIO_FIXTURE").as_deref(),
            Ok("1")
        );
        let graph = snapshot().unwrap();
        assert_eq!(graph.devices.len(), 2);
        assert!(
            graph
                .devices
                .iter()
                .all(|device| device.name.starts_with("streamlux_test_sink_"))
        );
        let target = AudioTarget::Device {
            kind: DeviceKind::Output,
            name: "streamlux_test_sink_a".into(),
        };
        let run = |operation| {
            execute(&AudioRequest {
                target: target.clone(),
                operation,
            })
            .unwrap()
        };
        run(AudioOperation::Set(50));
        assert_eq!(
            snapshot()
                .unwrap()
                .device(DeviceKind::Output, "streamlux_test_sink_a")
                .unwrap()
                .stream
                .volume,
            Some(50)
        );
        run(AudioOperation::Adjust(-10));
        assert_eq!(
            snapshot()
                .unwrap()
                .device(DeviceKind::Output, "streamlux_test_sink_a")
                .unwrap()
                .stream
                .volume,
            Some(40)
        );
        run(AudioOperation::Adjust(15));
        assert_eq!(
            snapshot()
                .unwrap()
                .device(DeviceKind::Output, "streamlux_test_sink_a")
                .unwrap()
                .stream
                .volume,
            Some(55)
        );
        run(AudioOperation::Mute);
        assert_eq!(
            snapshot()
                .unwrap()
                .device(DeviceKind::Output, "streamlux_test_sink_a")
                .unwrap()
                .stream
                .muted,
            Some(true)
        );
        run(AudioOperation::Toggle);
        assert_eq!(
            snapshot()
                .unwrap()
                .device(DeviceKind::Output, "streamlux_test_sink_a")
                .unwrap()
                .stream
                .muted,
            Some(false)
        );
        let before = snapshot().unwrap().default_output;
        execute(&AudioRequest {
            target: AudioTarget::OutputCycle,
            operation: AudioOperation::Cycle(1),
        })
        .unwrap();
        let after = snapshot().unwrap().default_output;
        assert_ne!(before, after);
        execute(&AudioRequest {
            target: AudioTarget::OutputCycle,
            operation: AudioOperation::Cycle(-1),
        })
        .unwrap();
        assert_eq!(snapshot().unwrap().default_output, before);
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            if snapshot()
                .unwrap()
                .application("id:streamlux.fixture")
                .is_some_and(|app| app.streams.len() == 2)
            {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "two private playback streams were not discovered"
            );
            std::thread::sleep(Duration::from_millis(50));
        }
        let application = AudioTarget::Application("id:streamlux.fixture".into());
        let run = |operation| {
            execute(&AudioRequest {
                target: application.clone(),
                operation,
            })
            .unwrap()
        };
        run(AudioOperation::Set(60));
        let graph = snapshot().unwrap();
        let playback = graph.application("id:streamlux.fixture").unwrap();
        assert!(
            playback
                .streams
                .iter()
                .all(|stream| stream.volume == Some(60))
        );
        run(AudioOperation::Adjust(-5));
        assert!(
            snapshot()
                .unwrap()
                .application("id:streamlux.fixture")
                .unwrap()
                .streams
                .iter()
                .all(|stream| stream.volume == Some(55))
        );
        run(AudioOperation::Toggle);
        assert!(
            snapshot()
                .unwrap()
                .application("id:streamlux.fixture")
                .unwrap()
                .streams
                .iter()
                .all(|stream| stream.muted == Some(true))
        );
        run(AudioOperation::Toggle);
        assert!(
            snapshot()
                .unwrap()
                .application("id:streamlux.fixture")
                .unwrap()
                .streams
                .iter()
                .all(|stream| stream.muted == Some(false))
        );
    }

    #[test]
    #[ignore = "requires isolated PipeWire fixture"]
    fn private_pipewire_solo_restores_mixed_mutes_and_new_streams() {
        assert_eq!(
            std::env::var("STREAMLUX_PRIVATE_AUDIO_FIXTURE").as_deref(),
            Ok("1")
        );
        struct Playback(std::process::Child);
        impl Drop for Playback {
            fn drop(&mut self) {
                let _ = self.0.kill();
                let _ = self.0.wait();
            }
        }
        let spawn = |id: &str| {
            let properties =
                serde_json::json!({"application.id": id, "application.name": id}).to_string();
            Playback(
                Command::new("pw-cat")
                    .args([
                        "--playback",
                        "--raw",
                        "--target",
                        "streamlux_test_sink_a",
                        "--properties",
                        &properties,
                        "-",
                    ])
                    .stdin(std::fs::File::open("/dev/zero").unwrap())
                    .stdout(Stdio::null())
                    .stderr(Stdio::null())
                    .spawn()
                    .unwrap(),
            )
        };
        let wait_for = |identity: &str, count: usize| {
            let deadline = Instant::now() + Duration::from_secs(5);
            loop {
                let graph = snapshot().unwrap();
                if graph.application(identity).is_some_and(|app| {
                    app.streams.len() == count
                        && app
                            .streams
                            .iter()
                            .all(|stream| stream.muted.is_some() && !stream.serial.is_empty())
                }) {
                    break graph;
                }
                assert!(
                    Instant::now() < deadline,
                    "Missing fixture application {identity}"
                );
                std::thread::sleep(Duration::from_millis(50));
            }
        };
        let primary = "id:streamlux.fixture";
        let other = "id:streamlux.solo.other";
        let newcomer = "id:streamlux.solo.new";
        let companion = spawn("streamlux.solo.other");
        let graph = wait_for(primary, 2);
        let key = playback_streams(&graph)
            .into_keys()
            .find(|key| key.application == primary)
            .unwrap();
        set_stream_mute(&key, true).unwrap();
        let graph = wait_for(other, 1);
        assert!(
            graph
                .devices
                .iter()
                .all(|device| device.name.starts_with("streamlux_test_sink_"))
        );
        let original = playback_streams(&graph);
        assert_eq!(original[&key], Some(true));
        let mut solo = SoloController::default();
        solo.toggle(primary).unwrap();
        assert_eq!(solo.target(), Some(primary));
        let active = playback_streams(&snapshot().unwrap());
        assert!(
            active
                .iter()
                .all(|(key, muted)| *muted == Some(key.application != primary))
        );
        let new_stream = spawn("streamlux.solo.new");
        let graph = wait_for(newcomer, 1);
        let new_original = playback_streams(&graph)
            .into_iter()
            .find(|(key, _)| key.application == newcomer)
            .unwrap();
        solo.refresh(&graph).unwrap();
        assert_eq!(
            playback_streams(&snapshot().unwrap())[&new_original.0],
            Some(true)
        );
        solo.toggle(other).unwrap();
        assert!(
            playback_streams(&snapshot().unwrap())
                .iter()
                .all(|(key, muted)| *muted == Some(key.application != other))
        );
        drop(companion);
        let deadline = Instant::now() + Duration::from_secs(5);
        let graph = loop {
            let graph = snapshot().unwrap();
            if graph.application(other).is_none() {
                break graph;
            }
            assert!(Instant::now() < deadline);
            std::thread::sleep(Duration::from_millis(50));
        };
        solo.refresh(&graph).unwrap();
        let restored = playback_streams(&snapshot().unwrap());
        assert_eq!(solo.target(), None);
        assert!(!solo.needs_restore());
        for (key, muted) in original {
            if key.application != other {
                assert_eq!(restored[&key], muted);
            }
        }
        assert_eq!(restored[&new_original.0], new_original.1);
        drop(new_stream);
    }

    #[test]
    fn signed_mixer_commands_and_group_mute_are_validated() {
        assert_eq!(
            command("42", AudioOperation::Adjust(-250))
                .unwrap()
                .unwrap(),
            ["set-volume", "--limit", "1.0", "42", "100%-"]
        );
        assert_eq!(
            command("42", AudioOperation::Adjust(3)).unwrap().unwrap(),
            ["set-volume", "--limit", "1.0", "42", "3%+"]
        );
        assert!(command("42", AudioOperation::Set(101)).is_err());
        assert!(command("42", AudioOperation::Adjust(0)).unwrap().is_none());
        let mut application = AudioApplication {
            identity: "id:player".into(),
            label: "Player".into(),
            detail: String::new(),
            streams: vec![AudioStream {
                id: 42,
                serial: "42".into(),
                volume: Some(50),
                muted: Some(true),
            }],
            playing: true,
        };
        assert_eq!(
            application_operation(&application, AudioOperation::Toggle).unwrap(),
            AudioOperation::Unmute
        );
        application.streams[0].muted = None;
        assert!(application_operation(&application, AudioOperation::Toggle).is_err());
    }
}
