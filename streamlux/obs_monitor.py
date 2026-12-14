"""Read visible OBS key states independently of action execution."""

import json
from dataclasses import dataclass
from uuid import uuid4

from .action_status import ObsStatus
from .obs import (
    CONFIG_EVENTS,
    GET_STUDIO_MODE,
    OUTPUT_EVENTS,
    REQUEST_TIMEOUT,
    UI_EVENTS,
    Gio,
    GLib,
    ObsClient,
    ObsSource,
    Soup,
    obs_identity,
    obs_session,
)
from .obs_compat import (
    OBS_INPUT_MUTE_STATES,
    OBS_KEY_OUTPUTS,
    OBS_KEY_STATES,
    OBS_STUDIO_MODES,
    OBS_TARGET_COLLECTION,
    obs_state_appearances,
)

FEEDBACK_EVENTS = CONFIG_EVENTS | OUTPUT_EVENTS | UI_EVENTS | (1 << 2) | (1 << 3) | (1 << 7)
SCENES = ("GetSceneList", "")
COLLECTION = ("GetSceneCollectionList", "")
STUDIO_MODE = "studio_mode"
SCENE_EVENTS = {"CurrentProgramSceneChanged", "SceneListChanged", "SceneNameChanged", "SceneCreated", "SceneRemoved"}
PREVIEW_SCENE_EVENTS = SCENE_EVENTS | {"CurrentPreviewSceneChanged", "StudioModeStateChanged"}
SCENE_FEEDBACK = {
    "obs_scene": ("currentProgramSceneName", ObsStatus.ON_AIR, ObsStatus.OFF_AIR),
    "obs_preview_scene": ("currentPreviewSceneName", ObsStatus.IN_PREVIEW, ObsStatus.OUTSIDE_PREVIEW),
}
INPUT_EVENTS = {"InputMuteStateChanged", "InputNameChanged", "InputCreated", "InputRemoved"}
ITEM_EVENTS = {"SceneItemEnableStateChanged", "SceneItemCreated", "SceneItemRemoved"}
OUTPUT_FEEDBACK = {
    "record": ("GetRecordStatus", ObsStatus.RECORDING, ObsStatus.RECORDING_STOPPED),
    "stream": ("GetStreamStatus", ObsStatus.STREAMING, ObsStatus.STREAM_STOPPED),
    "replay": ("GetReplayBufferStatus", ObsStatus.REPLAY_ACTIVE, ObsStatus.REPLAY_STOPPED),
}
OUTPUT_FEEDBACK_EVENTS = {
    "RecordStateChanged": "record",
    "StreamStateChanged": "stream",
    "ReplayBufferStateChanged": "replay",
}
OUTPUT_TRANSITIONS = {
    "OBS_WEBSOCKET_OUTPUT_STARTING": ObsStatus.OUTPUT_STARTING,
    "OBS_WEBSOCKET_OUTPUT_STOPPING": ObsStatus.OUTPUT_STOPPING,
    "OBS_WEBSOCKET_OUTPUT_PAUSED": ObsStatus.RECORDING_PAUSED,
    "OBS_WEBSOCKET_OUTPUT_RECONNECTING": ObsStatus.STREAM_RECONNECTING,
}


@dataclass(frozen=True)
class ObsFeedbackTarget:
    kind: str
    name: str = ""
    collection: str = ""
    source: ObsSource | None = None

    @classmethod
    def from_binding(cls, binding):
        if binding is None or binding.kind not in OBS_KEY_STATES:
            return None
        if output := OBS_KEY_OUTPUTS.get(binding.kind):
            return cls(output)
        if binding.kind in OBS_STUDIO_MODES or binding.kind == "obs_studio_take":
            return cls(STUDIO_MODE)
        if not binding.value.strip():
            return None
        if binding.kind == "obs_source":
            try:
                source = ObsSource.from_binding(binding)
            except ValueError:
                return None
            return cls(binding.kind, source.name, source.collection, source)
        collection = binding.settings.get(OBS_TARGET_COLLECTION, "")
        if isinstance(collection, str):
            return cls(binding.kind, binding.value, collection)

    @property
    def output(self):
        return self.kind in OUTPUT_FEEDBACK

    @property
    def collection_bound(self):
        return not self.output and self.kind != STUDIO_MODE

    @property
    def request(self):
        if self.output:
            return OUTPUT_FEEDBACK[self.kind][0], ""
        if self.kind == STUDIO_MODE:
            return GET_STUDIO_MODE, ""
        if self.source:
            return self.source.list_request, self.source.container
        return SCENES if self.kind in SCENE_FEEDBACK else ("GetInputMute", self.name)

    def reading(self, collection, data):
        if self.output:
            return self.output_reading(data)
        if self.kind == STUDIO_MODE:
            enabled = data.get("studioModeEnabled")
            if type(enabled) is bool:
                return ObsStatus.STUDIO_MODE_ON if enabled else ObsStatus.STUDIO_MODE_OFF
            return ObsStatus.UNAVAILABLE
        if not collection or self.collection and self.collection != collection:
            return ObsStatus.UNAVAILABLE
        if self.source:
            items = data.get("sceneItems", [])
            for item in items if isinstance(items, list) else ():
                if (isinstance(item, dict) and item.get("sceneItemId") == self.source.item_id
                        and item.get("sourceName") == self.name and type(item.get("sceneItemEnabled")) is bool):
                    return ObsStatus.SHOWN if item["sceneItemEnabled"] else ObsStatus.HIDDEN
        elif self.kind in SCENE_FEEDBACK:
            field, active, inactive = SCENE_FEEDBACK[self.kind]
            scenes = data.get("scenes", [])
            visible = data.get(field)
            if isinstance(visible, str) and isinstance(scenes, list) and any(
                    isinstance(scene, dict) and scene.get("sceneName") == self.name for scene in scenes):
                return active if self.name == visible else inactive
        elif type(data.get("inputMuted")) is bool:
            return ObsStatus.MUTED if data["inputMuted"] else ObsStatus.LIVE
        return ObsStatus.UNAVAILABLE

    def output_reading(self, data):
        active = data.get("outputActive")
        if type(active) is not bool:
            return ObsStatus.UNAVAILABLE
        if self.kind == "record" and active and data.get("outputPaused") is True:
            return ObsStatus.RECORDING_PAUSED
        if self.kind == "stream" and data.get("outputReconnecting") is True:
            return ObsStatus.STREAM_RECONNECTING
        _, running, stopped = OUTPUT_FEEDBACK[self.kind]
        return running if active else stopped

    def output_event(self, data):
        state = data.get("outputState")
        if state in OUTPUT_TRANSITIONS:
            return OUTPUT_TRANSITIONS[state]
        _, running, stopped = OUTPUT_FEEDBACK[self.kind]
        if state in {"OBS_WEBSOCKET_OUTPUT_STARTED", "OBS_WEBSOCKET_OUTPUT_RESUMED", "OBS_WEBSOCKET_OUTPUT_RECONNECTED"}:
            return running
        if state == "OBS_WEBSOCKET_OUTPUT_STOPPED":
            return stopped
        return ObsStatus.UNAVAILABLE

    def affected_by(self, event, details):
        if self.kind == STUDIO_MODE:
            return event == "StudioModeStateChanged"
        if self.source:
            return (event in {"InputNameChanged", "SceneNameChanged", "SceneRemoved"}
                    or event in ITEM_EVENTS and self.source.container == details.get("sceneName"))
        if self.kind == "obs_scene":
            return event in SCENE_EVENTS
        if self.kind == "obs_preview_scene":
            return event in PREVIEW_SCENE_EVENTS
        return (self.kind in OBS_INPUT_MUTE_STATES and event in INPUT_EVENTS
                and self.name in (details.get("inputName"), details.get("oldInputName")))


class ObsMonitor:
    def __init__(self, changed):
        self.changed = changed
        self.session = obs_session()
        self.config = None
        self.targets = set()
        self.readings = {}
        self.connection = None
        self.socket = None
        self.identified = False
        self.changing_collection = False
        self.refresh_source = None
        self.timeout = None
        self.retry_source = None
        self.pending = None
        self.dirty = False

    def status(self, binding):
        return self.readings.get(ObsFeedbackTarget.from_binding(binding))

    def alternate_face(self, binding):
        if (binding is None or binding.plugin_alternate is None
                or not obs_state_appearances(binding.kind, binding.settings)):
            return None
        reading = self.status(binding)
        if reading is not None and reading.active is not None:
            index = 0 if reading.active else 1
            if index != binding.plugin_initial_state:
                return binding.plugin_alternate

    def watch(self, config, targets):
        config = config if targets else None
        if config == self.config and targets == self.targets:
            return
        if config != self.config:
            self.disconnect()
            self.publish({})
        self.config = config
        self.targets = set(targets)
        self.publish({target: value for target, value in self.readings.items() if target in targets})
        if config and self.connection is None and self.retry_source is None:
            self.connect()
        else:
            self.queue_refresh()

    def publish(self, readings):
        if self.readings != readings:
            self.readings = readings
            self.changed()

    def unavailable(self, *, collection_only=False):
        self.publish({target: self.readings.get(target, ObsStatus.UNAVAILABLE)
                      if collection_only and not target.collection_bound else ObsStatus.UNAVAILABLE
                      for target in self.targets})

    def connect(self):
        self.retry_source = None
        self.connection = Gio.Cancellable()
        message = Soup.Message.new("GET", f"ws://127.0.0.1:{self.config.port}")
        self.timeout = GLib.timeout_add_seconds(REQUEST_TIMEOUT, self.timed_out)
        self.session.websocket_connect_async(message, None, ["obswebsocket.json"], GLib.PRIORITY_DEFAULT,
                                             self.connection, self.connected, self.connection)
        return GLib.SOURCE_REMOVE

    def connected(self, session, result, connection):
        try:
            socket = session.websocket_connect_finish(result)
        except GLib.Error:
            if self.connection is connection:
                self.retry()
            return
        if self.connection is not connection:
            socket.close(Soup.WebsocketCloseCode.GOING_AWAY, None)
            return
        self.socket = socket
        socket.set_max_incoming_payload_size(4 * 1024 * 1024)
        socket.set_keepalive_interval(15)
        socket.connect("message", self.receive)
        socket.connect("closed", self.closed)

    def receive(self, socket, encoding, message):
        if socket is not self.socket or encoding != Soup.WebsocketDataType.TEXT:
            return
        try:
            frame = json.loads(bytes(message.get_data()))
            opcode, data = frame["op"], frame["d"]
            if not isinstance(data, dict):
                raise TypeError("Invalid OBS message data")
            if opcode == 0:
                ObsClient.send(socket, 1, obs_identity(data, self.config.password, FEEDBACK_EVENTS))
            elif opcode == 2:
                self.identified = True
                self.remove_source("timeout")
                self.queue_refresh()
            elif opcode == 5:
                self.event(data)
            elif opcode == 9:
                self.snapshot_received(data)
        except (ValueError, KeyError, TypeError, AttributeError):
            self.retry()

    def event(self, data):
        event = data.get("eventType")
        details = data.get("eventData", {})
        if output := OUTPUT_FEEDBACK_EVENTS.get(event):
            target = ObsFeedbackTarget(output)
            if target in self.targets:
                reading = target.output_event(details)
                self.publish({**self.readings, target: reading})
                if reading is ObsStatus.UNAVAILABLE:
                    self.queue_refresh()
        elif event == "CurrentSceneCollectionChanging":
            self.changing_collection = True
            self.remove_source("timeout")
            self.pending = None
            self.unavailable(collection_only=True)
        elif event == "CurrentSceneCollectionChanged":
            self.changing_collection = False
            self.unavailable(collection_only=True)
            self.queue_refresh()
        elif any(target.affected_by(event, details) for target in self.targets):
            self.queue_refresh()

    def queue_refresh(self):
        self.dirty = True
        if self.identified and not self.changing_collection and self.pending is None and self.refresh_source is None:
            self.refresh_source = GLib.timeout_add(30, self.request_snapshot)

    def request_snapshot(self):
        self.refresh_source = None
        if self.changing_collection:
            return GLib.SOURCE_REMOVE
        requests = sorted({target.request for target in self.targets
                           if not target.output or not self.known_output(target)})
        if any(target.collection_bound for target in self.targets):
            requests.insert(0, COLLECTION)
        self.dirty = False
        if not requests:
            return GLib.SOURCE_REMOVE
        frames = [{"requestType": kind, "requestData": {"inputName" if kind == "GetInputMute" else "sceneName": name}
                   if name else {}} for kind, name in requests]
        identifier = uuid4().hex
        self.pending = identifier, requests
        self.timeout = GLib.timeout_add_seconds(REQUEST_TIMEOUT, self.timed_out)
        ObsClient.send(self.socket, 8, {"requestId": identifier, "requests": frames})
        return GLib.SOURCE_REMOVE

    def snapshot_received(self, data):
        if self.pending is None or self.pending[0] != data.get("requestId"):
            return
        _, requests = self.pending
        self.pending = None
        self.remove_source("timeout")
        if self.dirty:
            self.queue_refresh()
            return
        results = data["results"]
        responses = {}
        for request, result in zip(requests, results, strict=True):
            if result.get("requestType") != request[0]:
                raise ValueError("Invalid OBS batch response")
            if result.get("requestStatus", {}).get("result") is True:
                responses[request] = result.get("responseData", {})
        collection = responses.get(COLLECTION, {}).get("currentSceneCollectionName")
        self.publish({target: self.known_output(target) or target.reading(collection, responses.get(target.request, {}))
                      for target in self.targets})

    def known_output(self, target):
        if target.output:
            reading = self.readings.get(target)
            if reading is not ObsStatus.UNAVAILABLE:
                return reading

    def closed(self, socket):
        if socket is self.socket:
            self.retry()

    def timed_out(self):
        self.timeout = None
        self.retry()
        return GLib.SOURCE_REMOVE

    def remove_source(self, attribute):
        if (source := getattr(self, attribute)) is not None:
            GLib.source_remove(source)
            setattr(self, attribute, None)

    def disconnect(self):
        for attribute in ("refresh_source", "timeout", "retry_source"):
            self.remove_source(attribute)
        socket, self.socket = self.socket, None
        if socket and socket.get_state() == Soup.WebsocketState.OPEN:
            socket.close(Soup.WebsocketCloseCode.GOING_AWAY, None)
        if self.connection is not None:
            self.connection.cancel()
            self.connection = None
        self.pending = None
        self.identified = self.changing_collection = False

    def retry(self):
        self.disconnect()
        self.unavailable()
        if self.config:
            self.retry_source = GLib.timeout_add_seconds(8, self.connect)

    def close(self):
        self.disconnect()
        self.config = None
        self.targets.clear()
        self.readings.clear()
