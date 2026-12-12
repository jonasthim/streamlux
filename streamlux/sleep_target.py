"""Resolve Sleep action targets on Linux and preserve Windows device IDs."""

ELGATO_SLEEP = "com.elgato.streamdeck.system.sleep"
ALL_DECKS = "all"
SLEEP_TARGET = "sleep_target"


def sleep_target(settings):
    if SLEEP_TARGET in settings:
        target = settings[SLEEP_TARGET]
        return target if isinstance(target, str) else None
    if "DeviceUUID" not in settings:
        return ""
    return ALL_DECKS if settings["DeviceUUID"] == "" else None


def windows_sleep_target(settings):
    if "DeviceUUID" in settings:
        original = settings["DeviceUUID"]
        if isinstance(original, str):
            return original
    elif sleep_target(settings) == ALL_DECKS:
        return ""
    raise ValueError("Choose All connected decks to export a Sleep action without an original Windows deck")
