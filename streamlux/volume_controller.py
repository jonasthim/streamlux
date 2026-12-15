"""Volume Controller settings shared by profile import and export."""

import re
from dataclasses import replace
from pathlib import PureWindowsPath

from .actions import signed_step

ELGATO_VOLUME_ACTION = "elgato_volume_action"
ELGATO_MANUAL_VOLUME = "elgato_manual_volume"
ELGATO_AUTO_VOLUME = "elgato_auto_volume"
VOLUME_PLUGIN = "com.elgato.volume-controller"
VOLUME_AUTO = VOLUME_PLUGIN + ".auto-detection"
VOLUME_MANUAL = VOLUME_PLUGIN + ".manual-detection"
VOLUME_OUTPUT = VOLUME_PLUGIN + ".output-device-control"
VOLUME_CONTROLLER = {
    VOLUME_OUTPUT: "output",
    VOLUME_PLUGIN + ".input-device-control": "input",
}


def volume_action_for_kind(kind):
    return next((action for action, target in VOLUME_CONTROLLER.items() if target == kind), None)


def original_volume_action(settings):
    device = settings.get("deviceId")
    if not isinstance(device, str) or not device.strip() or "\0" in device:
        return None
    if ELGATO_VOLUME_ACTION not in settings:
        return volume_action_for_kind(settings.get("audio_kind"))
    action = settings[ELGATO_VOLUME_ACTION]
    return action if isinstance(action, str) and action in VOLUME_CONTROLLER else None


def manual_volume_target(settings):
    app = settings.get("application") if isinstance(settings, dict) else None
    executable = app.get("executableFile") if isinstance(app, dict) else None
    return executable if isinstance(executable, str) and executable.strip() and "\0" not in executable else None


def original_manual_volume(settings):
    source = settings.get(ELGATO_MANUAL_VOLUME)
    return source if manual_volume_target(source) else None


def manual_volume_name(settings):
    if source := original_manual_volume(settings):
        app = source["application"]
        name = app.get("displayName")
        if isinstance(name, str) and name.strip():
            return name.strip()
        return PureWindowsPath(app["executableFile"]).name
    return ""


def auto_volume_settings():
    return {ELGATO_AUTO_VOLUME: True, "mixer_include_system": True}


def volume_encoder_press(binding):
    return replace(binding, value="", settings={**binding.settings, "audio_operation": "toggle"})


def reverse_volume_step(binding):
    binding.value = str(-int(binding.value))
    if ELGATO_VOLUME_ACTION in binding.settings:
        binding.settings["volumeStep"] = binding.value


def _volume_amount(value, minimum):
    if not isinstance(value, (str, int)) or not re.fullmatch(r"[+-]?[0-9]{1,3}", str(value).strip()):
        return None
    number = int(value)
    return str(number) if minimum <= number <= 100 else None


def import_device_volume(action, source, *, encoder, keypad):
    operation = source.get("action")
    legacy_turn = operation is None and not keypad
    settings = dict(source)
    if operation == "adjust" or legacy_turn:
        step = _volume_amount(source.get("volumeStep"), 1 if encoder or legacy_turn else -100)
        if not (encoder or legacy_turn) and step in (None, "0"):
            return None
        operation, amount = "adjust", step or "5"
        settings["volumeStep"] = amount
    elif operation == "set":
        amount = _volume_amount(source.get("volume"), 0)
        if amount is None:
            return None
    elif operation == "mute":
        operation, amount = "toggle", ""
    else:
        return None
    device = source.get("deviceId") or "default"
    return "audio_device", amount, {
        **settings, ELGATO_VOLUME_ACTION: action, "deviceId": device,
        "audio_kind": VOLUME_CONTROLLER[action], "audio_target": "",
        "audio_operation": operation, "audio_reassign": device != "default",
    }


def export_device_volume(binding, settings):
    if binding.kind == "volume":
        return {**settings, "action": "adjust", "volumeStep": str(signed_step(binding.value))}
    operation = binding.settings.get("audio_operation")
    if operation == "toggle":
        return {**settings, "action": "mute"}
    if operation == "adjust" and (step := _volume_amount(binding.value, -100)) not in (None, "0"):
        return {**settings, "action": operation, "volumeStep": step}
    if operation == "set" and (amount := _volume_amount(binding.value, 0)) is not None:
        return {**settings, "action": operation, "volume": amount}
    return None


def import_manual_volume(source, *, encoder):
    target = manual_volume_target(source)
    controller = "Encoder" if encoder else "Keypad"
    if not target or source.get("controller", controller) != controller:
        return None
    mode = "adjust" if encoder else source.get("volumeChange")
    if mode == "adjust":
        amount = _volume_amount(source.get("volumeStep"), 1 if encoder else -100)
        if amount in (None, "0"):
            return None
    elif mode == "set":
        amount = _volume_amount(source.get("volume"), 0)
        if amount is None:
            return None
    elif mode == "mute":
        mode, amount = "toggle", ""
    else:
        return None
    system = target == "System"
    return ("audio_device" if system else "audio_app"), amount, {
        ELGATO_MANUAL_VOLUME: source,
        "audio_kind": "output" if system else "application",
        "audio_operation": mode,
        "audio_target": "",
    }


def export_manual_volume(binding, *, dial_step=None):
    kind, settings = binding.kind, binding.settings
    if kind not in {"volume", "audio_app", "audio_device"}:
        return None
    mode = "adjust" if kind == "volume" else settings.get("audio_operation")
    if (source := original_manual_volume(settings)) is None:
        return None
    if dial_step is not None:
        step = _volume_amount(dial_step, 1)
        return {**source, "controller": "Encoder", "volumeStep": step} if step is not None else None
    if mode == "toggle":
        return {**source, "controller": "Keypad", "volumeChange": "mute"}
    value = str(signed_step(binding.value)) if kind == "volume" else binding.value
    if mode == "adjust" and (step := _volume_amount(value, -100)) not in (None, "0"):
        return {**source, "controller": "Keypad", "volumeChange": mode, "volumeStep": step}
    if mode == "set" and (amount := _volume_amount(value, 0)) is not None:
        return {**source, "controller": "Keypad", "volumeChange": mode, "volume": amount}
    return None
