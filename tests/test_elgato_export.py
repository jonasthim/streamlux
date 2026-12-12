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
from streamlux.importer import (
    ADAPTOR,
    DIAL_STACK,
    VOLUME_CONTROLLER,
    WINDOW_LAYOUT,
    store_image,
)
from streamlux.model import Binding, DialStack, Page, Profile, Store
from streamlux.resource_assets import store_resource
from streamlux.shortcuts import elgato_shortcut


class ElgatoExportTests(unittest.TestCase):
    def test_window_layouts_and_clock_locations_round_trip_in_a_folder(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            folder = Page("Studio")
            profile = Profile("Controls", pages=[Page("Home"), folder])
            folder.parent = profile.page.id
            profile.page.keys["0,0"] = Binding("page", "Studio", folder.id)
            folder.keys = {
                "0,0": Binding("window_layout", value="left"),
                "1,0": Binding("window_layout", value="right"),
                "2,0": Binding("window_layout", value="maximize"),
                "3,0": Binding("window_layout", settings={"configuredBounds": "topHalf"}),
                "0,1": Binding("clock", value="Local", settings={"clock_format": "analog"}),
                "1,1": Binding("clock", value="Europe/Stockholm, America/New_York, Asia/Tokyo", settings={
                    "clock_format": "12h", "clock_selected": 1, "customNames": {"Asia/Tokyo": "Japan"},
                }),
            }
            output = base / "studio.streamDeckAction"
            export_elgato_action(output, store, profile, profile.page, "keys", "0,0")
            _, (converted,), _ = prepare_action(output, Page("Target"), "keys", "0,0")
            self.assertEqual([converted.keys[f"{i},0"].value for i in range(4)], ["left", "right", "maximize", ""])
            self.assertEqual(converted.keys["3,0"].settings, {"configuredBounds": "topHalf"})
            self.assertEqual(converted.keys["0,1"].value, "Local")
            self.assertEqual(converted.keys["0,1"].settings["clock_format"], "analog")
            clock = converted.keys["1,1"]
            self.assertEqual(clock.value, "America/New_York, Asia/Tokyo, Europe/Stockholm")
            self.assertEqual(clock.settings["clock_format"], "12h")
            self.assertEqual(clock.settings["customNames"], {"Asia/Tokyo": "Japan"})
            with zipfile.ZipFile(output) as package:
                self.assertIn("com.elgato.window-mover", json.loads(package.read("package.json"))["RequiredPlugins"])
                self.assertTrue(any(WINDOW_LAYOUT.encode() in package.read(name) for name in package.namelist()
                                    if name.endswith("/manifest.json")))

    def test_default_input_volume_dial_and_mute_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            profile = Profile("Controls")
            settings = {"audio_kind": "input", "audio_target": ""}
            mute = Binding("audio_device", "Microphone", settings={**settings, "audio_operation": "toggle"})
            adjust = Binding("audio_device", "Microphone", "3", settings={**settings, "audio_operation": "adjust"})
            profile.page.dials = {"2:press": mute, "2:cw": adjust, "2:ccw": adjust}
            profile.page.keys["0,0"] = mute
            output = base / "microphone.streamDeckAction"
            export_elgato_action(output, store, profile, profile.page, "keys", "0,0")
            placement, _, _ = prepare_action(output, Page("Recipient"), "keys", "1,0")
            self.assertEqual(placement.keys["1,0"].settings["audio_operation"], "toggle")
            self.assertEqual(placement.keys["1,0"].settings["audio_kind"], "input")
            export_elgato_action(output, store, profile, profile.page, "dials", "2:press")
            with zipfile.ZipFile(output) as archive:
                manifests = [json.loads(archive.read(path)) for path in archive.namelist()
                             if "/Profiles/" in path and path.endswith("manifest.json")]
                encoder = next(controller["Actions"]["0,0"] for page in manifests for controller in page["Controllers"]
                               if controller["Type"] == "Encoder" and controller.get("Actions"))
                self.assertEqual(VOLUME_CONTROLLER[encoder["UUID"]], "input")
                self.assertEqual(encoder["Settings"]["deviceId"], "default")
                self.assertEqual(encoder["Settings"]["volumeStep"], "3")
            placement, _, _ = prepare_action(output, Page("Recipient"), "dials", "1:press")
            self.assertEqual(placement.dials["1:press"].settings["audio_operation"], "toggle")
            for mode in ("cw", "ccw"):
                self.assertEqual(placement.dials[f"1:{mode}"].value, "3")
                self.assertEqual(placement.dials[f"1:{mode}"].settings["audio_operation"], "adjust")
            original = output.read_bytes()
            adjust.settings["audio_target"] = "alsa_input.usb"
            with self.assertRaisesRegex(ValueError, "default audio device"):
                export_elgato_action(output, store, profile, profile.page, "dials", "2:press")
            self.assertEqual(output.read_bytes(), original)

    def test_action_recovers_omitted_plugin_owner_from_archive_dependencies(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            source = base / "input.streamDeckAction"
            root = "Profiles/example.sdProfile"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("package.json", json.dumps({"FormatVersion": 1, "RequiredPlugins": [
                    "com.fixture", "com.fixture.plugin", "com.fixture.plugi",
                ]}))
                archive.writestr(f"{root}/manifest.json", json.dumps({"Pages": {"Pages": ["ROOT"]}}))
                archive.writestr(f"{root}/Profiles/ROOT/manifest.json", json.dumps({"Actions": {
                    "0,0": {"UUID": "com.fixture.plugin.action", "Settings": {"level": 12}},
                }}))
            placement, _, _ = prepare_action(source, Page("First"), "keys", "0,0")
            self.assertEqual(placement.keys["0,0"].plugin_source, {"UUID": "com.fixture.plugin"})
            store = Store(base / "workspace.json")
            output = base / "output.streamDeckAction"
            profile = Profile("Example", pages=[placement])
            export_elgato_action(output, store, profile, placement, "keys", "0,0")
            with zipfile.ZipFile(output) as package:
                self.assertEqual(json.loads(package.read("package.json"))["RequiredPlugins"], ["com.fixture.plugin"])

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
