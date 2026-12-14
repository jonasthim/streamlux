"""Compatibility with the OBS integration bundled in Elgato Stream Deck 5.2."""

ELGATO_OBS = "com.elgato.streamdeck.obs"
ELGATO_OBS_OWNER = {"UUID": ELGATO_OBS, "Name": "OBS integration", "Version": "1.0"}
ELGATO_OBS_ACTIONS = {
    f"{ELGATO_OBS}.scene": ("obs_scene", "Scene"),
    f"{ELGATO_OBS}.mixeraudio": ("obs_mute", "Mixer Audio"),
    f"{ELGATO_OBS}.source": ("obs_source", "Source"),
    f"{ELGATO_OBS}.record": ("obs_record", "Record"),
    f"{ELGATO_OBS}.stream": ("obs_stream", "Stream"),
}
TARGET_FIELDS = {"sceneCollection", "sceneId", "sceneItemId", "sourceId"}


def elgato_obs_kind(action, settings):
    if not isinstance(action, str) or action not in ELGATO_OBS_ACTIONS or not isinstance(settings, dict):
        return None
    if settings.keys() - TARGET_FIELDS:
        return None
    kind, _ = ELGATO_OBS_ACTIONS[action]
    if kind in {"obs_record", "obs_stream"}:
        return kind if all(value == "" for value in settings.values()) else None
    if all(isinstance(value, str) or key == "sceneItemId" and type(value) is int
           for key, value in settings.items()):
        return kind
    return None


def original_obs(kind, settings):
    original = settings.get("elgato_obs")
    if isinstance(original, dict):
        action, source = original.get("action"), original.get("settings")
        if elgato_obs_kind(action, source) == kind:
            return action, source
    return None
