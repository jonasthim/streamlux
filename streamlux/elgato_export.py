"""Write action packages, profiles, and profile backups for Elgato Stream Deck."""

import hashlib
import json
import re
import zipfile
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath, PureWindowsPath

from .action_sharing import copy_control, copy_folders
from .actions import (
    ACTIONS,
    ELGATO_BRIGHTNESS,
    ELGATO_BRIGHTNESS_OPERATIONS,
    ELGATO_CLOSE,
    ELGATO_OPEN,
    ELGATO_OPEN_APP,
    ELGATO_PANEL_TOGGLE,
    ELGATO_TEXT,
    TEXT_ACTIONS,
    elgato_open_app,
    elgato_path,
    focus_existing_window,
    hold_to_close,
    signed_step,
    switch_next,
    windows_open_path,
)
from .backup import MAX_ARCHIVE_BYTES, MAX_ASSETS, check_image
from .clocks import (
    ELGATO_CLOCK,
    ELGATO_WORLD_CLOCK,
    LOCAL,
    clock_format,
    export_elgato_clock,
)
from .countdowns import ELGATO_TIMER, alarm_mode, duration_seconds
from .folder_exit import STAY_IN_FOLDER
from .image_animation import encode_animation
from .importer import (
    ACTION_WHEEL,
    ADAPTOR,
    DIAL_STACK,
    KEY_LOGIC,
    MAX_IMAGE,
    MAX_MANIFEST,
    MAX_PROFILE_MANIFESTS,
    MEDIA,
    MULTI,
    MULTI_RANDOM,
    MULTI_SWITCH,
    PAGE,
    PROFILE,
    SOUNDBOARD,
    SYSTEM,
    WINDOW_BOUNDS,
    WINDOW_LAYOUT,
    WINDOW_MAXIMIZE,
    normalize_image,
)
from .infobar import INFOBAR_ADDRESS, NEO_CLOCK, NEO_PAGINATION
from .layouts import DEVICE_MODELS, ELGATO_LAYOUTS, GALLEON_100_MODEL, PREVIEWS
from .model import (
    DIAL_MODES,
    IMAGE_ID,
    Binding,
    Page,
    Profile,
    uid,
    windows_profile_application,
)
from .obs_compat import (
    ELGATO_OBS_ACTIONS,
    ELGATO_OBS_OWNER,
    OBS_OUTPUT_EXPORTS,
    OBS_OUTPUT_HOLD_KINDS,
    OBS_STUDIO_MODE_ACTION,
    OBS_STUDIO_MODES,
    OBS_STUDIO_OWNER,
    OBS_STUDIO_STATES,
    OBS_STUDIO_TAKE_ACTION,
    legacy_obs_multi_state,
    obs_output_hold,
    original_obs,
)
from .panel_target import windows_panel_settings
from .profile_fitting import (
    KEY_COORDINATES,
    fit_page_keys,
    fit_pinned_keys,
    fit_profile_dials,
    key_slots,
    keys_outside,
    needs_windows_back_slot,
    portable_dial,
)
from .profile_switch import (
    ELGATO_SWITCH_PROFILE,
    switch_deck_id,
    switch_page_id,
    switch_profile_target,
)
from .resource_assets import read_resource, resource_path, verify_resource
from .scroll import ELGATO_WHEEL, ELGATO_WHEEL_TURNS, wheel_steps
from .shortcuts import (
    ELGATO_HOTKEY,
    ELGATO_HOTKEY_SWITCH,
    ELGATO_KEYPAD_MODIFIER,
    ELGATO_LEGACY_MODIFIERS,
    ELGATO_SIDED_MODIFIERS,
    ELGATO_UNASSIGNED_HOTKEY,
    KEY_NAMES,
    QT_CLEAR,
    QT_KEYPAD_ENTER,
    WINDOWS_SPECIAL_KEYS,
    elgato_unassigned_hotkey,
)
from .sleep_target import ELGATO_SLEEP, windows_sleep_target
from .sound_assets import EXTENSIONS, SOUND_ID, SOUND_LIMIT, verify_sound
from .sound_options import SoundOptions
from .storage import atomic_file
from .title_style import TitleStyle
from .volume_controller import (
    ELGATO_AUTO_VOLUME,
    VOLUME_AUTO,
    VOLUME_CONTROLLER,
    VOLUME_MANUAL,
    VOLUME_OUTPUT,
    VOLUME_PLUGIN,
    export_device_volume,
    export_manual_volume,
    original_volume_action,
    volume_action_for_kind,
)
from .tutorials import ELGATO_TUTORIAL_VERSION, ELGATO_TUTORIALS, TUTORIALS
from .web_links import EDGE_LAUNCHER, ELGATO_WEBSITE, website_url

ELGATO_ACTION_EXTENSION = ".streamDeckAction"
ELGATO_PROFILE_EXTENSION = ".streamDeckProfile"
ELGATO_BACKUP_EXTENSION = ".streamDeckProfilesBackup"
STORAGE_DEVICE = "Fake/Storage"
NIL_UUID = "00000000-0000-0000-0000-000000000000"
PLUGIN_ROOT = "com.elgato.streamdeck."
EXPORT_TARGETS = {layout.name: layout for layout in PREVIEWS if layout.name in DEVICE_MODELS}
MAX_PROFILE_PAGES = 509

PRESET_ACTIONS = {
    "back": PROFILE + "backtoparent", "next": PAGE + "next", "previous": PAGE + "previous",
    "stop_sound": SOUNDBOARD + "stopaudioplay",
}
ACTION_OWNERS = {
    prefix + name: owner for prefix, owner, names in (
        (MULTI, MULTI.rstrip("."), ("routine", "routine2", "random", "delay")),
        (SOUNDBOARD, SOUNDBOARD.rstrip("."), ("playaudio", "stopaudioplay")),
        (PAGE, PAGE.rstrip("."), ("next", "previous")),
        (PLUGIN_ROOT + "keys.", PLUGIN_ROOT + "keys", ("adaptor", "stack", "logic")),
    ) for name in names
}
WINDOW_MOVER = "com.elgato.window-mover"
CLOCKS = "com.elgato.clocks"
ACTION_OWNERS.update({DIAL_STACK: PLUGIN_ROOT + "dial", ELGATO_TIMER: PLUGIN_ROOT + "timer", ELGATO_CLOCK: CLOCKS,
                      ELGATO_WORLD_CLOCK: CLOCKS,
                      ELGATO_PANEL_TOGGLE: PLUGIN_ROOT + "vsdtoggle",
                      ELGATO_WHEEL: SYSTEM + "mouse",
                      WINDOW_LAYOUT: WINDOW_MOVER, WINDOW_MAXIMIZE: WINDOW_MOVER,
                      **{action: VOLUME_PLUGIN for action in (*VOLUME_CONTROLLER, VOLUME_AUTO, VOLUME_MANUAL)}})
PLUGIN_METADATA = {WINDOW_MOVER: ("Window Mover", "1.1.1.80"), CLOCKS: ("Clocks", "1.2.0.44"),
                   ELGATO_OPEN_APP: ("Open Application", "1.0"),
                   VOLUME_PLUGIN: ("Volume Controller", "2.0.3.187")}
VOLUME_DEVICE_PLUGIN_VERSION = "2.0.0.25"
WINDOWS_MODIFIERS = {side + label.lower(): (bit, shift) for bit, _, label in ELGATO_LEGACY_MODIFIERS
                     for side, shift in (("", 0), ("left", 4), ("right", 8))}
WINDOWS_VIRTUAL_KEYS = {name.casefold(): (qt, vk) for name, (qt, vk, _) in WINDOWS_SPECIAL_KEYS.items()}
WINDOWS_OEM_KEYS = {
    "space": (" ", 0x20), "semicolon": (";", 0xBA), "equal": ("=", 0xBB), "comma": (",", 0xBC),
    "minus": ("-", 0xBD), "period": (".", 0xBE), "slash": ("/", 0xBF), "grave": ("`", 0xC0),
    "bracketleft": ("[", 0xDB), "backslash": ("\\", 0xDC), "bracketright": ("]", 0xDD),
    "apostrophe": ("'", 0xDE),
}
WINDOWS_KEYPAD = {
    "kp_multiply": (ord("*"), 0x6A), "kp_add": (ord("+"), 0x6B),
    "kp_subtract": (ord("-"), 0x6D), "kp_decimal": (ord("."), 0x6E), "kp_divide": (ord("/"), 0x6F),
    "kp_begin": (QT_CLEAR, 0x0C), "kp_enter": (QT_KEYPAD_ENTER, -1),
}
CONTAINER_NAMES = {ADAPTOR: "Action Trigger", DIAL_STACK: "Dial Stack", ACTION_WHEEL: "Action Wheel"}


def windows_hotkey(shortcut):
    if not shortcut:
        return ELGATO_UNASSIGNED_HOTKEY.copy()
    parts = [part.strip().casefold() for part in shortcut.split("+")]
    modifier_only = parts[-1] in WINDOWS_MODIFIERS
    modifiers = parts if modifier_only else parts[:-1]
    if any(modifier not in WINDOWS_MODIFIERS for modifier in modifiers):
        raise ValueError(f"{shortcut} uses modifiers that this Windows format cannot represent")
    bits = [WINDOWS_MODIFIERS[modifier] for modifier in modifiers]
    flags = sum({bit for bit, _ in bits})
    sided = any(shift for _, shift in bits)
    pressed = [bit << ((shift or 4) if sided else 0) for bit, shift in bits]
    if len(set(pressed)) != len(pressed):
        raise ValueError(f"{shortcut} repeats a modifier")
    if sided:
        flags |= ELGATO_SIDED_MODIFIERS | sum(pressed)
    fields = ELGATO_UNASSIGNED_HOTKEY.copy()
    fields.update({field: bool(flags & bit) for bit, field, _ in ELGATO_LEGACY_MODIFIERS})
    if modifier_only:
        return {**fields, "KeyModifiers": flags}

    key = KEY_NAMES.get(parts[-1], parts[-1])
    oem = WINDOWS_OEM_KEYS | {glyph: (glyph, vk) for glyph, vk in WINDOWS_OEM_KEYS.values()}
    name = key.casefold()
    if name in WINDOWS_VIRTUAL_KEYS:
        qt_key, vk = WINDOWS_VIRTUAL_KEYS[name]
    elif re.fullmatch(r"[a-z0-9]", name):
        qt_key = vk = ord(key.upper())
    elif re.fullmatch(r"f(?:[1-9]|1[0-9]|2[0-4])", name):
        number = int(name[1:])
        qt_key, vk = 0x100002F + number, 0x6F + number
    elif name in oem:
        glyph, vk = oem[name]
        qt_key = ord(glyph)
    elif re.fullmatch(r"kp_[0-9]", name):
        qt_key, vk = ord(name[-1]), 0x60 + int(name[-1])
        flags |= ELGATO_KEYPAD_MODIFIER
    elif name in WINDOWS_KEYPAD:
        qt_key, vk = WINDOWS_KEYPAD[name]
        flags |= 0x24000 if name == "kp_divide" else ELGATO_KEYPAD_MODIFIER
    else:
        raise ValueError(f"{shortcut} uses a key that this Windows format cannot represent")
    return {**fields, "KeyModifiers": flags, "NativeCode": vk, "QTKeyCode": qt_key,
            "VKeyCode": -1 if flags & ELGATO_KEYPAD_MODIFIER else vk}


def windows_hotkey_slots(values):
    slots = [windows_hotkey(value) for value in values]
    return slots + [windows_hotkey("") for _ in range(4 - len(slots))]


def hotkey_coalesces(binding):
    return binding.settings.get("Coalesce", True) is not False


def windows_draft_name(action, settings):
    if action == ELGATO_HOTKEY:
        slots = settings.get("Hotkeys")
        if (settings.keys() <= {"Coalesce", "Hotkeys"} and isinstance(settings.get("Coalesce", True), bool)
                and isinstance(slots, list) and 1 <= len(slots) <= 4 and all(map(elgato_unassigned_hotkey, slots))):
            return "Hotkey"
    if action == ELGATO_TEXT:
        empty_text = {"text": "", "pastedText": "", "isTypingMode": False, "typing_mode": False,
                      "isSendingEnter": False, "send_enter": False}
        fields = settings.keys() - {"Hotkey"}
        if (fields & {"text", "pastedText"} and fields <= empty_text.keys()
                and all(type(settings[key]) is type(empty_text[key]) and settings[key] == empty_text[key]
                        for key in fields)
                and ("Hotkey" not in settings or elgato_unassigned_hotkey(settings["Hotkey"]))):
            return "Text"
    if action == ELGATO_OPEN and settings == {"path": ""}:
        return "Open"
    if (action == ELGATO_CLOSE and settings.keys() <= {"path", "forceQuit"}
            and settings.get("path", "") == "" and isinstance(settings.get("forceQuit", False), bool)):
        return "Close"
    return None


def auto_exit(delay):
    if delay == STAY_IN_FOLDER:
        return {"Enabled": False, "Delay": 0}
    seconds, remainder = divmod(delay, 1_000)
    if remainder:
        raise ValueError("Elgato folder exit requires a whole number of seconds")
    return {"Enabled": True, "Delay": seconds}


def default_audio_settings(step="5"):
    return {"deviceId": "default", "friendlyName": "", "style": "vertical", "volume": "50", "volumeStep": step}


def windows_volume_control(binding, *, step=None):
    if step is not None and (settings := export_manual_volume(binding, dial_step=step)):
        return VOLUME_MANUAL, settings
    if binding.kind != "audio_device":
        return None
    source = binding.settings
    settings = default_audio_settings()
    if action := original_volume_action(source):
        settings.update({key: source[key] for key in settings if type(source.get(key)) in (str, int)})
    elif source.get("audio_target") == "" and not source.get("audio_reassign"):
        action = volume_action_for_kind(source.get("audio_kind"))
    if action:
        if step is not None:
            settings["volumeStep"] = step
        return action, settings
    return None


def target_device_model(profile, layout):
    source = profile.source_model.upper()
    return source if ELGATO_LAYOUTS.get(source) == layout else DEVICE_MODELS[layout.name]


def page_indices(pages):
    return {page.id: index for index, page in enumerate((page for page in pages if not page.parent), 1)}


def write_package(destination, files):
    with atomic_file(destination, "w+b") as output, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)


@dataclass(frozen=True)
class BackupDestination:
    profile: Profile
    identity: str
    model: str


class ActionPackage:
    def __init__(self, store, profile, plugins, target=None, *, exclude_pins=(), windows_application="", fit_dials=False,
                 backup_destinations=None):
        self.store = store
        self.profile = profile
        self.plugins = plugins
        self.target = target
        self.windows_application = windows_application
        self.fit_dials = fit_dials
        self.target_model = target_device_model(profile, target) if target is not None else STORAGE_DEVICE
        self.backup_destinations = backup_destinations
        self.pages = {page.id: page for page in profile.pages}
        identity = backup_destinations[profile.id].identity if backup_destinations is not None else uid()
        self.root = PurePosixPath("Profiles", identity.upper() + ".sdProfile")
        self.default = profile.pinned if target is not None else Page("")
        self.page_ids = {page.id: uid() if target is not None else page.id
                         for page in (*profile.pages, self.default)}
        self.root_pages = ([page for page in profile.pages if not page.parent]
                           if target is not None else [profile.page])
        self.page_indices = page_indices(self.root_pages)
        self.folder_targets = []
        self.omissions = []
        self.omitted_actions = Counter()
        self.adjustments = []
        self.exclude_pins = exclude_pins
        self.conflicting_pins = set()
        self.files = {}
        self.size = 0
        self.resources = {}
        self.required_plugins = set()

    @property
    def setup_notes(self):
        return volume_controller_setup(self.required_plugins)

    def probe_key(self, page, binding):
        return self.probe_control(page, self.action, binding, page)

    def probe_dial(self, page, index):
        return self.probe_control(page, self.dial, page, index)

    def probe_control(self, page, build, *args):
        # This disposable package checks one control without retaining its assets.
        self.page_path = self.root / "Profiles" / self.page_ids.get(page.id, page.id).upper()
        try:
            return build(*args) is not None
        except (OSError, TypeError, ValueError):
            return False
        finally:
            self.files.clear()
            self.resources.clear()
            self.folder_targets.clear()
            self.required_plugins.clear()
            self.size = 0

    def add(self, path, data):
        path = str(path)
        if path in self.files:
            return
        self.size += len(data)
        if self.size > MAX_ARCHIVE_BYTES or len(self.files) >= MAX_ASSETS:
            raise ValueError("Action package exceeds the archive size limit")
        self.files[path] = data

    def add_json(self, path, data):
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        if len(payload) > MAX_MANIFEST:
            raise ValueError("Action package manifest exceeds the size limit")
        self.add(path, payload)

    def image(self, name, *, animate=True):
        if not name:
            return ""
        if IMAGE_ID.fullmatch(name) is None:
            raise ValueError("Invalid shared image")
        with (self.store.images / name).open("rb") as handle:
            data = handle.read(MAX_IMAGE + 1)
        animation = check_image(name, data)
        if animation:
            if animate:
                data = encode_animation(animation, "WEBP")
                name = str(PurePosixPath(name).with_suffix(".webp"))
            else:
                data = normalize_image(data)
        relative = f"Images/{name}"
        self.add(self.page_path / relative, data)
        return relative

    def state(self, face, *, include_style_defaults=True):
        return {"Title": face.title, "Image": self.image(face.image), "ShowTitle": face.show_title,
                **(face.title_style or TitleStyle()).elgato_fields(include_defaults=include_style_defaults)}

    def attach(self, filename, data):
        reference = uid()
        relative = f"{reference}/{filename}"
        self.resources[reference] = {"file": relative}
        self.add(f"Resources/{relative}", data)
        return reference

    def record(self, action, binding, settings=None, *, name=None, plugin=None, children=None, states=None,
               resources=None):
        title = name or CONTAINER_NAMES.get(action, ACTIONS.get(binding.kind, ("Delay",))[0])
        if plugin is None:
            owner = ACTION_OWNERS.get(action, action)
            plugin_name, version = PLUGIN_METADATA.get(owner, (title, "1.0"))
            if action in VOLUME_CONTROLLER:
                version = VOLUME_DEVICE_PLUGIN_VERSION
            plugin = {"UUID": owner, "Name": plugin_name, "Version": version}
            if owner == VOLUME_PLUGIN and binding.plugin_source.get("UUID") == owner:
                plugin.update(binding.plugin_source)
        version = plugin.get("Version")
        self.required_plugins.add((plugin["UUID"], version if isinstance(version, str) else ""))
        record = {"ActionID": uid(), "UUID": action, "Name": title, "Plugin": plugin,
                  "Settings": settings or {}, "States": states if states is not None else [self.state(binding)],
                  "State": switch_next(binding) if states is not None else 0, "LinkedTitle": True,
                  "Resources": resources}
        if children is not None:
            record["Actions"] = children
        if binding.folder_exit_ms is not None:
            record["AutoExit"] = auto_exit(binding.folder_exit_ms)
        return record

    def plugin_record(self, binding, controller, *, multi=False):
        plugin = self.plugins.get(binding.value)
        if plugin is not None:
            definition = plugin.actions[binding.value]
            if controller not in definition.get("Controllers", ["Keypad"]):
                raise ValueError(f"{binding.title or binding.value} has no {controller} action")
            if multi and definition.get("SupportedInMultiActions") is False:
                raise ValueError(f"{binding.title or binding.value} does not support Multi Actions")
            owner = {"UUID": plugin.identity, "Name": plugin.identity, "Version": plugin.version}
        else:
            owner = binding.plugin_source
        if not owner.get("UUID"):
            raise ValueError(f"Install the plugin for {binding.title or binding.value} to identify its Windows package")
        resources = {}
        for key, reference in binding.resources.items():
            data = read_resource(resource_path(self.store.resources, reference))
            verify_resource(reference, data)
            resources[key] = self.attach(PurePosixPath(reference).name, data)
        states = None
        if binding.plugin_alternate is not None:
            states = [self.state(binding.plugin_face(index), include_style_defaults=False) for index in (0, 1)]
        record = self.record(binding.value, binding, binding.settings, plugin=owner, resources=resources or None,
                             states=states)
        record["State"] = binding.multi_state if multi else binding.plugin_initial_state
        return record

    def sound(self, binding):
        asset = binding.settings.get("sound_asset", "")
        options = SoundOptions.from_settings(binding.settings)
        if binding.settings.get("wait_sound"):
            raise ValueError("Windows sound shares require immediate sequence continuation")
        if options.output and not options.imported_output:
            raise ValueError("Choose the default output to share this sound with Windows")
        stored = isinstance(asset, str) and SOUND_ID.fullmatch(asset)
        if stored:
            source = self.store.sounds / asset
        else:
            source = Path(binding.value).expanduser()
            extension = source.suffix.casefold()
            if not source.is_absolute() or extension not in EXTENSIONS or not source.is_file():
                raise ValueError("Choose an individual audio file for the shared sound")
        with source.open("rb") as handle:
            data = handle.read(SOUND_LIMIT + 1)
        if not stored:
            asset = hashlib.sha256(data).hexdigest() + extension
        verify_sound(asset, data)
        settings = {key: binding.settings.get(key, default) for key, default in
                    (("actionType", 1), ("fadeLen", 2), ("fadeType", 0), ("volume", 50))}
        settings["outputType"] = options.imported_output
        return self.record(SOUNDBOARD + "playaudio", binding, settings, resources={"file": self.attach(asset, data)})

    def action(self, binding, current, *, controller="Keypad", multi=False, key_hold=True):
        kind, value = binding.kind, binding.value
        if kind == "empty":
            return None
        if kind == "plugin":
            return self.plugin_record(binding, controller, multi=multi)
        if not key_hold and obs_output_hold(kind, binding.settings):
            raise ValueError("A protected OBS output needs a standalone key")
        original = original_obs(kind, binding.settings)
        if kind in OBS_OUTPUT_EXPORTS and (original is None or original[0] not in ELGATO_OBS_ACTIONS):
            action, name, variants = OBS_OUTPUT_EXPORTS[kind]
            if controller != "Keypad" or variants and multi != (kind in variants):
                raise ValueError(f"Windows OBS {name} uses a toggle on keys and Start or Stop inside Multi Actions")
            settings = original[1].copy() if original else {}
            if kind in OBS_OUTPUT_HOLD_KINDS and ("longpress" in settings or obs_output_hold(kind, binding.settings)):
                settings["longpress"] = obs_output_hold(kind, binding.settings)
            states = [self.state(binding.plugin_face(index), include_style_defaults=False) for index in (0, 1)]
            owner = binding.plugin_source if binding.plugin_source.get("UUID") == OBS_STUDIO_OWNER["UUID"] else OBS_STUDIO_OWNER
            record = self.record(action, binding, settings, name=name, plugin=owner, states=states)
            record["State"] = variants.index(kind) if multi and variants else binding.plugin_initial_state
            return record
        if kind in OBS_STUDIO_MODES or kind == "obs_studio_take":
            take = kind == "obs_studio_take"
            if controller != "Keypad" or (not take and multi != (kind in OBS_STUDIO_STATES)):
                if take:
                    raise ValueError("Windows OBS Transition requires a keypad action")
                raise ValueError("Windows OBS Studio Mode uses a toggle on keys and Enable or Disable inside Multi Actions")
            states = [self.state(binding.plugin_face(index), include_style_defaults=False) for index in (0, 1)]
            owner = binding.plugin_source if binding.plugin_source.get("UUID") == OBS_STUDIO_OWNER["UUID"] else None
            action, name = (OBS_STUDIO_TAKE_ACTION, "Transition") if take else (OBS_STUDIO_MODE_ACTION, "Studio Mode")
            record = self.record(action, binding, name=name, plugin=owner or OBS_STUDIO_OWNER, states=states)
            record["State"] = OBS_STUDIO_STATES.index(kind) if multi and not take else binding.plugin_initial_state
            return record
        if original:
            action, settings = original
            key_kind, name = ELGATO_OBS_ACTIONS[action]
            if obs_output_hold(kind, binding.settings):
                raise ValueError(f"{name} needs a hold-capable OBS assignment in Windows")
            if controller != "Keypad":
                raise ValueError(f"{name} can be shared as a standalone Windows OBS key")
            override = legacy_obs_multi_state(action, kind, binding.settings) if multi else None
            if multi and override is None or not multi and kind != key_kind:
                raise ValueError(f"Legacy Windows OBS {name} requires an explicit operation inside a Multi Action")
            states = [self.state(binding.plugin_face(index), include_style_defaults=False)
                      for index in (0, 1)] if binding.plugin_alternate is not None else None
            record = self.record(action, binding, settings, name=name,
                                 plugin=binding.plugin_source or ELGATO_OBS_OWNER, states=states)
            record["State"] = binding.plugin_initial_state if override is None else override
            if override is not None:
                record["OverrideState"] = override
            return record
        if kind == "unavailable" and (name := windows_draft_name(value, binding.settings)):
            return self.record(value, binding, binding.settings, name=name)
        if kind == "tutorial":
            if controller != "Keypad" or value not in TUTORIALS:
                raise ValueError("Choose a supported help topic on a key or keypad dial layer")
            return self.record(f"{ELGATO_TUTORIALS}.{value}", binding,
                               plugin={"UUID": ELGATO_TUTORIALS, "Name": "Tutorial",
                                       "Version": ELGATO_TUTORIAL_VERSION})
        if kind == "sound":
            return self.sound(binding)
        if kind == "clock":
            action, settings = export_elgato_clock(value, binding.settings)
            name = "World Clock" if action == ELGATO_WORLD_CLOCK else None
            return self.record(action, binding, settings, name=name)
        if kind == "window_layout":
            if value == "maximize":
                return self.record(WINDOW_MAXIMIZE, binding)
            bounds = next((name for name, operation in WINDOW_BOUNDS.items() if operation == value), None)
            if bounds:
                return self.record(WINDOW_LAYOUT, binding, {"configuredBounds": bounds})
            if value == "":
                return self.record(WINDOW_LAYOUT, binding, binding.settings)
        if kind in {"audio_app", "audio_device"} and (settings := export_manual_volume(binding)):
            return self.record(VOLUME_MANUAL, binding, settings, name="Manual Software Detection")
        if kind == "audio_mixer" and binding.settings.get(ELGATO_AUTO_VOLUME) is True:
            if controller != "Keypad" or multi or not key_hold:
                raise ValueError("Windows Auto Software Detection needs a standalone key")
            owner = binding.plugin_source if binding.plugin_source.get("UUID") == VOLUME_PLUGIN else None
            return self.record(VOLUME_AUTO, binding, name="Auto Software Detection", plugin=owner)
        if kind == "audio_device":
            volume = windows_volume_control(binding)
            if volume:
                action, settings = volume
                if settings := export_device_volume(binding, settings):
                    return self.record(action, binding, settings)
            raise ValueError("Choose a volume step, preset, or mute toggle for a default audio device or an imported device")
        if kind == "sleep_deck":
            return self.record(ELGATO_SLEEP, binding, {"DeviceUUID": windows_sleep_target(binding.settings)})
        if kind == "toggle_panel":
            return self.record(ELGATO_PANEL_TOGGLE, binding, windows_panel_settings(binding.settings),
                               name="Toggle Virtual Stream Deck")
        if kind in PRESET_ACTIONS:
            return self.record(PRESET_ACTIONS[kind], binding)
        if (kind, value) in MEDIA.values():
            if binding.settings.get("media_player"):
                raise ValueError("Choose Automatic before exporting this media action to Windows")
            operation = next(index for index, pair in MEDIA.items() if pair == (kind, value))
            return self.record(SYSTEM + "multimedia", binding, {"actionIdx": operation})
        if kind == "volume":
            return self.record(VOLUME_OUTPUT, binding, export_device_volume(binding, default_audio_settings()),
                               name="Output Device Control")
        if (kind, value) in ELGATO_BRIGHTNESS_OPERATIONS.values():
            operation = next(index for index, pair in ELGATO_BRIGHTNESS_OPERATIONS.items() if pair == (kind, value))
            return self.record(ELGATO_BRIGHTNESS, binding, {"actionIdx": operation})
        if kind == "brightness":
            raise ValueError("Windows brightness keys require a step of 10 or -10")
        if kind == "url":
            if binding.settings.get("browser_id"):
                raise ValueError("Choose System default before exporting this website to Windows")
            settings = {"path": website_url(value), "openInBrowser": True}
            if "browser_id" not in binding.settings and isinstance(binding.settings.get("browser"), str):
                settings["browser"] = binding.settings["browser"]
            return self.record(ELGATO_WEBSITE, binding, settings)
        if kind in TEXT_ACTIONS:
            return self.record(ELGATO_TEXT, binding, {"pastedText": value, "isTypingMode": kind == "type_text",
                                                     "isSendingEnter": binding.settings.get("send_enter") is True})
        if kind == "app" and (source := elgato_open_app(binding.settings)) is not None:
            targets = [source.get(field) for field in ("id", "bundle_id", "bundle_path", "exec", "source")]
            if any(targets) and not any(isinstance(target, str) and PureWindowsPath(target).is_absolute()
                                        for target in targets):
                raise ValueError("This Open Application target is from another operating system")
            if "hold_to_close" in binding.settings:
                source["long_press"] = "quit" if hold_to_close(binding.settings) else "none"
            if "focus_existing" in binding.settings:
                source["bring_to_front"] = focus_existing_window(binding.settings)
            return self.record(ELGATO_OPEN_APP, binding, source)
        if kind in {"file", "app"}:
            if kind == "app" and hold_to_close(binding.settings):
                raise ValueError("Windows needs an Open Application binding for hold-to-close")
            if kind == "app" and focus_existing_window(binding.settings):
                raise ValueError("Windows needs an Open Application binding to bring an existing window to the front")
            original = binding.settings.get("path", "")
            if (kind == "app" and binding.settings.get("elgato_open") is True
                    and isinstance(original, str) and original.strip().casefold() == EDGE_LAUNCHER):
                return self.record(ELGATO_WEBSITE, binding, {"path": EDGE_LAUNCHER, "openInBrowser": True})
            if original_path := windows_open_path(binding.settings):
                return self.record(ELGATO_OPEN, binding, {"path": original_path})
        if kind == "close_app":
            source = elgato_path(binding.settings)
            if source is None or not PureWindowsPath(source[0]).is_absolute():
                raise ValueError("Close needs a saved Windows application path")
            settings = {field: binding.settings[field] for field in ("path", "forceQuit") if field in binding.settings}
            if not isinstance(settings.get("forceQuit", False), bool):
                raise ValueError("The original Close action has an invalid Force quit setting")
            return self.record(ELGATO_CLOSE, binding, settings, name="Close")
        if kind == "hotkey" and value:
            settings = {"Coalesce": hotkey_coalesces(binding), "Hotkeys": windows_hotkey_slots([value])}
            return self.record(ELGATO_HOTKEY, binding, settings)
        if kind == "hotkey_switch":
            states = [self.state(face) for face in binding.steps]
            hotkeys = windows_hotkey_slots(face.value for face in binding.steps)
            return self.record(ELGATO_HOTKEY_SWITCH, binding, {"Hotkeys": hotkeys}, states=states)
        if kind == "countdown" and alarm_mode(binding.settings) != "custom":
            sound = "none" if alarm_mode(binding.settings) == "none" else "find"
            return self.record(ELGATO_TIMER, binding, {"duration": duration_seconds(value), "sound": sound})
        if kind == "page":
            if (folder := self.pages.get(value)) and folder.parent == current.id:
                self.folder_targets.append(folder.id)
                return self.record(PROFILE + "openchild", binding, {"ProfileUUID": self.page_ids[folder.id]})
            if self.target is not None and value in self.page_indices:
                return self.record(PAGE + "goto", binding, {"PageIndex": self.page_indices[value]})
            raise ValueError(f"{binding.title or 'Page jump'} has a destination outside this page or its folders")
        if kind == "switch_profile" and self.target is not None:
            return self.profile_switch(binding)
        if kind == "delay":
            return self.record(MULTI + "delay", binding, {"delay": int(value)})
        if kind == "key_gestures":
            children = [self.action(item, current, key_hold=False) for item in binding.steps]
            if not any(children):
                raise ValueError("Assign at least one key gesture before exporting")
            return self.record(KEY_LOGIC, binding, children=children)
        if kind in {"sequence", "sequence_switch", "random_action"}:
            return self.sequence(binding, current)
        label = binding.title or ACTIONS.get(kind, (kind,))[0]
        raise ValueError(f"{label} cannot be represented in a Windows action share")

    def profile_switch(self, binding):
        destinations = self.backup_destinations
        profiles = (entry.profile for entry in destinations.values()) if destinations is not None else (self.profile,)
        target = switch_profile_target(binding, profiles)
        if target is None or switch_deck_id(binding.settings) != "":
            raise ValueError("Reassign this profile switch to a deck and profile available on Windows")
        if target.id == self.profile.id:
            target = self.profile
            identity, indices = self.root.stem.lower(), self.page_indices
        else:
            destination = destinations[target.id]
            if destination.model != self.target_model:
                raise ValueError("The destination profile uses a different Windows deck model")
            identity, indices = destination.identity, page_indices(target.pages)
        page = switch_page_id(binding, target)
        if page != "" and page not in indices:
            raise ValueError("Choose a top-level page for this Windows profile switch")
        return self.record(ELGATO_SWITCH_PROFILE, binding, {"ProfileUUID": identity, "DeviceUUID": "",
                           "PageIndex": indices.get(page, 0)})

    def sequence(self, binding, current):
        if binding.kind == "random_action" and binding.settings.get("avoid_repeat") is True:
            raise ValueError("Elgato Random Action uses the full list on every draw")
        switch = binding.kind == "sequence_switch"
        branches = binding.steps if switch else [binding]
        children = [{"Actions": [self.action(item, current, multi=True) for item in branch.steps]} for branch in branches]
        if not any(group["Actions"] for group in children):
            raise ValueError("Add at least one action to the sequence before exporting")
        if any(item is None for group in children for item in group["Actions"]):
            raise ValueError("Assign each sequence step before exporting")
        states = [self.state(face) for face in branches] if switch else None
        action = {"sequence": MULTI + "routine", "random_action": MULTI_RANDOM, "sequence_switch": MULTI_SWITCH}[binding.kind]
        return self.record(action, binding, children=children, states=states)

    def dial_layer(self, bindings, current):
        bindings = {mode: binding for mode, binding in bindings.items() if binding.kind != "empty"}
        if not bindings:
            return None
        press = bindings.get("press")
        if press and press.kind == "plugin" and not press.dial_keypad:
            if len(bindings) > 1:
                raise ValueError("Windows cannot share an SDK encoder with separate dial turn actions")
            return self.action(press, current, controller="Encoder")
        if all(binding.kind == "hotkey" and binding.value for binding in bindings.values()):
            face = press or next(iter(bindings.values()))
            appearance = face.title, face.show_title, face.image, face.folder_exit_ms, face.title_style
            coalesce = hotkey_coalesces(face)
            if all((binding.title, binding.show_title, binding.image, binding.folder_exit_ms, binding.title_style)
                   == appearance and hotkey_coalesces(binding) == coalesce for binding in bindings.values()):
                values = (bindings[mode].value if mode in bindings else "" for mode in ("ccw", "cw", "press"))
                return self.record(ELGATO_HOTKEY, face, {"Coalesce": coalesce, "Hotkeys": windows_hotkey_slots(values)})
        if bindings.keys() == {"cw", "ccw"}:
            clockwise = bindings["cw"]
            if (clockwise == bindings["ccw"] and (clockwise.kind, clockwise.value) == ("brightness", "5")
                    and clockwise.settings.get("elgato_brightness_dial") is True):
                return self.record(ELGATO_BRIGHTNESS, clockwise, {"actionIdx": 0})
        if bindings.keys() == ELGATO_WHEEL_TURNS.keys():
            clockwise = bindings["cw"]
            appearance = (clockwise.title, clockwise.show_title, clockwise.image, clockwise.folder_exit_ms,
                          clockwise.title_style)
            if all(binding.kind == "scroll"
                   and (binding.value, binding.settings.get("wheel_held_direction")) == ELGATO_WHEEL_TURNS[mode]
                   and wheel_steps(binding.settings) == 1
                   and (binding.title, binding.show_title, binding.image, binding.folder_exit_ms,
                        binding.title_style) == appearance
                   for mode, binding in bindings.items()):
                return self.record(ELGATO_WHEEL, clockwise)
        if set(bindings) == set(DIAL_MODES):
            clockwise, counterclockwise = bindings["cw"], bindings["ccw"]
            appearance = (press.title, press.show_title, press.image, press.folder_exit_ms, press.title_style)
            if all((binding.title, binding.show_title, binding.image, binding.folder_exit_ms, binding.title_style) == appearance
                   for binding in (clockwise, counterclockwise)):
                if press.kind == "mute" and clockwise.kind == counterclockwise.kind == "volume":
                    step = signed_step(clockwise.value)
                    if step == signed_step(counterclockwise.value) > 0:
                        if step == 5:
                            return self.record(SYSTEM + "multimedia", press, {"actionIdx": 18})
                        return self.record(VOLUME_OUTPUT, press, default_audio_settings(str(step)),
                                           name="Output Device Control")
                step = clockwise.value
                if (press.settings.get("audio_operation") == "toggle"
                        and step == counterclockwise.value and re.fullmatch(r"[1-9][0-9]?|100", step)
                        and (volume := windows_volume_control(press, step=step))
                        and all(binding.settings.get("audio_operation") == "adjust"
                                and binding.settings.get("audio_kind") == press.settings.get("audio_kind")
                                and binding.settings.get("audio_target") == press.settings.get("audio_target")
                                and windows_volume_control(binding, step=step) == volume
                                for binding in (clockwise, counterclockwise))):
                    action, settings = volume
                    name = "Manual Software Detection" if action == VOLUME_MANUAL else None
                    return self.record(action, press, settings, name=name)
        children = []
        for mode in ("ccw", "press", "cw"):
            binding = bindings.get(mode)
            if binding and binding.kind == "volume":
                step = signed_step(binding.value)
                binding = replace(binding, value=str(-step if mode == "ccw" else step))
            if binding and mode == "ccw" and binding.kind == "brightness":
                binding = replace(binding, value=str(-int(binding.value)))
            if (binding and mode == "ccw" and binding.kind in {"audio_app", "audio_device"}
                    and binding.settings.get("audio_operation") == "adjust"):
                binding = replace(binding, value=str(-int(binding.value)))
            children.append(self.action(binding, current, key_hold=False) if binding else None)
        if not any(children):
            return None
        return self.record(ADAPTOR, Binding(), children=children)

    def dial(self, page, index):
        stack = page.dial_stacks.get(index)
        if stack is None:
            layer = {mode: binding for mode in DIAL_MODES if (binding := page.dial_binding(index, mode))}
            return self.dial_layer(layer, page)
        if stack.wheel:
            children = [self.action(layer["press"], page, key_hold=False) if "press" in layer else None
                        for layer in stack.layers]
        else:
            children = [self.dial_layer(layer, page) for layer in stack.layers]
        return self.record(ACTION_WHEEL if stack.wheel else DIAL_STACK, Binding(),
                           {"CurrentIdx": stack.selected, "ShowStackIcon": stack.show_indicator,
                            "InvertRotation": stack.inverted}, children=children)

    def omit(self, page, message):
        self.omitted_actions[page.id if page is not None else None, message] += 1
        self.omissions.append(f"{page.name or 'Page'} · {message}" if page is not None else message)

    def profile_control(self, page, location, build, *args, pin=None):
        if self.target is None:
            return build(*args)
        if page is self.default and pin in self.exclude_pins:
            self.omit(page, f"{location}. The pinned action was omitted because a local override could not be exported")
            return None
        files, resources, folders, size = len(self.files), len(self.resources), len(self.folder_targets), self.size
        plugins = self.required_plugins.copy()
        try:
            return build(*args)
        except (OSError, TypeError, ValueError) as error:
            while len(self.files) > files:
                self.files.popitem()
            while len(self.resources) > resources:
                self.resources.popitem()
            del self.folder_targets[folders:]
            self.size = size
            self.required_plugins = plugins
            self.omit(page, f"{location}. {error}")
            if page is not self.default and pin is not None:
                self.conflicting_pins.add(pin)
            return None

    def key(self, page, address, binding):
        if self.target is not None:
            if not KEY_COORDINATES.fullmatch(address):
                raise ValueError("Invalid key position")
            x, y = map(int, address.split(","))
            if not self.target.contains_key(x, y):
                raise ValueError("The target deck has no key at this position")
            if (binding.kind == "empty" and page is not self.default
                    and self.profile.inherited_key(page, address) is not None):
                raise ValueError("The empty key hides a pinned action here")
        return self.action(binding, page)

    def profile_dial(self, page, index):
        if self.target is not None:
            if not re.fullmatch(r"[0-9]{1,2}", index):
                raise ValueError("Invalid dial position")
            if not self.target.dials:
                raise ValueError(f"{self.target.name} has no dials")
            if int(index) >= self.target.dials:
                if self.fit_dials:
                    self.dial(page, index)
                    if self.profile.pinned.has_dial(index):
                        raise ValueError("This pin and its page overrides could not be fitted together")
                    if not portable_dial(page, index):
                        raise ValueError("This dial needs an available position on its original page")
                    raise ValueError("There is no available position on this page or in a reachable folder")
                raise ValueError("The target deck has no dial at this position")
        stack = page.dial_stacks.get(index)
        if stack and stack.routed and self.target_model == GALLEON_100_MODEL:
            slots = {}
            for row, layer in enumerate(stack.layers):
                slots[f"{index},{row}"] = (self.dial_layer(layer, page)
                                           or self.record(ADAPTOR, Binding(), children=[None, None, None]))
            return slots, f"{index},{stack.selected}"
        action = self.dial(page, index)
        if stack and stack.routed and self.target is not None:
            self.adjustments.append(f"{page.name} · Dial {int(index) + 1} uses a regular dial stack on this target.")
        return ({f"{index},0": action}, f"{index},0") if action is not None else None

    def infobar(self, binding):
        if self.target is None:
            raise ValueError("The shared folder has a Neo Infobar display")
        if not self.target.infobar:
            raise ValueError("The target deck has no Neo Infobar")
        if binding.kind == "clock":
            mode = clock_format(binding.settings)
            if binding.value != LOCAL or mode not in {"12h", "24h"}:
                raise ValueError("The Neo Infobar can export a digital local-time clock")
            return self.record(NEO_CLOCK, binding, {"layout": "digital_time_07", "theme": "white", **binding.settings,
                                                   "24HourFormat": mode == "24h", "location": ""})
        if binding.kind == "page_indicator":
            return self.record(NEO_PAGINATION, binding, binding.settings)
        return self.plugin_record(binding, "Neo")

    def folder_keys(self, page):
        if self.target is None or not page.parent:
            return page.keys
        first = self.target.key_address(0, 0)
        top = page.keys.get(first)
        if top and top.kind == "back":
            return page.keys

        # Elgato replaces the top-left folder key with Back during profile installation.
        keys = page.keys.copy()
        slots = [self.target.key_address(x, y) for y in range(self.target.rows) for x in range(self.target.columns)
                 if x or y]
        original_back = next((slot for slot in slots if slot in keys and keys[slot].kind == "back"), None)
        if original_back:
            keys[first] = keys.pop(original_back)
            self.adjustments.append(f"{page.name} · Back moves from key {original_back} to key {first}.")
        else:
            keys[first] = Binding("back")
            self.adjustments.append(f"{page.name} · Windows uses key {first} for Back.")

        if top and top.kind != "empty":
            destination = original_back or next((slot for slot in slots if slot not in keys
                                                  and self.profile.inherited_key(page, slot) is None), None)
            if destination:
                keys[destination] = top
                self.adjustments.append(f"{page.name} · The action at key {first} moves to key {destination}.")
            else:
                self.omit(page, f"Key {first}. The folder has no free key for this action after adding Back.")
        elif top is None and self.profile.inherited_key(page, first) is not None and ("key", first) not in self.exclude_pins:
            self.adjustments.append(f"{page.name} · Back covers the pinned action at key {first} in this folder.")
        if original_back and original_back not in keys and self.profile.inherited_key(page, original_back) is not None:
            keys[original_back] = Binding()
        return keys

    def write_page(self, page):
        self.page_path = self.root / "Profiles" / self.page_ids[page.id].upper()
        source_keys = self.folder_keys(page)
        keys = {}
        for address, binding in source_keys.items():
            pin = ("key", address) if self.profile.inherited_key(page, address) is not None else None
            action = self.profile_control(page, f"Key {address}", self.key, page, address, binding, pin=pin)
            if action is not None:
                keys[address] = action
        if page.folder_exit_ms is not None:
            def write_exit():
                back = next((keys[address] for address in keys if source_keys[address].kind == "back"), None)
                if back is None:
                    raise ValueError("A folder with auto-exit needs a Back action")
                back["AutoExit"] = auto_exit(page.folder_exit_ms)
            self.profile_control(page, "Folder exit", write_exit)
        indexed = {address.partition(":")[0] for address in page.dials} | page.dial_stacks.keys()
        dials, routes = {}, {}
        for index in sorted(indexed):
            valid = re.fullmatch(r"[0-9]{1,2}", index) is not None
            in_range = valid and (self.target is None or int(index) < self.target.dials)
            pin = ("dial", index) if in_range and self.profile.pinned.has_dial(index) else None
            number = int(index) + 1 if valid else index
            action = self.profile_control(page, f"Dial {number}", self.profile_dial, page, index, pin=pin)
            if action is not None:
                slots, active = action
                dials.update(slots)
                if self.target_model == GALLEON_100_MODEL:
                    routes[f"{index},0"] = active
        neo = None
        if page.infobar is not None:
            pin = ("infobar", INFOBAR_ADDRESS) if self.profile.pinned.infobar is not None else None
            neo = self.profile_control(page, "Neo Infobar", self.infobar, page.infobar, pin=pin)
        encoder = {"Type": "Encoder", "Actions": dials or None}
        if routes:
            encoder["Routers"] = routes
        icon = self.profile_control(page, "Page icon", lambda: self.image(page.icon, animate=False)) or ""
        self.add_json(self.page_path / "manifest.json", {"Name": page.name, "Icon": icon, "Controllers": [
            {"Type": "Keypad", "Actions": keys or None}, encoder,
            {"Type": "Neo", "Actions": {INFOBAR_ADDRESS: neo} if neo is not None else None},
        ]})

    def prepare(self):
        if not self.root_pages:
            raise ValueError("The profile needs at least one top-level page")
        if self.target is not None and (len(self.profile.pages) > MAX_PROFILE_PAGES or len(self.pages) != len(self.profile.pages)
                                        or self.default.id in self.pages):
            raise ValueError("A profile export needs unique pages and supports up to 509 pages and folders")
        self.write_page(self.default)
        current = NIL_UUID
        if self.target is None:
            for page in self.profile.pages:
                self.write_page(page)
        else:
            for page in self.root_pages:
                self.write_page(page)
            exported = set(self.page_indices)
            for identity in self.folder_targets:
                if identity not in exported:
                    exported.add(identity)
                    self.write_page(self.pages[identity])
            for page in self.profile.pages:
                if page.id not in exported:
                    self.omit(page, "Folder. No exported action opens this folder")
            if self.windows_application:
                self.adjustments.append(f"Original Windows application · {self.windows_application}")
            elif self.profile.application_id or self.profile.source_application or self.profile.windows_application:
                self.omit(None, "Linked application. Choose a Windows application after importing the profile")
            if self.profile.page.id in self.page_indices:
                current = self.page_ids[self.profile.page.id]
        manifest = {"Name": self.profile.name, "Version": "3.0",
                    "Device": {"Model": self.target_model, "UUID": uid()},
                    "Pages": {"Current": current, "Default": self.page_ids[self.default.id],
                              "Pages": [self.page_ids[page.id] for page in self.root_pages]}}
        if self.windows_application:
            manifest["AppIdentifier"] = self.windows_application
        self.add_json(self.root / "manifest.json", manifest)
        self.add_json("package.json", {"FormatVersion": 1, "AppVersion": "8.0.0.24582", "DeviceModel": self.target_model,
                      "DeviceSettings": None, "OSType": "Windows", "OSVersion": "",
                      "RequiredPlugins": sorted({identifier for identifier, _ in self.required_plugins})})
        if self.resources:
            self.add_json("Resources/manifest.json", {"resources": self.resources})
        return self

    def save(self, destination, *, compatible_only=False):
        path = Path(destination)
        if path.resolve() == self.store.path.resolve():
            raise ValueError("Choose a path outside the active workspace file")
        if self.target is not None and path.suffix.casefold() != ELGATO_PROFILE_EXTENSION.casefold():
            raise ValueError(f"Use the {ELGATO_PROFILE_EXTENSION} extension for the profile")
        if self.omissions and not compatible_only:
            raise ValueError("Review the controls that require reassignment before saving a compatible profile")
        write_package(path, self.files)


def volume_controller_setup(requirements):
    versions = {version for identifier, version in requirements if identifier == VOLUME_PLUGIN}
    if not versions:
        return []
    note = "Install or update Volume Controller in Elgato Stream Deck on Windows before importing."
    if declared := ", ".join(sorted(versions - {""})):
        note += f"\nVersion in this export · {declared}"
    return [note]


def prepare_elgato_action(store, profile, page, group, address, *, plugins=None):
    control = Page("Shared action")
    copy_control(profile.visible_page(page), group, address, control, "0,0" if group == "keys" else "0:press")
    collection = Profile(control.name, pages=[control, *copy_folders(profile, page, control)])
    return ActionPackage(store, collection, plugins or {}).prepare()


def export_elgato_action(path, store, profile, page, group, address, *, plugins=None):
    if Path(path).resolve() == store.path.resolve():
        raise ValueError("Choose a path outside the active workspace file")
    prepare_elgato_action(store, profile, page, group, address, plugins=plugins).save(path)


def build_profile_export(store, profile, target, plugins, options, *, fit_keys, fit_dials, pins_first=False):
    if fit_keys or fit_dials:
        profile = deepcopy(profile)
    archive = ActionPackage(store, profile, plugins, target, **options)
    adjustments = []
    if pins_first:
        adjustments.extend(fit_pinned_keys(profile, target, archive.probe_key))
        if not adjustments:
            return None
    if fit_keys or fit_dials:
        groups = []
        budget = MAX_PROFILE_PAGES - len(profile.pages)
        for page in profile.pages:
            if fit_keys:
                fitted, notes = fit_page_keys(profile, page, target, budget, archive.probe_key)
                budget -= len(fitted) - 1
                adjustments.extend(notes)
            else:
                fitted = [page]
            groups.append(fitted)
        if fit_keys:
            profile.pages = [page for pages in groups for page in pages]
            if not pins_first:
                adjustments.extend(fit_pinned_keys(profile, target, archive.probe_key))
        if fit_dials:
            groups, notes = fit_profile_dials(profile, groups, target, probe_dial=archive.probe_dial,
                                              probe_key=archive.probe_key, max_pages=MAX_PROFILE_PAGES)
            adjustments.extend(notes)
            profile.pages = [page for pages in groups for page in pages]
        if adjustments:
            archive = ActionPackage(store, profile, plugins, target, **options)
    archive.prepare()
    if archive.conflicting_pins:
        exclusions = archive.conflicting_pins
        archive = ActionPackage(store, profile, plugins, target, exclude_pins=exclusions,
                                **options).prepare()
    archive.adjustments[:0] = adjustments
    return archive


def prepare_elgato_profile(store, profile, target_name, *, plugins=None, fit_keys=False, fit_dials=False,
                           include_windows_application=False, backup_destinations=None):
    if target_name not in EXPORT_TARGETS:
        raise ValueError("Choose a supported Stream Deck model for the export")
    target = EXPORT_TARGETS[target_name]
    application = windows_profile_application(profile.windows_application) if include_windows_application else ""
    fit_keys = fit_keys and len(profile.pages) <= MAX_PROFILE_PAGES
    fit_dials = fit_dials and target.dials > 0 and len(profile.pages) <= MAX_PROFILE_PAGES
    options = {"windows_application": application, "backup_destinations": backup_destinations, "fit_dials": fit_dials}
    archive = build_profile_export(store, profile, target, plugins or {}, options, fit_keys=fit_keys, fit_dials=fit_dials)
    if (fit_keys and archive.omissions
            and any(page is archive.profile.pinned for page, _ in keys_outside(archive.profile, target))
            and any(needs_windows_back_slot(page, key_slots(target)) for page in profile.pages)):
        # A folder may have used its last shared position for the action displaced by Back.
        # Reserve pins first only if fitting the other controls can recover them safely.
        try:
            candidate = build_profile_export(store, profile, target, plugins or {}, options,
                                             fit_keys=fit_keys, fit_dials=fit_dials, pins_first=True)
        except (OSError, TypeError, ValueError):
            return archive
        if candidate is not None and candidate.omitted_actions < archive.omitted_actions:
            return candidate
    return archive


@dataclass
class ElgatoBackup:
    workspace_path: Path
    files: dict[str, bytes]
    profiles: list[tuple[str, str]]
    adjustments: list[str]
    omissions: list[str]
    setup_notes: list[str]

    def save(self, destination, *, compatible_only=False):
        path = Path(destination)
        if path.resolve() == self.workspace_path.resolve():
            raise ValueError("Choose a path outside the active workspace file")
        if path.suffix.casefold() != ELGATO_BACKUP_EXTENSION.casefold():
            raise ValueError(f"Use the {ELGATO_BACKUP_EXTENSION} extension for the backup")
        if self.omissions and not compatible_only:
            raise ValueError("Review the controls that require reassignment before saving a compatible backup")
        write_package(path, self.files)


def prepare_elgato_backup(store, selections, *, plugins=None, fit_keys=False, fit_dials=False,
                          include_windows_application=False):
    selections = list(selections)
    if not selections:
        raise ValueError("Select at least one profile")
    destinations = {}
    for profile, target_name in selections:
        if target_name not in EXPORT_TARGETS:
            raise ValueError(f"{profile.name} needs a supported Stream Deck model")
        if profile.id in destinations:
            raise ValueError("Select each profile only once")
        destinations[profile.id] = BackupDestination(profile, uid(), target_device_model(profile, EXPORT_TARGETS[target_name]))

    files, resources = {}, {}
    adjustments, omissions, requirements = [], [], set()
    size, manifests = 0, 1
    for profile, target_name in selections:
        archive = prepare_elgato_profile(store, profile, target_name, plugins=plugins, fit_keys=fit_keys,
                                         fit_dials=fit_dials,
                                         include_windows_application=include_windows_application,
                                         backup_destinations=destinations)
        adjustments.extend(f"{profile.name} · {note}" for note in archive.adjustments)
        omissions.extend(f"{profile.name} · {note}" for note in archive.omissions)
        requirements.update(archive.required_plugins)
        resources.update(archive.resources)
        for name, data in archive.files.items():
            if name in {"package.json", "Resources/manifest.json"}:
                continue
            if name in files:
                raise ValueError("Two selected profiles use the same archive path")
            size += len(data)
            manifests += name.endswith("/manifest.json")
            if size > MAX_ARCHIVE_BYTES or len(files) >= MAX_ASSETS - 1 or manifests > MAX_PROFILE_MANIFESTS:
                raise ValueError("The selected profiles exceed the Elgato backup size limit")
            files[name] = data
    catalog = json.dumps({"resources": resources or None}, ensure_ascii=False, allow_nan=False).encode()
    if len(catalog) > MAX_MANIFEST or size + len(catalog) > MAX_ARCHIVE_BYTES:
        raise ValueError("The selected profiles exceed the Elgato backup size limit")
    files["Resources/manifest.json"] = catalog
    return ElgatoBackup(store.path, files, [(profile.name, model) for profile, model in selections],
                        adjustments, omissions, volume_controller_setup(requirements))
