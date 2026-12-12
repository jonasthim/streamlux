"""Write the version 1 action package used by Elgato Stream Deck for Windows."""

import json
import re
import zipfile
from dataclasses import replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from .action_sharing import copy_control, copy_folders, embed_audio
from .actions import ACTIONS, ELGATO_BRIGHTNESS, ELGATO_OPEN, switch_next
from .backup import MAX_ARCHIVE_BYTES, MAX_ASSETS, check_image
from .clocks import ELGATO_CLOCK, export_elgato_clock
from .countdowns import ELGATO_TIMER, alarm_mode, duration_seconds
from .folder_exit import STAY_IN_FOLDER
from .importer import (
    ACTION_WHEEL,
    ADAPTOR,
    BRIGHTNESS,
    DIAL_STACK,
    KEY_LOGIC,
    MAX_IMAGE,
    MAX_MANIFEST,
    MEDIA,
    MULTI,
    MULTI_RANDOM,
    MULTI_SWITCH,
    PAGE,
    PROFILE,
    SOUNDBOARD,
    SYSTEM,
    VOLUME_CONTROLLER,
    WINDOW_BOUNDS,
    WINDOW_LAYOUT,
    WINDOW_MAXIMIZE,
)
from .model import DIAL_MODES, Binding, Page, Profile, uid
from .resource_assets import read_resource, resource_path, verify_resource
from .shortcuts import ELGATO_HOTKEY, ELGATO_HOTKEY_SWITCH, KEY_NAMES, QT_NAMES
from .sound_assets import SOUND_ID, SOUND_LIMIT, verify_sound
from .storage import atomic_file

ELGATO_ACTION_EXTENSION = ".streamDeckAction"
STORAGE_DEVICE = "Fake/Storage"
NIL_UUID = "00000000-0000-0000-0000-000000000000"
PLUGIN_ROOT = "com.elgato.streamdeck."

PRESET_ACTIONS = {
    "back": PROFILE + "backtoparent", "next": PAGE + "next", "previous": PAGE + "previous",
    "sleep_deck": SYSTEM + "sleep", "stop_sound": SOUNDBOARD + "stopaudioplay",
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
VOLUME_PLUGIN = "com.elgato.volume-controller"
ACTION_OWNERS.update({DIAL_STACK: PLUGIN_ROOT + "dial", ELGATO_TIMER: PLUGIN_ROOT + "timer", ELGATO_CLOCK: CLOCKS,
                      WINDOW_LAYOUT: WINDOW_MOVER, WINDOW_MAXIMIZE: WINDOW_MOVER,
                      **{action: VOLUME_PLUGIN for action in VOLUME_CONTROLLER}})
PLUGIN_METADATA = {WINDOW_MOVER: ("Window Mover", "1.1.1.80"), CLOCKS: ("Clocks", "1.2.0.44"),
                   VOLUME_PLUGIN: ("Volume Controller", "2.0.3.187")}
WINDOWS_MODIFIERS = {"shift": (1, "Shift"), "ctrl": (2, "Ctrl"), "alt": (4, "Option"), "super": (8, "Cmd")}
WINDOWS_SPECIAL_KEYS = dict(zip(
    ("BackSpace", "Tab", "Return", "Pause", "Escape", "Page_Up", "Page_Down", "End", "Home",
     "Left", "Up", "Right", "Down", "Print", "Insert", "Delete", "Menu"),
    (8, 9, 13, 19, 27, 33, 34, 35, 36, 37, 38, 39, 40, 44, 45, 46, 93),
    strict=True,
))
WINDOWS_OEM_KEYS = {
    "space": (" ", 0x20), "semicolon": (";", 0xBA), "equal": ("=", 0xBB), "comma": (",", 0xBC),
    "minus": ("-", 0xBD), "period": (".", 0xBE), "slash": ("/", 0xBF), "grave": ("`", 0xC0),
    "bracketleft": ("[", 0xDB), "backslash": ("\\", 0xDC), "bracketright": ("]", 0xDD),
    "apostrophe": ("'", 0xDE),
}
WINDOWS_KEYPAD = {
    "KP_Multiply": ("*", 0x6A), "KP_Add": ("+", 0x6B), "KP_Separator": (",", 0x6C),
    "KP_Subtract": ("-", 0x6D), "KP_Decimal": (".", 0x6E), "KP_Divide": ("/", 0x6F),
}
WINDOWS_QT_KEYS = {name.casefold(): code for code, name in QT_NAMES.items()}
CONTAINER_NAMES = {ADAPTOR: "Action Trigger", DIAL_STACK: "Dial Stack", ACTION_WHEEL: "Action Wheel"}


def windows_hotkey(shortcut):
    if not shortcut:
        return {"KeyCmd": False, "KeyCtrl": False, "KeyModifiers": 0, "KeyOption": False,
                "KeyShift": False, "NativeCode": 146, "QTKeyCode": 0x1FFFFFF, "VKeyCode": -1}
    *modifiers, key = [part.strip() for part in shortcut.split("+")]
    if (len(set(map(str.casefold, modifiers))) != len(modifiers)
            or any(mod.casefold() not in WINDOWS_MODIFIERS for mod in modifiers)):
        raise ValueError(f"{shortcut} uses modifiers that this Windows format cannot represent")
    flags = sum(WINDOWS_MODIFIERS[mod.casefold()][0] for mod in modifiers)
    key = KEY_NAMES.get(key.casefold(), key)
    specials = {name.casefold(): code for name, code in WINDOWS_SPECIAL_KEYS.items()}
    keypad = {name.casefold(): code for name, code in WINDOWS_KEYPAD.items()}
    oem = WINDOWS_OEM_KEYS | {glyph: (glyph, vk) for glyph, vk in WINDOWS_OEM_KEYS.values()}
    name = key.casefold()
    if name in specials:
        qt_key, vk = WINDOWS_QT_KEYS[name], specials[name]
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
        flags |= 0x4000
    elif name in keypad:
        glyph, vk = keypad[name]
        qt_key = ord(glyph)
        flags |= 0x24000 if name == "kp_divide" else 0x4000
    else:
        raise ValueError(f"{shortcut} uses a key that this Windows format cannot represent")
    return {"KeyCmd": bool(flags & 8), "KeyCtrl": bool(flags & 2), "KeyModifiers": flags,
            "KeyOption": bool(flags & 4), "KeyShift": bool(flags & 1), "NativeCode": vk, "QTKeyCode": qt_key,
            "VKeyCode": -1 if flags & 0x4000 else vk}


def auto_exit(delay):
    if delay == STAY_IN_FOLDER:
        return {"Enabled": False, "Delay": 0}
    seconds, remainder = divmod(delay, 1_000)
    if remainder:
        raise ValueError("Elgato folder exit requires a whole number of seconds")
    return {"Enabled": True, "Delay": seconds}


def default_audio_action(binding):
    settings = binding.settings
    kind = settings.get("audio_kind")
    if binding.kind == "audio_device" and settings.get("audio_target") == "" and not settings.get("audio_reassign"):
        return next((action for action, target in VOLUME_CONTROLLER.items() if target == kind), None)
    return None


def default_audio_settings(step="5"):
    return {"deviceId": "default", "friendlyName": "", "style": "vertical", "volume": "50", "volumeStep": step}


class ActionPackage:
    def __init__(self, store, profile, plugins):
        self.store = store
        self.profile = profile
        self.plugins = plugins
        self.pages = {page.id: page for page in profile.pages}
        self.root = PurePosixPath("Profiles", uid().upper() + ".sdProfile")
        self.media = embed_audio(profile)
        self.files = {}
        self.size = 0
        self.resources = {}
        self.required_plugins = set()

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

    def state(self, face):
        image = ""
        if face.image:
            if not re.fullmatch(r"[0-9a-f]{64}\.png", face.image):
                raise ValueError("Invalid shared key image")
            with (self.store.images / face.image).open("rb") as handle:
                data = handle.read(MAX_IMAGE + 1)
            check_image(face.image, data)
            image = f"Images/{face.image}"
            self.add(self.page_path / image, data)
        return {"Title": face.title, "Image": image, "ShowTitle": face.show_title,
                "TitleAlignment": "middle", "TitleColor": "#ffffff", "FontSize": 12}

    def attach(self, filename, data):
        reference = uid()
        relative = f"{reference}/{filename}"
        self.resources[reference] = {"file": relative}
        self.add(f"Resources/{relative}", data)
        return reference

    def record(self, action, binding, settings=None, *, plugin=None, children=None, states=None, resources=None):
        title = CONTAINER_NAMES.get(action, ACTIONS.get(binding.kind, ("Delay",))[0])
        if plugin is None:
            owner = ACTION_OWNERS.get(action, action)
            name, version = PLUGIN_METADATA.get(owner, (title, "1.0"))
            plugin = {"UUID": owner, "Name": name, "Version": version}
        self.required_plugins.add(plugin["UUID"])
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
        record = self.record(binding.value, binding, binding.settings, plugin=owner, resources=resources or None)
        if multi:
            record["State"] = binding.multi_state
        return record

    def sound(self, binding):
        asset = binding.settings.get("sound_asset", "")
        if not isinstance(asset, str) or not SOUND_ID.fullmatch(asset):
            raise ValueError("Choose an individual audio file for the shared sound")
        if binding.settings.get("wait_sound") or binding.settings.get("output"):
            raise ValueError("Windows sound shares require the default output and immediate sequence continuation")
        data = self.media.get(asset)
        if data is None:
            with (self.store.sounds / asset).open("rb") as handle:
                data = handle.read(SOUND_LIMIT + 1)
        verify_sound(asset, data)
        settings = {key: binding.settings.get(key, default) for key, default in
                    (("actionType", 1), ("fadeLen", 2), ("fadeType", 0), ("volume", 50))}
        settings["outputType"] = ""
        return self.record(SOUNDBOARD + "playaudio", binding, settings, resources={"file": self.attach(asset, data)})

    def action(self, binding, current, *, controller="Keypad", multi=False):
        kind, value = binding.kind, binding.value
        if kind == "empty":
            return None
        if kind == "plugin":
            return self.plugin_record(binding, controller, multi=multi)
        if kind == "sound":
            return self.sound(binding)
        if kind == "clock":
            return self.record(ELGATO_CLOCK, binding, export_elgato_clock(value, binding.settings))
        if kind == "window_layout":
            if value == "maximize":
                return self.record(WINDOW_MAXIMIZE, binding)
            bounds = next((name for name, operation in WINDOW_BOUNDS.items() if operation == value), None)
            if bounds:
                return self.record(WINDOW_LAYOUT, binding, {"configuredBounds": bounds})
            if value == "":
                return self.record(WINDOW_LAYOUT, binding, binding.settings)
        if kind == "audio_device":
            action = default_audio_action(binding)
            if action and binding.settings.get("audio_operation") == "toggle":
                return self.record(action, binding, {**default_audio_settings(), "action": "mute"})
            raise ValueError("Share a mute toggle for the default audio device, or a full default-device volume dial")
        if kind in PRESET_ACTIONS:
            return self.record(PRESET_ACTIONS[kind], binding)
        if (kind, value) in MEDIA.values():
            operation = next(index for index, pair in MEDIA.items() if pair == (kind, value))
            return self.record(SYSTEM + "multimedia", binding, {"actionIdx": operation})
        if (kind, value) in BRIGHTNESS.values():
            operation = next(index for index, pair in BRIGHTNESS.items() if pair == (kind, value))
            return self.record(ELGATO_BRIGHTNESS, binding, {"actionIdx": operation})
        if kind == "url":
            target = urlsplit(value)
            if target.scheme not in {"https", "http"} or not target.netloc:
                raise ValueError("Choose an HTTP or HTTPS website for the shared key")
            return self.record(SYSTEM + "website", binding, {"path": value, "openInBrowser": True})
        if kind == "paste_text":
            return self.record(SYSTEM + "text", binding, {"pastedText": value, "isTypingMode": False,
                                                         "isSendingEnter": binding.settings.get("send_enter") is True})
        if kind in {"file", "app"}:
            original = binding.settings.get("path", "")
            if isinstance(original, str) and PureWindowsPath(original.lstrip('"')).is_absolute():
                return self.record(ELGATO_OPEN, binding, {"path": original})
        if kind == "hotkey" and value:
            hotkeys = [windows_hotkey(value)]
            hotkeys.extend(windows_hotkey("") for _ in range(3))
            return self.record(ELGATO_HOTKEY, binding, {"Coalesce": True, "Hotkeys": hotkeys})
        if kind == "hotkey_switch":
            states = [self.state(face) for face in binding.steps]
            hotkeys = [windows_hotkey(face.value) for face in binding.steps]
            hotkeys.extend(windows_hotkey("") for _ in range(2))
            return self.record(ELGATO_HOTKEY_SWITCH, binding, {"Hotkeys": hotkeys}, states=states)
        if kind == "countdown" and alarm_mode(binding.settings) != "custom":
            sound = "none" if alarm_mode(binding.settings) == "none" else "find"
            return self.record(ELGATO_TIMER, binding, {"duration": duration_seconds(value), "sound": sound})
        if kind == "page" and (folder := self.pages.get(value)) and folder.parent == current.id:
            return self.record(PROFILE + "openchild", binding, {"ProfileUUID": folder.id})
        if kind == "delay":
            return self.record(MULTI + "delay", binding, {"delay": int(value)})
        if kind == "key_gestures":
            children = [self.action(item, current) for item in binding.steps]
            if not any(children):
                raise ValueError("Assign at least one key gesture before exporting")
            return self.record(KEY_LOGIC, binding, children=children)
        if kind in {"sequence", "sequence_switch", "random_action"}:
            return self.sequence(binding, current)
        label = binding.title or ACTIONS.get(kind, (kind,))[0]
        raise ValueError(f"{label} cannot be represented in a Windows action share")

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
        if not bindings:
            return None
        press = bindings.get("press")
        if len(bindings) == 1 and press and press.kind == "plugin" and not press.dial_keypad:
            return self.action(press, current, controller="Encoder")
        if set(bindings) == set(DIAL_MODES):
            clockwise, counterclockwise = bindings["cw"], bindings["ccw"]
            appearance = (press.title, press.show_title, press.image, press.folder_exit_ms)
            if all((binding.title, binding.show_title, binding.image, binding.folder_exit_ms) == appearance
                   for binding in (clockwise, counterclockwise)):
                if press.kind == "mute" and all((binding.kind, binding.value) == ("volume", "5")
                                                for binding in (clockwise, counterclockwise)):
                    return self.record(SYSTEM + "multimedia", press, {"actionIdx": 18})
                audio_action = default_audio_action(press)
                if (audio_action and press.settings.get("audio_operation") == "toggle"
                        and clockwise.value == counterclockwise.value and re.fullmatch(r"[1-9][0-9]?|100", clockwise.value)
                        and all(default_audio_action(binding) == audio_action and binding.settings.get("audio_operation") == "adjust"
                                for binding in (clockwise, counterclockwise))):
                    return self.record(audio_action, press, default_audio_settings(clockwise.value))
        children = []
        for mode in ("ccw", "press", "cw"):
            binding = bindings.get(mode)
            if binding and mode == "ccw" and binding.kind in {"brightness", "volume"}:
                binding = replace(binding, value=str(-int(binding.value)))
            children.append(self.action(binding, current) if binding else None)
        if not any(children):
            return None
        return self.record(ADAPTOR, Binding(), children=children)

    def dial(self, page, index):
        stack = page.dial_stacks.get(index)
        if stack is None:
            layer = {mode: binding for mode in DIAL_MODES if (binding := page.dial_binding(index, mode))}
            return self.dial_layer(layer, page)
        if stack.wheel:
            children = [self.action(layer["press"], page) if "press" in layer else None for layer in stack.layers]
        else:
            children = [self.dial_layer(layer, page) for layer in stack.layers]
        return self.record(ACTION_WHEEL if stack.wheel else DIAL_STACK, Binding(),
                           {"CurrentIdx": stack.selected, "ShowStackIcon": stack.show_indicator,
                            "InvertRotation": stack.inverted}, children=children)

    def write_page(self, page):
        self.page_path = self.root / "Profiles" / page.id.upper()
        if page.infobar is not None:
            raise ValueError("The shared folder has a Neo Infobar display")
        keys = {address: self.action(binding, page) for address, binding in page.keys.items() if binding.kind != "empty"}
        if page.folder_exit_ms is not None:
            back = next((keys[address] for address, binding in page.keys.items() if binding.kind == "back"), None)
            if back is None:
                raise ValueError("A shared folder with auto-exit needs a Back action")
            back["AutoExit"] = auto_exit(page.folder_exit_ms)
        indexed = {address.partition(":")[0] for address in page.dials} | page.dial_stacks.keys()
        dials = {f"{index},0": action for index in sorted(indexed) if (action := self.dial(page, index))}
        self.add_json(self.page_path / "manifest.json", {"Name": page.name, "Icon": "", "Controllers": [
            {"Type": "Keypad", "Actions": keys or None}, {"Type": "Encoder", "Actions": dials or None},
            {"Type": "Neo", "Actions": None},
        ]})

    def write(self, destination):
        default = Page("")
        self.write_page(default)
        for page in self.profile.pages:
            self.write_page(page)
        self.add_json(self.root / "manifest.json", {"Name": self.profile.name, "Version": "3.0",
                      "Device": {"Model": STORAGE_DEVICE, "UUID": uid()},
                      "Pages": {"Current": NIL_UUID, "Default": default.id, "Pages": [self.profile.page.id]}})
        self.add_json("package.json", {"FormatVersion": 1, "AppVersion": "8.0.0.24582", "DeviceModel": STORAGE_DEVICE,
                      "DeviceSettings": None, "OSType": "Windows", "OSVersion": "",
                      "RequiredPlugins": sorted(self.required_plugins)})
        if self.resources:
            self.add_json("Resources/manifest.json", {"resources": self.resources})
        with atomic_file(destination, "w+b") as output, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in self.files.items():
                archive.writestr(name, data)


def export_elgato_action(path, store, profile, page, group, address, *, plugins=None):
    if Path(path).resolve() == store.path.resolve():
        raise ValueError("Choose a path outside the active workspace file")
    control = Page("Shared action")
    copy_control(profile.visible_page(page), group, address, control, "0,0" if group == "keys" else "0:press")
    collection = Profile(control.name, pages=[control, *copy_folders(profile, page, control)])
    ActionPackage(store, collection, plugins or {}).write(path)
