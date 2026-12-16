"""Install the bundled GNOME extension for the current desktop user."""

import hashlib
import tempfile
from pathlib import Path

from gi.repository import Gio, GLib

from .model import atomic_file

EXTENSION_UUID = "streamlux-app-profiles@jonasthim.github.io"
EXTENSION_FILES = ("metadata.json", "extension.js")
PREVIOUS_SCRIPTS = {
    "b5a78bc0f85cd76a7830f67dbfc4d68d079c3924f97a698e8579f51e1421a038",
    "3f1f7924c4eac0aedbcff6b7f99b59520ae2a1bc3b5c67d7b83b7e4c7c48063f",
    "6a1a0c837464be4b17dbb5e25b621b1067c6185ee9a76beb1c8cb7dfb95a597f",
    "b9caf281bc0df493848898b9f1201fec28cea168950b89e6f351ccb1e679f86d",
    "e23ab75aaede97e86b27a5b01e53ceac17ecc26dcd981d4309edd0d3045536b2",
}


def install_extension(data_home=None):
    assets = Path(__file__).with_name("gnome-focus")
    bundle = {name: (assets / name).read_bytes() for name in EXTENSION_FILES}
    extensions = Path(data_home or GLib.get_user_data_dir()) / "gnome-shell" / "extensions"
    destination = extensions / EXTENSION_UUID
    extensions.mkdir(parents=True, exist_ok=True)

    def installed():
        if (destination.is_dir() and not destination.is_symlink()
                and {item.name for item in destination.iterdir()} == set(bundle)
                and all((destination / name).is_file() and not (destination / name).is_symlink() for name in bundle)):
            current = {name: (destination / name).read_bytes() for name in bundle}
            if current == bundle:
                return destination
            if (current["metadata.json"] == bundle["metadata.json"]
                    and hashlib.sha256(current["extension.js"]).hexdigest() in PREVIOUS_SCRIPTS):
                with atomic_file(destination / "extension.js", "wb") as file:
                    file.write(bundle["extension.js"])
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
