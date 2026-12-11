"""Install the bundled GNOME extension for the current desktop user."""

import tempfile
from pathlib import Path

from gi.repository import Gio, GLib

EXTENSION_UUID = "streamlux-app-profiles@jonasthim.github.io"
EXTENSION_FILES = ("metadata.json", "extension.js")


def install_extension(data_home=None):
    assets = Path(__file__).with_name("gnome-focus")
    bundle = {name: (assets / name).read_bytes() for name in EXTENSION_FILES}
    extensions = Path(data_home or GLib.get_user_data_dir()) / "gnome-shell" / "extensions"
    destination = extensions / EXTENSION_UUID
    extensions.mkdir(parents=True, exist_ok=True)

    def installed():
        if (destination.is_dir() and not destination.is_symlink()
                and {item.name for item in destination.iterdir()} == set(bundle)
                and all((destination / name).is_file()
                        and not (destination / name).is_symlink()
                        and (destination / name).read_bytes() == data for name, data in bundle.items())):
            return destination
        raise FileExistsError(f"A different extension already exists at {destination}")

    if destination.exists() or destination.is_symlink():
        return installed()
    with tempfile.TemporaryDirectory(prefix=".streamlux-", dir=extensions) as staging:
        payload = Path(staging) / EXTENSION_UUID
        payload.mkdir()
        for name, data in bundle.items():
            (payload / name).write_bytes(data)
        try:
            Gio.File.new_for_path(str(payload)).move(Gio.File.new_for_path(str(destination)),
                                                    Gio.FileCopyFlags.NO_FALLBACK_FOR_MOVE)
        except GLib.Error as error:
            if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.EXISTS):
                return installed()
            raise
    return destination
