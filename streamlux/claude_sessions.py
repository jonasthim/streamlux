"""Read recent Claude Code session state from local transcripts."""

import json
import os
import re
import shutil
import stat
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
from heapq import nlargest
from pathlib import Path
from threading import Thread
from time import time

from gi.repository import GLib

from .action_status import ClaudeStatus
from .system_monitor import Reading
from .x11 import X11Session

CLAUDE_SESSION_ACTIONS = ("claude_session", "claude_continue")
CLAUDE_DEFERRED_ACTIONS = (*CLAUDE_SESSION_ACTIONS, "claude_usage")
CLAUDE_ACTIONS = (*CLAUDE_DEFERRED_ACTIONS, "claude_rack", "claude_session_channel")
SESSION_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z", re.IGNORECASE)
TAIL_BYTES = 192 * 1024
IDLE_AFTER = 15 * 60
RECENT_FOR = 24 * 60 * 60
RECENT_AGENTS = 24
STATE_ORDER = {"Waiting": 0, "Working": 1, "Idle": 2}
LIVE_STATES = {"busy": "Working", "waiting": "Waiting", "idle": "Idle"}
TERMINAL_PROCESSES = {
    "alacritty", "code", "code-oss", "codium", "foot", "ghostty", "gnome-terminal-", "kitty",
    "konsole", "kgx", "mate-terminal", "ptyxis", "qterminal", "terminator", "tilix", "wezterm-gui",
    "xfce4-terminal", "xterm",
}


@dataclass(frozen=True)
class ClaudeSession:
    identity: str
    title: str
    directory: str
    state: str
    question: str
    tokens: int
    modified: float
    processes: tuple[tuple[int, str], ...] = ()
    input_tokens: int | None = None
    timestamped_input: tuple[float, int] | None = None

    @property
    def status(self):
        return ClaudeStatus[self.state.upper()] if self.processes else ClaudeStatus.SAVED


@dataclass
class ClaudeDelivery:
    callback: Callable[[str | None], None] | None = None

    def finish(self, error=None):
        callback, self.callback = self.callback, None
        if callback is not None:
            callback(error)


def visible_text(text, limit=120):
    return " ".join(text.split())[:limit] if isinstance(text, str) else ""


def local_process(pid, proc):
    directory = proc / str(pid)
    if directory.stat().st_uid != os.getuid():
        return None
    heading, fields = (directory / "stat").read_text().rsplit(") ", 1)
    name = heading.partition("(")[2]
    state, parent, *rest = fields.split()
    if state not in {"Z", "X"}:
        return name, int(parent), rest[17]


def verified_claude_process(pid, start, proc):
    try:
        process = local_process(pid, proc)
        if process and process[0] in {"claude", "claude-code"} and process[2] == start:
            return process
    except (OSError, ValueError, IndexError):
        pass


def session_pids(session, *, proc=Path("/proc")):
    candidates = set()
    for pid, start in session.processes:
        process = verified_claude_process(pid, start, proc)
        if process is None:
            continue
        candidates.add(pid)
        parent = process[1]
        for _ in range(24):
            if parent <= 1:
                break
            try:
                process = local_process(parent, proc)
            except (OSError, ValueError, IndexError):
                break
            if process is None:
                break
            name, next_parent, _ = process
            if name in TERMINAL_PROCESSES:
                candidates.add(parent)
            parent = next_parent
    return tuple(sorted(candidates))


def registered_sessions(home, *, proc=Path("/proc")):
    sessions = {}
    for path in (Path(home) / "sessions").glob("*.json"):
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > 32768:
                continue
            pid = int(path.stem)
            with path.open("rb") as handle:
                data = json.loads(handle.read(32769))
            if not isinstance(data, dict) or data.get("pid") != pid or data.get("kind") != "interactive":
                continue
            identity, start = data.get("sessionId"), data.get("procStart")
            if not isinstance(identity, str) or not SESSION_ID.fullmatch(identity) or not isinstance(start, str):
                continue
            if verified_claude_process(pid, start, proc) is None:
                continue
        except (OSError, ValueError, RecursionError):
            continue
        identity = identity.lower()
        directory = data.get("cwd")
        directory = directory if isinstance(directory, str) and directory.startswith("/") and "\0" not in directory else ""
        status = data.get("status")
        state = LIVE_STATES.get(status, "Idle") if isinstance(status, str) else "Idle"
        title = visible_text(data.get("name")) or Path(directory).name or "Claude Code session"
        session = ClaudeSession(identity, title, directory, state, "", 0, info.st_mtime, ((pid, start),))
        existing = sessions.get(identity)
        if existing:
            newest = max((existing, session), key=lambda item: item.modified)
            session = replace(newest, processes=tuple(sorted((*existing.processes, *session.processes))))
        sessions[identity] = session
    return sessions


def transcript_records(path):
    with path.open("rb") as handle:
        skip = max(0, handle.seek(0, os.SEEK_END) - TAIL_BYTES)
        handle.seek(skip)
        if skip:
            handle.readline(TAIL_BYTES)
        lines = handle.read(TAIL_BYTES).splitlines()
    for line in lines:
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(record, dict):
            yield record


def collect_output_tokens(usage, message):
    identity, metrics = message.get("id"), message.get("usage")
    if isinstance(identity, str) and isinstance(metrics, dict) and type(tokens := metrics.get("output_tokens")) is int:
        usage[identity] = max(usage.get(identity, 0), tokens)


def request_input_tokens(message):
    metrics = message.get("usage")
    if not isinstance(metrics, dict) or type(metrics.get("input_tokens")) is not int:
        return None
    fields = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    counts = tuple(metrics.get(field, 0) for field in fields)
    if all(type(count) is int and count >= 0 for count in counts):
        return sum(counts)


def request_timestamp(record):
    value = record.get("timestamp")
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
        except ValueError:
            return None
        if stamp.tzinfo is not None:
            return stamp.timestamp()


def compact_tokens(count):
    for divisor, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "k")):
        if count >= divisor:
            whole, fraction = divmod(count, divisor)
            tenth = fraction * 10 // divisor
            return f"{whole}.{tenth}{suffix}" if tenth and whole < 10 else f"{whole}{suffix}"
    return str(count)


def claude_usage_reading(sessions, identity=""):
    selected = None
    if identity:
        selected = next((session for session in sessions if session.identity == identity.lower()), None)
        if selected is None:
            return Reading(("—",), "Selected Claude Code session is unavailable", "amber")
        sessions = (selected,)
    if not sessions:
        return Reading(("—",), "No recent Claude Code sessions", "neutral")
    tokens = sum(session.tokens for session in sessions)
    active = tuple(session for session in sessions if session.processes)
    waiting = sum(session.status is ClaudeStatus.WAITING for session in active)
    lines = [f"{compact_tokens(tokens)} out"]
    summary = f"{tokens:,} recent output tokens"
    if selected is None:
        summary += f" · {len(active)} running · {waiting} waiting"
        status = f"{waiting} waiting" if waiting else f"{len(active)} running"
        source = max((session for session in active if session.timestamped_input is not None),
                     key=lambda session: session.timestamped_input[0], default=None)
        if source is not None:
            input_count = source.timestamped_input[1]
            request = "latest timestamped request"
        else:
            source = max((session for session in active if session.input_tokens is not None),
                         key=lambda session: session.modified, default=None)
            input_count = source.input_tokens if source is not None else None
            request = "last recorded request"
        if source is not None:
            summary += f" · {source.title} used {input_count:,} input tokens in its {request}"
    else:
        status = selected.state if selected.processes else "Saved"
        summary = f"{selected.title} · {status} · {summary}"
        input_count = selected.input_tokens
        if input_count is not None:
            summary += f" · {input_count:,} input tokens in the last recorded request"
    if input_count is not None:
        lines.append(f"{compact_tokens(input_count)} input")
    lines.append(status)
    return Reading(tuple(lines), summary, "amber" if waiting else "iris")


def recent_agent_transcripts(transcripts, now):
    for _, _, transcript in transcripts:
        container = transcript.with_suffix("")
        agents = container / "subagents"
        if container.is_symlink() or agents.is_symlink():
            continue
        for path in agents.glob("agent-*.jsonl"):
            try:
                info = path.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and now - info.st_mtime <= RECENT_FOR:
                yield info.st_mtime, path, transcript


def decode_session(path, modified, now, agent_paths=()):
    title = directory = state = ""
    questions, usage = {}, {}
    request_id = input_tokens = input_recorded_at = timestamped_input = None
    for record in transcript_records(path):
        if record.get("isSidechain") is True:
            continue
        if isinstance(cwd := record.get("cwd"), str) and cwd.startswith("/") and "\0" not in cwd:
            directory = cwd
        if record.get("type") in {"ai-title", "custom-title"}:
            title = visible_text(record.get("customTitle") or record.get("aiTitle")) or title
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        content = [item for item in content if isinstance(item, dict)] if isinstance(content, list) else []
        if record.get("type") == "user":
            relevant = [item for item in content if item.get("type") == "tool_result"]
            for item in relevant:
                if isinstance(identity := item.get("tool_use_id"), str):
                    questions.pop(identity, None)
            if not relevant:
                questions.clear()
            state = "Working"
        elif record.get("type") == "assistant":
            stops = message.get("stop_reason")
            state = "Idle" if stops in ("end_turn", "stop_sequence") else "Working"
            collect_output_tokens(usage, message)
            if (count := request_input_tokens(message)) is not None:
                identity = message.get("id")
                if isinstance(identity, str) and identity == request_id and input_tokens is not None:
                    input_tokens = max(input_tokens, count)
                    if input_recorded_at is None:
                        input_recorded_at = request_timestamp(record)
                else:
                    request_id, input_tokens = identity, count
                    input_recorded_at = request_timestamp(record)
                if input_recorded_at is not None and (timestamped_input is None
                                                      or input_recorded_at >= timestamped_input[0]):
                    timestamped_input = (input_recorded_at, input_tokens)
            for item in content:
                if item.get("type") == "tool_use" and item.get("name") == "AskUserQuestion":
                    payload, identity = item.get("input"), item.get("id")
                    if not isinstance(payload, dict) or not isinstance(identity, str):
                        continue
                    entries = payload.get("questions")
                    entries = entries if isinstance(entries, list) else []
                    prompts = [visible_text(value.get("question"), limit=500) for value in entries if isinstance(value, dict)]
                    questions[identity] = next((prompt for prompt in prompts if prompt), "Waiting for your answer")
    if not state:
        return None
    for agent_path in agent_paths:
        try:
            for record in transcript_records(agent_path):
                if record.get("type") == "assistant" and isinstance(message := record.get("message"), dict):
                    collect_output_tokens(usage, message)
        except OSError:
            continue
    question = next(reversed(questions.values()), "")
    state = "Waiting" if question else "Idle" if now - modified > IDLE_AFTER else state
    return ClaudeSession(path.stem, title or Path(directory).name or path.parent.name, directory, state,
                         question, sum(usage.values()), modified, input_tokens=input_tokens,
                         timestamped_input=timestamped_input)


def scan_sessions(home, *, now=None, proc=Path("/proc")):
    now = time() if now is None else now
    live = registered_sessions(home, proc=proc)
    root = Path(home) / "projects"
    candidates = []
    for path in root.glob("*/*.jsonl"):
        try:
            if not SESSION_ID.fullmatch(path.stem) or path.is_symlink() or path.parent.is_symlink():
                continue
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                continue
            modified = info.st_mtime
        except OSError:
            continue
        if now - modified <= RECENT_FOR or path.stem.lower() in live:
            candidates.append((path.stem.lower() in live, modified, path))
    recent = sorted(candidates, reverse=True)[:64]
    agents = {}
    for _, path, parent in nlargest(RECENT_AGENTS, recent_agent_transcripts(recent, now)):
        agents.setdefault(parent, []).append(path)
    results = {}
    for _, modified, path in recent:
        identity = path.stem.lower()
        if identity not in results:
            try:
                if session := decode_session(path, modified, now, agents.get(path, ())):
                    results[identity] = replace(session, identity=identity)
            except OSError:
                continue
    for identity, registered in live.items():
        transcript = results.get(identity)
        if transcript is None:
            results[identity] = registered
        else:
            fallback_titles = {Path(registered.directory).name, "Claude Code session"}
            title = transcript.title if registered.title in fallback_titles else registered.title
            results[identity] = replace(
                registered, title=title, directory=registered.directory or transcript.directory,
                state="Waiting" if transcript.question else registered.state,
                question=transcript.question, tokens=transcript.tokens, input_tokens=transcript.input_tokens,
                timestamped_input=transcript.timestamped_input,
                modified=max(registered.modified, transcript.modified),
            )
    return tuple(sorted(results.values(), key=lambda item: (STATE_ORDER[item.state], not item.processes, -item.modified)))


class ClaudeSessions:
    def __init__(self, changed):
        self.home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        self.changed = changed
        self.sessions = ()
        self.slot_ids = ()
        self.running = False
        self.closed = False
        self.waiters = []

    def refresh(self, done=None):
        if done is not None and not self.closed:
            self.waiters.append(done)
        if not self.running and not self.closed:
            self.running = True

            def work():
                sessions = scan_sessions(self.home)
                GLib.idle_add(self.accept, sessions)

            Thread(target=work, daemon=True).start()

    def accept(self, sessions):
        self.running = False
        if self.closed:
            return
        waiters, self.waiters = self.waiters, []
        if self.sessions != sessions:
            self.sessions = sessions
            self.changed()
        for callback in waiters:
            if not self.closed:
                callback(sessions)

    def select(self, value="", *, waiting=False, slot=None, running_only=False):
        if not value and type(slot) is int and slot > 0 and running_only:
            slots = self.running_slots()
            session = slots[slot - 1] if slot <= len(slots) else None
            return session if session is not None and (not waiting or session.state == "Waiting") else None
        matches = [session for session in self.sessions if (not value or value.lower() == session.identity)
                   and (not waiting or session.state == "Waiting") and (not running_only or session.processes)]
        if not value and type(slot) is int and slot > 0:
            return matches[slot - 1] if slot <= len(matches) else None
        return max(matches, key=lambda session: (waiting and bool(session.processes), session.modified), default=None)

    def running_slots(self):
        live = {session.identity: session for session in self.sessions if session.processes}
        slots = [live.pop(identity, None) for identity in self.slot_ids]
        newcomers = iter(live.values())
        slots = [session if session is not None else next(newcomers, None) for session in slots]
        slots.extend(newcomers)
        while slots and slots[-1] is None:
            slots.pop()
        self.slot_ids = tuple(session.identity if session is not None else None for session in slots)
        return tuple(slots)

    def close(self):
        self.closed = True
        self.waiters.clear()


def focus_claude_x11(display, session, pids=()):
    with closing(X11Session(display.get_name())) as connection:
        windows = connection.values(connection.root, "_NET_CLIENT_LIST", length=4096)
        expected = session.title.casefold()
        exact, titles, owned = [], [], []
        for window in windows:
            raw = connection.property(window, "_NET_WM_NAME", 8) or connection.property(window, "WM_NAME", 8)
            caption = raw.rstrip(b"\0").decode(errors="replace").casefold()
            pid = connection.values(window, "_NET_WM_PID", length=1)
            owns_window = pid and pid[0] in pids
            if owns_window:
                owned.append(window)
            if session.identity.casefold() in caption:
                exact.append(window)
            elif len(expected) >= 4 and expected in caption and (owns_window or "claude" in caption):
                titles.append(window)
        matches = exact or titles
        preferred = [window for window in matches if window in owned]
        if owned:
            matches = preferred or exact or owned
        if len(matches) != 1:
            return False
        connection.send(matches[0], "_NET_ACTIVE_WINDOW", 2, 0, connection.active_window(), 0, 0)
        connection.flush()
        return True


def resume_command(identity):
    if not SESSION_ID.fullmatch(identity):
        raise ValueError("Invalid Claude Code session ID")
    cli = shutil.which("claude") or Path.home() / ".local/bin/claude"
    if not os.access(cli, os.X_OK):
        raise ValueError("Install Claude Code to open a session")
    for terminal, arguments in (("xdg-terminal-exec", ()), ("konsole", ("-e",)), ("gnome-terminal", ("--",)),
                                ("ghostty", ("-e",)), ("kitty", ()), ("alacritty", ("-e",)), ("xterm", ("-e",))):
        if program := shutil.which(terminal):
            return [program, *arguments, str(cli), "--resume", identity]
    raise ValueError("Install a supported terminal to open a Claude Code session")
