"""Locate saved controls and their nested actions in a profile."""

from dataclasses import dataclass

from .infobar import INFOBAR_ADDRESS
from .model import KEY_GESTURES, Page

DIAL_INPUT = {"press": "Press", "cw": "Clockwise", "ccw": "Counterclockwise"}


@dataclass(frozen=True)
class ControlLocation:
    page: Page
    group: str
    address: str
    layer: int | None
    steps: tuple[int, ...]
    location: str


def page_controls(page):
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


def action_locations(binding, group, label, steps=()):
    if binding.kind == "empty":
        return
    yield binding, group, label, steps
    for index, step in enumerate(binding.steps):
        if binding.kind == "key_gestures":
            child, slot = "gestures", KEY_GESTURES[index]
        elif binding.kind in {"sequence_switch", "hotkey_switch"}:
            child, slot = group, f"State {index + 1}"
        else:
            child, slot = "multi", f"Step {index + 1}"
        yield from action_locations(step, child, f"{label} · {slot}", (*steps, index))


def profile_controls(profile):
    for page in (*profile.pages, profile.pinned):
        for group, address, layer, plugin_group, label, binding in page_controls(page):
            for action, channel, location, steps in action_locations(binding, plugin_group, f"{page.name} · {label}"):
                yield ControlLocation(page, group, address, layer, steps, location), channel, action


def control_editor_page(profile, control):
    """Find a page that exposes this assignment through the regular editor."""
    if control.page is not profile.pinned:
        return next((page for page in profile.pages if page is control.page), None)
    if control.group == "keys":
        return next((page for page in (profile.page, *profile.pages)
                     if control.address not in page.keys and profile.inherited_key(page, control.address)), None)
    if control.group == "dials":
        index = int(control.address.partition(":")[0])
        return next((page for page in (profile.page, *profile.pages)
                     if profile.dial_source(page, index) is profile.pinned), None)
    return next((page for page in (profile.page, *profile.pages)
                 if profile.infobar_source(page) is profile.pinned), None)
