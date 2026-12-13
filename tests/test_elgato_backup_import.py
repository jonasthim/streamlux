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
