"""Register an unpacked release or AppImage in the current user's app menu."""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import gi
from gi.repository import Gio, GLib

from .storage import atomic_file

try:
    gi.require_version("GioUnix", "2.0")
    from gi.repository import GioUnix
except (ImportError, ValueError):
    GioUnix = Gio

DESKTOP_NAME = "dev.streamlux.Streamlux"
PORTABLE_NAME = DESKTOP_NAME + ".Portable"
NATIVE_LAUNCHER = Path("/usr/bin/streamlux")
GROUP = "Desktop Entry"
MARKER = "X-Streamlux-Managed"
PROFILE_MIME = Path("mime/packages") / f"{DESKTOP_NAME}.mime.xml"


def desktop_application(application_id):
    if not application_id.endswith(".desktop") or "/" in application_id or "\x00" in application_id:
        return None
    try:
        return GioUnix.DesktopAppInfo.new(application_id)
    except TypeError:
        # Some PyGObject versions raise when the GIO constructor returns NULL.
        return None


def desktop_exec_argument(value):
    escaped = "".join(f"\\{char}" if char in '\\"\x60$' else "%%" if char == "%" else char
                      for char in str(value))
    return f'"{escaped}"'


def owned_launcher(path, local_share=None):
    if path.is_symlink() or not path.is_file():
        return False
    entry = GLib.KeyFile.new()
    try:
        entry.load_from_file(str(path), GLib.KeyFileFlags.NONE)
        if MARKER in entry.get_keys(GROUP)[0]:
            return entry.get_boolean(GROUP, MARKER)
        if local_share is not None:
            legacy = str(local_share / "streamlux/launch")
            return (entry.get_string(GROUP, "TryExec") == legacy
                    and entry.get_string(GROUP, "Exec") == f'"{legacy}"'
                    and entry.get_string(GROUP, "Name") == "Streamlux"
                    and entry.get_string(GROUP, "Icon") == DESKTOP_NAME
                    and entry.get_string(GROUP, "StartupWMClass") == DESKTOP_NAME)
    except GLib.Error:
        return False
    return False


def archive_launcher(path, local_share):
    backups = local_share / "streamlux/launcher-backups"
    backups.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="previous-", dir=backups))
    backup = directory / path.name
    try:
        path.rename(backup)
    except FileNotFoundError:
        directory.rmdir()
        return None
    except OSError:
        directory.rmdir()
        raise
    return backup


def refresh_desktop_entries(directory):
    if updater := shutil.which("update-desktop-database"):
        subprocess.run([updater, str(directory)], check=False)


def repair_native_launcher():
    packaged = os.environ.get("STREAMLUX_LAUNCHER")
    if not packaged or os.environ.get("APPIMAGE") or Path(packaged).resolve() != NATIVE_LAUNCHER:
        return None
    local_share = Path(GLib.get_user_data_dir())
    previous = local_share / "applications" / f"{DESKTOP_NAME}.desktop"
    if not owned_launcher(previous, local_share):
        return None
    _, backup = install_desktop()
    return backup


def install_desktop():
    packaged_launcher = os.environ.get("STREAMLUX_LAUNCHER")
    if not packaged_launcher:
        raise ValueError("Use the launcher from a Streamlux release archive or AppImage.")
    packaged_launcher = Path(packaged_launcher)
    executable = Path(os.environ.get("APPIMAGE") or packaged_launcher).resolve(strict=True)
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError("Make the Streamlux launcher executable first.")
    share = packaged_launcher.parent.parent / "share"
    local_share = Path(GLib.get_user_data_dir())
    applications = Path("applications")
    icons = Path("icons/hicolor/scalable/apps")
    native_entry = applications / f"{DESKTOP_NAME}.desktop"
    previous = local_share / native_entry
    recognized = owned_launcher(previous, local_share)
    if not os.environ.get("APPIMAGE") and executable == NATIVE_LAUNCHER:
        if (previous.exists() or previous.is_symlink()) and not recognized:
            raise ValueError(f"{previous} is a custom launcher. Move it before restoring the installed entry.")
        system_entry = NATIVE_LAUNCHER.parent.parent / "share" / native_entry
        if not system_entry.is_file():
            raise ValueError("The installed Streamlux desktop entry is missing.")
        backup = archive_launcher(previous, local_share) if recognized else None
        if backup is not None:
            refresh_desktop_entries(previous.parent)
        return system_entry, backup

    target = local_share / applications / f"{PORTABLE_NAME}.desktop"
    if (target.exists() or target.is_symlink()) and not owned_launcher(target):
        raise ValueError(f"{target} already exists. Move it before registering this copy.")
    entry = GLib.KeyFile.new()
    try:
        entry.load_from_file(str(share / native_entry), GLib.KeyFileFlags.KEEP_TRANSLATIONS)
    except GLib.Error as error:
        raise ValueError(error.message) from error

    command = desktop_exec_argument(executable)
    if "%" in str(executable):
        # GIO checks the first token before expanding the literal-percent field code.
        command = f"env -- {command}"
    entry.set_string(GROUP, "Exec", f"{command} %u")
    entry.set_string(GROUP, "TryExec", str(executable))
    entry.set_string(GROUP, "Name", "Streamlux (Portable)")
    entry.set_string(GROUP, "Icon", PORTABLE_NAME)
    for action, option in (("Controls", "--panel"), ("Mixer", "--mixer")):
        entry.set_string(f"Desktop Action {action}", "Exec", f"{command} {option}")
    entry.set_boolean(GROUP, MARKER, True)
    if (definition := share / PROFILE_MIME).is_file():
        with atomic_file(local_share / PROFILE_MIME, "wb") as mime:
            mime.write(definition.read_bytes())
        if updater := shutil.which("update-mime-database"):
            result = subprocess.run([updater, str(local_share / "mime")], check=False)
            if result.returncode:
                raise ValueError("The desktop file type database could not be updated.")
    with atomic_file(local_share / icons / f"{PORTABLE_NAME}.svg", "wb") as icon:
        icon.write((share / icons / f"{DESKTOP_NAME}.svg").read_bytes())
    with atomic_file(target, "w") as launcher:
        launcher.write(entry.to_data()[0])
    backup = archive_launcher(previous, local_share) if recognized else None
    refresh_desktop_entries(target.parent)
    return target, backup
