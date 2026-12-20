"""A loopback host for explicitly installed Stream Deck SDK plugins."""

import base64
import binascii
import ctypes
import errno
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
from collections import OrderedDict, deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from functools import lru_cache, partial
from io import BytesIO
from pathlib import Path, PurePosixPath
from uuid import uuid4
from weakref import WeakValueDictionary, finalize, ref

import gi
from PIL import Image, ImageOps

gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup

from .action_status import ActionStatus
from .application_monitor import ApplicationMonitor, MonitoredApplications
from .feedback_layout import ENCODER_PRESETS, FeedbackLayout, encoder_preset
from .importer import MAX_IMAGE, normalize_image, store_image, svg_image
from .infobar import INFOBAR_ADDRESS
from .inspector import Inspector, inspector_entry
from .model import DIAL_MODES
from .plugin_logs import PluginLog, ProcessOutput
from .resource_assets import (
    ACTION_RESOURCE_LIMIT,
    RESOURCE_DIRECTORY,
    RESOURCE_LIMIT,
    read_resource,
    resource_map,
    resource_path,
    store_resource,
)
from .sequence import MULTI_ACTION_KINDS
from .title_style import TitleStyle
from .web_links import plugin_link, website_url

PLUGIN_SUFFIX = ".sdPlugin"
NODE_ENTRY_EXTENSIONS = {".js", ".cjs", ".mjs"}
PROFILE_SUFFIX = ".streamDeckProfile"
CONTROLLERS = {"keys": "Keypad", "dials": "Encoder", "infobar": "Neo", "gestures": "Keypad", "multi": "Keypad"}
ACTION_FLAGS = {"gestures": "SupportedInKeyLogicActions", "multi": "SupportedInMultiActions"}
MAX_LAYOUT_SIZE = 128 * 1024
INACTIVE_IMAGE_CACHE_BYTES = 64 * 1024 * 1024
STARTUP_INPUT_TIMEOUT_MS = 2000
STARTUP_INPUT_LIMIT = 32
PLUGIN_UPDATE_TIMEOUT_MS = 8000
DIAL_TRIGGER_LABELS = {"rotate": "Turn", "push": "Press", "touch": "Tap strip", "longTouch": "Hold strip"}
MAX_TRIGGER_DESCRIPTION = 256
ACTION_STATUS_MS = 1800
DEEP_LINK_TIMEOUT_MS = 8000
DEEP_LINK_LIMIT = 16


def trigger_descriptions(data, *, manifest=False):
    descriptions = {}
    if isinstance(data, dict):
        for key in DIAL_TRIGGER_LABELS:
            value = data.get(key[0].upper() + key[1:] if manifest else key)
            if isinstance(value, str):
                text = value[:MAX_TRIGGER_DESCRIPTION].replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
                if text := " ".join(text.split()):
                    descriptions[key] = text
    return descriptions


def format_trigger_descriptions(descriptions, keys=DIAL_TRIGGER_LABELS, *, turn_label="Turn"):
    return "\n".join(f"{turn_label if key == 'rotate' else DIAL_TRIGGER_LABELS[key]} · {descriptions[key]}"
                     for key in keys if key in descriptions)


def plugin_path(root, filename):
    target = (root / filename).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError("A plugin path points outside its package")
    return target


def image_path(root, reference):
    path = plugin_path(root, reference)
    if path.suffix.casefold() not in {".png", ".svg", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}:
        for extension in (".png", ".svg"):
            candidate = plugin_path(root, reference + extension)
            if candidate.is_file():
                return candidate
    return path


def plugin_node(required=None):
    primary = shutil.which("node")
    if primary and required is None:
        return primary

    def version(executable):
        try:
            result = subprocess.run([executable, "--version"], capture_output=True, check=True, timeout=1)
        except (OSError, subprocess.SubprocessError):
            return 0
        match = re.fullmatch(rb"v(\d+)\.\d+\.\d+\S*", result.stdout.strip())
        return int(match[1]) if match else 0

    if primary and version(primary) >= required:
        return primary
    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    roots = [data_home / "nvm", Path.home() / ".nvm"]
    if directory := os.environ.get("NVM_DIR"):
        roots.insert(0, Path(directory))
    candidates = []
    for root in dict.fromkeys(roots):
        for binary in (root / "versions" / "node").glob("v*/bin/node"):
            release = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", binary.parents[1].name)
            if release and binary.is_file() and os.access(binary, os.X_OK):
                parts = tuple(map(int, release.groups()))
                if required is None or parts[0] >= required:
                    candidates.append((parts, binary))
    for _, binary in sorted(candidates, key=lambda item: item[0], reverse=True):
        if required is None or version(binary) >= required:
            return str(binary)
    needed = f"Node.js {required} or newer" if required else "Node.js"
    raise OSError(f"Install {needed} and make it available on your path")


def decode_image(data, size, *, svg=False):
    if len(data) > MAX_IMAGE:
        raise ValueError("Images must be at most 8 MB")
    if svg:
        return svg_image(data, size)
    with Image.open(BytesIO(normalize_image(data))) as pixels:
        return ImageOps.contain(pixels, size, Image.Resampling.LANCZOS)


def file_pixmap(root, reference, size):
    path = image_path(root, reference)
    with path.open("rb") as handle:
        data = handle.read(MAX_IMAGE + 1)
    return decode_image(data, size, svg=path.suffix.casefold() == ".svg")


cached_file_pixmap = lru_cache(maxsize=32)(file_pixmap)


def feedback_pixmap(plugin, reference, size, load_pixmap):
    if reference.lstrip().startswith("<svg"):
        return decode_image(reference.encode(), size, svg=True)
    if reference.startswith("data:"):
        header, _, data = reference.partition(",")
        if not re.fullmatch(r"data:image/(?:png|jpeg|webp|gif|bmp|svg\+xml);base64", header):
            raise ValueError("Unsupported feedback image")
        return decode_image(base64.b64decode(data, validate=True), size, svg=header == "data:image/svg+xml;base64")
    return load_pixmap(plugin.root, reference, size)


@dataclass
class BundledProfile:
    name: str
    path: Path
    device_type: int
    readonly: bool
    auto_install: bool
    auto_switch: bool

    @classmethod
    def read(cls, root, entries):
        if not isinstance(entries, list):
            raise TypeError("Plugin Profiles must be a list")
        profiles = {}
        for data in entries:
            if not isinstance(data, dict) or not isinstance(data.get("Name"), str) or not data["Name"]:
                raise ValueError("A bundled profile requires a name")
            name, device_type = data["Name"], data.get("DeviceType")
            if type(device_type) is not int or device_type < 0:
                raise ValueError("A bundled profile requires a device type")
            relative = name.replace("\\", "/")
            if relative.startswith("/") or re.match(r"[A-Za-z]:", relative):
                raise ValueError("A bundled profile path must be relative to its plugin")
            path = plugin_path(root, relative + PROFILE_SUFFIX)
            if not path.is_file() and path.parent.is_dir():
                # Plugins shipped from case-insensitive hosts can differ on the extension's case.
                path = next((candidate for candidate in path.parent.iterdir()
                             if candidate.stem == path.stem and candidate.suffix.casefold() ==
                             PROFILE_SUFFIX.casefold()), path)
                path = plugin_path(root, path)
            profile = cls(name, path, device_type, bool(data.get("Readonly") or data.get("ReadOnly")),
                          data.get("AutoInstall") is not False, data.get("DontAutoSwitchWhenInstalled") is not True)
            profiles.setdefault((name, device_type), profile)
        return profiles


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
    profiles: dict = field(default_factory=dict)
    monitored_applications: MonitoredApplications = field(default_factory=MonitoredApplications)
    pending_inputs: deque["PendingInput"] = field(default_factory=deque)
    input_timeout: int | None = None
    input_deadline: int = 0
    pending_links: deque[str] = field(default_factory=deque)
    link_timeout: int | None = None
    name: str = ""
    restarting: bool = False
    update: "PluginUpdate | None" = None
    log: PluginLog = field(default_factory=PluginLog)
    category: str = ""
    node_major: int | None = None

    @property
    def uses_node(self):
        return self.script.suffix.casefold() in NODE_ENTRY_EXTENSIONS

    @property
    def connected(self):
        return self.socket is not None and self.socket.get_state() == Soup.WebsocketState.OPEN

    @property
    def runtime_status(self):
        if self.update is not None:
            return "Updating"
        if self.restarting:
            return "Restarting"
        if self.connected:
            return "Connected"
        return "Connecting" if self.process is not None else "Stopped"

    @classmethod
    def load(cls, root):
        manifest = json.loads((root / "manifest.json").read_text())
        if not isinstance(manifest, dict):
            raise TypeError("Plugin manifest must be an object")
        identity = manifest.get("UUID") or root.stem
        version = manifest.get("Version") or "1.0.0"
        if not isinstance(identity, str) or not isinstance(version, str):
            raise TypeError("Plugin UUID and version must be text")
        entry = manifest.get("CodePathLinux") or manifest.get("CodePath")
        if not isinstance(entry, str) or not entry:
            raise ValueError("A plugin requires a bundled CodePath or CodePathLinux")
        script = plugin_path(root, entry)
        if not script.is_file():
            raise ValueError("The plugin entry point is missing")
        if script.suffix.casefold() not in NODE_ENTRY_EXTENSIONS:
            with script.open("rb") as handle:
                header = handle.read(4)
            if not (header == b"\x7fELF" or header.startswith(b"#!")):
                raise ValueError("Use a bundled JavaScript or Linux executable entry point")
        definitions = manifest.get("Actions")
        if not isinstance(definitions, list) or any(not isinstance(action, dict) for action in definitions):
            raise ValueError("Plugin actions must be a list of objects")
        actions = {action["UUID"]: action for action in definitions if action.get("UUID")}
        if not actions:
            raise ValueError("Plugin has no actions")
        name, category = (manifest.get(key) for key in ("Name", "Category"))
        node = manifest.get("Nodejs")
        required = str(node.get("Version", "")) if isinstance(node, dict) else ""
        return cls(root, script, actions, identity, version, manifest.get("PropertyInspectorPath"),
                   profiles=BundledProfile.read(root, manifest.get("Profiles") or []),
                   monitored_applications=MonitoredApplications.read(manifest.get("ApplicationsToMonitor")),
                   name=name.strip() if isinstance(name, str) and name.strip() else root.stem,
                   category=category.strip() if isinstance(category, str) else "",
                   node_major=int(required) if re.fullmatch(r"[1-9]\d{0,2}", required) else None)


def unpack_plugin(archive_path, staging):
    with zipfile.ZipFile(archive_path) as archive:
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
        archive.extractall(staging)
        for entry in entries:
            if entry.create_system == 3 and not entry.is_dir() and (entry.external_attr >> 16) & 0o111:
                path = staging.joinpath(*PurePosixPath(entry.filename).parts)
                path.chmod(stat.S_IMODE(path.stat().st_mode) | stat.S_IXUSR)
    plugin = Plugin.load(staging / name)
    if not plugin.uses_node:
        plugin.script.chmod(stat.S_IMODE(plugin.script.stat().st_mode) | stat.S_IXUSR)
    return plugin


def exchange_plugin_directories(staged, installed):
    # Linux renameat2 exchanges nonempty directories in one operation.
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        raise OSError(errno.ENOSYS, "Atomic plugin replacement is unavailable")
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    at_fdcwd, rename_exchange = -100, 2
    if rename(at_fdcwd, os.fsencode(staged), at_fdcwd, os.fsencode(installed), rename_exchange) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(installed))


class PluginPackage:
    def __init__(self, path, destination):
        self.destination = destination.resolve()
        self.destination.mkdir(parents=True, exist_ok=True)
        self.staging = Path(tempfile.mkdtemp(prefix=".streamlux-plugin-", dir=self.destination))
        self._cleanup = finalize(self, shutil.rmtree, self.staging, ignore_errors=True)
        try:
            self.plugin = unpack_plugin(path, self.staging)
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._cleanup()

    def preserve(self):
        self._cleanup.detach()

    def install(self, previous=None):
        candidate = self.plugin
        final = self.destination / (previous.root.name if previous is not None else candidate.root.name)
        relative_script = candidate.script.relative_to(candidate.root)
        profiles = {key: replace(profile, path=final / profile.path.relative_to(candidate.root))
                    for key, profile in candidate.profiles.items()}
        installed = replace(candidate, root=final, script=final / relative_script, profiles=profiles)
        if previous is None:
            if final.exists() or final.is_symlink():
                raise ValueError(f"{final.name} is already installed")
            candidate.root.rename(final)
        else:
            current = json.loads((final / "manifest.json").read_text())
            if (not isinstance(current, dict) or previous.root.parent.resolve() != self.destination
                    or candidate.identity != previous.identity
                    or (current.get("UUID") or final.stem) != previous.identity
                    or (current.get("Version") or "1.0.0") != previous.version):
                raise ValueError("The installed plugin changed before the update")
            exchange_plugin_directories(candidate.root, final)
        return installed


def install(archive_path, destination, *, registered=()):
    with PluginPackage(archive_path, destination) as package:
        if package.plugin.identity in registered:
            raise ValueError(f"{package.plugin.identity} is already installed")
        return package.install()


@dataclass
class PluginUpdate:
    package: PluginPackage
    complete: Callable[[Exception | None], None]
    resume: bool
    previous: Plugin | None = None
    timeout: int | None = None
    failure: Exception | None = None


class FeedbackImage(str):
    """Keep a temporary image alive while a binding, cache entry, or renderer uses its path."""

    size: int


@dataclass
class FeedbackFace:
    title: str | None = None
    image: FeedbackImage | None = None
    title_style: TitleStyle | None = None
    show_title: bool = True


@dataclass
class InactiveImages:
    binding: ref
    images: dict[tuple[int, bool], FeedbackImage]
    size: int


@dataclass
class Slot:
    address: tuple
    binding: object
    plugin: Plugin
    controller: str
    device: str
    view: str
    context: str = field(default_factory=lambda: str(uuid4()))
    faces: dict[tuple[int, bool], FeedbackFace] = field(default_factory=dict)
    defaults: tuple[FeedbackFace, ...] = ()
    pressed_by: set = field(default_factory=set)
    state: int = 0
    layout: FeedbackLayout | None = None
    frame: bytes | None = None
    hardware_frame: bytes | None = None
    dial_descriptions: dict[str, str] | None = None
    status: ActionStatus | None = None
    status_time: int = 0
    status_source: int | None = None
    title_change_pending: set[int | None] = field(default_factory=set)
    user_title_enabled: bool = True

    def face(self, hardware=False):
        return self.faces.get((self.state, hardware)) or FeedbackFace()

    @property
    def image_cache_key(self):
        return id(self.binding), self.view, self.address, self.controller

    @property
    def cache_images(self):
        return self.plugin.actions[self.binding.value].get("DisableCaching") is not True

    @property
    def title(self):
        return self.face().title

    def saved_face(self, state=None):
        if len(self.defaults) == 1:
            state = self.binding.plugin_initial_state
        return self.binding.plugin_face(self.state if state is None else state)

    def title_style(self, state):
        default = self.defaults[state].title_style
        saved = self.saved_face(state).title_style if self.user_title_enabled else None
        return saved.over(default) if saved is not None else default

    def show_title(self, state):
        return self.saved_face(state).show_title if self.user_title_enabled else self.defaults[state].show_title

    def default_title(self, state):
        saved = self.saved_face(state).title if self.user_title_enabled else ""
        return saved or self.defaults[state].title or ""

    @property
    def prefers_saved_face(self):
        return self.controller == "Keypad" and self.binding.plugin_alternate is not None


@dataclass
class PendingInput:
    slot: Slot
    source: object
    deliver: Callable[[], None]


class PluginHost:
    def __init__(self, directory, workspace, save, redraw, report, *, redraw_feedback=None, switch_profile=None,
                 action_used=None, plugin_changed=None):
        self.directory = directory
        self.resources = directory.with_name(RESOURCE_DIRECTORY)
        self.workspace = workspace
        self.save = save
        self.redraw = redraw
        self.redraw_feedback = redraw_feedback or redraw
        self.report = report
        self.switch_profile = switch_profile
        self.action_used = action_used
        self.plugin_changed = plugin_changed or (lambda plugin: None)
        self.actions = {}
        self.installed = {}
        self._slots = {}
        self._visible = {}
        self._views = ()
        self._controls = None
        self._running = ()
        self._default_faces = {}
        self._action_states = {}
        self._inactive_images = OrderedDict()
        self._image_files = WeakValueDictionary()
        self.selected_device = ""
        self.connections = set()
        self.browser_launches = Gio.Cancellable.new()
        self._process_outputs = {}
        self.server = None
        self.port = None
        self.inspector = None
        self.devices = {}
        self.application_monitor = ApplicationMonitor()
        self.images = tempfile.TemporaryDirectory(prefix="streamlux-icons-")
        for path in sorted(directory.glob(f"*{PLUGIN_SUFFIX}")):
            try:
                self.add(Plugin.load(path))
            except (OSError, KeyError, TypeError, ValueError) as error:
                self.report(f"Could not load {path.name}. {error}", True)

    def add(self, plugin):
        if plugin.identity in self.installed:
            raise ValueError(f"{plugin.identity} is already installed")
        self.installed[plugin.identity] = plugin
        for action in plugin.actions:
            self.actions.setdefault(action, plugin)

    @property
    def slots(self):
        return {address: slot for (view, address), slot in self._slots.items() if view == self.selected_device}

    def _slot(self, group, address, view=None):
        return self._slots.get((self.selected_device if view is None else view, (group, address)))

    def supports(self, group, action):
        plugin = self.actions.get(action)
        if plugin is None:
            return False
        definition = plugin.actions[action]
        controllers = definition.get("Controllers", ("Keypad",))
        return (isinstance(controllers, (list, tuple)) and CONTROLLERS[group] in controllers
                and definition.get(ACTION_FLAGS.get(group), True) is not False)

    def choices(self, group):
        return [(action, self.action_name(action)) for action, p in self.actions.items()
                if p.actions[action].get("VisibleInActionsList") is not False and self.supports(group, action)]

    def action_name(self, action):
        plugin = self.actions.get(action)
        if plugin is None:
            return None
        name = plugin.actions[action].get("Name")
        return name.strip() if isinstance(name, str) and name.strip() else action

    def user_title_enabled(self, action):
        plugin = self.actions.get(action)
        return plugin is None or plugin.actions[action].get("UserTitleEnabled") is not False

    def state_names(self, action):
        plugin = self.actions.get(action)
        states = plugin.actions[action].get("States") if plugin is not None else None
        if not isinstance(states, list) or not all(isinstance(state, dict) for state in states):
            return []
        return [str(state.get("Name") or f"State {index + 1}") for index, state in enumerate(states[:2])]

    def default_faces(self, plugin, action):
        if action in self._default_faces:
            return self._default_faces[action]
        definition = plugin.actions[action]
        cache_images = definition.get("DisableCaching") is not True
        load_pixmap = cached_file_pixmap if cache_images else file_pixmap
        states = definition.get("States")
        faces = []
        if isinstance(states, list):
            for state in states[:2]:
                state = state if isinstance(state, dict) else {}
                title, reference = state.get("Title"), state.get("Image")
                image = None
                if isinstance(reference, str) and reference:
                    try:
                        pixels = load_pixmap(plugin.root, reference, (256, 256))
                        with BytesIO() as data:
                            pixels.save(data, format="PNG")
                            image = self._save_feedback_image(data.getvalue())
                    except (OSError, GLib.Error, ValueError, Image.DecompressionBombError,
                            Image.DecompressionBombWarning):
                        pass
                faces.append(FeedbackFace(title if isinstance(title, str) else None, image,
                                          TitleStyle.from_elgato(state), state.get("ShowTitle") is not False))
        defaults = tuple(faces) or (FeedbackFace(),)
        if cache_images:
            self._default_faces[action] = defaults
        return defaults

    def _listen(self):
        if self.server:
            return
        server = Soup.Server()
        server.add_websocket_handler(None, None, None, self._client)
        server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
        self.port = server.get_uris()[0].get_port()
        self.server = server

    def _start(self, plugin):
        if plugin.process or plugin.restarting:
            return
        plugin.log.add("Streamlux", f"Starting version {plugin.version}")
        try:
            command = [str(plugin.script)]
            if plugin.uses_node:
                command.insert(0, plugin_node(plugin.node_major))
            self._listen()
            plugin.token = uuid4().hex
            info = self.registration_info(plugin)
            plugin.devices = self.devices
            launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE)
            launcher.set_cwd(str(plugin.root))
            process = plugin.process = launcher.spawnv([
                *command, "-port", str(self.port),
                "-pluginUUID", plugin.token, "-registerEvent", "registerPlugin",
                "-info", json.dumps(info)])
            self._process_outputs[process] = ProcessOutput(process, plugin.log, plugin.version,
                                                         partial(self._process_outputs.pop, process, None))
            process.wait_async(None, self._exited, plugin)
        except (GLib.Error, OSError) as error:
            plugin.token = ""
            self._clear_pending_input(plugin)
            plugin.log.add("Streamlux", f"Could not start. {error}")
            self.report(f"Could not start {plugin.root.stem}. {error}", True)
        self.plugin_changed(plugin)

    def restart(self, plugin):
        if self.installed.get(plugin.identity) is plugin and plugin.update is None and not plugin.restarting:
            self._begin_restart(plugin)

    def uninstall(self, plugin):
        if self.installed.get(plugin.identity) is not plugin:
            raise ValueError("This plugin is no longer installed")
        if plugin.restarting or plugin.update is not None:
            raise ValueError("Wait for the plugin to finish restarting before uninstalling it")
        archive = self._archive_plugin(plugin.root)
        plugin.token = ""
        self._clear_pending_input(plugin)
        self._clear_pending_links(plugin)
        if self.inspector and self.inspector.slot.plugin is plugin:
            self.close_inspector()
        for address, slot in tuple(self._slots.items()):
            if slot.plugin is plugin:
                self._retire(slot)
                del self._slots[address]
        self._discard_cached_images(plugin)
        for key, (owner, _) in tuple(self._action_states.items()):
            if (binding := owner()) is not None and self.actions.get(binding.value) is plugin:
                del self._action_states[key]
        self._disconnect(plugin)
        if plugin.process is not None:
            process, plugin.process = plugin.process, None
            process.force_exit()
        del self.installed[plugin.identity]
        for action in plugin.actions:
            if self.actions.get(action) is plugin:
                del self.actions[action]
                self._default_faces.pop(action, None)
        cached_file_pixmap.cache_clear()
        self._sync_views()
        self.redraw()
        return archive

    def _archive_plugin(self, source):
        if source.parent.resolve() != self.directory.resolve():
            raise ValueError("The package is outside the installed plugin folder")
        try:
            source.lstat()
        except FileNotFoundError:
            return None
        removed = self.directory / "removed"
        removed.mkdir(exist_ok=True)
        if removed.is_symlink():
            raise ValueError("The removed plugin folder must be a local directory")
        directory = Path(tempfile.mkdtemp(prefix="plugin-", dir=removed))
        try:
            return source.rename(directory / source.name)
        except OSError:
            with suppress(OSError):
                directory.rmdir()
            raise

    def _begin_restart(self, plugin):
        plugin.restarting = True
        plugin.token = ""
        self._clear_pending_input(plugin)
        self._clear_pending_links(plugin)
        if self.inspector and self.inspector.slot.plugin is plugin:
            self.close_inspector()
        for slot in self._slots.values():
            if slot.plugin is plugin:
                self._retire(slot)
                slot.context = str(uuid4())
        self._discard_cached_images(plugin)
        self._disconnect(plugin)
        self.redraw()
        if plugin.process is not None:
            self.plugin_changed(plugin)
            plugin.process.force_exit()
        else:
            self._finish_restart(plugin)

    def _discard_cached_images(self, plugin):
        for key, entry in tuple(self._inactive_images.items()):
            if (binding := entry.binding()) is not None and self.actions.get(binding.value) is plugin:
                del self._inactive_images[key]

    def update_plugin(self, plugin, package, complete):
        if self.installed.get(plugin.identity) is not plugin or plugin.identity != package.plugin.identity:
            raise ValueError("The package does not match the installed plugin")
        if plugin.restarting or plugin.update is not None:
            raise ValueError("Wait for the plugin to restart before updating it")
        plugin.update = PluginUpdate(package, complete, plugin.process is not None)
        self._begin_restart(plugin)

    def _use_plugin_package(self, plugin, replacement):
        self._clear_pending_input(plugin)
        for address, slot in tuple(self._slots.items()):
            if slot.plugin is plugin:
                del self._slots[address]
        for action in plugin.actions:
            if self.actions.get(action) is plugin:
                del self.actions[action]
                self._default_faces.pop(action, None)
        cached_file_pixmap.cache_clear()
        plugin.root, plugin.script = replacement.root, replacement.script
        plugin.actions, plugin.profiles = replacement.actions, replacement.profiles
        plugin.name, plugin.version, plugin.inspector = replacement.name, replacement.version, replacement.inspector
        plugin.category = replacement.category
        plugin.node_major = replacement.node_major
        plugin.monitored_applications = replacement.monitored_applications
        for action in plugin.actions:
            self.actions.setdefault(action, plugin)

    def _finish_restart(self, plugin):
        plugin.restarting = False
        update = plugin.update
        if update is None:
            self._start(plugin)
        elif update.failure is not None:
            self._restore_plugin_update(plugin, update)
        else:
            try:
                replacement = update.package.install(previous=plugin)
            except (OSError, KeyError, TypeError, ValueError) as error:
                if update.resume:
                    self._start(plugin)
                self._complete_plugin_update(plugin, error)
                return
            update.previous = replace(plugin, update=None)
            self._use_plugin_package(plugin, replacement)
            self._sync_views()
            if update.resume:
                self._start(plugin)
            if plugin.process is None:
                if update.resume or any(slot.plugin is plugin for slot in self._slots.values()):
                    self._rollback_plugin_update(plugin, RuntimeError("The selected version could not start."))
                else:
                    self._complete_plugin_update(plugin)
            else:
                update.timeout = GLib.timeout_add(PLUGIN_UPDATE_TIMEOUT_MS, self._plugin_update_timed_out, plugin)

    def _plugin_update_timed_out(self, plugin):
        plugin.update.timeout = None
        self._rollback_plugin_update(plugin, RuntimeError("The selected version did not connect in time."))
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _stop_update_timeout(update):
        if update.timeout is not None:
            GLib.source_remove(update.timeout)
            update.timeout = None

    def _rollback_plugin_update(self, plugin, failure):
        update = plugin.update
        self._stop_update_timeout(update)
        update.failure = failure
        self._begin_restart(plugin)

    def _restore_plugin_update(self, plugin, update):
        try:
            exchange_plugin_directories(update.package.plugin.root, plugin.root)
        except OSError as error:
            # Keep the previous package available for recovery if the directory becomes inaccessible.
            self._complete_plugin_update(plugin, RuntimeError(
                f"{update.failure} Could not restore the previous package at {update.package.plugin.root}. {error}"),
                keep_package=True)
            return
        previous = update.previous
        self._use_plugin_package(plugin, previous)
        self._sync_views()
        if update.resume:
            self._start(plugin)
        self._complete_plugin_update(plugin, RuntimeError(f"{update.failure} Restored version {previous.version}."))

    def _complete_plugin_update(self, plugin, error=None, *, keep_package=False):
        update, plugin.update = plugin.update, None
        self._stop_update_timeout(update)
        if error is not None:
            plugin.log.add("Streamlux", str(error))
        if keep_package:
            update.package.preserve()
        else:
            update.package.close()
        self.plugin_changed(plugin)
        update.complete(error)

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
        slot = self._slot(group, address)
        return bool(slot and inspector_entry(slot.plugin, slot.binding.value))

    def open_inspector(self, group, address):
        slot = self._slot(group, address)
        path = inspector_entry(slot.plugin, slot.binding.value) if slot else None
        if path is None:
            raise ValueError("This plugin action has no bundled settings page")
        if slot.plugin.update is not None:
            raise ValueError("Wait for the plugin update to finish")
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
        if self._slots.get((slot.view, slot.address)) is not slot:
            self.close_inspector()
            return

        event = body.get("event")
        payload = body.get("payload")
        request_id = body.get("id")
        if event == "openUrl":
            self._open_browser(plugin, payload)
        elif event == "getGlobalSettings":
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
                self.notify_settings(slot.binding, include_inspector=False)
            elif event == "getResources":
                session.send(self._action_message(slot, "didReceiveResources", request_id=request_id))
            elif event == "setResources" and isinstance(payload, dict):
                try:
                    self._set_resources(slot, payload, inspector=True)
                except (OSError, ValueError) as error:
                    self.report(f"Plugin files could not be saved. {error}", True)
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

    def resource_paths(self, binding):
        names = {}
        for key, reference in binding.resources.items():
            try:
                path = resource_path(self.resources, reference)
                if path.is_file():
                    names[key] = str(path)
            except (OSError, ValueError):
                continue
        return names

    def attached_path(self, binding, reference):
        if not Path(reference).is_absolute():
            return None
        return Path(reference) if reference in self.resource_paths(binding).values() else None

    def notify_resources(self, binding, *, notify_plugin=True):
        for slot in self._slots.values():
            if slot.binding is binding:
                if notify_plugin:
                    self._emit(slot, "didReceiveResources")
                if self.inspector and self.inspector.slot is slot:
                    self.inspector.send(self._action_message(slot, "didReceiveResources"))

    def notify_settings(self, binding, *, origin=None, include_inspector=True):
        for slot in self._slots.values():
            if slot.binding is binding:
                if slot is not origin:
                    self._emit(slot, "didReceiveSettings")
                if include_inspector and self.inspector and self.inspector.slot is slot:
                    self.inspector.send(self._action_message(slot, "didReceiveSettings"))

    def notify_title_changed(self, binding, *, text_changed, state=None):
        redraw = False
        for slot in self._slots.values():
            if slot.binding is not binding or not slot.user_title_enabled:
                continue
            if len(slot.defaults) == 1 and state not in (None, binding.plugin_initial_state):
                continue
            target = state if len(slot.defaults) == 2 else None
            if text_changed and not slot.prefers_saved_face:
                for (face_state, _), face in slot.faces.items():
                    if target in (None, face_state):
                        redraw |= face.title is not None
                        face.title = None
                if slot.controller == "Encoder" and slot.layout is not None and target in (None, slot.state):
                    self._show_feedback(slot, slot.layout.with_feedback({"title": self._dial_title(slot)}), force=True)
            self._send_title_parameters(slot, target)
        if redraw:
            self.redraw()

    def _send_title_parameters(self, slot, state=None):
        index = slot.state if state is None else state
        saved = slot.saved_face(index)
        style = slot.title_style(index) or TitleStyle()
        override = slot.faces.get((index, False))
        title = slot.default_title(index)
        if override is not None and override.title is not None and not (slot.prefers_saved_face and saved.title):
            title = override.title
        packet = self._action_message(
            slot, "titleParametersDidChange", title=title, state=index,
            titleParameters={"fontFamily": style.family or "DejaVu Sans", "fontSize": style.size or 12,
                             "fontStyle": style.font_style or "Regular", "fontUnderline": bool(style.underline),
                             "showTitle": slot.show_title(index),
                             "titleAlignment": style.position or "bottom", "titleColor": style.color or "#ffffff"},
        )
        packet["payload"].pop("isInMultiAction")
        if len(self.state_names(slot.binding.value)) < 2:
            packet["payload"].pop("state")
        if self._send(slot.plugin, packet):
            slot.title_change_pending.discard(state)
        else:
            slot.title_change_pending.add(state)

    def _set_resources(self, slot, payload, *, inspector):
        paths = resource_map(payload, lambda value: isinstance(value, str) and bool(value))
        managed = set(self.resource_paths(slot.binding).values()) if inspector else set()
        remaining = ACTION_RESOURCE_LIMIT
        files = {}
        for key, reference in paths.items():
            path = Path(reference)
            name = path.name
            if not path.is_absolute() or (inspector and str(path.resolve()) not in managed):
                path = plugin_path(slot.plugin.root, reference)
            data = read_resource(path, min(RESOURCE_LIMIT, remaining))
            files[key] = name, data
            remaining -= len(data)
        updated = {key: store_resource(self.resources, name, data) for key, (name, data) in files.items()}
        before = slot.binding.resources
        if before == updated:
            return
        slot.binding.resources = updated
        if self.save() is False:
            slot.binding.resources = before
            return
        self.notify_resources(slot.binding, notify_plugin=inspector)

    @staticmethod
    def device_type(layout):
        name = (layout.model_name or layout.name).lower()
        if layout.infobar:
            return 9
        return next((value for model, value in (("plus xl", 13), ("+ xl", 13), ("studio", 10),
                                                ("galleon", 12), ("pedal", 5), ("mobile", 3), ("scuf", 8),
                                                ("gkeys", 4), ("voyager", 6), ("virtual stream deck", 11),
                                                ("mini", 1), ("xl", 2)) if model in name),
                    7 if layout.dials else 0)

    @classmethod
    def _device_info(cls, device, layout):
        return {"id": device, "name": layout.name, "type": cls.device_type(layout),
                "size": {"columns": layout.columns, "rows": layout.rows + layout.key_row_offset}}

    def _exited(self, process, result, plugin):
        process.wait_finish(result)
        if output := self._process_outputs.get(process):
            output.process_exited()
        if process.get_if_exited():
            plugin.log.add("Streamlux", f"Process exited with status {process.get_exit_status()}")
        elif process.get_if_signaled():
            plugin.log.add("Streamlux", f"Process ended on signal {process.get_term_sig()}")
        if plugin.process is process:
            plugin.process = None
            plugin.token = ""
            if plugin.restarting:
                self._finish_restart(plugin)
                return
            if plugin.update is not None:
                self._rollback_plugin_update(plugin, RuntimeError("The selected version exited before connecting."))
                return
            self._clear_pending_input(plugin)
            self._clear_pending_links(plugin)
            if not self._disconnect(plugin):
                self.plugin_changed(plugin)
            self.report(f"{plugin.root.stem} stopped", True)

    def _disconnect(self, plugin):
        if socket := plugin.socket:
            self._closed(socket)
            if socket.get_state() == Soup.WebsocketState.OPEN:
                socket.close(Soup.WebsocketCloseCode.GOING_AWAY, None)
            return True
        return False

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
        for plugin in self.installed.values():
            if plugin.socket is connection:
                plugin.socket = None
                self.application_monitor.unsubscribe(plugin.identity)
                redraw = False
                for slot in self._slots.values():
                    if slot.plugin is plugin:
                        slot.pressed_by.clear()
                        if self._clear_action_status(slot):
                            redraw = True
                        if slot.dial_descriptions is not None:
                            slot.dial_descriptions = None
                            redraw = True
                        if slot.layout is not None:
                            slot.layout = slot.frame = slot.hardware_frame = None
                            redraw = True
                if redraw:
                    self.redraw_feedback()
                self.plugin_changed(plugin)
                break

    def _message(self, connection, encoding, data):
        if encoding != Soup.WebsocketDataType.TEXT:
            return
        try:
            body = json.loads(bytes(data.get_data()))
            if not isinstance(body, dict):
                return
            plugin = next((p for p in self.installed.values() if p.socket is connection), None)
            event = body.get("event")
            if plugin is None:
                token = body.get("uuid", "")
                plugin = next((p for p in self.installed.values() if p.token and p.token == token), None)
                if event == "registerPlugin" and plugin and not plugin.socket:
                    plugin.socket = connection
                    plugin.log.add("Streamlux", "Plugin connected")
                    self._sync_devices(plugin)
                    for slot in self._slots.values():
                        if slot.plugin is plugin:
                            self._initialize_feedback(slot)
                            self._emit(slot, "willAppear")
                            for state in tuple(slot.title_change_pending):
                                self._send_title_parameters(slot, state)
                    if self.inspector and self.inspector.slot.plugin is plugin and self.inspector.socket:
                        self._emit(self.inspector.slot, "propertyInspectorDidAppear")
                    self.application_monitor.subscribe(plugin.identity, plugin.monitored_applications,
                                                       lambda packet: self._send(plugin, packet))
                    self.plugin_changed(plugin)
                    self._deliver_pending_links(plugin)
                    self._deliver_pending_input(plugin)
                    if plugin.update is not None:
                        self._complete_plugin_update(plugin)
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
            if event == "openUrl":
                self._open_browser(plugin, payload)
                return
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
                plugin.log.add("SDK", payload.get("message"), version=plugin.version)
                return
            if event == "switchToProfile" and self.switch_profile is not None:
                device = body.get("device")
                if isinstance(device, str) and device in self.devices and device in plugin.devices:
                    name, page = payload.get("profile"), payload.get("page")
                    if name is not None and (not isinstance(name, str) or not name):
                        raise ValueError("Expected the bundled profile name")
                    if page is not None and (type(page) is not int or page < 0):
                        raise ValueError("Expected a zero-based profile page number")
                    self.switch_profile(plugin, name, page, device)
                return

            context = body.get("context")
            slot = next((s for s in self._slots.values() if s.context == context and s.plugin is plugin), None)
            if not slot:
                return
            if event == "getSettings":
                self._emit(slot, "didReceiveSettings", request_id=body.get("id"))
            elif event == "getResources":
                self._emit(slot, "didReceiveResources", request_id=body.get("id"))
            elif event == "setResources" and isinstance(body.get("payload"), dict):
                self._set_resources(slot, payload, inspector=False)
            elif event == "setSettings":
                slot.binding.settings = payload
                self.save()
                self.notify_settings(slot.binding, origin=slot)
            elif event in {"setTitle", "setImage"}:
                self._set_face(slot, "title" if event == "setTitle" else "image", payload)
            elif event == "setState":
                self._set_state(slot, payload.get("state"))
            elif slot.controller == "Encoder" and event == "setTriggerDescription":
                descriptions = trigger_descriptions(payload) if payload else None
                if slot.dial_descriptions != descriptions:
                    slot.dial_descriptions = descriptions
                    self.redraw_feedback()
            elif slot.controller in {"Encoder", "Neo"} and event in {"setFeedbackLayout", "setFeedback"}:
                self._feedback(slot, event, payload)
            elif event in {"showAlert", "showOk"}:
                self._show_action_status(slot, ActionStatus.ALERT if event == "showAlert" else ActionStatus.OK)
        except (GLib.Error, KeyError, OSError, TypeError, ValueError, binascii.Error,
                Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
            self.report(f"Plugin message could not be applied. {error}", True)

    def _show_action_status(self, slot, status):
        if slot.address[0] in {"keys", "dials"}:
            previous = slot.status
            self._clear_action_status(slot)
            slot.status = status
            slot.status_time = GLib.get_monotonic_time()
            slot.status_source = GLib.timeout_add(ACTION_STATUS_MS, self._expire_action_status, slot)
            if previous != status or slot.address[0] == "dials":
                self.redraw_feedback()
        alert = status is ActionStatus.ALERT
        self.report(f"{slot.binding.title or slot.binding.value} "
                    f"{'reported an error' if alert else 'completed'}", alert)

    def _expire_action_status(self, slot):
        slot.status_source = None
        slot.status = None
        self.redraw_feedback()
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _clear_action_status(slot):
        if slot.status_source is None:
            return False
        GLib.source_remove(slot.status_source)
        slot.status_source = None
        slot.status = None
        return True

    def key_status(self, address, binding, *, view=None):
        slot = self._slot("keys", address, view)
        return slot.status if slot and slot.binding is binding else None

    def dial_status(self, page, index, *, view=None):
        active = []
        for mode in DIAL_MODES:
            slot = self._slot("dials", f"{index}:{mode}", view)
            if slot and slot.status and slot.binding is page.dial_binding(index, mode):
                active.append(slot)
        latest = max(active, key=lambda slot: slot.status_time, default=None)
        return latest.status if latest else None

    def encoder_options(self, slot):
        options = slot.plugin.actions[slot.binding.value].get("Encoder")
        return options if slot.controller == "Encoder" and isinstance(options, dict) else {}

    def is_active_encoder(self, address, binding, *, view=None):
        slot = self._slot("dials", address, view)
        return bool(slot and slot.binding is binding and slot.controller == "Encoder")

    def dial_trigger_descriptions(self, address, binding, *, view=None):
        if (binding is None or binding.kind != "plugin" or binding.dial_keypad
                or not self.supports("dials", binding.value)):
            return {}
        slot = self._slot("dials", address, view)
        if slot and slot.binding is binding:
            if slot.controller != "Encoder":
                return {}
            if slot.dial_descriptions is not None:
                return slot.dial_descriptions
        options = self.actions[binding.value].actions[binding.value].get("Encoder")
        return trigger_descriptions(options.get("TriggerDescription"), manifest=True) if isinstance(options, dict) else {}

    def _set_state(self, slot, state):
        if type(state) is not int or not 0 <= state < len(slot.defaults) or state == slot.state:
            return
        slot.state = state
        if slot.address[0] != "multi":
            # The binding can outlive its SDK context when its page is hidden.
            key = id(slot.binding)
            if key not in self._action_states:
                states = self._action_states
                states[key] = (ref(slot.binding, lambda _: states.pop(key, None)), {})
            self._action_states[key][1][slot.view] = state
        self._redraw_face(slot)

    def _set_face(self, slot, field, payload):
        state = payload.get("state")
        target = payload.get("target", 0)
        if type(target) is not int or target not in {0, 1, 2}:
            raise ValueError("Invalid plugin feedback target")
        states = range(len(slot.defaults))
        if state is not None:
            if type(state) is not int or state not in {0, 1}:
                raise ValueError("Invalid plugin feedback state")
            if len(slot.defaults) > 1:
                states = (state,)
        value = payload.get(field)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"Expected a plugin {field}")
        if field == "image":
            value = self._image(slot, value)
        elif value is not None:
            value = value[:120]
        surfaces = (False, True) if target == 0 else (target == 1,)
        for index in states:
            for hardware in surfaces:
                face = slot.faces.setdefault((index, hardware), FeedbackFace())
                setattr(face, field, value)
        if slot.state in states:
            self._redraw_face(slot)

    def _redraw_face(self, slot):
        if slot.controller == "Encoder" and slot.layout is not None:
            self._show_feedback(slot, slot.layout, force=True)
        self.redraw()

    @staticmethod
    def _dial_title(slot):
        if not slot.show_title(slot.state):
            return ""
        return slot.default_title(slot.state) or slot.plugin.actions[slot.binding.value].get("Name") or ""

    def _load_feedback(self, slot, reference):
        options = self.encoder_options(slot)
        if slot.controller == "Encoder" and reference in ENCODER_PRESETS:
            source = encoder_preset(reference)
        else:
            path = plugin_path(slot.plugin.root, reference)
            with path.open("rb") as handle:
                data = handle.read(MAX_LAYOUT_SIZE + 1)
            if len(data) > MAX_LAYOUT_SIZE:
                raise ValueError("Feedback layout exceeds the size limit")
            source = json.loads(data)
        layout = FeedbackLayout(source, slot.controller)
        if slot.controller == "Encoder":
            defaults = {}
            icon = options.get("Icon")
            if (isinstance(icon, str) and icon and layout.items.get("icon", {}).get("type") == "pixmap"
                    and "value" not in layout.items["icon"] and image_path(slot.plugin.root, icon).is_file()):
                defaults["icon"] = icon
            layout = layout.with_feedback(defaults)
        return layout

    def _initialize_feedback(self, slot):
        reference = self.encoder_options(slot).get("layout")
        if isinstance(reference, str) and reference and slot.layout is None:
            try:
                self._show_feedback(slot, self._load_feedback(slot, reference))
            except (GLib.Error, OSError, TypeError, ValueError, binascii.Error,
                    Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
                self.report(f"Plugin layout could not be loaded. {error}", True)

    def _feedback(self, slot, event, payload):
        cleared_override = False
        if event == "setFeedbackLayout":
            reference = payload.get("layout")
            if not isinstance(reference, str) or not reference:
                raise ValueError("Expected a feedback layout ID or file")
            layout = self._load_feedback(slot, reference)
        elif slot.layout is not None:
            if slot.controller == "Encoder":
                for (state, _), face in slot.faces.items():
                    if state != slot.state:
                        continue
                    if "title" in payload and face.title is not None:
                        face.title = None
                        cleared_override = True
                    if "icon" in payload and face.image is not None:
                        face.image = None
                        cleared_override = True
            layout = slot.layout.with_feedback(payload)
        elif slot.controller == "Encoder":
            layout = self._load_feedback(slot, "$X1").with_feedback(payload)
        else:
            return
        self._show_feedback(slot, layout, force=cleared_override)

    def _show_feedback(self, slot, layout, *, force=False):
        if not force and layout is slot.layout:
            return
        background = self.encoder_options(slot).get("background")
        if not isinstance(background, str) or not background or not image_path(slot.plugin.root, background).is_file():
            background = None
        load_pixmap = cached_file_pixmap if slot.cache_images else file_pixmap
        def render(face):
            def pixmap(value, size):
                if face.image and value == face.image:
                    return file_pixmap(Path(self.images.name), Path(value).name, size)
                attached = self.attached_path(slot.binding, value)
                if attached is not None:
                    return load_pixmap(self.resources, str(attached), size)
                return feedback_pixmap(slot.plugin, value, size, load_pixmap)

            overlay = {}
            if slot.controller == "Encoder":
                item = layout.items.get("title", {})
                if item.get("type") == "text":
                    if face.title is not None:
                        overlay["title"] = face.title if slot.show_title(slot.state) else ""
                    elif "value" not in item:
                        overlay["title"] = self._dial_title(slot)
                if face.image and layout.items.get("icon", {}).get("type") == "pixmap":
                    overlay["icon"] = face.image
            return layout.with_feedback(overlay).render(pixmap, background=background)

        software, hardware = slot.face(), slot.face(hardware=True)
        frame = render(software)
        hardware_frame = frame if software == hardware else render(hardware)
        slot.layout = layout
        if (frame, hardware_frame) != (slot.frame, slot.hardware_frame):
            slot.frame, slot.hardware_frame = frame, hardware_frame
            self.redraw_feedback()

    def _image(self, slot, image):
        if not image or not isinstance(image, str):
            return None
        attached = self.attached_path(slot.binding, image)
        if attached:
            data = read_resource(attached, MAX_IMAGE)
        else:
            data, svg = self._image_data(slot.plugin, image)
            if svg:
                pixels = decode_image(data, (512, 512), svg=True)
                with BytesIO() as output:
                    pixels.save(output, format="PNG")
                    data = output.getvalue()
        return self._save_feedback_image(data)

    def _save_feedback_image(self, data):
        directory = Path(self.images.name)
        filename = store_image(directory, data, animate=False)
        image = self._image_files.get(filename)
        if image is None:
            path = directory / filename
            image = FeedbackImage(str(path))
            image.size = path.stat().st_size
            finalize(image, path.unlink, missing_ok=True)
            self._image_files[filename] = image
        return image

    @staticmethod
    def _image_data(plugin, image):
        if image.lstrip().startswith("<svg"):
            data, svg = image.encode(), True
        elif image.startswith("data:"):
            if not re.match(r"^data:image/(png|jpeg|webp|gif|bmp|svg\+xml);base64,", image):
                raise ValueError("Plugin images must use PNG, JPEG, WebP, GIF, BMP or SVG")
            svg = image.startswith("data:image/svg+xml;")
            data = base64.b64decode(image.split(",", 1)[1], validate=True)
        else:
            file = image_path(plugin.root, image)
            svg = file.suffix.casefold() == ".svg"
            with file.open("rb") as handle:
                data = handle.read(MAX_IMAGE + 1)
        if len(data) > MAX_IMAGE:
            raise ValueError("Images must be at most 8 MB")
        return data, svg

    @staticmethod
    def _send(plugin, body):
        if plugin.connected:
            plugin.socket.send_text(json.dumps(body))
            return True
        return False

    def _open_browser(self, plugin, payload):
        url = payload.get("url") if isinstance(payload, dict) else None
        message = f"{plugin.name} could not open a browser link"
        try:
            url = website_url(url if isinstance(url, str) else "", scheme=None)
            if not GLib.Uri.parse(url, GLib.UriFlags.ENCODED).get_host():
                raise ValueError
        except (ValueError, GLib.Error):
            self.report(f"{message}. Expected an HTTP or HTTPS address.", True)
            return

        def finished(_, result, _data):
            try:
                Gio.AppInfo.launch_default_for_uri_finish(result)
            except GLib.Error:
                if not self.browser_launches.is_cancelled():
                    self.report(message, True)

        Gio.AppInfo.launch_default_for_uri_async(url, None, self.browser_launches, finished, None)

    def receive_deep_link(self, url):
        identity, relative, passive = plugin_link(url)
        plugin = self.installed.get(identity)
        if plugin is None:
            raise ValueError("No installed plugin matches this Stream Deck link")
        if plugin.restarting or plugin.update is not None:
            raise ValueError(f"Wait for {plugin.name} to finish restarting before opening its link")
        if not self._send_deep_link(plugin, relative):
            if len(plugin.pending_links) >= DEEP_LINK_LIMIT:
                raise ValueError(f"{plugin.name} is already waiting for too many browser callbacks")
            self._start(plugin)
            if plugin.process is None:
                raise ValueError(f"Could not start {plugin.name} to deliver its browser callback")
            if plugin.link_timeout is None:
                plugin.link_timeout = GLib.timeout_add(DEEP_LINK_TIMEOUT_MS, self._expire_pending_links, plugin)
            plugin.pending_links.append(relative)
        return passive

    def _send_deep_link(self, plugin, url):
        return self._send(plugin, {"event": "didReceiveDeepLink", "payload": {"url": url}})

    def _deliver_pending_links(self, plugin):
        pending = tuple(plugin.pending_links)
        self._clear_pending_links(plugin)
        for url in pending:
            self._send_deep_link(plugin, url)

    @staticmethod
    def _clear_pending_links(plugin):
        if plugin.link_timeout is not None:
            GLib.source_remove(plugin.link_timeout)
            plugin.link_timeout = None
        plugin.pending_links.clear()

    def _expire_pending_links(self, plugin):
        plugin.link_timeout = None
        self._clear_pending_links(plugin)
        self.report(f"{plugin.name} did not connect in time to receive its browser callbacks", True)
        return GLib.SOURCE_REMOVE

    def _action_message(self, slot, event, *, request_id=None, **extra):
        group, address = slot.address
        payload = {"settings": slot.binding.settings, "controller": slot.controller,
                   "isInMultiAction": group == "multi", "resources": self.resource_paths(slot.binding),
                   "state": slot.state, **extra}
        if group == "multi":
            if event in {"keyDown", "keyUp"}:
                payload["userDesiredState"] = slot.binding.multi_state if len(self.state_names(slot.binding.value)) > 1 else 0
        else:
            head = address.partition(":")[0]
            x, y = map(int, head.split(",")) if group in {"keys", "infobar", "gestures"} else (int(head), 0)
            payload["coordinates"] = {"column": x, "row": y}
        body = {"event": event, "action": slot.binding.value, "context": slot.context,
                "device": slot.device, "payload": payload}
        if request_id is not None:
            body["id"] = request_id
        return body

    def _emit(self, slot, event, **options):
        self._send(slot.plugin, self._action_message(slot, event, **options))

    def _release(self, slot):
        if slot.pressed_by:
            slot.pressed_by.clear()
            self._emit(slot, "keyUp" if slot.controller == "Keypad" else "dialUp")

    def release_buttons(self):
        self.cancel_pending_input()
        for slot in self._slots.values():
            self._release(slot)

    def release_input_source(self, source, *, view=None):
        for plugin in self.installed.values():
            self._filter_pending_input(plugin, lambda pending: pending.source is source
                                       and (view is None or pending.slot.view == view))
        for slot in self._slots.values():
            if source in slot.pressed_by and (view is None or slot.view == view):
                event = "keyUp" if slot.controller == "Keypad" else "dialUp"
                self._deliver_input(slot, event, source, False, None)

    def visible_contexts(self):
        return {slot.context for address, slot in self._slots.items() if address in self._visible and slot.plugin.connected}

    def system_did_wake(self, previous_contexts):
        for address, slot in self._slots.items():
            if address in self._visible and slot.context in previous_contexts:
                self._emit(slot, "willAppear")
        for plugin in self.installed.values():
            self._send(plugin, {"event": "systemDidWakeUp"})

    def _retire(self, slot):
        self._filter_pending_input(slot.plugin, lambda pending: pending.slot is slot)
        self._release(slot)
        self._emit(slot, "willDisappear")
        slot.faces.clear()
        slot.dial_descriptions = None
        self._clear_action_status(slot)

    def _remember_images(self, slot):
        if slot.address[0] == "multi" or not slot.cache_images:
            return
        images = {state: face.image for state, face in slot.faces.items() if face.image is not None}
        if not images:
            return
        cache = self._inactive_images
        key = slot.image_cache_key
        size = sum(image.size for image in set(images.values()))
        cache[key] = InactiveImages(ref(slot.binding, lambda _: cache.pop(key, None)), images, size)
        cache.move_to_end(key)
        total = sum(entry.size for entry in cache.values())
        while total > INACTIVE_IMAGE_CACHE_BYTES:
            _, entry = cache.popitem(last=False)
            total -= entry.size

    def _sync_devices(self, plugin):
        if not plugin.connected:
            return
        for name, grid in plugin.devices.items():
            if self.devices.get(name) != grid:
                self._send(plugin, {"event": "deviceDidDisconnect", "device": name})
        for name, grid in self.devices.items():
            if plugin.devices.get(name) != grid:
                self._send(plugin, {"event": "deviceDidConnect", "device": name,
                                    "deviceInfo": self._device_info(name, grid)})
        plugin.devices = self.devices

    def visible_actions(self, page, devices):
        visible = {}
        infobar = page.infobar
        if infobar and infobar.kind == "plugin" and self.supports("infobar", infobar.value):
            target = next((name for name, grid in devices.items() if grid.infobar), None)
            if target is not None:
                visible["infobar", INFOBAR_ADDRESS] = (infobar, "Neo", target)
        for group, bindings in (("keys", page.keys), ("dials", page.visible_dials())):
            for address, binding in bindings.items():
                multi = binding.kind in MULTI_ACTION_KINDS
                if not multi and binding.kind != "plugin" and (group != "keys" or binding.kind != "key_gestures"):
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
                    stack = page.dial_stacks.get(index)
                    keypad = binding.dial_keypad or (stack is not None and stack.wheel)
                    if (mode not in {"press", "cw", "ccw"} or mode != "press" and not (keypad or multi)
                            or not index.isdecimal() or len(index) > 2):
                        continue
                    target = next((name for name, grid in devices.items() if int(index) < grid.dials), None)
                if target is None:
                    continue
                if multi:
                    visible.update(self.multi_actions(binding.walk(), target))
                elif binding.kind == "key_gestures":
                    for index, step in enumerate(binding.steps):
                        if step.kind == "plugin" and self.supports("gestures", step.value):
                            visible["gestures", f"{address}:{index}"] = (step, "Keypad", target)
                elif self.supports("keys" if keypad else "dials", binding.value):
                    visible[group, address] = (binding, "Keypad" if keypad else "Encoder", target)

        return visible

    def multi_actions(self, steps, target):
        return {("multi", str(id(step))): (step, "Keypad", target) for step in steps
                if step.kind == "plugin" and self.supports("multi", step.value)}

    def sync(self, page, device, layout, *, controls=None, additional=()):
        self.selected_device = device
        self._views = ((device, page, layout), *additional)
        self._controls = controls
        self._sync_views()

    def _sync_views(self):
        devices = {}
        visible = {}
        for view, active_page, grid in self._views:
            surfaces = {view: grid}
            if self._controls is not None and view == self.selected_device:
                surfaces["streamlux-controls"] = self._controls
            devices.update(surfaces)
            visible.update({(view, address): assignment
                            for address, assignment in self.visible_actions(active_page, surfaces).items()})
        self._visible = visible
        self.sync_slots(devices)

    def set_running_actions(self, running):
        self._running = running
        self.sync_slots(self.devices)

    def sync_slots(self, devices):
        visible = self._visible.copy()
        for view, steps in self._running:
            if view in devices:
                for address, assignment in self.multi_actions(steps, view).items():
                    existing = self._slots.get((view, address))
                    if existing is not None and existing.device in devices:
                        assignment = (existing.binding, existing.controller, existing.device)
                    visible.setdefault((view, address), assignment)
        for address, previous in list(self._slots.items()):
            binding, controller, target = visible.get(address, (None, None, None))
            if (binding is not previous.binding or controller != previous.controller or target != previous.device
                    or devices.get(target) != self.devices.get(previous.device)):
                if self.inspector and self.inspector.slot is previous:
                    self.close_inspector()
                self._remember_images(previous)
                self._retire(previous)
                del self._slots[address]
        if self.devices != devices:
            self.devices = devices
            for plugin in self.installed.values():
                self._sync_devices(plugin)
        for (view, address), (binding, controller, target) in visible.items():
            if (view, address) in self._slots:
                continue
            plugin = self.actions[binding.value]
            slot = Slot(address, binding, plugin, controller, target, view, defaults=self.default_faces(plugin, binding.value),
                        user_title_enabled=self.user_title_enabled(binding.value))
            cached = self._inactive_images.pop(slot.image_cache_key, None)
            if cached is not None and cached.binding() is binding:
                slot.faces.update({state: FeedbackFace(image=image) for state, image in cached.images.items()
                                   if state[0] < len(slot.defaults)})
            if len(slot.defaults) == 2 and address[0] != "multi":
                slot.state = binding.plugin_initial_state
                if saved := self._action_states.get(id(binding)):
                    slot.state = saved[1].get(view, slot.state)
            self._slots[view, address] = slot
            if plugin.socket:
                self._initialize_feedback(slot)
                self._emit(slot, "willAppear")
            elif not plugin.process:
                self._start(plugin)

    def display(self, group, address, binding, *, view=None, hardware=False):
        if binding.kind == "plugin" and binding.value not in self.actions:
            return replace(binding, kind="unavailable", title=binding.title or "Plugin unavailable",
                           image="", show_title=True)
        slot = self._slot(group, address, view)
        if not slot or slot.binding is not binding:
            if binding.kind == "plugin" and not self.user_title_enabled(binding.value):
                defaults = self.default_faces(self.actions[binding.value], binding.value)
                default = defaults[min(binding.plugin_initial_state, len(defaults) - 1)]
                return replace(binding, title=default.title or "", show_title=default.show_title,
                               title_style=default.title_style, image=binding.image or default.image or "")
            return binding
        face, default = slot.face(hardware), slot.defaults[slot.state]
        saved = slot.saved_face()
        title, image = face.title, face.image or saved.image
        if slot.prefers_saved_face:
            if slot.user_title_enabled:
                title = saved.title or title
            image = saved.image or image
        return replace(binding, title=title if title is not None else slot.default_title(slot.state),
                       image=image or default.image or "", title_style=slot.title_style(slot.state),
                       show_title=slot.show_title(slot.state) and title != "")

    def feedback_frame(self, group, address, binding, *, view=None, hardware=False):
        slot = self._slot(group, address, view)
        if slot and slot.binding is binding:
            return slot.hardware_frame if hardware else slot.frame
        return None

    @staticmethod
    def _stop_input_timeout(plugin):
        if plugin.input_timeout is not None:
            GLib.source_remove(plugin.input_timeout)
            plugin.input_timeout = None

    def _clear_pending_input(self, plugin):
        self._stop_input_timeout(plugin)
        plugin.pending_inputs.clear()

    def _filter_pending_input(self, plugin, matches):
        if plugin.pending_inputs:
            plugin.pending_inputs = deque(pending for pending in plugin.pending_inputs if not matches(pending))
            if not plugin.pending_inputs:
                self._stop_input_timeout(plugin)

    def cancel_pending_input(self, *, view=None, source=None):
        for plugin in self.installed.values():
            self._filter_pending_input(plugin, lambda pending: (view is None or pending.slot.view == view)
                                       and (source is None or pending.source is source))

    def _expire_input(self, plugin):
        plugin.input_timeout = None
        plugin.pending_inputs.clear()
        self._report_input_timeout(plugin)
        return GLib.SOURCE_REMOVE

    def _report_input_timeout(self, plugin):
        self.report(f"{plugin.root.stem} did not connect in time to receive input", True)

    def _queue_input(self, slot, source, deliver):
        plugin = slot.plugin
        if not plugin.process:
            self._start(plugin)
        if not plugin.process:
            return
        now = GLib.get_monotonic_time()
        if plugin.pending_inputs and now >= plugin.input_deadline:
            self._clear_pending_input(plugin)
            self._report_input_timeout(plugin)
        if len(plugin.pending_inputs) == STARTUP_INPUT_LIMIT:
            self._clear_pending_input(plugin)
            self.report(f"{plugin.root.stem} received too much input while connecting", True)
            return
        if plugin.input_timeout is None:
            plugin.input_timeout = GLib.timeout_add(STARTUP_INPUT_TIMEOUT_MS, self._expire_input, plugin)
            plugin.input_deadline = now + STARTUP_INPUT_TIMEOUT_MS * 1000
        plugin.pending_inputs.append(PendingInput(slot, source, deliver))

    def _deliver_pending_input(self, plugin):
        self._stop_input_timeout(plugin)
        try:
            if plugin.pending_inputs and GLib.get_monotonic_time() >= plugin.input_deadline:
                self._report_input_timeout(plugin)
                return
            while plugin.pending_inputs and plugin.connected:
                pending = plugin.pending_inputs.popleft()
                slot = pending.slot
                if self._slots.get((slot.view, slot.address)) is slot:
                    pending.deliver()
        finally:
            plugin.pending_inputs.clear()

    def _deliver_input(self, slot, event, source, notify, completion_binding, **data):
        down = event in {"keyDown", "dialDown"}
        up = event in {"keyUp", "dialUp"}
        if (down and source in slot.pressed_by) or (up and source not in slot.pressed_by):
            return
        if down:
            slot.pressed_by.add(source)
            if len(slot.pressed_by) > 1:
                return
        elif up:
            slot.pressed_by.remove(source)
            if slot.pressed_by:
                return
        if event == "dialRotate":
            data.setdefault("pressed", source in slot.pressed_by)
        if (event == "keyDown" and slot.controller == "Keypad" and slot.address[0] != "multi"
                and len(slot.defaults) == 2
                and slot.plugin.actions[slot.binding.value].get("DisableAutomaticStates") is not True):
            self._set_state(slot, 1 - slot.state)
        self._emit(slot, event, **data)
        if notify and self.action_used is not None and (up or event in {"dialRotate", "touchTap"}):
            self.action_used(slot.view, completion_binding or slot.binding, source)

    def event(self, group, address, event, *, source=None, view=None, notify=True, completion_binding=None, **data):
        if not (slot := self._slot(group, address, view)) or slot.controller == "Neo":
            return False
        if group == "dials" and slot.controller == "Keypad":
            if event in {"dialRotate", "touchTap"}:
                return False
            event = {"dialDown": "keyDown", "dialUp": "keyUp"}.get(event, event)
        if slot.plugin.connected:
            self._deliver_input(slot, event, source, notify, completion_binding, **data)
        elif event not in {"keyUp", "dialUp"} or slot.plugin.pending_inputs:
            self._queue_input(slot, source, partial(self._deliver_input, slot, event, source, notify,
                                                    completion_binding, **data))
        return True

    def tap(self, group, address, *, view=None, source=None, notify=True, count=1, keypad_only=False,
            completion_binding=None):
        if (not (slot := self._slot(group, address, view)) or slot.controller == "Neo"
                or keypad_only and slot.controller != "Keypad"):
            return False
        if slot.plugin.connected:
            self._deliver_tap(slot, source, notify, count, completion_binding)
        else:
            self._queue_input(slot, source, partial(self._deliver_tap, slot, source, notify, count, completion_binding))
        return True

    def _deliver_tap(self, slot, source, notify, count, completion_binding):
        if not slot.pressed_by:
            prefix = "key" if slot.controller == "Keypad" else "dial"
            for index in range(count):
                self._deliver_input(slot, prefix + "Down", source, False, None)
                if source not in slot.pressed_by:
                    break
                self._deliver_input(slot, prefix + "Up", source, notify and index == count - 1, completion_binding)

    def has_pressed_actions(self, view):
        return any(slot.view == view and slot.pressed_by for slot in self._slots.values())

    def has_unfinished_input(self, source):
        return (any(source in slot.pressed_by for slot in self._slots.values())
                or any(item.source is source for plugin in self.installed.values() for item in plugin.pending_inputs))

    def multi_step(self, binding, view, retry):
        address = str(id(binding))
        slot = self._slot("multi", address, view)
        if slot is None:
            raise ValueError(f"{binding.title or binding.value} is unavailable in this sequence. "
                             "Install a keypad plugin that supports Multi Actions.")
        if not slot.plugin.process and not retry:
            self._start(slot.plugin)
        if not slot.plugin.process:
            raise ValueError(f"{binding.title or binding.value} could not start its plugin")
        if not slot.plugin.connected:
            return False
        return self.tap("multi", address, view=view, notify=False)

    def close(self):
        self.application_monitor.close()
        self.browser_launches.cancel()
        self.close_inspector()
        for output in tuple(self._process_outputs.values()):
            output.close()
        for slot in self._slots.values():
            self._retire(slot)
        for connection in tuple(self.connections):
            if connection.get_state() == Soup.WebsocketState.OPEN:
                connection.close(Soup.WebsocketCloseCode.GOING_AWAY, None)
        for plugin in self.installed.values():
            self._clear_pending_links(plugin)
            if plugin.process:
                process, plugin.process = plugin.process, None
                process.force_exit()
            update, plugin.update = plugin.update, None
            if update is not None:
                self._stop_update_timeout(update)
                if update.previous is not None:
                    try:
                        exchange_plugin_directories(update.package.plugin.root, plugin.root)
                    except OSError as error:
                        update.package.preserve()
                        self.report(f"Previous plugin package kept at {update.package.plugin.root}. {error}", True)
                        continue
                update.package.close()
        if self.server:
            self.server.disconnect()
        self._inactive_images.clear()
        self.images.cleanup()
