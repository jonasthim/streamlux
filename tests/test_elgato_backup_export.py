import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from streamlux.elgato_export import (
    ELGATO_BACKUP_EXTENSION,
    EXPORT_TARGETS,
    prepare_elgato_backup,
)
from streamlux.image_animation import stored_animation
from streamlux.importer import read_profiles, store_image
from streamlux.layouts import DEVICE_MODELS
from streamlux.model import Binding, DialStack, Page, Profile, Store
from streamlux.profile_switch import switch_page_id
from streamlux.resource_assets import store_resource


class ElgatoBackupExportTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.store = Store(self.folder / "workspace.json")
        self.output = self.folder / f"Profiles{ELGATO_BACKUP_EXTENSION}"

    def test_native_backup_keeps_models_links_dial_artwork_and_resources(self):
        source = Profile("Mixer")
        target = Profile("Stage", pages=[Page("Overview"), Page("Meters")])
        target.page_id = target.pages[1].id
        mini = Profile("Portable")
        first = store_resource(self.store.resources, "settings.json", b'{"value":1}')
        second = store_resource(self.store.resources, "settings.json", b'{"value":2}')
        plugin = {"UUID": "example.stage", "Name": "Stage", "Version": "1.0"}
        source.page.keys["0,0"] = Binding("switch_profile", "Meters", target.id,
                                         settings={"target_page": target.page_id, "target_deck": ""})
        source.page.keys["1,0"] = Binding("plugin", value="example.stage.source", plugin_source=plugin,
                                         resources={"config": first})
        target.page.keys["0,0"] = Binding("plugin", value="example.stage.target", plugin_source=plugin,
                                         resources={"config": second})
        with io.BytesIO() as raw:
            red, blue = (Image.new("RGB", (20, 20), color) for color in ("red", "blue"))
            red.save(raw, "GIF", save_all=True, append_images=[blue], duration=[50, 90], loop=0)
            artwork = store_image(self.store.images, raw.getvalue())
        wheel = DialStack([
            {"press": Binding("paste_text", "Earlier", "One")},
            {"press": Binding("paste_text", "Later", "Two", image=artwork)},
        ], selected=1, wheel=True, inverted=True)
        source.page.dial_stacks["0"] = wheel
        plan = prepare_elgato_backup(self.store, [(source, "Stream Deck +"), (target, "Stream Deck +"),
                                                  (mini, "Stream Deck Mini")])
        self.assertEqual(plan.omissions, [])
        plan.save(self.output)
        with ZipFile(self.output) as archive:
            self.assertNotIn("package.json", archive.namelist())
            catalog = json.loads(archive.read("Resources/manifest.json"))["resources"]
            self.assertEqual({archive.read("Resources/" + entry["file"]) for entry in catalog.values()},
                             {b'{"value":1}', b'{"value":2}'})

        recipient = Store(self.folder / "recipient" / "workspace.json")
        recovered = {profile.name: profile for profile in read_profiles(
            self.output, recipient.images, resource_dir=recipient.resources,
        )}
        mixer, stage = recovered["Mixer"], recovered["Stage"]
        self.assertEqual(mixer.source_model, DEVICE_MODELS[EXPORT_TARGETS["Stream Deck +"].name])
        self.assertEqual(recovered["Portable"].source_model, DEVICE_MODELS[EXPORT_TARGETS["Stream Deck Mini"].name])
        switch = mixer.page.keys["0,0"]
        self.assertEqual(switch.value, stage.id)
        self.assertEqual(switch_page_id(switch, stage), stage.page.id)
        self.assertEqual(stage.page.name, "Meters")
        self.assertEqual(mixer.page.keys["1,0"].resources, {"config": first})
        self.assertEqual(stage.page.keys["0,0"].resources, {"config": second})
        restored = mixer.page.dial_stacks["0"]
        self.assertTrue(restored.wheel and restored.inverted)
        self.assertEqual([layer["press"].title for layer in restored.layers], ["Earlier", "Later"])
        self.assertEqual(restored.selected, 1)
        self.assertEqual(stored_animation(recipient.images / restored.active["press"].image).ends, (50, 140))

    def test_backup_reviews_incompatible_actions_and_optional_windows_applications(self):
        source = Profile("Source", windows_application=r"C:\Apps\Source.exe")
        target = Profile("Target")
        source.page.keys["0,0"] = Binding("switch_profile", "Go to target", target.id)
        selections = [(source, "Stream Deck +"), (target, "Stream Deck Mini")]
        plan = prepare_elgato_backup(self.store, selections)
        self.assertTrue(any("different Windows deck model" in note for note in plan.omissions))
        self.assertTrue(any("Choose a Windows application" in note for note in plan.omissions))
        with self.assertRaisesRegex(ValueError, "Review"):
            plan.save(self.output)
        self.assertFalse(self.output.exists())
        with self.assertRaisesRegex(ValueError, "extension"):
            plan.save(self.output.with_suffix(".zip"), compatible_only=True)
        plan.save(self.output, compatible_only=True)
        restored = {profile.name: profile for profile in read_profiles(self.output)}
        self.assertEqual(restored["Source"].windows_application, "")
        self.assertNotIn("0,0", restored["Source"].page.keys)
        plan = prepare_elgato_backup(self.store, selections, include_windows_application=True)
        self.assertTrue(any(source.windows_application in note for note in plan.adjustments))
        plan.save(self.output, compatible_only=True)
        restored = {profile.name: profile for profile in read_profiles(self.output)}
        self.assertEqual(restored["Source"].windows_application, source.windows_application)

    def test_backup_limits_and_duplicate_profiles(self):
        profile, other = Profile("One"), Profile("Two")
        selections = [(profile, "Stream Deck +"), (other, "Stream Deck +")]
        with self.assertRaisesRegex(ValueError, "only once"):
            prepare_elgato_backup(self.store, selections + [selections[0]])
        with patch("streamlux.elgato_export.MAX_PROFILE_MANIFESTS", 6), self.assertRaisesRegex(ValueError, "size limit"):
            prepare_elgato_backup(self.store, selections)
