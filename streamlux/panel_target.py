"""Resolve the destination of a toggle on-screen controls action."""

from .profile_switch import source_profile_uuid

MAIN_PANEL = "main"
PANEL_TARGET = "panel_target"
PANEL_PROFILE = "panel_profile"


def panel_target(settings):
    if PANEL_TARGET in settings:
        target = settings[PANEL_TARGET]
        return target if isinstance(target, str) else None
    return "" if settings.get("DeviceID", "") == "" else None


def panel_profile(settings, profiles):
    if PANEL_PROFILE in settings:
        identity = settings[PANEL_PROFILE]
        return identity if isinstance(identity, str) else None
    original = settings.get("ProfileID", "")
    if original == "":
        return ""
    if identity := source_profile_uuid(original):
        matching = [profile.id for profile in profiles if profile.source_uuid == identity]
        if len(matching) == 1:
            return matching[0]
    return None


def windows_panel_settings(settings):
    original = {key: settings[key] for key in ("DeviceID", "ProfileID") if key in settings}
    if any(not isinstance(value, str) for value in original.values()):
        raise ValueError("The original Windows panel target is invalid")
    if any(original.values()) or (panel_target(settings) == "" and panel_profile(settings, ()) == ""):
        return original
    raise ValueError("This toggle targets a Streamlux panel or profile. Choose This panel with its current profile for Windows.")
