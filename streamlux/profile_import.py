"""Prepare Elgato profiles and identify bindings that need local setup."""

from .actions import ACTIONS, APPLICATION_ACTIONS
from .importer import read_profiles
from .layouts import ELGATO_LAYOUTS
from .model import KEY_GESTURES
from .profile_sharing import distinct_profile_name
from .profile_switch import switch_deck_id, switch_page_id, switch_profile_target
from .sleep_target import sleep_target
from .web_links import browser_target, website_url

DIAL_INPUT = {"press": "Press", "cw": "Clockwise", "ccw": "Counterclockwise"}


def describe_bindings(page):
    for address, binding in page.keys.items():
        yield f"Key {address}", "keys", binding
    for address, binding in page.dials.items():
        index, _, mode = address.partition(":")
        yield f"Dial {int(index) + 1} · {DIAL_INPUT[mode]}", "dials", binding
    for index, stack in page.dial_stacks.items():
        for layer, bindings in enumerate(stack.layers, 1):
            for mode, binding in bindings.items():
                control = f"Dial {int(index) + 1} · Layer {layer}"
                yield f"{control} · {DIAL_INPUT[mode]}", "keys" if stack.wheel else "dials", binding
    if page.infobar is not None:
        yield "Infobar", "infobar", page.infobar


def binding_setup(binding, group, profile, available, plugins):
    kind, settings = binding.kind, binding.settings
    if kind == "unavailable":
        return "Choose a Linux action for this assignment."
    if kind in APPLICATION_ACTIONS and not binding.value:
        return "Choose an installed Linux application."
    if kind == "file" and not binding.value:
        return "Choose a local file or folder."
    if kind == "sound" and not (binding.value or settings.get("sound_asset")):
        return "Choose a local sound file."
    if kind == "audio_device" and settings.get("audio_reassign") is True:
        return "Choose a Linux audio device."
    if kind == "hotkey" and not binding.value:
        return "Choose a keyboard shortcut."
    if kind == "window_layout" and not binding.value:
        return "Choose a window layout."
    if kind == "url":
        try:
            website_url(binding.value, scheme="http")
            browser_target(settings)
        except ValueError as error:
            return f"{str(error).rstrip('.')}."
    if kind == "page" and not any(page.id == binding.value for page in profile.pages):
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
    if kind == "plugin":
        group = "keys" if group == "dials" and binding.dial_keypad else group
        if plugins.action_name(binding.value) is None:
            owner = binding.plugin_source.get("Name") or binding.plugin_source.get("UUID")
            return f"Install {owner}." if owner else f"Install an SDK plugin that provides {binding.value}."
        if not plugins.supports(group, binding.value):
            return "Choose an SDK action that supports this control."
    return ""


def setup_notes(binding, group, label, profile, available, plugins):
    if issue := binding_setup(binding, group, profile, available, plugins):
        name = binding.title
        if not name and binding.kind in APPLICATION_ACTIONS:
            name = binding.settings.get("app_name")
        name = name or ACTIONS.get(binding.kind, (binding.value,))[0]
        yield f"{label} · {name}. {issue}"
    for index, step in enumerate(binding.steps, 1):
        if binding.kind == "key_gestures":
            child, slot = "gestures", KEY_GESTURES[index - 1]
        elif binding.kind in {"sequence_switch", "hotkey_switch"}:
            child, slot = group, f"State {index}"
        else:
            child, slot = "multi", f"Step {index}"
        yield from setup_notes(step, child, f"{label} · {slot}", profile, available, plugins)


def prepare_elgato_import(path, staging, workspace, plugins):
    profiles = read_profiles(path, staging.images, sound_dir=staging.sounds, resource_dir=staging.resources)
    available = [*profiles, *workspace.profiles]
    names = {profile.name for profile in workspace.profiles}
    contents, notes = [], []
    for profile in profiles:
        profile.name = distinct_profile_name(profile.name, names)
        layout = ELGATO_LAYOUTS.get(profile.source_model.upper())
        model = layout.name if layout is not None else profile.source_model
        pages = sum(not page.parent for page in profile.pages)
        folders = len(profile.pages) - pages
        details = f"{profile.name} · {pages} {'page' if pages == 1 else 'pages'}"
        if folders:
            details += f" · {folders} {'folder' if folders == 1 else 'folders'}"
        contents.append(f"{details} · {model}" if model else details)
        for page in (*profile.pages, profile.pinned):
            for control, group, binding in describe_bindings(page):
                notes.extend(setup_notes(binding, group, f"{profile.name} · {page.name} · {control}",
                                         profile, available, plugins))
    return profiles, contents, notes
