"""Portable workspace archives with bounded reads and verified image assets."""

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path

from PIL import Image

from .actions import ACTIONS
from .importer import MAX_IMAGE
from .model import Workspace, atomic_file

FORMAT = "streamlux-workspace"
MAX_WORKSPACE = 8 * 1024 * 1024
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_IMAGES = 2048
IMAGE_ID = re.compile(r"[0-9a-f]{64}\.png\Z")


def assets(workspace):
    names = set()
    for profile in workspace.profiles:
        for page in profile.pages:
            for binding in (*page.keys.values(), *page.dials.values()):
                for item in (binding, *binding.steps):
                    if item.kind not in ACTIONS and item.kind != "delay":
                        raise ValueError(f"Unknown action kind {item.kind!r}")
                    if item.image:
                        if not IMAGE_ID.fullmatch(item.image):
                            raise ValueError("Workspace contains an invalid image reference")
                        names.add(item.image)
    if len(names) > MAX_IMAGES:
        raise ValueError("Workspace contains too many image assets")
    return names


def check_image(name, data):
    if (len(data) > MAX_IMAGE or not data.startswith(b"\x89PNG\r\n\x1a\n")
            or hashlib.sha256(data).hexdigest() + ".png" != name):
        raise ValueError(f"Image asset is invalid or damaged: {name}")
    try:
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            if max(image.size) > 512:
                raise ValueError("Backup image exceeds the original 512 pixel limit")
            image.verify()
    except (OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValueError(f"Image asset is invalid or damaged: {name}") from error


def export_backup(path, workspace, image_dir):
    names = assets(workspace)
    manifest = json.dumps({"format": FORMAT, "workspace": workspace.to_data(include_history=False)},
                          ensure_ascii=False, indent=2).encode()
    if len(manifest) > MAX_WORKSPACE:
        raise ValueError("Workspace exceeds the backup manifest limit")
    size = len(manifest)
    with atomic_file(path, "w+b") as output, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("workspace.json", manifest)
        for name in sorted(names):
            with (image_dir / name).open("rb") as handle:
                data = handle.read(MAX_IMAGE + 1)
            check_image(name, data)
            size += len(data)
            if size > MAX_ARCHIVE_BYTES:
                raise ValueError("Workspace exceeds the backup size limit")
            archive.writestr(f"images/{name}", data)


def read_backup(path):
    with zipfile.ZipFile(path) as archive:
        files = archive.infolist()
        names = {member.filename for member in files}
        if (len(files) != len(names) or len(files) > MAX_IMAGES + 1
                or sum(m.file_size for m in files) > MAX_ARCHIVE_BYTES):
            raise ValueError("Invalid or oversized workspace backup")
        member = archive.getinfo("workspace.json")
        if member.file_size > MAX_WORKSPACE:
            raise ValueError("Workspace backup manifest is too large")
        manifest = json.loads(archive.read(member))
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise ValueError("This archive is not a Streamlux workspace backup")
        workspace = Workspace.from_data(manifest["workspace"], backup=True)
        expected = assets(workspace)
        if names != {"workspace.json", *(f"images/{name}" for name in expected)}:
            raise ValueError("Workspace backup has missing or unexpected entries")
        images = {}
        for name in expected:
            item = archive.getinfo(f"images/{name}")
            if item.file_size > MAX_IMAGE:
                raise ValueError("Oversized image asset in workspace backup")
            data = archive.read(item)
            check_image(name, data)
            images[name] = data
    return workspace, images


def restore_backup(path, store, current):
    workspace, images = read_backup(path)
    if Path(path).resolve() == store.path.resolve():
        raise ValueError("Choose a backup archive outside the active workspace file")
    from datetime import UTC, datetime

    timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    recovery = store.path.parent / "backups" / f"before-restore-{timestamp}.streamlux"
    export_backup(recovery, current, store.images)
    for name, data in images.items():
        with atomic_file(store.images / name, "wb") as handle:
            handle.write(data)
    store.save(workspace)
    return workspace, recovery
