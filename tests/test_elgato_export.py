import json
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path

from PIL import Image

from streamlux.action_sharing import prepare_action
from streamlux.backup import store_media
from streamlux.countdowns import write_chime
from streamlux.elgato_export import export_elgato_action, windows_hotkey
from streamlux.importer import ADAPTOR, DIAL_STACK, store_image
from streamlux.model import Binding, DialStack, Page, Profile, Store
from streamlux.resource_assets import store_resource
from streamlux.shortcuts import elgato_shortcut


class ElgatoExportTests(unittest.TestCase):
    def test_windows_package_keeps_nested_folders_and_embeds_resources(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "original" / "workspace.json")
            home = Page("Home")
            folder = Page("Editing", parent=home.id, folder_exit_ms=4000)
            nested = Page("Commands", parent=folder.id)
            profile = Profile("Test", pages=[home, folder, nested])
            pixels = BytesIO()
            Image.new("RGB", (4, 4), "turquoise").save(pixels, format="PNG")
            image = store_image(store.images, pixels.getvalue())
            home.keys["2,1"] = Binding("page", "Editing", folder.id, image)
            folder.keys["0,0"] = Binding("back")
            folder.keys["1,0"] = Binding("page", "Commands", nested.id)
            folder.keys["2,0"] = Binding("sequence", "Editing task", steps=[
                Binding("hotkey", value="Ctrl+F"),
                Binding("delay", value="150"),
                Binding("paste_text", value="Chapter title", settings={"send_enter": True}),
            ], folder_exit_ms=0)
            sound = base / "clip.wav"
            write_chime(sound)
            nested.keys["0,0"] = Binding("sound", value=str(sound))
            resource = store_resource(store.resources, "config.json", b'{"value":1}')
            nested.keys["1,0"] = Binding("plugin", value="example.plugin.key", resources={"config": resource},
                                         plugin_source={"UUID": "example.plugin", "Name": "Fixture", "Version": "1.0"})
            output = base / "share.streamDeckAction"
            export_elgato_action(output, store, profile, home, "keys", "2,1")
            with zipfile.ZipFile(output) as package:
                metadata = json.loads(package.read("package.json"))
                self.assertEqual((metadata["FormatVersion"], metadata["OSType"], metadata["DeviceModel"]),
                                 (1, "Windows", "Fake/Storage"))
                self.assertIn("example.plugin", metadata["RequiredPlugins"])
                self.assertEqual(len(json.loads(package.read("Resources/manifest.json"))["resources"]), 2)

            target = Page("Recipient")
            control, (copied_folder, copied_nested), media = prepare_action(output, target, "keys", "3,0")
            self.assertEqual(control.keys["3,0"].value, copied_folder.id)
            self.assertEqual(control.keys["3,0"].image, image)
            self.assertEqual(copied_folder.parent, target.id)
            self.assertEqual(copied_folder.folder_exit_ms, 4000)
            self.assertEqual(copied_folder.keys["1,0"].value, copied_nested.id)
            self.assertEqual(copied_nested.parent, copied_folder.id)
            sequence = copied_folder.keys["2,0"]
            self.assertEqual(sequence.folder_exit_ms, 0)
            self.assertEqual([step.value for step in sequence.steps], ["Ctrl+f", "150", "Chapter title"])
            self.assertIs(sequence.steps[2].settings["send_enter"], True)
            self.assertEqual(copied_nested.keys["1,0"].resources, {"config": resource})
            asset = copied_nested.keys["0,0"].settings["sound_asset"]
            self.assertEqual(media[asset], sound.read_bytes())
            recipient = Store(base / "recipient" / "workspace.json")
            store_media(recipient, media)
            self.assertEqual((recipient.resources / resource).read_bytes(), b'{"value":1}')

    def test_dial_stack_exports_a_complete_encoder_and_preserves_turn_direction(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            profile = Profile("Deck")
            profile.pinned.dial_stacks["3"] = DialStack([
                {"ccw": Binding("brightness", value="5"), "cw": Binding("brightness", value="5")},
                {"press": Binding("set_brightness", value="50")},
            ], selected=1, show_indicator=False)
            output = base / "dial.streamDeckAction"
            export_elgato_action(output, store, profile, profile.page, "dials", "3:press")
            with zipfile.ZipFile(output) as archive:
                pages = [json.loads(archive.read(path)) for path in archive.namelist()
                         if "/Profiles/" in path and path.endswith("manifest.json")]
                encoder = next(controller["Actions"]["0,0"] for page in pages for controller in page["Controllers"]
                               if controller["Type"] == "Encoder" and controller.get("Actions"))
                self.assertEqual(encoder["UUID"], DIAL_STACK)
                self.assertEqual(encoder["Actions"][0]["UUID"], ADAPTOR)
                self.assertEqual(encoder["Actions"][0]["Actions"][0]["Settings"]["actionIdx"], 1)
            placement, _, _ = prepare_action(output, Page("Recipient"), "dials", "1:press")
            self.assertEqual(placement.dial_stacks["1"].layers[0]["ccw"].value, "5")
            self.assertEqual(placement.dial_stacks["1"].layers[0]["cw"].value, "5")
            self.assertEqual(placement.dial_stacks["1"].selected, 1)
            self.assertFalse(placement.dial_stacks["1"].show_indicator)

    def test_nonportable_commands_leave_the_destination_intact(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            profile = Profile("Controls")
            profile.page.keys["0,0"] = Binding("command", "Open Konsole", "konsole")
            path = base / "existing.streamDeckAction"
            path.write_bytes(b"existing share")
            with self.assertRaisesRegex(ValueError, "Open Konsole"):
                export_elgato_action(path, store, profile, profile.page, "keys", "0,0")
            self.assertEqual(path.read_bytes(), b"existing share")

    def test_legacy_windows_keyboard_fields(self):
        shortcuts = {"Ctrl+F": "Ctrl+f", "Ctrl+Shift+PageUp": "Shift+Ctrl+Page_Up", "Alt+KP_Divide": "Alt+KP_Divide"}
        for shortcut, expected in shortcuts.items():
            with self.subTest(shortcut=shortcut):
                self.assertEqual(elgato_shortcut({"Hotkeys": [windows_hotkey(shortcut)]}, "press"), expected)
        self.assertEqual(windows_hotkey("Ctrl+F")["VKeyCode"], 0x46)
        self.assertEqual(windows_hotkey("KP_Divide")["KeyModifiers"], 0x24000)
        with self.assertRaisesRegex(ValueError, "cannot represent"):
            windows_hotkey("RightCtrl+F")
