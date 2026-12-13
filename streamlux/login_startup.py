"""Manage the desktop login entry for the current user."""

import os
import sys
from pathlib import Path

from gi.repository import GLib

from .launcher import DESKTOP_NAME, GROUP, MARKER, desktop_exec_argument
from .storage import atomic_file

ENTRY_NAME = f"{DESKTOP_NAME}.desktop"
MANAGED_ELSEWHERE = "This login entry is managed by your desktop settings."
NO_LAUNCHER = "Start at login needs an installed Streamlux launcher, portable launcher, or AppImage."


def executable_file(path):
    return path.is_absolute() and path.is_file() and os.access(path, os.X_OK)


def running_launcher():
    appimage = os.environ.get("APPIMAGE") if os.environ.get("STREAMLUX_APPDIR") else None
    command = Path(appimage or os.environ.get("STREAMLUX_LAUNCHER") or sys.argv[0]).absolute()
    if not executable_file(command) or any(ord(char) < 32 or ord(char) == 127 for char in str(command)):
        raise ValueError(NO_LAUNCHER)
    if not appimage and command.name != "streamlux":
        raise ValueError(NO_LAUNCHER)
    return command, bool(appimage)


def entry_path():
    return Path(GLib.get_user_config_dir()) / "autostart" / ENTRY_NAME


def login_command(executable, appimage):
    # A fixed executable lets the systemd generator handle percent signs in the launcher path.
    # The shell runs a fixed script, with the path and options passed as individual arguments.
    launcher = desktop_exec_argument(executable)
    forward = desktop_exec_argument('exec "$@"')
    image_option = " --appimage-extract-and-run" if appimage else ""
    return f"/bin/sh -c {forward} streamlux {launcher}{image_option} --background"


def read_entry(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(MANAGED_ELSEWHERE)
    if not path.exists():
        if any(os.path.lexists(Path(directory) / "autostart" / ENTRY_NAME)
               for directory in GLib.get_system_config_dirs()):
            raise ValueError(MANAGED_ELSEWHERE)
        return None

    entry = GLib.KeyFile.new()
    try:
        entry.load_from_file(str(path), GLib.KeyFileFlags.KEEP_COMMENTS | GLib.KeyFileFlags.KEEP_TRANSLATIONS)
        command = Path(entry.get_string(GROUP, "TryExec"))
        declared = entry.get_string(GROUP, "Exec")
        # Refuse to replace an externally modified command even when our marker is still present.
        if (entry.get_boolean(GROUP, MARKER) and entry.get_string(GROUP, "Type") == "Application"
                and declared in {login_command(command, False), login_command(command, True)}):
            return entry
    except GLib.Error as error:
        raise ValueError(MANAGED_ELSEWHERE) from error
    raise ValueError(MANAGED_ELSEWHERE)


def allows_login(entry):
    keys, _ = entry.get_keys(GROUP)
    if "Hidden" in keys and entry.get_boolean(GROUP, "Hidden"):
        return False
    return "X-GNOME-Autostart-enabled" not in keys or entry.get_boolean(GROUP, "X-GNOME-Autostart-enabled")


def login_enabled():
    entry = read_entry(entry_path())
    return (entry is not None and allows_login(entry)
            and executable_file(Path(entry.get_string(GROUP, "TryExec"))))


def save_login_entry(path, entry, command, appimage):
    entry.set_string(GROUP, "TryExec", str(command))
    entry.set_string(GROUP, "Exec", login_command(command, appimage))
    with atomic_file(path, "w") as launcher:
        launcher.write(entry.to_data()[0])


def repair_login_launcher():
    path = entry_path()
    try:
        entry = read_entry(path)
        if entry is None or not allows_login(entry):
            return False
        previous = Path(entry.get_string(GROUP, "TryExec"))
        if not previous.is_absolute() or previous.exists():
            return False
        command, appimage = running_launcher()
    except (GLib.Error, ValueError):
        return False
    save_login_entry(path, entry, command, appimage)
    return True


def set_login_enabled(enabled):
    path = entry_path()
    existing = read_entry(path)
    if not enabled:
        if existing is not None:
            path.unlink(missing_ok=True)
        return
    command, appimage = running_launcher()
    entry = GLib.KeyFile.new()
    entry.set_string(GROUP, "Type", "Application")
    entry.set_string(GROUP, "Name", "Streamlux")
    entry.set_boolean(GROUP, "Terminal", False)
    entry.set_boolean(GROUP, MARKER, True)
    save_login_entry(path, entry, command, appimage)
