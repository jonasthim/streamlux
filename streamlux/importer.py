import base64
import hashlib
import io
import json
import re
import warnings
import zipfile
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from os import PathLike
from pathlib import Path, PurePosixPath, PureWindowsPath
from uuid import UUID

from PIL import Image

from .actions import (
    ELGATO_BRIGHTNESS,
    ELGATO_CLOSE,
    ELGATO_OPEN,
    ELGATO_OPEN_APP,
    ELGATO_PANEL_TOGGLE,
    ELGATO_TEXT,
    elgato_brightness_action,
    elgato_close_settings,
    elgato_open_target,
    elgato_text,
)
from .classic_layout import CLASSIC_LAYOUT_EXTENSION, read_classic_layout
from .clocks import elgato_clock
from .countdowns import ELGATO_TIMER, elgato_timer
from .folder_exit import STAY_IN_FOLDER, elgato_exit_delay
from .image_animation import MAX_IMAGE, decode_animation, encode_animation
from .infobar import import_infobar
from .layouts import ELGATO_LAYOUTS, GALLEON_100_MODEL
from .model import (
    KEY_GESTURES,
    MAX_DIAL_LAYERS,
    MAX_STEPS,
    PINNED_PARENT,
    Binding,
    DialStack,
    KeyAppearance,
    Page,
    Profile,
    source_application_name,
    source_device_model,
    windows_profile_application,
)
from .obs_compat import (
    ELGATO_OBS_ACTIONS,
    ELGATO_OBS_OWNER,
    OBS_OUTPUT_HOLD,
    OBS_OUTPUT_HOLD_KINDS,
    OBS_OUTPUT_IMPORTS,
    OBS_STATE_APPEARANCES,
    OBS_STUDIO_MODE_ACTION,
    OBS_STUDIO_OWNER,
    OBS_STUDIO_STATES,
    OBS_STUDIO_TAKE_ACTION,
    elgato_obs_kind,
    legacy_obs_multi,
    modern_obs_output,
)
from .panel_target import PANEL_PROFILE, panel_profile
from .profile_switch import (
    ELGATO_SWITCH_PROFILE,
    source_profile_uuid,
    switch_profile_target,
)
from .resource_assets import (
    ACTION_RESOURCE_LIMIT,
    MAX_ACTION_RESOURCES,
    RESOURCE_LIMIT,
    store_resource,
    valid_key,
)
from .scroll import ELGATO_WHEEL, ELGATO_WHEEL_TURNS
from .shortcuts import (
    ELGATO_HOTKEY,
    ELGATO_HOTKEY_SWITCH,
    elgato_shortcut,
    elgato_switch_shortcuts,
)
from .sleep_target import ELGATO_SLEEP
from .sound_assets import EXTENSIONS, SOUND_LIMIT, store_sound
from .title_style import TitleStyle
from .tutorials import TUTORIALS, elgato_tutorial
from .volume_controller import (
    ELGATO_AUTO_VOLUME,
    ELGATO_MANUAL_VOLUME,
    ELGATO_VOLUME_ACTION,
    VOLUME_AUTO,
    VOLUME_CONTROLLER,
    VOLUME_MANUAL,
    import_manual_volume,
)
from .web_links import ELGATO_WEBSITE, elgato_website

MAX_MANIFEST = 4 * 1024 * 1024
MAX_PROFILE_MANIFESTS = 512
MAX_IMPORTED_SOUND = 128 * 1024 * 1024
MAX_IMPORTED_RESOURCES = 128 * 1024 * 1024
SYSTEM = "com.elgato.streamdeck.system."
PROFILE = "com.elgato.streamdeck.profile."
PAGE = "com.elgato.streamdeck.page."
MULTI = "com.elgato.streamdeck.multiactions."
MULTI_SWITCH = MULTI + "routine2"
MULTI_RANDOM = MULTI + "random"
SOUNDBOARD = "com.elgato.streamdeck.soundboard."
WINDOW_LAYOUT = "com.elgato.window-mover.layout"
WINDOW_MAXIMIZE = "com.elgato.window-mover.maximize"
WINDOW_BOUNDS = {"leftHalf": "left", "rightHalf": "right"}
ADAPTOR = "com.elgato.streamdeck.keys.adaptor"
KEY_LOGIC = "com.elgato.streamdeck.keys.logic"
DIAL_STACK = "com.elgato.streamdeck.dial.stack"
ACTION_WHEEL = "com.elgato.streamdeck.keys.stack"
MEDIA = {
    0: ("prev_track", ""),
    1: ("play", ""),
    2: ("next_track", ""),
    3: ("media_stop", ""),
    4: ("mute", ""),
    5: ("volume", "5"),
    6: ("volume", "-5"),
}


def profile_folder(identity):
    """Normalize UUID directory names and encoded directory names to the same ID."""
    if not isinstance(identity, str):
        raise TypeError("Invalid page identifier")
    try:
        binary = UUID(identity).bytes
    except ValueError:
        return identity.upper()
    encoded = base64.b32hexencode(binary).decode().rstrip("=")
    return encoded.translate(str.maketrans("UV", "VW")) + "Z"


def normalize_image(data, *, svg=False, size=(512, 512), animate=False):
    if svg:
        with svg_image(data, size) as image, io.BytesIO() as output:
            image.save(output, format="PNG")
            return output.getvalue()
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "GIF", "WEBP", "BMP"]) as image:
            if max(image.size) > 4096:
                raise ValueError("Images must be at most 4096 pixels per side")
            if animate and getattr(image, "is_animated", False) and (animation := decode_animation(image)):
                return encode_animation(animation)
            result = image.convert("RGBA")
            result.thumbnail(size, Image.Resampling.LANCZOS)
            with io.BytesIO() as output:
                result.save(output, format="PNG")
                return output.getvalue()


def svg_image(data, size):
    import gi

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, GLib

    try:
        loader = GdkPixbuf.PixbufLoader.new_with_type("svg")

        def resize(target, width, height):
            ratio = min(size[0] / max(1, width), size[1] / max(1, height))
            target.set_size(max(1, round(width * ratio)), max(1, round(height * ratio)))

        loader.connect("size-prepared", resize)
        try:
            loader.write(data)
        finally:
            loader.close()
        pixels = loader.get_pixbuf()
        if pixels is None:
            raise ValueError("SVG has no image")
        mode = "RGBA" if pixels.get_has_alpha() else "RGB"
        dimensions = pixels.get_width(), pixels.get_height()
        return Image.frombytes(mode, dimensions, pixels.get_pixels(), "raw", mode,
                               pixels.get_rowstride()).convert("RGBA")
    except GLib.Error as error:
        raise ValueError("Could not read the SVG image") from error


def store_image(directory, data, *, svg=False, animate=True):
    if len(data) > MAX_IMAGE:
        raise ValueError("Images must be at most 8 MB")
    image = normalize_image(data, svg=svg, animate=animate)
    filename = hashlib.sha256(image).hexdigest() + ".png"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / filename
    if not target.exists():
        target.write_bytes(image)
    return filename


def _read(archive, member, limit):
    info = archive.getinfo(str(member))
    if info.file_size > limit:
        raise ValueError(f"{member.name} exceeds the import limit")
    return archive.read(info)


def _manifest(archive, member):
    value = json.loads(_read(archive, member, MAX_MANIFEST))
    if not isinstance(value, dict):
        raise TypeError(f"Invalid manifest at {member}")
    return value


def _optional_object(value, field, location):
    if not value:
        return {}
    if not isinstance(value, dict):
        raise TypeError(f"{field} must be an object in {location}")
    return value


def _archive_image(image, parent, root, archive, image_dir, images, *, allow_svg=False):
    if not isinstance(image, str) or not image or image_dir is None:
        return ""
    relative = PurePosixPath(image.replace("\\", "/"))
    if relative.is_absolute() or ".." in relative.parts:
        return ""
    svg = allow_svg and relative.suffix.casefold() == ".svg"
    for candidate in (parent / relative, root / relative):
        key = candidate, svg
        if key in images:
            return images[key]
        try:
            saved = store_image(image_dir, _read(archive, candidate, MAX_IMAGE), svg=svg)
        except (ImportError, KeyError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            continue
        images[key] = saved
        return saved
    return ""


def _state_image(state, parent, root, archive, image_dir, images):
    return _archive_image(state.get("Image"), parent, root, archive, image_dir, images)


def _state_at(states, index):
    state = states[index] if type(index) is int and 0 <= index < len(states) else {}
    return state if isinstance(state, dict) else {}


def _sequence_groups(raw, settings, count):
    if "Actions" not in raw and raw.get("UUID") in {MULTI + "routine", MULTI_SWITCH}:
        steps = [settings.get(name, []) for name in ("Routine", "RoutineAlt")]
    else:
        groups = raw.get("Actions")
        if not isinstance(groups, list) or not all(isinstance(group, dict) for group in groups):
            return []
        steps = [group.get("Actions", []) for group in groups]
    if (any(steps[count:]) or not any(steps[:count])
            or not all(isinstance(branch, list) and len(branch) <= MAX_STEPS
                       and all(isinstance(item, dict) for item in branch) for branch in steps)):
        return []
    return (steps + [[] for _ in range(count - len(steps))])[:count]


def _action(raw, parent, root, archive, image_dir, images, *, child=False, keypad=False, multi=False, encoder=False,
            resources=None):
    if not isinstance(raw, dict):
        raise TypeError(f"Expected an action object in {parent}")
    action = str(raw.get("UUID", ""))
    settings = _optional_object(raw.get("Settings"), f"Settings for {action or 'the action'}", parent)
    states = raw.get("States") or []
    states = states if isinstance(states, list) else []
    index = raw.get("State", 0)
    state = _state_at(states, index)
    title = state.get("Title") or raw.get("Name") or action
    binding = Binding("plugin", str(title), action, settings=settings,
                      show_title=state.get("ShowTitle") is not False,
                      folder_exit_ms=elgato_exit_delay(raw.get("AutoExit")), title_style=TitleStyle.from_elgato(state))
    target = settings.get("ProfileUUID")
    obs_kind = None
    obs_settings = {}
    if not raw.get("Resources"):
        stateful = type(index) is int and index in (0, 1) and len(states) <= 2
        override = raw.get("OverrideState")
        if multi and stateful and (legacy := legacy_obs_multi(action, settings, override)):
            obs_kind, obs_settings = legacy
        elif override in (None, -1):
            if keypad and not child:
                obs_kind = elgato_obs_kind(action, settings)
            if stateful and (multi or keypad and not child):
                if output := modern_obs_output(action, settings):
                    _, toggle, variants = output
                    obs_kind = variants[index] if multi and variants else toggle
                elif action == OBS_STUDIO_MODE_ACTION and not settings:
                    obs_kind = OBS_STUDIO_STATES[index] if multi else "obs_studio_mode"
                elif action == OBS_STUDIO_TAKE_ACTION and not settings:
                    obs_kind = "obs_studio_take"
    if action == ELGATO_WEBSITE and (website := elgato_website(settings)):
        binding.kind, binding.value, binding.settings = website
        if binding.kind == "app":
            binding.title = str(state.get("Title") or "")
    elif (tutorial := elgato_tutorial(action)) and not settings and not raw.get("Resources"):
        binding.kind, binding.value = "tutorial", tutorial
        binding.title = str(state.get("Title") or TUTORIALS[tutorial][0])
    elif config := elgato_clock(action, settings):
        binding.kind = "clock"
        binding.value, binding.settings = config
        binding.title = str(state.get("Title") or "")
    elif action == ELGATO_TIMER and (config := elgato_timer(settings)):
        binding.kind = "countdown"
        binding.value, binding.settings = config
    elif action == ELGATO_OPEN_APP:
        binding.kind, binding.value = "app", ""
        binding.settings = {**settings, "elgato_open_app": True}
        binding.title = str(state.get("Title") or settings.get("app_name") or title)
    elif action == ELGATO_CLOSE and (config := elgato_close_settings(settings)):
        binding.kind, binding.value, binding.settings = "close_app", "", config
        binding.title = str(state.get("Title") or "")
    elif action == WINDOW_LAYOUT:
        bounds = settings.get("configuredBounds")
        binding.kind = "window_layout"
        binding.value = WINDOW_BOUNDS.get(bounds, "") if isinstance(bounds, str) else ""
    elif action == WINDOW_MAXIMIZE:
        binding.kind, binding.value = "window_layout", "maximize"
    elif action == ELGATO_HOTKEY:
        shortcut = elgato_shortcut(settings, "press")
        binding.kind, binding.value = ("hotkey", shortcut) if shortcut else ("unavailable", action)
    elif action == ELGATO_HOTKEY_SWITCH and not child and any(shortcuts := elgato_switch_shortcuts(settings)):
        binding.kind, binding.value, binding.title = "hotkey_switch", "", ""
        binding.settings = {**settings, "shortcut_next": int(type(index) is int and index == 1)}
        for i, shortcut in enumerate(shortcuts):
            face = _state_at(states, i)
            binding.steps.append(Binding("hotkey", str(face.get("Title") or ""), shortcut,
                                         _state_image(face, parent, root, archive, image_dir, images),
                                         show_title=face.get("ShowTitle") is not False,
                                         title_style=TitleStyle.from_elgato(face)))
        return binding
    elif action == ELGATO_TEXT:
        if text_action := elgato_text(settings):
            binding.kind, binding.value, binding.settings = text_action
        else:
            binding.kind = "unavailable"
    elif action == SOUNDBOARD + "playaudio":
        binding.kind, binding.value = "sound", ""
        resources = raw.get("Resources")
        if isinstance(resources, dict) and isinstance(resources.get("file"), str):
            binding.settings = {**settings, "elgato_resource": resources["file"]}
    elif action == SOUNDBOARD + "stopaudioplay":
        binding.kind, binding.value = "stop_sound", ""
    elif (action == VOLUME_AUTO and keypad and not child and not settings and not raw.get("Resources")
          and not raw.get("Actions") and len(states) <= 1 and index == 0 and raw.get("OverrideState") in (None, -1, 0)):
        binding.kind, binding.value = "audio_mixer", ""
        binding.title = str(state.get("Title") or "")
        binding.settings = {ELGATO_AUTO_VOLUME: True, "mixer_include_system": True}
        binding.plugin_source = Binding.plugin_owner(raw.get("Plugin"))
    elif (action == VOLUME_MANUAL and not raw.get("Resources") and len(states) <= 1
          and raw.get("OverrideState") in (None, -1, 0) and (volume := import_manual_volume(settings, encoder=encoder))):
        binding.kind, binding.value, binding.settings = volume
        binding.title = str(state.get("Title") or "")
    elif action in VOLUME_CONTROLLER and (settings.get("action") == "mute"
                                          or settings.get("action") is None and not keypad):
        binding.kind = "audio_device"
        operation = "toggle" if settings.get("action") == "mute" else "adjust"
        step = str(settings.get("volumeStep", "5"))
        if not re.fullmatch(r"[1-9][0-9]?|100", step):
            step = "5"
        binding.value = step if operation == "adjust" else ""
        binding.settings = {**settings, ELGATO_VOLUME_ACTION: action,
                            "audio_kind": VOLUME_CONTROLLER[action], "audio_target": "",
                            "audio_operation": operation, "audio_reassign": settings.get("deviceId") != "default"}
    elif action == ELGATO_OPEN:
        if imported_target := elgato_open_target(settings):
            binding.kind, binding.settings = imported_target
            binding.value = ""
            binding.title = str(state.get("Title") or "")
        else:
            binding.kind = "unavailable"
    elif action == ELGATO_SLEEP:
        binding.kind, binding.value = "sleep_deck", ""
        binding.settings = {"DeviceUUID": "", **settings}
        binding.title = str(state.get("Title") or "")
    elif action == ELGATO_PANEL_TOGGLE:
        binding.kind, binding.value = "toggle_panel", ""
        binding.title = str(state.get("Title") or "")
    elif action == ELGATO_SWITCH_PROFILE:
        binding.kind, binding.value = "switch_profile", ""
        if binding.title == action:
            binding.title = ""
    elif action == PROFILE + "openchild" and target:
        binding.kind, binding.value = "page", profile_folder(target)
    elif action == PROFILE + "backtoparent":
        binding.kind, binding.value = "back", ""
    elif action in (PAGE + "next", PAGE + "previous"):
        binding.kind, binding.value = action.removeprefix(PAGE), ""
    elif action == ELGATO_BRIGHTNESS:
        binding.kind, binding.value = elgato_brightness_action(settings) or ("unavailable", action)
    elif action == SYSTEM + "multimedia":
        operation = settings.get("actionIdx")
        binding.kind, binding.value = (MEDIA.get(operation, ("unavailable", action))
                                       if type(operation) is int else ("unavailable", action))
    elif action == KEY_LOGIC and keypad:
        children = raw.get("Actions") or []
        if not isinstance(children, list):
            raise TypeError(f"Key Logic actions must be a list in {parent}")
        children = children[:len(KEY_GESTURES)]
        if any(isinstance(item, dict) and item.get("UUID") for item in children):
            binding.kind, binding.value = "key_gestures", ""
            for index in range(len(KEY_GESTURES)):
                raw_child = children[index] if index < len(children) else None
                slot = Binding()
                if isinstance(raw_child, dict) and raw_child.get("UUID"):
                    slot = _action(raw_child, parent, root, archive, image_dir, images, child=True, resources=resources)
                    if slot.kind == "delay":
                        slot.kind = "unavailable"
                binding.steps.append(slot)
        else:
            binding.kind = "unavailable"
    elif action in {MULTI + "routine", MULTI_SWITCH, MULTI_RANDOM} and not child:
        switch = action == MULTI_SWITCH
        groups = _sequence_groups(raw, settings, 2 if switch else 1)
        if not groups:
            binding.kind = "unavailable"
        else:
            branches = []
            for group in groups:
                steps = []
                for item in group:
                    step = _action(item, parent, root, archive, image_dir, images,
                                   child=True, multi=True, resources=resources)
                    if step.kind == "plugin":
                        desired = item.get("State")
                        step.multi_state = int(type(desired) is int and desired == 1)
                    steps.append(step)
                branches.append(steps)
            binding.kind, binding.value = ("random_action" if action == MULTI_RANDOM else "sequence"), ""
            if "Actions" not in raw:
                binding.settings = {key: value for key, value in settings.items() if key not in {"Routine", "RoutineAlt"}}
            if switch:
                binding.kind, binding.title = "sequence_switch", ""
                binding.settings = {**binding.settings, "sequence_next": int(type(index) is int and index == 1)}
                for i, steps in enumerate(branches):
                    face = _state_at(states, i)
                    binding.steps.append(Binding("sequence", str(face.get("Title") or ""), "",
                                                 _state_image(face, parent, root, archive, image_dir, images),
                                                 show_title=face.get("ShowTitle") is not False, steps=steps,
                                                 title_style=TitleStyle.from_elgato(face)))
                return binding
            binding.steps = branches[0]
    elif action == MULTI + "delay" and child and type(settings.get("delay")) is int:
        binding.kind, binding.value = "delay", str(settings["delay"])
    elif (action in ELGATO_OBS_ACTIONS or action in OBS_OUTPUT_IMPORTS
          or action in {OBS_STUDIO_MODE_ACTION, OBS_STUDIO_TAKE_ACTION}):
        modern = action not in ELGATO_OBS_ACTIONS
        binding.plugin_source = (OBS_STUDIO_OWNER if modern else ELGATO_OBS_OWNER).copy()
        if obs_kind:
            binding.kind, binding.value = obs_kind, ""
            binding.settings = {**obs_settings, "elgato_obs": {"action": action, "settings": settings}}
            binding.title = str(state.get("Title") or "")
            if modern:
                binding.settings[OBS_STATE_APPEARANCES] = True
            if obs_kind in OBS_OUTPUT_HOLD_KINDS and settings.get("longpress") is True:
                binding.settings[OBS_OUTPUT_HOLD] = True
    elif action.startswith("com.elgato.streamdeck."):
        binding.kind = "unavailable"
    if binding.kind == "plugin" and resources is not None:
        binding.resources = resources(raw.get("Resources"))
    if binding.kind == "plugin" or obs_kind:
        binding.plugin_source = Binding.plugin_owner(raw.get("Plugin")) or binding.plugin_source
        if len(states) == 2 and all(isinstance(item, dict) for item in states):
            binding.plugin_initial_state = int(type(index) is int and index == 1)
            state = states[binding.plugin_initial_state]
            alternate = states[1 - binding.plugin_initial_state]
            state_title = state.get("Title")
            binding.title = state_title if isinstance(state_title, str) else ""
            binding.show_title = state.get("ShowTitle") is not False
            binding.title_style = TitleStyle.from_elgato(state)
            alternate_title = alternate.get("Title")
            binding.plugin_alternate = KeyAppearance(
                alternate_title if isinstance(alternate_title, str) else "",
                _state_image(alternate, parent, root, archive, image_dir, images),
                alternate.get("ShowTitle") is not False, TitleStyle.from_elgato(alternate),
            )
    binding.image = _state_image(state, parent, root, archive, image_dir, images)
    return binding


def _dial_bindings(raw, parent, root, archive, image_dir, images, resources):
    if raw.get("UUID") == ADAPTOR:
        children = raw.get("Actions") or []
        if not isinstance(children, list):
            raise TypeError(f"Action Trigger actions must be a list in {parent}")
        for mode, action in zip(("ccw", "press", "cw"), children):
            if not action:
                continue
            if not isinstance(action, dict):
                raise TypeError(f"Expected an Action Trigger action object in {parent}")
            if not action.get("UUID"):
                continue
            binding = _action(action, parent, root, archive, image_dir, images, resources=resources)
            if binding.kind == "plugin":
                binding.dial_keypad = True
            elif mode == "ccw" and (
                binding.kind in {"brightness", "volume"}
                or ELGATO_MANUAL_VOLUME in binding.settings and binding.settings.get("audio_operation") == "adjust"
            ):
                binding.value = str(-int(binding.value))
            yield mode, binding
        return
    binding = _action(raw, parent, root, archive, image_dir, images, encoder=True, resources=resources)
    operation = binding.settings.get("actionIdx")
    if raw.get("UUID") == ELGATO_HOTKEY:
        slots = {"press": "press", "ccw": "rotate_left", "cw": "rotate_right"}
        translated = [(mode, elgato_shortcut(binding.settings, name, dial=True)) for mode, name in slots.items()]
        if any(value for _, value in translated):
            for mode, value in translated:
                if value:
                    yield mode, replace(binding, kind="hotkey", value=value)
        else:
            yield "press", replace(binding, kind="unavailable", value=ELGATO_HOTKEY)
    elif binding.value == ELGATO_WHEEL and raw.get("Settings") in (None, {}):
        states = raw.get("States")
        state = _state_at(states if isinstance(states, list) else [], raw.get("State", 0))
        for mode, (normal, held) in ELGATO_WHEEL_TURNS.items():
            yield mode, replace(binding, kind="scroll", title=str(state.get("Title") or ""), value=normal,
                                settings={"wheel_held_direction": held, "wheel_steps": 1})
    elif binding.value == SYSTEM + "multimedia" and type(operation) is int and operation == 18:
        yield "press", replace(binding, kind="mute", value="")
        for mode in ("cw", "ccw"):
            yield mode, replace(binding, kind="volume", value="5")
    elif binding.kind == "brightness" and binding.value == "10":
        binding = replace(binding, value="5", settings={**binding.settings, "elgato_brightness_dial": True})
        for mode in ("cw", "ccw"):
            yield mode, binding
    elif binding.kind in {"audio_app", "audio_device"} and binding.settings["audio_operation"] == "adjust":
        yield "press", replace(binding, value="", settings={**binding.settings, "audio_operation": "toggle"})
        for mode in ("cw", "ccw"):
            yield mode, binding
    else:
        yield "press", binding


def _encoder_route(dial, actions, routes):
    address = routes.get(f"{dial},0")
    return address if isinstance(address, str) and address in actions else None


def _encoder_slots(actions, routes):
    rows_by_dial = {}
    for coordinate, action in actions.items():
        if action is not None and re.fullmatch(r"[0-9]{1,2},[0-9]{1,2}", coordinate):
            column, row = map(int, coordinate.split(","))
            rows_by_dial.setdefault(column, {})[row] = coordinate
    for coordinate in routes:
        if re.fullmatch(r"[0-9]{1,2},0", coordinate):
            column = int(coordinate.partition(",")[0])
            rows_by_dial.setdefault(column, {})
    for dial, rows in rows_by_dial.items():
        address = _encoder_route(dial, actions, routes)
        if address is None and rows:
            address = rows[min(rows)]
        if address is not None:
            yield dial, actions[address]


def _dial_stack(raw, parent, root, archive, image_dir, images, resources):
    children = raw.get("Actions")
    if not isinstance(children, list) or not 1 <= len(children) <= MAX_DIAL_LAYERS:
        return None
    settings = raw.get("Settings") or {}
    settings = settings if isinstance(settings, dict) else {}
    selected = settings.get("CurrentIdx", 0)
    if type(selected) is not int or not 0 <= selected < len(children):
        selected = 0
    wheel = raw.get("UUID") == ACTION_WHEEL
    layers = []
    for item in children:
        if not isinstance(item, dict) or not item.get("UUID"):
            layers.append({})
        elif wheel:
            layers.append({"press": _action(item, parent, root, archive, image_dir, images,
                                            child=item.get("UUID") not in {
                                                ELGATO_HOTKEY_SWITCH, MULTI_SWITCH, MULTI_RANDOM,
                                            }, resources=resources)})
        else:
            layers.append(dict(_dial_bindings(item, parent, root, archive, image_dir, images, resources)))
    return DialStack(layers, selected, settings.get("ShowStackIcon") is not False,
                     wheel, settings.get("InvertRotation") is True)


def _routed_dial_stack(dial, actions, routes, parent, root, archive, image_dir, images, resources):
    top, bottom = f"{dial},0", f"{dial},1"
    selected = _encoder_route(dial, actions, routes) or (top if actions.get(top) is not None else bottom)
    if selected not in (top, bottom):
        return None
    records = (actions.get(top), actions.get(bottom))
    if bottom not in actions and selected != bottom:
        return None
    if not any(isinstance(record, dict) for record in records):
        return None
    if any(isinstance(record, dict) and record.get("UUID") in {DIAL_STACK, ACTION_WHEEL} for record in records):
        return None
    layers = [dict(_dial_bindings(record, parent, root, archive, image_dir, images, resources))
              if isinstance(record, dict) and record.get("UUID") else {} for record in records]
    return DialStack(layers, selected=int(selected == bottom), routed=True)


def _resolve_page_jumps(pages, order):
    for page in pages.values():
        for binding in page.bindings():
            for step in binding.walk():
                if step.kind == "unavailable" and step.value == PAGE + "goto":
                    index = step.settings.get("PageIndex")
                    if type(index) is int and 1 <= index <= len(order) and order[index - 1] in pages:
                        step.kind, step.value = "page", order[index - 1]


def _resolve_sounds(pages, root, archive, directory, cache, catalog, remaining):
    for page in pages.values():
        for binding in page.bindings():
            for step in binding.walk():
                if step.kind != "sound":
                    continue
                identifier = step.settings.get("elgato_resource")
                reference = catalog.get(identifier) if isinstance(identifier, str) else None
                stored = reference.get("file") if isinstance(reference, dict) else step.settings.get("path")
                if not isinstance(stored, str) or PureWindowsPath(stored).drive:
                    continue
                resource = PurePosixPath(stored.replace("\\", "/"))
                if resource.is_absolute() or ".." in resource.parts or resource.suffix.casefold() not in EXTENSIONS:
                    continue
                choices = (PurePosixPath("Resources") / resource,) if reference else (resource, root / resource)
                for candidate in choices:
                    if candidate not in cache:
                        try:
                            data = _read(archive, candidate, min(SOUND_LIMIT, remaining))
                            remaining -= len(data)
                            cache[candidate] = store_sound(directory, data, resource.suffix)
                        except (KeyError, OSError, ValueError):
                            cache[candidate] = ""
                    if cache[candidate]:
                        step.settings = {**step.settings, "sound_asset": cache[candidate]}
                        break
    return remaining


class ProfileResources:
    def __init__(self, archive, directory, catalog):
        self.archive = archive
        self.directory = directory
        self.catalog = catalog
        self.cache = {}
        self.remaining = MAX_IMPORTED_RESOURCES

    def __call__(self, mapping):
        found = {}
        if not isinstance(mapping, dict) or len(mapping) > MAX_ACTION_RESOURCES:
            return found
        remaining = ACTION_RESOURCE_LIMIT
        for key, identity in mapping.items():
            if not valid_key(key) or not isinstance(identity, str):
                continue
            entry = self.catalog.get(identity)
            filename = entry.get("file") if isinstance(entry, dict) else None
            if not isinstance(filename, str) or PureWindowsPath(filename).drive:
                continue
            local = PurePosixPath(filename.replace("\\", "/"))
            if not local.name or local.is_absolute() or ".." in local.parts:
                continue
            member = PurePosixPath("Resources") / local
            if member not in self.cache:
                try:
                    data = _read(self.archive, member, min(RESOURCE_LIMIT, self.remaining, remaining))
                    target = store_resource(self.directory, local.name, data)
                except (KeyError, OSError, ValueError):
                    continue
                self.remaining -= len(data)
                self.cache[member] = target, len(data)
            target, size = self.cache[member]
            if size <= remaining:
                found[key] = target
                remaining -= size
        return found


def _package_metadata(archive):
    try:
        return _manifest(archive, PurePosixPath("package.json"))
    except (KeyError, TypeError, ValueError, zipfile.BadZipFile):
        return {}


def _required_plugins(package):
    required = package.get("RequiredPlugins")
    if not isinstance(required, list):
        return set()
    return {item for item in required if isinstance(item, str)
            and re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+", item)}


def _source_deck_id(value):
    if not isinstance(value, str):
        return ""
    return source_profile_uuid(value) or value


def profile_root_manifest(path):
    return path.name == "manifest.json" and path.parent.suffix.casefold() == ".sdprofile" and ".." not in path.parts


def profile_manifest_paths(archive):
    return {PurePosixPath(name) for name in archive.namelist()
            if name.endswith("/manifest.json") and ".." not in PurePosixPath(name).parts}


def _profile_roots(members):
    roots = sorted(member for member in members if profile_root_manifest(member))
    if not roots or len(members) > MAX_PROFILE_MANIFESTS:
        raise ValueError(f"Expected a Stream Deck profile archive with up to {MAX_PROFILE_MANIFESTS} manifests")
    return roots


def _profile_device(manifest, fallback=None):
    device = manifest.get("Device")
    device = device if isinstance(device, dict) else {}
    model = source_device_model(device.get("Model")) or source_device_model(fallback)
    return model, _source_deck_id(device.get("UUID"))


@dataclass(frozen=True)
class ArchiveProfileEntry:
    manifest: PurePosixPath
    name: str
    model: str


def elgato_archive_profiles(path):
    """List the profiles from root manifests before unpacking their actions or assets."""
    with zipfile.ZipFile(path) as archive:
        roots = _profile_roots(profile_manifest_paths(archive))
        fallback = _package_metadata(archive).get("DeviceModel") if len(roots) == 1 else None
        entries = []
        for root in roots:
            manifest = _manifest(archive, root)
            name = manifest.get("Name")
            model, _ = _profile_device(manifest, fallback)
            layout = ELGATO_LAYOUTS.get(model.upper())
            entries.append(ArchiveProfileEntry(root, name if isinstance(name, str) and name else Path(path).stem,
                                               layout.name if layout is not None else model))
        return entries


def read_profiles(path, image_dir=None, *, sound_dir=None, resource_dir=None, source_name=None,
                  selected_roots=None, include_linked=False):
    """Import profile archives and original Stream Deck layouts."""
    if isinstance(path, (str, PathLike)) and Path(path).suffix.casefold() == CLASSIC_LAYOUT_EXTENSION:
        image_store = (lambda data: store_image(image_dir, data)) if image_dir is not None else None
        return [read_classic_layout(path, image_store, MEDIA, name=source_name)]
    if source_name is None:
        source_name = Path(path).stem
    profiles = []
    steps = []
    with zipfile.ZipFile(path) as archive:
        package = _package_metadata(archive)
        required_plugins = _required_plugins(package)
        members = profile_manifest_paths(archive)
        roots = _profile_roots(members)
        queued_roots = set(roots if selected_roots is None else selected_roots)
        if not queued_roots or not queued_roots <= set(roots):
            raise ValueError("Select profiles from the current archive before importing")
        pending = deque(root for root in roots if root in queued_roots)
        linked_roots = defaultdict(list)
        if include_linked:
            for root in roots:
                if identity := source_profile_uuid(root.parent.stem):
                    linked_roots[identity].append(root)
        fallback = package.get("DeviceModel") if len(roots) == 1 else None
        images = {}
        sounds = {}
        remaining_sound = MAX_IMPORTED_SOUND
        catalog = {}
        resource_manifest = PurePosixPath("Resources/manifest.json")
        if (sound_dir is not None or resource_dir is not None) and resource_manifest in members:
            data = _manifest(archive, resource_manifest).get("resources")
            catalog = data if isinstance(data, dict) else {}
        resources = ProfileResources(archive, resource_dir, catalog) if resource_dir is not None else None
        while pending:
            root_member = pending.popleft()
            root = root_member.parent
            manifest = _manifest(archive, root_member)
            metadata = _optional_object(manifest.get("Pages"), "Page metadata", root_member)
            page_order = metadata.get("Pages") or []
            if not isinstance(page_order, list) or not all(isinstance(item, str) for item in page_order):
                raise TypeError(f"Page order must be a list of page identifiers in {root_member}")
            source_model, source_deck = _profile_device(manifest, fallback)
            source_layout = ELGATO_LAYOUTS.get(source_model.upper())
            neo = source_layout is not None and source_layout.infobar
            pages = {}
            for member in sorted(members):
                if member == root_member and ("Controllers" in manifest or "Actions" in manifest):
                    page_id, content = "home", manifest
                elif member.parent.parent == root / "Profiles":
                    page_id, content = profile_folder(member.parent.name), _manifest(archive, member)
                else:
                    continue
                name = content.get("Name")
                page = Page(name if isinstance(name, str) else "", id=page_id)
                page.icon = _archive_image(content.get("Icon"), member.parent, root, archive, image_dir, images,
                                           allow_svg=True)
                controllers = content.get("Controllers") or [
                    {"Type": "Keypad", "Actions": content.get("Actions", {})}
                ]
                if not isinstance(controllers, list):
                    raise TypeError(f"Controllers must be a list in {member}")
                for controller in controllers:
                    if controller is None:
                        continue
                    if not isinstance(controller, dict):
                        raise TypeError(f"Expected a controller object in {member}")
                    kind = controller.get("Type")
                    if not isinstance(kind, str):
                        continue
                    if kind not in {"Encoder", "Keypad", "Neo", "Infobar"} and not (neo and kind == "{Invalid}"):
                        continue
                    actions = _optional_object(controller.get("Actions"), f"{kind} actions", member)
                    if kind == "Encoder":
                        routes = _optional_object(controller.get("Routers"), "Encoder routes", member)
                        routed_dials = set()
                        if source_model.upper() == GALLEON_100_MODEL:
                            for dial in range(source_layout.dials):
                                stack = _routed_dial_stack(dial, actions, routes, member.parent, root, archive,
                                                           image_dir, images, resources)
                                if stack is not None:
                                    page.dial_stacks[str(dial)] = stack
                                    routed_dials.add(dial)
                        for dial, action in _encoder_slots(actions, routes):
                            if dial in routed_dials or action is None:
                                continue
                            if not isinstance(action, dict):
                                raise TypeError(f"Encoder action {dial + 1} must be an object in {member}")
                            if action.get("UUID") in {DIAL_STACK, ACTION_WHEEL}:
                                stack = _dial_stack(action, member.parent, root, archive, image_dir, images, resources)
                                if stack is not None:
                                    page.dial_stacks[str(dial)] = stack
                                    continue
                            for mode, binding in _dial_bindings(action, member.parent, root, archive, image_dir,
                                                                images, resources):
                                page.dials[f"{dial}:{mode}"] = binding
                    elif kind == "Keypad":
                        for coordinate, action in actions.items():
                            if action is None or not re.fullmatch(r"[0-9]{1,2},[0-9]{1,2}", coordinate):
                                continue
                            if not isinstance(action, dict):
                                raise TypeError(f"Keypad action {coordinate} must be an object in {member}")
                            x, y = map(int, coordinate.split(","))
                            page.keys[f"{x},{y}"] = _action(action, member.parent, root, archive, image_dir,
                                                            images, keypad=True, resources=resources)
                    elif ((kind in {"Neo", "Infobar"} or (neo and kind == "{Invalid}" and page.infobar is None))
                          and (infobar := import_infobar(actions, legacy=kind == "{Invalid}", resources=resources))):
                        page.infobar = infobar
                pages[page_id] = page

            order = [profile_folder(i) for i in page_order]
            root_pages = [pages[i] for i in dict.fromkeys(order) if i in pages]
            default = metadata.get("Default")
            pinned = None
            if root_pages and isinstance(default, str):
                pin_id = profile_folder(default)
                if pin_id not in order:
                    pinned = pages.get(pin_id)
            for page in pages.values():
                for binding in page.bindings():
                    for target in binding.walk():
                        if target.kind == "page" and (child := pages.get(target.value)) and child is not pinned:
                            if child.parent != PINNED_PARENT:
                                child.parent = PINNED_PARENT if page is pinned else page.id
                            child.name = child.name or target.title
            if not root_pages:
                root_pages = [p for p in pages.values() if not p.parent]
            for page in pages.values():
                if page.parent:
                    exits = [binding for binding in page.keys.values()
                             if binding.kind == "back" and binding.folder_exit_ms is not None]
                    first = page.keys.get("0,0")
                    default = first if any(binding is first for binding in exits) else (exits[0] if exits else None)
                    if default and default.folder_exit_ms != STAY_IN_FOLDER:
                        page.folder_exit_ms = default.folder_exit_ms
                    for binding in exits:
                        binding.folder_exit_ms = None
            _resolve_page_jumps(pages, order or [p.id for p in root_pages])
            if sound_dir is not None:
                remaining_sound = _resolve_sounds(pages, root, archive, sound_dir, sounds, catalog, remaining_sound)
            folders = [p for p in pages.values() if p not in root_pages and p is not pinned]
            all_pages = root_pages + folders
            for index, page in enumerate(all_pages, 1):
                page.name = page.name or f"Page {index}"
            name = manifest.get("Name")
            profile = Profile(name if isinstance(name, str) and name else source_name,
                              source_uuid=source_profile_uuid(root.stem),
                              source_model=source_model,
                              source_application=source_application_name(manifest.get("AppIdentifier")),
                              windows_application=windows_profile_application(manifest.get("AppIdentifier")))
            if pinned is not None:
                pinned.id, pinned.name = PINNED_PARENT, profile.pinned.name
                profile.pinned = pinned
            if all_pages:
                profile.pages = all_pages
                current = metadata.get("Current")
                if (isinstance(current, str) and current and (selected := pages.get(profile_folder(current)))
                        is not None and selected is not pinned):
                    profile.page_id = selected.id
            profiles.append(profile)
            for binding in profile.bindings():
                for step in binding.walk():
                    # A matching Windows deck ID refers to the source deck.
                    if (step.kind == "switch_profile" and source_deck and "target_deck" not in step.settings
                            and _source_deck_id(step.settings.get("DeviceUUID")) == source_deck):
                        step.settings["target_deck"] = ""
                    if step.kind in {"switch_profile", "toggle_panel"}:
                        field = "ProfileUUID" if step.kind == "switch_profile" else "ProfileID"
                        targets = linked_roots.get(source_profile_uuid(step.settings.get(field)), ())
                        if len(targets) == 1 and targets[0] not in queued_roots:
                            queued_roots.add(targets[0])
                            pending.append(targets[0])
                    steps.append(step)
    owners = {}
    for step in steps:
        if step.kind == "plugin" and step.plugin_source.get("UUID"):
            metadata = set(step.plugin_source.items())
            owners.setdefault(step.value, metadata).intersection_update(metadata)
    for step in steps:
        if step.kind == "switch_profile" and (target := switch_profile_target(step, profiles)):
            step.value = target.id
        if step.kind == "toggle_panel" and (identity := panel_profile(step.settings, profiles)):
            step.settings[PANEL_PROFILE] = identity
        if step.kind != "plugin" or step.plugin_source.get("UUID"):
            continue
        if step.value in owners:
            metadata = dict(owners[step.value])
            if metadata.get("UUID"):
                step.plugin_source = {**metadata, **step.plugin_source, "UUID": metadata["UUID"]}
        elif required_plugins:
            owner = step.value
            while owner and owner not in required_plugins:
                owner = owner.rpartition(".")[0]
            if owner:
                step.plugin_source["UUID"] = owner
    return profiles
