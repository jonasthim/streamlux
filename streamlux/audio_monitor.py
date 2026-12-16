"""Track PipeWire devices and playback for the controls currently on display."""

import json
from dataclasses import dataclass

from gi.repository import Gio, GLib

from .audio_devices import (
    DEFAULT,
    MEDIA_CLASSES,
    OUTPUT_CYCLE,
    PIPEWIRE_CLIENT,
    PIPEWIRE_METADATA,
    PIPEWIRE_NODE,
    PLAYBACK_CLASS,
    SYSTEM_VOLUME_ACTIONS,
    audio_nodes,
    default_audio_output,
    playback_applications,
    playback_mutes,
    read_device_volume,
)

FRAME_END = b"\n]\n"
MAX_FRAME = 16 * 1024 * 1024
RETRY_SECONDS = 3
DEVICE_UPDATE_MS = 100
DEFAULT_REFRESH_SECONDS = 1
DEVICE_CLASSES = set().union(*MEDIA_CLASSES.values())


@dataclass(frozen=True)
class AudioReading:
    text: str
    color: str = "neutral"
    detail: str = ""
    level: int | None = None

    @property
    def summary(self):
        return f"{self.text} · {self.detail}" if self.detail else self.text

    @property
    def lines(self):
        return f"{self.text}\n{self.detail}" if self.detail else self.text


CHECKING = AudioReading("Checking…")
NO_PLAYBACK = AudioReading("No playback")
UNAVAILABLE = AudioReading("Audio unavailable")
UNASSIGNED = AudioReading("Choose app")
CHOOSE_DEVICE = AudioReading("Choose device")


def audio_target(binding):
    if binding is None:
        return None
    settings = binding.settings
    name = settings.get("audio_target")
    if binding.kind == "audio_app":
        return name if isinstance(name, str) and name else None
    if binding.kind == "audio_device" and settings.get("audio_reassign") is not True:
        kind = settings.get("audio_kind")
        if isinstance(kind, str) and kind in DEFAULT and isinstance(name, str):
            return kind, name
    if binding.kind in SYSTEM_VOLUME_ACTIONS:
        return "output", ""
    if binding.kind == OUTPUT_CYCLE:
        return OUTPUT_CYCLE
    return None


def audio_reading(binding, readings):
    if target := audio_target(binding):
        return readings.get(target, CHECKING)
    if binding and binding.kind == "audio_app":
        return UNASSIGNED
    if binding and binding.kind == "audio_device":
        return CHOOSE_DEVICE
    return None


def dial_audio_binding(bindings):
    """Return the dial's face when it describes a single audio target."""
    bindings = tuple(bindings)
    face = next((binding for binding in bindings if binding and binding.kind != "empty"), None)
    target = audio_target(face)
    if target is not None and any(audio_target(binding) not in (None, target) for binding in bindings):
        return None
    return face


def audio_title(binding):
    target = audio_target(binding) if binding.kind == "audio_device" else None
    name = target[1] if target else ""
    label = binding.title.strip()
    if not label and (binding.kind != "audio_device" or name):
        label = binding.settings.get("audio_label")
    text = " ".join(label.split()) if isinstance(label, str) else ""
    if text or name:
        return text or name
    if binding.kind == "audio_app":
        return "Application audio"
    if binding.kind in SYSTEM_VOLUME_ACTIONS:
        return "System volume"
    return "Input volume" if binding.settings.get("audio_kind") == "input" else "Output volume"


def audio_key_title(binding):
    if binding.title.strip():
        return audio_title(binding)
    if binding.kind == "volume":
        return "Volume down" if binding.value.lstrip().startswith("-") else "Volume up"
    if binding.kind == "mute":
        return "Toggle mute"
    if binding.kind == OUTPUT_CYCLE:
        return "Cycle audio output"
    if binding.kind == "audio_device":
        kind = binding.settings.get("audio_kind")
        if kind in ("input", "output"):
            target = audio_target(binding)
            device = audio_title(binding) if target and target[1] else kind
            operation = binding.settings.get("audio_operation")
            if operation == "adjust":
                return f"{'Lower' if binding.value.startswith('-') else 'Raise'} {device}"
            if operation == "set":
                return f"Set {device}"
            if operation in ("toggle", "mute", "unmute"):
                return f"{'Unmute' if operation == 'unmute' else 'Mute'} {device}"
    return audio_title(binding)


def summarize_application(application):
    if application is None:
        return NO_PLAYBACK
    mute = {stream.muted for stream in application.streams}
    levels = {stream.percent for stream in application.streams}
    level = max(levels) if levels and None not in levels else None
    caption = ""
    if level is not None:
        low = min(levels)
        caption = f"{low}–{level}%" if low != level else f"{level}%"
    if mute == {True}:
        return AudioReading("Muted", "amber", caption, level)
    if True in mute and False in mute:
        return AudioReading("Some muted", "amber", caption, level)
    if None in mute:
        return AudioReading("Mute unknown", "neutral", caption, level)
    return AudioReading(caption, "mint", level=level) if caption else UNAVAILABLE


def device_event(entry):
    if entry is None:
        return False
    kind, info = entry.get("type"), entry.get("info")
    props = (info or {}).get("props") or {}
    return ((kind == PIPEWIRE_NODE and props.get("media.class") in DEVICE_CLASSES)
            or (kind == "PipeWire:Interface:Device" and props.get("media.class") == "Audio/Device")
            or (kind == PIPEWIRE_METADATA and (entry.get("props") or {}).get("metadata.name") == "default"))


class AudioMonitor:
    def __init__(self, changed):
        self.changed = changed
        self.targets = set()
        self.discover = False
        self.device_kind = None
        self.applications = {}
        self.devices = {}
        self.playing = frozenset()
        self.mutes = {}
        self.status = None
        self.readings = {}
        self.entries = {}
        self.buffer = bytearray()
        self.process = None
        self.retry_source = None
        self.startup_source = None
        self.ready = False
        self.device_targets = set()
        self.device_readings = {}
        self.device_source = None
        self.default_source = None
        self.device_batch = None
        self.device_dirty = False

    def watch(self, targets, *, discover=False, device_kind=None):
        if (targets, discover, device_kind) == (self.targets, self.discover, self.device_kind):
            return
        self.targets = targets
        self.discover = discover
        self.device_kind = device_kind
        devices = {target for target in targets if isinstance(target, tuple)}
        if devices != self.device_targets:
            self.device_targets = devices
            self.device_readings = {target: value for target, value in self.device_readings.items() if target in devices}
            self.queue_device_read()
            self.watch_defaults()
        if not targets and not discover and device_kind is None:
            self.stop_process()
            if self.retry_source is not None:
                GLib.source_remove(self.retry_source)
                self.retry_source = None
            self.publish({}, {}, None)
        elif self.ready:
            self.publish_graph()
        elif self.retry_source is not None:
            self.publish_status(UNAVAILABLE)
        elif self.process is not None:
            self.publish_status(CHECKING)
        else:
            self.start()

    def start(self):
        self.retry_source = None
        try:
            process = Gio.Subprocess.new(["pw-dump", "--monitor"], Gio.SubprocessFlags.STDOUT_PIPE
                                         | Gio.SubprocessFlags.STDERR_SILENCE)
        except GLib.Error:
            self.disconnected()
            return GLib.SOURCE_REMOVE
        self.process = process
        if self.status is None:
            self.publish_status(CHECKING)
        self.startup_source = GLib.timeout_add_seconds(5, self.startup_timeout)
        self.read(process.get_stdout_pipe(), process)
        return GLib.SOURCE_REMOVE

    def read(self, stream, process):
        stream.read_bytes_async(65536, GLib.PRIORITY_DEFAULT, None, self.received, process)

    def received(self, stream, result, process):
        if process is not self.process:
            return
        try:
            data = stream.read_bytes_finish(result).get_data()
            if not data:
                self.disconnected()
                return
            self.buffer.extend(data)
            changed = False
            while (end := self.buffer.find(FRAME_END)) >= 0:
                batch = json.loads(self.buffer[:end + 2])
                del self.buffer[:end + len(FRAME_END)]
                changed |= self.apply_batch(batch)
                if not self.ready:
                    self.ready = True
                    GLib.source_remove(self.startup_source)
                    self.startup_source = None
                    self.queue_device_read()
                    self.watch_defaults()
                    changed = True
            if len(self.buffer) > MAX_FRAME:
                raise ValueError("PipeWire update exceeded the input budget")
            if changed:
                self.publish_graph()
        except (GLib.Error, ValueError, AttributeError, TypeError, OverflowError):
            self.disconnected()
            return
        self.read(stream, process)

    def apply_batch(self, batch):
        if not isinstance(batch, list):
            raise TypeError("Invalid PipeWire update")
        changed = False
        for entry in batch:
            identity, kind, info = entry.get("id"), entry.get("type"), entry.get("info")
            if type(identity) is not int:
                continue
            # Updates carry a complete snapshot for each changed object. Null info removes it.
            props = (info or {}).get("props") or {}
            device = device_event(entry)
            relevant = device or info is not None and (kind == PIPEWIRE_CLIENT
                        or kind == PIPEWIRE_NODE and props.get("media.class") == PLAYBACK_CLASS)
            previous = self.entries.get(identity)
            current = entry if relevant else None
            if current != previous:
                if relevant:
                    self.entries[identity] = current
                else:
                    self.entries.pop(identity, None)
                changed = True
                if device or device_event(previous):
                    self.queue_device_read()
        return changed

    def queue_device_read(self):
        if self.ready and self.device_targets:
            self.device_dirty = True
            if self.device_source is None and self.device_batch is None:
                self.device_source = GLib.timeout_add(DEVICE_UPDATE_MS, self.read_devices)

    def watch_defaults(self):
        # Older pw-dump versions can defer default metadata until another graph event.
        active = self.ready and any(not name for _, name in self.device_targets)
        if active and self.default_source is None:
            self.default_source = GLib.timeout_add_seconds(DEFAULT_REFRESH_SECONDS, self.poll_defaults)
        elif not active and self.default_source is not None:
            GLib.source_remove(self.default_source)
            self.default_source = None

    def poll_defaults(self):
        if self.device_source is None and self.device_batch is None:
            self.read_devices(defaults_only=True)
        return GLib.SOURCE_CONTINUE

    def read_devices(self, *, defaults_only=False):
        self.device_source = None
        self.device_dirty = False
        targets = {target for target in self.device_targets if not target[1]} if defaults_only else self.device_targets
        nodes = {kind: audio_nodes(kind, self.entries.values()) for kind in {kind for kind, name in targets if name}}
        queries = {}
        readings = self.device_readings.copy()
        for target in targets:
            kind, name = target
            if not name:
                queries[target] = DEFAULT[kind]
            elif node := nodes[kind].get(name):
                queries[target] = str(node.id)
            else:
                readings[target] = UNAVAILABLE
        pending = set(queries)
        self.device_batch = pending

        def finish():
            self.device_batch = None
            self.device_readings = {target: reading for target, reading in readings.items() if target in self.device_targets}
            self.publish_graph()
            if self.device_dirty:
                self.queue_device_read()

        def received(target, percent, muted):
            if self.device_batch is not pending:
                return
            if percent is None:
                readings[target] = UNAVAILABLE
            elif muted:
                readings[target] = AudioReading("Muted", "amber", f"{percent}%", percent)
            else:
                readings[target] = AudioReading(f"{percent}%", "mint", level=percent)
            pending.remove(target)
            if not pending:
                finish()

        if not pending:
            finish()
        for target, identity in queries.items():
            read_device_volume(identity, lambda percent, muted, target=target: received(target, percent, muted))
        return GLib.SOURCE_REMOVE

    def startup_timeout(self):
        self.startup_source = None
        self.disconnected()
        return GLib.SOURCE_REMOVE

    def disconnected(self):
        self.stop_process()
        self.publish_status(UNAVAILABLE)
        if self.targets or self.discover or self.device_kind is not None:
            self.retry_source = GLib.timeout_add_seconds(RETRY_SECONDS, self.start)

    def stop_process(self):
        child, self.process = self.process, None
        if child is not None:
            child.force_exit()
        if self.startup_source is not None:
            GLib.source_remove(self.startup_source)
            self.startup_source = None
        if self.device_source is not None:
            GLib.source_remove(self.device_source)
            self.device_source = None
        if self.default_source is not None:
            GLib.source_remove(self.default_source)
            self.default_source = None
        self.device_batch = None
        self.device_readings.clear()
        self.device_dirty = False
        self.entries.clear()
        self.buffer.clear()
        self.ready = False

    def publish_graph(self):
        applications = playback_applications(self.entries.values())
        targets = self.targets | applications.keys() if self.discover else self.targets
        roster = {target: (app.label, app.detail) for target, app in applications.items()} if self.discover else {}
        playing = frozenset(target for target in roster if applications[target].playing)
        readings = {target: summarize_application(applications.get(target)) if isinstance(target, str)
                    else self.device_readings.get(target, CHECKING) for target in targets}
        if OUTPUT_CYCLE in targets:
            graph = self.entries.values()
            node = audio_nodes("output", graph).get(default_audio_output(graph))
            readings[OUTPUT_CYCLE] = AudioReading(node.label, "mint") if node else AudioReading("No audio output")
        devices = audio_nodes(self.device_kind, self.entries.values()) if self.device_kind is not None else None
        mutes = playback_mutes(applications) if self.discover else None
        self.publish(readings, roster, None, playing=playing, devices=devices, mutes=mutes)

    def publish_status(self, reading):
        self.publish(dict.fromkeys(self.targets, reading), {}, reading)

    def publish(self, readings, applications, status, *, playing=frozenset(), devices=None, mutes=None):
        devices = devices or {}
        mutes = mutes or {}
        if (readings, applications, status, playing, devices, mutes) != (
            self.readings, self.applications, self.status, self.playing, self.devices, self.mutes,
        ):
            self.readings, self.applications, self.status = readings, applications, status
            self.playing = playing
            self.devices = devices
            self.mutes = mutes
            self.changed()
