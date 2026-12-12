import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from streamlux.importer import read_profiles
from streamlux.model import Binding, Workspace


class FolderExitImportTest(unittest.TestCase):
    def test_imports_folder_defaults_and_action_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "folders.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                root = "example.sdProfile"
                archive.writestr(root + "/manifest.json", json.dumps({
                    "Name": "Action folders", "Pages": {"Pages": ["HOME"]},
                }))
                archive.writestr(root + "/Profiles/HOME/manifest.json", json.dumps({
                    "Actions": {"0,0": {"UUID": "com.elgato.streamdeck.profile.openchild",
                                        "Settings": {"ProfileUUID": "TOOLS"}}},
                }))
                archive.writestr(root + "/Profiles/TOOLS/manifest.json", json.dumps({
                    "Actions": {
                        "0,0": {"UUID": "com.elgato.streamdeck.profile.backtoparent",
                                "AutoExit": {"Delay": 10, "Enabled": True}},
                        "1,0": {"UUID": "com.example.action",
                                "AutoExit": {"Delay": 0, "Enabled": True}},
                        "2,0": {"UUID": "com.example.action",
                                "AutoExit": {"Delay": 15, "Enabled": False}},
                        "3,0": {"UUID": "com.example.action"},
                    },
                }))
            imported = read_profiles(path)
        workspace = Workspace.from_data(Workspace(profiles=imported).to_data())
        home, folder = workspace.profile.pages
        self.assertEqual(folder.parent, home.id)
        self.assertEqual(folder.folder_exit_ms, 10_000)
        self.assertIsNone(folder.keys["0,0"].folder_exit_ms)
        self.assertEqual(folder.keys["1,0"].folder_exit_ms, 0)
        self.assertEqual(folder.keys["2,0"].folder_exit_ms, -1)
        self.assertIsNone(folder.keys["3,0"].folder_exit_ms)
        self.assertEqual(folder.keys["1,0"].settings, {})
        self.assertIsNone(home.folder_exit_ms)

    def test_validates_native_folder_and_binding_settings(self):
        for invalid in (False, 60_001, -2, "10"):
            with self.subTest(binding=invalid), self.assertRaises(ValueError):
                Binding.from_data({"kind": "mute", "folder_exit_ms": invalid})
        data = Workspace().to_data()
        data["profiles"][0]["pages"][0]["folder_exit_ms"] = -1
        with self.assertRaisesRegex(ValueError, "folder exit delay"):
            Workspace.from_data(data)
