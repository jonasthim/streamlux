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
from PIL import Image

gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup

from .importer import MAX_IMAGE, store_image
from .infobar import INFOBAR_ADDRESS
from .infobar_layout import InfobarLayout
from .inspector import Inspector, inspector_entry

PLUGIN_SUFFIX = ".sdPlugin"
CONTROLLERS = {"keys": "Keypad", "dials": "Encoder", "infobar": "Neo"}
MAX_LAYOUT_SIZE = 128 * 1024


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
    inspector: str | None = None
    process: Gio.Subprocess | None = None
    socket: Soup.WebsocketConnection | None = None
    token: str = ""
    devices: dict = field(default_factory=dict)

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
                   manifest.get("Version") or "1.0.0", manifest.get("PropertyInspectorPath"))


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
    controller: str
    device: str
    context: str = field(default_factory=lambda: str(uuid4()))
    title: str | None = None
    image: str | None = None
    pressed_by: set = field(default_factory=set)
    state: int = 0
    layout: InfobarLayout | None = None
    frame: bytes | None = None


class PluginHost:
    def __init__(self, directory, workspace, save, redraw, report, *, redraw_infobar=None):
        self.directory = directory
        self.workspace = workspace
        self.save = save
        self.redraw = redraw
        self.redraw_infobar = redraw_infobar or redraw
        self.report = report
        self.actions = {}
        self.slots = {}
        self.connections = set()
        self.server = None
        self.port = None
        self.inspector = None
        self.devices = {}
        self.images = tempfile.TemporaryDirectory(prefix="streamlux-icons-")
        for path in directory.glob(f"*{PLUGIN_SUFFIX}"):
            try:
                self.add(Plugin.load(path))
            except (OSError, KeyError, TypeError, ValueError) as error:
                self.report(f"Could not load {path.name}. {error}", True)

    def add(self, plugin):
        for action in plugin.actions:
            self.actions.setdefault(action, plugin)

    def supports(self, group, action):
        plugin = self.actions.get(action)
        return plugin is not None and CONTROLLERS[group] in plugin.actions[action].get("Controllers", ["Keypad"])

    def choices(self, group):
        return [(action, p.actions[action].get("Name") or action) for action, p in self.actions.items()
                if self.supports(group, action)]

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
            info = self.registration_info(plugin)
            plugin.devices = self.devices
            launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.NONE)
            launcher.set_cwd(str(plugin.root))
            plugin.process = launcher.spawnv([
                "node", str(plugin.script), "-port", str(self.port),
                "-pluginUUID", plugin.token, "-registerEvent", "registerPlugin",
                "-info", json.dumps(info)])
            plugin.process.wait_async(None, self._exited, plugin)
        except (GLib.Error, OSError) as error:
            self.report(f"Could not start {plugin.root.stem}. {error}", True)

    def registration_info(self, plugin):
        return {
            "application": {"font": "Inter", "language": "en", "platform": "linux",
                            "platformVersion": platform.release(), "version": "8.0.0"},
            "plugin": {"uuid": plugin.identity, "version": plugin.version},
            "colors": {"buttonMouseOverBackgroundColor": "#222226",
                       "buttonPressedBackgroundColor": "#222711",
                       "buttonPressedBorderColor": "#d2f65a",
                       "buttonPressedTextColor": "#f4f4f5", "highlightColor": "#d2f65a"},
            "devicePixelRatio": 1,
            "devices": [self._device_info(device, layout) for device, layout in self.devices.items()],
        }

    def has_inspector(self, group, address):
        slot = self.slots.get((group, address))
        return bool(slot and inspector_entry(slot.plugin, slot.binding.value))

    def open_inspector(self, group, address):
        slot = self.slots.get((group, address))
        path = inspector_entry(slot.plugin, slot.binding.value) if slot else None
        if path is None:
            raise ValueError("This plugin action has no bundled settings page")
        self.close_inspector()
        if not slot.plugin.process:
            self._start(slot.plugin)
        self.inspector = Inspector(slot, slot.plugin.root, path, self.registration_info(slot.plugin),
                                   self._action_message(slot, "willAppear"),
                                   self.inspector_command, self.inspector_state)
        return self.inspector.url

    def close_inspector(self):
        if self.inspector:
            inspector, self.inspector = self.inspector, None
            inspector.close()

    def inspector_state(self, inspector, opened):
        slot = inspector.slot
        if opened is not None:
            event = "propertyInspectorDidAppear" if opened else "propertyInspectorDidDisappear"
            self._emit(slot, event)
        if not opened and self.inspector is inspector:
            self.inspector = None

    def inspector_command(self, session, body):
        if session is not self.inspector:
            return
        slot = session.slot
        plugin = slot.plugin
        if self.slots.get(slot.address) is not slot:
            self.close_inspector()
            return

        event = body.get("event")
        payload = body.get("payload")
        request_id = body.get("id")
        if event == "getGlobalSettings":
            session.send(self.global_message(plugin, request_id))
        elif event == "setGlobalSettings" and isinstance(payload, dict):
            self.workspace.plugin_settings[plugin.identity] = payload
            self.save()
            self._send(plugin, self.global_message(plugin))
        elif body.get("context") in (slot.context, session.token):
            if event == "getSettings":
                session.send(self._action_message(slot, "didReceiveSettings", request_id=request_id))
            elif event == "setSettings" and isinstance(payload, dict):
                slot.binding.settings = payload
                self.save()
                self._emit(slot, "didReceiveSettings")
            elif event == "getResources":
                session.send(self._action_message(slot, "didReceiveResources", request_id=request_id))
            elif event == "sendToPlugin":
                message = self._action_message(slot, "sendToPlugin")
                message["payload"] = payload
                self._send(plugin, message)

    def global_message(self, plugin, request_id=None):
        values = self.workspace.plugin_settings.get(plugin.identity, {})
        response = {"event": "didReceiveGlobalSettings", "payload": {"settings": values}}
        if request_id is not None:
            response["id"] = request_id
        return response

    @staticmethod
    def _device_info(device, layout):
        rows, cols = layout.rows, layout.columns
        name = layout.name.lower()
        device_type = next((value for model, value in (("plus xl", 13), ("+ xl", 13),
                                                       ("studio", 10), ("galleon", 12), ("mini", 1),
                                                       ("xl", 2)) if model in name),
                           7 if layout.dials else 0)
        return {"id": device, "name": layout.name, "type": 9 if layout.infobar else device_type,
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
                for slot in self.slots.values():
                    if slot.plugin is plugin:
                        slot.pressed_by.clear()
                        if slot.controller == "Neo":
                            slot.layout = slot.frame = None
                            self.redraw_infobar()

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
                    self._sync_devices(plugin)
                    for slot in self.slots.values():
                        if slot.plugin is plugin:
                            self._emit(slot, "willAppear")
                    if self.inspector and self.inspector.slot.plugin is plugin and self.inspector.socket:
                        self._emit(self.inspector.slot, "propertyInspectorDidAppear")
                else:
                    connection.close(Soup.WebsocketCloseCode.POLICY_VIOLATION, "Unknown plugin")
                return

            inspector = self.inspector
            if (event == "sendToPropertyInspector" and inspector
                    and inspector.slot.plugin is plugin and body.get("context") == inspector.slot.context):
                packet = self._action_message(inspector.slot, event)
                packet["payload"] = body.get("payload")
                inspector.send(packet)
                return

            payload = body.get("payload")
            if payload is None:
                payload = {}
            if not isinstance(payload, dict):
                return
            if event == "getGlobalSettings":
                self._send(plugin, self.global_message(plugin, body.get("id")))
                return
            if event == "setGlobalSettings":
                self.workspace.plugin_settings[plugin.identity] = payload
                self.save()
                if inspector and inspector.slot.plugin is plugin:
                    inspector.send(self.global_message(plugin))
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
                if inspector and inspector.slot is slot:
                    inspector.send(self._action_message(slot, "didReceiveSettings"))
            elif event == "setTitle":
                slot.title = str(payload["title"])[:120] if "title" in payload else None
                self.redraw()
            elif event == "setImage":
                slot.image = self._image(plugin, payload.get("image"))
                self.redraw()
            elif event == "setState" and isinstance(payload.get("state"), int):
                slot.state = payload["state"]
            elif slot.controller == "Neo" and event in {"setFeedbackLayout", "setFeedback"}:
                self._infobar_feedback(slot, event, payload)
            elif event in {"showAlert", "showOk"}:
                self.report(f"{slot.binding.title or slot.binding.value} "
                            f"{'reported an error' if event == 'showAlert' else 'completed'}",
                            event == "showAlert")
        except (KeyError, OSError, TypeError, ValueError, binascii.Error,
                Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
            self.report(f"Plugin message could not be applied. {error}", True)

    def _infobar_feedback(self, slot, event, payload):
        if event == "setFeedbackLayout":
            path = plugin_path(slot.plugin.root, payload["layout"])
            with path.open("rb") as handle:
                data = handle.read(MAX_LAYOUT_SIZE + 1)
            if len(data) > MAX_LAYOUT_SIZE:
                raise ValueError("Infobar layout exceeds the size limit")
            layout = InfobarLayout(json.loads(data))
        elif slot.layout is not None:
            layout = slot.layout.with_feedback(payload)
        else:
            return
        if layout is slot.layout:
            return
        frame = layout.render(lambda value: self._image_data(slot.plugin, value))
        slot.layout = layout
        if frame != slot.frame:
            slot.frame = frame
            self.redraw_infobar()

    def _image(self, plugin, image):
        if not image or not isinstance(image, str):
            return None
        data = self._image_data(plugin, image)
        directory = Path(self.images.name)
        return str(directory / store_image(directory, data))

    @staticmethod
    def _image_data(plugin, image):
        if image.startswith("data:"):
            if not re.match(r"^data:image/(png|jpeg|webp|gif|bmp);base64,", image):
                raise ValueError("Plugin images must use PNG, JPEG, WebP, GIF or BMP")
            data = base64.b64decode(image.split(",", 1)[1], validate=True)
        else:
            with plugin_path(plugin.root, image).open("rb") as handle:
                data = handle.read(MAX_IMAGE + 1)
        if len(data) > MAX_IMAGE:
            raise ValueError("Images must be at most 8 MB")
        return data

    @staticmethod
    def _send(plugin, body):
        if plugin.socket and plugin.socket.get_state() == Soup.WebsocketState.OPEN:
            plugin.socket.send_text(json.dumps(body))

    def _action_message(self, slot, event, *, request_id=None, **extra):
        group, address = slot.address
        if group in {"keys", "infobar"}:
            x, y = map(int, address.split(","))
        else:
            x, y = int(address.split(":")[0]), 0
        payload = {"coordinates": {"column": x, "row": y},
                   "settings": slot.binding.settings, "controller": slot.controller,
                   "isInMultiAction": False, "resources": {}, "state": slot.state, **extra}
        body = {"event": event, "action": slot.binding.value, "context": slot.context,
                "device": slot.device, "payload": payload}
        if request_id is not None:
            body["id"] = request_id
        return body

    def _emit(self, slot, event, **options):
        self._send(slot.plugin, self._action_message(slot, event, **options))

    def _retire(self, slot):
        if slot.pressed_by:
            slot.pressed_by.clear()
            self._emit(slot, "keyUp" if slot.controller == "Keypad" else "dialUp")
        self._emit(slot, "willDisappear")

    def _sync_devices(self, plugin):
        if not plugin.socket or plugin.socket.get_state() != Soup.WebsocketState.OPEN:
            return
        for name, grid in plugin.devices.items():
            if self.devices.get(name) != grid:
                self._send(plugin, {"event": "deviceDidDisconnect", "device": name})
        for name, grid in self.devices.items():
            if plugin.devices.get(name) != grid:
                self._send(plugin, {"event": "deviceDidConnect", "device": name,
                                    "deviceInfo": self._device_info(name, grid)})
        plugin.devices = self.devices

    def sync(self, page, device, layout, *, controls=None):
        devices = {device: layout}
        if controls is not None:
            devices["streamlux-controls"] = controls
        visible = {}
        key_actions = {action for action, _ in self.choices("keys")}
        dial_actions = {action for action, _ in self.choices("dials")}
        infobar = page.infobar
        if (layout.infobar and infobar and infobar.kind == "plugin"
                and self.supports("infobar", infobar.value)):
            visible["infobar", INFOBAR_ADDRESS] = (infobar, "Neo", device)
        for group, bindings in (("keys", page.keys), ("dials", page.visible_dials())):
            for address, binding in bindings.items():
                if binding.kind != "plugin":
                    continue
                keypad = group == "keys"
                if group == "keys":
                    x_text, _, y_text = address.partition(",")
                    if not (x_text.isdecimal() and y_text.isdecimal()
                            and len(x_text) <= 2 and len(y_text) <= 2):
                        continue
                    x, y = int(x_text), int(y_text)
                    target = next((name for name, grid in devices.items() if x < grid.columns and y < grid.rows), None)
                else:
                    index, _, mode = address.partition(":")
                    if mode != "press" or not index.isdecimal() or len(index) > 2:
                        continue
                    target = next((name for name, grid in devices.items() if int(index) < grid.dials), None)
                    stack = page.dial_stacks.get(index)
                    keypad = stack is not None and stack.wheel
                if target is not None and binding.value in (key_actions if keypad else dial_actions):
                    visible[group, address] = (binding, "Keypad" if keypad else "Encoder", target)

        for address, previous in list(self.slots.items()):
            binding, controller, target = visible.get(address, (None, None, None))
            if (binding is not previous.binding or controller != previous.controller or target != previous.device
                    or devices.get(target) != self.devices.get(previous.device)):
                if self.inspector and self.inspector.slot is previous:
                    self.close_inspector()
                self._retire(previous)
                del self.slots[address]
        if self.devices != devices:
            self.devices = devices
            for plugin in {id(plugin): plugin for plugin in self.actions.values()}.values():
                self._sync_devices(plugin)
        for address, (binding, controller, target) in visible.items():
            if address in self.slots:
                continue
            plugin = self.actions[binding.value]
            slot = Slot(address, binding, plugin, controller, target)
            self.slots[address] = slot
            if plugin.socket:
                self._emit(slot, "willAppear")
            elif not plugin.process:
                self._start(plugin)

    def display(self, group, address, binding):
        slot = self.slots.get((group, address))
        if not slot or slot.binding is not binding:
            return binding
        return replace(binding, title=slot.title if slot.title is not None else binding.title,
                       image=slot.image if slot.image is not None else binding.image)

    def infobar_frame(self, binding):
        slot = self.slots.get(("infobar", INFOBAR_ADDRESS))
        return slot.frame if slot and slot.binding is binding else None

    def event(self, group, address, event, *, source=None, **data):
        if (slot := self.slots.get((group, address))) and slot.controller != "Neo":
            down = event in {"keyDown", "dialDown"}
            up = event in {"keyUp", "dialUp"}
            if (down and source in slot.pressed_by) or (up and source not in slot.pressed_by):
                return True
            if not slot.plugin.process:
                self._start(slot.plugin)
            socket = slot.plugin.socket
            if not socket or socket.get_state() != Soup.WebsocketState.OPEN:
                self.report(f"{slot.plugin.root.stem} is waiting for its SDK connection", True)
                return True
            if down:
                slot.pressed_by.add(source)
                if len(slot.pressed_by) > 1:
                    return True
            elif up:
                slot.pressed_by.remove(source)
                if slot.pressed_by:
                    return True
            if event == "dialRotate":
                data["pressed"] = bool(slot.pressed_by)
            self._emit(slot, event, **data)
            return True
        return False

    def tap(self, group, address):
        if not (slot := self.slots.get((group, address))) or slot.controller == "Neo":
            return False
        if not slot.pressed_by:
            prefix = "key" if slot.controller == "Keypad" else "dial"
            self.event(group, address, prefix + "Down")
            self.event(group, address, prefix + "Up")
        return True

    def close(self):
        self.close_inspector()
        for slot in self.slots.values():
            self._retire(slot)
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
