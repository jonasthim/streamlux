"""Resolve Switch Profile bindings and retained Elgato destinations."""

from uuid import UUID

ELGATO_SWITCH_PROFILE = "com.elgato.streamdeck.profile.rotate"


def source_profile_uuid(value):
    if isinstance(value, str) and value:
        try:
            identity = UUID(value)
        except ValueError:
            return ""
        if identity.int:
            return str(identity)
    return ""


def switch_profile_target(binding, profiles):
    if binding.value:
        return next((profile for profile in profiles if profile.id == binding.value), None)
    if identity := source_profile_uuid(binding.settings.get("ProfileUUID")):
        matches = [profile for profile in profiles if profile.source_uuid == identity]
        if len(matches) == 1:
            return matches[0]
    return None


def switch_deck_id(settings):
    """Return a local deck ID, an empty string for the source, or None for unresolved imports."""
    if "target_deck" in settings:
        value = settings["target_deck"]
        return value if isinstance(value, str) else None
    return None if settings.get("DeviceUUID") else ""


def switch_page_id(binding, profile):
    """An empty ID uses the saved page. None represents an unresolved explicit page."""
    if "target_page" in binding.settings:
        identifier = binding.settings["target_page"]
        if identifier == "" or any(page.id == identifier for page in profile.pages):
            return identifier
        return None
    index = binding.settings.get("PageIndex", 0)
    if type(index) is not int:
        return None
    if index == 0:
        return ""
    roots = [page.id for page in profile.pages if not page.parent]
    return roots[index - 1] if 1 <= index <= len(roots) else None
