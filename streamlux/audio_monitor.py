"""Track playback mixer changes for the controls currently on display."""

import json
from dataclasses import dataclass

from gi.repository import Gio, GLib

from .audio_devices import (
    PIPEWIRE_CLIENT,
    PIPEWIRE_NODE,
    PLAYBACK_CLASS,
    playback_applications,
)

FRAME_END = b"\n]\n"
MAX_FRAME = 16 * 1024 * 1024
RETRY_SECONDS = 3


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


def audio_target(binding):
    if binding and binding.kind == "audio_app":
        name = binding.settings.get("audio_target")
        if isinstance(name, str):
            return name
    return ""


def audio_reading(binding, readings):
    if binding and binding.kind == "audio_app":
        target = audio_target(binding)
        return readings.get(target, CHECKING) if target else UNASSIGNED
    return None


def audio_title(binding):
    label = binding.title.strip() or binding.settings.get("audio_label")
    text = " ".join(label.split()) if isinstance(label, str) else ""
    return text or "Application audio"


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


class AudioMonitor:
    def __init__(self, changed):
        self.changed = changed
        self.targets = set()
        self.discover = False
        self.applications = {}
        self.status = None
        self.readings = {}
        self.entries = {}
        self.buffer = bytearray()
        self.process = None
        self.retry_source = None
        self.startup_source = None
        self.ready = False

    def watch(self, targets, *, discover=False):
        if targets == self.targets and discover == self.discover:
            return
        self.targets = targets
        self.discover = discover
        if not targets and not discover:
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
            relevant = info is not None and (kind == PIPEWIRE_CLIENT
                        or kind == PIPEWIRE_NODE and props.get("media.class") == PLAYBACK_CLASS)
            if relevant:
                if self.entries.get(identity) != entry:
                    self.entries[identity] = entry
                    changed = True
            elif self.entries.pop(identity, None) is not None:
                changed = True
        return changed

    def startup_timeout(self):
        self.startup_source = None
        self.disconnected()
        return GLib.SOURCE_REMOVE

    def disconnected(self):
        self.stop_process()
        self.publish_status(UNAVAILABLE)
        if self.targets or self.discover:
            self.retry_source = GLib.timeout_add_seconds(RETRY_SECONDS, self.start)

    def stop_process(self):
        child, self.process = self.process, None
        if child is not None:
            child.force_exit()
        if self.startup_source is not None:
            GLib.source_remove(self.startup_source)
            self.startup_source = None
        self.entries.clear()
        self.buffer.clear()
        self.ready = False

    def publish_graph(self):
        applications = playback_applications(self.entries.values())
        targets = self.targets | applications.keys() if self.discover else self.targets
        roster = {target: (app.label, app.detail) for target, app in applications.items()} if self.discover else {}
        self.publish({target: summarize_application(applications.get(target)) for target in targets}, roster, None)

    def publish_status(self, reading):
        self.publish(dict.fromkeys(self.targets, reading), {}, reading)

    def publish(self, readings, applications, status):
        if (readings, applications, status) != (self.readings, self.applications, self.status):
            self.readings, self.applications, self.status = readings, applications, status
            self.changed()
