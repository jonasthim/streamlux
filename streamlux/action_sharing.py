"""Share one key or dial, including the folder tree that it opens."""

import hashlib
import json
import zipfile
from copy import deepcopy
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory

from .backup import (
    MAX_ARCHIVE_BYTES,
    MAX_ASSETS,
    asset_checks,
    assets,
    export_backup,
    read_backup,
)
from .importer import MAX_MANIFEST, read_profiles
from .model import DIAL_MODES, Page, Profile, Store, Workspace, uid
from .resource_assets import RESOURCE_DIRECTORY, resource_path
from .sound_assets import EXTENSIONS, SOUND_LIMIT

ACTION_FORMAT = "streamlux-action"
ACTION_EXTENSION = ".streamlux-action"


def copy_control(source, group, address, target, destination):
    if group == "keys":
        binding = source.keys.get(address)
        if binding is None or binding.kind == "empty":
            raise ValueError("Assign an action to this key before exporting it")
        target.keys[destination] = deepcopy(binding)
        return
    index = address.partition(":")[0]
    dest_index = destination.partition(":")[0]
    if stack := source.dial_stacks.get(index):
        target.dial_stacks[dest_index] = deepcopy(stack)
        return
    for mode in DIAL_MODES:
        if (binding := source.dials.get(f"{index}:{mode}")) and binding.kind != "empty":
            target.dials[f"{dest_index}:{mode}"] = deepcopy(binding)
    if not target.has_dial(dest_index):
        raise ValueError("Assign an action to this dial before exporting it")


def copy_folders(profile, source_page, copied):
    """Follow folder links from the shared control and give their copies fresh IDs."""
    directories = {page.id: page for page in profile.pages if page.parent and page is not source_page}
    folder_copies = {}
    pending = [copied]
    for parent in pending:
        for binding in parent.bindings():
            for step in binding.walk():
                if step.kind != "page":
                    continue
                if step.value == source_page.id:
                    step.value = copied.id
                elif folder := directories.get(step.value):
                    if folder.id not in folder_copies:
                        child = deepcopy(folder)
                        child.id, child.parent = uid(), parent.id
                        folder_copies[folder.id] = child
                        pending.append(child)
                    step.value = folder_copies[folder.id].id
    return pending[1:]


def export_action(path, store, profile, page, group, address):
    if Path(path).resolve() == store.path.resolve():
        raise ValueError("Choose a path outside the active workspace file")
    control = Page("Shared action")
    copy_control(profile.visible_page(page), group, address, control, "0,0" if group == "keys" else "0:press")
    collection = Profile(control.name, pages=[control, *copy_folders(profile, page, control)])
    media = embed_audio(collection)
    export_backup(path, Workspace(profiles=[collection]), store.images, format_name=ACTION_FORMAT, media=media)


def embed_audio(*profiles):
    media, cache = {}, {}
    size = 0
    for binding in chain.from_iterable(profile.bindings() for profile in profiles):
        for item in binding.walk():
            if item.kind == "sound":
                value = item.value
            elif item.kind == "countdown" and item.settings.get("timer_alarm") == "custom":
                value = item.settings.get("timer_file")
            else:
                continue
            if item.settings.get("sound_asset") or not isinstance(value, str) or not value:
                continue
            path = Path(value).expanduser()
            extension = path.suffix.casefold()
            if not path.is_absolute() or extension not in EXTENSIONS or not path.is_file():
                continue
            if path not in cache:
                with path.open("rb") as handle:
                    data = handle.read(SOUND_LIMIT + 1)
                if not 0 < len(data) <= SOUND_LIMIT:
                    raise ValueError(f"Audio clip exceeds the sharing limits. {path.name}")
                name = hashlib.sha256(data).hexdigest() + extension
                if name not in media:
                    size += len(data)
                    if size > MAX_ARCHIVE_BYTES:
                        raise ValueError("Shared audio exceeds the archive size limit")
                    media[name] = data
                cache[path] = name
            item.settings["sound_asset"] = cache[path]
            if item.kind == "sound":
                item.value = ""
            else:
                item.settings["timer_file"] = ""
    return media


def single_control(profiles):
    if len(profiles) != 1:
        raise ValueError("Expected an archive containing a single shared action")
    profile, = profiles
    controls = []
    for page in profile.pages:
        if page.parent:
            continue
        visible = profile.visible_page(page)
        keys = [address for address, binding in visible.keys.items() if binding.kind != "empty"]
        dials = {address.partition(":")[0] for address, binding in visible.dials.items() if binding.kind != "empty"}
        dials.update(visible.dial_stacks)
        if visible.infobar is not None:
            raise ValueError("Select an action archive for a key or a dial")
        controls.extend((page, "keys", address) for address in keys)
        controls.extend((page, "dials", f"{index}:press") for index in dials)
    if len(controls) != 1:
        raise ValueError("Expected exactly one key or dial in the shared action")
    return profile, *controls[0]


def read_elgato_action(path, staging):
    with zipfile.ZipFile(path) as archive:
        files = archive.infolist()
        if (len(files) > MAX_ASSETS or len({member.filename for member in files}) != len(files)
                or sum(member.file_size for member in files) > MAX_ARCHIVE_BYTES):
            raise ValueError("Invalid or oversized Elgato action archive")
        info = archive.getinfo("package.json")
        if info.file_size > MAX_MANIFEST:
            raise ValueError("Elgato action metadata exceeds the size limit")
        metadata = json.loads(archive.read(info))
        if not isinstance(metadata, dict) or type(metadata.get("FormatVersion")) is not int or metadata["FormatVersion"] != 1:
            raise ValueError("Expected an Elgato action archive with FormatVersion 1")
    return read_profiles(path, staging.images, sound_dir=staging.sounds, resource_dir=staging.resources)


def prepare_action(path, page, group, address):
    """Validate the share and stage its assets without modifying the workspace."""
    with TemporaryDirectory(prefix="streamlux-action-") as temporary:
        staging = Store(Path(temporary) / "workspace.json")
        elgato = path.suffix.casefold() == ".streamdeckaction"
        if elgato:
            profiles = read_elgato_action(path, staging)
            media = {}
        else:
            state, media = read_backup(path, format_name=ACTION_FORMAT)
            profiles = state.profiles
        profile, source_page, source_group, source_address = single_control(profiles)
        if group != source_group:
            raise ValueError("This share belongs on a key" if source_group == "keys" else "This share belongs on a dial")
        control = Page(page.name, id=page.id)
        copy_control(profile.visible_page(source_page), group, source_address, control, address)
        folders = copy_folders(profile, source_page, control)
        if elgato:
            collection = Profile(control.name, pages=[control, *folders])
            for folder, name, limit, verify in asset_checks(assets(Workspace(profiles=[collection]))):
                local = resource_path(staging.resources, name) if folder == RESOURCE_DIRECTORY else staging.path.parent / folder / name
                with local.open("rb") as handle:
                    data = handle.read(limit + 1)
                verify(name, data)
                media[name] = data
    return control, folders, media
