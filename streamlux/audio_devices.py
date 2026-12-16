"""Discover PipeWire audio targets and serialize WirePlumber mixer commands."""

import json
from collections import deque
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field, replace
from math import cbrt, isfinite

from gi.repository import Gio, GLib

from .actions import command, signed_step
from .volume_controller import ELGATO_MANUAL_VOLUME, original_manual_volume

MEDIA_CLASSES = {"output": {"Audio/Sink"}, "input": {"Audio/Source", "Audio/Source/Virtual"}}
DEFAULT = {"output": "@DEFAULT_AUDIO_SINK@", "input": "@DEFAULT_AUDIO_SOURCE@"}
AUDIO_KINDS = {"audio_device", "audio_app"}
SYSTEM_VOLUME_ACTIONS = {"mute", "volume"}
OUTPUT_CYCLE = "audio_output_cycle"
MIXER_ACTIONS = AUDIO_KINDS | SYSTEM_VOLUME_ACTIONS | {OUTPUT_CYCLE}
PIPEWIRE_NODE = "PipeWire:Interface:Node"
PIPEWIRE_CLIENT = "PipeWire:Interface:Client"
PIPEWIRE_METADATA = "PipeWire:Interface:Metadata"
PLAYBACK_CLASS = "Stream/Output/Audio"
MAX_VOLUME_RUNS = 64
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


@dataclass(frozen=True)
class PlaybackStream:
    id: int
    muted: bool | None
    percent: int | None = None
    serial: str = ""


@dataclass
class AudioApplication:
    label: str
    detail: str
    streams: list[PlaybackStream]
    playing: bool = False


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
            done("", f"{args[0]} could not access the audio target")
        else:
            done(output, None)

    timeout = GLib.timeout_add_seconds(5, timed_out)
    child.communicate_utf8_async(None, None, completed)
    return child


def pipewire_graph(output):
    decoder = json.JSONDecoder()
    remaining = output.lstrip()
    if not remaining:
        raise ValueError("PipeWire returned an empty graph")
    graph = {}
    while remaining:
        batch, end = decoder.raw_decode(remaining)
        if not isinstance(batch, list):
            raise TypeError("Invalid PipeWire graph")
        for entry in batch:
            identity = entry.get("id")
            if type(identity) is not int:
                continue
            if "info" in entry and entry["info"] is None:
                graph.pop(identity, None)
            else:
                graph[identity] = entry
        remaining = remaining[end:].lstrip()
    return list(graph.values())


def _read_graph(parse, done, description):
    def received(output, error):
        if error:
            done({}, f"Could not read PipeWire {description}")
            return
        try:
            choices = parse(pipewire_graph(output))
        except (ValueError, AttributeError, TypeError):
            done({}, f"Could not read PipeWire {description}")
            return
        done(choices, None)

    try:
        return _process(["pw-dump"], received)
    except GLib.Error:
        done({}, f"Install the PipeWire utilities to list {description}")
        return None


def node_entries(graph):
    for entry in graph:
        if entry.get("type") == PIPEWIRE_NODE and type(entry.get("id")) is int:
            info = entry.get("info") or {}
            yield entry["id"], info, info.get("props") or {}


def audio_nodes(kind, graph):
    nodes, duplicates = {}, set()
    for node, _, props in node_entries(graph):
        name = props.get("node.name")
        if props.get("media.class") not in MEDIA_CLASSES[kind] or not isinstance(name, str) or not name:
            continue
        if name in nodes:
            duplicates.add(name)
        label = props.get("node.description") or props.get("node.nick")
        nodes[name] = AudioNode(node, label if isinstance(label, str) else name)
    return {name: node for name, node in nodes.items() if name not in duplicates}


def list_devices(kind, done):
    return _read_graph(lambda graph: audio_nodes(kind, graph), done, "audio devices")


def default_audio_output(graph):
    for entry in graph:
        if (entry.get("type") != PIPEWIRE_METADATA
                or (entry.get("props") or {}).get("metadata.name") != "default"):
            continue
        for setting in entry.get("metadata") or ():
            if setting.get("subject") == 0 and setting.get("key") == "default.audio.sink":
                value = setting.get("value")
                if isinstance(value, str):
                    try:
                        value = json.loads(value)
                    except ValueError:
                        return ""
                if isinstance(value, dict) and isinstance(value.get("name"), str):
                    return value["name"]
    return ""


def read_device_volume(identity, done):
    def received(output, error):
        percent, muted = None, False
        try:
            label, value, *marker = output.split()
            scaled = float(value) * 100
            if not error and label == "Volume:" and marker in ([], ["[MUTED]"]) and isfinite(scaled) and scaled >= 0:
                percent, muted = round(scaled), bool(marker)
        except ValueError:
            pass
        done(percent, muted)

    try:
        _process(["wpctl", "get-volume", identity], received)
    except GLib.Error:
        done(None, False)


def playback_applications(graph):
    clients = {entry["id"]: (entry.get("info") or {}).get("props") or {} for entry in graph
               if entry.get("type") == PIPEWIRE_CLIENT and type(entry.get("id")) is int}
    applications = {}
    for node, info, props in node_entries(graph):
        if props.get("media.class") != PLAYBACK_CLASS:
            continue
        client = clients.get(props.get("client.id"), {})
        app_id = _text_property("application.id", props, client)
        name = _text_property("application.name", props, client)
        binary = _text_property("application.process.binary", props, client)
        if app_id:
            identity = f"id:{app_id}"
        elif binary:
            identity = "process:" + json.dumps([binary, name], ensure_ascii=False)
        else:
            continue
        params = (info.get("params") or {}).get("Props") or []
        mixer = next((p for p in params if isinstance(p, dict) and type(p.get("mute")) is bool), {})
        channels = mixer.get("channelVolumes")
        volume = channels[0] if isinstance(channels, list) and channels else mixer.get("volume")
        # Match the first-channel volume reported by the WirePlumber mixer.
        percent = round(100 * cbrt(max(0, volume))) if type(volume) in {int, float} and isfinite(volume) else None
        application = applications.setdefault(identity, AudioApplication(name or app_id or binary, app_id or binary, []))
        serial = props.get("object.serial")
        application.streams.append(PlaybackStream(node, mixer.get("mute"), percent,
                                                  str(serial) if type(serial) in (str, int) else ""))
        application.playing |= info.get("state") == "running"
    return applications


def _text_property(key, *sources):
    for source in sources:
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def list_applications(done):
    return _read_graph(playback_applications, done, "playback applications")


def playback_mutes(applications):
    return {(identity, stream.id, stream.serial): stream.muted
            for identity, app in applications.items() for stream in app.streams}


def audio_adjustment(operation, value, ticks):
    if operation in {"toggle", "mute", "unmute"}:
        return {"toggle": "toggle", "mute": "1", "unmute": "0"}[operation]
    amount = int(value)
    if operation == "set" and 0 <= amount <= 100:
        return f"{amount}%"
    if operation == "adjust" and 0 < abs(amount) <= 100 and ticks != 0:
        return relative_volume_argument(max(-100, min(100, amount * ticks)))
    raise ValueError("Set a volume from 0 to 100 or a nonzero step from -100 to 100")


def relative_volume_argument(delta):
    return f"{abs(delta)}%{'+' if delta > 0 else '-'}"


def volume_dial_bindings(binding, *, original_turns=None):
    """Translate a shared dial assignment into two turns and a mute press."""
    if binding.kind == "volume":
        mute = replace(deepcopy(binding), kind="mute", value="")
    elif binding.kind in AUDIO_KINDS and binding.settings.get("audio_operation") == "adjust":
        mute = replace(deepcopy(binding), value="")
        mute.settings["audio_operation"] = "toggle"
    else:
        return {}
    controls = {"press": mute, "cw": deepcopy(binding), "ccw": deepcopy(binding)}
    if original_turns:
        for mode in ("cw", "ccw"):
            if source := original_manual_volume(original_turns[mode].settings):
                controls[mode].settings[ELGATO_MANUAL_VOLUME] = deepcopy(source)
    return controls


def shared_volume_turn(bindings):
    clockwise = bindings.get("cw")
    if clockwise is not None and volume_dial_bindings(clockwise) == bindings:
        return clockwise
    return None


def volume_turns_match(bindings):
    clockwise = bindings.get("cw")
    counterclockwise = bindings.get("ccw")
    if clockwise is None or counterclockwise is None:
        return False
    if clockwise.kind != "volume" and (clockwise.kind not in AUDIO_KINDS
                                       or clockwise.settings.get("audio_operation") != "adjust"):
        return False
    if clockwise == counterclockwise:
        return True

    def without_source_step(binding):
        source = original_manual_volume(binding.settings)
        if source is None:
            return binding
        # A Windows Action Trigger stores the signed step in each source action.
        original = {key: value for key, value in source.items() if key != "volumeStep"}
        return replace(binding, settings={**binding.settings, ELGATO_MANUAL_VOLUME: original})

    return without_source_step(clockwise) == without_source_step(counterclockwise)


def missing_volume_turn(bindings):
    """Find an unused turn that can use the other turn's saved volume step."""
    press = bindings.get("press")
    if press and (press.kind == "clock" or (press.kind == "plugin" and not press.dial_keypad)):
        return None
    turns = [(mode, binding) for mode in ("cw", "ccw")
             if (binding := bindings.get(mode)) and binding.kind != "empty"]
    if len(turns) != 1:
        return None
    mode, binding = turns[0]
    try:
        if binding.kind == "volume":
            signed_step(binding.value)
        elif (binding.kind in AUDIO_KINDS and binding.settings.get("audio_operation") == "adjust"
              and binding.settings.get("audio_reassign") is not True):
            audio_adjustment("adjust", binding.value, 1)
        else:
            return None
    except ValueError:
        return None
    return ("ccw" if mode == "cw" else "cw"), binding


@dataclass
class AudioRequest:
    kind: str
    target: str
    args: Callable[[str], list[str]]
    label: str = ""
    group_toggle: bool = False
    callback: Callable[[str | None], None] | None = None
    canceled: bool = False
    turn_group: tuple | None = None
    turns: list[tuple[int, int]] = field(default_factory=list)
    solo_restore: bool = False
    solo_owner: object | None = None
    cycle_steps: int = 1

    def cancel(self):
        self.callback = None
        self.canceled = True

    def append_turn(self, amount):
        first, rest = self.turns[-1]
        if (first > 0) == (amount > 0):
            self.turns[-1] = first, max(-100, min(100, rest + amount))
        elif len(self.turns) < MAX_VOLUME_RUNS:
            self.turns.append((amount, 0))
        else:
            return False
        return True

    def commands_for(self, identity):
        command = self.args(identity)
        if not self.turns:
            return [command]
        commands = []
        for first, rest in self.turns:
            if first > 0:
                commands.append(command[:-1] + [relative_volume_argument(min(first + rest, 100))])
            else:
                # The first decrease can clamp externally amplified volume before the next decrease.
                commands.append(command[:-1] + [relative_volume_argument(first)])
                if rest:
                    commands.append(command[:-1] + [relative_volume_argument(rest)])
        return commands


class AudioDevices:
    def __init__(self):
        self.queue = deque()
        self.active = None
        self.source = None
        self.process = None
        self.commands = deque()
        self.command_count = 0
        self.errors = []
        self.solo_target = ""
        self.solo_owner = None
        self.solo_original = {}

    def solo(self, target="", *, owner=None):
        if not isinstance(target, str):
            raise ValueError("Choose a playback application to solo")
        request = self.submit("solo", target, lambda _: [])
        request.solo_owner = owner
        return request

    def end_solo(self, *, owner=None):
        owns_solo = owner is None or owner is self.solo_owner
        self.queue = deque(request for request in self.queue if not (
            request.kind == "solo" and request.target and (owner is None or owner is request.solo_owner)
            or request.kind == "solo_refresh" and owns_solo))
        active = self.active
        if active is not None and active.kind == "solo" and active.target and (
                owner is None or owner is active.solo_owner) and (
                not self.solo_target or active.solo_owner is not self.solo_owner) and not active.solo_restore:
            active.cancel()
        if not self.solo_target or not owns_solo:
            return None
        if active is not None and active.solo_restore:
            return active
        for request in self.queue:
            if request.kind == "solo" and not request.target:
                if owner is None:
                    request.solo_owner = None
                return request
        request = AudioRequest("solo", "", lambda _: [], solo_owner=owner)
        self.queue.appendleft(request)
        self.schedule()
        return request

    def refresh_solo(self, streams):
        if not self.solo_target or self.active is not None and self.active.solo_restore:
            return None
        if any(request.kind in {"solo", "solo_refresh"} and not request.canceled for request in self.queue):
            return None
        target_present = any(key[0] == self.solo_target for key in streams)
        new_stream = any(key not in self.solo_original and muted is not None for key, muted in streams.items())
        if (target_present and not new_stream) or len(self.queue) >= 32:
            return None
        return self.submit("solo_refresh", "", lambda _: [])

    def control(self, binding, ticks, *, turn_group=None):
        if binding.kind == OUTPUT_CYCLE:
            return self.submit(OUTPUT_CYCLE, "", lambda identity: ["wpctl", "set-default", identity],
                               cycle_steps=ticks)
        if binding.kind in SYSTEM_VOLUME_ACTIONS:
            args = command(binding, ticks)
            adjustment = signed_step(binding.value) * ticks if turn_group is not None and binding.kind == "volume" else 0
            return self.submit("output", "", lambda _: args, turn_group=turn_group, adjustment=adjustment)
        settings = binding.settings
        application = binding.kind == "audio_app"
        kind = "application" if application else settings.get("audio_kind")
        target = settings.get("audio_target")
        operation = settings.get("audio_operation")
        if settings.get("audio_reassign") is True:
            raise ValueError("Choose a Linux audio device for this imported binding")
        if application and (not isinstance(target, str) or not target):
            raise ValueError("Choose a playback application for this binding")
        if not application and (not isinstance(target, str) or not isinstance(kind, str) or kind not in DEFAULT):
            raise ValueError("Choose an audio device for this binding")
        if not isinstance(operation, str) or operation not in OPERATIONS:
            raise ValueError("Choose an audio operation")
        amount = audio_adjustment(operation, binding.value, ticks)
        if operation in {"toggle", "mute", "unmute"}:
            def args(identity):
                return ["wpctl", "set-mute", identity, amount]
        else:
            def args(identity):
                return ["wpctl", "set-volume", "--limit", "1.0", identity, amount]
        label = settings.get("audio_label")
        adjustment = 0
        if turn_group is not None and operation == "adjust":
            adjustment = max(-100, min(100, int(binding.value) * ticks))
        return self.submit(kind, target, args, label=label if isinstance(label, str) else "",
                           group_toggle=application and operation == "toggle", turn_group=turn_group,
                           adjustment=adjustment)

    def submit(self, kind, target, args, *, label="", group_toggle=False, turn_group=None, adjustment=0, cycle_steps=1):
        group = (turn_group, kind, target) if turn_group is not None and adjustment else None
        if group is not None and self.queue:
            previous = self.queue[-1]
            if not previous.canceled and previous.turn_group == group and previous.append_turn(adjustment):
                return previous
        if len(self.queue) >= 32:
            raise ValueError("Too many pending audio controls")
        request = AudioRequest(kind, target, args, label, group_toggle, turn_group=group, cycle_steps=cycle_steps)
        if group is not None:
            request.turns.append((adjustment, 0))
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
                if len(request.turns) > 1 and request.target:
                    # Rediscover named targets between runs because their PipeWire IDs can change.
                    self.queue.appendleft(replace(request, turns=request.turns[1:]))
                    request.turns = request.turns[:1]
                self.active = request
                if request.kind in {"application", "solo", "solo_refresh"}:
                    resolved = self.resolved_app if request.kind == "application" else self.resolved_solo
                    self.process = list_applications(resolved)
                elif request.kind == OUTPUT_CYCLE:
                    self.process = _read_graph(lambda graph: (audio_nodes("output", graph), default_audio_output(graph)),
                                               self.resolved_output, "audio outputs")
                elif request.target:
                    self.process = list_devices(request.kind, self.resolved)
                else:
                    self.run(request.commands_for(DEFAULT[request.kind]))
                break
        return GLib.SOURCE_REMOVE

    def resolved_output(self, selection, error):
        request = self.active
        if request.canceled or error:
            self.finished(error)
            return
        nodes, current = selection
        if len(nodes) < 2:
            self.finished("Connect another audio output to switch")
            return
        names = sorted(nodes, key=lambda name: (nodes[name].label.casefold(), name))
        steps = request.cycle_steps
        start = names.index(current) if current in nodes else (-1 if steps > 0 else 0)
        target = names[(start + steps) % len(names)]
        if target == current:
            self.finished(None)
        else:
            self.run(request.commands_for(str(nodes[target].id)))

    def resolved(self, nodes, error):
        request = self.active
        if request.canceled:
            self.finished(None)
        elif not error and request.target in nodes:
            self.run(request.commands_for(str(nodes[request.target].id)))
        else:
            self.finished(error or f"Audio device {request.target} is unavailable")

    def resolved_app(self, applications, error):
        request = self.active
        if request.canceled or error:
            self.finished(error)
            return
        app = applications.get(request.target)
        if app is None:
            name = request.label or "The selected application"
            self.finished(f"{name} has no active playback")
            return
        if request.group_toggle:
            if any(stream.muted is None for stream in app.streams):
                self.finished(f"Could not read the mute state for {app.label}")
                return
            mute = "0" if all(stream.muted for stream in app.streams) else "1"
            self.run([["wpctl", "set-mute", str(stream.id), mute] for stream in app.streams])
        else:
            self.run([command for stream in app.streams for command in request.commands_for(str(stream.id))])

    def resolved_solo(self, applications, error):
        request = self.active
        if request.canceled or error:
            self.finished(error)
            return
        streams = playback_mutes(applications)
        refreshing = request.kind == "solo_refresh"
        if not refreshing and not request.target and request.solo_owner is not None and (
                request.solo_owner is not self.solo_owner):
            self.finished(None)
            return
        if refreshing:
            target = self.solo_target if self.solo_target in applications else ""
        else:
            target = "" if request.target == self.solo_target else request.target
        request.solo_restore = not target
        if target and target not in applications:
            self.finished("The selected application has no active playback")
            return
        if target:
            if not refreshing and any(muted is None for muted in streams.values()):
                self.finished("Could not read the mute state of every playback stream")
                return
            ready = {key: muted for key, muted in streams.items() if muted is not None}
            desired = {key: key[0] != target for key in ready if not refreshing or key not in self.solo_original}
            self.solo_original = {key: self.solo_original.get(key, ready.get(key)) for key in streams
                                  if key in self.solo_original or key in ready}
            self.solo_target = target
            if not refreshing:
                self.solo_owner = request.solo_owner
        else:
            desired = {key: muted for key, muted in self.solo_original.items() if key in streams}
        self.run([[
            "wpctl", "set-mute", str(key[1]), "1" if muted else "0",
        ] for key, muted in desired.items() if muted != streams[key]])

    def run(self, commands):
        self.commands.extend(commands)
        self.command_count = len(commands)
        self.run_next("", None)

    def run_next(self, _output, error):
        if error:
            self.errors.append(error)
        if self.active.canceled or not self.commands:
            result = self.errors[0] if self.errors else None
            if result and self.command_count > 1:
                applied = self.command_count - len(self.errors)
                turns = self.active.turns
                if turns and (len(turns) > 1 or turns[0][1]):
                    result = f"Applied {applied} of {self.command_count} volume updates. {result}"
                else:
                    result = f"Changed {applied} of {self.command_count} playback streams. {result}"
            self.finished(result)
            return
        try:
            self.process = _process(self.commands.popleft(), self.run_next)
        except GLib.Error:
            self.finished("Install WirePlumber to control audio")

    def finished(self, error):
        request, self.active = self.active, None
        if request.solo_restore and not error and not request.canceled:
            self.solo_target = ""
            self.solo_owner = None
            self.solo_original.clear()
        self.process = None
        self.commands.clear()
        self.errors.clear()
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
