"""Register an unpacked release or AppImage in the current user's app menu."""

import os
from pathlib import Path

from gi.repository import GLib

from .model import atomic_file

DESKTOP_NAME = "dev.streamlux.Streamlux"
GROUP = "Desktop Entry"
MARKER = "X-Streamlux-Managed"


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
    relative_entry = Path("applications") / f"{DESKTOP_NAME}.desktop"
    relative_icon = Path("icons/hicolor/scalable/apps") / f"{DESKTOP_NAME}.svg"
    target = local_share / relative_entry
    entry = GLib.KeyFile.new()
    try:
        if target.is_symlink():
            raise ValueError(f"{target} already exists. Move it before registering this copy.")
        if target.exists():
            entry.load_from_file(str(target), GLib.KeyFileFlags.NONE)
            if MARKER not in entry.get_keys(GROUP)[0] or not entry.get_boolean(GROUP, MARKER):
                raise ValueError(f"{target} already exists. Move it before registering this copy.")
        entry.load_from_file(str(share / relative_entry), GLib.KeyFileFlags.KEEP_TRANSLATIONS)
    except GLib.Error as error:
        raise ValueError(error.message) from error

    escaped = "".join(f"\\{char}" if char in '\\"\x60$' else "%%" if char == "%" else char
                      for char in str(executable))
    entry.set_string(GROUP, "Exec", f'"{escaped}"')
    entry.set_string(GROUP, "TryExec", str(executable))
    for action, option in (("Controls", "--panel"), ("Mixer", "--mixer")):
        entry.set_string(f"Desktop Action {action}", "Exec", f'"{escaped}" {option}')
    entry.set_boolean(GROUP, MARKER, True)
    with atomic_file(local_share / relative_icon, "wb") as icon:
        icon.write((share / relative_icon).read_bytes())
    with atomic_file(target, "w") as launcher:
        launcher.write(entry.to_data()[0])
    return target
