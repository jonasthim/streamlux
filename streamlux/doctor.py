"""Report current launcher, desktop entries, and USB permissions."""

import os
import shutil
import sys
from pathlib import Path

from . import __version__


def desktop_status():
    try:
        from .launcher import DESKTOP_NAME, PORTABLE_NAME, GLib, appimage_menu_entries, desktop_application
    except ImportError as error:
        yield f"App menu check unavailable ({error})"
        return

    data_dirs = (GLib.get_user_data_dir(), *GLib.get_system_data_dirs())
    for label, identity in (("Streamlux", DESKTOP_NAME), ("Streamlux (Portable)", PORTABLE_NAME)):
        filename = f"{identity}.desktop"
        if entry := desktop_application(filename):
            status = desktop_command_status(entry)
            yield f"{label} menu entry · {status} · {entry.get_property('filename')}"
        else:
            paths = [Path(directory) / "applications" / filename for directory in data_dirs]
            existing = next((path for path in paths if path.is_file() or path.is_symlink()), None)
            if existing is None:
                yield f"{label} menu entry · absent"
            else:
                yield f"{label} menu entry · desktop could not load {existing}"
    for entry, _ in appimage_menu_entries():
        status = desktop_command_status(entry)
        yield f"Streamlux (AppImage) menu entry · {status} · {entry.get_filename()}"


def desktop_command_status(entry):
    from .launcher import desktop_executable

    if not entry.should_show():
        return "hidden by the desktop"
    if not (executable := desktop_executable(entry)):
        return "no usable launch command"
    if target := shutil.which(executable):
        return f"launches {target}"
    return f"command unavailable ({executable})"


def usb_status():
    try:
        from StreamDeck.DeviceManager import ProbeError
        from StreamDeck.Transport.Transport import TransportError

        from .usb import USBDeviceManager, usb_device_permissions
    except (ImportError, OSError) as error:
        yield f"USB backend unavailable ({error})"
        return
    try:
        manager = USBDeviceManager()
        decks = manager.enumerate()
    except (ProbeError, OSError, TransportError) as error:
        yield f"USB discovery failed ({error})"
        return
    yield f"USB backend · {type(manager.transport).__name__}"
    if not decks:
        yield "No supported USB decks detected"
    for deck in decks:
        vendor, product = deck.vendor_id(), deck.product_id()
        name = f"{deck.deck_type()} ({vendor:04x}:{product:04x})"
        _, permissions = usb_device_permissions(deck.id(), vendor, product)
        yield f"{name} · {permissions}"


def run_doctor():
    launcher = os.environ.get("APPIMAGE") or os.environ.get("STREAMLUX_LAUNCHER") or sys.argv[0]
    print(f"Streamlux {__version__}")
    print(f"Running launcher · {Path(launcher).absolute()}")
    print(f"Shell command · {shutil.which('streamlux') or 'not on PATH'}")
    for line in desktop_status():
        print(line)
    for line in usb_status():
        print(line)
    return 0
