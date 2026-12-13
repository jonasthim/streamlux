"""Prepare profiles from an Elgato archive for review."""

from .importer import read_profiles
from .layouts import ELGATO_LAYOUTS
from .profile_setup import application_setup, setup_issues
from .profile_sharing import distinct_profile_name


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
        if message := application_setup(profile):
            notes.append(f"{profile.name} · {message}")
        notes.extend(f"{profile.name} · {issue.location} · {issue.title}. {issue.message}"
                     for issue in setup_issues(profile, available, plugins))
    return profiles, contents, notes
