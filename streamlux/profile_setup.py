"""Locate profile assignments that need local setup."""

from dataclasses import dataclass

from .actions import ACTIONS, APPLICATION_ACTIONS, return_scene_target
from .classic_layout import (
    CLASSIC_COMMENTARY,
    CLASSIC_FLASHBACK,
    CLASSIC_FLASHBACK_LENGTHS,
    CLASSIC_MONITOR,
    CLASSIC_PASTE,
    CLASSIC_RECORD,
    CLASSIC_SCENE,
    CLASSIC_SCREENSHOT,
    CLASSIC_STREAM,
    CLASSIC_TIPEEE_ELEMENT,
    CLASSIC_TWITCH_MESSAGE,
    CLASSIC_TWITCH_SLOW,
    CLASSIC_TWITCH_SUBSCRIBERS,
    CLASSIC_TWITCH_VIEWERS,
    CLASSIC_X_POST,
    classic_scene_number,
)
from .home_assistant import HA_ACTIONS, validate_entity
from .key_macro import CLASSIC_MACRO, KEY_MACRO, macro_events
from .obs_compat import CLASSIC_OBS_REPLACEMENTS, OBS_INPUT_MUTE_STATES, ClassicObsTarget
from .panel_target import MAIN_PANEL, panel_profile, panel_target
from .profile_controls import ControlLocation, profile_controls
from .profile_switch import switch_deck_id, switch_page_id, switch_profile_target
from .sleep_target import sleep_target
from .system_monitor import SYSTEM_NETWORK, interface_name
from .text_paste import DEFAULT_PASTE, validate_text
from .twitch import channel_login
from .twitch_chat import TWITCH_CHAT_ACTIONS, chat_settings
from .volume_controller import manual_volume_name
from .web_links import browser_target, website_url
from .x_post import X_ACCOUNT, X_COMPOSE, X_PUBLISH, compose_url, post_text, valid_account_id

STREAMCONTROLLER_PAGE = "streamcontroller_page"


@dataclass(frozen=True)
class SetupIssue(ControlLocation):
    title: str
    message: str


def application_setup(profile):
    if profile.source_application and not profile.application_id:
        return f"Originally linked to {profile.source_application}. Choose the corresponding Linux application."
    return ""


def binding_setup(binding, group, profile, available, plugins, panels):
    kind, settings = binding.kind, binding.settings
    if kind in HA_ACTIONS:
        try:
            validate_entity(kind, binding.value)
        except ValueError as error:
            return f"{str(error).rstrip('.')}."
    if kind == "unavailable":
        if binding.value == CLASSIC_FLASHBACK:
            seconds = settings.get("classic_flashback_seconds")
            if type(seconds) is not int or seconds not in CLASSIC_FLASHBACK_LENGTHS:
                return "Choose OBS save replay and set the duration in OBS."
            minutes = seconds // 60
            length = f"{seconds} seconds" if not minutes else f"{minutes} minute" + ("s" if minutes > 1 else "")
            return f"Original clip length was {length}. Choose OBS save replay and set the duration in OBS."
        if binding.value == CLASSIC_SCREENSHOT:
            return "Choose OBS save scene screenshot to capture the active OBS program scene."
        if binding.value == CLASSIC_SCENE:
            number = classic_scene_number(settings)
            source = f"Original Game Capture scene {number}. " if number else ""
            return f"{source}Choose a local OBS scene and an optional return scene."
        if binding.value == CLASSIC_COMMENTARY:
            return "Choose OBS toggle input mute and select your commentary microphone."
        if binding.value == CLASSIC_RECORD:
            return "Choose OBS toggle recording to use the recording output configured in OBS."
        if binding.value == CLASSIC_STREAM:
            return "Choose OBS toggle streaming to use the stream destination configured in OBS."
        if binding.value == CLASSIC_TIPEEE_ELEMENT:
            scene, element = settings.get("sceneId"), settings.get("sourceId")
            source = (f"Original TipeeeStream scene {scene}, element {element}. "
                      if type(scene) is int and scene > 0 and type(element) is int and element > 0 else "")
            return f"{source}Assign a scene element from your TipeeeStream account."
        if binding.value == CLASSIC_TWITCH_VIEWERS:
            return "Choose Twitch viewers and connect your Twitch account in Settings."
        if binding.value == CLASSIC_TWITCH_MESSAGE:
            return "Choose Twitch chat message and enable sending chat messages in Twitch settings."
        if binding.value == CLASSIC_TWITCH_SLOW:
            return "Choose Twitch slow chat and enable chat moderation in Twitch settings."
        if binding.value == CLASSIC_TWITCH_SUBSCRIBERS:
            return "Choose Twitch subscriber-only chat and enable chat moderation in Twitch settings."
        if binding.value == CLASSIC_X_POST:
            return "Choose Compose post on X to open the saved draft in a browser."
        if binding.value == CLASSIC_MONITOR:
            return "Choose CPU usage, Memory usage, Network traffic, or World clock for the original Monitor key."
        if binding.value == CLASSIC_PASTE:
            return "Choose Paste text and enter the text for this key."
        if binding.value == CLASSIC_MACRO:
            return "Choose Keyboard macro and record the keys for this assignment."
        if replacement := CLASSIC_OBS_REPLACEMENTS.get(binding.value):
            _, kind = replacement
            hint = ClassicObsTarget.from_binding(binding)
            source = f"Original OBS target · {hint.description}. " if hint else ""
            return f"{source}Choose {ACTIONS[kind][0]} and confirm the target in OBS."
        return "Choose a Linux action for this assignment."
    if kind in APPLICATION_ACTIONS and not binding.value:
        return "Choose an installed Linux application."
    if kind == "file" and not binding.value:
        return "Choose a local file or folder."
    if kind == "sound" and not (binding.value or settings.get("sound_asset")):
        return "Choose a local sound file."
    if kind == "audio_device" and settings.get("audio_reassign") is True:
        return "Choose a Linux audio device."
    if kind == "audio_app" and not settings.get("audio_target"):
        name = manual_volume_name(settings)
        return f"Imported application · {name}. Choose a Linux playback application." if name else "Choose a playback application."
    if kind == "hotkey" and not binding.value:
        return "Choose a keyboard shortcut."
    if kind == KEY_MACRO:
        try:
            if not macro_events(settings):
                return "Record keys for this keyboard macro."
        except ValueError as error:
            return f"{str(error).rstrip('.')}."
    if kind == "paste_text":
        try:
            validate_text(binding.value, settings.get("paste_shortcut", DEFAULT_PASTE))
        except ValueError as error:
            return f"{str(error).rstrip('.')}."
    if kind == "window_layout" and not binding.value:
        return "Choose a window layout."
    if kind in {"obs_scene", "obs_preview_scene", "obs_source", *OBS_INPUT_MUTE_STATES} and not binding.value:
        target = {"obs_scene": "scene", "obs_preview_scene": "Preview scene",
                  "obs_source": "scene source"}.get(kind, "audio input")
        if hint := ClassicObsTarget.from_binding(binding):
            instruction = "Match it in OBS or choose" if hint.can_match else "Choose"
            return f"Original OBS target · {hint.description}. {instruction} a local {target}."
        return f"Choose a local OBS {target}."
    if kind == "obs_scene":
        try:
            return_scene_target(binding.value, settings)
        except ValueError as error:
            return f"{error}."
    if kind == "tipeee_trigger" and not binding.value:
        return "Choose a TipeeeStream scene element."
    if kind in TWITCH_CHAT_ACTIONS:
        try:
            channel_login(binding.value)
            chat_settings(kind, settings)
        except ValueError as error:
            return f"{error}."
    if kind in {X_COMPOSE, X_PUBLISH}:
        try:
            if kind == X_COMPOSE:
                compose_url(binding.value)
                browser_target(settings)
            else:
                post_text(binding.value)
                if not valid_account_id(settings.get(X_ACCOUNT)):
                    return "Choose the X account for this action."
        except ValueError as error:
            return f"{str(error).rstrip('.')}."
    if kind == SYSTEM_NETWORK:
        try:
            interface_name(binding.value)
        except ValueError as error:
            return f"{error}."
    if kind == "url":
        try:
            website_url(binding.value, scheme="http")
            browser_target(settings)
        except ValueError as error:
            return f"{str(error).rstrip('.')}."
    if kind == "page" and not any(page.id == binding.value for page in profile.pages):
        source = settings.get(STREAMCONTROLLER_PAGE)
        if isinstance(source, str) and source:
            return f"Original StreamController destination · {source}. Choose, create, or import its destination page."
        return "Choose an available destination page."
    if kind == "switch_profile":
        target = switch_profile_target(binding, available)
        if target is None:
            return "Choose an available destination profile."
        if switch_deck_id(settings) is None:
            return "Choose a local destination deck."
        if switch_page_id(binding, target) is None:
            return "Choose an available destination page."
    if kind == "sleep_deck" and sleep_target(settings) is None:
        return "Choose a local deck to put to sleep."
    if kind == "toggle_panel":
        target = panel_target(settings)
        if target is None or target not in {"", MAIN_PANEL} and target not in panels:
            return "Choose a local on-screen panel."
        destination = panel_profile(settings, available)
        if destination != "" and not any(item.id == destination for item in available):
            return "Choose an available profile to open on this panel."
        if destination == "" and target in panels and not any(
                item.id == panels[target].profile_id for item in available):
            return "Choose a profile for this saved on-screen panel in Settings or set Profile when opening."
    if kind == "plugin":
        group = "keys" if group == "dials" and binding.dial_keypad else group
        if plugins.action_name(binding.value) is None:
            owner = binding.plugin_source.get("Name") or binding.plugin_source.get("UUID")
            return f"Install {owner}." if owner else f"Install an SDK plugin that provides {binding.value}."
        if not plugins.supports(group, binding.value):
            return "Choose an SDK action that supports this control."
    return ""


def setup_issues(profile, available, plugins, *, panels=None):
    panels = panels or {}
    for control, group, binding in profile_controls(profile):
        if message := binding_setup(binding, group, profile, available, plugins, panels):
            title = binding.title
            if not title and binding.kind in APPLICATION_ACTIONS:
                title = binding.settings.get("app_name")
            title = title or ACTIONS.get(binding.kind, (binding.value,))[0]
            yield SetupIssue(control.page, control.group, control.address, control.layer, control.steps,
                             control.location, title, message)
