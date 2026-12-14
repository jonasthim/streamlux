"""Compatibility with OBS assignments from Elgato Stream Deck profiles."""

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
OBS_INPUT_MUTE_STATES = {"obs_mute": None, "obs_input_unmute": False, "obs_input_mute": True}
LEGACY_OBS_MULTI_KINDS = {
    "obs_mute": ("obs_input_unmute", "obs_input_mute"),
    "obs_record": ("obs_record_start", "obs_record_stop"),
    "obs_stream": ("obs_stream_start", "obs_stream_stop"),
}
LEGACY_OBS_SOURCE_MODES = ("Show", "Hide")
OBS_STUDIO_MODE_ACTION = "com.elgato.obsstudio.studiomode"
OBS_STUDIO_TAKE_ACTION = "com.elgato.obsstudio.transitionstudio"
OBS_STUDIO_OWNER = {"UUID": "com.elgato.obsstudio", "Name": "OBS Studio", "Version": "3.0.2.30"}
OBS_OUTPUT_IMPORTS = {
    "com.elgato.obsstudio.record": ("Record", "obs_record", ("obs_record_start", "obs_record_stop")),
    "com.elgato.obsstudio.stream": ("Stream", "obs_stream", ("obs_stream_start", "obs_stream_stop")),
    "com.elgato.obsstudio.replaybuffer": ("Replay Buffer", "obs_replay_toggle", ("obs_replay_start", "obs_replay_stop")),
    "com.elgato.obsstudio.replaybuffer.save": ("Replay Buffer Save", "obs_replay_save", ()),
}
OBS_OUTPUT_EXPORTS = {
    kind: (action, name, variants)
    for action, (name, toggle, variants) in OBS_OUTPUT_IMPORTS.items()
    for kind in (toggle, *variants)
}
OBS_OUTPUT_HOLD = "obs_output_hold"
OBS_OUTPUT_HOLD_KINDS = {"obs_record", "obs_stream"}
OBS_OUTPUT_HOLD_MS = 1000
OBS_STUDIO_MODES = {"obs_studio_mode": None, "obs_studio_enable": True, "obs_studio_disable": False}
OBS_STUDIO_STATES = ("obs_studio_enable", "obs_studio_disable")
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
    "obs_record_start": "record",
    "obs_record_stop": "record",
    "obs_stream": "stream",
    "obs_stream_start": "stream",
    "obs_stream_stop": "stream",
    "obs_replay_start": "replay",
    "obs_replay_toggle": "replay",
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
    "obs_preview_scene": ("In Preview", "Outside Preview"),
    **{kind: ("Unmuted", "Muted") for kind in OBS_INPUT_MUTE_STATES},
    "obs_source": ("Visible", "Hidden"),
    **{kind: OUTPUT_KEY_STATES[output] for kind, output in OBS_KEY_OUTPUTS.items()},
    **{kind: ("Studio mode on", "Studio mode off") for kind in OBS_STUDIO_MODES},
    "obs_studio_take": ("Studio mode on", "Studio mode off"),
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


def legacy_obs_multi(action, settings, state):
    if type(state) is not int or state not in (0, 1):
        return None
    kind = elgato_obs_kind(action, settings)
    if kind in LEGACY_OBS_MULTI_KINDS:
        return LEGACY_OBS_MULTI_KINDS[kind][state], {}
    if kind == "obs_source":
        return kind, {"obs_visibility": LEGACY_OBS_SOURCE_MODES[state]}
    if kind == "obs_scene" and state == 0:
        return kind, {}
    return None


def legacy_obs_multi_state(action, kind, settings):
    key_kind, _ = ELGATO_OBS_ACTIONS[action]
    variants = LEGACY_OBS_MULTI_KINDS.get(key_kind, ())
    if kind in variants:
        return variants.index(kind)
    if kind == key_kind == "obs_source" and (mode := settings.get("obs_visibility")) in LEGACY_OBS_SOURCE_MODES:
        return LEGACY_OBS_SOURCE_MODES.index(mode)
    if kind == key_kind == "obs_scene":
        return 0
    return None


def modern_obs_output(action, settings):
    if not isinstance(action, str) or not isinstance(settings, dict):
        return None
    output = OBS_OUTPUT_IMPORTS.get(action)
    if not settings or (output and output[1] in OBS_OUTPUT_HOLD_KINDS
                        and settings.keys() == {"longpress"} and type(settings["longpress"]) is bool):
        return output
    return None


def obs_output_hold(kind, settings):
    return kind in OBS_OUTPUT_HOLD_KINDS and settings.get(OBS_OUTPUT_HOLD) is True


def original_obs(kind, settings):
    original = settings.get("elgato_obs")
    if isinstance(original, dict):
        action, source = original.get("action"), original.get("settings")
        if kind in OBS_STUDIO_MODES and action == OBS_STUDIO_MODE_ACTION and source == {}:
            return action, source
        if kind == "obs_studio_take" and action == OBS_STUDIO_TAKE_ACTION and source == {}:
            return action, source
        if (output := modern_obs_output(action, source)) and kind in (output[1], *output[2]):
            return action, source
        key_kind = elgato_obs_kind(action, source)
        if key_kind is not None and (kind == key_kind or kind in LEGACY_OBS_MULTI_KINDS.get(key_kind, ())):
            return action, source
    return None
