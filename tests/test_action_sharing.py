import json
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path

from PIL import Image

from streamlux.action_sharing import export_action, prepare_action
from streamlux.backup import store_media
from streamlux.countdowns import write_chime
from streamlux.importer import store_image
from streamlux.model import Binding, DialStack, Page, Profile, Store
from streamlux.resource_assets import store_resource


class ActionSharingTests(unittest.TestCase):
    def test_folder_round_trip_rebases_links_and_embeds_only_its_media(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            source = Store(path / "original" / "workspace.json")
            destination = Store(path / "recipient" / "workspace.json")
            root = Page("Controls")
            folder = Page("Soundboard", parent=root.id, folder_exit_ms=250)
            nested = Page("Recording", parent=folder.id)
            other = Page("Other", parent=root.id)
            profile = Profile("Fixture", pages=[root, folder, nested, other])
            root.keys["1,0"] = Binding("page", "Soundboard", folder.id)
            root.keys["2,0"] = Binding("page", "Other", other.id)
            self.assertTrue(profile.set_key_pinned(root, "1,0", True))
            folder.keys["0,0"] = Binding("back")
            folder.keys["1,0"] = Binding("page", "Recording", nested.id)
            pixels = BytesIO()
            Image.new("RGB", (6, 6), "purple").save(pixels, format="PNG")
            image = store_image(source.images, pixels.getvalue())
            resource = store_resource(source.resources, "settings.json", b'{"fixture":true}')
            clip = path / "local.wav"
            write_chime(clip)
            nested.keys["0,0"] = Binding("plugin", "Fixture", "test.action", image=image, resources={"config": resource})
            nested.keys["1,0"] = Binding("sound", value=str(clip))
            nested.keys["2,0"] = Binding("countdown", value="10", settings={"timer_alarm": "custom", "timer_file": str(clip)})
            archive = path / "soundboard.streamlux-action"
            export_action(archive, source, profile, root, "keys", "1,0")

            target_page = Page("Other workspace")
            control, children, media = prepare_action(archive, target_page, "keys", "3,1")
            copied, child = children
            self.assertNotEqual(copied.id, folder.id)
            self.assertNotEqual(child.id, nested.id)
            self.assertEqual((copied.parent, child.parent), (target_page.id, copied.id))
            self.assertEqual(copied.folder_exit_ms, 250)
            self.assertEqual(control.keys["3,1"].value, copied.id)
            self.assertEqual(copied.keys["1,0"].value, child.id)
            self.assertEqual(copied.keys["0,0"].kind, "back")
            self.assertEqual(child.keys["0,0"].resources, {"config": resource})
            embedded = child.keys["1,0"].settings["sound_asset"]
            self.assertEqual(child.keys["1,0"].value, "")
            self.assertEqual(child.keys["2,0"].settings["sound_asset"], embedded)
            self.assertEqual(child.keys["2,0"].settings["timer_file"], "")
            self.assertEqual(set(media), {image, resource, embedded})
            store_media(destination, media)
            self.assertEqual((destination.sounds / embedded).read_bytes(), clip.read_bytes())
            self.assertEqual((destination.resources / resource).read_bytes(), b'{"fixture":true}')
            self.assertEqual(nested.keys["1,0"].value, str(clip))

    def test_dial_stack_stays_intact_and_rejects_a_key_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = Store(Path(temporary) / "workspace.json")
            profile = Profile("Soundboard")
            stack = DialStack([{"cw": Binding("brightness", value="10")}, {"press": Binding("mute")}], selected=1)
            profile.pinned.dial_stacks["2"] = stack
            path = Path(temporary) / "dial.streamlux-action"
            export_action(path, store, profile, profile.page, "dials", "2:cw")
            target = Page("Recipient")
            with self.assertRaisesRegex(ValueError, "belongs on a dial"):
                prepare_action(path, target, "keys", "3,0")
            control, folders, media = prepare_action(path, target, "dials", "1:ccw")
            self.assertEqual(control.dial_stacks, {"1": stack})
            self.assertEqual(folders, [])
            self.assertEqual(media, {})

    def test_elgato_package_reads_one_action_and_rejects_a_profile_in_disguise(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "shared.streamDeckAction"

            def write(actions):
                with zipfile.ZipFile(path, "w") as archive:
                    archive.writestr("package.json", json.dumps({"FormatVersion": 1}))
                    archive.writestr("Profiles/test.sdProfile/manifest.json", json.dumps({"Pages": {"Pages": ["ROOT"]}}))
                    archive.writestr("Profiles/test.sdProfile/Profiles/ROOT/manifest.json", json.dumps({"Actions": actions}))

            record = {"UUID": "com.elgato.streamdeck.system.website", "Settings": {"path": "https://example.org"}}
            write({"3,0": record})
            control, _, _ = prepare_action(path, Page("Target"), "keys", "0,0")
            self.assertEqual(control.keys["0,0"].value, "https://example.org")
            write({"3,0": record, "1,0": record})
            with self.assertRaisesRegex(ValueError, "exactly one"):
                prepare_action(path, Page("Target"), "keys", "0,0")
