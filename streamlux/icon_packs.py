"""Read and store Elgato icon packs without extracting their files."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from shutil import copyfileobj
from tempfile import TemporaryFile
from zipfile import ZipFile

from .backup import MAX_ARCHIVE_BYTES
from .importer import MAX_IMAGE, MAX_MANIFEST
from .storage import atomic_file

PACK_SUFFIX = ".streamDeckIconPack"
ICON_SUFFIXES = {".svg", ".png", ".apng", ".jpg", ".jpeg", ".gif", ".webp"}


@dataclass(frozen=True)
class PackIcon:
    name: str
    member: PurePosixPath
    terms: str

    @property
    def svg(self):
        return self.member.suffix.casefold() == ".svg"


@dataclass(frozen=True)
class IconPack:
    path: Path
    name: str
    author: str
    version: str
    icons: tuple[PackIcon, ...]


def _read_member(archive, member, limit):
    info = archive.getinfo(str(member))
    if info.file_size > limit:
        raise ValueError(f"{member.name} exceeds the import size limit")
    return archive.read(info)


def read_icon(archive, icon):
    return _read_member(archive, icon.member, MAX_IMAGE)


def _archive_icon(root, record, names):
    if not isinstance(record, dict):
        return None
    path, name, tags = record.get("path"), record.get("name"), record.get("tags")
    if not isinstance(path, str) or not isinstance(name, str) or not name.strip():
        return None
    relative = PurePosixPath(path.replace("\\", "/"))
    if relative.is_absolute() or PureWindowsPath(path).drive or ".." in relative.parts:
        return None
    member = root / "icons" / relative
    if member.suffix.casefold() not in ICON_SUFFIXES or str(member) not in names:
        return None
    terms = [name, relative.stem]
    if isinstance(tags, list):
        terms.extend(tag for tag in tags if isinstance(tag, str))
    return PackIcon(name.strip(), member, " ".join(terms).casefold())


def _read_pack(archive, path):
    files = archive.infolist()
    names = {item.filename for item in files}
    if len(files) != len(names) or sum(item.file_size for item in files) > MAX_ARCHIVE_BYTES:
        raise ValueError("Invalid or oversized icon pack")
    roots = []
    for member in names:
        candidate = PurePosixPath(member)
        if (candidate.name == "manifest.json" and not candidate.is_absolute() and ".." not in candidate.parts
                and (candidate.parent == PurePosixPath(".") or candidate.parent.suffix.casefold() == ".sdiconpack")
                and str(candidate.parent / "icons.json") in names):
            roots.append(candidate.parent)
    if len(roots) != 1:
        raise ValueError("Expected one Elgato icon pack")
    root = roots[0]
    manifest = json.loads(_read_member(archive, root / "manifest.json", MAX_MANIFEST))
    catalog = json.loads(_read_member(archive, root / "icons.json", MAX_MANIFEST))
    if (not isinstance(manifest, dict) or not isinstance(catalog, list)
            or not isinstance(name := manifest.get("Name"), str) or not name.strip()):
        raise ValueError("Invalid icon pack metadata")
    icons = [icon for item in catalog if (icon := _archive_icon(root, item, names)) is not None]
    if not icons:
        raise ValueError("No usable icons found in the pack")
    author, version = manifest.get("Author"), manifest.get("Version")
    return IconPack(path, name.strip(), author.strip() if isinstance(author, str) else "",
                    version.strip() if isinstance(version, str) else "",
                    tuple(sorted(icons, key=lambda icon: (icon.name.casefold(), icon.member))))


def read_icon_pack(path):
    with ZipFile(path) as archive:
        return _read_pack(archive, path)


def install_icon_pack(source, directory):
    """Validate a bounded copy before adding it to the local library."""
    digest = hashlib.sha256()
    length = 0
    directory.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as input_file, TemporaryFile(dir=directory) as staged:
        while chunk := input_file.read(1024 * 1024):
            length += len(chunk)
            if length > MAX_ARCHIVE_BYTES:
                raise ValueError("The icon pack exceeds the import size limit")
            digest.update(chunk)
            staged.write(chunk)
        path = directory / f"{digest.hexdigest()}{PACK_SUFFIX}"
        with ZipFile(staged) as archive:
            pack = _read_pack(archive, path)
        staged.seek(0)
        with atomic_file(path, "wb") as target:
            copyfileobj(staged, target)
    return pack
