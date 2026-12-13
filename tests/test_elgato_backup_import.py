import io
import json
import unittest
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from zipfile import ZipFile

from PIL import Image

from streamlux.elgato_export import prepare_elgato_backup
from streamlux.importer import elgato_archive_profiles, read_profiles, store_image
from streamlux.model import Binding, Profile, Store, Workspace
from streamlux.profile_import import prepare_elgato_import


class ElgatoBackupSelectionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = Store(self.root / "source" / "workspace.json")
        self.staging = Store(self.root / "staging" / "workspace.json")
        self.path = self.root / "Selected profiles.streamDeckProfilesBackup"
        self.plugins = SimpleNamespace(available_actions={})
        origin, middle, leaf, unrelated = (Profile(name) for name in ("Mix", "Stage", "Recording", "Travel"))
        origin.pinned.keys["0,0"] = Binding("switch_profile", "Stage", middle.id)
        middle.page.keys["0,0"] = Binding("sequence", steps=[Binding("switch_profile", "Recording", leaf.id)])
        leaf.page.keys["0,0"] = Binding("switch_profile", "Return to Mix", origin.id)
        self.primary = self.add_icon(origin, "blue")
        self.linked_icon = self.add_icon(leaf, "green")
        self.excluded_icon = self.add_icon(unrelated, "red")
        plan = prepare_elgato_backup(self.source, [
            (origin, "Stream Deck +"), (middle, "Stream Deck +"), (leaf, "Stream Deck +"),
            (unrelated, "Stream Deck Mini"),
        ])
        self.assertEqual(plan.omissions, [])
        plan.save(self.path)

    def add_icon(self, profile, color):
        with io.BytesIO() as raw:
            Image.new("RGB", (20, 20), color).save(raw, "PNG")
            profile.page.icon = store_image(self.source.images, raw.getvalue())
        return profile.page.icon

    def test_select_leaves_unselected_profiles_out_of_staging(self):
        entries = {item.name: item for item in elgato_archive_profiles(self.path)}
        self.assertEqual(entries["Mix"].model, "Stream Deck +")
        self.assertEqual(entries["Travel"].model, "Stream Deck Mini")
        profiles, contents, notes = prepare_elgato_import(
            self.path, self.staging, Workspace(), self.plugins, selected_roots=[entries["Mix"].manifest],
        )
        self.assertEqual([profile.name for profile in profiles], ["Mix"])
        self.assertEqual(contents, ["Mix · 1 page · Stream Deck +"])
        self.assertTrue(any("Choose an available destination profile" in note for note in notes))
        switch = profiles[0].pinned.keys["0,0"]
        self.assertEqual(switch.value, "")
        self.assertTrue(switch.settings["ProfileUUID"])
        self.assertEqual({asset.name for asset in self.staging.images.iterdir()}, {self.primary})

    def test_select_can_follow_links_from_pins_and_sequences_and_handle_a_cycle(self):
        entries = {item.name: item for item in elgato_archive_profiles(self.path)}
        profiles, _, notes = prepare_elgato_import(
            self.path, self.staging, Workspace(), self.plugins, selected_roots=[entries["Mix"].manifest],
            include_linked=True,
        )
        self.assertEqual([profile.name for profile in profiles], ["Mix", "Stage", "Recording"])
        mix, stage, recording = profiles
        self.assertEqual(mix.pinned.keys["0,0"].value, stage.id)
        self.assertEqual(stage.page.keys["0,0"].steps[0].value, recording.id)
        self.assertEqual(recording.page.keys["0,0"].value, mix.id)
        self.assertEqual(notes, [])
        self.assertEqual({asset.name for asset in self.staging.images.iterdir()}, {self.primary, self.linked_icon})

    def test_unselected_actions_are_skipped_and_stale_selection_is_rejected(self):
        entries = {item.name: item for item in elgato_archive_profiles(self.path)}
        corrupt = self.root / "Backup with an invalid unselected page.streamDeckProfilesBackup"
        excluded_root = entries["Travel"].manifest.parent
        with ZipFile(self.path) as source, ZipFile(corrupt, "w") as target:
            for name in source.namelist():
                member = PurePosixPath(name)
                data = (b"not a manifest" if member.name == "manifest.json"
                        and member.parent.parent == excluded_root / "Profiles" else source.read(name))
                target.writestr(name, data)
        restored, = read_profiles(corrupt, selected_roots=[entries["Mix"].manifest])
        self.assertEqual(restored.name, "Mix")
        with self.assertRaises(json.JSONDecodeError):
            read_profiles(corrupt)
        with self.assertRaisesRegex(ValueError, "current archive"):
            read_profiles(self.path, selected_roots=[PurePosixPath("Profiles/Other.sdProfile/manifest.json")])


class ElgatoProfileManifestTests(unittest.TestCase):
    root = "Profiles/Example.sdProfile"

    def profile(self, page, *, page_order=None):
        work = Path(self.enterContext(TemporaryDirectory()))
        path = work / "Example.streamDeckProfile"
        with ZipFile(path, "w") as archive:
            archive.writestr(f"{self.root}/manifest.json", json.dumps({
                "Name": "Example", "Pages": {"Pages": ["HOME"] if page_order is None else page_order,
                                             "Default": "PINNED"},
            }))
            archive.writestr(f"{self.root}/Profiles/HOME/manifest.json", json.dumps(page))
            archive.writestr(f"{self.root}/Profiles/PINNED/manifest.json", json.dumps({"Actions": {
                "0,0": {"UUID": "com.elgato.streamdeck.system.text", "Settings": {"text": "Pinned"}},
            }}))
        return path

    def test_blank_key_entries_allow_pins_and_preserve_neighboring_actions(self):
        for controller_field in ("Controllers", "Actions"):
            with self.subTest(controller_field=controller_field):
                actions = {"0,0": None, "1,0": {"UUID": "com.elgato.streamdeck.system.text",
                                                "Settings": {"text": "Local"}}}
                if controller_field == "Controllers":
                    page = {"Controllers": [None, {"Type": "Keypad", "Actions": actions}]}
                else:
                    page = {"Actions": actions}
                profile, = read_profiles(self.profile(page))
                self.assertNotIn("0,0", profile.page.keys)
                self.assertEqual(profile.key_binding(profile.page, "0,0").value, "Pinned")
                self.assertEqual(profile.page.keys["1,0"].value, "Local")

    def test_invalid_collections_identify_the_manifest(self):
        for page, field in (
            ({"Controllers": {"Type": "Keypad"}}, "Controllers must be a list"),
            ({"Controllers": ["Keypad"]}, "Expected a controller object"),
            ({"Actions": [{"UUID": "com.elgato.streamdeck.system.text"}]}, "Keypad actions must be an object"),
            ({"Actions": {"0,0": "unassigned"}}, "Keypad action 0,0 must be an object"),
            ({"Controllers": [{"Type": "Encoder", "Routers": [1]}]}, "Encoder routes must be an object"),
            ({"Actions": {"0,0": {"UUID": "com.elgato.streamdeck.system.text", "Settings": ["Label"]}}},
             "Settings for com.elgato.streamdeck.system.text must be an object"),
        ):
            with self.subTest(field=field):
                with self.assertRaises(TypeError) as error:
                    read_profiles(self.profile(page))
                self.assertIn(field, str(error.exception))
                self.assertIn("Profiles/HOME", str(error.exception))

        with self.assertRaisesRegex(TypeError, "Page order must be a list.*Example.sdProfile/manifest.json"):
            read_profiles(self.profile({}, page_order=[None]))
