"""Discover PipeWire devices and serialize WirePlumber mixer commands."""

import json
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from gi.repository import Gio, GLib

from .actions import command

MEDIA_CLASSES = {"output": {"Audio/Sink"}, "input": {"Audio/Source", "Audio/Source/Virtual"}}
DEFAULT = {"output": "@DEFAULT_AUDIO_SINK@", "input": "@DEFAULT_AUDIO_SOURCE@"}
OPERATIONS = {
    "adjust": "Adjust by a step",
    "set": "Set volume",
    "toggle": "Toggle mute",
    "mute": "Mute",
    "unmute": "Unmute",
}


@dataclass(frozen=True)
class AudioNode:
    id: int
    label: str


def _process(args, done):
    child = Gio.Subprocess.new(args, Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE)

    def timed_out():
        nonlocal timeout
        timeout = None
        child.force_exit()
        return GLib.SOURCE_REMOVE

    def completed(process, result):
        if timeout is not None:
            GLib.source_remove(timeout)
        try:
            _, output, _ = process.communicate_utf8_finish(result)
        except GLib.Error as error:
            done("", str(error))
            return
        if timeout is None:
            done("", f"{args[0]} timed out")
        elif not process.get_successful():
            done("", f"{args[0]} could not access the audio device")
        else:
            done(output, None)

    timeout = GLib.timeout_add_seconds(5, timed_out)
    child.communicate_utf8_async(None, None, completed)
    return child


def list_devices(kind, done):
    def received(output, error):
        if error:
            done({}, "Could not read PipeWire audio devices")
            return
        try:
            graph = json.loads(output)
            if not isinstance(graph, list):
                raise TypeError("Invalid PipeWire graph")
            nodes, duplicates = {}, set()
            for entry in graph:
                if entry.get("type") != "PipeWire:Interface:Node":
                    continue
                props = (entry.get("info") or {}).get("props") or {}
                name = props.get("node.name")
                if (props.get("media.class") not in MEDIA_CLASSES[kind] or not isinstance(name, str)
                        or not name or type(entry.get("id")) is not int):
                    continue
                if name in nodes:
                    duplicates.add(name)
                label = props.get("node.description") or props.get("node.nick")
                nodes[name] = AudioNode(entry["id"], label if isinstance(label, str) else name)
        except (ValueError, AttributeError, TypeError):
            done({}, "Could not read PipeWire audio devices")
            return
        done({name: node for name, node in nodes.items() if name not in duplicates}, None)

    try:
        return _process(["pw-dump"], received)
    except GLib.Error:
        done({}, "Install the PipeWire utilities to list audio devices")
        return None


def audio_adjustment(operation, value, ticks):
    if operation in {"toggle", "mute", "unmute"}:
        return {"toggle": "toggle", "mute": "1", "unmute": "0"}[operation]
    amount = int(value)
    if operation == "set" and 0 <= amount <= 100:
        return f"{amount}%"
    if operation == "adjust" and 0 < abs(amount) <= 100 and ticks != 0:
        delta = amount * ticks
        return f"{min(abs(delta), 100)}%{'+' if delta > 0 else '-'}"
    raise ValueError("Set a volume from 0 to 100 or a nonzero step from -100 to 100")


@dataclass
class AudioRequest:
    kind: str
    target: str
    args: Callable[[str], list[str]]
    callback: Callable[[str | None], None] | None = None
    canceled: bool = False

    def cancel(self):
        self.callback = None
        self.canceled = True


class AudioDevices:
    def __init__(self):
        self.queue = deque()
        self.active = None
        self.source = None
        self.process = None

    def control(self, binding, ticks):
        if binding.kind in {"mute", "volume"}:
            args = command(binding, ticks)
            return self.submit("output", "", lambda _: args)
        settings = binding.settings
        kind = settings.get("audio_kind")
        target = settings.get("audio_target")
        operation = settings.get("audio_operation")
        if settings.get("audio_reassign") is True:
            raise ValueError("Choose a Linux audio device for this imported binding")
        if not isinstance(target, str) or not isinstance(kind, str) or kind not in DEFAULT:
            raise ValueError("Choose an audio device for this binding")
        if not isinstance(operation, str) or operation not in OPERATIONS:
            raise ValueError("Choose an audio device operation")
        amount = audio_adjustment(operation, binding.value, ticks)
        if operation in {"toggle", "mute", "unmute"}:
            return self.submit(kind, target, lambda identity: ["wpctl", "set-mute", identity, amount])
        return self.submit(kind, target, lambda identity: ["wpctl", "set-volume", "--limit", "1.0", identity, amount])

    def submit(self, kind, target, args):
        if len(self.queue) >= 32:
            raise ValueError("Too many pending audio controls")
        request = AudioRequest(kind, target, args)
        self.queue.append(request)
        self.schedule()
        return request

    def schedule(self):
        if self.active is None and self.source is None and self.queue:
            self.source = GLib.idle_add(self.advance)

    def advance(self):
        self.source = None
        while self.queue:
            request = self.queue.popleft()
            if not request.canceled:
                self.active = request
                if request.target:
                    self.process = list_devices(request.kind, self.resolved)
                else:
                    self.run(DEFAULT[request.kind])
                break
        return GLib.SOURCE_REMOVE

    def resolved(self, nodes, error):
        request = self.active
        if request.canceled:
            self.finished("", None)
        elif not error and request.target in nodes:
            self.run(str(nodes[request.target].id))
        else:
            self.finished("", error or f"Audio device {request.target} is unavailable")

    def run(self, identity):
        try:
            self.process = _process(self.active.args(identity), self.finished)
        except GLib.Error:
            self.finished("", "Install WirePlumber to control audio devices")

    def finished(self, _output, error):
        request, self.active = self.active, None
        self.process = None
        if request.callback is not None:
            request.callback(error)
        self.schedule()

    def clear(self):
        self.queue.clear()
        if self.source is not None:
            GLib.source_remove(self.source)
            self.source = None
        if self.active is not None:
            self.active.cancel()
            if self.process is not None:
                self.process.force_exit()
