import json
import tempfile
import unittest
from pathlib import Path

from streamlux.gnome_extension import EXTENSION_FILES, EXTENSION_UUID, install_extension


class GnomeExtensionTests(unittest.TestCase):
    def test_installs_exact_bundle_and_keeps_repeated_install_unchanged(self):
        with tempfile.TemporaryDirectory() as work:
            path = install_extension(work)
            self.assertEqual(path, Path(work) / "gnome-shell" / "extensions" / EXTENSION_UUID)
            self.assertEqual({entry.name for entry in path.iterdir()}, set(EXTENSION_FILES))
            self.assertEqual(json.loads((path / "metadata.json").read_text())["uuid"], EXTENSION_UUID)
            previous = (path / "extension.js").stat()
            self.assertEqual(install_extension(work), path)
            self.assertEqual((path / "extension.js").stat().st_ino, previous.st_ino)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_preserves_an_existing_extension_and_symlink(self):
        with tempfile.TemporaryDirectory() as work:
            path = install_extension(work)
            extension = path / "extension.js"
            extension.write_text("custom content")
            with self.assertRaises(FileExistsError):
                install_extension(work)
            self.assertEqual(extension.read_text(), "custom content")
            extension.unlink()
            external = Path(work) / "outside.js"
            external.write_text("keep this")
            extension.symlink_to(external)
            with self.assertRaises(FileExistsError):
                install_extension(work)
            self.assertTrue(extension.is_symlink())
            self.assertEqual(external.read_text(), "keep this")
