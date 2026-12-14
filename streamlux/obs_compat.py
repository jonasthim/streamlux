"""Compatibility with OBS assignments from older Elgato Stream Deck releases."""

from dataclasses import dataclass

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
CLASSIC_OBS_FIELDS = ("sceneCollectionName", "sceneName", "sourceName", "sourceIdStr")
CLASSIC_RECORD = "KAT_GAME_CAPTURE_TOGGLE_RECORDING"
CLASSIC_STREAM = "KAT_GAME_CAPTURE_TOGGLE_STREAMING"
CLASSIC_COMMENTARY = "KAT_GAME_CAPTURE_TOGGLE_LIVE_COMMENTARY"
CLASSIC_GAME_CAPTURE_STATES = {
    CLASSIC_RECORD: "obs_record",
    CLASSIC_STREAM: "obs_stream",
    CLASSIC_COMMENTARY: "obs_mute",
}
CLASSIC_OBS_REPLACEMENTS = {
    "KAT_OBS_TOGGLE_MIC": ("OBS microphone", "obs_mute"),
    "KAT_OBS_TOGGLE_AUDIO": ("OBS desktop audio", "obs_mute"),
    "KAT_OBS_TOGGLE_IMAGE": ("OBS image", "obs_source"),
}
OBS_TARGET_COLLECTION = "obs_target_collection"
OBS_STATE_APPEARANCES = "obs_state_appearances"
OBS_KEY_OUTPUTS = {
    "obs_record": "record",
    "obs_stream": "stream",
    "obs_stream_start": "stream",
    "obs_stream_stop": "stream",
    "obs_replay_start": "replay",
    "obs_replay_stop": "replay",
    "obs_replay_save": "replay",
}
OUTPUT_KEY_STATES = {
    "record": ("Recording", "Stopped"),
    "stream": ("Streaming", "Stopped"),
    "replay": ("Buffering", "Stopped"),
}
OBS_KEY_STATES = {
    "obs_scene": ("On air", "Off air"),
    "obs_mute": ("Unmuted", "Muted"),
    "obs_source": ("Visible", "Hidden"),
    **{kind: OUTPUT_KEY_STATES[output] for kind, output in OBS_KEY_OUTPUTS.items()},
}


def classic_obs(kind, settings):
    return kind in {"obs_scene", "obs_mute", "obs_source"} and isinstance(settings.get("classic_obs"), dict)


def obs_state_appearances(kind, settings):
    return kind in OBS_KEY_STATES and (settings.get(OBS_STATE_APPEARANCES) is True or classic_obs(kind, settings))


def classic_obs_settings(config):
    fields = {key: value for key in CLASSIC_OBS_FIELDS
              if isinstance(value := config.get(key), str) and value.strip() and "\0" not in value}
    return {"classic_obs": fields} if fields else {}


@dataclass(frozen=True)
class ClassicObsTarget:
    kind: str
    collection: str
    scene: str
    source: str

    @classmethod
    def from_binding(cls, binding):
        kind = binding.kind
        if kind == "unavailable" and (replacement := CLASSIC_OBS_REPLACEMENTS.get(binding.value)):
            _, kind = replacement
        if not classic_obs(kind, binding.settings):
            return None
        stored = binding.settings["classic_obs"]
        fields = classic_obs_settings(stored).get("classic_obs", {})
        target = cls(kind, *(fields.get(field, "") for field in CLASSIC_OBS_FIELDS[:3]))
        return target if target.description else None

    @property
    def name(self):
        return self.scene if self.kind == "obs_scene" else self.source

    @property
    def description(self):
        parts = (self.collection, self.scene) if self.kind == "obs_scene" else (self.collection, self.scene, self.source)
        return " · ".join(filter(None, parts))

    @property
    def can_match(self):
        return bool(self.collection and self.name and (self.kind != "obs_source" or self.scene))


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
