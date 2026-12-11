import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from streamlux.importer import read_profiles
from streamlux.model import Binding, Store, Workspace


class ProfilesTest(unittest.TestCase):
    def test_import_retains_order_coordinates_and_folder_links(self):
        main = "fca9bcac-ff0f-4ccd-8811-9af6dc361030"
        second = "4a73fdce-5d0b-41c0-9af6-cd04c9d60295"
        folder = "35b12245-5525-4ecb-aedb-4f3c68cba3fd"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Sample.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                def put(name, data):
                    archive.writestr(f"sample.sdProfile/{name}/manifest.json"
                                     if name else "sample.sdProfile/manifest.json", json.dumps(data))
                put("", {"Name": "Sample", "Pages": {"Pages": [main, second], "Current": main}})
                put("Profiles/WIKRPB7W1T6CR20HJBRDODGG60Z", {"Controllers": [
                    {"Type": "{Invalid}"},
                    {"Type": "Keypad", "Actions": {"2,1": {
                        "Name": "Create Folder", "UUID": "com.elgato.streamdeck.profile.openchild",
                        "Settings": {"ProfileUUID": folder}, "States": [{"Title": "Links"}]}}},
                    {"Type": "Encoder", "Actions": {"3,0": {
                        "UUID": "local.signal.dial", "Settings": {"value": 2}}}}]})
                put(f"Profiles/{second.upper()}", {"Name": "Second"})
                put("Profiles/6MOI4HAL4L7CNBMR9SV6HIT3WKZ", {"Controllers": [{
                    "Type": "Keypad", "Actions": {"0,0": {"UUID":
                        "com.elgato.streamdeck.profile.backtoparent"}}}]})
            profile, = read_profiles(path)
        first, next_page, child = profile.pages
        self.assertIs(profile.page, first)
        self.assertEqual(next_page.name, "Second")
        self.assertEqual(child.name, "Links")
        self.assertEqual(child.parent, first.id)
        self.assertEqual(child.keys["0,0"].kind, "back")
        self.assertEqual(first.keys["2,1"].value, child.id)
        self.assertEqual(first.dials["3:press"].settings, {"value": 2})

    def test_imported_program_requires_linux_binding(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Sample.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Actions": {"0,0": {"UUID": "com.elgato.streamdeck.system.open",
                                         "Settings": {"path": "winver.exe"}}}}))
            profile, = read_profiles(path)
        binding = profile.page.keys["0,0"]
        self.assertEqual(binding.kind, "unavailable")
        self.assertEqual(binding.settings["path"], "winver.exe")

    def test_store_preserves_action_settings_and_navigation(self):
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / "workspace.json")
            workspace = Workspace(43)
            workspace.profile_id = workspace.profile.id
            workspace.profile.page_id = workspace.profile.page.id
            workspace.profile.page.keys["0,0"] = Binding("plugin", "Signal", "test.signal",
                                                           settings={"state": 1})
            store.save(workspace)
            self.assertEqual(store.load(), workspace)
