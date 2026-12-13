"""Portable workspace archives with bounded reads and verified media assets."""

import hashlib
import io
import json
import zipfile
from itertools import chain
from pathlib import Path

from PIL import Image

from .actions import ACTIONS
from .image_animation import MAX_IMAGE, decode_animation
from .model import (
    DECK_ID,
    HISTORY_BYTES,
    HISTORY_LIMIT,
    IMAGE_ID,
    Workspace,
    read_history,
    read_profiles,
)
from .resource_assets import (
    RESOURCE_DIRECTORY,
    RESOURCE_LIMIT,
    read_resource,
    resource_map,
    resource_path,
    valid_reference,
    verify_resource,
)
from .screensaver import (
    SCREENSAVER_DIRECTORY,
    SCREENSAVER_ID,
    SCREENSAVER_LIMIT,
    verify_artwork,
)
from .sound_assets import SOUND_ID, SOUND_LIMIT, verify_sound
from .storage import atomic_file

FORMAT = "streamlux-workspace"
PROFILE_FORMAT = "streamlux-profiles"
MAX_WORKSPACE = 8 * 1024 * 1024
MAX_WORKSPACE_WITH_HISTORY = MAX_WORKSPACE + 2 * HISTORY_BYTES
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_ASSETS = 2048


def historical_profiles(workspace):
    for stack in (workspace.undo, workspace.redo):
        entries = read_history(stack)
        if len(stack) > HISTORY_LIMIT:
            raise ValueError("Workspace backup contains too many edits")
        for entry in entries:
            deck = entry.get("deck")
            state = entry["state"]
            if ((deck is not None and (not isinstance(deck, str) or deck and not DECK_ID.fullmatch(deck)))
                    or not isinstance(state.get("profile_id"), str)):
                raise ValueError("Invalid workspace edit history")
            yield from read_profiles(state.get("profiles"), strict=True)


def assets(workspace, *, include_history=False):
    names = {"images": set(), "sounds": set(), RESOURCE_DIRECTORY: set(), SCREENSAVER_DIRECTORY: set()}
    if asset := workspace.screensaver.asset:
        names[SCREENSAVER_DIRECTORY].add(asset)
    profiles = chain(workspace.profiles, historical_profiles(workspace)) if include_history else workspace.profiles
    for profile in profiles:
        pages = (*profile.pages, profile.pinned)
        for page in pages:
            if page.icon:
                if not IMAGE_ID.fullmatch(page.icon):
                    raise ValueError("Workspace contains an invalid page icon reference")
                names["images"].add(page.icon)
        infobars = {id(page.infobar) for page in pages}
        for binding in profile.bindings():
            for item in binding.walk():
                if (item.kind not in ACTIONS and item.kind != "delay"
                        and not (id(item) in infobars and item.kind == "page_indicator")):
                    raise ValueError(f"Unknown action kind {item.kind!r}")
                alternate_image = item.plugin_alternate.image if item.plugin_alternate is not None else ""
                for image in filter(None, (item.image, alternate_image)):
                    if not IMAGE_ID.fullmatch(image):
                        raise ValueError("Workspace contains an invalid image reference")
                    names["images"].add(image)
                if item.kind in {"sound", "countdown"} and (sound := item.settings.get("sound_asset")):
                    if not isinstance(sound, str) or not SOUND_ID.fullmatch(sound):
                        raise ValueError("Workspace contains an invalid sound reference")
                    names["sounds"].add(sound)
                names[RESOURCE_DIRECTORY].update(resource_map(item.resources, valid_reference).values())
    return names


def check_image(name, data):
    if (len(data) > MAX_IMAGE or not data.startswith(b"\x89PNG\r\n\x1a\n")
            or hashlib.sha256(data).hexdigest() + ".png" != name):
        raise ValueError(f"Image asset is invalid or damaged: {name}")
    try:
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            if max(image.size) > 512:
                raise ValueError("Backup image exceeds the original 512 pixel limit")
            if getattr(image, "is_animated", False):
                return decode_animation(image)
            image.verify()
    except (OSError, SyntaxError, EOFError, Image.DecompressionBombError) as error:
        raise ValueError(f"Image asset is invalid or damaged: {name}") from error


def asset_checks(names):
    for folder, limit, verify in (("images", MAX_IMAGE, check_image), ("sounds", SOUND_LIMIT, verify_sound),
                                  (RESOURCE_DIRECTORY, RESOURCE_LIMIT, verify_resource),
                                  (SCREENSAVER_DIRECTORY, SCREENSAVER_LIMIT, verify_artwork)):
        for name in sorted(names[folder]):
            yield folder, name, limit, verify


def export_backup(path, workspace, image_dir, *, format_name=FORMAT, media=None, include_history=False):
    include_history = include_history and format_name == FORMAT and bool(workspace.undo or workspace.redo)
    names = assets(workspace, include_history=include_history)
    if sum(map(len, names.values())) > MAX_ASSETS:
        raise ValueError("Workspace contains too many media assets")
    record = {"format": format_name, "workspace": workspace.to_data(include_history=include_history)}
    if include_history:
        record["includes_history"] = True
        manifest = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode()
    else:
        manifest = json.dumps(record, ensure_ascii=False, indent=2).encode()
    if len(manifest) > (MAX_WORKSPACE_WITH_HISTORY if include_history else MAX_WORKSPACE):
        raise ValueError("Workspace exceeds the backup manifest limit")
    size = len(manifest)
    with atomic_file(path, "w+b") as output, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("workspace.json", manifest)
        for folder, name, limit, verify in asset_checks(names):
            directory = image_dir.with_name(folder) if folder != "images" else image_dir
            if media is not None and name in media:
                data = media[name]
            elif folder == RESOURCE_DIRECTORY:
                data = read_resource(resource_path(directory, name))
            else:
                with (directory / name).open("rb") as handle:
                    data = handle.read(limit + 1)
            verify(name, data)
            size += len(data)
            if size > MAX_ARCHIVE_BYTES:
                raise ValueError("Workspace exceeds the backup size limit")
            archive.writestr(f"{folder}/{name}", data)


def read_backup(path, *, format_name=FORMAT):
    with zipfile.ZipFile(path) as archive:
        files = archive.infolist()
        names = {member.filename for member in files}
        if (len(files) != len(names) or len(files) > MAX_ASSETS + 1
                or sum(m.file_size for m in files) > MAX_ARCHIVE_BYTES):
            raise ValueError("Invalid or oversized workspace backup")
        member = archive.getinfo("workspace.json")
        if member.file_size > (MAX_WORKSPACE_WITH_HISTORY if format_name == FORMAT else MAX_WORKSPACE):
            raise ValueError("Workspace backup manifest is too large")
        manifest = json.loads(archive.read(member))
        if not isinstance(manifest, dict) or manifest.get("format") != format_name:
            expected = {FORMAT: "workspace backup", PROFILE_FORMAT: "profile bundle"}.get(format_name, "shared action")
            raise ValueError(f"Expected a Streamlux {expected}")
        include_history = format_name == FORMAT and manifest.get("includes_history") is True
        if not include_history and member.file_size > MAX_WORKSPACE:
            raise ValueError("Workspace backup manifest is too large")
        data = manifest["workspace"]
        workspace = Workspace.from_data(data, backup=True)
        if include_history:
            workspace.undo = data.get("undo", [])
            workspace.redo = data.get("redo", [])
        expected = list(asset_checks(assets(workspace, include_history=include_history)))
        if names != {"workspace.json", *(f"{folder}/{name}" for folder, name, _, _ in expected)}:
            raise ValueError("Workspace backup has missing or unexpected entries")
        media = {}
        for folder, name, limit, verify in expected:
            item = archive.getinfo(f"{folder}/{name}")
            if item.file_size > limit:
                raise ValueError("Oversized media asset in workspace backup")
            data = archive.read(item)
            verify(name, data)
            media[name] = data
    return workspace, media


def staged_assets(staging, workspace):
    for folder, name, limit, verify in asset_checks(assets(workspace)):
        local = resource_path(staging.resources, name) if folder == RESOURCE_DIRECTORY else staging.path.parent / folder / name
        if folder == RESOURCE_DIRECTORY:
            data = read_resource(local, limit)
        else:
            with local.open("rb") as handle:
                data = handle.read(limit + 1)
        verify(name, data)
        yield name, data


def store_assets(store, entries):
    for name, data in entries:
        if valid_reference(name):
            target = resource_path(store.resources, name)
        elif SCREENSAVER_ID.fullmatch(name):
            target = store.screensavers / name
        else:
            target = (store.sounds if SOUND_ID.fullmatch(name) else store.images) / name
        with atomic_file(target, "wb") as handle:
            handle.write(data)


def store_media(store, media):
    store_assets(store, media.items())


def restore_backup(path, store, current, *, recovery_warning=None):
    workspace, media = read_backup(path)
    if Path(path).resolve() == store.path.resolve():
        raise ValueError("Choose a backup archive outside the active workspace file")
    from datetime import UTC, datetime

    timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    recovery = store.path.parent / "backups" / f"before-restore-{timestamp}.streamlux"
    try:
        export_backup(recovery, current, store.images, include_history=True)
    except (OSError, ValueError, TypeError):
        if not (current.undo or current.redo):
            raise
        export_backup(recovery, current, store.images)
        if recovery_warning is not None:
            recovery_warning("The recovery archive omits edit history because it could not be saved.")
    store_media(store, media)
    store.save(workspace)
    return workspace, recovery
