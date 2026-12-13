import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from uuid import uuid4

from streamlux.importer import read_profiles
from streamlux.model import Binding, Workspace
from streamlux.profile_switch import (
    ELGATO_SWITCH_PROFILE,
    switch_deck_id,
    switch_page_id,
    switch_profile_target,
)


class ProfileSwitchImportTest(unittest.TestCase):
    def test_imports_nested_action_and_matches_profile_and_root_page(self):
        source_id, target_id = (str(uuid4()) for _ in range(2))
        target_device = str(uuid4())
        settings = {"ProfileUUID": target_id.upper(), "DeviceUUID": target_device, "PageIndex": 2}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "switch.streamDeckProfilesBackup"
            with zipfile.ZipFile(path, "w") as archive:
                root = f"{source_id}.sdProfile"
                archive.writestr(root + "/manifest.json", json.dumps({
                    "Name": "Source", "Actions": {"0,0": {
                        "UUID": "com.elgato.streamdeck.multiactions.routine",
                        "Actions": [{"Actions": [{"UUID": ELGATO_SWITCH_PROFILE, "Settings": settings}]}],
                    }},
                }))
                root = f"{target_id}.sdProfile"
                archive.writestr(root + "/manifest.json", json.dumps({
                    "Name": "Destination", "Pages": {"Pages": ["PAGE-B", "PAGE-A"]},
                }))
                for page_id in ("PAGE-A", "PAGE-B"):
                    archive.writestr(f"{root}/Profiles/{page_id}/manifest.json", json.dumps({"Name": page_id}))
            imported = read_profiles(path)
        workspace = Workspace.from_data(Workspace(profiles=imported).to_data())
        source = next(profile for profile in workspace.profiles if profile.source_uuid == source_id)
        target = next(profile for profile in workspace.profiles if profile.source_uuid == target_id)
        step = source.page.keys["0,0"].steps[0]
        self.assertEqual(step.kind, "switch_profile")
        self.assertEqual(step.settings, settings)
        self.assertEqual(step.value, target.id)
        self.assertIs(switch_profile_target(step, workspace.profiles), target)
        self.assertEqual(switch_page_id(step, target), "PAGE-A")
        self.assertIsNone(switch_deck_id(step.settings))
        step.settings["target_deck"] = ""
        step.settings["target_page"] = "PAGE-B"
        self.assertEqual(switch_deck_id(step.settings), "")
        self.assertEqual(switch_page_id(step, target), "PAGE-B")
        step.settings["target_page"] = "DELETED"
        self.assertIsNone(switch_page_id(step, target))

    def test_upgrades_an_earlier_import_and_leaves_ambiguous_destinations_unresolved(self):
        identity = str(uuid4())
        step = Binding.from_data({"kind": "plugin", "value": ELGATO_SWITCH_PROFILE,
                                  "settings": {"ProfileUUID": identity, "PageIndex": 0}})
        self.assertEqual(step.kind, "switch_profile")
        workspace = Workspace()
        workspace.profile.source_uuid = identity
        self.assertIs(switch_profile_target(step, workspace.profiles), workspace.profile)
        self.assertEqual(switch_page_id(step, workspace.profile), "")
        other = Workspace().profile
        other.source_uuid = identity
        self.assertIsNone(switch_profile_target(step, [workspace.profile, other]))

    def test_import_maps_an_explicit_source_deck_and_keeps_other_decks_for_setup(self):
        source_id, target_id, device_uuid, other_device = (str(uuid4()) for _ in range(4))
        for source_device, action_device in ((device_uuid.upper(), device_uuid), ("@(0)[]", "@(0)[]")):
            with self.subTest(source_device=source_device), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "switch.streamDeckProfilesBackup"
                with zipfile.ZipFile(path, "w") as archive:
                    root = f"Profiles/{source_id}.sdProfile"
                    archive.writestr(root + "/manifest.json", json.dumps({
                        "Name": "Source", "Device": {"UUID": source_device}, "Actions": {
                            f"{index},0": {"UUID": ELGATO_SWITCH_PROFILE, "Settings": {
                                "ProfileUUID": target_id, "DeviceUUID": device,
                            }}
                            for index, device in enumerate((action_device, other_device, ""))
                        },
                    }))
                    root = f"Profiles/{target_id}.sdProfile"
                    archive.writestr(root + "/manifest.json", json.dumps({"Name": "Destination", "Actions": {}}))
                profiles = read_profiles(path)
            source = next(profile for profile in profiles if profile.source_uuid == source_id)
            target = next(profile for profile in profiles if profile.source_uuid == target_id)
            bindings = [source.page.keys[f"{index},0"] for index in range(3)]
            self.assertEqual([switch_deck_id(step.settings) for step in bindings], ["", None, ""])
            self.assertEqual(bindings[0].settings["DeviceUUID"], action_device)
            self.assertTrue(all(switch_profile_target(step, profiles) is target for step in bindings))
