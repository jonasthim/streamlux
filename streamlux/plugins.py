"""A loopback host for explicitly installed JavaScript Stream Deck SDK plugins."""

import base64
import binascii
import json
import platform
import re
import stat
import tempfile
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from uuid import uuid4

import gi

gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup

from .importer import MAX_IMAGE, store_image

PLUGIN_SUFFIX = ".sdPlugin"


def plugin_path(root, filename):
    target = (root / filename).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError("A plugin path points outside its package")
    return target


@dataclass
class Plugin:
    root: Path
    script: Path
    actions: dict
    identity: str
    version: str
    process: Gio.Subprocess | None = None
    socket: Soup.WebsocketConnection | None = None
    token: str = ""

    @classmethod
    def load(cls, root):
        manifest = json.loads((root / "manifest.json").read_text())
        script = plugin_path(root, manifest.get("CodePath") or "")
        if script.suffix not in {".js", ".cjs", ".mjs"} or not script.is_file():
            raise ValueError("This host can run JavaScript plugins with a bundled CodePath")
        actions = {a["UUID"]: a for a in manifest["Actions"] if a.get("UUID")}
        if not actions:
            raise ValueError("Plugin has no actions")
        return cls(root, script, actions, manifest.get("UUID") or root.stem,
                   manifest.get("Version") or "1.0.0")


def install(archive_path, destination):
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path) as archive, tempfile.TemporaryDirectory(dir=destination) as tmp:
        entries = archive.infolist()
        if len(entries) > 4000 or sum(e.file_size for e in entries) > 128 * 1024 * 1024:
            raise ValueError("Plugin archive exceeds the install limit")
        roots = set()
        for entry in entries:
            relative = PurePosixPath(entry.filename)
            if (not relative.parts or relative.is_absolute() or "\\" in entry.filename
                    or ".." in relative.parts or stat.S_ISLNK(entry.external_attr >> 16)):
                raise ValueError("Plugin contains an unsupported archive path")
            roots.add(relative.parts[0])
        if len(roots) != 1:
            raise ValueError("Expected one .sdPlugin folder")
        name, = roots
        if not re.fullmatch(r"[a-zA-Z0-9._-]+\.sdPlugin", name):
            raise ValueError("Expected one .sdPlugin folder")
        final = destination / name
        if final.exists():
            raise ValueError(f"{name} is already installed")
        archive.extractall(tmp)
        validated = Path(tmp) / name
        Plugin.load(validated)
        validated.rename(final)
    return Plugin.load(final)


@dataclass
class Slot:
    address: tuple
    binding: object
    plugin: Plugin
    context: str = field(default_factory=lambda: str(uuid4()))
    title: str | None = None
    image: str | None = None
    pressed: bool = False
    state: int = 0


class PluginHost:
    def __init__(self, directory, workspace, save, redraw, report):
        self.directory = directory
        self.workspace = workspace
        self.save = save
        self.redraw = redraw
        self.report = report
        self.actions = {}
        self.slots = {}
        self.connections = set()
        self.server = None
        self.port = None
        self.device = ""
        self.layout = None
        self.images = tempfile.TemporaryDirectory(prefix="streamlux-icons-")
        for path in directory.glob(f"*{PLUGIN_SUFFIX}"):
            try:
                self.add(Plugin.load(path))
            except (OSError, KeyError, TypeError, ValueError) as error:
                self.report(f"Could not load {path.name}. {error}", True)

    def add(self, plugin):
        for action in plugin.actions:
            self.actions.setdefault(action, plugin)

    def choices(self, group):
        controller = "Keypad" if group == "keys" else "Encoder"
        return [(action, p.actions[action].get("Name") or action) for action, p in self.actions.items()
                if controller in p.actions[action].get("Controllers", ["Keypad"])]

    def _listen(self):
        if self.server:
            return
        server = Soup.Server()
        server.add_websocket_handler(None, None, None, self._client)
        server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
        self.port = server.get_uris()[0].get_port()
        self.server = server

    def _start(self, plugin):
        if plugin.process:
            return
        try:
            self._listen()
            plugin.token = uuid4().hex
            info = {
                "application": {"font": "Adwaita Sans", "language": "en", "platform": "linux",
                                "platformVersion": platform.release(), "version": "8.0.0"},
                "plugin": {"uuid": plugin.identity, "version": plugin.version},
                "colors": {"buttonMouseOverBackgroundColor": "#403854",
                           "buttonPressedBackgroundColor": "#3d3158",
                           "buttonPressedBorderColor": "#dbbaff",
                           "buttonPressedTextColor": "#eeebf7", "highlightColor": "#d3b9ff"},
                "devicePixelRatio": 1,
                "devices": [self._device_info()],
            }
            launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.NONE)
            launcher.set_cwd(str(plugin.root))
            plugin.process = launcher.spawnv([
                "node", str(plugin.script), "-port", str(self.port),
                "-pluginUUID", plugin.token, "-registerEvent", "registerPlugin",
                "-info", json.dumps(info)])
            plugin.process.wait_async(None, self._exited, plugin)
        except (GLib.Error, OSError) as error:
            self.report(f"Could not start {plugin.root.stem}. {error}", True)

    def _device_info(self):
        rows, cols = self.layout.rows, self.layout.columns
        name = self.layout.name.lower()
        device_type = next((value for model, value in (("plus xl", 13), ("+ xl", 13), ("neo", 9),
                                                       ("studio", 10), ("galleon", 12), ("mini", 1),
                                                       ("xl", 2)) if model in name),
                           7 if self.layout.dials else 0)
        return {"id": self.device, "name": self.layout.name, "type": device_type,
                "size": {"columns": cols, "rows": rows}}

    def _exited(self, process, result, plugin):
        process.wait_finish(result)
        if plugin.process is process:
            plugin.process = None
            plugin.token = ""
            self.report(f"{plugin.root.stem} stopped", True)

    def _client(self, server, message, path, connection):
        if message.get_request_headers().get_one("Origin"):
            connection.close(Soup.WebsocketCloseCode.POLICY_VIOLATION, "Local plugin process required")
            return
        self.connections.add(connection)
        connection.set_max_incoming_payload_size(MAX_IMAGE)
        connection.connect("message", self._message)
        connection.connect("closed", self._closed)

    def _closed(self, connection):
        self.connections.discard(connection)
        for plugin in self.actions.values():
            if plugin.socket is connection:
                plugin.socket = None

    def _message(self, connection, encoding, data):
        if encoding != Soup.WebsocketDataType.TEXT:
            return
        try:
            body = json.loads(bytes(data.get_data()))
            if not isinstance(body, dict):
                return
            plugin = next((p for p in self.actions.values() if p.socket is connection), None)
            event = body.get("event")
            if plugin is None:
                token = body.get("uuid", "")
                plugin = next((p for p in self.actions.values() if p.token and p.token == token), None)
                if event == "registerPlugin" and plugin and not plugin.socket:
                    plugin.socket = connection
                    for slot in self.slots.values():
                        if slot.plugin is plugin:
                            self._emit(slot, "willAppear")
                else:
                    connection.close(Soup.WebsocketCloseCode.POLICY_VIOLATION, "Unknown plugin")
                return

            payload = body.get("payload") or {}
            if not isinstance(payload, dict):
                return
            if event == "getGlobalSettings":
                values = self.workspace.plugin_settings.get(plugin.identity, {})
                response = {"event": "didReceiveGlobalSettings", "payload": {"settings": values}}
                if "id" in body:
                    response["id"] = body["id"]
                self._send(plugin, response)
                return
            if event == "setGlobalSettings":
                self.workspace.plugin_settings[plugin.identity] = payload
                self.save()
                return
            if event == "logMessage":
                return

            context = body.get("context")
            slot = next((s for s in self.slots.values() if s.context == context and s.plugin is plugin), None)
            if not slot:
                return
            if event == "getSettings":
                self._emit(slot, "didReceiveSettings", request_id=body.get("id"))
            elif event == "setSettings":
                slot.binding.settings = payload
                self.save()
            elif event == "setTitle":
                slot.title = str(payload["title"])[:120] if "title" in payload else None
                self.redraw()
            elif event == "setImage":
                slot.image = self._image(plugin, payload.get("image"))
                self.redraw()
            elif event == "setState" and isinstance(payload.get("state"), int):
                slot.state = payload["state"]
            elif event in {"showAlert", "showOk"}:
                self.report(f"{slot.binding.title or slot.binding.value} "
                            f"{'reported an error' if event == 'showAlert' else 'completed'}",
                            event == "showAlert")
        except (KeyError, OSError, TypeError, ValueError, binascii.Error) as error:
            self.report(f"Plugin message could not be applied. {error}", True)

    def _image(self, plugin, image):
        if not image or not isinstance(image, str):
            return None
        if image.startswith("data:"):
            if not re.match(r"^data:image/(png|jpeg|webp|gif|bmp);base64,", image):
                raise ValueError("Plugin images must use PNG, JPEG, WebP, GIF or BMP")
            data = base64.b64decode(image.split(",", 1)[1], validate=True)
        else:
            with plugin_path(plugin.root, image).open("rb") as handle:
                data = handle.read(MAX_IMAGE + 1)
        directory = Path(self.images.name)
        return str(directory / store_image(directory, data))

    @staticmethod
    def _send(plugin, body):
        if plugin.socket and plugin.socket.get_state() == Soup.WebsocketState.OPEN:
            plugin.socket.send_text(json.dumps(body))

    def _emit(self, slot, event, *, request_id=None, **extra):
        group, address = slot.address
        if group == "keys":
            x, y = map(int, address.split(","))
        else:
            x, y = int(address.split(":")[0]), 0
        payload = {"coordinates": {"column": x, "row": y},
                   "settings": slot.binding.settings, "controller": "Keypad" if group == "keys" else "Encoder",
                   "isInMultiAction": False, "resources": {}, "state": slot.state, **extra}
        body = {"event": event, "action": slot.binding.value, "context": slot.context,
                "device": self.device, "payload": payload}
        if request_id is not None:
            body["id"] = request_id
        self._send(slot.plugin, body)

    def sync(self, page, device, layout):
        if self.device != device or self.layout != layout:
            for slot in self.slots.values():
                self._emit(slot, "willDisappear")
            self.slots.clear()
            for plugin in self.actions.values():
                if self.device:
                    self._send(plugin, {"event": "deviceDidDisconnect", "device": self.device})
            self.device, self.layout = device, layout
            for plugin in self.actions.values():
                self._send(plugin, {"event": "deviceDidConnect", "device": device,
                                    "deviceInfo": self._device_info()})
        visible = {}
        for group, bindings in (("keys", page.keys), ("dials", page.dials)):
            allowed = self.choices(group)
            allowed_ids = {action for action, _ in allowed}
            for address, binding in bindings.items():
                if binding.kind != "plugin" or binding.value not in allowed_ids:
                    continue
                if group == "keys":
                    x, y = map(int, address.split(","))
                    if x >= layout.columns or y >= layout.rows:
                        continue
                else:
                    index, mode = address.split(":")
                    if int(index) >= layout.dials or mode != "press":
                        continue
                visible[group, address] = binding

        for address, previous in list(self.slots.items()):
            if visible.get(address) is not previous.binding:
                self._emit(previous, "willDisappear")
                del self.slots[address]
        for address, binding in visible.items():
            if address in self.slots:
                continue
            plugin = self.actions[binding.value]
            slot = Slot(address, binding, plugin)
            self.slots[address] = slot
            if plugin.socket:
                self._emit(slot, "willAppear")
            elif not plugin.process:
                self._start(plugin)

    def display(self, group, address, binding):
        slot = self.slots.get((group, address))
        if not slot:
            return binding
        return replace(binding, title=slot.title if slot.title is not None else binding.title,
                       image=slot.image if slot.image is not None else binding.image)

    def event(self, group, address, event, **data):
        if slot := self.slots.get((group, address)):
            if not slot.plugin.process:
                self._start(slot.plugin)
            if event in {"dialDown", "dialUp"}:
                slot.pressed = event == "dialDown"
            if event == "dialRotate":
                data["pressed"] = slot.pressed
            if not slot.plugin.socket:
                self.report(f"{slot.plugin.root.stem} is waiting for its SDK connection", True)
                return True
            self._emit(slot, event, **data)
            return True
        return False

    def close(self):
        for slot in self.slots.values():
            self._emit(slot, "willDisappear")
        for connection in tuple(self.connections):
            if connection.get_state() == Soup.WebsocketState.OPEN:
                connection.close(Soup.WebsocketCloseCode.GOING_AWAY, None)
        for plugin in {id(p): p for p in self.actions.values()}.values():
            if plugin.process:
                process, plugin.process = plugin.process, None
                process.force_exit()
        if self.server:
            self.server.disconnect()
        self.images.cleanup()
