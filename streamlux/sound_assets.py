"""Content-addressed audio files from imported profiles and workspace backups."""

import hashlib
import re
from pathlib import Path

from .storage import atomic_file

EXTENSIONS = (".wav", ".flac", ".mp3", ".m4a", ".ogg", ".opus", ".aiff", ".aif")
SOUND_LIMIT = 32 * 1024 * 1024
SOUND_ID = re.compile(r"[0-9a-f]{64}\.(wav|flac|mp3|m4a|ogg|opus|aiff|aif)\Z")


def verify_sound(name, data):
    extension = Path(name).suffix
    if (not SOUND_ID.fullmatch(name) or not 0 < len(data) <= SOUND_LIMIT
            or hashlib.sha256(data).hexdigest() + extension != name):
        raise ValueError(f"Sound asset is invalid or damaged: {name}")


def store_sound(directory, data, extension):
    name = hashlib.sha256(data).hexdigest() + extension.casefold()
    verify_sound(name, data)
    with atomic_file(directory / name, "wb") as handle:
        handle.write(data)
    return name
