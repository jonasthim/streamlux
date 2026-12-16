import json
import os
import re
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path, PureWindowsPath
from uuid import uuid4

from .actions import (
    ACTIONS,
    ELGATO_BRIGHTNESS,
    ELGATO_CLOSE,
    ELGATO_OPEN,
    ELGATO_PANEL_TOGGLE,
    ELGATO_TEXT,
    SWITCH_FACE_KINDS,
    elgato_brightness_action,
    elgato_close_settings,
    elgato_open_target,
    elgato_path,
    elgato_text,
)
from .clocks import elgato_clock
from .countdowns import ELGATO_TIMER, elgato_timer
from .folder_exit import valid_exit_delay
from .obs_compat import CLASSIC_GAME_CAPTURE_STATES, CLASSIC_OBS_REPLACEMENTS, obs_state_appearances, original_obs
from .profile_switch import ELGATO_SWITCH_PROFILE, source_profile_uuid
from .resource_assets import RESOURCE_DIRECTORY, resource_map, valid_reference
from .screensaver import SCREENSAVER_DIRECTORY, Screensaver
from .shortcuts import (
    ELGATO_HOTKEY,
    ELGATO_HOTKEY_SWITCH,
    elgato_shortcut,
    elgato_switch_shortcuts,
)
from .sleep_target import ELGATO_SLEEP
from .storage import atomic_file
from .title_style import TitleStyle
from .tutorials import elgato_tutorial
from .twitch_compat import CLASSIC_TWITCH_MODES, TWITCH_MODE_STATES
from .volume_controller import (
    VOLUME_AUTO,
    VOLUME_CONTROLLER,
    VOLUME_MANUAL,
    VOLUME_PLUGIN,
    auto_volume_settings,
    import_device_volume,
    import_manual_volume,
    reverse_volume_step,
    volume_encoder_press,
)
from .web_links import elgato_website

HISTORY_LIMIT = 25
HISTORY_BYTES = 8 * 1024 * 1024
MAX_STEPS = 32
KEY_GESTURES = ("Press", "Double press", "Hold")
DECK_IDLE_MINUTES = (0, 1, 5, 15, 30, 60)
PANEL_KEY_SIZES = ("small", "standard", "large")
PANEL_MIN_OPACITY = 40
PANEL_DOCKS = ("", "top-left", "top-center", "top-right", "bottom-left", "bottom-center", "bottom-right", "pointer")
DIAL_MODES = ("press", "cw", "ccw")
MAX_DIAL_LAYERS = 64
MAX_PREVIEW_GRID = 8
DECK_ID = re.compile(r"streamlux-[0-9a-f]{32}\Z")
PANEL_ID = re.compile(r"streamlux-panel-[0-9a-f]{32}\Z")
PINNED_PARENT = "streamlux-pinned-keys"
KEY_ADDRESS = re.compile(r"(?:[0-9]|[1-9][0-9]),(?:[0-9]|[1-9][0-9])\Z")
IMAGE_ID = re.compile(r"[0-9a-f]{64}\.png\Z")


def uid():
    return str(uuid4())


@dataclass(frozen=True)
class KeyAppearance:
    title: str = ""
    image: str = ""
    show_title: bool = True
    title_style: TitleStyle | None = None

    @classmethod
    def from_data(cls, data):
        if not isinstance(data, dict):
            raise TypeError("Invalid key appearance")
        fields = {**data, "title_style": TitleStyle.from_data(data.get("title_style"))}
        face = cls(**fields)
        if not isinstance(face.title, str) or not isinstance(face.image, str) or type(face.show_title) is not bool:
            raise ValueError("Invalid key appearance")
        return face


@dataclass
class Binding:
    kind: str = "empty"
    title: str = ""
    value: str = ""
    image: str = ""
    settings: dict = field(default_factory=dict)
    show_title: bool = True
    steps: list["Binding"] = field(default_factory=list)
    resources: dict[str, str] = field(default_factory=dict)
    folder_exit_ms: int | None = None
    plugin_source: dict[str, str] = field(default_factory=dict)
    dial_keypad: bool = False
    multi_state: int = 0
    title_style: TitleStyle | None = None
    plugin_alternate: KeyAppearance | None = None
    plugin_initial_state: int = 0

    def walk(self):
        yield self
        for step in self.steps:
            yield from step.walk()

    def plugin_face(self, state):
        if self.plugin_alternate is not None and state != self.plugin_initial_state:
            return self.plugin_alternate
        return self

    @staticmethod
    def plugin_owner(fields):
        return {key: fields[key] for key in ("UUID", "Name", "Version")
                if isinstance(fields.get(key), str)} if isinstance(fields, dict) else {}

    def saved_volume_plugin(self, action):
        return (self.kind == "plugin" and self.value == action and not self.resources and not self.steps
                and self.plugin_alternate is None and self.multi_state == 0
                and self.plugin_source.get("UUID", VOLUME_PLUGIN) == VOLUME_PLUGIN)

    def saved_keypad_volume(self):
        if self.saved_volume_plugin(VOLUME_MANUAL):
            return import_manual_volume(self.settings, encoder=False)
        if self.value in VOLUME_CONTROLLER and self.saved_volume_plugin(self.value):
            return import_device_volume(self.value, self.settings, encoder=False, keypad=True)
        return None

    @classmethod
    def from_data(cls, data, *, child=False, sequence_face=False, dial=False, counterclockwise=False):
        if not isinstance(data, dict):
            raise TypeError("Invalid binding")
        fields = dict(data)
        fields["resources"] = resource_map(fields.get("resources", {}), valid_reference)
        fields["title_style"] = TitleStyle.from_data(fields.get("title_style"))
        if fields.get("plugin_alternate") is not None:
            fields["plugin_alternate"] = KeyAppearance.from_data(fields["plugin_alternate"])
        steps = fields.pop("steps", [])
        kind = fields.get("kind")
        if (not isinstance(steps, list) or len(steps) > MAX_STEPS
                or child and steps and not (sequence_face and kind == "sequence")):
            raise ValueError("Invalid action sequence")
        if kind == "key_gestures" and (child or len(steps) != len(KEY_GESTURES)):
            raise ValueError("Key gestures require three action slots")
        if kind == "random_action" and child:
            raise ValueError("A random action must be assigned directly to a control")
        allow_sequence_faces = not child and kind == "sequence_switch"
        binding = cls(**fields, steps=[
            cls.from_data(item, child=True, sequence_face=allow_sequence_faces) for item in steps
        ])
        if (not all(isinstance(s, str) for s in (binding.kind, binding.title, binding.value, binding.image))
                or not isinstance(binding.settings, dict) or not isinstance(binding.show_title, bool)
                or not isinstance(binding.dial_keypad, bool)
                or binding.dial_keypad and (not dial or binding.kind != "plugin")
                or type(binding.multi_state) is not int or binding.multi_state not in (0, 1)
                or binding.multi_state and (not child or binding.kind != "plugin")
                or type(binding.plugin_initial_state) is not int or binding.plugin_initial_state not in (0, 1)
                or binding.plugin_initial_state and binding.plugin_alternate is None
                or binding.plugin_alternate is not None and binding.kind != "plugin"
                and not original_obs(binding.kind, binding.settings)
                and not obs_state_appearances(binding.kind, binding.settings)
                and binding.kind not in TWITCH_MODE_STATES
                and not (binding.kind == "unavailable"
                         and (binding.value in CLASSIC_GAME_CAPTURE_STATES or binding.value in CLASSIC_TWITCH_MODES
                              or binding.value in CLASSIC_OBS_REPLACEMENTS))
                or not isinstance(binding.plugin_source, dict)
                or any(key not in {"UUID", "Name", "Version"} or not isinstance(value, str)
                       for key, value in binding.plugin_source.items())
                or not valid_exit_delay(binding.folder_exit_ms, override=True)):
            raise ValueError("Invalid binding fields")
        if (binding.kind == "unavailable" and binding.value == ELGATO_BRIGHTNESS
                and (brightness := elgato_brightness_action(binding.settings))):
            binding.kind, binding.value = brightness
            if counterclockwise and binding.kind == "brightness":
                binding.value = str(-int(binding.value))
        elif binding.kind == "plugin" and (config := elgato_clock(binding.value, binding.settings)):
            if binding.title.strip() in {"Clocks", "World Clock", binding.value}:
                binding.title = ""
            binding.kind = "clock"
            binding.value, binding.settings = config
            binding.dial_keypad = False
        elif (binding.kind == "unavailable" and binding.value == ELGATO_TIMER
              and (config := elgato_timer(binding.settings))):
            binding.kind = "countdown"
            binding.value, binding.settings = config
        elif binding.kind == "unavailable" and binding.value == ELGATO_SLEEP:
            binding.kind, binding.value = "sleep_deck", ""
            binding.settings = {"DeviceUUID": "", **binding.settings}
            if binding.title == ELGATO_SLEEP:
                binding.title = ""
        elif (binding.kind == "unavailable" and binding.value == ELGATO_OPEN
              and (target := elgato_open_target(binding.settings))):
            binding.kind, binding.settings = target
            binding.value = ""
            if binding.title in {"Open", ELGATO_OPEN}:
                binding.title = ""
        elif (binding.kind == "plugin" and not binding.settings and not binding.resources
              and (tutorial := elgato_tutorial(binding.value))):
            binding.kind, binding.value = "tutorial", tutorial
            binding.plugin_source = {}
            binding.dial_keypad = False
        elif not child and not dial and binding.saved_volume_plugin(VOLUME_AUTO) and not binding.settings:
            binding.kind, binding.value, binding.settings = "audio_mixer", "", auto_volume_settings()
        elif not child and (not dial or binding.dial_keypad) and (volume := binding.saved_keypad_volume()):
            binding.kind, binding.value, binding.settings = volume
            binding.dial_keypad = False
            if counterclockwise and binding.settings["audio_operation"] == "adjust":
                reverse_volume_step(binding)
        elif (binding.kind == "unavailable" and binding.value == ELGATO_CLOSE
              and (config := elgato_close_settings(binding.settings))):
            binding.kind, binding.value, binding.settings = "close_app", "", config
            if binding.title in {"Close", ELGATO_CLOSE}:
                binding.title = ""
        elif (binding.kind == "url" and binding.settings.get("path") == binding.value
              and (website := elgato_website(binding.settings))):
            binding.kind, binding.value, binding.settings = website
            if binding.kind == "app" and binding.title == "Website":
                binding.title = ""
        elif binding.kind in {"plugin", "unavailable"} and binding.value == ELGATO_PANEL_TOGGLE:
            binding.dial_keypad = False
            binding.kind, binding.value = "toggle_panel", ""
            binding.plugin_alternate = None
            binding.plugin_initial_state = 0
            if binding.title in {"Toggle Virtual Stream Deck", ELGATO_PANEL_TOGGLE}:
                binding.title = ""
        elif (binding.kind == "unavailable" and binding.value == ELGATO_HOTKEY
              and (shortcut := elgato_shortcut(binding.settings, "press", dial=dial))):
            binding.kind, binding.value = "hotkey", shortcut
        elif (binding.kind == "unavailable" and binding.value == ELGATO_TEXT
              and (text_action := elgato_text(binding.settings))):
            if binding.title == ELGATO_TEXT:
                binding.title = ""
            binding.kind, binding.value, binding.settings = text_action
        elif binding.kind in {"plugin", "unavailable"} and binding.value == ELGATO_SWITCH_PROFILE:
            binding.kind, binding.value = "switch_profile", ""
            if binding.title == ELGATO_SWITCH_PROFILE:
                binding.title = ""
        elif not child and binding.kind == "unavailable" and binding.value == ELGATO_HOTKEY_SWITCH:
            first, second = elgato_switch_shortcuts(binding.settings)
            if first or second:
                title = "" if binding.title in {"Hotkey Switch", ELGATO_HOTKEY_SWITCH} else binding.title
                binding.steps = [
                    cls("hotkey", title, first, binding.image, show_title=binding.show_title,
                        title_style=binding.title_style),
                    cls("hotkey", title, second, binding.image, show_title=binding.show_title,
                        title_style=binding.title_style),
                ]
                binding.kind, binding.value, binding.title, binding.image = "hotkey_switch", "", "", ""
        if binding.kind != kind:
            binding.multi_state = 0
            binding.plugin_alternate = None
            binding.plugin_initial_state = 0
        if (face_kind := SWITCH_FACE_KINDS.get(binding.kind)) and (
                child or len(binding.steps) != 2 or any(step.kind != face_kind for step in binding.steps)):
            raise ValueError(f"{ACTIONS[binding.kind][0]} requires two {face_kind} slots")
        return binding


def migrated_volume_encoder(binding):
    """Expand a saved encoder in the same way as a newly imported encoder."""
    if (binding.dial_keypad or not binding.saved_volume_plugin(VOLUME_MANUAL)
            or binding.settings.get("controller") != "Encoder"
            or not (volume := import_manual_volume(binding.settings, encoder=True))):
        return {}
    kind, value, settings = volume
    turn = replace(binding, kind=kind, value=value, settings=settings)
    return {"press": volume_encoder_press(turn), "cw": turn, "ccw": replace(turn, settings=settings.copy())}


@dataclass
class DialStack:
    layers: list[dict[str, Binding]]
    selected: int = 0
    show_indicator: bool = True
    wheel: bool = False
    inverted: bool = False
    routed: bool = False

    @property
    def active(self):
        return self.layers[self.selected]

    @property
    def layer_limit(self):
        return 2 if self.routed else MAX_DIAL_LAYERS

    def wheel_target(self, ticks):
        return (self.selected + (-ticks if self.inverted else ticks)) % len(self.layers)

    @property
    def layer_position(self):
        if self.show_indicator and not self.wheel and not self.routed and len(self.layers) > 1:
            return f"{self.selected + 1}/{len(self.layers)}"
        return ""

    @property
    def strip_action(self):
        if not self.wheel and not self.routed:
            binding = self.active.get("press")
            if binding and binding.kind != "empty":
                return binding
        return None

    def layer_title(self, index):
        layer = self.layers[index]
        for mode in DIAL_MODES:
            if (binding := layer.get(mode)) and binding.kind != "empty":
                return binding.title or ACTIONS.get(binding.kind, ("Imported action",))[0]
        return "Unassigned"

    @classmethod
    def from_data(cls, data):
        if not isinstance(data, dict):
            raise TypeError("Invalid dial stack")
        layers = data.get("layers")
        selected = data.get("selected", 0)
        indicator = data.get("show_indicator", True)
        wheel = data.get("wheel", False)
        inverted = data.get("inverted", False)
        routed = data.get("routed", False)
        if (not isinstance(layers, list) or not 1 <= len(layers) <= (2 if routed else MAX_DIAL_LAYERS)
                or type(selected) is not int or not 0 <= selected < len(layers)
                or not all(isinstance(value, bool) for value in (indicator, wheel, inverted, routed))
                or (routed and wheel)):
            raise ValueError("Invalid dial stack")
        parsed = []
        modes = {"press"} if wheel else set(DIAL_MODES)
        for layer in layers:
            if not isinstance(layer, dict) or set(layer) - modes:
                raise ValueError("Invalid dial layer")
            bindings = {mode: Binding.from_data(binding, dial=True, counterclockwise=mode == "ccw")
                        for mode, binding in layer.items()}
            if not wheel and set(bindings) == {"press"}:
                bindings.update(migrated_volume_encoder(bindings["press"]))
            parsed.append(bindings)
        return cls(parsed, selected, indicator, wheel, inverted, routed)


@dataclass
class Page:
    name: str
    id: str = field(default_factory=uid)
    keys: dict[str, Binding] = field(default_factory=dict)
    dials: dict[str, Binding] = field(default_factory=dict)
    parent: str = ""
    dial_stacks: dict[str, DialStack] = field(default_factory=dict)
    infobar: Binding | None = None
    folder_exit_ms: int | None = None
    icon: str = ""
    mixer_settings: dict = field(default_factory=dict)

    def binding_maps(self):
        yield self.keys
        yield self.dials
        for stack in self.dial_stacks.values():
            yield from stack.layers

    def bindings(self):
        for mapping in self.binding_maps():
            yield from mapping.values()
        if self.infobar is not None:
            yield self.infobar

    def dial_binding(self, index, mode):
        if stack := self.dial_stacks.get(str(index)):
            return stack.active.get(mode)
        return self.dials.get(f"{index}:{mode}")

    def dial_strip_action(self, index):
        if stack := self.dial_stacks.get(str(index)):
            return stack.strip_action
        binding = self.dial_binding(index, "press")
        if binding and (binding.kind == "mute" or
                        binding.kind in {"audio_app", "audio_device"} and
                        binding.settings.get("audio_operation") == "toggle"):
            return binding
        return None

    def has_dial(self, index):
        return str(index) in self.dial_stacks or any(f"{index}:{mode}" in self.dials for mode in DIAL_MODES)

    def has_dial_actions(self, index):
        return str(index) in self.dial_stacks or any(
            (binding := self.dials.get(f"{index}:{mode}")) and binding.kind != "empty" for mode in DIAL_MODES
        )

    def swap_dials(self, source, target):
        def swap(mapping, left, right):
            first = mapping.pop(left, None)
            second = mapping.pop(right, None)
            if first is not None:
                mapping[right] = first
            if second is not None:
                mapping[left] = second

        swap(self.dial_stacks, str(source), str(target))
        for mode in DIAL_MODES:
            swap(self.dials, f"{source}:{mode}", f"{target}:{mode}")

    def clear_dial(self, index):
        self.dial_stacks.pop(str(index), None)
        for mode in DIAL_MODES:
            self.dials.pop(f"{index}:{mode}", None)

    def visible_dials(self):
        if not self.dial_stacks:
            return self.dials
        result = {address: binding for address, binding in self.dials.items()
                  if address.partition(":")[0] not in self.dial_stacks}
        for index, stack in self.dial_stacks.items():
            result.update({f"{index}:{mode}": binding for mode, binding in stack.active.items()})
        return result


@dataclass(frozen=True)
class PreviewGrid:
    rows: int
    columns: int

    @classmethod
    def from_data(cls, data):
        if isinstance(data, dict):
            rows, columns = data.get("rows"), data.get("columns")
            if all(type(size) is int and 1 <= size <= MAX_PREVIEW_GRID for size in (rows, columns)):
                return cls(rows, columns)
        return None


@dataclass
class Profile:
    name: str
    id: str = field(default_factory=uid)
    pages: list[Page] = field(default_factory=lambda: [Page("Home")])
    page_id: str = ""
    application_id: str = ""
    plugin_source: "PluginProfileSource | None" = None
    source_uuid: str = ""
    pinned: Page = field(default_factory=lambda: Page("Pinned controls", PINNED_PARENT))
    source_model: str = ""
    preview_model: str = ""
    source_application: str = ""
    windows_application: str = ""
    preview_grid: PreviewGrid | None = None

    @property
    def page(self):
        return next((p for p in self.pages if p.id == self.page_id), self.pages[0])

    @property
    def readonly(self):
        return bool(self.plugin_source and self.plugin_source.readonly)

    @property
    def pinned_keys(self):
        return self.pinned.keys

    def key_binding(self, page, address):
        return page.keys.get(address) or self.inherited_key(page, address)

    def inherited_key(self, page, address):
        binding = self.pinned_keys.get(address)
        if binding is None or binding.kind == "page" and binding.value == page.id:
            return None
        return binding

    def visible_keys(self, page):
        if not self.pinned_keys:
            return page.keys
        return {address: binding for address in self.pinned_keys if (binding := self.inherited_key(page, address))} | page.keys

    def dial_source(self, page, index):
        if not page.has_dial(index) and self.pinned.has_dial(index):
            return self.pinned
        return page

    def infobar_source(self, page):
        return self.pinned if page.infobar is None and self.pinned.infobar is not None else page

    def visible_page(self, page):
        pin = self.pinned
        if not (pin.keys or pin.dials or pin.dial_stacks or pin.infobar):
            return page
        occupied = {address.partition(":")[0] for address in page.dials} | page.dial_stacks.keys()
        dials = {address: binding for address, binding in pin.dials.items() if address.partition(":")[0] not in occupied}
        stacks = {index: stack for index, stack in pin.dial_stacks.items() if index not in occupied}
        return replace(page, keys=self.visible_keys(page), dials=dials | page.dials,
                       dial_stacks=stacks | page.dial_stacks, infobar=page.infobar or pin.infobar)

    def bindings(self):
        yield from self.pinned.bindings()
        for page in self.pages:
            yield from page.bindings()

    def set_key_pinned(self, page, address, pinned):
        if self.readonly or page.parent:
            return False
        if pinned:
            binding = page.keys.get(address)
            if binding is None or binding.kind == "empty" or address in self.pinned_keys:
                return False
            source, destination = page.keys, self.pinned_keys
        else:
            if address not in self.pinned_keys or address in page.keys:
                return False
            source, destination = self.pinned_keys, page.keys
        binding = source.pop(address)
        destination[address] = binding
        if binding.kind == "page":
            folder = next((item for item in self.pages if item.id == binding.value and item.parent), None)
            if folder is not None and pinned:
                folder.parent = PINNED_PARENT
            elif (folder is not None and folder.parent == PINNED_PARENT
                  and not any(step.kind == "page" and step.value == folder.id
                              for pin in self.pinned.bindings() for step in pin.walk())):
                folder.parent = page.id
        return True


def read_page(page):
    if (not isinstance(page, dict) or not all(isinstance(page.get(k), str) for k in ("name", "id"))
            or not isinstance(page.get("parent", ""), str)
            or not all(isinstance(page.get(k), dict) for k in ("keys", "dials"))):
        raise ValueError("Invalid page")
    keys = {k: Binding.from_data(v) for k, v in page["keys"].items()}
    dials = {k: Binding.from_data(v, dial=True, counterclockwise=k.endswith(":ccw")) for k, v in page["dials"].items()}
    stacks = page.get("dial_stacks", {})
    if not isinstance(stacks, dict) or any(
        not isinstance(index, str) or re.fullmatch(r"[0-9]|[1-9][0-9]", index) is None for index in stacks
    ):
        raise ValueError("Invalid dial stack positions")
    dial_stacks = {index: DialStack.from_data(stack) for index, stack in stacks.items()}
    for address, binding in tuple(dials.items()):
        index, _, mode = address.partition(":")
        if (mode == "press" and index not in dial_stacks and f"{index}:cw" not in dials and f"{index}:ccw" not in dials):
            dials.update({f"{index}:{slot}": item for slot, item in migrated_volume_encoder(binding).items()})
    infobar = page.get("infobar")
    if infobar is not None:
        infobar = Binding.from_data(infobar, child=True)
        if infobar.kind not in {"clock", "page_indicator", "plugin"}:
            raise ValueError("Invalid Infobar action")
    exit_delay = page.get("folder_exit_ms")
    if not valid_exit_delay(exit_delay):
        raise ValueError("Invalid folder exit delay")
    icon = page.get("icon", "")
    if not isinstance(icon, str) or (icon and IMAGE_ID.fullmatch(icon) is None):
        raise ValueError("Invalid page icon reference")
    mixer_settings = page.get("mixer_settings", {})
    if not isinstance(mixer_settings, dict):
        raise ValueError("Invalid page mixer settings")
    return Page(page["name"], page["id"], keys, dials, page.get("parent", ""), dial_stacks,
                infobar, exit_delay, icon, mixer_settings)


@dataclass(frozen=True)
class PluginProfileSource:
    plugin: str
    name: str
    device_type: int
    readonly: bool = False

    @classmethod
    def from_data(cls, data):
        if (not isinstance(data, dict) or type(data.get("device_type")) is not int or data["device_type"] < 0
                or not all(isinstance(data.get(key), str) and data[key] for key in ("plugin", "name"))
                or not isinstance(data.get("readonly", False), bool)):
            raise ValueError("Invalid bundled plugin profile reference")
        return cls(data["plugin"], data["name"], data["device_type"], data.get("readonly", False))


def source_device_model(value):
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 +._()/-]{0,79}", value):
        return value if value.casefold() != "fake/storage" else ""
    return ""


def source_application_name(value):
    record = elgato_path({"path": value})
    if record:
        name = record[1].name
        if 0 < len(name) <= 240 and name.isprintable() and name != "*":
            return name
    return ""


def windows_profile_application(value):
    if not isinstance(value, str) or not value.isprintable():
        return ""
    path = PureWindowsPath(value)
    if (not path.is_absolute() or not re.fullmatch(r"[A-Za-z]:", path.drive)
            or path.suffix.casefold() != ".exe"
            or any(part == ".." or re.search(r'[:*?"<>|]', part) for part in path.parts[1:])):
        return ""
    return str(path)


def read_profiles(data, *, strict=False):
    if not isinstance(data, list):
        raise TypeError("Invalid profile list")
    profiles = []
    for profile in data:
        if (not isinstance(profile, dict) or not isinstance(profile.get("pages"), list)
                or not all(isinstance(profile.get(k), str) for k in ("name", "id", "page_id"))):
            raise ValueError("Invalid profile")
        pages = [read_page(page) for page in profile["pages"]]
        if strict and (not pages or len({page.id for page in pages}) != len(pages)):
            raise ValueError("Each profile must contain pages with unique identifiers")
        application_id = profile.get("application_id", "")
        if not isinstance(application_id, str):
            raise TypeError("Invalid linked application")
        source = profile.get("plugin_source")
        source = None if source is None else PluginProfileSource.from_data(source)
        parsed = Profile(profile["name"], profile["id"], pages or [Page("Home")],
                         profile["page_id"], application_id, source, source_profile_uuid(profile.get("source_uuid")),
                         source_model=source_device_model(profile.get("source_model")),
                         preview_model=source_device_model(profile.get("preview_model")),
                         source_application=source_application_name(profile.get("source_application")),
                         windows_application=windows_profile_application(profile.get("windows_application")),
                         preview_grid=PreviewGrid.from_data(profile.get("preview_grid")))
        if "pinned" in profile:
            parsed.pinned = read_page(profile["pinned"])
            if (parsed.pinned.id != PINNED_PARENT or parsed.pinned.parent or parsed.pinned.folder_exit_ms is not None
                    or any(KEY_ADDRESS.fullmatch(address) is None for address in parsed.pinned.keys)):
                raise ValueError("Invalid pinned controls")
        profiles.append(parsed)
    if strict and (not profiles or len({profile.id for profile in profiles}) != len(profiles)):
        raise ValueError("Backup must contain profiles with unique identifiers")
    return profiles or [Profile("Default")]


def read_history(data):
    if not isinstance(data, list) or not all(
        isinstance(entry, dict) and isinstance(entry.get("label"), str)
        and isinstance(entry.get("state"), dict) for entry in data
    ):
        raise ValueError("Invalid edit history")
    return data[-HISTORY_LIMIT:]


PEDAL_MODEL = "Stream Deck Pedal"


@dataclass(frozen=True)
class Layout:
    name: str
    rows: int
    columns: int
    dials: int = 0
    infobar: bool = False
    model_name: str = ""
    key_row_offset: int = 0

    def key_address(self, column, row):
        return f"{column},{self.key_row_offset + row}"

    def key_address_at(self, index):
        row, column = divmod(index, self.columns)
        return self.key_address(column, row)

    def contains_key(self, column, row):
        return 0 <= column < self.columns and self.key_row_offset <= row < self.rows + self.key_row_offset

    @property
    def is_pedal(self):
        return (self.model_name or self.name) == PEDAL_MODEL

    def pedal_label(self, column, row):
        if self.is_pedal and row == 0 and 0 <= column < 3:
            return ("Left pedal", "Center pedal", "Right pedal")[column]
        return ""


@dataclass(frozen=True)
class DeckAssignment:
    layout: Layout
    profile_id: str
    page_id: str
    brightness: int

    @classmethod
    def from_data(cls, data):
        if not isinstance(data, dict) or not isinstance(data.get("layout"), dict):
            raise TypeError("Invalid USB deck assignment")
        layout = data["layout"]
        rows, columns, dials = layout.get("rows"), layout.get("columns"), layout.get("dials", 0)
        name, infobar = layout.get("name"), layout.get("infobar", False)
        model = layout.get("model_name", "")
        offset = layout.get("key_row_offset", 0)
        brightness = data.get("brightness")
        if (not isinstance(name, str) or not name or type(rows) is not int or not 1 <= rows <= 8
                or type(offset) is not int or not 0 <= offset <= 8 - rows
                or type(columns) is not int or not 1 <= columns <= 16
                or type(dials) is not int or not 0 <= dials <= 6 or type(infobar) is not bool
                or not isinstance(model, str)
                or type(brightness) is not int or not 0 <= brightness <= 100
                or not all(isinstance(data.get(key), str) for key in ("profile_id", "page_id"))):
            raise ValueError("Invalid USB deck assignment")
        return cls(Layout(name, rows, columns, dials, infobar, model, offset),
                   data["profile_id"], data["page_id"], brightness)


@dataclass
class PanelSettings:
    panel_key_size: str = "standard"
    panel_hide_empty_keys: bool = False
    panel_hide_after_action: bool = False
    panel_dock: str = ""
    panel_display: str = ""
    panel_hide_on_leave: bool = False
    panel_opacity: int = 100
    panel_frame_color: str = ""

    @classmethod
    def from_data(cls, data):
        size = data.get("panel_key_size")
        dock = data.get("panel_dock")
        display = data.get("panel_display")
        opacity = data.get("panel_opacity")
        color = data.get("panel_frame_color")
        return cls(size if size in PANEL_KEY_SIZES else "standard",
                   data.get("panel_hide_empty_keys") is True, data.get("panel_hide_after_action") is True,
                   dock if dock in PANEL_DOCKS else "",
                   display if isinstance(display, str) and len(display) <= 128 and "\0" not in display else "",
                   data.get("panel_hide_on_leave") is True,
                   opacity if type(opacity) is int and PANEL_MIN_OPACITY <= opacity <= 100 else 100,
                   color.lower() if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color) else "")


@dataclass
class VirtualPanel:
    name: str
    profile_id: str
    page_id: str
    brightness: int = 70
    settings: PanelSettings = field(default_factory=PanelSettings)

    @classmethod
    def from_data(cls, data):
        if not isinstance(data, dict):
            raise TypeError("Invalid on-screen panel")
        name, profile, page = (data.get(key) for key in ("name", "profile_id", "page_id"))
        brightness, settings = data.get("brightness", 70), data.get("settings", {})
        if (not isinstance(name, str) or not name.strip() or len(name) > 80 or not name.isprintable()
                or not isinstance(profile, str) or not isinstance(page, str)
                or type(brightness) is not int or not 0 <= brightness <= 100 or not isinstance(settings, dict)):
            raise ValueError("Invalid on-screen panel")
        return cls(name, profile, page, brightness, PanelSettings.from_data(settings))


@dataclass
class Workspace:
    brightness: int = 70
    profiles: list[Profile] = field(default_factory=lambda: [Profile("Default")])
    profile_id: str = ""
    plugin_settings: dict = field(default_factory=dict)
    undo: list[dict] = field(default_factory=list)
    redo: list[dict] = field(default_factory=list)
    keep_running: bool = False
    follow_applications: bool = False
    deck_idle_minutes: int = 0
    preferred_deck: str | None = None
    deck_assignments: dict[str, DeckAssignment] = field(default_factory=dict)
    multi_deck: bool = False
    screensaver: Screensaver = field(default_factory=Screensaver)
    panel_key_size: str = "standard"
    panel_hide_empty_keys: bool = False
    panel_hide_after_action: bool = False
    panel_dock: str = ""
    panel_display: str = ""
    panel_hide_on_leave: bool = False
    panel_opacity: int = 100
    panel_frame_color: str = ""
    virtual_panels: dict[str, VirtualPanel] = field(default_factory=dict)

    @property
    def profile(self):
        return next((p for p in self.profiles if p.id == self.profile_id), self.profiles[0])

    def remember_deck(self, layout):
        if self.preferred_deck:
            profile = self.profile
            self.deck_assignments[self.preferred_deck] = DeckAssignment(
                layout, profile.id, profile.page.id, self.brightness)

    def recall_deck(self):
        assignment = self.deck_assignments.get(self.preferred_deck)
        if assignment is None:
            return
        self.brightness = assignment.brightness
        profile = next((item for item in self.profiles if item.id == assignment.profile_id), None)
        if profile is not None:
            self.profile_id = profile.id
            if any(page.id == assignment.page_id for page in profile.pages):
                profile.page_id = assignment.page_id

    def snapshot(self):
        return {"profiles": [asdict(profile) for profile in self.profiles], "profile_id": self.profile_id}

    def apply_snapshot(self, snapshot):
        self.profiles[:] = read_profiles(snapshot["profiles"])
        self.profile_id = snapshot["profile_id"]

    def record(self, description, before):
        after = self.snapshot()
        if before == after:
            return False
        entry = {"label": description, "state": before, "deck": self.preferred_deck}
        self.push_history(self.undo, entry)
        self.redo.clear()
        return True

    @staticmethod
    def push_history(stack, item):
        stack.append(item)
        while len(stack) > HISTORY_LIMIT or (stack and len(json.dumps(stack)) > HISTORY_BYTES):
            del stack[0]

    def move_history(self, *, revert):
        source, target = (self.undo, self.redo) if revert else (self.redo, self.undo)
        if not source:
            return None
        entry = source[-1]
        earlier = {"label": entry["label"], "state": self.snapshot(), "deck": self.preferred_deck}
        keep_position = "deck" in entry and entry["deck"] != self.preferred_deck
        profile_id, page_id = self.profile.id, self.profile.page.id
        self.apply_snapshot(entry["state"])
        if keep_position:
            profile = next((item for item in self.profiles if item.id == profile_id), None)
            if profile is not None:
                self.profile_id = profile.id
                if any(page.id == page_id for page in profile.pages):
                    profile.page_id = page_id
        source.pop()
        self.push_history(target, earlier)
        return entry["label"]

    def to_data(self, *, include_history=True):
        data = {"version": 1, "brightness": self.brightness, **self.snapshot(),
                "plugin_settings": self.plugin_settings, "keep_running": self.keep_running,
                "follow_applications": self.follow_applications, "deck_idle_minutes": self.deck_idle_minutes,
                "preferred_deck": self.preferred_deck,
                "deck_assignments": {identity: asdict(value) for identity, value in self.deck_assignments.items()},
                "multi_deck": self.multi_deck, "screensaver": asdict(self.screensaver),
                "panel_key_size": self.panel_key_size, "panel_hide_empty_keys": self.panel_hide_empty_keys,
                "panel_hide_after_action": self.panel_hide_after_action,
                "panel_dock": self.panel_dock, "panel_display": self.panel_display,
                "panel_hide_on_leave": self.panel_hide_on_leave,
                "panel_opacity": self.panel_opacity, "panel_frame_color": self.panel_frame_color,
                "virtual_panels": {identity: asdict(panel) for identity, panel in self.virtual_panels.items()}}
        if include_history:
            data.update(undo=self.undo, redo=self.redo)
        return data

    @classmethod
    def from_data(cls, data, *, backup=False):
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ValueError("This workspace uses an unsupported format")
        profiles = read_profiles(data["profiles"], strict=backup)
        profile_id = data["profile_id"]
        brightness = data["brightness"]
        idle = data.get("deck_idle_minutes", 0)
        global_settings = data.get("plugin_settings", {})
        preferred_deck = data.get("preferred_deck")
        assignments = data.get("deck_assignments", {})
        panels = data.get("virtual_panels", {})
        if (type(brightness) is not int or not 0 <= brightness <= 100
                or not isinstance(profile_id, str) or not isinstance(global_settings, dict)
                or type(idle) is not int or idle not in DECK_IDLE_MINUTES
                or (preferred_deck is not None and
                    (not isinstance(preferred_deck, str) or preferred_deck and not DECK_ID.fullmatch(preferred_deck)))
                or not isinstance(assignments, dict)
                or any(not isinstance(key, str) or not DECK_ID.fullmatch(key) for key in assignments)
                or not isinstance(panels, dict)
                or any(not isinstance(key, str) or not PANEL_ID.fullmatch(key) for key in panels)):
            raise ValueError("Invalid workspace settings")
        return cls(brightness, profiles, profile_id, global_settings,
                   [] if backup else read_history(data.get("undo", [])),
                   [] if backup else read_history(data.get("redo", [])),
                   data.get("keep_running") is True, data.get("follow_applications") is True, idle, preferred_deck,
                   {identity: DeckAssignment.from_data(value) for identity, value in assignments.items()},
                   data.get("multi_deck") is True, Screensaver.from_data(data.get("screensaver", {})),
                   **asdict(PanelSettings.from_data(data)),
                   virtual_panels={identity: VirtualPanel.from_data(value) for identity, value in panels.items()})


class Store:
    def __init__(self, path=None):
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        self.path = Path(path) if path else config / "streamlux" / "workspace.json"
        self.images = self.path.parent / "images"
        self.icon_packs = self.path.parent / "icon-packs"
        self.sounds = self.path.parent / "sounds"
        self.plugins = self.path.parent / "plugins"
        self.resources = self.path.parent / RESOURCE_DIRECTORY
        self.screensavers = self.path.parent / SCREENSAVER_DIRECTORY

    def load(self):
        if not self.path.exists():
            return Workspace()
        return Workspace.from_data(json.loads(self.path.read_text(encoding="utf-8")))

    def save(self, workspace):
        with atomic_file(self.path, "w") as handle:
            json.dump(workspace.to_data(), handle, ensure_ascii=False, indent=2)
