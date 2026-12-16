"""Translate StreamController page exports into editable native controls."""

import json
from collections import defaultdict
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
from pathlib import PurePosixPath
from zipfile import ZipFile

from .backup import MAX_ARCHIVE_BYTES, MAX_ASSETS, MAX_WORKSPACE
from .importer import MAX_IMAGE, MAX_MANIFEST, MAX_PROFILE_MANIFESTS, store_image
from .media_players import MEDIA_DIAL_ROLES
from .model import KEY_ADDRESS, MAX_STEPS, Binding, Page, Profile
from .profile_setup import STREAMCONTROLLER_PAGE, setup_issues
from .profile_sharing import distinct_profile_name, save_import

PAGE_FORMAT = "streamcontroller-page"
PAGES_FORMAT = "streamcontroller-pages"
INPUTS = ("keys", "dials", "touchscreens")
PREFIX = "com_jonasthim_"
KEY_ACTIONS = {
    "VolumeStreamDeckPlus": {"MuteMaster": "mute", "OutputCycle": "audio_output_cycle"},
    "SpotifyDeck": {"PlayPause": "play", "NextTrack": "next_track", "PrevTrack": "prev_track",
                    "Shuffle": "media_shuffle", "Repeat": "media_repeat", "NowPlaying": "media_now_playing"},
    "DeckNavigation": {"GoBack": "page_history", "Home": "page_home"},
    "HomeAssistantDeck": {"RoomKey": "ha_room", "SceneKey": "ha_scene", "ToggleKey": "ha_toggle",
                          "SensorKey": "ha_sensor", "CycleKey": "ha_cycle"},
    "ClaudeCodeDeck": {"ContinueKey": "claude_continue", "UsageKey": "claude_usage"},
    "SystemDeck": {"Lock": "session_lock", "ScreenOff": "screen_off", "KeepAwake": "keep_awake",
                   "Sleep": "session_sleep", "LogOut": "session_logout", "Restart": "session_restart",
                   "ShutDown": "session_shutdown"},
}
RACK_ACTIONS = {
    "MixerRack": ("VolumeStreamDeckPlus", "audio_mixer", "MixerDial", "Open application mixer"),
    "SpotifyRack": ("SpotifyDeck", "media_rack", "SpotifyDial", "Open Spotify controls"),
    "SessionRack": ("ClaudeCodeDeck", "claude_rack", "SessionDial", "Open Claude Code sessions"),
    "RoomRack": ("HomeAssistantDeck", "ha_room_channel", "RoomDial", "Open Home Assistant room"),
}
SPOTIFY = {"media_player": "spotify"}


def as_object(value):
    return value if isinstance(value, dict) else {}


def text(value):
    return value.strip() if isinstance(value, str) else ""


def bundle_manifest(archive):
    try:
        info = archive.getinfo("manifest.json")
    except KeyError:
        return {}
    return as_object(json.loads(read_member(archive, info, MAX_MANIFEST)))


def is_streamcontroller_export(path):
    suffix = path.suffix.casefold()
    if suffix in (".scpage", ".json"):
        return True
    if suffix != ".zip":
        return False
    with ZipFile(path) as archive:
        if bundle_manifest(archive).get("format") in (PAGE_FORMAT, PAGES_FORMAT):
            return True
        members = backup_members(archive)
        return bool(members and is_page(json.loads(read_member(archive, members[0], MAX_MANIFEST))))


def read_member(archive, info, limit):
    if info.file_size > limit:
        raise ValueError(f"{PurePosixPath(info.filename).name} exceeds the import limit")
    return archive.read(info)


def backup_members(archive):
    members = archive.infolist()
    if (not 1 <= len(members) <= MAX_PROFILE_MANIFESTS
            or sum(member.file_size for member in members) > MAX_WORKSPACE
            or any("/" in member.filename or "\\" in member.filename or not member.filename.endswith(".json")
                   for member in members)):
        return []
    return members


def is_page(data):
    return isinstance(data, dict) and any(isinstance(data.get(group), dict) for group in INPUTS)


def exported_pages(path, archive):
    if archive is None:
        with path.open("rb") as source:
            data = source.read(MAX_WORKSPACE + 1)
        if len(data) > MAX_WORKSPACE:
            raise ValueError("The page export exceeds the import limit")
        document = as_object(json.loads(data))
        return {path.stem: document} if is_page(document) else document

    infos = archive.infolist()
    if (len(infos) > MAX_ASSETS + MAX_PROFILE_MANIFESTS + 2
            or sum(item.file_size for item in infos) > MAX_ARCHIVE_BYTES):
        raise ValueError("The page bundle exceeds the import limits")
    if len(infos) != len({item.filename for item in infos}):
        raise ValueError("The page bundle contains duplicate paths")
    manifest = bundle_manifest(archive)
    bundle_type = manifest.get("format")
    if path.suffix.casefold() == ".zip" and bundle_type not in (PAGE_FORMAT, PAGES_FORMAT):
        return {PurePosixPath(member.filename).stem: json.loads(read_member(archive, member, MAX_MANIFEST))
                for member in backup_members(archive)}
    names = manifest.get("pages")
    if (bundle_type not in (PAGE_FORMAT, PAGES_FORMAT) or manifest.get("version") != 1
            or not isinstance(names, list) or not 1 <= len(names) <= MAX_PROFILE_MANIFESTS
            or any(not isinstance(name, str) or not name.strip() or name in (".", "..")
                   or "/" in name or "\\" in name for name in names) or len(names) != len(set(names))
            or (bundle_type == PAGE_FORMAT and len(names) != 1)):
        raise ValueError("Invalid StreamController page bundle")
    entries = (["page.json"] if bundle_type == PAGE_FORMAT else [f"pages/{name}.json" for name in names])
    members = [archive.getinfo(entry) for entry in entries]
    if sum(member.file_size for member in members) > MAX_WORKSPACE:
        raise ValueError("The page bundle contains too much profile data")
    return {name: json.loads(read_member(archive, member, MAX_MANIFEST))
            for name, member in zip(names, members, strict=True)}


def current_state(control):
    states = as_object(as_object(control).get("states"))
    return as_object(states.get("0", next(iter(states.values()), {})))


def actions_at(state):
    actions = state.get("actions", [])
    if not isinstance(actions, list) or len(actions) > MAX_STEPS:
        raise ValueError("Invalid StreamController action list")
    return (action for item in actions if (action := as_object(item)) and text(action.get("id")))


def action_name(action):
    identity = text(action.get("id"))
    plugin, _, name = identity.removeprefix(PREFIX).partition("::")
    return (plugin if identity.startswith(PREFIX) else ""), name, identity


def page_link(value, names):
    name = text(value).replace("\\", "/").rpartition("/")[2].removesuffix(".json")
    if target := names.get(name):
        return Binding("page", target.name, target.id)
    return Binding("page", name, settings={STREAMCONTROLLER_PAGE: name} if name else {})


def key_binding(action, names):
    plugin, name, identity = action_name(action)
    settings = as_object(action.get("settings"))
    if plugin == "DeckNavigation" and name == "GoToPage":
        return page_link(settings.get("page"), names)
    if plugin == "VolumeStreamDeckPlus":
        if name in ("VolumeUp", "VolumeDown"):
            return Binding("volume", value="5" if name == "VolumeUp" else "-5")
        if name == "MuteMic":
            return Binding("audio_device", "Microphone mute", settings={"audio_kind": "input", "audio_target": "",
                                                                          "audio_operation": "toggle"})
    if plugin == "SystemDeck" and name == "LaunchApp":
        app = text(settings.get("app"))
        return Binding("app", value=app if app.endswith(".desktop") and not any(c in app for c in "/\\\0") else "",
                       settings={"focus_existing": True})
    if plugin == "ClaudeCodeDeck" and name == "SessionKey":
        slot = str(settings.get("slot", "1"))
        if slot in ("1", "2", "3", "4"):
            return Binding("claude_session", f"Claude session {slot}",
                           settings={"claude_slot": int(slot), "claude_running_only": True})
    if kind := KEY_ACTIONS.get(plugin, {}).get(name):
        value = text(settings.get("area" if name == "RoomKey" else "entity")) if plugin == "HomeAssistantDeck" else ""
        if kind == "claude_continue":
            return Binding(kind, settings={"claude_running_only": True})
        return Binding(kind, value=value, settings=SPOTIFY.copy() if plugin == "SpotifyDeck" else {})
    return Binding("unavailable", name or identity, identity)


def key_actions(state, names):
    press, hold = [], []
    for action in actions_at(state):
        plugin, name, _ = action_name(action)
        settings = as_object(action.get("settings"))
        binding = key_binding(action, names)
        legacy_link = settings.get("page-link-gesture")
        if plugin == "SpotifyDeck" and name == "NowPlaying" and legacy_link in ("press", "hold"):
            (hold if legacy_link == "hold" else press).append(page_link(settings.get("page-link"), names))
            if legacy_link == "press":
                continue
        remaps = as_object(action.get("event-assignments"))
        if not remaps or any(remaps.get(event) for event in ("Key Down", "Key Up", "Key Short Up")):
            press.append(binding)
        if any(remaps.get(event) for event in ("Key Hold Start", "Key Hold Stop")):
            hold.append(binding)
    if not press and not hold:
        return None
    if len(press) + len(hold) > 1 and any(item.kind in {"session_sleep", "session_logout", "session_restart",
                                                        "session_shutdown"} for item in (*press, *hold)):
        identities = [action_name(action)[2] for action in actions_at(state)]
        return Binding("unavailable", "Review combined power action", ", ".join(identities))

    if hold:
        if len(press) > 1 or len(hold) > 1:
            identities = [action_name(action)[2] for action in actions_at(state)]
            return Binding("unavailable", "Review combined gesture actions", ", ".join(identities))
        return Binding("key_gestures", steps=[press[0] if press else Binding(), Binding(), hold[0]])
    return Binding("sequence", steps=press) if len(press) > 1 else press[0]


def dial_bindings(action, spotify_position, room):
    plugin, name, identity = action_name(action)
    settings = as_object(action.get("settings"))
    if plugin == "VolumeStreamDeckPlus" and name == "MixerDial":
        return {"press": Binding("audio_mixer_channel")}
    if plugin == "HomeAssistantDeck" and name == "RoomDial":
        return {"press": Binding("ha_room_channel", value=room)}
    if plugin == "ClaudeCodeDeck" and name == "SessionDial":
        return {"press": Binding("claude_session_channel")}
    if plugin == "SpotifyDeck" and name == "SpotifyDial":
        role = text(settings.get("role"))
        if role not in MEDIA_DIAL_ROLES:
            role = MEDIA_DIAL_ROLES[spotify_position % len(MEDIA_DIAL_ROLES)]
        return {"press": Binding("media_dial", settings={**SPOTIFY, "media_dial_role": role})}
    for rack_plugin, kind, dial, title in RACK_ACTIONS.values():
        if (rack_plugin, dial) == (plugin, name) and dial != "SpotifyDial":
            return {"press": Binding(kind, title,
                                     settings={"mixer_include_system": True, "mixer_include_microphone": True}
                                     if kind == "audio_mixer" else {})}
    return {"press": Binding("unavailable", name or identity, identity)}


def apply_face(binding, state, archive, images):
    labels = as_object(state.get("labels"))
    caption = text(as_object(labels.get("bottom")).get("text")) or text(as_object(labels.get("center")).get("text"))
    reference = text(as_object(state.get("media")).get("path"))
    image = ""
    if archive is not None and reference.startswith("assets/"):
        member = PurePosixPath(reference)
        if len(member.parts) != 2 or ".." in member.parts or "\\" in reference:
            raise ValueError("Invalid bundled artwork path")
        image = store_image(images, read_member(archive, archive.getinfo(reference), MAX_IMAGE),
                            svg=member.suffix.casefold() == ".svg")
    return replace(binding, title=caption or binding.title, image=image)


def populate_page(page, data, names, archive, images):
    notes = []
    seen = set()
    for coordinate, control in as_object(data.get("keys")).items():
        address = coordinate.replace("x", ",")
        if not KEY_ADDRESS.fullmatch(address) or address in seen:
            raise ValueError("Invalid StreamController key address")
        seen.add(address)
        state = current_state(control)
        if binding := key_actions(state, names):
            page.keys[address] = apply_face(binding, state, archive, images)
        if len(as_object(as_object(control).get("states"))) > 1:
            notes.append(f"{page.name} · Key {address} has additional StreamController states to review.")
    room = next((item.value for binding in page.keys.values() for item in binding.walk()
                 if item.kind == "ha_room" and item.value), "")
    dials = as_object(data.get("dials"))
    if any(len(index) > 2 or not index.isascii() or not index.isdecimal() or str(int(index)) != index for index in dials):
        raise ValueError("Invalid StreamController dial index")
    spotify_position = 0
    for index in sorted(dials, key=int):
        state = current_state(dials[index])
        actions = tuple(actions_at(state))
        if len(actions) == 1:
            bindings = dial_bindings(actions[0], spotify_position, room)
            page.dials.update({f"{index}:{slot}": binding for slot, binding in bindings.items()})
            if bindings["press"].kind == "media_dial":
                spotify_position += 1
        elif actions:
            identities = [action_name(action)[2] for action in actions]
            page.dials[f"{index}:press"] = Binding("unavailable", "Review combined dial actions", ", ".join(identities))
    racks = {}
    for control in as_object(data.get("touchscreens")).values():
        for action in actions_at(current_state(control)):
            plugin, name, identity = action_name(action)
            rack = RACK_ACTIONS.get(name)
            if rack and rack[0] == plugin:
                if name == "MixerRack" and any(item.kind == "audio_mixer_channel" for item in page.dials.values()):
                    notes.append(f"{page.name} · Use the mixer dials to adjust audio without leaving the page.")
                    continue
                if name == "SpotifyRack" and any(item.settings.get("media_dial_role") for item in page.dials.values()):
                    notes.append(f"{page.name} · The Spotify dials and live strip stay on this page.")
                    continue
                if name == "RoomRack" and any(item.kind == "ha_room_channel" for item in page.dials.values()):
                    notes.append(f"{page.name} · Room keys select the lights and switches on this page’s dials.")
                    continue
                if name == "SessionRack" and any(item.kind == "claude_session_channel" for item in page.dials.values()):
                    notes.append(f"{page.name} · The session dials show running Claude Code sessions on this page.")
                    continue
                if not any(item.kind == rack[1] for item in page.dials.values()) and name != "RoomRack":
                    settings = SPOTIFY.copy() if name == "SpotifyRack" else {}
                    if name == "MixerRack":
                        settings = {"mixer_include_system": True, "mixer_include_microphone": True}
                    racks.setdefault(name, Binding(rack[1], rack[3], settings=settings))
                notes.append(f"{page.name} · Use native controls for {rack[3].removeprefix('Open ')}.")
            else:
                notes.append(f"{page.name} · Review unsupported strip action {identity}.")
    return racks.values(), notes


def prepare_streamcontroller_import(path, staging, workspace, plugins, *, include_setup=True):
    manager = nullcontext() if path.suffix.casefold() == ".json" else ZipFile(path)
    with manager as archive:
        document = exported_pages(path, archive)
        if (not document or len(document) > MAX_PROFILE_MANIFESTS
                or any(not name.strip() or not is_page(data) for name, data in document.items())):
            raise ValueError("No valid StreamController pages found")
        names = {name: Page(name) for name in document}
        home = next((page for name, page in names.items() if name.casefold() in ("home", "default")), None)
        pages = [*names.values()] if home is None else [home, *(page for page in names.values() if page is not home)]
        profile = Profile(distinct_profile_name(path.stem, {item.name for item in workspace.profiles}), pages=pages)
        notes = []
        for name, data in document.items():
            page = names[name]
            racks, issues = populate_page(page, data, names, archive, staging.images)
            notes.extend(issues)
            if racks:
                extra = Page(f"{page.name} · Native controls")
                extra.keys = {f"{index},0": binding for index, binding in enumerate(racks)}
                # Put the extra controls next to the source page without moving an existing key.
                pages.insert(pages.index(page) + 1, extra)
        if any(page.dials for page in pages):
            profile.preview_model = "Stream Deck +"
        if archive is None or bundle_manifest(archive).get("format") not in (PAGE_FORMAT, PAGES_FORMAT):
            notes.append("Use a .scpage or an Export All bundle to include key artwork.")
        contents = [f"{profile.name} · {len(pages)} pages", *(page.name for page in pages)]
        if include_setup:
            notes.extend(f"{issue.location} · {issue.title}. {issue.message}" for issue in setup_issues(
                profile, [profile, *workspace.profiles], plugins, panels=workspace.virtual_panels))
    return [profile], contents, notes


def append_streamcontroller_pages(destination, imported):
    profile = deepcopy(destination)
    pages = deepcopy(imported.pages)
    if profile.readonly or {item.id for item in profile.pages}.intersection(item.id for item in pages):
        raise ValueError("Choose an editable profile and review these pages again before importing")
    choices = defaultdict(list)
    for page in (*profile.pages, *pages):
        choices[page.name].append(page.id)
    names = {page.name for page in profile.pages}
    for page in pages:
        page.name = distinct_profile_name(page.name, names)
    profile.pages.extend(pages)
    repaired = 0
    for binding in profile.bindings():
        for item in binding.walk():
            name = text(item.settings.get(STREAMCONTROLLER_PAGE))
            if item.kind == "page" and not item.value and name and len(choices[name]) == 1:
                item.value = choices[name][0]
                item.settings = {key: value for key, value in item.settings.items() if key != STREAMCONTROLLER_PAGE}
                repaired += 1
    return profile, pages, repaired


def save_streamcontroller_append(store, workspace, profile, *, deck_layout=None):
    if not any(item.id == profile.id and not item.readonly for item in workspace.profiles):
        raise ValueError("The destination profile is unavailable")
    staged = replace(workspace, profiles=[profile if item.id == profile.id else item for item in workspace.profiles],
                     profile_id=profile.id, deck_assignments=workspace.deck_assignments.copy(),
                     undo=workspace.undo.copy(), redo=workspace.redo.copy())
    if deck_layout is not None:
        staged.remember_deck(deck_layout)
    save_import(store, workspace, staged, "append StreamController pages")
