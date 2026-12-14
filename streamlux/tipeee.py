"""Use the TipeeeStream API to trigger a configured scene element."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import gi

gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup

from .model import atomic_file

TIPEEE_TRIGGER = "tipeee_trigger"
API_ROOT = "https://api.tipeeestream.com"
SOCKET_DOMAIN = "tipeeestream.com"
REQUEST_SECONDS = 12
MAX_REPLY = 2 * 1024 * 1024


@dataclass(frozen=True)
class TipeeeSettings:
    api_key: str = field(default="", repr=False)

    def __post_init__(self):
        if (not isinstance(self.api_key, str) or len(self.api_key) > 1024
                or any(not 33 <= ord(char) <= 126 for char in self.api_key)):
            raise ValueError("Enter a valid TipeeeStream API key")

    @classmethod
    def load(cls, path):
        try:
            data = Path(path).read_text(encoding="utf-8")
        except FileNotFoundError:
            return cls()
        return cls(**json.loads(data))

    def save(self, path):
        with atomic_file(path, "w") as file:
            json.dump({"api_key": self.api_key}, file)


def valid_id(value):
    return type(value) is int and 0 < value <= 2**53 - 1


def valid_name(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


@dataclass(frozen=True)
class TipeeeTarget:
    account_id: int
    scene_id: int
    item_id: int
    name: str

    @classmethod
    def from_binding(cls, binding):
        settings = binding.settings
        account, scene, item = (settings.get(key) for key in ("tipeee_account", "tipeee_scene", "tipeee_element"))
        if not (all(valid_id(value) for value in (account, scene, item)) and valid_name(binding.value)):
            raise ValueError("Choose a TipeeeStream scene element")
        return cls(account, scene, item, binding.value)

    @property
    def settings(self):
        return {"tipeee_account": self.account_id, "tipeee_scene": self.scene_id, "tipeee_element": self.item_id}


@dataclass(frozen=True)
class TipeeeScene:
    id: int
    name: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class TipeeeCatalog:
    account_id: int
    username: str
    scenes: tuple[TipeeeScene, ...]


def catalog_from_reply(data):
    user, scenes = data.get("user"), data.get("scenes")
    if not (isinstance(user, dict) and valid_id(user.get("id")) and valid_name(user.get("username"))
            and isinstance(scenes, list)):
        raise ValueError("TipeeeStream returned an invalid scene list")
    available = tuple(
        TipeeeScene(scene["id"], scene["name"], scene["token"])
        for scene in scenes
        if (isinstance(scene, dict) and valid_id(scene.get("id")) and valid_name(scene.get("name"))
            and isinstance(scene.get("token"), str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", scene["token"]))
    )
    return TipeeeCatalog(user["id"], user["username"], available)


def targets_from_reply(data, catalog, scene):
    items = data.get("items")
    if not valid_id(data.get("id")) or data["id"] != scene.id or not isinstance(items, list):
        raise ValueError("TipeeeStream returned an invalid scene")
    return tuple(
        TipeeeTarget(catalog.account_id, scene.id, item["id"], item["name"])
        for item in items
        if (isinstance(item, dict) and valid_id(item.get("id")) and valid_name(item.get("name"))
            and isinstance(item.get("remote_actions"), list)
            and any(isinstance(action, dict) and action.get("code") == "trigger"
                    for action in item["remote_actions"]))
    )


def socket_endpoint(data):
    host, port = data.get("host"), data.get("port")
    if not isinstance(host, str) or re.fullmatch(r"[0-9]{1,5}", str(port)) is None or not 1 <= int(port) <= 65535:
        raise ValueError("TipeeeStream returned an invalid socket address")
    parsed = urlsplit(host)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.netloc != parsed.hostname
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment
            or not (parsed.hostname == SOCKET_DOMAIN or parsed.hostname.endswith(f".{SOCKET_DOMAIN}"))):
        raise ValueError("TipeeeStream returned an untrusted socket address")
    return f"wss://{parsed.hostname}:{int(port)}/socket.io/"


@dataclass
class TipeeeRequest:
    client: "TipeeeClient"
    config: TipeeeSettings
    callback: Callable | None
    cancellable: Gio.Cancellable = field(default_factory=Gio.Cancellable.new)
    timer: int | None = None
    socket: Soup.WebsocketConnection | None = None
    connected: bool = False
    sent: bool = False

    def cancel(self):
        self.callback = None
        self.client.finish(self)


class TipeeeClient:
    def __init__(self):
        self.session = Soup.Session()
        self.active = None

    def start(self, config, callback):
        if self.active:
            raise ValueError("A TipeeeStream request is already in progress")
        if not config.api_key:
            raise ValueError("Add your TipeeeStream API key in Settings")
        request = TipeeeRequest(self, config, callback)
        self.active = request
        request.timer = GLib.timeout_add_seconds(REQUEST_SECONDS, self.timed_out, request)
        return request

    def catalog(self, config, done):
        request = self.start(config, done)
        self.get_catalog(request, lambda result: self.finish(request, result))
        return request

    def elements(self, config, catalog, scene, done):
        request = self.start(config, done)
        self.get_elements(request, catalog, scene, lambda result: self.finish(request, result))
        return request

    def trigger(self, config, target, done):
        request = self.start(config, done)

        def loaded(catalog):
            if catalog.account_id != target.account_id:
                raise ValueError("Choose this element again with the current TipeeeStream account")
            scene = next((scene for scene in catalog.scenes if scene.id == target.scene_id), None)
            if scene is None:
                raise ValueError("Choose a scene available in your TipeeeStream account")
            self.get_elements(request, catalog, scene, lambda items: choose_element(catalog, items))

        def choose_element(catalog, items):
            current = next((item for item in items if item.item_id == target.item_id), None)
            if current is None:
                raise ValueError("Choose an element with a TipeeeStream trigger")
            self.get(request, "/v2.0/site/socket", lambda data: self.connect(
                request, socket_endpoint(data), catalog.username, current, version=4))

        self.get_catalog(request, loaded)
        return request

    def get_catalog(self, request, ready):
        self.get(request, "/v1.0/scenes/remote", lambda data: ready(catalog_from_reply(data)), authenticated=True)

    def get_elements(self, request, catalog, scene, ready):
        self.get(request, f"/v1.0/scenes/{scene.token}",
                 lambda data: ready(targets_from_reply(data, catalog, scene)), authenticated=True)

    def get(self, request, route, ready, *, authenticated=False):
        url = API_ROOT + route
        if authenticated:
            url += "?" + urlencode({"apiKey": request.config.api_key})
        message = Soup.Message.new("GET", url)
        message.add_flags(Soup.MessageFlags.NO_REDIRECT)
        message.get_request_headers().append("Accept", "application/json")
        self.session.send_and_read_async(message, GLib.PRIORITY_DEFAULT, request.cancellable,
                                         self.received, (request, message, ready))

    def received(self, session, result, context):
        request, message, ready = context
        try:
            body = session.send_and_read_finish(result)
        except GLib.Error:
            self.finish(request, error="Could not connect to the TipeeeStream API")
            return
        if self.active is not request:
            return
        status = message.get_status()
        if status != Soup.Status.OK:
            self.finish(request, error=self.status_error(status))
            return
        try:
            if body.get_size() > MAX_REPLY:
                raise ValueError
            data = json.loads(body.get_data())
            if isinstance(data, dict):
                data = data.get("data", data.get("datas", data))
            if not isinstance(data, dict):
                raise ValueError
        except (ValueError, UnicodeError):
            self.finish(request, error="TipeeeStream returned an invalid response")
            return
        try:
            ready(data)
        except (TypeError, ValueError) as error:
            self.finish(request, error=str(error) or "TipeeeStream returned an invalid response")

    @staticmethod
    def status_error(status):
        if status in (Soup.Status.UNAUTHORIZED, Soup.Status.FORBIDDEN):
            return "TipeeeStream refused access. Check your API key and account settings."
        return f"TipeeeStream returned HTTP {int(status)}"

    def connect(self, request, endpoint, username, target, *, version):
        query = urlencode({"EIO": version, "transport": "websocket", "access_token": request.config.api_key})
        message = Soup.Message.new("GET", f"{endpoint}?{query}")
        message.add_flags(Soup.MessageFlags.NO_REDIRECT)
        context = request, message, endpoint, username, target, version
        self.session.websocket_connect_async(message, None, None, GLib.PRIORITY_DEFAULT, request.cancellable,
                                              self.connected, context)

    def connected(self, session, result, context):
        request, message, endpoint, username, target, version = context
        try:
            socket = session.websocket_connect_finish(result)
        except GLib.Error:
            if self.active is request:
                status = message.get_status()
                if status == Soup.Status.BAD_REQUEST and version == 4:
                    self.connect(request, endpoint, username, target, version=3)
                else:
                    error = self.status_error(status) if status else "Could not connect to the TipeeeStream socket"
                    self.finish(request, error=error)
            return
        if self.active is not request:
            socket.close(Soup.WebsocketCloseCode.GOING_AWAY, None)
            return
        request.socket = socket
        socket.set_max_incoming_payload_size(MAX_REPLY)
        socket.connect("message", self.socket_message, (request, username, target, version))
        socket.connect("closed", self.socket_closed, (request, target))

    def socket_message(self, socket, data_type, message, context):
        request, username, target, version = context
        if self.active is not request or data_type != Soup.WebsocketDataType.TEXT or request.sent:
            return
        try:
            packet = message.get_data().decode("utf-8")
            if packet.startswith("0") and not request.connected:
                data = json.loads(packet[1:])
                if not isinstance(data, dict) or not valid_name(data.get("sid")):
                    raise ValueError
                request.connected = True
                if version == 4:
                    socket.send_text("40")
            elif packet.startswith("2"):
                socket.send_text("3" + packet[1:])
            elif packet.startswith("44"):
                self.finish(request, error="TipeeeStream refused the socket connection")
            elif packet.startswith("40") and request.connected:
                key = request.config.api_key
                self.send_event(socket, "join-room", {"room": key, "username": username})
                self.send_event(socket, "scene-remote-event", {
                    "event": {"action": "trigger", "target_id": target.item_id}, "appKey": key,
                })
                request.sent = True
                socket.close(Soup.WebsocketCloseCode.NORMAL, None)
        except (UnicodeError, ValueError):
            self.finish(request, error="TipeeeStream returned an invalid socket response")

    @staticmethod
    def send_event(socket, event, data):
        socket.send_text("42" + json.dumps([event, data], separators=(",", ":")))

    def socket_closed(self, socket, context):
        request, target = context
        if request.sent and socket.get_close_code() == Soup.WebsocketCloseCode.NORMAL:
            self.finish(request, target)
        else:
            message = ("TipeeeStream lost the connection after sending the trigger" if request.sent
                       else "TipeeeStream closed the connection before sending the trigger")
            self.finish(request, error=message)

    def timed_out(self, request):
        request.timer = None
        message = ("TipeeeStream did not close the connection after sending the trigger" if request.sent
                   else "TipeeeStream did not answer in time")
        self.finish(request, error=message)
        return GLib.SOURCE_REMOVE

    def finish(self, request, result=None, *, error=None):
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
            request.callback(result, error)

    def close(self):
        if self.active is not None:
            self.active.cancel()
