import io
import struct
import tempfile
import unittest
from functools import reduce
from operator import xor
from pathlib import Path

from PIL import Image

from streamlux.importer import read_profiles
from streamlux.profile_setup import setup_issues
from streamlux.title_style import TitleStyle


def qt_text(text):
    data = text.encode("utf-16-be")
    return struct.pack(">I", len(data)) + data


def qt_value(value):
    if type(value) is int:
        kind, payload = 2, struct.pack(">i", value)
    elif isinstance(value, str):
        kind, payload = 10, qt_text(value)
    elif isinstance(value, dict):
        kind, payload = 8, qt_map(value)
    else:
        kind, payload = value
    return struct.pack(">IB", kind, 0) + payload


def qt_map(settings):
    return (struct.pack(">I", len(settings))
            + b"".join(qt_text(key) + qt_value(value) for key, value in reversed(sorted(settings.items()))))


def layout_file(keys, *, version="1.0.0.708"):
    settings = {"SettingsVersion": version, "KeyItemModel": {"KeyCnt": 15, **keys}}
    payload = qt_map(settings)
    checksum = reduce(xor, (byte if byte < 128 else byte - 256 for byte in payload), 0xbb)
    return qt_map({**settings, "CHKSUM_TAG": checksum})


def key(index, action, settings=None, *, face=None):
    return {"actionTypeString": action, "keyIdx": index, "cfIdx": 1,
            "keyActionMap_0": {}, "keyActionMap_1": settings or {},
            "keyRenderMap_0": {"text": "Other face"}, "keyRenderMap_1": face or {}}


class ClassicLayoutTests(unittest.TestCase):
    def test_import_uses_original_coordinates_folders_current_titles_and_local_obs_setup(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            path = root / "Legacy.IIC"
            file = io.BytesIO()
            Image.new("RGB", (72, 72), "#bd3460").save(file, format="PNG")
            type_font = (64, qt_text("Aril") + qt_text("") + struct.pack(
                ">diBHBBBHBiiBB", 12, -1, 5, 1, 0, 50, 0x10, 0, 1, 0, 0, 0, 0,
            ))
            path.write_bytes(layout_file({
                "keyMap_0": key(7, "KAT_OPEN_WEBSITE", {"path": "https://example.test/"}),
                "keyMap_1": key(2, "KAT_OBS_TOGGLE_SOURCE", face={
                    "text": "Overlay", "textAlign": 36,
                    "textFont": type_font, "textColor": (67, struct.pack(">B5H", 1, 65535, 65535, 0, 0, 0)),
                    "userImg": (65, b"\0\0\0\1" + file.getvalue()),
                }),
                "keyMap_2": key(14, "KAT_FOLDER", {
                    "childListCnt": 2,
                    "childMap_0": key(0, "KAT_LINK_BUTTON"),
                    "childMap_1": key(6, "KAT_MULTIMEDIA", {"actionIdx": 1}),
                }, face={"text": "Media"}),
                "keyMap_3": key(4, "KAT_TWITCH_POST_CHAT_MSG", {"accountId": "foreign-account"}),
            }))
            images = root / "images"
            profile, = read_profiles(path, images)
            home, folder = profile.pages
            self.assertEqual((profile.name, profile.source_model), ("Legacy", "20GAA9901"))
            self.assertEqual(home.keys["2,1"].value, "https://example.test/")
            source = home.keys["2,0"]
            self.assertEqual((source.kind, source.value, source.title), ("obs_source", "", "Overlay"))
            self.assertEqual(source.title_style, TitleStyle("top", 12, "#ff0000", "Aril", "Regular", False))
            with Image.open(images / source.image) as image:
                self.assertEqual(image.getpixel((36, 36))[:3], (189, 52, 96))
            self.assertEqual((folder.name, folder.parent, home.keys["4,2"].value), ("Media", home.id, folder.id))
            self.assertEqual((folder.keys["0,0"].kind, folder.keys["1,1"].kind), ("back", "play"))
            unsupported = home.keys["4,0"]
            self.assertEqual((unsupported.kind, unsupported.value), ("unavailable", "KAT_TWITCH_POST_CHAT_MSG"))
            self.assertEqual(unsupported.settings, {})
            self.assertIn("Choose a local OBS scene source.",
                          [issue.message for issue in setup_issues(profile, [profile], None)])

    def test_rejects_bad_checksum_invalid_version_duplicate_keys_and_invalid_image(self):
        keys = {"keyMap_0": key(0, "KAT_OBS_SECLECT_SCENE")}
        valid = layout_file(keys)
        cases = (
            (valid[:-1], "truncated"),
            (valid.replace(qt_text("Other face"), qt_text("Other care")), "checksum does not match"),
            (layout_file(keys, version="1.0.0.709"), "1.0.0.708"),
            (layout_file({**keys, "keyMap_1": key(0, "KAT_OPEN_WEBSITE")}), "duplicate key positions"),
            (layout_file({"keyMap_0": key(0, "KAT_OBS_SECLECT_SCENE",
                                         face={"userImg": (65, b"\0\0\0\1not-png!")})}), "unsupported embedded image"),
        )
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for data, error in cases:
                with self.subTest(error=error):
                    path = root / "bad.iic"
                    path.write_bytes(data)
                    images = root / "images"
                    with self.assertRaisesRegex(ValueError, error):
                        read_profiles(path, images)
                    self.assertFalse(images.exists())
