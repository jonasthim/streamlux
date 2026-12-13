"""Prepare profiles from an Elgato archive for review."""

from pathlib import PurePosixPath, PureWindowsPath
from shutil import copyfileobj
from tempfile import TemporaryFile
from zipfile import BadZipFile, ZipFile

from .backup import MAX_ARCHIVE_BYTES
from .importer import (
    MAX_PROFILE_MANIFESTS,
    profile_manifest_paths,
    profile_root_manifest,
    read_profiles,
)
from .layouts import ELGATO_LAYOUTS
from .profile_setup import application_setup, setup_issues
from .profile_sharing import distinct_profile_name
from .profile_switch import switch_profile_target


def elgato_pack_entries(path):
    """Find the profile archives inside a download ZIP."""
    if path.suffix.casefold() != ".zip":
        return ()
    with ZipFile(path) as archive:
        if any(profile_root_manifest(member) for member in profile_manifest_paths(archive)):
            return ()
        entries = []
        for item in archive.infolist():
            member = PurePosixPath(item.filename.replace("\\", "/"))
            if (item.is_dir() or member.suffix.casefold() != ".streamdeckprofile" or member.is_absolute()
                    or PureWindowsPath(item.filename).drive or ".." in member.parts
                    or "__MACOSX" in member.parts or member.name.startswith("._")):
                continue
            entries.append(item)
    if not entries:
        raise ValueError("No Stream Deck profile files found in the ZIP")
    if len(entries) != len({item.filename for item in entries}):
        raise ValueError("The ZIP contains duplicate profile paths")
    if len(entries) > MAX_PROFILE_MANIFESTS:
        raise ValueError(f"The ZIP contains more than {MAX_PROFILE_MANIFESTS} profile files")
    return tuple(sorted(entries, key=lambda item: (item.filename.casefold(), item.filename)))


def _read_pack(path, entries, staging):
    if sum(item.file_size for item in entries) > MAX_ARCHIVE_BYTES:
        raise ValueError("The selected profile files exceed the import size limit")
    profiles = []
    size = 0
    manifests = 0
    staging.path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path) as archive:
        for item in entries:
            source = PurePosixPath(item.filename.replace("\\", "/"))
            try:
                with TemporaryFile(dir=staging.path.parent) as inner:
                    with archive.open(item) as member:
                        copyfileobj(member, inner)
                    with ZipFile(inner) as nested:
                        size += sum(entry.file_size for entry in nested.infolist())
                        manifests += len(profile_manifest_paths(nested))
                    if size > MAX_ARCHIVE_BYTES:
                        raise ValueError("The selected profiles exceed the uncompressed import size limit")
                    if manifests > MAX_PROFILE_MANIFESTS:
                        raise ValueError(f"The selected profiles contain more than {MAX_PROFILE_MANIFESTS} manifests")
                    profiles.extend(read_profiles(inner, staging.images, sound_dir=staging.sounds,
                                                  resource_dir=staging.resources, source_name=source.stem))
            except (BadZipFile, OSError, TypeError, KeyError, IndexError, ValueError, RuntimeError) as error:
                raise ValueError(f"{source} · {error}") from error
    for profile in profiles:
        for binding in profile.bindings():
            for step in binding.walk():
                if step.kind == "switch_profile" and not step.value and (target := switch_profile_target(step, profiles)):
                    step.value = target.id
    return profiles


def prepare_elgato_import(path, staging, workspace, plugins, *, entries=None, selected_roots=None,
                          include_linked=False):
    if entries is None:
        entries = elgato_pack_entries(path)
    if entries:
        profiles = _read_pack(path, entries, staging)
    else:
        profiles = read_profiles(path, staging.images, sound_dir=staging.sounds, resource_dir=staging.resources,
                                 selected_roots=selected_roots, include_linked=include_linked)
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
        if message := application_setup(profile):
            notes.append(f"{profile.name} · {message}")
        notes.extend(f"{profile.name} · {issue.location} · {issue.title}. {issue.message}"
                     for issue in setup_issues(profile, available, plugins, panels=workspace.virtual_panels))
    return profiles, contents, notes
