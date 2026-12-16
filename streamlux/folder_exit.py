"""Folder and action exit settings."""

MAX_EXIT_MS = 60_000
STAY_IN_FOLDER = -1


def valid_exit_delay(value, *, override=False):
    return value is None or (type(value) is int
                             and (STAY_IN_FOLDER if override else 0) <= value <= MAX_EXIT_MS)


def can_exit_folder(kind):
    return kind not in {"empty", "unavailable", "page", "back", "page_history", "page_home", "previous", "next",
                        "delay", "page_indicator"}


def elgato_exit_delay(data):
    if not isinstance(data, dict):
        return None
    enabled, delay = data.get("Enabled"), data.get("Delay")
    if enabled is False:
        return STAY_IN_FOLDER
    if enabled is True and type(delay) is int and valid_exit_delay(delay * 1000):
        return delay * 1000
    return None
