import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from streamlux.importer import profile_folder, read_profiles
from streamlux.model import PINNED_PARENT, Binding, Page, Profile, Workspace


class PinnedControlsTest(unittest.TestCase):
    def test_import_default_layer_with_key_dial_infobar_and_folder(self):
        default = "b940ef5d-de78-4309-93d9-a0b2376ce969"
        root = "example.sdProfile"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pins.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(root + "/manifest.json", json.dumps({
                    "Name": "Pinned controls", "Pages": {"Pages": ["HOME", "STAGE"], "Default": default},
                }))
                manifests = {
                    "HOME": {},
                    "STAGE": {"Actions": {"1,0": {"UUID": "fixture.local.key"}}},
                    "TOOLS": {"Actions": {"0,0": {"UUID": "com.elgato.streamdeck.profile.backtoparent"}}},
                    profile_folder(default): {"Controllers": [
                        {"Type": "Keypad", "Actions": {
                            "0,0": {"UUID": "com.elgato.streamdeck.profile.openchild",
                                    "Settings": {"ProfileUUID": "TOOLS"}},
                            "1,0": {"UUID": "fixture.pinned.key"},
                        }},
                        {"Type": "Encoder", "Actions": {"3,0": {"UUID": "fixture.pinned.dial"}}},
                        {"Type": "Neo", "Actions": {
                            "1,0": {"UUID": "com.elgato.streamdeck.system.digitaltime"},
                        }},
                    ]},
                }
                for identity, data in manifests.items():
                    archive.writestr(f"{root}/Profiles/{identity}/manifest.json", json.dumps(data))
            imported = read_profiles(path)

        profile = Workspace.from_data(Workspace(profiles=imported).to_data()).profile
        home, stage, tools = profile.pages
        self.assertEqual([page.id for page in profile.pages], ["HOME", "STAGE", "TOOLS"])
        self.assertEqual(tools.parent, PINNED_PARENT)
        self.assertEqual(profile.key_binding(home, "0,0").value, tools.id)
        self.assertEqual(profile.key_binding(home, "1,0").value, "fixture.pinned.key")
        self.assertEqual(profile.key_binding(stage, "1,0").value, "fixture.local.key")
        self.assertEqual(profile.key_binding(tools, "1,0").value, "fixture.pinned.key")
        self.assertEqual(profile.key_binding(tools, "0,0").kind, "back")
        self.assertEqual(profile.visible_page(tools).dial_binding(3, "press").value, "fixture.pinned.dial")
        self.assertEqual(profile.visible_page(tools).infobar.kind, "clock")
        stage.dials["3:cw"] = Binding("brightness", value="5")
        self.assertIsNone(profile.visible_page(stage).dial_binding(3, "press"))

    def test_pin_moves_folder_ownership_and_history_restores_it(self):
        home, stage = Page("Home"), Page("Stage")
        tools = Page("Tools", parent=home.id)
        home.keys["1,0"] = link = Binding("page", value=tools.id)
        profile = Profile("Test", pages=[home, stage, tools])
        workspace = Workspace(profiles=[profile])
        before = workspace.snapshot()
        legacy = workspace.to_data()
        del legacy["profiles"][0]["pinned"]
        self.assertFalse(Workspace.from_data(legacy).profile.pinned_keys)

        self.assertTrue(profile.set_key_pinned(home, "1,0", True))
        self.assertEqual(tools.parent, PINNED_PARENT)
        self.assertIs(profile.key_binding(stage, "1,0"), link)
        self.assertIsNone(profile.key_binding(tools, "1,0"))
        self.assertTrue(workspace.record("pin", before))
        workspace.move_history(revert=True)
        self.assertFalse(workspace.profile.pinned_keys)
        workspace.move_history(revert=False)
        profile = workspace.profile
        home, stage, tools = profile.pages
        self.assertTrue(profile.set_key_pinned(stage, "1,0", False))
        self.assertEqual(tools.parent, stage.id)
        self.assertEqual(profile.key_binding(stage, "1,0").value, tools.id)
        self.assertIsNone(profile.key_binding(home, "1,0"))
