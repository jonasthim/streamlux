"""Fit profile controls to the addressable positions on a target deck."""

import re
from collections import deque
from copy import deepcopy

from .folder_exit import STAY_IN_FOLDER
from .layouts import CUSTOM_GRID_NAME
from .model import DIAL_MODES, KEY_ADDRESS, Binding, Page, PreviewGrid, uid
from .panel_target import PANEL_PROFILE, panel_profile, panel_target
from .profile_switch import switch_deck_id, switch_page_id, switch_profile_target

KEY_COORDINATES = re.compile(r"[0-9]{1,2},[0-9]{1,2}")
DIAL_INDEX = re.compile(r"0|[1-9][0-9]?")
PAGE_ACTIONS = {"back", "next", "previous", "page", "switch_profile"}


def key_slots(layout):
    return [layout.key_address_at(index) for index in range(layout.rows * layout.columns)]


def keys_outside(profile, target):
    slots = set(key_slots(target))
    return [(page, address) for page in (profile.pinned, *profile.pages) for address, binding in page.keys.items()
            if address not in slots and binding.kind != "empty"]


def can_change_page(binding):
    return all(part.kind not in PAGE_ACTIONS and part.folder_exit_ms is None for part in binding.walk())


def needs_windows_back_slot(page, geometry):
    top = page.keys.get(geometry[0])
    return (page.parent and top is not None and top.kind not in {"back", "empty"}
            and not any(page.keys[address].kind == "back" for address in geometry[1:] if address in page.keys))


def key_coordinates(page):
    return {address: tuple(map(int, address.split(","))) for address in page.keys
            if KEY_COORDINATES.fullmatch(address)}


def extra_key_addresses(profile, page, target, coordinates):
    return sorted((address for address, coordinate in coordinates.items() if KEY_ADDRESS.fullmatch(address)
                   and address not in profile.pinned_keys and page.keys[address].kind != "empty"
                   and not target.contains_key(*coordinate)), key=lambda address: coordinates[address][::-1])


def reachable_folders(source, pages, geometry, probe_key):
    children = {page.id: page for page in pages
                if page.parent == source.id and page is not source and page.folder_exit_ms is None}
    if not children:
        return
    doors = geometry[1:] if probe_key is not None and source.parent else geometry
    for address in doors:
        link = source.keys.get(address)
        if link is None or link.kind != "page" or link.folder_exit_ms not in (None, STAY_IN_FOLDER):
            continue
        folder = children.get(link.value)
        if folder is None:
            continue
        if probe_key is not None:
            if not probe_key(source, link):
                continue
        elif not any(slot in folder.keys and folder.keys[slot].kind == "back" for slot in geometry):
            continue
        del children[folder.id]
        yield folder


def existing_folder_key_slots(profile, page, target, geometry, probe):
    for folder in reachable_folders(page, profile.pages, geometry, probe):
        coordinates = key_coordinates(folder)
        occupied = {f"{x},{y}" for x, y in coordinates.values()}
        available = [slot for slot in (geometry[1:] if probe is not None else geometry)
                     if slot not in occupied and slot not in profile.pinned_keys]
        reserved = len(extra_key_addresses(profile, folder, target, coordinates))
        if probe is not None and needs_windows_back_slot(folder, geometry):
            reserved += 1
        for slot in available[reserved:]:
            yield folder, slot


def fit_page_keys(profile, page, target, folder_budget, probe=None):
    """Place overflow keys, using an optional Windows action compatibility check."""
    coordinates = key_coordinates(page)
    occupied = {f"{x},{y}" for x, y in coordinates.values()}
    if len(occupied) != len(coordinates):
        return [page], []
    geometry = key_slots(target)
    first = geometry[0]
    windows = probe is not None
    open_slots = [address for address in (geometry[1:] if windows and page.parent else geometry)
                  if address not in profile.pinned_keys]
    free = [address for address in open_slots if address not in occupied]

    def movable(address):
        binding = page.keys[address]
        return (address not in profile.pinned_keys and binding.kind != "empty"
                and can_change_page(binding)
                and (probe is None or probe(page, binding)))

    stay_on_page = []
    overflow = []
    if windows and needs_windows_back_slot(page, geometry):
        # Fit the action displaced by the mandatory Windows Back key first.
        top = page.keys[first]
        if probe(page, top):
            (stay_on_page if free or not can_change_page(top) else overflow).append(first)
        elif free:
            free.pop(0)
    for address in extra_key_addresses(profile, page, target, coordinates):
        binding = page.keys[address]
        if probe is not None and not probe(page, binding):
            continue
        if can_change_page(binding):
            overflow.append(address)
        else:
            stay_on_page.append(address)
    inline = list(zip(stay_on_page, free))
    free = free[len(inline):]
    waiting = stay_on_page[len(inline):]
    if not overflow and not inline and not waiting:
        return [page], []

    available = [address for address in geometry if address not in profile.pinned_keys]
    back = first if windows else next(iter(available), None)
    continuation_slots = [address for address in available if address != back]
    # Each continuation needs one incoming link and contributes its other available keys.
    gain = len(continuation_slots) - 1
    door = None
    folder_count = 0
    displaced = []
    existing = []
    if len(overflow) + len(waiting) > len(free) and page.folder_exit_ms is None:
        existing = list(existing_folder_key_slots(profile, page, target, geometry, probe))
        movable_slots = [address for address in reversed(open_slots) if address in page.keys and movable(address)]
        displaced = movable_slots[:min(len(waiting), len(existing))]
        capacity = len(free) + len(existing)
        needs_more = len(overflow) + len(displaced) > capacity or len(waiting) > len(displaced)
        if needs_more and gain > 0 and folder_budget:
            candidate = free[-1] if free else next(iter(movable_slots[len(displaced):]), None)
            if candidate:
                # Page-relative actions need space on their original page.
                shifted = [address for address in movable_slots if address != candidate][:len(waiting)]
                excess = len(overflow) + len(shifted) - capacity
                if excess > 0:
                    door, displaced = candidate, shifted
                    folder_count = min(folder_budget, (excess + gain - 1) // gain)

    selected = [*displaced, *overflow][:len(free) + len(existing) + folder_count * max(0, gain)]
    inline.extend(zip(waiting, (address for address in selected if address in displaced)))
    if not selected and not inline:
        return [page], []
    original_keys = page.keys.copy()
    current = page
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
            destination.keys[address] = original_keys[source]
            where = f"key {address}" if destination.id == page.id else f"{destination.name} · Key {address}"
            adjustments.append(f"{page.name} · Key {source} moves to {where}.")

    place(current, free)
    for folder, address in existing:
        if not moves:
            break
        place(folder, (address,))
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


def fit_pinned_keys(profile, target, probe=None):
    occupied = {f"{int(x)},{int(y)}" for page in (*profile.pages, profile.pinned)
                for address in page.keys if KEY_COORDINATES.fullmatch(address) for x, y in (address.split(","),)}
    geometry = key_slots(target)
    if probe is not None and any(page.parent for page in profile.pages):
        # A Windows folder uses its top-left key for Back.
        geometry = geometry[1:]
    slots = deque(address for address in geometry if address not in occupied)
    notes = []
    for source in list(profile.pinned_keys):
        if not slots:
            break
        if (not KEY_ADDRESS.fullmatch(source) or profile.pinned_keys[source].kind == "empty"
                or target.contains_key(*map(int, source.split(",")))):
            continue
        overrides = [page for page in profile.pages if source in page.keys]
        if probe is not None and (not probe(profile.pinned, profile.pinned_keys[source])
                                  or any(not probe(page, page.keys[source]) for page in overrides)):
            continue
        address = slots.popleft()
        profile.pinned_keys[address] = profile.pinned_keys.pop(source)
        notes.append(f"Pinned controls · Key {source} moves to key {address}.")
        for page in overrides:
            page.keys[address] = page.keys.pop(source)
            notes.append(f"{page.name} · The override at key {source} moves to key {address}.")
    return notes


def extra_dials(page, target):
    indices = set(page.dial_stacks) | {address.partition(":")[0] for address in page.dials}
    return sorted((index for index in indices
                   if DIAL_INDEX.fullmatch(index) and int(index) >= target.dials and page.has_dial(index)), key=int)


def move_dial(source, index, destination, slot):
    if index in source.dial_stacks:
        destination.dial_stacks[slot] = source.dial_stacks.pop(index)
    for mode in DIAL_MODES:
        if (binding := source.dials.pop(f"{index}:{mode}", None)) is not None:
            destination.dials[f"{slot}:{mode}"] = binding


def fit_pinned_dials(profile, groups, target, place_dials, probe_dial):
    notes = []
    for index in extra_dials(profile.pinned, target):
        copies = [profile.pinned, *(pages[0] for pages in groups if pages[0].has_dial(index))]
        if probe_dial is not None and any(not probe_dial(page, index) for page in copies):
            continue
        candidates = [str(slot) for slot in range(target.dials) if not profile.pinned.has_dial(slot)
                      and not any(page.has_dial(slot) for pages in groups for page in pages[1:])]
        candidates.sort(key=lambda slot: sum(pages[0].has_dial(slot) for pages in groups))
        for slot in candidates:
            trial = deepcopy(groups)
            moves = []
            for pages in trial:
                root = pages[0]
                if root.has_dial(slot):
                    moves.extend(place_dials(pages, trial, displaced=slot))
                    if root.has_dial(slot):
                        break
            else:
                groups = trial
                notes.extend(moves)
                for page in (profile.pinned, *(pages[0] for pages in groups)):
                    if page.has_dial(index):
                        move_dial(page, index, page, slot)
                        notes.append(f"{page.name} · Dial {int(index) + 1} moves to dial {int(slot) + 1}.")
                break
    return groups, notes


def portable_dial(page, index):
    press = page.dials.get(f"{index}:press")
    if page.mixer_settings and press is not None and press.kind == "audio_mixer_channel":
        return False
    bindings = [page.dials[f"{index}:{mode}"] for mode in DIAL_MODES if f"{index}:{mode}" in page.dials]
    if stack := page.dial_stacks.get(index):
        bindings.extend(binding for layer in stack.layers for binding in layer.values())
    return all(can_change_page(binding) for binding in bindings)


def add_dial_folder(profile, pages, target, notes, probe_key):
    parent = pages[-1]
    geometry = key_slots(target)
    keys = [address for address in geometry if address not in profile.pinned_keys]
    if not keys:
        return None
    windows = probe_key is not None
    back = geometry[0] if windows else keys[0]
    slots = [address for address in keys if not (windows and parent.parent and address == back)]
    free = [address for address in slots if address not in parent.keys]
    if windows and needs_windows_back_slot(parent, geometry):
        if not free:
            return None
        free.pop(0)
    door = free[-1] if free else None

    moved_to = next((address for address in keys if address != back), None)
    if door is None and moved_to is not None:
        for address in reversed(slots):
            binding = parent.keys.get(address)
            if (binding is not None and binding.kind != "empty" and can_change_page(binding)
                    and (probe_key is None or probe_key(parent, binding))):
                door = address
                break
    if door is None:
        return None
    folder = Page(f"{pages[0].name} · More {len(pages)}", parent=parent.id)
    if not windows:
        folder.keys[back] = Binding("back", "Back")
    if (binding := parent.keys.get(door)) is not None:
        folder.keys[moved_to] = binding
        notes.append(f"{parent.name} · Key {door} moves to {folder.name} · Key {moved_to}.")
    parent.keys[door] = Binding("page", "More", folder.id)
    notes.append(f"{parent.name} · Key {door} opens {folder.name}.")
    pages.append(folder)
    return folder


def existing_folder_dial_slots(profile, source, target, slots, all_groups, probe_key):
    original_pages = (pages[0] for pages in all_groups)
    for folder in reachable_folders(source, original_pages, key_slots(target), probe_key):
        # Give the folder's own extra assignments first use of its free dials.
        reserved = sum(not profile.pinned.has_dial(index) for index in extra_dials(folder, target))
        available = [slot for slot in slots if not folder.has_dial(slot)]
        for slot in available[reserved:]:
            yield folder, slot


def fit_page_dials(profile, pages, target, all_groups, *, displaced, probe_dial, probe_key, folder_budget):
    source = pages[0]
    slots = [str(index) for index in range(target.dials)
             if str(index) != displaced and not profile.pinned.has_dial(index)]
    overflow = ([displaced] if displaced is not None
                else [index for index in extra_dials(source, target) if not profile.pinned.has_dial(index)])
    if probe_dial is not None:
        overflow = [index for index in overflow if probe_dial(source, index)]
    if not slots or not overflow:
        return []
    local, portable = deque(), deque()
    for index in overflow:
        (portable if portable_dial(source, index) else local).append(index)
    notes = []

    def relocate(index, destination, slot):
        move_dial(source, index, destination, slot)
        where = f"dial {int(slot) + 1}" if destination is source else f"{destination.name} · Dial {int(slot) + 1}"
        notes.append(f"{source.name} · Dial {int(index) + 1} moves to {where}.")

    def place_inline(indices):
        for slot in slots:
            if not indices:
                break
            if not source.has_dial(slot):
                relocate(indices.popleft(), source, slot)

    place_inline(local)
    if source.folder_exit_ms is not None:
        place_inline(portable)
        return notes

    def continuation_slots():
        for folder in pages[1:]:
            for slot in slots:
                if not folder.has_dial(slot):
                    yield folder, slot
        yield from existing_folder_dial_slots(profile, source, target, slots, all_groups, probe_key)
        added = 0
        while folder_budget is None or added < folder_budget:
            folder = add_dial_folder(profile, pages, target, notes, probe_key)
            if folder is None:
                break
            added += 1
            for slot in slots:
                yield folder, slot

    continuation = continuation_slots()
    for slot in reversed(slots):
        if not local:
            break
        if portable_dial(source, slot) and (probe_dial is None or probe_dial(source, slot)):
            destination = next(continuation, None)
            if destination is None:
                break
            relocate(slot, *destination)
            relocate(local.popleft(), source, slot)

    place_inline(portable)
    for index, destination in zip(portable, continuation):
        relocate(index, *destination)
    return notes


def fit_profile_dials(profile, groups, target, *, probe_dial=None, probe_key=None, max_pages=None):
    def place_dials(pages, all_groups, *, displaced=None):
        budget = None if max_pages is None else max_pages - sum(map(len, all_groups))
        return fit_page_dials(profile, pages, target, all_groups, displaced=displaced, probe_dial=probe_dial,
                             probe_key=probe_key, folder_budget=budget)

    groups, notes = fit_pinned_dials(profile, groups, target, place_dials, probe_dial)
    for pages in groups:
        notes.extend(place_dials(pages, groups))
    return groups, notes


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
            elif (binding.kind == "toggle_panel" and panel_target(binding.settings) == ""
                  and panel_profile(binding.settings, profiles) == source.id):
                binding.settings[PANEL_PROFILE] = copy.id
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
    if target.name == CUSTOM_GRID_NAME:
        copy.preview_grid = PreviewGrid(target.rows, target.columns)
    else:
        copy.preview_model = target.name
        copy.preview_grid = None
    notes = fit_pinned_keys(copy, target)
    budget = sum(len(page.keys) for page in copy.pages)
    groups = []
    for page in copy.pages:
        fitted, moves = fit_page_keys(copy, page, target, budget)
        notes.extend(moves)
        budget -= len(fitted) - 1
        groups.append(fitted)
    groups, moves = fit_profile_dials(copy, groups, target)
    notes.extend(moves)
    copy.pages = [page for pages in groups for page in pages]
    remap_fitted_pages(copy, source, workspace.profiles)
    remaining = [f"{page.name} · Key {address} stays outside the selected grid."
                 for page, address in keys_outside(copy, target)]
    for page in (copy.pinned, *copy.pages):
        remaining.extend(f"{page.name} · Dial {int(index) + 1} stays outside the selected layout."
                         for index in extra_dials(page, target))
        if page.infobar is not None and not target.infobar:
            remaining.append(f"{page.name} · The Infobar stays outside the selected layout.")
    if not notes and not remaining:
        notes.append(f"All assigned controls fit the {target.name} layout.")
    if source.application_id:
        notes.append(f"The automatic application link belongs to {source.name}.")
    return copy, notes, remaining
