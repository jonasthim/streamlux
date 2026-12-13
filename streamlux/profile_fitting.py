"""Fit profile keys to the addressable positions on a target deck."""

import re
from collections import deque
from copy import deepcopy
from dataclasses import replace

from .model import KEY_ADDRESS, Binding, Page, uid
from .profile_switch import switch_deck_id, switch_page_id, switch_profile_target

KEY_COORDINATES = re.compile(r"[0-9]{1,2},[0-9]{1,2}")
PAGE_ACTIONS = {"back", "next", "previous", "page", "switch_profile"}


def key_slots(layout):
    return [layout.key_address_at(index) for index in range(layout.rows * layout.columns)]


def fit_page_keys(profile, page, target, folder_budget, probe=None):
    """Place overflow keys, using an optional Windows action compatibility check."""
    coordinates = {address: tuple(map(int, address.split(","))) for address in page.keys
                   if KEY_COORDINATES.fullmatch(address)}
    occupied = {f"{x},{y}" for x, y in coordinates.values()}
    if len(occupied) != len(coordinates):
        return [page], []
    geometry = key_slots(target)
    first = geometry[0]
    windows = probe is not None
    open_slots = [address for address in (geometry[1:] if windows and page.parent else geometry)
                  if address not in profile.pinned_keys]
    free = [address for address in open_slots if address not in occupied]

    top = page.keys.get(first)
    if windows and page.parent and top and top.kind not in {"back", "empty"}:
        # Windows needs the first slot for Back. Leave room for the original first action.
        has_back = any(page.keys[address].kind == "back" for address in geometry[1:] if address in page.keys)
        if not has_back:
            if not free:
                return [page], []
            free.pop(0)

    def movable(address):
        binding = page.keys[address]
        return (address not in profile.pinned_keys and binding.kind != "empty"
                and all(part.kind not in PAGE_ACTIONS and part.folder_exit_ms is None for part in binding.walk())
                and (probe is None or probe(page, binding)))

    outside = sorted((address for address, coordinate in coordinates.items() if KEY_ADDRESS.fullmatch(address)
                      and address not in profile.pinned_keys and page.keys[address].kind != "empty"
                      and not target.contains_key(*coordinate)), key=lambda address: coordinates[address][::-1])
    stay_on_page = []
    overflow = []
    for address in outside:
        if movable(address):
            overflow.append(address)
        elif not windows:
            stay_on_page.append(address)
    inline = list(zip(stay_on_page, free))
    free = free[len(inline):]
    if not overflow and not inline:
        return [page], []

    available = [address for address in geometry if address not in profile.pinned_keys]
    back = first if windows else next(iter(available), None)
    continuation_slots = [address for address in available if address != back]
    # Each continuation needs one incoming link and contributes its other available keys.
    gain = len(continuation_slots) - 1
    door = None
    folder_count = 0
    excess = len(overflow) - len(free)
    if excess > 0 and gain > 0 and folder_budget and page.folder_exit_ms is None:
        door = free[-1] if free else next((address for address in reversed(open_slots)
                                         if address in page.keys and movable(address)), None)
        if door:
            folder_count = min(folder_budget, (excess + gain - 1) // gain)

    selected = overflow[:len(free) + folder_count * max(0, gain)]
    if not selected and not inline:
        return [page], []
    current = replace(page, keys=page.keys.copy())
    for address in selected:
        del current.keys[address]
    pages = [current]
    adjustments = []
    for source, address in inline:
        current.keys[address] = current.keys.pop(source)
        adjustments.append(f"{page.name} · Key {source} moves to key {address}.")
    moves = deque(selected)
    if door in free:
        free.pop()
    elif door:
        moves.appendleft(door)

    def place(destination, slots):
        for address in slots:
            if not moves:
                break
            source = moves.popleft()
            destination.keys[address] = page.keys[source]
            where = f"key {address}" if destination.id == page.id else f"{destination.name} · Key {address}"
            adjustments.append(f"{page.name} · Key {source} moves to {where}.")

    place(current, free)
    for index in range(folder_count):
        child = Page(f"{page.name} · More {index + 1}", parent=current.id)
        if not windows:
            child.keys[back] = Binding("back", "Back")
        current.keys[door] = Binding("page", "More", child.id)
        adjustments.append(f"{current.name} · Key {door} opens {child.name}.")
        pages.append(child)
        current = child
        if index + 1 == folder_count:
            place(current, continuation_slots)
        else:
            place(current, continuation_slots[:-1])
            door = continuation_slots[-1]
    return pages, adjustments


def fit_pinned_keys(profile, target):
    occupied = {f"{int(x)},{int(y)}" for page in (*profile.pages, profile.pinned)
                for address in page.keys if KEY_COORDINATES.fullmatch(address) for x, y in (address.split(","),)}
    slots = deque(address for address in key_slots(target) if address not in occupied)
    notes = []
    for source in list(profile.pinned_keys):
        if not slots:
            break
        if (not KEY_ADDRESS.fullmatch(source) or profile.pinned_keys[source].kind == "empty"
                or target.contains_key(*map(int, source.split(",")))):
            continue
        address = slots.popleft()
        profile.pinned_keys[address] = profile.pinned_keys.pop(source)
        notes.append(f"Pinned controls · Key {source} moves to key {address}.")
        for page in profile.pages:
            if source in page.keys:
                page.keys[address] = page.keys.pop(source)
                notes.append(f"{page.name} · The override at key {source} moves to key {address}.")
    return notes


def remap_fitted_pages(copy, source, profiles):
    page_ids = {page.id: uid() for page in copy.pages}
    for page in copy.pages:
        page.id = page_ids[page.id]
        page.parent = page_ids.get(page.parent, page.parent)
    copy.page_id = page_ids[source.page.id]
    for control in copy.bindings():
        for binding in control.walk():
            if binding.kind == "page":
                binding.value = page_ids.get(binding.value, binding.value)
            elif (binding.kind == "switch_profile" and switch_deck_id(binding.settings) == ""
                  and switch_profile_target(binding, profiles) is source):
                binding.value = copy.id
                if (page_id := switch_page_id(binding, source)) is not None:
                    binding.settings["target_page"] = page_ids.get(page_id, page_id)


def prepare_fitted_profile(workspace, source, target):
    copy = deepcopy(source)
    copy.id = uid()
    original_name = f"{source.name} · {target.name}"
    names = {profile.name for profile in workspace.profiles}
    copy.name = original_name
    counter = 2
    while copy.name in names:
        copy.name = f"{original_name} ({counter})"
        counter += 1
    copy.application_id = ""
    copy.plugin_source = None
    copy.source_uuid = ""
    copy.preview_model = target.name
    notes = fit_pinned_keys(copy, target)
    budget = sum(len(page.keys) for page in copy.pages)
    pages = []
    for page in copy.pages:
        fitted, moves = fit_page_keys(copy, page, target, budget)
        pages.extend(fitted)
        notes.extend(moves)
        budget -= len(fitted) - 1
    copy.pages = pages
    remap_fitted_pages(copy, source, workspace.profiles)
    slots = set(key_slots(target))
    remaining = [f"{page.name} · Key {address} stays outside the selected grid."
                 for page in (copy.pinned, *copy.pages) for address, binding in page.keys.items()
                 if address not in slots and binding.kind != "empty"]
    if not notes and not remaining:
        notes.append(f"All assigned keys fit the {target.name} grid.")
    if source.application_id:
        notes.append(f"The automatic application link belongs to {source.name}.")
    return copy, notes, remaining
