"""Local copies of the files associated with individual SDK actions."""

import hashlib
import os
import re
import stat

from .storage import atomic_file

RESOURCE_LIMIT = 32 * 1024 * 1024
ACTION_RESOURCE_LIMIT = 64 * 1024 * 1024
MAX_ACTION_RESOURCES = 32
RESOURCE_DIRECTORY = "plugin-resources"
DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def valid_key(value):
    if not isinstance(value, str) or not value or any(ord(char) < 32 or ord(char) == 127 for char in value):
        return False
    try:
        return len(value.encode("utf-8")) <= 255
    except UnicodeError:
        return False


def valid_name(value):
    return valid_key(value) and value not in {".", ".."} and not any(char in value for char in "/\\:")


def valid_reference(reference):
    if not isinstance(reference, str):
        return False
    digest, _, name = reference.partition("/")
    return bool(DIGEST.fullmatch(digest) and valid_name(name))


def resource_map(value, validate):
    if (not isinstance(value, dict) or len(value) > MAX_ACTION_RESOURCES
            or any(not valid_key(key) or not validate(reference) for key, reference in value.items())):
        raise ValueError(f"Expected up to {MAX_ACTION_RESOURCES} named plugin files")
    return value


def resource_path(directory, reference):
    if not valid_reference(reference):
        raise ValueError("Invalid plugin file reference")
    root = directory.resolve()
    path = root / reference
    if not path.resolve().is_relative_to(root):
        raise ValueError("Plugin file is outside the resource directory")
    return path


def verify_resource(reference, data):
    if (not valid_reference(reference) or len(data) > RESOURCE_LIMIT
            or hashlib.sha256(data).hexdigest() != reference.split("/", 1)[0]):
        raise ValueError("Plugin file is oversized or damaged")


def read_resource(path, limit=RESOURCE_LIMIT):
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(descriptor, "rb") as handle:
        metadata = os.fstat(handle.fileno())
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("Choose a regular file for the plugin resource")
        if metadata.st_size > limit:
            raise ValueError("Plugin files exceed the resource size limit")
        data = handle.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Plugin files exceed the resource size limit")
        return data


def store_resource(directory, name, data):
    if not valid_name(name) or len(data) > RESOURCE_LIMIT:
        raise ValueError("Plugin file name or size is invalid")
    reference = f"{hashlib.sha256(data).hexdigest()}/{name}"
    with atomic_file(resource_path(directory, reference), "wb") as handle:
        handle.write(data)
    return reference
