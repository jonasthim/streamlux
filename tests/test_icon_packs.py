import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

from streamlux.icon_packs import install_icon_pack, read_icon, read_icon_pack
from streamlux.importer import store_image


class IconPackTests(unittest.TestCase):
    def test_installs_a_realistic_library_and_copies_only_chosen_artwork(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / "Art.streamDeckIconPack"
            prefix = "example.art.sdIconPack/"
            image = io.BytesIO()
            with Image.new("RGB", (72, 72), (12, 70, 145)) as pixels:
                pixels.save(image, format="PNG")
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr(prefix + "manifest.json", json.dumps({
                    "Name": "Artwork", "Author": "Studio", "Version": "1.2",
                }))
                archive.writestr(prefix + "icons.json", json.dumps([
                    {"path": "Controls/play.png", "name": "Play audio", "tags": ["Media", "Broadcast"]},
                    {"path": "../manifest.json", "name": "Outside entry", "tags": []},
                    {"path": r"C:\Outside.png", "name": "Drive entry", "tags": []},
                    {"path": "missing.svg", "name": "Missing entry", "tags": []},
                ]))
                archive.writestr(prefix + "icons/Controls/play.png", image.getvalue())
            directory = root / "library"
            pack = install_icon_pack(source, directory)
            self.assertEqual((pack.name, pack.author, pack.version), ("Artwork", "Studio", "1.2"))
            self.assertEqual(read_icon_pack(pack.path), pack)
            self.assertEqual(install_icon_pack(source, directory), pack)
            self.assertEqual(list(directory.iterdir()), [pack.path])
            icon, = pack.icons
            self.assertIn("broadcast", icon.terms)
            self.assertEqual(icon.name, "Play audio")
            with zipfile.ZipFile(pack.path) as archive:
                identity = store_image(root / "images", read_icon(archive, icon), svg=icon.svg)
            pack.path.unlink()
            with Image.open(root / "images" / identity) as saved:
                self.assertEqual(saved.getpixel((0, 0)), (12, 70, 145, 255))

    def test_failed_install_keeps_the_library_empty(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / "Broken.streamDeckIconPack"
            directory = root / "library"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("manifest.json", json.dumps({"Name": "Broken"}))
                archive.writestr("icons.json", json.dumps([{"name": "Missing", "path": "no-image.png"}]))
            with self.assertRaisesRegex(ValueError, "No usable icons"):
                install_icon_pack(source, directory)
            self.assertEqual(list(directory.iterdir()), [])
