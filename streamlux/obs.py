"""Local OBS Studio control over obs-websocket's JSON protocol."""

import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import gi

gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup

from .model import atomic_file
from .obs_compat import OBS_INPUT_MUTE_STATES, OBS_STUDIO_MODES

OBS_TARGETS = {"obs_scene": "scene", "obs_preview_scene": "scene", **dict.fromkeys(OBS_INPUT_MUTE_STATES, "input")}
OBS_OUTPUT_ACTIONS = {
    "obs_record": "ToggleRecord",
    "obs_record_start": "StartRecord",
    "obs_record_stop": "StopRecord",
    "obs_stream": "ToggleStream",
    "obs_stream_start": "StartStream",
    "obs_stream_stop": "StopStream",
    "obs_replay_start": "StartReplayBuffer",
    "obs_replay_toggle": "ToggleReplayBuffer",
    "obs_replay_stop": "StopReplayBuffer",
    "obs_replay_save": "SaveReplayBuffer",
}
OBS_ACTIONS = (*OBS_TARGETS, "obs_source", "obs_screenshot", *OBS_OUTPUT_ACTIONS, *OBS_STUDIO_MODES, "obs_studio_take")
VISIBILITY_MODES = ("Toggle", "Show", "Hide")
REQUEST_TIMEOUT = 8
REPLAY_SAVE_TIMEOUT = 30
STUDIO_TAKE_TIMEOUT = 30
STUDIO_TAKE_POLL_MS = 80
CONFIG_EVENTS = 1 << 1
COLLECTION_EVENTS = {"CurrentSceneCollectionChanging", "CurrentSceneCollectionChanged"}
OUTPUT_EVENTS = 1 << 6
UI_EVENTS = 1 << 10
GET_STUDIO_MODE = "GetStudioModeEnabled"
SET_STUDIO_MODE = "SetStudioModeEnabled"
GET_TRANSITION_CURSOR = "GetCurrentSceneTransitionCursor"
TRIGGER_STUDIO_TRANSITION = "TriggerStudioModeTransition"
OUTPUT_STATES = {"OBS_WEBSOCKET_OUTPUT_STARTED": True, "OBS_WEBSOCKET_OUTPUT_STOPPED": False}
OUTPUT_NOTIFICATIONS = {
    "ToggleRecord": "RecordStateChanged",
    "StartRecord": "RecordStateChanged",
    "StopRecord": "RecordStateChanged",
    "ToggleStream": "StreamStateChanged",
    "StartStream": "StreamStateChanged",
    "StopStream": "StreamStateChanged",
    "StartReplayBuffer": "ReplayBufferStateChanged",
    "StopReplayBuffer": "ReplayBufferStateChanged",
    "SaveReplayBuffer": "ReplayBufferSaved",
}
OUTPUT_COMMANDS = {
    "StartRecord": ("GetRecordStatus", True),
    "StopRecord": ("GetRecordStatus", False),
    "StartStream": ("GetStreamStatus", True),
    "StopStream": ("GetStreamStatus", False),
    "StartReplayBuffer": ("GetReplayBufferStatus", True),
    "StopReplayBuffer": ("GetReplayBufferStatus", False),
    "ToggleReplayBuffer": ("GetReplayBufferStatus", None),
}
OUTPUT_NAMES = {
    "RecordStateChanged": "recording",
    "StreamStateChanged": "stream",
    "ReplayBufferStateChanged": "replay buffer",
}


@dataclass(frozen=True)
class ObsSettings:
    port: int = 4455
    password: str = field(default="", repr=False)
    screenshot_folder: str = ""

    def __post_init__(self):
        if type(self.port) is not int or not 1 <= self.port <= 65535 or not isinstance(self.password, str):
            raise ValueError("Invalid OBS settings")
        folder = self.screenshot_folder
        if not isinstance(folder, str) or "\0" in folder or (folder and not Path(folder).is_absolute()):
            raise ValueError("Choose an absolute path for the OBS screenshot folder")

    @classmethod
    def load(cls, path):
        try:
            data = Path(path).read_text(encoding="utf-8")
        except FileNotFoundError:
            return cls()
        return cls(**json.loads(data))

    def save(self, path):
        with atomic_file(path, "w") as file:
            json.dump({"port": self.port, "password": self.password,
                       "screenshot_folder": self.screenshot_folder}, file)


def default_screenshot_folder():
    pictures = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
    return (Path(pictures) if pictures else Path.home() / "Pictures") / "Streamlux"


def authenticate(password, salt, challenge):
    def encoded(value):
        return base64.b64encode(hashlib.sha256(value.encode()).digest()).decode()

    return encoded(encoded(password + salt) + challenge)


def obs_session():
    session = Soup.Session()
    session.set_proxy_resolver(Gio.SimpleProxyResolver.new(None, None))
    return session


def obs_identity(hello, password, events):
    if hello.get("rpcVersion", 0) < 1:
        raise ValueError("OBS WebSocket 5 or later is required")
    identity = {"rpcVersion": 1, "eventSubscriptions": events}
    if auth := hello.get("authentication"):
        if not password:
            raise ValueError("OBS requires a WebSocket password")
        identity["authentication"] = authenticate(password, auth["salt"], auth["challenge"])
    return identity


@dataclass(frozen=True)
class ObsSource:
    collection: str
    container: str
    name: str
    item_id: int
    group: bool = False

    @classmethod
    def from_binding(cls, binding):
        settings = binding.settings
        collection, container = settings.get("obs_collection"), settings.get("obs_container")
        item_id, group = settings.get("obs_item_id"), settings.get("obs_group", False)
        if (not all(isinstance(name, str) and name.strip() for name in (collection, container, binding.value))
                or type(item_id) is not int or item_id < 0 or type(group) is not bool):
            raise ValueError("Choose an OBS scene source")
        return cls(collection, container, binding.value, item_id, group)

    @property
    def settings(self):
        return {"obs_collection": self.collection, "obs_container": self.container,
                "obs_item_id": self.item_id, "obs_group": self.group}

    @property
    def list_request(self):
        return "GetGroupSceneItemList" if self.group else "GetSceneItemList"


def scene_items(data):
    items = data.get("sceneItems")
    if not isinstance(items, list):
        raise TypeError("OBS returned an invalid source list")
    return [item for item in items if isinstance(item, dict)
            and isinstance(item.get("sourceName"), str) and item["sourceName"].strip()
            and type(item.get("sceneItemId")) is int and item["sceneItemId"] >= 0
            and type(item.get("sceneItemEnabled")) is bool]


def program_scene(response):
    scene = response.get("currentProgramSceneName")
    if not isinstance(scene, str) or not scene.strip():
        raise ValueError("Invalid OBS program scene")
    return scene


@dataclass
class StudioModeChange:
    desired: bool | None
    target: bool | None = None


@dataclass
class StudioTake:
    preview: str = ""
    triggered: bool = False
    poll: int | None = None


@dataclass
class ObsRequest:
    client: "ObsClient"
    config: ObsSettings
    name: str
    arguments: dict
    callback: Callable[[dict | None, str | None], None] | None = None
    identifier: str = field(default_factory=lambda: uuid4().hex)
    cancellable: Gio.Cancellable = field(default_factory=Gio.Cancellable.new)
    timer: int | None = None
    socket: Soup.WebsocketConnection | None = None
    expected: int = 0
    requested_output: bool | None = None
    observed_output: bool | None = None
    output_command: str | None = None
    replay_acknowledged: bool = False
    replay_path: str | None = None
    source: ObsSource | None = None
    visibility: str = "Toggle"
    screenshot: bool = False
    scene_pair: tuple[str, str] | None = None
    studio_mode: StudioModeChange | None = None
    studio_take: StudioTake | None = None
    collection: str = ""
    next_operation: tuple[str, dict] | None = None

    def cancel(self):
        self.callback = None
        self.client.finish(self)


class ObsClient:
    def __init__(self):
        self.session = obs_session()
        self.active = None

    def set_source_visibility(self, config, source, visibility, callback=None):
        if visibility not in VISIBILITY_MODES:
            raise ValueError("Choose Toggle, Show, or Hide for the OBS source")
        return self.request(config, "GetSceneCollectionList", callback=callback, source=source,
                            visibility=visibility)

    def save_program_screenshot(self, config, callback=None):
        return self.request(config, "GetCurrentProgramScene", callback=callback, screenshot=True)

    def set_studio_mode(self, config, desired, callback=None):
        return self.request(config, GET_STUDIO_MODE, callback=callback, studio_mode=StudioModeChange(desired))

    def take_preview_live(self, config, callback=None):
        return self.request(config, GET_STUDIO_MODE, callback=callback, studio_take=StudioTake())

    def switch_program_scene(self, config, scene, return_scene, callback=None, *, collection=""):
        return self.request(config, "GetCurrentProgramScene", callback=callback, scene_pair=(scene, return_scene),
                            collection=collection)

    def match_classic_target(self, config, target, callback):
        if not target.can_match:
            raise ValueError("The original OBS assignment does not include a complete target")
        if target.kind == "obs_source":
            operation, arguments = "GetSceneItemList", {"sceneName": target.scene}
        elif target.kind == "obs_scene":
            operation, arguments = "GetSceneList", {}
        else:
            operation, arguments = "GetInputList", {}

        def matched(response, error):
            if error:
                callback(None, error)
                return
            try:
                if target.kind == "obs_source":
                    names = [item for item in scene_items(response) if item["sourceName"] == target.name]
                else:
                    section, field_name = ("scenes", "sceneName") if target.kind == "obs_scene" else ("inputs", "inputName")
                    entries = response.get(section)
                    if not isinstance(entries, list):
                        raise ValueError("OBS returned an invalid target list")
                    names = [name for entry in entries if isinstance(entry, dict)
                             and (name := entry.get(field_name)) == target.name]
                if len(names) != 1:
                    place = target.scene if target.kind == "obs_source" else target.collection
                    if names:
                        raise ValueError(f"{target.name} has multiple matches in {place}. Choose the target manually.")
                    raise ValueError(f"{target.name} was not found in {place}. Choose the target manually.")
                match = (ObsSource(target.collection, target.scene, target.source, names[0]["sceneItemId"])
                         if target.kind == "obs_source" else names[0])
            except (TypeError, ValueError) as invalid:
                callback(None, str(invalid))
                return
            callback(match, None)

        return self.request(config, operation, arguments, matched, collection=target.collection)

    def request(self, config, name, arguments=None, callback=None, *,
                source=None, visibility="Toggle", screenshot=False, scene_pair=None,
                studio_mode=None, studio_take=None, collection=""):
        if self.active:
            raise ValueError("An OBS request is already in progress")
        if not isinstance(collection, str) or "\0" in collection:
            raise ValueError("Invalid OBS scene collection name")
        output_command = name if name in OUTPUT_COMMANDS else None
        operation = OUTPUT_COMMANDS[output_command][0] if output_command else name
        arguments = arguments or {}
        next_operation = None
        if collection:
            next_operation = operation, arguments
            operation, arguments = "GetSceneCollectionList", {}
        request = ObsRequest(self, config, operation, arguments, callback,
                             source=source, visibility=visibility, output_command=output_command,
                             screenshot=screenshot, scene_pair=scene_pair, studio_mode=studio_mode,
                             studio_take=studio_take, collection=collection,
                             next_operation=next_operation)
        self.active = request
        message = Soup.Message.new("GET", f"ws://127.0.0.1:{config.port}")
        timeout = REQUEST_TIMEOUT
        if name == "SaveReplayBuffer":
            timeout = REPLAY_SAVE_TIMEOUT
        elif studio_take is not None:
            timeout = STUDIO_TAKE_TIMEOUT
        request.timer = GLib.timeout_add_seconds(timeout, self.timed_out, request)
        self.session.websocket_connect_async(message, None, ["obswebsocket.json"], GLib.PRIORITY_DEFAULT,
                                             request.cancellable, self.connected, request)
        return request

    def connected(self, session, result, request):
        try:
            socket = session.websocket_connect_finish(result)
        except GLib.Error:
            self.finish(request, error="Could not connect to OBS. Enable the WebSocket server and check its port.")
            return
        if self.active is not request:
            socket.close(Soup.WebsocketCloseCode.GOING_AWAY, None)
            return
        request.socket = socket
        socket.set_max_incoming_payload_size(512 * 1024)
        socket.connect("message", self.receive, request)
        socket.connect("closed", self.closed, request)

    @staticmethod
    def send(socket, opcode, data):
        socket.send_text(json.dumps({"op": opcode, "d": data}))

    def send_request(self, request):
        request.identifier = uuid4().hex
        self.send(request.socket, 6, {"requestType": request.name, "requestId": request.identifier,
                                      "requestData": request.arguments})

    def receive(self, socket, data_type, message, request):
        if self.active is not request or data_type != Soup.WebsocketDataType.TEXT:
            return
        try:
            frame = json.loads(bytes(message.get_data()))
            opcode, data = frame["op"], frame["d"]
            if not isinstance(data, dict):
                raise TypeError("Invalid OBS message data")
            output = request.name in OUTPUT_NOTIFICATIONS or request.output_command is not None
            observe_collection = request.source is not None or bool(request.collection)
            if opcode == 5 and request.expected == 7 and (observe_collection or output):
                if observe_collection and data.get("eventType") in COLLECTION_EVENTS:
                    action = "the visibility action" if request.source is not None else "the request"
                    self.finish(request, error=f"OBS changed scene collections during {action}")
                elif output:
                    self.output_changed(request, data)
                return
            if opcode != request.expected:
                raise ValueError("Unexpected OBS WebSocket message")
            if opcode == 0:
                events = (CONFIG_EVENTS if observe_collection else 0) | (OUTPUT_EVENTS if output else 0)
                try:
                    identity = obs_identity(data, request.config.password, events)
                except ValueError as error:
                    self.finish(request, error=str(error))
                    return
                request.expected = 2
                self.send(socket, 1, identity)
            elif opcode == 2:
                request.expected = 7
                self.send_request(request)
            else:
                if data.get("requestId") != request.identifier or data.get("requestType") != request.name:
                    raise ValueError("Unexpected OBS response")
                status = data["requestStatus"]
                if status["result"] is not True:
                    message = status.get("comment") or f"error {status['code']}"
                    if request.name == "SaveReplayBuffer" and status.get("code") == 501:
                        self.finish(request, error="Start the OBS replay buffer before saving a replay")
                    else:
                        self.finish(request, error=f"OBS refused {request.name}. {message}")
                    return
                response = data.get("responseData", {})
                if not isinstance(response, dict):
                    raise ValueError("Invalid OBS response data")
                if request.next_operation is not None:
                    if response.get("currentSceneCollectionName") != request.collection:
                        self.finish(request, error=f"Open the {request.collection} scene collection in OBS")
                        return
                    request.name, request.arguments = request.next_operation
                    request.next_operation = None
                    self.send_request(request)
                elif request.source is not None:
                    self.source_reply(request, response)
                elif request.screenshot:
                    self.screenshot_reply(request, response)
                elif request.scene_pair is not None:
                    self.scene_switch_reply(request, response)
                elif request.studio_mode is not None:
                    self.studio_mode_reply(request, response)
                elif request.studio_take is not None:
                    self.studio_take_reply(request, response)
                elif output:
                    self.output_reply(request, response)
                else:
                    if request.name == "ToggleInputMute" and type(response.get("inputMuted")) is not bool:
                        raise ValueError("Invalid OBS input mute state")
                    self.finish(request, data=response)
        except (KeyError, TypeError, ValueError):
            self.finish(request, error="Received an invalid OBS WebSocket response")

    def studio_take_reply(self, request, response):
        take = request.studio_take
        if request.name == GET_STUDIO_MODE:
            enabled = response.get("studioModeEnabled")
            if type(enabled) is not bool:
                raise ValueError("Invalid OBS Studio Mode state")
            if not enabled:
                self.finish(request, error="Enable OBS Studio Mode before taking Preview live")
                return
            request.name = "GetCurrentPreviewScene"
        elif request.name == "GetCurrentPreviewScene":
            preview = response.get("currentPreviewSceneName")
            if not isinstance(preview, str) or not preview.strip():
                raise ValueError("Invalid OBS Preview scene")
            take.preview = preview
            request.name = GET_TRANSITION_CURSOR
        elif request.name == GET_TRANSITION_CURSOR:
            cursor = response.get("transitionCursor")
            if type(cursor) not in (int, float) or not 0 <= cursor <= 1:
                raise ValueError("Invalid OBS scene transition cursor")
            if not take.triggered:
                if cursor < 1:
                    self.finish(request, error="Wait for the current OBS transition to finish")
                    return
                request.name = TRIGGER_STUDIO_TRANSITION
            elif cursor < 1:
                take.poll = GLib.timeout_add(STUDIO_TAKE_POLL_MS, self.poll_studio_take, request)
                return
            else:
                request.name = "GetCurrentProgramScene"
        elif request.name == TRIGGER_STUDIO_TRANSITION:
            take.triggered = True
            request.name = GET_TRANSITION_CURSOR
        else:
            scene = program_scene(response)
            if scene == take.preview:
                self.finish(request, data=response)
            else:
                self.finish(request, error=f"OBS ended the transition with {scene} on Program")
            return
        self.send_request(request)

    def poll_studio_take(self, request):
        request.studio_take.poll = None
        if self.active is request:
            self.send_request(request)
        return GLib.SOURCE_REMOVE

    def studio_mode_reply(self, request, response):
        change = request.studio_mode
        if request.name == SET_STUDIO_MODE:
            request.name, request.arguments = GET_STUDIO_MODE, {}
            self.send_request(request)
            return
        enabled = response.get("studioModeEnabled")
        if type(enabled) is not bool:
            raise ValueError("Invalid OBS Studio Mode state")
        if change.target is not None:
            if enabled is change.target:
                self.finish(request, data=response)
            else:
                self.finish(request, error="OBS Studio Mode did not switch to the requested state")
            return
        target = not enabled if change.desired is None else change.desired
        if enabled is target:
            self.finish(request, data=response)
            return
        change.target = target
        request.name, request.arguments = SET_STUDIO_MODE, {"studioModeEnabled": target}
        self.send_request(request)

    def scene_switch_reply(self, request, response):
        if request.name == "SetCurrentProgramScene":
            self.finish(request, data=request.arguments)
            return
        scene, return_scene = request.scene_pair
        target = return_scene if program_scene(response) == scene else scene
        request.name = "SetCurrentProgramScene"
        request.arguments = {"sceneName": target}
        self.send_request(request)

    def screenshot_reply(self, request, response):
        if request.name == "SaveSourceScreenshot":
            path = request.arguments["imageFilePath"]
            try:
                exists = Path(path).is_file()
            except OSError:
                exists = False
            if not exists:
                self.finish(request, error=f"Could not verify the OBS screenshot at {path}")
                return
            self.finish(request, data={"savedScreenshotPath": path})
            return
        scene = program_scene(response)
        folder = request.config.screenshot_folder
        directory = Path(folder) if folder else default_screenshot_folder()
        try:
            if not folder:
                directory.mkdir(parents=True, exist_ok=True)
            if not directory.is_dir():
                self.finish(request, error=f"Choose an existing OBS screenshot folder. {directory} is unavailable.")
                return
        except OSError as error:
            self.finish(request, error=f"Could not open the OBS screenshot folder. {error}")
            return
        name = f"OBS {datetime.now():%Y-%m-%d_%H-%M-%S} {uuid4().hex[:12]}.png"
        request.name = "SaveSourceScreenshot"
        request.arguments = {"sourceName": scene, "imageFormat": "png", "imageFilePath": str(directory / name)}
        self.send_request(request)

    def source_reply(self, request, response):
        source = request.source
        if request.name == "GetSceneCollectionList":
            if response.get("currentSceneCollectionName") != source.collection:
                self.finish(request, error=f"Open the {source.collection} scene collection in OBS")
                return
            request.name = source.list_request
            request.arguments = {"sceneName": source.container}
        elif request.name == source.list_request:
            item = next((item for item in scene_items(response)
                         if item["sceneItemId"] == source.item_id and item["sourceName"] == source.name), None)
            if item is None:
                self.finish(request, error=f"{source.name} could not be found in {source.container}. Choose the source again.")
                return
            enabled = not item["sceneItemEnabled"] if request.visibility == "Toggle" else request.visibility == "Show"
            request.name = "SetSceneItemEnabled"
            request.arguments = {"sceneName": source.container, "sceneItemId": source.item_id, "sceneItemEnabled": enabled}
        else:
            self.finish(request, data={"sceneItemEnabled": request.arguments["sceneItemEnabled"]})
            return
        self.send_request(request)

    def output_reply(self, request, response):
        if request.name == "SaveReplayBuffer":
            request.replay_acknowledged = True
            self.confirm_replay(request)
            return
        if request.output_command is not None and request.name != request.output_command:
            state = response["outputActive"]
            if type(state) is not bool:
                raise TypeError("Invalid OBS output state")
            if request.output_command == "ToggleReplayBuffer":
                request.output_command = "StopReplayBuffer" if state else "StartReplayBuffer"
            if state is OUTPUT_COMMANDS[request.output_command][1]:
                self.finish(request, data={"outputActive": state})
            else:
                request.name = request.output_command
                self.send_request(request)
            return
        state = OUTPUT_COMMANDS[request.name][1] if request.name in OUTPUT_COMMANDS else response["outputActive"]
        if type(state) is not bool:
            raise TypeError("Invalid OBS output state")
        request.requested_output = state
        self.confirm_output(request)

    def output_changed(self, request, data):
        notification = OUTPUT_NOTIFICATIONS.get(request.name)
        if notification is None or data.get("eventType") != notification:
            return
        event = data["eventData"]
        if not isinstance(event, dict):
            raise TypeError("Invalid OBS output event")
        if request.name == "SaveReplayBuffer":
            path = event["savedReplayPath"]
            if not isinstance(path, str) or not path.strip():
                raise ValueError("Invalid OBS replay path")
            request.replay_path = path
            self.confirm_replay(request)
            return
        state = event.get("outputState")
        if state in OUTPUT_STATES:
            request.observed_output = OUTPUT_STATES[state]
            self.confirm_output(request)

    def confirm_output(self, request):
        desired = request.requested_output
        if desired is not None and request.observed_output is desired:
            self.finish(request, data={"outputActive": desired})

    def confirm_replay(self, request):
        if request.replay_acknowledged and request.replay_path is not None:
            self.finish(request, data={"savedReplayPath": request.replay_path})

    def timed_out(self, request):
        request.timer = None
        detail = "OBS did not answer in time"
        if request.requested_output is not None:
            output = OUTPUT_NAMES[OUTPUT_NOTIFICATIONS[request.name]]
            detail = f"OBS did not confirm the {output} state"
        elif request.replay_acknowledged:
            detail = "OBS did not confirm that the replay was saved"
        elif request.studio_take and request.studio_take.triggered:
            detail = "OBS did not confirm that the transition finished"
        self.finish(request, error=detail)
        return False

    def closed(self, socket, request):
        message = "OBS disconnected before confirming the request"
        if socket.get_close_code() == 4009:
            message = "OBS rejected the WebSocket password"
        self.finish(request, error=message)

    def finish(self, request, *, data=None, error=None):
        if self.active is not request:
            return
        self.active = None
        if request.timer is not None:
            GLib.source_remove(request.timer)
            request.timer = None
        if request.studio_take and request.studio_take.poll is not None:
            GLib.source_remove(request.studio_take.poll)
            request.studio_take.poll = None
        request.cancellable.cancel()
        if request.socket and request.socket.get_state() == Soup.WebsocketState.OPEN:
            request.socket.close(Soup.WebsocketCloseCode.NORMAL, None)
        if request.callback is not None:
            request.callback(data, error)

    def close(self):
        if self.active is not None:
            self.active.cancel()
