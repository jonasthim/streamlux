"""Move profiles and their media between workspaces."""

from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path

from .action_sharing import embed_audio
from .backup import PROFILE_FORMAT, export_backup, read_backup, store_media
from .model import Profile, Workspace, uid
from .panel_target import MAIN_PANEL, PANEL_PROFILE, panel_profile, panel_target
from .profile_setup import application_setup
from .profile_switch import switch_deck_id, switch_page_id, switch_profile_target

PROFILE_EXTENSION = f".{PROFILE_FORMAT}"


@dataclass
class ProfileBundle:
    profiles: list[Profile]
    media: dict[str, bytes]
    notes: list[str]


def destination_actions(profile):
    for page in (*profile.pages, profile.pinned):
        for binding in page.bindings():
            for step in binding.walk():
                if step.kind in {"switch_profile", "toggle_panel"}:
                    yield page, step


def selected_profiles(workspace, identities, *, include_linked=False):
    selected = set(identities)
    if not selected or not selected <= {profile.id for profile in workspace.profiles}:
        raise ValueError("Select at least one available profile")
    if include_linked:
        pending = [profile for profile in workspace.profiles if profile.id in selected]
        for profile in pending:
            for _, step in destination_actions(profile):
                if step.kind == "switch_profile":
                    target = switch_profile_target(step, workspace.profiles)
                else:
                    identity = panel_profile(step.settings, workspace.profiles)
                    target = next((item for item in workspace.profiles if item.id == identity), None)
                if target is not None and target.id not in selected:
                    selected.add(target.id)
                    pending.append(target)
    return [profile for profile in workspace.profiles if profile.id in selected]


def portable_switch(binding, source, identities, deck_names, *, adding):
    settings = binding.settings
    target = switch_profile_target(binding, source)
    page_id = switch_page_id(binding, target) if target is not None else None
    device = switch_deck_id(settings)
    notes = []
    binding.value = identities.get(target.id, "") if target is not None else ""
    if binding.value:
        settings.pop("shared_profile_name", None)
        if page_id is None:
            notes.append(f"Choose a destination page in {target.name}.")
    else:
        name = target.name if target is not None else settings.get("shared_profile_name") or "Original profile"
        if not isinstance(name, str):
            name = "Original profile"
        settings["shared_profile_name"] = name
        notes.append(f"Choose a destination profile for {name}.")
    if device is None or adding and device and device not in deck_names:
        name = settings.get("shared_deck_name") or "Saved deck"
        if not isinstance(name, str):
            name = "Saved deck"
        device = None
        settings["shared_deck_name"] = name
        notes.append(f"Reassign {name} to a deck in this workspace.")
    elif device:
        settings["shared_deck_name"] = deck_names.get(device) or settings.get("shared_deck_name") or "Saved deck"
    else:
        settings.pop("shared_deck_name", None)
    settings.update(target_deck=device, target_page=page_id)
    for key in ("ProfileUUID", "DeviceUUID", "PageIndex"):
        settings.pop(key, None)
    return notes


def portable_panel_toggle(binding, source, identities, panels):
    settings = binding.settings
    profile = panel_profile(settings, source)
    if profile != "":
        settings[PANEL_PROFILE] = identities.get(profile)
    notes = []
    if profile != "" and settings[PANEL_PROFILE] is None:
        notes.append("Choose a profile to open on this panel.")
    target = panel_target(settings)
    if target in panels:
        settings["panel_target_name"] = panels[target].name
    elif target not in {"", MAIN_PANEL}:
        name = settings.get("panel_target_name") or "the original panel"
        notes.append(f"Reassign {name} to an on-screen panel in this workspace.")
    return notes


def copy_profiles(profiles, source, identities, deck_names, panels, *, adding=False):
    copies = deepcopy(profiles)
    notes = []
    for profile in copies:
        profile.id = identities[profile.id]
        profile.source_uuid = ""
        profile.plugin_source = None
        profile.windows_application = ""
        for page, binding in destination_actions(profile):
            if binding.kind == "switch_profile":
                caption = binding.title or "Switch profile"
                details = portable_switch(binding, source, identities, deck_names, adding=adding)
            else:
                caption = binding.title or "Toggle on-screen controls"
                details = portable_panel_toggle(binding, source, identities, panels)
            notes.extend(f"{profile.name} · {page.name} · {caption}. {note}" for note in details)
    return copies, notes


def prepare_profile_export(workspace, identities, *, include_linked=False):
    profiles = selected_profiles(workspace, identities, include_linked=include_linked)
    identity_map = {profile.id: profile.id for profile in profiles}
    deck_names = {identity: entry.layout.name for identity, entry in workspace.deck_assignments.items()}
    profiles, notes = copy_profiles(profiles, workspace.profiles, identity_map, deck_names, workspace.virtual_panels)
    return ProfileBundle(profiles, embed_audio(*profiles), notes)


def save_profile_bundle(path, store, bundle):
    path = Path(path)
    if path.resolve() == store.path.resolve():
        raise ValueError("Choose a path outside the active workspace file")
    if path.suffix.casefold() != PROFILE_EXTENSION:
        raise ValueError(f"Use the {PROFILE_EXTENSION} extension for a profile bundle")
    selection = Workspace(profiles=bundle.profiles)
    export_backup(path, selection, store.images, format_name=PROFILE_FORMAT, media=bundle.media)


def distinct_profile_name(original, names):
    name = original
    suffix = 2
    while name in names:
        name = f"{original} ({suffix})"
        suffix += 1
    names.add(name)
    return name


def prepare_profile_import(path, workspace):
    source, media = read_backup(path, format_name=PROFILE_FORMAT)
    identity_map = {profile.id: uid() for profile in source.profiles}
    deck_names = {identity: entry.layout.name for identity, entry in workspace.deck_assignments.items()}
    profiles, notes = copy_profiles(source.profiles, source.profiles, identity_map, deck_names,
                                   workspace.virtual_panels, adding=True)
    names = {profile.name for profile in workspace.profiles}
    linked_apps = {profile.application_id: profile.name for profile in workspace.profiles if profile.application_id}
    for profile in profiles:
        profile.name = distinct_profile_name(profile.name, names)
        if profile.application_id in linked_apps:
            notes.append(f"{profile.name} · {profile.application_id} is already linked to "
                         f"{linked_apps[profile.application_id]}.")
            profile.application_id = ""
        if profile.application_id:
            linked_apps[profile.application_id] = profile.name
        elif message := application_setup(profile):
            notes.append(f"{profile.name} · {message}")
    return ProfileBundle(profiles, media, notes)


def add_profile_bundle(store, workspace, bundle):
    """Commit a prepared import as one edit after all assets are on disk."""
    add_profiles(store, workspace, bundle.profiles, "import profile bundle", media=bundle.media)


def add_profiles(store, workspace, profiles, description, *, media=None, selected=None, deck_layout=None):
    incoming = {profile.id for profile in profiles}
    if (len(incoming) != len(profiles) or not incoming or (selected is not None and selected not in incoming)
            or any(profile.id in incoming for profile in workspace.profiles)):
        raise ValueError("Review these profiles again before saving")
    names = {profile.name for profile in profiles}
    applications = {profile.application_id for profile in profiles if profile.application_id}
    if any(profile.name in names or profile.application_id in applications for profile in workspace.profiles):
        raise ValueError("The workspace has changed. Review these profiles again before saving")
    staged = replace(workspace, profiles=[*workspace.profiles, *profiles],
                     profile_id=selected if selected is not None else workspace.profile_id,
                     deck_assignments=workspace.deck_assignments.copy(),
                     undo=workspace.undo.copy(), redo=workspace.redo.copy())
    if deck_layout is not None:
        staged.remember_deck(deck_layout)
    save_import(store, workspace, staged, description, media=media)


def save_import(store, workspace, staged, description, *, media=None):
    staged.record(description, workspace.snapshot())
    if media is not None:
        store_media(store, media)
    store.save(staged)
    workspace.profiles[:] = staged.profiles
    workspace.profile_id = staged.profile_id
    workspace.deck_assignments.update(staged.deck_assignments)
    workspace.undo[:] = staged.undo
    workspace.redo[:] = staged.redo
