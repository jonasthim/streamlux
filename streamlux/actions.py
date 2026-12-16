import os
import shlex
from pathlib import PureWindowsPath

from .key_macro import KEY_MACRO
from .web_links import website_url

PLAYBACK_ACTIONS = ("play", "prev_track", "next_track", "media_stop")
MEDIA_PLAY_PAUSE = ("media_now_playing", "media_cover")
MEDIA_PLAYER_ACTIONS = (*PLAYBACK_ACTIONS, "media_seek", "media_restart", "media_volume", "media_mute", "media_shuffle", "media_repeat",
                        *MEDIA_PLAY_PAUSE)
SYSTEM_SESSION_ACTIONS = ("session_lock", "screen_off", "keep_awake", "session_sleep", "session_logout",
                          "session_restart", "session_shutdown")
SYSTEM_HOLD_ACTIONS = frozenset(SYSTEM_SESSION_ACTIONS[3:])
CLAUDE_USAGE_CAPTION = "Claude usage"

# label, icon, color, value label
ACTIONS = {
    "empty": ("Unassigned", "list-add-symbolic", "neutral", ""),
    "url": ("Open website", "web-browser-symbolic", "iris", "Website URL"),
    "tutorial": ("Open Streamlux help", "help-browser-symbolic", "iris", ""),
    "app": ("Launch application", "application-x-executable-symbolic", "mint", "Application"),
    "close_app": ("Close application windows", "window-close-symbolic", "mint", "Application"),
    "window_layout": ("Place focused window", "view-restore-symbolic", "mint", "Window placement"),
    "command": ("Run program", "utilities-terminal-symbolic", "mint", "Program and arguments"),
    "hotkey": ("Keyboard shortcut", "input-keyboard-symbolic", "mint", "Shortcut"),
    KEY_MACRO: ("Keyboard macro", "input-keyboard-symbolic", "mint", ""),
    "hotkey_switch": ("Keyboard shortcut switch", "input-keyboard-symbolic", "mint", "First shortcut"),
    "paste_text": ("Paste text", "edit-paste-symbolic", "mint", "Text"),
    "type_text": ("Type text", "input-keyboard-symbolic", "mint", "Text"),
    "scroll": ("Mouse wheel", "input-mouse-symbolic", "mint", ""),
    "sound": ("Play sound", "audio-x-generic-symbolic", "iris", "Audio"),
    "stop_sound": ("Stop soundboard", "media-playback-stop-symbolic", "iris", ""),
    "obs_scene": ("OBS switch scene", "view-grid-symbolic", "iris", "OBS scene name"),
    "obs_mute": ("OBS toggle input mute", "audio-volume-muted-symbolic", "mint", "OBS input name"),
    "obs_input_mute": ("OBS mute input", "audio-volume-muted-symbolic", "mint", "OBS input name"),
    "obs_input_unmute": ("OBS unmute input", "audio-volume-high-symbolic", "mint", "OBS input name"),
    "obs_source": ("OBS source visibility", "view-reveal-symbolic", "iris", ""),
    "obs_stream": ("OBS toggle streaming", "network-transmit-symbolic", "iris", ""),
    "obs_stream_start": ("OBS start streaming", "media-playback-start-symbolic", "mint", ""),
    "obs_stream_stop": ("OBS stop streaming", "media-playback-stop-symbolic", "amber", ""),
    "obs_record": ("OBS toggle recording", "media-record-symbolic", "amber", ""),
    "obs_record_start": ("OBS start recording", "media-record-symbolic", "amber", ""),
    "obs_record_stop": ("OBS stop recording", "media-playback-stop-symbolic", "amber", ""),
    "obs_replay_toggle": ("OBS toggle replay buffer", "media-playlist-repeat-symbolic", "iris", ""),
    "obs_replay_start": ("OBS start replay buffer", "media-playback-start-symbolic", "mint", ""),
    "obs_replay_stop": ("OBS stop replay buffer", "media-playback-stop-symbolic", "amber", ""),
    "obs_replay_save": ("OBS save replay", "document-save-symbolic", "iris", ""),
    "obs_screenshot": ("OBS save scene screenshot", "camera-photo-symbolic", "iris", ""),
    "obs_studio_mode": ("OBS toggle Studio Mode", "view-dual-symbolic", "iris", ""),
    "obs_studio_enable": ("OBS enable Studio Mode", "view-dual-symbolic", "mint", ""),
    "obs_studio_disable": ("OBS disable Studio Mode", "view-dual-symbolic", "amber", ""),
    "obs_preview_scene": ("OBS select Preview scene", "view-grid-symbolic", "iris", "OBS scene name"),
    "obs_studio_take": ("OBS take Preview live", "go-next-symbolic", "mint", ""),
    "tipeee_trigger": ("TipeeeStream scene element", "view-reveal-symbolic", "iris", ""),
    "twitch_viewers": ("Twitch viewers", "view-reveal-symbolic", "iris", "Twitch channel"),
    "twitch_message": ("Twitch chat message", "mail-send-symbolic", "iris", ""),
    "twitch_slow": ("Twitch slow chat", "alarm-symbolic", "iris", ""),
    "twitch_subscribers": ("Twitch subscriber-only chat", "changes-prevent-symbolic", "iris", ""),
    "x_compose": ("Compose post on X", "document-edit-symbolic", "iris", ""),
    "x_publish": ("Publish post to X", "mail-send-symbolic", "iris", ""),
    "file": ("Open file", "folder-open-symbolic", "amber", "File or folder path"),
    "play": ("Play / pause", "media-playback-start-symbolic", "iris", ""),
    "next_track": ("Next track", "media-skip-forward-symbolic", "iris", ""),
    "prev_track": ("Previous track", "media-skip-backward-symbolic", "iris", ""),
    "media_stop": ("Stop playback", "media-playback-stop-symbolic", "iris", ""),
    "media_seek": ("Seek in track", "media-seek-forward-symbolic", "iris", "Seconds per step"),
    "media_restart": ("Restart track", "media-skip-backward-symbolic", "iris", ""),
    "media_volume": ("Adjust player volume", "audio-volume-high-symbolic", "mint", "Percent per step"),
    "media_mute": ("Toggle player mute", "audio-volume-muted-symbolic", "mint", ""),
    "media_shuffle": ("Toggle shuffle", "media-playlist-shuffle-symbolic", "iris", ""),
    "media_repeat": ("Cycle repeat mode", "media-playlist-repeat-symbolic", "iris", ""),
    "media_now_playing": ("Now playing", "audio-x-generic-symbolic", "iris", ""),
    "media_cover": ("Album artwork", "image-x-generic-symbolic", "iris", ""),
    "media_dial": ("Media player dial", "audio-x-generic-symbolic", "iris", ""),
    "media_rack": ("Open media controls", "audio-x-generic-symbolic", "iris", ""),
    "mute": ("Toggle mute", "audio-volume-muted-symbolic", "mint", ""),
    "volume": ("Adjust volume", "audio-volume-high-symbolic", "mint", "Percent per step"),
    "audio_device": ("Control audio device", "audio-volume-high-symbolic", "mint", ""),
    "audio_app": ("Control application audio", "audio-volume-high-symbolic", "mint", ""),
    "audio_mixer": ("Open application mixer", "audio-volume-high-symbolic", "mint", ""),
    "audio_mixer_channel": ("Application mixer channel", "audio-volume-high-symbolic", "mint", ""),
    "audio_output_cycle": ("Cycle audio output", "audio-speakers-symbolic", "mint", ""),
    "toggle_panel": ("Toggle on-screen controls", "input-dialpad-symbolic", "iris", ""),
    "brightness": ("Adjust brightness", "display-brightness-symbolic", "amber", "Percent per step"),
    "set_brightness": ("Set deck brightness", "display-brightness-symbolic", "amber", "Brightness (0–100%)"),
    "clock": ("World clock", "preferences-system-time-symbolic", "mint", "Time zones (comma-separated)"),
    "system_cpu": ("CPU usage", "utilities-system-monitor-symbolic", "mint", ""),
    "system_memory": ("Memory usage", "drive-harddisk-symbolic", "iris", ""),
    "system_network": ("Network traffic", "network-transmit-receive-symbolic", "mint", ""),
    "session_lock": ("Lock screen", "system-lock-screen-symbolic", "amber", ""),
    "screen_off": ("Blank screen", "display-brightness-symbolic", "amber", ""),
    "keep_awake": ("Keep computer awake", "weather-clear-symbolic", "amber", ""),
    "session_sleep": ("Suspend computer", "weather-clear-night-symbolic", "amber", ""),
    "session_logout": ("Log out", "system-log-out-symbolic", "amber", ""),
    "session_restart": ("Restart computer", "system-reboot-symbolic", "amber", ""),
    "session_shutdown": ("Shut down computer", "system-shutdown-symbolic", "amber", ""),
    "ha_toggle": ("Toggle Home Assistant entity", "system-switch-user-symbolic", "mint", "Entity ID"),
    "ha_on": ("Turn on Home Assistant entity", "media-playback-start-symbolic", "mint", "Entity ID"),
    "ha_off": ("Turn off Home Assistant entity", "media-playback-stop-symbolic", "mint", "Entity ID"),
    "ha_brightness": ("Adjust Home Assistant light", "display-brightness-symbolic", "mint", "Light entity ID"),
    "ha_cycle": ("Cycle Home Assistant brightness", "display-brightness-symbolic", "mint", "Light entity ID"),
    "ha_scene": ("Activate Home Assistant scene", "view-grid-symbolic", "mint", "Scene entity ID"),
    "ha_sensor": ("Home Assistant sensor", "utilities-system-monitor-symbolic", "mint", "Entity ID"),
    "ha_room": ("Open Home Assistant room", "folder-symbolic", "mint", "Area ID, name or dashboard room"),
    "ha_room_channel": ("Home Assistant room channel", "display-brightness-symbolic", "mint", "Default room (optional)"),
    "ha_room_toggle": ("Toggle Home Assistant room", "system-switch-user-symbolic", "mint", "Area ID, name or dashboard room"),
    "claude_session": ("Open Claude Code session", "utilities-terminal-symbolic", "iris", "Session ID (optional)"),
    "claude_session_channel": ("Claude Code session channel", "utilities-terminal-symbolic", "iris", ""),
    "claude_continue": ("Open waiting Claude Code session", "go-next-symbolic", "iris", ""),
    "claude_usage": ("Claude Code usage", "utilities-system-monitor-symbolic", "iris", "Session ID (optional)"),
    "claude_rack": ("Open Claude Code sessions", "utilities-terminal-symbolic", "iris", ""),
    "countdown": ("Countdown timer", "alarm-symbolic", "amber", "Duration (seconds)"),
    "sleep_deck": ("Sleep deck", "weather-clear-night-symbolic", "amber", ""),
    "page": ("Go to page", "folder-symbolic", "amber", "Destination"),
    "switch_profile": ("Switch profile", "view-grid-symbolic", "amber", ""),
    "next": ("Next page", "go-next-symbolic", "amber", ""),
    "previous": ("Previous page", "go-previous-symbolic", "amber", ""),
    "back": ("Parent page", "go-up-symbolic", "amber", ""),
    "page_history": ("Previous visited page", "go-previous-symbolic", "amber", ""),
    "page_home": ("Home page", "go-home-symbolic", "amber", ""),
    "sequence": ("Action sequence", "view-list-symbolic", "amber", ""),
    "sequence_switch": ("Action sequence switch", "view-list-symbolic", "amber", ""),
    "random_action": ("Random action", "media-playlist-shuffle-symbolic", "amber", ""),
    "key_gestures": ("Key gestures", "input-keyboard-symbolic", "mint", ""),
    "delay": ("Wait", "alarm-symbolic", "neutral", "Milliseconds"),
    "plugin": ("SDK action", "application-x-addon-symbolic", "iris", ""),
    "unavailable": ("Imported action", "dialog-warning-symbolic", "neutral", ""),
}

SWITCH_FACE_KINDS = {"hotkey_switch": "hotkey", "sequence_switch": "sequence"}
ACTION_CATEGORIES = {
    "Applications and files": ("app", "close_app", "window_layout", "command", "file", "url"),
    "Keyboard and mouse": ("hotkey", KEY_MACRO, "hotkey_switch", "paste_text", "type_text", "scroll"),
    "Audio and media": ("volume", "mute", "audio_device", "audio_app", "audio_mixer", "audio_mixer_channel", "audio_output_cycle",
                        *MEDIA_PLAYER_ACTIONS,
                        "media_dial", "media_rack", "sound", "stop_sound"),
    "OBS Studio": tuple(kind for kind in ACTIONS if kind.startswith("obs_")),
    "Streaming and social": tuple(kind for kind in ACTIONS if kind.startswith(("twitch_", "tipeee_", "x_"))),
    "Home Assistant": tuple(kind for kind in ACTIONS if kind.startswith("ha_")),
    "Claude Code": tuple(kind for kind in ACTIONS if kind.startswith("claude_")),
    "Profiles and pages": ("page", "back", "page_history", "page_home", "next", "previous", "switch_profile", "toggle_panel"),
    "Sequences and gestures": ("sequence", "sequence_switch", "random_action", "key_gestures", "delay"),
    "Deck and utilities": ("brightness", "set_brightness", "sleep_deck", "clock", "countdown", "system_cpu",
                           "system_memory", "system_network", *SYSTEM_SESSION_ACTIONS, "tutorial"),
}
ACTION_CATEGORY = {kind: category for category, kinds in ACTION_CATEGORIES.items() for kind in kinds}
APPLICATION_ACTIONS = {"app", "close_app"}
TEXT_ACTIONS = {"paste_text", "type_text"}
PASTE_LIMIT = 256 * 1024
OBS_RETURN_SCENE = "obs_return_scene"


def return_scene_target(scene, settings):
    target = settings.get(OBS_RETURN_SCENE, "")
    if not isinstance(target, str) or (target and not target.strip()):
        raise ValueError("Choose a valid OBS return scene")
    if target and target == scene:
        raise ValueError("Choose a different scene to return to")
    return target


def switch_next(binding):
    setting = "sequence_next" if binding.kind == "sequence_switch" else "shortcut_next"
    state = binding.settings.get(setting)
    return int(type(state) is int and state == 1)


def switch_face_title(face):
    fallback = "Action sequence" if face.kind == "sequence" else "Unassigned shortcut"
    return face.title or face.value or fallback


def dial_artwork_face(binding, *, wheel=False):
    if binding is None:
        return None
    if binding.kind in SWITCH_FACE_KINDS:
        return binding.steps[switch_next(binding)]
    return binding if binding.dial_keypad or wheel else None


COLORS = {
    "neutral": ("#19191c", "#a1a1aa"),
    "iris": ("#262b17", "#d2f65a"),
    "amber": ("#342918", "#ffb547"),
    "mint": ("#1e372c", "#70dbb1"),
}

ELGATO_BRIGHTNESS = "com.elgato.streamdeck.system.keybrightness"
ELGATO_BRIGHTNESS_OPERATIONS = {
    0: ("brightness", "10"), 1: ("brightness", "-10"),
    2: ("set_brightness", "100"), 3: ("set_brightness", "75"), 4: ("set_brightness", "50"),
    5: ("set_brightness", "25"), 6: ("set_brightness", "0"),
}
ELGATO_OPEN = "com.elgato.streamdeck.system.open"
ELGATO_OPEN_APP = "com.elgato.streamdeck.system.openapp"
ELGATO_CLOSE = "com.elgato.streamdeck.system.close"
ELGATO_PANEL_TOGGLE = "com.elgato.streamdeck.system.vsdtoggle"
ELGATO_TEXT = "com.elgato.streamdeck.system.text"
OPEN_APPLICATION_SUFFIXES = {".app", ".appimage", ".bat", ".cmd", ".com", ".desktop", ".exe", ".lnk"}
OPEN_APPLICATION_HINTS = {
    "calc": "Calculator",
    "chrome": "Google Chrome",
    "firefox": "Firefox",
    "mspaint": "Paint",
    "notepad": "Text Editor",
    "streamdeck": "Stream Deck",
    "wavelink": "Wave Link",
}


def elgato_text(settings):
    content = settings.get("text", settings.get("pastedText"))
    if not isinstance(content, str) or not content:
        return None
    typing = settings.get("typing_mode", settings.get("isTypingMode")) is True
    enter = settings.get("send_enter", settings.get("isSendingEnter")) is True
    return "type_text" if typing else "paste_text", content, {**settings, "send_enter": enter}


def elgato_path(settings):
    raw = settings.get("path")
    if not isinstance(raw, str) or not (target := raw.strip()) or "\x00" in target:
        return None
    if target[0] in {"'", '"'}:
        closing = target.find(target[0], 1)
        if closing < 2:
            return None
        target = target[1:closing]
    path = PureWindowsPath(target)
    app_bundle = next((part for part in path.parts if part.casefold().endswith(".app")), "")
    name = PureWindowsPath(app_bundle) if app_bundle else path
    return target, name


def elgato_close_settings(settings):
    record = elgato_path(settings)
    if record is None:
        return None
    _, name = record
    suggestion = OPEN_APPLICATION_HINTS.get(name.stem.casefold(), name.stem)
    return {**settings, "elgato_close": True, "app_name": suggestion}


def elgato_open_target(settings):
    record = elgato_path(settings)
    if record is None:
        return None
    target, name = record
    imported = {**settings, "elgato_open": True}
    if name.suffix.casefold() in OPEN_APPLICATION_SUFFIXES or target.casefold() in OPEN_APPLICATION_HINTS:
        suggestion = OPEN_APPLICATION_HINTS.get(name.stem.casefold(), name.stem)
        return "app", {**imported, "app_name": suggestion}
    return "file", imported


def windows_open_path(settings):
    record = elgato_path(settings)
    if record is None:
        return None
    target, _ = record
    path = PureWindowsPath(target)
    if path.is_absolute():
        return settings["path"]
    if (settings.get("elgato_open") is True and target == path.name and
            (target.casefold() in {"calc", "mspaint", "notepad"} or path.suffix.casefold() in {".exe", ".lnk"})):
        return settings["path"]
    return None


def elgato_open_app(settings):
    """Recover settings retained by both old and new profile imports."""
    if settings.get("elgato_open_app") is not True and not (
        isinstance(settings.get("app_name"), str) and ("long_press" in settings or "bring_to_front" in settings)
    ):
        return None
    fields = ("id", "app_name", "args", "bring_to_front", "bundle_id", "bundle_path",
              "exec", "is_bundle", "long_press", "source")
    return {name: settings[name] for name in fields if name in settings}


def hold_to_close(settings):
    if "hold_to_close" in settings:
        return settings["hold_to_close"] is True
    source = elgato_open_app(settings)
    return source is not None and source.get("long_press") == "quit"


def focus_existing_window(settings):
    if "focus_existing" in settings:
        return settings["focus_existing"] is True
    source = elgato_open_app(settings)
    return source is not None and source.get("bring_to_front") is True


def elgato_brightness_action(settings):
    operation = settings.get("actionIdx", 0)
    return ELGATO_BRIGHTNESS_OPERATIONS.get(operation) if type(operation) is int else None


def is_elgato_brightness_turn(binding):
    return bool(binding and binding.kind == "brightness" and binding.value == "5"
                and binding.settings.get("elgato_brightness_dial") is True)


def brightness_percent(value):
    value = value.strip()
    if value.isascii() and value.isdecimal() and len(value) <= 3:
        percent = int(value)
        if percent <= 100:
            return percent
    raise ValueError("Enter a whole brightness percentage from 0 to 100")


def step(value):
    return min(100, max(1, int(value or 5)))


def signed_step(value):
    value = value.strip()
    return -step(value[1:]) if value.startswith("-") else step(value)


def command(binding, direction):
    """Resolve a local desktop action to an argument vector."""
    kind, value = binding.kind, binding.value.strip()
    if kind == "url":
        args = ["xdg-open", website_url(value)]
    elif kind == "command":
        args = shlex.split(value)
        if not args:
            raise ValueError("Enter a program to run")
    elif kind == "file":
        path = os.path.abspath(os.path.expanduser(value))
        if not value or not os.path.exists(path):
            raise ValueError("Choose an existing file or folder")
        args = ["xdg-open", path]
    elif kind == "mute":
        args = ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"]
    elif kind == "volume":
        volume = signed_step(value) * direction
        args = ["wpctl", "set-volume", "--limit", "1.0", "@DEFAULT_AUDIO_SINK@",
                f"{abs(volume)}%{'+' if volume > 0 else '-'}"]
    else:
        raise ValueError(f"No command for {kind}")
    return args
