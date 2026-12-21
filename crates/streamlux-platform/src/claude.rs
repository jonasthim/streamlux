//! Local Claude Code session metadata and bounded transcript usage accounting.
use chrono::DateTime;
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File, OpenOptions},
    io::{BufRead, BufReader, Read, Seek, SeekFrom},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

const TAIL_BYTES: u64 = 192 * 1024;
const IDLE_AFTER_MS: u64 = 15 * 60 * 1000;
const RECENT_FOR_MS: u64 = 24 * 60 * 60 * 1000;
const TERMINALS: &[&str] = &[
    "alacritty",
    "code",
    "code-oss",
    "codium",
    "foot",
    "ghostty",
    "gnome-terminal-",
    "kitty",
    "konsole",
    "kgx",
    "mate-terminal",
    "ptyxis",
    "qterminal",
    "terminator",
    "tilix",
    "wezterm-gui",
    "xfce4-terminal",
    "xterm",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum State {
    Waiting,
    Working,
    Idle,
}
impl State {
    pub fn label(self) -> &'static str {
        match self {
            Self::Waiting => "Waiting",
            Self::Working => "Working",
            Self::Idle => "Idle",
        }
    }
}
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub struct ProcessIdentity {
    pub pid: u32,
    pub start: String,
}
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Session {
    pub identity: String,
    pub title: String,
    pub directory: String,
    pub state: State,
    pub question: String,
    pub tokens: u64,
    pub modified: u64,
    pub processes: Vec<ProcessIdentity>,
    pub input_tokens: Option<u64>,
    pub timestamped_input: Option<(i64, u64)>,
}
impl Session {
    pub fn running(&self) -> bool {
        !self.processes.is_empty()
    }
    pub fn status(&self) -> &'static str {
        if self.running() {
            self.state.label()
        } else {
            "Saved"
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Inventory {
    pub sessions: Vec<Session>,
    pub slots: Vec<Option<String>>,
}
impl Inventory {
    pub fn update(&mut self, sessions: Vec<Session>) {
        let mut remaining: BTreeSet<_> = sessions
            .iter()
            .filter(|session| session.running())
            .map(|session| session.identity.as_str())
            .collect();
        for slot in &mut self.slots {
            if slot
                .as_ref()
                .is_none_or(|id| !remaining.remove(id.as_str()))
            {
                *slot = None;
            }
        }
        let mut newcomers = sessions
            .iter()
            .filter(|session| remaining.contains(session.identity.as_str()))
            .map(|session| Some(session.identity.clone()));
        for slot in &mut self.slots {
            if slot.is_none() {
                *slot = newcomers.next().flatten();
            }
        }
        self.slots.extend(newcomers);
        while self.slots.last() == Some(&None) {
            self.slots.pop();
        }
        self.sessions = sessions;
    }
    pub fn by_id(&self, id: &str) -> Option<&Session> {
        self.sessions
            .iter()
            .find(|session| session.identity.eq_ignore_ascii_case(id))
    }
    pub fn select(
        &self,
        identity: &str,
        waiting: bool,
        slot: Option<usize>,
        running_only: bool,
    ) -> Option<&Session> {
        if identity.is_empty()
            && running_only
            && let Some(slot) = slot
        {
            return self
                .slots
                .get(slot.checked_sub(1)?)?
                .as_ref()
                .and_then(|id| self.by_id(id))
                .filter(|session| !waiting || session.state == State::Waiting);
        }
        let mut matches = self.sessions.iter().filter(|session| {
            (identity.is_empty() || session.identity.eq_ignore_ascii_case(identity))
                && (!waiting || session.state == State::Waiting)
                && (!running_only || session.running())
        });
        if identity.is_empty()
            && let Some(slot) = slot
        {
            return matches.nth(slot.checked_sub(1)?);
        }
        matches.max_by_key(|session| (waiting && session.running(), session.modified))
    }
}

pub fn home() -> PathBuf {
    std::env::var_os("CLAUDE_CONFIG_DIR")
        .filter(|path| !path.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            std::env::var_os("HOME")
                .map(PathBuf::from)
                .unwrap_or_default()
                .join(".claude")
        })
}

pub fn valid_id(identity: &str) -> bool {
    identity.len() == 36
        && identity.bytes().enumerate().all(|(index, byte)| {
            if matches!(index, 8 | 13 | 18 | 23) {
                byte == b'-'
            } else {
                byte.is_ascii_hexdigit()
            }
        })
}
fn text(value: &Value) -> &str {
    value.as_str().unwrap_or_default()
}
fn visible_text(value: &Value, limit: usize) -> String {
    text(value)
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .filter(|ch| !ch.is_control())
        .take(limit)
        .collect()
}
fn directory(value: &Value) -> String {
    let value = text(value);
    if value.starts_with('/') && !value.contains('\0') {
        value.into()
    } else {
        String::new()
    }
}
fn basename(path: &str) -> &str {
    Path::new(path)
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or_default()
}
fn time_ms(time: SystemTime) -> u64 {
    time.duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
        .min(u128::from(u64::MAX)) as u64
}

fn open_regular(path: &Path) -> std::io::Result<File> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    if !file.metadata()?.is_file() {
        return Err(std::io::Error::other("not a regular file"));
    }
    Ok(file)
}

struct Process {
    name: String,
    parent: u32,
    start: String,
}
fn local_process(pid: u32, proc: &Path) -> Option<Process> {
    let directory = proc.join(pid.to_string());
    if directory.metadata().ok()?.uid() != unsafe { libc::getuid() } {
        return None;
    }
    let raw = fs::read_to_string(directory.join("stat")).ok()?;
    let (heading, fields) = raw.rsplit_once(") ")?;
    let name = heading.split_once('(')?.1;
    let fields: Vec<_> = fields.split_whitespace().collect();
    if matches!(*fields.first()?, "Z" | "X") {
        return None;
    }
    Some(Process {
        name: name.into(),
        parent: fields.get(1)?.parse().ok()?,
        start: fields.get(19)?.to_string(),
    })
}
fn verified_process(identity: &ProcessIdentity, proc: &Path) -> Option<Process> {
    let process = local_process(identity.pid, proc)?;
    (matches!(process.name.as_str(), "claude" | "claude-code") && process.start == identity.start)
        .then_some(process)
}

pub fn session_pids(session: &Session, proc: &Path) -> Vec<u32> {
    let mut candidates = BTreeSet::new();
    for identity in &session.processes {
        let Some(process) = verified_process(identity, proc) else {
            continue;
        };
        candidates.insert(identity.pid);
        let mut parent = process.parent;
        for _ in 0..24 {
            if parent <= 1 {
                break;
            }
            let Some(process) = local_process(parent, proc) else {
                break;
            };
            if TERMINALS.contains(&process.name.as_str()) {
                candidates.insert(parent);
            }
            parent = process.parent;
        }
    }
    candidates.into_iter().collect()
}

fn registered_sessions(home: &Path, proc: &Path) -> BTreeMap<String, Session> {
    let mut sessions: BTreeMap<String, Session> = BTreeMap::new();
    let Ok(entries) = fs::read_dir(home.join("sessions")) else {
        return sessions;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|suffix| suffix.to_str()) != Some("json") {
            continue;
        }
        let Some(pid) = path
            .file_stem()
            .and_then(|name| name.to_str())
            .and_then(|name| name.parse::<u32>().ok())
        else {
            continue;
        };
        let Ok(file) = open_regular(&path) else {
            continue;
        };
        let Ok(info) = file.metadata() else {
            continue;
        };
        if info.len() > 32768 {
            continue;
        }
        let Ok(data) = serde_json::from_reader::<_, Value>(file.take(32769)) else {
            continue;
        };
        if data["pid"].as_u64() != Some(u64::from(pid)) || data["kind"] != "interactive" {
            continue;
        }
        let identity = text(&data["sessionId"]);
        let start = text(&data["procStart"]);
        if !valid_id(identity) || start.is_empty() {
            continue;
        }
        let process = ProcessIdentity {
            pid,
            start: start.into(),
        };
        if verified_process(&process, proc).is_none() {
            continue;
        }
        let identity = identity.to_ascii_lowercase();
        let directory = directory(&data["cwd"]);
        let state = match text(&data["status"]) {
            "busy" => State::Working,
            "waiting" => State::Waiting,
            _ => State::Idle,
        };
        let mut title = visible_text(&data["name"], 120);
        if title.is_empty() {
            title = basename(&directory).into();
        }
        if title.is_empty() {
            title = "Claude Code session".into();
        }
        let modified = info.modified().map(time_ms).unwrap_or(0);
        let mut session = Session {
            identity: identity.clone(),
            title,
            directory,
            state,
            question: String::new(),
            tokens: 0,
            modified,
            processes: vec![process],
            input_tokens: None,
            timestamped_input: None,
        };
        if let Some(previous) = sessions.get(&identity) {
            let mut processes = previous.processes.clone();
            processes.extend(session.processes.clone());
            processes.sort();
            processes.dedup();
            if previous.modified > session.modified {
                session = previous.clone();
            }
            session.processes = processes;
        }
        sessions.insert(identity, session);
    }
    sessions
}

fn transcript_records(path: &Path) -> std::io::Result<Vec<Value>> {
    let mut file = open_regular(path)?;
    let size = file.metadata()?.len();
    let skip = size.saturating_sub(TAIL_BYTES);
    file.seek(SeekFrom::Start(skip))?;
    let mut reader = BufReader::new(file.take(TAIL_BYTES));
    if skip > 0 {
        let mut partial = Vec::new();
        reader.read_until(b'\n', &mut partial)?;
    }
    let mut bytes = Vec::new();
    reader.read_to_end(&mut bytes)?;
    Ok(bytes
        .split(|byte| *byte == b'\n')
        .filter_map(|line| serde_json::from_slice::<Value>(line).ok())
        .filter(Value::is_object)
        .collect())
}

fn collect_output(usage: &mut BTreeMap<String, u64>, message: &Value) {
    if let (Some(id), Some(tokens)) = (
        message["id"].as_str(),
        message["usage"]["output_tokens"].as_u64(),
    ) {
        let count = usage.entry(id.into()).or_default();
        *count = (*count).max(tokens);
    }
}
fn input_tokens(message: &Value) -> Option<u64> {
    let usage = message["usage"].as_object()?;
    let input = usage.get("input_tokens")?.as_u64()?;
    let mut count = input;
    for key in ["cache_read_input_tokens", "cache_creation_input_tokens"] {
        if let Some(value) = usage.get(key) {
            count = count.checked_add(value.as_u64()?)?;
        }
    }
    Some(count)
}
fn timestamp(record: &Value) -> Option<i64> {
    DateTime::parse_from_rfc3339(record["timestamp"].as_str()?)
        .ok()
        .map(|value| value.timestamp_millis())
}

fn decode_session(path: &Path, modified: u64, now: u64, agents: &[PathBuf]) -> Option<Session> {
    let mut title = String::new();
    let mut cwd = String::new();
    let mut state = None;
    let mut questions: Vec<(String, String)> = Vec::new();
    let mut usage = BTreeMap::new();
    let mut request_id: Option<String> = None;
    let mut recorded_input = None;
    let mut request_time = None;
    let mut timestamped_input = None;
    for record in transcript_records(path).ok()? {
        if record["isSidechain"].as_bool() == Some(true) {
            continue;
        }
        let directory = directory(&record["cwd"]);
        if !directory.is_empty() {
            cwd = directory;
        }
        if matches!(text(&record["type"]), "ai-title" | "custom-title") {
            let found = visible_text(
                if record["customTitle"]
                    .as_str()
                    .is_some_and(|title| !title.is_empty())
                {
                    &record["customTitle"]
                } else {
                    &record["aiTitle"]
                },
                120,
            );
            if !found.is_empty() {
                title = found;
            }
        }
        let message = &record["message"];
        if !message.is_object() {
            continue;
        }
        let content = message["content"]
            .as_array()
            .map(Vec::as_slice)
            .unwrap_or_default();
        match text(&record["type"]) {
            "user" => {
                let mut relevant = false;
                for item in content.iter().filter(|item| item["type"] == "tool_result") {
                    relevant = true;
                    if let Some(id) = item["tool_use_id"].as_str() {
                        questions.retain(|(identity, _)| identity != id);
                    }
                }
                if !relevant {
                    questions.clear();
                }
                state = Some(State::Working);
            }
            "assistant" => {
                state = Some(
                    if matches!(text(&message["stop_reason"]), "end_turn" | "stop_sequence") {
                        State::Idle
                    } else {
                        State::Working
                    },
                );
                collect_output(&mut usage, message);
                if let Some(count) = input_tokens(message) {
                    let id = message["id"].as_str().map(str::to_owned);
                    if id.is_some() && id == request_id && recorded_input.is_some() {
                        recorded_input = Some(count.max(recorded_input.unwrap()));
                        if request_time.is_none() {
                            request_time = timestamp(&record);
                        }
                    } else {
                        request_id = id;
                        recorded_input = Some(count);
                        request_time = timestamp(&record);
                    }
                    if let Some(time) = request_time
                        && timestamped_input.is_none_or(|(previous, _)| time >= previous)
                    {
                        timestamped_input = Some((time, recorded_input.unwrap()));
                    }
                }
                for item in content
                    .iter()
                    .filter(|item| item["type"] == "tool_use" && item["name"] == "AskUserQuestion")
                {
                    let Some(id) = item["id"].as_str() else {
                        continue;
                    };
                    if !item["input"].is_object() {
                        continue;
                    }
                    let prompt = item["input"]["questions"]
                        .as_array()
                        .and_then(|items| {
                            items
                                .iter()
                                .map(|item| visible_text(&item["question"], 500))
                                .find(|text| !text.is_empty())
                        })
                        .unwrap_or_else(|| "Waiting for your answer".into());
                    if let Some((_, previous)) =
                        questions.iter_mut().find(|(identity, _)| identity == id)
                    {
                        *previous = prompt;
                    } else {
                        questions.push((id.into(), prompt));
                    }
                }
            }
            _ => {}
        }
    }
    let mut state = state?;
    for agent in agents {
        if let Ok(records) = transcript_records(agent) {
            for record in records
                .iter()
                .filter(|record| record["type"] == "assistant")
            {
                collect_output(&mut usage, &record["message"]);
            }
        }
    }
    let question = questions
        .last()
        .map(|(_, question)| question.clone())
        .unwrap_or_default();
    if !question.is_empty() {
        state = State::Waiting;
    } else if now.saturating_sub(modified) > IDLE_AFTER_MS {
        state = State::Idle;
    }
    if title.is_empty() {
        title = basename(&cwd).into();
    }
    if title.is_empty() {
        title = path
            .parent()
            .and_then(Path::file_name)
            .and_then(|name| name.to_str())
            .unwrap_or("Claude Code session")
            .into();
    }
    Some(Session {
        identity: path.file_stem()?.to_str()?.to_ascii_lowercase(),
        title,
        directory: cwd,
        state,
        question,
        tokens: usage
            .values()
            .fold(0_u64, |sum, value| sum.saturating_add(*value)),
        modified,
        processes: Vec::new(),
        input_tokens: recorded_input,
        timestamped_input,
    })
}

pub fn scan_sessions(home: &Path, proc: &Path, now: SystemTime) -> Vec<Session> {
    let now = time_ms(now);
    let live = registered_sessions(home, proc);
    let mut candidates = Vec::new();
    if let Ok(projects) = fs::read_dir(home.join("projects")) {
        for project in projects.flatten() {
            if !project.file_type().is_ok_and(|kind| kind.is_dir()) {
                continue;
            }
            let Ok(entries) = fs::read_dir(project.path()) else {
                continue;
            };
            for entry in entries.flatten() {
                let path = entry.path();
                if path.extension().and_then(|suffix| suffix.to_str()) != Some("jsonl")
                    || !entry.file_type().is_ok_and(|kind| kind.is_file())
                {
                    continue;
                }
                let Some(id) = path
                    .file_stem()
                    .and_then(|name| name.to_str())
                    .filter(|name| valid_id(name))
                else {
                    continue;
                };
                let Ok(modified) = entry
                    .metadata()
                    .and_then(|info| info.modified())
                    .map(time_ms)
                else {
                    continue;
                };
                let running = live.contains_key(&id.to_ascii_lowercase());
                if now.saturating_sub(modified) <= RECENT_FOR_MS || running {
                    candidates.push((running, modified, path));
                }
            }
        }
    }
    candidates.sort_unstable_by(|a, b| b.cmp(a));
    candidates.truncate(64);
    let mut agent_candidates = Vec::new();
    for (_, _, transcript) in &candidates {
        let container = transcript.with_extension("");
        let agents = container.join("subagents");
        if container.is_symlink() || agents.is_symlink() {
            continue;
        }
        if let Ok(entries) = fs::read_dir(&agents) {
            for entry in entries.flatten() {
                let path = entry.path();
                if !entry.file_type().is_ok_and(|kind| kind.is_file())
                    || !path
                        .file_name()
                        .and_then(|name| name.to_str())
                        .is_some_and(|name| name.starts_with("agent-") && name.ends_with(".jsonl"))
                {
                    continue;
                }
                if let Ok(modified) = entry
                    .metadata()
                    .and_then(|info| info.modified())
                    .map(time_ms)
                    && now.saturating_sub(modified) <= RECENT_FOR_MS
                {
                    agent_candidates.push((modified, path, transcript.clone()));
                }
            }
        }
    }
    agent_candidates.sort_unstable_by(|a, b| b.cmp(a));
    agent_candidates.truncate(24);
    let mut agents: BTreeMap<PathBuf, Vec<PathBuf>> = BTreeMap::new();
    for (_, path, parent) in agent_candidates {
        agents.entry(parent).or_default().push(path);
    }
    let mut results: BTreeMap<String, Session> = BTreeMap::new();
    for (_, modified, path) in candidates {
        if let Some(session) = decode_session(
            &path,
            modified,
            now,
            agents.get(&path).map(Vec::as_slice).unwrap_or_default(),
        ) {
            results.entry(session.identity.clone()).or_insert(session);
        }
    }
    for (identity, mut registered) in live {
        if let Some(transcript) = results.remove(&identity) {
            if registered.title == basename(&registered.directory)
                || registered.title == "Claude Code session"
            {
                registered.title = transcript.title;
            }
            if registered.directory.is_empty() {
                registered.directory = transcript.directory;
            }
            if !transcript.question.is_empty() {
                registered.state = State::Waiting;
            }
            registered.question = transcript.question;
            registered.tokens = transcript.tokens;
            registered.input_tokens = transcript.input_tokens;
            registered.timestamped_input = transcript.timestamped_input;
            registered.modified = registered.modified.max(transcript.modified);
        }
        results.insert(identity, registered);
    }
    let mut results: Vec<_> = results.into_values().collect();
    results.sort_by(|a, b| {
        (
            a.state,
            !a.running(),
            std::cmp::Reverse(a.modified),
            &a.identity,
        )
            .cmp(&(
                b.state,
                !b.running(),
                std::cmp::Reverse(b.modified),
                &b.identity,
            ))
    });
    results
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Usage {
    pub lines: Vec<String>,
    pub summary: String,
}
fn compact(count: u64) -> String {
    for (divisor, suffix) in [(1_000_000_000, "B"), (1_000_000, "M"), (1_000, "k")] {
        if count >= divisor {
            let whole = count / divisor;
            let tenth = (count % divisor) * 10 / divisor;
            return if tenth > 0 && whole < 10 {
                format!("{whole}.{tenth}{suffix}")
            } else {
                format!("{whole}{suffix}")
            };
        }
    }
    count.to_string()
}
fn grouped(count: u64) -> String {
    let digits = count.to_string();
    let mut result = String::new();
    for (index, character) in digits.chars().enumerate() {
        if index > 0 && (digits.len() - index).is_multiple_of(3) {
            result.push(',');
        }
        result.push(character);
    }
    result
}
pub fn usage(sessions: &[Session], identity: &str) -> Usage {
    let selected = if identity.is_empty() {
        None
    } else {
        sessions
            .iter()
            .find(|session| session.identity.eq_ignore_ascii_case(identity))
    };
    if !identity.is_empty() && selected.is_none() {
        return Usage {
            lines: vec!["—".into()],
            summary: "Selected Claude Code session is unavailable".into(),
        };
    }
    let sessions = selected.map(std::slice::from_ref).unwrap_or(sessions);
    if sessions.is_empty() {
        return Usage {
            lines: vec!["—".into()],
            summary: "No recent Claude Code sessions".into(),
        };
    }
    let tokens = sessions
        .iter()
        .fold(0_u64, |sum, session| sum.saturating_add(session.tokens));
    let active: Vec<_> = sessions
        .iter()
        .filter(|session| session.running())
        .collect();
    let waiting = active
        .iter()
        .filter(|session| session.state == State::Waiting)
        .count();
    let mut lines = vec![format!("{} out", compact(tokens))];
    let mut summary = format!("{} recent output tokens", grouped(tokens));
    let (status, input) = if let Some(selected) = selected {
        let status = selected.status();
        summary = format!("{} · {status} · {summary}", selected.title);
        if let Some(input) = selected.input_tokens {
            summary.push_str(&format!(
                " · {} input tokens in the last recorded request",
                grouped(input)
            ));
        }
        (status.into(), selected.input_tokens)
    } else {
        summary.push_str(&format!(" · {} running · {waiting} waiting", active.len()));
        let status = if waiting > 0 {
            format!("{waiting} waiting")
        } else {
            format!("{} running", active.len())
        };
        let latest = active
            .iter()
            .filter_map(|session| {
                session
                    .timestamped_input
                    .map(|(time, count)| (session, time, count))
            })
            .max_by_key(|(_, time, _)| *time);
        let input = if let Some((session, _, count)) = latest {
            summary.push_str(&format!(
                " · {} used {} input tokens in its latest timestamped request",
                session.title,
                grouped(count)
            ));
            Some(count)
        } else if let Some(session) = active
            .iter()
            .filter(|session| session.input_tokens.is_some())
            .max_by_key(|session| session.modified)
        {
            let count = session.input_tokens.unwrap();
            summary.push_str(&format!(
                " · {} used {} input tokens in its last recorded request",
                session.title,
                grouped(count)
            ));
            Some(count)
        } else {
            None
        };
        (status, input)
    };
    if let Some(input) = input {
        lines.push(format!("{} input", compact(input)));
    }
    lines.push(status);
    Usage { lines, summary }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::io::Write;
    const ID: &str = "30458b02-a38e-4e78-9ff2-b2b1ef349070";
    fn process(proc: &Path, pid: u32, name: &str, parent: u32, start: u64) {
        let dir = proc.join(pid.to_string());
        fs::create_dir_all(&dir).unwrap();
        let fields = format!("S {parent} {} {start}", vec!["0"; 17].join(" "));
        fs::write(dir.join("stat"), format!("{pid} ({name}) {fields}\n")).unwrap();
    }
    fn example(id: &str, title: &str) -> Session {
        Session {
            identity: id.into(),
            title: title.into(),
            directory: "/tmp".into(),
            state: State::Working,
            question: String::new(),
            tokens: 0,
            modified: 0,
            processes: vec![ProcessIdentity {
                pid: 21,
                start: "fixture".into(),
            }],
            input_tokens: None,
            timestamped_input: None,
        }
    }

    #[test]
    fn running_registry_rejects_reused_pids_and_resolves_terminal_ancestors() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        let proc = root.join("proc");
        let registry = root.join("sessions");
        fs::create_dir(&registry).unwrap();
        process(&proc, 84, "claude", 52, 420);
        process(&proc, 52, "bash", 27, 105);
        process(&proc, 27, "konsole", 1, 21);
        fs::write(registry.join("84.json"),serde_json::to_vec(&json!({"kind":"interactive","pid":84,"procStart":"420","sessionId":ID,"name":"Workbench","cwd":"/tmp/example","status":"busy"})).unwrap()).unwrap();
        let sessions = scan_sessions(root, &proc, SystemTime::now());
        assert_eq!(sessions.len(), 1);
        assert_eq!(sessions[0].title, "Workbench");
        assert_eq!(sessions[0].state, State::Working);
        assert_eq!(session_pids(&sessions[0], &proc), vec![27, 84]);
        process(&proc, 84, "claude", 52, 100000);
        assert!(session_pids(&sessions[0], &proc).is_empty());
        assert!(scan_sessions(root, &proc, SystemTime::now()).is_empty());
    }

    #[test]
    fn bounded_transcript_deduplicates_output_and_tracks_waiting_questions_and_latest_input() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        let project = root.join("projects/example");
        fs::create_dir_all(&project).unwrap();
        let path = project.join(format!("{ID}.jsonl"));
        let question = json!({"type":"assistant","cwd":"/tmp/example","timestamp":"2026-12-16T17:00:00Z","message":{"id":"reply","usage":{"output_tokens":12,"input_tokens":100,"cache_read_input_tokens":500,"cache_creation_input_tokens":300},"content":[{"type":"tool_use","name":"AskUserQuestion","id":"ask","input":{"questions":[{"question":"Which branch?"}]}}]}});
        let mut duplicate = question.clone();
        duplicate["timestamp"] = json!("2026-12-16T17:01:00Z");
        duplicate["message"]["usage"] = json!({"output_tokens":12,"input_tokens":10});
        let mut file = File::create(&path).unwrap();
        for record in [
            &question,
            &duplicate,
            &json!({"type":"custom-title","customTitle":"Release work"}),
        ] {
            writeln!(file, "{record}").unwrap();
        }
        drop(file);
        let subagents = project.join(ID).join("subagents");
        fs::create_dir_all(&subagents).unwrap();
        let agent = json!({"type":"assistant","isSidechain":true,"message":{"id":"agent-reply","usage":{"output_tokens":17}}});
        fs::write(
            subagents.join("agent-fixture.jsonl"),
            format!("{question}\n{agent}\n{agent}\n"),
        )
        .unwrap();
        let sessions = scan_sessions(root, &root.join("proc"), SystemTime::now());
        assert_eq!(sessions.len(), 1);
        let session = &sessions[0];
        assert_eq!(session.title, "Release work");
        assert_eq!(session.state, State::Waiting);
        assert_eq!(session.question, "Which branch?");
        assert_eq!(session.tokens, 29);
        assert_eq!(session.input_tokens, Some(900));
        assert_eq!(session.timestamped_input, Some((1797440400000, 900)));
        let mut file = OpenOptions::new().append(true).open(&path).unwrap();
        writeln!(file,"{}",json!({"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"ask"}]}})).unwrap();
        writeln!(file,"{}",json!({"type":"assistant","timestamp":"invalid","message":{"id":"undated","usage":{"input_tokens":400}}})).unwrap();
        let sessions = scan_sessions(root, &root.join("proc"), SystemTime::now());
        assert_eq!(sessions[0].state, State::Working);
        assert!(sessions[0].question.is_empty());
        assert_eq!(sessions[0].input_tokens, Some(400));
        assert_eq!(sessions[0].timestamped_input, Some((1797440400000, 900)));
    }

    #[test]
    fn usage_scopes_context_and_running_slots_keep_their_positions() {
        let mut waiting = example("waiting", "Release work");
        waiting.state = State::Waiting;
        waiting.tokens = 4800;
        waiting.input_tokens = Some(40250);
        waiting.timestamped_input = Some((300, 40250));
        waiting.modified = 900;
        let mut working = example("working", "Mixer work");
        working.tokens = 3;
        working.input_tokens = Some(900);
        working.timestamped_input = Some((600, 100));
        let mut saved = example("saved", "Previous work");
        saved.processes.clear();
        saved.tokens = 500;
        saved.input_tokens = Some(40250);
        let report = usage(&[waiting.clone(), working.clone(), saved.clone()], "");
        assert_eq!(report.lines, ["5.3k out", "100 input", "1 waiting"]);
        assert!(report.summary.contains("Mixer work used 100 input tokens"));
        assert_eq!(
            usage(
                &[waiting.clone(), working.clone(), saved.clone()],
                "WAITING"
            )
            .lines,
            ["4.8k out", "40k input", "Waiting"]
        );
        let third = example("third", "Third");
        let mut inventory = Inventory::default();
        inventory.update(vec![waiting.clone(), working.clone(), third.clone()]);
        assert_eq!(
            inventory.slots,
            [
                Some("waiting".into()),
                Some("working".into()),
                Some("third".into())
            ]
        );
        inventory.update(vec![third.clone(), waiting.clone(), working.clone()]);
        assert_eq!(
            inventory.select("", false, Some(3), true).unwrap().identity,
            "third"
        );
        working.processes.clear();
        inventory.update(vec![third.clone(), waiting.clone(), working]);
        assert_eq!(
            inventory.slots,
            [Some("waiting".into()), None, Some("third".into())]
        );
        let newcomer = example("new", "New");
        inventory.update(vec![third, waiting, newcomer]);
        assert_eq!(
            inventory.slots,
            [
                Some("waiting".into()),
                Some("new".into()),
                Some("third".into())
            ]
        );
    }
}
