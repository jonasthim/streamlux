"""Report current launcher, desktop entries, and USB permissions."""

import os
import shutil
import sys
from pathlib import Path

from . import __version__


def desktop_status():
    try:
        from .launcher import DESKTOP_NAME, PORTABLE_NAME, GLib, desktop_application
    except ImportError as error:
        yield f"App menu check unavailable ({error})"
        return

    data_dirs = (GLib.get_user_data_dir(), *GLib.get_system_data_dirs())
    for label, identity in (("Streamlux", DESKTOP_NAME), ("Streamlux (Portable)", PORTABLE_NAME)):
        filename = f"{identity}.desktop"
        if entry := desktop_application(filename):
            status = desktop_command_status(entry, GLib)
            yield f"{label} menu entry · {status} · {entry.get_property('filename')}"
        else:
            paths = [Path(directory) / "applications" / filename for directory in data_dirs]
            existing = next((path for path in paths if path.is_file() or path.is_symlink()), None)
            if existing is None:
                yield f"{label} menu entry · absent"
            else:
                yield f"{label} menu entry · desktop could not load {existing}"


def desktop_command_status(entry, glib):
    if not entry.should_show():
        return "hidden by the desktop"
    try:
        _, arguments = glib.shell_parse_argv(entry.get_commandline() or "")
    except glib.Error:
        return "no usable launch command"
    if arguments[:2] == ["env", "--"] and len(arguments) > 2:
        arguments = arguments[2:]
    executable = arguments[0].replace("%%", "%")
    if target := shutil.which(executable):
        return f"launches {target}"
    return f"command unavailable ({executable})"


def usb_permissions(deck, *, sysfs, devices=Path("/dev/bus/usb")):
    from .usb import usb_port

    parent = usb_port(deck.id(), deck.vendor_id(), deck.product_id(), sysfs)
    if parent is None:
        return "device node could not be located"
    try:
        bus, number = (int((parent / field).read_text()) for field in ("busnum", "devnum"))
    except (OSError, ValueError):
        return "device node could not be located"
    node = devices / f"{bus:03d}" / f"{number:03d}"
    try:
        node.stat()
    except FileNotFoundError:
        return f"device node missing ({node})"
    except OSError:
        return f"device node could not be checked ({node})"
    if os.access(node, os.R_OK | os.W_OK):
        return "read/write permissions present"
    return "read/write permissions denied"


def usb_status():
    try:
        from StreamDeck.DeviceManager import ProbeError
        from StreamDeck.Transport.Transport import TransportError

        from .usb import USB_SYSFS, USBDeviceManager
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
        name = f"{deck.deck_type()} ({deck.vendor_id():04x}:{deck.product_id():04x})"
        yield f"{name} · {usb_permissions(deck, sysfs=USB_SYSFS)}"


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
