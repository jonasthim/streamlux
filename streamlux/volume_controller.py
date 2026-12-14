"""Volume Controller settings shared by profile import and export."""

ELGATO_VOLUME_ACTION = "elgato_volume_action"
VOLUME_OUTPUT = "com.elgato.volume-controller.output-device-control"
VOLUME_CONTROLLER = {
    VOLUME_OUTPUT: "output",
    "com.elgato.volume-controller.input-device-control": "input",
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
