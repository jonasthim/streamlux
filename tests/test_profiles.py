import io
import json
import tempfile
import unittest
import wave
import zipfile
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from streamlux.actions import (
    ELGATO_BRIGHTNESS,
    ELGATO_CLOSE,
    ELGATO_OPEN,
    ELGATO_TEXT,
    command,
    switch_next,
)
from streamlux.backup import export_backup, read_backup, restore_backup
from streamlux.clocks import ELGATO_CLOCK, ELGATO_WORLD_CLOCK, clock_reading
from streamlux.countdowns import ELGATO_TIMER
from streamlux.elgato_export import prepare_elgato_profile
from streamlux.hardware import paint_key
from streamlux.importer import (
    ACTION_WHEEL,
    ADAPTOR,
    DIAL_STACK,
    KEY_LOGIC,
    MULTI,
    MULTI_RANDOM,
    MULTI_SWITCH,
    PAGE,
    SYSTEM,
    read_profiles,
)
from streamlux.infobar import NEO_CLOCK, NEO_PAGINATION
from streamlux.layouts import PREVIEWS, fit_profile, profile_preview
from streamlux.model import Binding, DialStack, Page, Profile, Store, Workspace, uid
from streamlux.profile_import import elgato_pack_entries, prepare_elgato_import
from streamlux.profile_switch import ELGATO_SWITCH_PROFILE, switch_profile_target
from streamlux.scroll import ELGATO_WHEEL
from streamlux.shortcuts import ELGATO_HOTKEY_SWITCH
from streamlux.sleep_target import ALL_DECKS, ELGATO_SLEEP, sleep_target


class ProfilesTest(unittest.TestCase):
    def test_import_reads_selected_profiles_in_a_zip_and_resolves_links_between_them(self):
        source_id, target_id = uid(), uid()

        def pack(identity, manifest):
            output = io.BytesIO()
            with zipfile.ZipFile(output, "w") as archive:
                archive.writestr(f"Profiles/{identity}.sdProfile/manifest.json", json.dumps(manifest))
            return output.getvalue()

        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            path = root / "Variants.ZIP"
            source = pack(source_id, {"Actions": {"0,0": {
                "UUID": ELGATO_SWITCH_PROFILE, "Settings": {"ProfileUUID": target_id},
            }}})
            target = pack(target_id, {"Name": "Destination", "Actions": {}})
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("Windows/Source.STREAMDECKPROFILE", source)
                archive.writestr("Windows/Destination.streamDeckProfile", target)
                archive.writestr("Mac/Bad.streamDeckProfile", "broken profile")
                archive.writestr("__MACOSX/Windows/._Source.STREAMDECKPROFILE", "metadata")
                archive.writestr("../Outside.streamDeckProfile", target)
                archive.writestr("Installer.exe", "ancillary data")
            entries = elgato_pack_entries(path)
            self.assertEqual([entry.filename for entry in entries],
                             ["Mac/Bad.streamDeckProfile", "Windows/Destination.streamDeckProfile",
                              "Windows/Source.STREAMDECKPROFILE"])
            workspace = Workspace(profiles=[Profile("Destination", source_uuid=target_id)])
            staging = Store(root / "staging" / "workspace.json")
            profiles, _, notes = prepare_elgato_import(path, staging, workspace, object(), entries=entries[1:])
            imported_target, imported_source = profiles
            self.assertEqual([profile.name for profile in profiles], ["Destination (2)", "Source"])
            self.assertEqual(len(workspace.profiles), 1)
            self.assertEqual(notes, [])
            self.assertIs(switch_profile_target(imported_source.page.keys["0,0"], [*profiles, *workspace.profiles]),
                          imported_target)
            with self.assertRaisesRegex(ValueError, "Mac/Bad.streamDeckProfile"):
                prepare_elgato_import(path, staging, workspace, object(), entries=entries[:1])

    def test_zip_with_native_profile_manifests_uses_the_flat_archive_layout(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            path = root / "Native.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("Profiles/flat.sdProfile/manifest.json", json.dumps({"Name": "Native profile"}))
                archive.writestr("Documentation/sample.streamDeckProfile", b"unrelated data")
            self.assertEqual(elgato_pack_entries(path), ())
            profiles, _, _ = prepare_elgato_import(path, Store(root / "workspace.json"), Workspace(), object())
            self.assertEqual([profile.name for profile in profiles], ["Native profile"])

    def test_selected_profile_zip_cannot_exceed_the_uncompressed_import_budget(self):
        compressed = io.BytesIO()
        with zipfile.ZipFile(compressed, "w", zipfile.ZIP_DEFLATED) as inner:
            inner.writestr("Profiles/x.sdProfile/manifest.json", json.dumps({"Name": "Too large"}))
            inner.writestr("Profiles/x.sdProfile/Oversized.bin", b"0" * 4096)
        self.assertLess(len(compressed.getvalue()), 1024)
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            path = root / "Packed.zip"
            with zipfile.ZipFile(path, "w") as outer:
                outer.writestr("Selected.streamDeckProfile", compressed.getvalue())
            with (patch("streamlux.profile_import.MAX_ARCHIVE_BYTES", 1024),
                  self.assertRaisesRegex(ValueError, "Selected.streamDeckProfile.*uncompressed")):
                prepare_elgato_import(path, Store(root / "workspace.json"), Workspace(), object())

    def test_import_keeps_the_foreground_application_name_for_local_setup(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Linked.streamDeckProfilesBackup"
            original = r"C:\Users\OtherUser\Private\notepad.exe"
            records = [
                (original, "notepad.exe", original),
                ("/Applications/OBS.app/Contents/MacOS/OBS", "OBS.app", ""),
                (r"\\server\share\tool.exe", "tool.exe", ""),
                ("portable.exe", "portable.exe", ""),
                ("*", "", ""),
                ({"unexpected": "test.exe"}, "", ""),
            ]
            with zipfile.ZipFile(path, "w") as archive:
                for index, (application, _, _) in enumerate(records):
                    archive.writestr(f"Profiles/{index}.sdProfile/manifest.json", json.dumps({
                        "Name": f"Profile {index}", "AppIdentifier": application, "Actions": {},
                    }))
            imported = read_profiles(path)
        workspace = Workspace.from_data(Workspace(profiles=imported).to_data())
        self.assertEqual([profile.source_application for profile in workspace.profiles],
                         [name for _, name, _ in records])
        self.assertEqual([profile.windows_application for profile in workspace.profiles],
                         [windows_path for _, _, windows_path in records])
        self.assertTrue(all(not profile.application_id for profile in workspace.profiles))

    def test_source_device_model_uses_root_then_single_archive_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Layouts.streamDeckProfile"
            for other_profile in (False, True):
                with zipfile.ZipFile(path, "w") as archive:
                    archive.writestr("package.json", json.dumps({"DeviceModel": "20GBJ9901"}))
                    archive.writestr("A.sdProfile/manifest.json", json.dumps({
                        "Name": "Neo", "Controllers": [
                            {"Type": "{Invalid}", "Actions": {"1,0": {"UUID": NEO_CLOCK}}},
                        ],
                    }))
                    if other_profile:
                        archive.writestr("B.sdProfile/manifest.json", json.dumps({
                            "Name": "Mini", "Device": {"Model": "20GAI9901", "UUID": "private-device"},
                            "Actions": {},
                        }))
                profiles = read_profiles(path)
                expected_model = "" if other_profile else "20GBJ9901"
                self.assertEqual(profiles[0].source_model, expected_model)
                self.assertEqual(profiles[0].page.infobar is not None, not other_profile)
                if other_profile:
                    self.assertEqual(profiles[1].source_model, "20GAI9901")
                    self.assertNotIn("private-device", json.dumps(asdict(profiles[1])))

    def test_profile_layout_inference_uses_pins_and_preserves_legacy_infobars(self):
        workspace = Workspace()
        profile = workspace.profile
        profile.source_model = "Peripheral fixture"
        profile.page.keys["3,2"] = Binding("mute")
        profile.pinned.keys["7,0"] = Binding("mute")
        fitted = profile_preview(profile, PREVIEWS[0])
        self.assertEqual((fitted.rows, fitted.columns, fitted.dials), (3, 8, 0))
        profile.source_model = ""
        profile.page.infobar = Binding("page_indicator")
        automatic = profile_preview(profile, PREVIEWS[0])
        self.assertEqual(automatic.name, "Stream Deck Neo")
        self.assertTrue(fit_profile(PREVIEWS[0], profile).infobar)

    def test_imports_and_restores_plugin_files_and_the_neo_page_indicator(self):
        plugin = {"UUID": "fixture.plugin.assets", "Settings": {"mode": "fixture"},
                  "Resources": {"icon.primary": "asset", "escape": "escape", "foreign": "foreign"}}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "Resources.streamDeckProfile"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("source.sdProfile/manifest.json", json.dumps({
                    "Name": "Resource fixture", "Device": {"Model": "20GBJ9901"}, "Controllers": [
                        {"Type": "Keypad", "Actions": {"0,0": plugin}},
                        {"Type": "Encoder", "Actions": {"0,0": plugin}},
                        {"Type": "Neo", "Actions": {"1,0": plugin}},
                    ],
                }))
                archive.writestr("Resources/manifest.json", json.dumps({"resources": {
                    "asset": {"file": "asset\\sample image.json"},
                    "escape": {"file": "../escape.json"},
                    "foreign": {"file": "C:\\foreign.json"},
                }}))
                archive.writestr("Resources/asset/sample image.json", b'{"ok":true}')
                archive.writestr("escape.json", "{}")
            store = Store(root / "before" / "workspace.json")
            profile, = read_profiles(source, resource_dir=store.resources)
            references = [profile.page.keys["0,0"].resources, profile.page.dials["0:press"].resources,
                          profile.page.infobar.resources]
            reference = references[0]["icon.primary"]
            self.assertTrue(reference.endswith("/sample image.json"))
            self.assertEqual(references, [{"icon.primary": reference}] * 3)
            self.assertEqual((store.resources / reference).read_bytes(), b'{"ok":true}')
            profile.pages.append(Page("Page number", infobar=Binding("page_indicator")))
            backup = root / "export.streamlux"
            export_backup(backup, Workspace(profiles=[profile]), store.images)
            damaged = root / "damaged.streamlux"
            with zipfile.ZipFile(backup) as archive:
                member = f"plugin-resources/{reference}"
                self.assertEqual(set(archive.namelist()), {"workspace.json", member})
                with zipfile.ZipFile(damaged, "w") as modified:
                    modified.writestr("workspace.json", archive.read("workspace.json"))
                    modified.writestr(member, b'{"ok":false}')
            with self.assertRaisesRegex(ValueError, "Plugin file is oversized or damaged"):
                read_backup(damaged)
            destination = Store(root / "restored" / "workspace.json")
            restored, _ = restore_backup(backup, destination, Workspace())
            self.assertEqual(restored.profile.pages[1].infobar.kind, "page_indicator")
            self.assertEqual(restored.profile.page.infobar.resources["icon.primary"], reference)
            self.assertEqual((destination.resources / reference).read_bytes(), b'{"ok":true}')

    def test_imports_and_persists_neo_infobar_actions(self):
        plugin = "fixture.neo.status"
        fixtures = (
            ("Neo", NEO_CLOCK, {"24HourFormat": False}, Binding(
                "clock", value="Local", settings={"24HourFormat": False, "clock_format": "12h"})),
            ("{Invalid}", NEO_CLOCK, {"standardTime": False}, Binding(
                "clock", value="Local", settings={"standardTime": False, "clock_format": "24h"})),
            ("Neo", NEO_PAGINATION, {"layout": "example", "theme": "light"},
             Binding("page_indicator", settings={"layout": "example", "theme": "light"})),
            ("Neo", plugin, {"test": 8}, Binding("plugin", "Sample", plugin, settings={"test": 8})),
            ("{Invalid}", plugin, {"test": 8}, None),
        )
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Neo.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                for index, (controller, action, settings, _) in enumerate(fixtures):
                    archive.writestr(f"{index}.sdProfile/manifest.json", json.dumps({
                        "Name": str(index), "Device": {"Model": "20GBJ9901"}, "Controllers": [
                            {"Type": controller, "Actions": {"1,0": {
                                "UUID": action, "Name": "Sample", "Settings": settings}}},
                            {"Type": "Keypad", "Actions": {"0,0": {"UUID": PAGE + "next"}}}],
                    }))
            profiles = read_profiles(path)
            for profile, (_, _, _, expected) in zip(profiles, fixtures, strict=True):
                self.assertEqual(list(profile.page.keys), ["0,0"])
                self.assertEqual(profile.page.infobar, expected)
            store = Store(Path(temp) / "workspace.json")
            store.save(Workspace(profiles=profiles))
            self.assertEqual([p.page.infobar for p in store.load().profiles], [p.page.infobar for p in profiles])
            legacy = Workspace().to_data()
            del legacy["profiles"][0]["pages"][0]["infobar"]
            self.assertIsNone(Workspace.from_data(legacy).profile.page.infobar)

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
                                         "Settings": {"path": "winver.exe"}},
                                "1,0": {"UUID": "com.elgato.streamdeck.system.openapp",
                                         "Settings": {"app_name": "Recorder", "exec": "record.exe"}}}}))
            profile, = read_profiles(path)
        binding = profile.page.keys["0,0"]
        self.assertEqual((binding.kind, binding.value), ("app", ""))
        self.assertEqual(binding.settings["path"], "winver.exe")
        self.assertEqual(binding.settings["app_name"], "winver")
        app = profile.page.keys["1,0"]
        self.assertEqual((app.kind, app.title, app.value), ("app", "Recorder", ""))
        self.assertEqual(app.settings["exec"], "record.exe")

    def test_imports_and_upgrades_open_targets_without_assigning_foreign_paths(self):
        windows = r'"C:\Program Files\Mozilla Firefox\firefox.exe" --private-window'
        mac = '"/Applications/Google Chrome.app"'
        folder = r'"C:\Users"'
        document = '"/Users/jen/Notes for meeting.txt"'
        inputs = (windows, mac, folder, document, "notepad", "")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Open targets.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Actions": {f"{index},0": {"UUID": ELGATO_OPEN, "Settings": {"path": target}}
                                for index, target in enumerate(inputs)},
                }))
            profile, = read_profiles(path)
        bindings = list(profile.page.keys.values())
        self.assertEqual([binding.kind for binding in bindings], ["app", "app", "file", "file", "app", "unavailable"])
        self.assertTrue(all(not binding.value for binding in bindings[:-1]))
        self.assertEqual([binding.settings["path"] for binding in bindings], list(inputs))
        self.assertEqual([bindings[i].settings["app_name"] for i in (0, 1, 4)], ["Firefox", "Google Chrome", "Text Editor"])
        migrated = Binding.from_data(asdict(Binding("unavailable", "My documents", ELGATO_OPEN,
                                                  settings={"path": folder})))
        self.assertEqual((migrated.kind, migrated.title, migrated.value), ("file", "My documents", ""))
        self.assertEqual(migrated.settings["path"], folder)

    def test_close_actions_keep_windows_settings_and_require_a_local_target(self):
        settings = {"path": "C:/Tools/notepad.exe", "forceQuit": True}
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "Close.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Actions": {"0,0": {"UUID": ELGATO_CLOSE, "Settings": settings},
                                "1,0": {"UUID": ELGATO_CLOSE, "Settings": {"path": ""}}},
                }))
            profile, = read_profiles(path)
        current = profile.page.keys["0,0"]
        self.assertEqual((current.kind, current.value), ("close_app", ""))
        self.assertEqual(current.settings, {**settings, "elgato_close": True, "app_name": "Text Editor"})
        self.assertEqual(profile.page.keys["1,0"].kind, "unavailable")
        saved = Binding.from_data({"kind": "unavailable", "value": ELGATO_CLOSE, "settings": settings})
        self.assertEqual(saved, current)

    def test_imports_sleep_defaults_and_migrates_existing_device_targets(self):
        windows_deck = "4fe65fab-395a-4c79-8a33-7333a024cee6"
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "Sleep.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Actions": {f"{index},0": {"UUID": ELGATO_SLEEP, "Settings": settings}
                                for index, settings in enumerate(({}, {"DeviceUUID": ""}, {"DeviceUUID": windows_deck}))},
                }))
            profile, = read_profiles(path)
        bindings = list(profile.page.keys.values())
        self.assertTrue(all(binding.kind == "sleep_deck" for binding in bindings))
        self.assertEqual([sleep_target(binding.settings) for binding in bindings], [ALL_DECKS, ALL_DECKS, None])
        self.assertEqual([binding.settings["DeviceUUID"] for binding in bindings], ["", "", windows_deck])
        migrated = Binding.from_data({"kind": "unavailable", "value": ELGATO_SLEEP,
                                      "settings": {"DeviceUUID": windows_deck}})
        self.assertEqual(migrated, bindings[-1])
        self.assertEqual(sleep_target(Binding.from_data({"kind": "sleep_deck"}).settings), "")

    def test_imports_brightness_keys_and_dials_with_their_windows_steps(self):
        def brightness(index):
            return {"UUID": ELGATO_BRIGHTNESS, "Settings": {"actionIdx": index}}

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Brightness.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Controllers": [
                        {"Type": "Keypad", "Actions": {
                            **{f"{index},0": brightness(operation)
                               for index, operation in enumerate((2, 3, 4, 5, 6, 8, "4", True, None, 0, 1))},
                            "11,0": {"UUID": ELGATO_BRIGHTNESS},
                        }},
                        {"Type": "Encoder", "Actions": {
                            "0,0": brightness(4),
                            "1,0": {"UUID": ADAPTOR, "Actions": [brightness(5), {}, brightness(2)]},
                            "2,0": {"UUID": ELGATO_BRIGHTNESS},
                            "3,0": {"UUID": ADAPTOR, "Actions": [{"UUID": ELGATO_BRIGHTNESS}, {}, brightness(1)]},
                        }},
                    ],
                }))
            profile, = read_profiles(path)
        keys = profile.page.keys
        self.assertEqual([(keys[f"{index},0"].kind, keys[f"{index},0"].value) for index in range(5)],
                         [("set_brightness", value) for value in ("100", "75", "50", "25", "0")])
        for index, operation in enumerate((8, "4", True, None), 5):
            binding = keys[f"{index},0"]
            self.assertEqual((binding.kind, binding.value), ("unavailable", ELGATO_BRIGHTNESS))
            self.assertEqual(binding.settings, {"actionIdx": operation})
        self.assertEqual([(keys[f"{index},0"].kind, keys[f"{index},0"].value) for index in range(9, 12)],
                         [("brightness", "10"), ("brightness", "-10"), ("brightness", "10")])
        dials = profile.page.dials
        self.assertEqual({slot: (binding.kind, binding.value) for slot, binding in dials.items()},
                         {"0:press": ("set_brightness", "50"),
                          "1:ccw": ("set_brightness", "25"),
                          "1:cw": ("set_brightness", "100"),
                          "2:cw": ("brightness", "5"), "2:ccw": ("brightness", "5"),
                          "3:cw": ("brightness", "-10"), "3:ccw": ("brightness", "-10")})
        self.assertIs(dials["2:cw"].settings.get("elgato_brightness_dial"), True)
        self.assertNotIn("elgato_brightness_dial", dials["3:ccw"].settings)

    def test_saved_elgato_brightness_controls_recover_in_gesture_and_turn_slots(self):
        legacy = Binding("unavailable", "Night", ELGATO_BRIGHTNESS, settings={"actionIdx": 6})
        increase = Binding("unavailable", "Brighter", ELGATO_BRIGHTNESS)
        unknown = Binding("unavailable", "Unknown", ELGATO_BRIGHTNESS, settings={"actionIdx": 999})
        loaded = Binding.from_data(asdict(Binding("key_gestures", steps=[legacy, unknown, increase])))
        self.assertEqual(loaded.steps[0], Binding("set_brightness", "Night", "0", settings={"actionIdx": 6}))
        self.assertEqual(loaded.steps[1], unknown)
        self.assertEqual(loaded.steps[2], Binding("brightness", "Brighter", "10"))
        profile = Profile("Brightness")
        profile.page.dials["0:ccw"] = increase
        profile.page.dials["0:cw"] = Binding("brightness", value="5", settings={"actionIdx": 0})
        profile.page.dial_stacks["1"] = DialStack([{"ccw": increase}])
        recovered = Workspace.from_data(Workspace(profiles=[profile]).to_data()).profile
        self.assertEqual(recovered.page.dials["0:ccw"].value, "-10")
        self.assertEqual(recovered.page.dials["0:cw"].value, "5")
        self.assertEqual(recovered.page.dial_stacks["1"].active["ccw"].value, "-10")

    def test_imports_routed_dial_stack_layers_and_recovers_them_from_workspace(self):
        lights = {"UUID": ELGATO_BRIGHTNESS, "Settings": {"actionIdx": 3}}
        player = {"UUID": SYSTEM + "multimedia", "Settings": {"actionIdx": 18}}
        encoder_plugin = {"UUID": "local.signal.dial", "Settings": {"output": "headphones"}}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Layered.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Controllers": [{"Type": "Encoder", "Routers": {"0,0": "0,1"}, "Actions": {
                        "0,0": player,
                        "0,1": {"UUID": DIAL_STACK,
                                "Settings": {"CurrentIdx": 1, "ShowStackIcon": False},
                                "Actions": [player, encoder_plugin, {"UUID": ADAPTOR,
                                                                      "Actions": [lights, {}, {}]}]},
                        "1,0": {"UUID": DIAL_STACK, "Settings": {"CurrentIdx": -1},
                                "Actions": [lights, {}]},
                    }}],
                }))
            profile, = read_profiles(path)
            store = Store(Path(temp) / "workspace.json")
            store.save(Workspace(profiles=[profile]))
            page = store.load().profile.page
        stack = page.dial_stacks["0"]
        self.assertEqual((stack.selected, stack.show_indicator), (1, False))
        self.assertEqual(set(stack.layers[0]), {"press", "cw", "ccw"})
        self.assertEqual(stack.layers[0]["press"].kind, "mute")
        self.assertEqual(stack.layers[1]["press"].settings, {"output": "headphones"})
        self.assertEqual(stack.layers[2]["ccw"].value, "75")
        self.assertIs(page.visible_dials()["0:press"], stack.layers[1]["press"])
        self.assertNotIn("0:cw", page.visible_dials())
        self.assertEqual(page.dial_stacks["1"].selected, 0)

    def test_imports_action_wheel_order_selection_and_rotation(self):
        lights = {"UUID": ELGATO_BRIGHTNESS, "Settings": {"actionIdx": 3}}
        plugin = {"UUID": "local.signal.key", "States": [{"Title": "Clock"}], "Settings": {"zone": "Europe/Stockholm"}}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Wheel.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Controllers": [{"Type": "Encoder", "Actions": {
                        "0,0": {"UUID": ACTION_WHEEL, "Settings": {"CurrentIdx": 1, "InvertRotation": True},
                                "Actions": [lights, plugin, {}]},
                    }}],
                }))
            profile, = read_profiles(path)
            store = Store(Path(temp) / "workspace.json")
            store.save(Workspace(profiles=[profile]))
            page = store.load().profile.page
        wheel = page.dial_stacks["0"]
        self.assertTrue(wheel.wheel and wheel.inverted)
        self.assertEqual(wheel.selected, 1)
        self.assertEqual(wheel.layers[0]["press"].value, "75")
        self.assertEqual(wheel.layers[2], {})
        self.assertEqual(page.visible_dials()["0:press"],
                         Binding("plugin", "Clock", "local.signal.key", settings={"zone": "Europe/Stockholm"}))

    def test_imports_standalone_and_wheel_clocks_as_native_actions(self):
        dial_clock = {"UUID": ELGATO_CLOCK, "Settings": {
            "locations": ["Europe/Berlin"], "clock_style": {"id": "firamono", "template": "clock_font"},
        }}
        key_clock = {"UUID": ELGATO_CLOCK, "Settings": {
            "locations": [], "clock_style": {"id": "clock", "template": "clock_flex"}, "time": {"hour12": True},
        }}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Clocks.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Controllers": [
                        {"Type": "Keypad", "Actions": {"0,0": key_clock}},
                        {"Type": "Encoder", "Actions": {"0,0": {"UUID": ACTION_WHEEL, "Actions": [dial_clock]}}},
                    ],
                }))
            profile, = read_profiles(path)
        digital = profile.page.dial_stacks["0"].active["press"]
        analog = profile.page.keys["0,0"]
        self.assertEqual((digital.kind, digital.value, digital.settings["clock_format"]),
                         ("clock", "Europe/Berlin", "24h"))
        self.assertEqual((analog.kind, analog.value, analog.settings["clock_format"]), ("clock", "Local", "analog"))

    def test_imports_world_clock_and_exports_its_selected_location(self):
        settings = {"locations": ["America/New_York", "Asia/Tokyo"], "$timezone": "Asia/Tokyo", "hour12": True,
                    "customNames": {"Asia/Tokyo": "Tokyo desk"}, "longDateAndTime": True, "mode": 0}
        action = {"UUID": ELGATO_WORLD_CLOCK, "Name": "World Clock ", "Settings": settings}
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            path = folder / "Clocks.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({"Actions": {"0,0": action}}))
            profile, = read_profiles(path)
            binding = profile.page.keys["0,0"]
            self.assertEqual((binding.kind, binding.value), ("clock", "America/New_York, Asia/Tokyo"))
            reading = clock_reading(binding)
            self.assertEqual((reading.caption, reading.mode), ("Tokyo desk", "12h"))

            store = Store(folder / "workspace.json")
            plan = prepare_elgato_profile(store, profile, "Stream Deck +")
            self.assertEqual(plan.omissions, [])
            output = folder / "World Clock.streamDeckProfile"
            plan.save(output)
            with zipfile.ZipFile(output) as archive:
                manifests = [json.loads(archive.read(name)) for name in archive.namelist() if name.endswith("/manifest.json")]
            record, = (action for manifest in manifests for controller in manifest.get("Controllers", [])
                       if controller["Type"] == "Keypad" for action in (controller["Actions"] or {}).values())
            self.assertEqual((record["UUID"], record["Plugin"]["UUID"], record["Settings"]),
                             (ELGATO_WORLD_CLOCK, "com.elgato.clocks", settings))
            restored, = read_profiles(output)
        again = restored.page.keys["0,0"]
        self.assertEqual((again.kind, again.title, again.value, again.settings),
                         (binding.kind, binding.title, binding.value, binding.settings))

    def test_imports_and_exports_both_elgato_text_modes(self):
        typing = {"text": "First line\nSecond line", "typing_mode": True, "send_enter": True}
        paste = {"pastedText": "Clipboard text", "isTypingMode": False, "isSendingEnter": True}
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            path = folder / "Text.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({"Actions": {
                    address: {"UUID": ELGATO_TEXT, "Settings": settings}
                    for address, settings in (("0,0", typing), ("1,0", paste))
                }}))
            profile, = read_profiles(path)
            output = folder / "Re-exported.streamDeckProfile"
            plan = prepare_elgato_profile(Store(folder / "workspace.json"), profile, "Stream Deck +")
            self.assertFalse(plan.omissions)
            plan.save(output)
            recovered, = read_profiles(output)
        for candidate in (profile, recovered):
            typed, pasted = (candidate.page.keys[address] for address in ("0,0", "1,0"))
            self.assertEqual((typed.kind, typed.value, typed.settings["send_enter"]), ("type_text", typing["text"], True))
            self.assertEqual((pasted.kind, pasted.value, pasted.settings["send_enter"]), ("paste_text", paste["pastedText"], True))
        saved = Binding("unavailable", ELGATO_TEXT, ELGATO_TEXT,
                        settings={"pastedText": "Older typing", "isTypingMode": True, "isSendingEnter": True})
        migrated = Binding.from_data(asdict(saved))
        self.assertEqual((migrated.kind, migrated.title, migrated.value, migrated.settings["send_enter"]),
                         ("type_text", "", "Older typing", True))

    def test_imports_silent_timer_and_retains_invalid_duration_for_reassignment(self):
        def timer(settings):
            return {"UUID": ELGATO_TIMER, "Settings": settings}

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Timers.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Actions": {"0,0": timer({"duration": 75, "sound": "none"}),
                                "1,0": timer({"duration": 30, "sound": "disconnect"}),
                                "2,0": timer({"duration": True})},
                }))
            profile, = read_profiles(path)
        first, second, invalid = profile.page.keys.values()
        self.assertEqual((first.kind, first.value, first.settings["timer_alarm"]), ("countdown", "75", "none"))
        self.assertEqual((second.kind, second.value, second.settings["timer_alarm"]), ("countdown", "30", "chime"))
        self.assertEqual((invalid.kind, invalid.value, invalid.settings), ("unavailable", ELGATO_TIMER, {"duration": True}))

    def test_imports_volume_controller_device_and_dial_slots(self):
        plugin = "com.elgato.volume-controller."
        output = {"UUID": plugin + "output-device-control",
                  "Settings": {"deviceId": "default", "volumeStep": "3"}}
        foreign = {"UUID": plugin + "input-device-control",
                   "Settings": {"deviceId": "foreign microphone", "volumeStep": "2"}}
        mute = {"UUID": plugin + "input-device-control",
                "Settings": {"deviceId": "default", "action": "mute"}}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Audio.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Controllers": [{"Type": "Keypad", "Actions": {"0,0": mute}},
                                    {"Type": "Encoder", "Actions": {"0,0": output, "1,0": foreign}}]}))
            profile, = read_profiles(path)
        press = profile.page.keys["0,0"]
        self.assertEqual((press.kind, press.settings["audio_kind"], press.settings["audio_operation"]),
                         ("audio_device", "input", "toggle"))
        dials = profile.page.dials
        self.assertEqual(dials["0:press"].settings["audio_operation"], "toggle")
        for mode in ("ccw", "cw"):
            self.assertEqual((dials[f"0:{mode}"].kind, dials[f"0:{mode}"].value), ("audio_device", "3"))
            self.assertEqual(dials[f"1:{mode}"].settings["audio_kind"], "input")
            self.assertTrue(dials[f"1:{mode}"].settings["audio_reassign"])
            self.assertEqual(dials[f"1:{mode}"].settings["deviceId"], "foreign microphone")

    def test_imports_window_mover_placements_with_unconfigured_slots(self):
        plugin = "com.elgato.window-mover."
        actions = {
            f"{index},0": {"UUID": plugin + "layout", "Settings": settings}
            for index, settings in enumerate(({"configuredBounds": "leftHalf"}, {"configuredBounds": "rightHalf"}, {}))
        }
        actions["3,0"] = {"UUID": plugin + "maximize", "Settings": {}}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Window placements.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({"Actions": actions}))
            profile, = read_profiles(path)
        self.assertEqual([(binding.kind, binding.value) for binding in profile.page.keys.values()],
                         [("window_layout", value) for value in ("left", "right", "", "maximize")])
        self.assertEqual(profile.page.keys["1,0"].settings["configuredBounds"], "rightHalf")

    def test_import_resolves_page_positions_and_maps_media_dial_gestures(self):
        first = "00000000-0000-0000-0000-000000000003"
        missing = "00000000-0000-0000-0000-000000000002"
        last = "00000000-0000-0000-0000-000000000001"

        def jump(index):
            return {"UUID": PAGE + "goto", "Settings": {"PageIndex": index}}

        def media(index):
            return {"UUID": SYSTEM + "multimedia", "Settings": {"actionIdx": index}}

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Sample.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                root = "sample.sdProfile"
                archive.writestr(f"{root}/manifest.json", json.dumps({
                    "Pages": {"Pages": [first, missing, last], "Current": first},
                }))
                archive.writestr(f"{root}/Profiles/{first}/manifest.json", json.dumps({
                    "Controllers": [
                        {"Type": "Keypad", "Actions": {
                            "0,0": jump(3), "1,0": jump(2), "2,0": media(3),
                            "3,0": {"UUID": MULTI + "routine", "Actions": [
                                {"Actions": [jump(3), media(1)]}, {"Actions": []}]},
                            "4,0": {"UUID": KEY_LOGIC, "Actions": [jump(3), {}, media(2)]},
                        }},
                        {"Type": "Encoder", "Routers": {"0,0": "0,0", "1,0": "1,1"}, "Actions": {
                            "0,0": {"UUID": ADAPTOR, "Actions": [media(6), jump(3), media(5)]},
                            "0,1": jump(1),
                            "1,0": media(3),
                            "1,1": media(18),
                        }},
                    ],
                }))
                archive.writestr(f"{root}/Profiles/{last}/manifest.json", '{"Name":"Music"}')
            profile, = read_profiles(path)
        main, music = profile.pages
        self.assertIs(profile.page, main)
        self.assertEqual(music.parent, "")
        self.assertEqual(main.keys["0,0"].value, music.id)
        self.assertEqual((main.keys["1,0"].kind, main.keys["1,0"].value), ("unavailable", PAGE + "goto"))
        self.assertEqual((main.keys["2,0"].kind, main.keys["2,0"].value), ("media_stop", ""))
        self.assertEqual([(step.kind, step.value) for step in main.keys["3,0"].steps],
                         [("page", music.id), ("play", "")])
        self.assertEqual([(step.kind, step.value) for step in main.keys["4,0"].steps],
                         [("page", music.id), ("empty", ""), ("next_track", "")])
        self.assertEqual(main.dials["0:press"].value, music.id)
        self.assertEqual(command(main.dials["0:ccw"], -2)[-1], "10%-")
        self.assertEqual(command(main.dials["0:cw"], 2)[-1], "10%+")
        self.assertEqual(main.dials["1:press"].kind, "mute")
        self.assertEqual(command(main.dials["1:ccw"], -1)[-1], "5%-")

    def test_imports_legacy_and_current_text_actions(self):
        samples = {
            "0,0": {"pastedText": "Legacy\nexample", "isSendingEnter": True},
            "1,0": {"text": "Current", "typing_mode": False, "send_enter": False},
            "2,0": {"text": "Typed", "typing_mode": True},
            "3,0": {"pastedText": ""},
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Text.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                manifest = {"Actions": {key: {"UUID": SYSTEM + "text", "Settings": settings}
                                        for key, settings in samples.items()}}
                archive.writestr("profile.sdProfile/manifest.json", json.dumps(manifest))
            profile, = read_profiles(path)
        bindings = profile.page.keys
        self.assertEqual((bindings["0,0"].kind, bindings["0,0"].value), ("paste_text", "Legacy\nexample"))
        self.assertTrue(bindings["0,0"].settings["send_enter"])
        self.assertEqual((bindings["1,0"].kind, bindings["1,0"].value), ("paste_text", "Current"))
        self.assertFalse(bindings["1,0"].settings["send_enter"])
        self.assertEqual((bindings["2,0"].kind, bindings["2,0"].value), ("type_text", "Typed"))
        self.assertEqual(bindings["3,0"].kind, "unavailable")
        self.assertEqual(bindings["3,0"].settings, samples["3,0"])

    def test_imports_soundboard_resource_by_catalog_id(self):
        samples = {
            "0,0": {"UUID": "com.elgato.streamdeck.soundboard.playaudio", "Resources": {"file": "id"},
                    "Settings": {"path": "C:/old/base.mp3", "actionType": 3, "volume": 45}},
            "1,0": {"UUID": "com.elgato.streamdeck.soundboard.playaudio", "Resources": {"file": "escape"},
                    "Settings": {"path": "/Users/ignored.mp3"}},
            "2,0": {"UUID": "com.elgato.streamdeck.soundboard.stopaudioplay"},
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Sound.streamDeckProfile"
            directory = Path(temp) / "sounds"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({"Actions": samples}))
                archive.writestr("Resources/manifest.json", json.dumps({
                    "resources": {"id": {"file": "id/clip.mp3"}, "escape": {"file": "../elsewhere.mp3"}},
                }))
                archive.writestr("Resources/id/clip.mp3", b"fixture")
                archive.writestr("elsewhere.mp3", b"unrelated file")
            profile, = read_profiles(path, sound_dir=directory)
            saved = profile.page.keys["0,0"]
            self.assertEqual((saved.kind, saved.value, saved.settings["actionType"]), ("sound", "", 3))
            self.assertEqual((directory / saved.settings["sound_asset"]).read_bytes(), b"fixture")
            self.assertEqual(len(list(directory.iterdir())), 1)
            self.assertNotIn("sound_asset", profile.page.keys["1,0"].settings)
            self.assertEqual(profile.page.keys["2,0"].kind, "stop_sound")

    def test_imports_default_mouse_wheel_dials_and_retains_unknown_settings(self):
        unknown = {"future_option": "horizontal"}
        wheel = {"UUID": ELGATO_WHEEL, "Settings": {}, "States": [{"Title": "Scroll"}]}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Wheel.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Controllers": [
                        {"Type": "Keypad", "Actions": {"0,0": wheel}},
                        {"Type": "Encoder", "Actions": {
                            "0,0": wheel,
                            "1,0": {**wheel, "Settings": unknown},
                            "2,0": {"UUID": DIAL_STACK, "Actions": [wheel]},
                        }},
                    ],
                }))
            profile, = read_profiles(path)
        page = profile.page
        self.assertEqual(page.keys["0,0"].kind, "unavailable")
        self.assertIsNone(page.dial_binding(0, "press"))
        for dial in (0, 2):
            for mode, normal, held in (("cw", "up", "right"), ("ccw", "down", "left")):
                with self.subTest(dial=dial, mode=mode):
                    binding = page.dial_binding(dial, mode)
                    self.assertEqual((binding.kind, binding.title, binding.value), ("scroll", "Scroll", normal))
                    self.assertEqual(binding.settings, {"wheel_held_direction": held, "wheel_steps": 1})
        unsupported = page.dial_binding(1, "press")
        self.assertEqual((unsupported.kind, unsupported.value, unsupported.settings), ("unavailable", ELGATO_WHEEL, unknown))

    def test_imports_hotkeys_and_keeps_encoder_turn_slots_separate(self):
        def hotkey(**settings):
            return {"UUID": SYSTEM + "hotkey", "Settings": settings}

        def legacy(character, native, flags=0x80000000):
            return {"QTKeyCode": ord(character), "NativeCode": native, "VKeyCode": -1, "KeyModifiers": flags}

        legacy_comma = legacy(",", 0xBC)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Shortcuts.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Controllers": [
                        {"Type": "Keypad", "Actions": {
                            "0,0": hotkey(press={"modifiers": ["RCtrl"], "key": "S"}),
                            "1,0": hotkey(Hotkeys=[{"KeyModifiers": 0x80000000, "QTKeyCode": 90}]),
                            "2,0": hotkey(Hotkeys=[legacy_comma]),
                            "3,0": hotkey(Hotkeys=[legacy("=", 0xBB)]),
                            "0,1": hotkey(Hotkeys=[legacy(".", 0xBE)]),
                            "1,1": hotkey(Hotkeys=[legacy("/", 0x6F, 0x24000)]),
                            "2,1": hotkey(Hotkeys=[legacy(",", 0xBE)]),
                            "3,1": hotkey(press={"modifiers": ["LShift", "RCtrl"]}),
                            "0,2": hotkey(Hotkeys=[{"KeyModifiers": 0, "QTKeyCode": 0x01ffffff}]),
                        }},
                        {"Type": "Encoder", "Actions": {
                            "0,0": hotkey(Hotkeys=[{"KeyModifiers": 2, "QTKeyCode": 90},
                                                   {"KeyModifiers": 3, "QTKeyCode": 90},
                                                   {"KeyModifiers": 0, "QTKeyCode": 0x01000004}]),
                            "1,0": hotkey(press={"key": "Return"}, rotate_left={"key": "Up"},
                                          rotate_right={"key": "Down"}),
                            "2,0": hotkey(press={"modifiers": ["RAlt"]}, rotate_left={"modifiers": ["LCtrl"]}),
                            "3,0": hotkey(Hotkeys=[legacy_comma]),
                        }},
                    ],
                }))
            profile, = read_profiles(path)
        page = profile.page
        self.assertEqual((page.keys["0,0"].kind, page.keys["0,0"].value), ("hotkey", "RightCtrl+s"))
        self.assertEqual({key: binding.value for key, binding in page.keys.items() if binding.kind == "hotkey"}, {
            "0,0": "RightCtrl+s", "2,0": "comma", "3,0": "equal", "0,1": "period", "1,1": "KP_Divide",
            "3,1": "LeftShift+RightCtrl",
        })
        self.assertEqual({key for key, binding in page.keys.items() if binding.kind == "unavailable"},
                         {"1,0", "2,1", "0,2"})
        self.assertEqual({name: binding.value for name, binding in page.dials.items()}, {
            "0:press": "Return", "0:ccw": "Ctrl+z", "0:cw": "Shift+Ctrl+z", "1:press": "Return", "1:ccw": "Up",
            "1:cw": "Down",
            "2:press": "RightAlt", "2:ccw": "LeftCtrl", "3:ccw": "comma",
        })
        old_import = {"kind": "unavailable", "value": SYSTEM + "hotkey", "settings": {"Hotkeys": [legacy_comma]}}
        recovered = Binding.from_data(old_import)
        self.assertEqual((recovered.kind, recovered.value, recovered.settings), ("hotkey", "comma",
                                                                              old_import["settings"]))
        self.assertEqual(Binding.from_data(old_import, dial=True).kind, "unavailable")

    def test_hotkey_switch_restores_both_faces_and_legacy_slots_from_backup(self):
        manifest = {"Actions": {
            "0,0": {"UUID": ELGATO_HOTKEY_SWITCH, "State": 1,
                    "Settings": {"state1": {"key": "F7"}, "state2": {"modifiers": ["RCtrl"]}},
                    "States": [{"Title": "Connect", "Image": "connect.png"},
                               {"Title": "Disconnect", "Image": "disconnect.png", "ShowTitle": False}]},
            "1,0": {"UUID": ELGATO_HOTKEY_SWITCH,
                    "Settings": {"Hotkeys": [{"QTKeyCode": 65, "KeyModifiers": 2}, {"QTKeyCode": 66}]}},
            "2,0": {"UUID": ELGATO_HOTKEY_SWITCH,
                    "Settings": {"Hotkeys": [{"QTKeyCode": 65}, {"QTKeyCode": 66}], "state1": None}},
        }}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Switch.streamDeckProfile"
            store = Store(Path(temp) / "workspace.json")
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps(manifest))
                for name, color in (("connect", "teal"), ("disconnect", "red")):
                    image = io.BytesIO()
                    Image.new("RGB", (72, 72), color).save(image, format="PNG")
                    archive.writestr(f"profile.sdProfile/{name}.png", image.getvalue())
            profile, = read_profiles(path, image_dir=store.images)
            binding = profile.page.keys["0,0"]
            self.assertEqual(binding.kind, "hotkey_switch")
            self.assertEqual(switch_next(binding), 1)
            self.assertEqual([(face.title, face.value, face.show_title) for face in binding.steps],
                             [("Connect", "F7", True), ("Disconnect", "RightCtrl", False)])
            self.assertNotEqual(binding.steps[0].image, binding.steps[1].image)
            self.assertEqual(paint_key((72, 72), binding, store.images).getpixel((36, 36)), (255, 0, 0))
            binding.settings["shortcut_next"] = 0
            self.assertEqual(paint_key((72, 72), binding, store.images).getpixel((36, 36)), (0, 128, 128))
            binding.settings["shortcut_next"] = 1
            self.assertEqual([step.value for step in profile.page.keys["1,0"].steps], ["Ctrl+a", "b"])
            self.assertEqual([step.value for step in profile.page.keys["2,0"].steps], ["", "b"])

            old = Binding("unavailable", "Hotkey Switch", ELGATO_HOTKEY_SWITCH,
                          binding.steps[0].image, manifest["Actions"]["0,0"]["Settings"])
            profile.page.keys["3,0"] = old
            workspace = Workspace(profiles=[profile], profile_id=profile.id)
            backup = Path(temp) / "portable.streamlux"
            export_backup(backup, workspace, store.images)
            restored, media = read_backup(backup)
            self.assertEqual(restored.profile.page.keys["0,0"], binding)
            self.assertEqual(set(media), {face.image for face in binding.steps})
            migrated = restored.profile.page.keys["3,0"]
            self.assertEqual((migrated.kind, switch_next(migrated)), ("hotkey_switch", 0))
            self.assertEqual([step.image for step in migrated.steps], [old.image, old.image])

    def test_multi_action_switch_imports_both_branches_and_backs_up_nested_assets(self):
        delay = {"UUID": MULTI + "delay", "Settings": {"delay": 125}}
        sound = {"UUID": "com.elgato.streamdeck.soundboard.playaudio", "Resources": {"file": "ding"}}
        jump = {"UUID": PAGE + "goto", "Settings": {"PageIndex": 2}}
        switch = {"UUID": MULTI_SWITCH, "State": 1,
                  "States": [{"Title": "Start", "Image": "start.png"}, {"Title": "Stop", "ShowTitle": False}],
                  "Actions": [{"Actions": [delay, sound]}, {"Actions": [jump]}]}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Sequence Switch.streamDeckProfile"
            store = Store(Path(temp) / "workspace.json")
            audio, image = io.BytesIO(), io.BytesIO()
            with wave.open(audio, "wb") as clip:
                clip.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                clip.writeframes(b"\x00\x00" * 800)
            Image.new("RGB", (72, 72), "green").save(image, format="PNG")
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Pages": {"Pages": ["start", "finish"], "Current": "start"},
                }))
                archive.writestr("profile.sdProfile/Profiles/start/manifest.json", json.dumps({"Actions": {
                    "0,0": switch,
                    "1,0": {**switch, "Actions": [{"Actions": [delay]}]},
                    "2,0": {**switch, "Actions": [42]},
                }}))
                archive.writestr("profile.sdProfile/Profiles/finish/manifest.json", '{"Name":"Finish"}')
                archive.writestr("profile.sdProfile/start.png", image.getvalue())
                archive.writestr("Resources/manifest.json", '{"resources":{"ding":{"file":"ding.wav"}}}')
                archive.writestr("Resources/ding.wav", audio.getvalue())
            profile, = read_profiles(path, image_dir=store.images, sound_dir=store.sounds)
            workspace = Workspace(profiles=[profile], profile_id=profile.id)
            binding = profile.page.keys["0,0"]
            self.assertEqual((binding.kind, switch_next(binding)), ("sequence_switch", 1))
            first, second = binding.steps
            self.assertEqual((first.title, second.title, second.show_title), ("Start", "Stop", False))
            self.assertEqual([(item.kind, item.value) for item in first.steps], [("delay", "125"), ("sound", "")])
            self.assertEqual((second.steps[0].kind, second.steps[0].value), ("page", profile.pages[1].id))
            self.assertFalse(profile.page.keys["1,0"].steps[1].steps)
            self.assertEqual(profile.page.keys["2,0"].kind, "unavailable")

            backup = Path(temp) / "sequences.streamlux"
            export_backup(backup, workspace, store.images)
            restored, media = read_backup(backup)
            self.assertEqual(restored.profile.page.keys["0,0"], binding)
            self.assertEqual(set(media), {first.image, first.steps[1].settings["sound_asset"]})

            nested = Binding("sequence", steps=[binding])
            with self.assertRaises(ValueError):
                Binding.from_data(asdict(nested))

    def test_imports_random_actions_without_removing_unavailable_choices(self):
        steps = [{"UUID": SYSTEM + "keybrightness", "Settings": {"actionIdx": 3}},
                 {"UUID": "com.example.missing.action", "Settings": {"saved": "value"}},
                 {"UUID": PAGE + "goto", "Settings": {"PageIndex": 1}}]
        action = {"UUID": MULTI_RANDOM, "States": [{"Title": "Surprise"}], "Actions": [{"Actions": steps}]}
        manifest = {"Controllers": [
            {"Type": "Keypad", "Actions": {"0,0": action}},
            {"Type": "Encoder", "Actions": {"0,0": action}},
        ]}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Random.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps(manifest))
            profile, = read_profiles(path)
        key = profile.page.keys["0,0"]
        self.assertEqual((key.kind, key.title, key.settings), ("random_action", "Surprise", {}))
        self.assertEqual([(step.kind, step.value) for step in key.steps], [
            ("set_brightness", "75"), ("plugin", "com.example.missing.action"), ("page", profile.page.id),
        ])
        self.assertEqual(key.steps[1].settings, {"saved": "value"})
        self.assertEqual(profile.page.dials, {"0:press": key})
        self.assertEqual(Binding.from_data(asdict(key)), key)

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
