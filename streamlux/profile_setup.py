"""Locate profile assignments that need local setup."""

from dataclasses import dataclass

from .actions import ACTIONS, APPLICATION_ACTIONS
from .infobar import INFOBAR_ADDRESS
from .model import KEY_GESTURES, Page
from .panel_target import MAIN_PANEL, panel_profile, panel_target
from .profile_switch import switch_deck_id, switch_page_id, switch_profile_target
from .sleep_target import sleep_target
from .web_links import browser_target, website_url

DIAL_INPUT = {"press": "Press", "cw": "Clockwise", "ccw": "Counterclockwise"}


@dataclass(frozen=True)
class SetupIssue:
    page: Page
    group: str
    address: str
    layer: int | None
    steps: tuple[int, ...]
    location: str
    title: str
    message: str


def application_setup(profile):
    if profile.source_application and not profile.application_id:
        return f"Originally linked to {profile.source_application}. Choose the corresponding Linux application."
    return ""


def setup_controls(page):
    for address, binding in page.keys.items():
        yield "keys", address, None, "keys", f"Key {address}", binding
    for address, binding in page.dials.items():
        index, _, mode = address.partition(":")
        yield "dials", address, None, "dials", f"Dial {int(index) + 1} · {DIAL_INPUT[mode]}", binding
    for index, stack in page.dial_stacks.items():
        plugin_group = "keys" if stack.wheel else "dials"
        for layer, bindings in enumerate(stack.layers):
            for mode, binding in bindings.items():
                control = f"Dial {int(index) + 1} · Layer {layer + 1} · {DIAL_INPUT[mode]}"
                yield "dials", f"{index}:{mode}", layer, plugin_group, control, binding
    if page.infobar is not None:
        yield "infobar", INFOBAR_ADDRESS, None, "infobar", "Infobar", page.infobar


def binding_setup(binding, group, profile, available, plugins, panels):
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


def setup_steps(binding, group, label, profile, available, plugins, panels, steps=()):
    if issue := binding_setup(binding, group, profile, available, plugins, panels):
        name = binding.title
        if not name and binding.kind in APPLICATION_ACTIONS:
            name = binding.settings.get("app_name")
        name = name or ACTIONS.get(binding.kind, (binding.value,))[0]
        yield steps, label, name, issue
    for index, step in enumerate(binding.steps):
        if binding.kind == "key_gestures":
            child, slot = "gestures", KEY_GESTURES[index]
        elif binding.kind in {"sequence_switch", "hotkey_switch"}:
            child, slot = group, f"State {index + 1}"
        else:
            child, slot = "multi", f"Step {index + 1}"
        yield from setup_steps(step, child, f"{label} · {slot}", profile, available, plugins, panels, (*steps, index))


def setup_issues(profile, available, plugins, *, panels=None):
    panels = panels or {}
    for page in (*profile.pages, profile.pinned):
        for group, address, layer, plugin_group, control, binding in setup_controls(page):
            for steps, location, title, message in setup_steps(
                binding, plugin_group, f"{page.name} · {control}", profile, available, plugins, panels
            ):
                yield SetupIssue(page, group, address, layer, steps, location, title, message)


def setup_editor_page(profile, issue):
    """Find a page that exposes this assignment through the regular editor."""
    if issue.page is not profile.pinned:
        return next((page for page in profile.pages if page is issue.page), None)
    if issue.group == "keys":
        return next((page for page in (profile.page, *profile.pages)
                     if issue.address not in page.keys and profile.inherited_key(page, issue.address)), None)
    if issue.group == "dials":
        index = int(issue.address.partition(":")[0])
        return next((page for page in (profile.page, *profile.pages)
                     if profile.dial_source(page, index) is profile.pinned), None)
    return next((page for page in (profile.page, *profile.pages)
                 if profile.infobar_source(page) is profile.pinned), None)
