"""Local OBS Studio control over obs-websocket's JSON protocol."""

import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import gi

gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup

from .model import atomic_file

OBS_TARGETS = {"obs_scene": "scene", "obs_mute": "input"}
OBS_ACTIONS = (*OBS_TARGETS, "obs_record")
REQUEST_TIMEOUT = 8
OUTPUT_EVENTS = 1 << 6
RECORDING_STATES = {"OBS_WEBSOCKET_OUTPUT_STARTED": True, "OBS_WEBSOCKET_OUTPUT_STOPPED": False}


@dataclass(frozen=True)
class ObsSettings:
    port: int = 4455
    password: str = field(default="", repr=False)

    def __post_init__(self):
        if type(self.port) is not int or not 1 <= self.port <= 65535 or not isinstance(self.password, str):
            raise ValueError("Invalid OBS settings")

    @classmethod
    def load(cls, path):
        try:
            data = Path(path).read_text(encoding="utf-8")
        except FileNotFoundError:
            return cls()
        return cls(**json.loads(data))

    def save(self, path):
        with atomic_file(path, "w") as file:
            json.dump({"port": self.port, "password": self.password}, file)


def authenticate(password, salt, challenge):
    def encoded(value):
        return base64.b64encode(hashlib.sha256(value.encode()).digest()).decode()

    return encoded(encoded(password + salt) + challenge)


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
    requested_recording: bool | None = None
    observed_recording: bool | None = None

    def cancel(self):
        self.callback = None
        self.client.finish(self)


class ObsClient:
    def __init__(self):
        self.session = Soup.Session()
        self.session.set_proxy_resolver(Gio.SimpleProxyResolver.new(None, None))
        self.active = None

    def request(self, config, name, arguments=None, callback=None):
        if self.active:
            raise ValueError("An OBS request is already in progress")
        request = ObsRequest(self, config, name, arguments or {}, callback)
        self.active = request
        message = Soup.Message.new("GET", f"ws://127.0.0.1:{config.port}")
        request.timer = GLib.timeout_add_seconds(REQUEST_TIMEOUT, self.timed_out, request)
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

    def receive(self, socket, data_type, message, request):
        if self.active is not request or data_type != Soup.WebsocketDataType.TEXT:
            return
        try:
            frame = json.loads(bytes(message.get_data()))
            opcode, data = frame["op"], frame["d"]
            if not isinstance(data, dict):
                raise TypeError("Invalid OBS message data")
            if opcode == 5 and request.name == "ToggleRecord" and request.expected == 7:
                self.recording_changed(request, data)
                return
            if opcode != request.expected:
                raise ValueError("Unexpected OBS WebSocket message")
            if opcode == 0:
                if data.get("rpcVersion", 0) < 1:
                    raise ValueError("OBS WebSocket 5 or later is required")
                identity = {"rpcVersion": 1, "eventSubscriptions": OUTPUT_EVENTS if request.name == "ToggleRecord"
                            else 0}
                if auth := data.get("authentication"):
                    if not request.config.password:
                        self.finish(request, error="OBS requires a WebSocket password")
                        return
                    identity["authentication"] = authenticate(request.config.password, auth["salt"], auth["challenge"])
                request.expected = 2
                self.send(socket, 1, identity)
            elif opcode == 2:
                request.expected = 7
                self.send(socket, 6, {"requestType": request.name, "requestId": request.identifier,
                                      "requestData": request.arguments})
            else:
                if data.get("requestId") != request.identifier or data.get("requestType") != request.name:
                    raise ValueError("Unexpected OBS response")
                status = data["requestStatus"]
                if status["result"] is not True:
                    message = status.get("comment") or f"error {status['code']}"
                    self.finish(request, error=f"OBS refused {request.name}. {message}")
                    return
                response = data.get("responseData", {})
                if not isinstance(response, dict):
                    raise ValueError("Invalid OBS response data")
                if request.name == "ToggleRecord":
                    desired = response["outputActive"]
                    if type(desired) is not bool:
                        raise ValueError("Invalid OBS recording state")
                    request.requested_recording = desired
                    self.confirm_recording(request)
                else:
                    if request.name == "ToggleInputMute" and type(response.get("inputMuted")) is not bool:
                        raise ValueError("Invalid OBS input mute state")
                    self.finish(request, data=response)
        except (KeyError, TypeError, ValueError):
            self.finish(request, error="Received an invalid OBS WebSocket response")

    def recording_changed(self, request, data):
        if data.get("eventType") != "RecordStateChanged":
            return
        state = data["eventData"].get("outputState")
        if state in RECORDING_STATES:
            request.observed_recording = RECORDING_STATES[state]
            self.confirm_recording(request)

    def confirm_recording(self, request):
        desired = request.requested_recording
        if desired is not None and request.observed_recording is desired:
            self.finish(request, data={"outputActive": desired})

    def timed_out(self, request):
        request.timer = None
        detail = "OBS did not confirm the recording state" if request.requested_recording is not None else (
            "OBS did not answer in time")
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
        request.cancellable.cancel()
        if request.socket and request.socket.get_state() == Soup.WebsocketState.OPEN:
            request.socket.close(Soup.WebsocketCloseCode.NORMAL, None)
        if request.callback is not None:
            request.callback(data, error)

    def close(self):
        if self.active is not None:
            self.active.cancel()
