import json
import tempfile
import unittest
import zipfile
from copy import deepcopy
from io import BytesIO
from pathlib import Path, PurePosixPath

from PIL import Image

from streamlux.action_sharing import prepare_action
from streamlux.actions import (
    ELGATO_CLOSE,
    ELGATO_OPEN,
    ELGATO_PANEL_TOGGLE,
    focus_existing_window,
    hold_to_close,
)
from streamlux.backup import export_backup, read_backup, store_media
from streamlux.countdowns import write_chime
from streamlux.elgato_export import (
    export_elgato_action,
    prepare_elgato_action,
    prepare_elgato_backup,
    prepare_elgato_profile,
    windows_hotkey,
)
from streamlux.importer import (
    ADAPTOR,
    DIAL_STACK,
    SYSTEM,
    VOLUME_CONTROLLER,
    WINDOW_LAYOUT,
    read_profiles,
    store_image,
)
from streamlux.layouts import PREVIEWS, fit_profile, profile_preview
from streamlux.model import (
    PINNED_PARENT,
    Binding,
    DialStack,
    Page,
    Profile,
    Store,
    Workspace,
)
from streamlux.obs_compat import OBS_STATE_APPEARANCES, obs_output_hold
from streamlux.profile_setup import setup_issues
from streamlux.panel_target import panel_profile, panel_target
from streamlux.resource_assets import store_resource
from streamlux.scroll import ELGATO_WHEEL
from streamlux.shortcuts import ELGATO_HOTKEY, ELGATO_UNASSIGNED_HOTKEY, elgato_shortcut
from streamlux.sleep_target import ALL_DECKS, ELGATO_SLEEP
from streamlux.title_style import TitleStyle
from streamlux.tutorials import ELGATO_TUTORIALS, TUTORIALS
from streamlux.volume_controller import ELGATO_MANUAL_VOLUME, ELGATO_VOLUME_ACTION, VOLUME_AUTO, VOLUME_MANUAL, VOLUME_OUTPUT


class ElgatoExportTests(unittest.TestCase):
    def test_modern_obs_outputs_keep_toggles_explicit_steps_and_long_press_on_round_trip(self):
        plugin = "com.elgato.obsstudio"
        outputs = {
            "record": ("obs_record", ("obs_record_start", "obs_record_stop"), {"longpress": True}),
            "stream": ("obs_stream", ("obs_stream_start", "obs_stream_stop"), {"longpress": False}),
            "replaybuffer": ("obs_replay_toggle", ("obs_replay_start", "obs_replay_stop"), {}),
            "replaybuffer.save": ("obs_replay_save", (), {}),
        }
        faces = [{"Title": "On"}, {"Title": "Off"}]
        originals = {}
        steps = []
        expected = []
        for index, (suffix, (kind, variants, settings)) in enumerate(outputs.items()):
            record = {"UUID": f"{plugin}.{suffix}", "State": 1, "States": faces, "Settings": settings}
            originals[f"{index},0"] = record
            for state, step_kind in enumerate(variants or (kind,)):
                steps.append({**record, "State": state})
                expected.append(step_kind)
        originals["4,0"] = {"UUID": "com.elgato.streamdeck.multiactions.routine",
                            "Actions": [{"Actions": steps}]}
        originals["0,1"] = {**originals["0,0"], "Settings": {"longpress": "true"}}
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / "obs.streamDeckProfile"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("obs.sdProfile/manifest.json", json.dumps({"Name": "Outputs", "Actions": originals}))
            profile, = read_profiles(source)
            workspace = Workspace.from_data(Workspace(profiles=[profile]).to_data())
            keys = workspace.profile.pages[0].keys
            self.assertEqual([keys[f"{i},0"].kind for i in range(4)], [output[0] for output in outputs.values()])
            self.assertEqual([step.kind for step in keys["4,0"].steps], expected)
            self.assertTrue(obs_output_hold(keys["0,0"].kind, keys["0,0"].settings))
            self.assertFalse(obs_output_hold(keys["1,0"].kind, keys["1,0"].settings))
            self.assertEqual(keys["0,1"].kind, "plugin")
            output = root / "windows.streamDeckProfile"
            plan = prepare_elgato_profile(Store(root / "workspace.json"), workspace.profile, "Stream Deck MK.2")
            self.assertEqual(plan.omissions, [])
            plan.save(output)
            with zipfile.ZipFile(output) as archive:
                actions = {address: record for path in archive.namelist() if path.endswith("/manifest.json")
                           for controller in json.loads(archive.read(path)).get("Controllers", [])
                           if controller["Type"] == "Keypad" for address, record in (controller["Actions"] or {}).items()}
            restored_steps = actions["4,0"]["Actions"][0]["Actions"]
            pairs = [(actions[f"{i},0"], originals[f"{i},0"]) for i in range(4)]
            for record, original in (*pairs, *zip(restored_steps, steps, strict=True)):
                self.assertEqual(record["Plugin"]["UUID"], plugin)
                self.assertEqual([record[key] for key in ("UUID", "Settings", "State")],
                                 [original[key] for key in ("UUID", "Settings", "State")])
                self.assertEqual([face["Title"] for face in record["States"]], ["On", "Off"])

    def test_modern_obs_transition_round_trips_as_a_key_and_multi_step(self):
        identity = "com.elgato.obsstudio.transitionstudio"
        transition = {"UUID": identity, "Settings": {}, "State": 1,
                      "States": [{"Title": "Take live"}, {"Title": "Enable Studio Mode"}]}
        routine = {"UUID": "com.elgato.streamdeck.multiactions.routine",
                   "Actions": [{"Actions": [transition]}]}
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / "transition.streamDeckProfile"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("transition.sdProfile/manifest.json", json.dumps({
                    "Name": "Studio Transition", "Actions": {"0,0": transition, "1,0": routine},
                }))
            profile, = read_profiles(source)
            workspace = Workspace.from_data(Workspace(profiles=[profile]).to_data())
            keys = workspace.profile.pages[0].keys
            for binding in (keys["0,0"], keys["1,0"].steps[0]):
                self.assertEqual(binding.kind, "obs_studio_take")
                self.assertIs(binding.settings[OBS_STATE_APPEARANCES], True)
                self.assertEqual(binding.plugin_face(0).title, "Take live")
                self.assertEqual(binding.plugin_face(1).title, "Enable Studio Mode")
            output = root / "windows.streamDeckProfile"
            plan = prepare_elgato_profile(Store(root / "workspace.json"), workspace.profile, "Stream Deck MK.2")
            self.assertEqual(plan.omissions, [])
            plan.save(output)
            with zipfile.ZipFile(output) as archive:
                actions = {address: record for path in archive.namelist() if path.endswith("/manifest.json")
                           for controller in json.loads(archive.read(path)).get("Controllers", [])
                           if controller["Type"] == "Keypad" for address, record in (controller["Actions"] or {}).items()}
            for record in (actions["0,0"], actions["1,0"]["Actions"][0]["Actions"][0]):
                self.assertEqual((record["UUID"], record["State"]), (identity, 1))
                self.assertEqual([state["Title"] for state in record["States"]], ["Take live", "Enable Studio Mode"])

    def test_modern_obs_studio_mode_preserves_windows_toggle_and_explicit_multi_states(self):
        studio_mode = "com.elgato.obsstudio.studiomode"
        studio = {"UUID": studio_mode, "Settings": {}, "OverrideState": -1,
                  "States": [{"Title": "Preview on"}, {"Title": "Preview off", "ShowTitle": False}]}
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / "obs.streamDeckProfile"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("obs.sdProfile/manifest.json", json.dumps({"Name": "OBS Studio Mode", "Actions": {
                    "0,0": {**studio, "State": 1},
                    "1,0": {"UUID": "com.elgato.streamdeck.multiactions.routine", "Actions": [{"Actions": [
                        {**studio, "State": 0}, {**studio, "State": 1}, {**studio, "State": 2},
                    ]}]},
                    "2,0": {**studio, "Settings": {"futureOption": True}},
                    "3,0": {**studio, "OverrideState": 1},
                }}))
            profile, = read_profiles(source)
            store = Store(root / "workspace.json")
            backup = root / "workspace.streamlux"
            export_backup(backup, Workspace(profiles=[profile]), store.images)
            restored, _ = read_backup(backup)
            profile = restored.profile
            keys = profile.pages[0].keys
            standalone = keys["0,0"]
            enable, disable, unknown = keys["1,0"].steps
            self.assertEqual((standalone.kind, enable.kind, disable.kind),
                             ("obs_studio_mode", "obs_studio_enable", "obs_studio_disable"))
            self.assertEqual((standalone.title, standalone.show_title), ("Preview off", False))
            for binding in (standalone, enable, disable):
                self.assertIs(binding.settings[OBS_STATE_APPEARANCES], True)
                self.assertEqual([binding.plugin_face(i).title for i in (0, 1)], ["Preview on", "Preview off"])
            for binding in (unknown, keys["2,0"], keys["3,0"]):
                self.assertEqual((binding.kind, binding.value), ("plugin", studio_mode))

            keys["1,0"].steps = [enable, disable, Binding("obs_studio_disable")]
            del keys["2,0"], keys["3,0"]
            output = root / "windows.streamDeckProfile"
            plan = prepare_elgato_profile(store, profile, "Stream Deck MK.2")
            self.assertEqual(plan.omissions, [])
            plan.save(output)
            with zipfile.ZipFile(output) as archive:
                actions = {address: record for path in archive.namelist() if path.endswith("/manifest.json")
                           for controller in json.loads(archive.read(path)).get("Controllers", [])
                           if controller["Type"] == "Keypad" for address, record in (controller["Actions"] or {}).items()}
            children = actions["1,0"]["Actions"][0]["Actions"]
            records = [actions["0,0"], *children]
            self.assertEqual([record["State"] for record in records], [1, 0, 1, 1])
            for record in records:
                self.assertEqual((record["UUID"], record["Settings"]), (studio_mode, {}))
                self.assertEqual(record["Plugin"]["UUID"], "com.elgato.obsstudio")
                self.assertEqual(len(record["States"]), 2)
            self.assertEqual([state["Title"] for state in records[2]["States"]], ["Preview on", "Preview off"])
            windows_profile, = read_profiles(output)
            self.assertEqual([step.kind for step in windows_profile.pages[0].keys["1,0"].steps],
                             ["obs_studio_enable", "obs_studio_disable", "obs_studio_disable"])

    def test_legacy_obs_keys_import_natively_and_keep_the_original_windows_assignments(self):
        prefix = "com.elgato.streamdeck.obs"
        defaults = dict.fromkeys(("sceneCollection", "sceneId", "sceneItemId", "sourceId"), "")
        kinds = {"scene": "obs_scene", "mixeraudio": "obs_mute", "source": "obs_source",
                 "record": "obs_record", "stream": "obs_stream"}
        originals = {}
        for index, suffix in enumerate(kinds):
            settings = ({"sceneCollection": "Studio", "sceneId": "legacy-scene", "sceneItemId": 2,
                         "sourceId": "legacy-input"} if suffix in {"scene", "mixeraudio", "source"} else defaults)
            originals[f"{index},0"] = {"UUID": f"{prefix}.{suffix}", "Name": suffix, "Settings": settings,
                                       "State": 1, "States": [{"Title": "First"}, {"Title": "Second"}]}
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / "legacy.streamDeckProfile"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("legacy.sdProfile/manifest.json", json.dumps({
                    "Name": "Legacy OBS", "Version": "1.0", "Actions": originals,
                }))
            profile, = read_profiles(source)
            profile = Workspace.from_data(Workspace(profiles=[profile]).to_data()).profile
            keys = profile.pages[0].keys
            self.assertEqual([keys[address].kind for address in originals], list(kinds.values()))
            self.assertTrue(all(not keys[address].value for address in originals))
            self.assertEqual([item.message for item in setup_issues(profile, [profile], None)], [
                "Choose a local OBS scene.", "Choose a local OBS audio input.", "Choose a local OBS scene source.",
            ])
            for address, target in zip(originals, ("Linux scene", "Linux input", "Linux source")):
                keys[address].value = target
            keys["2,0"].settings.update(obs_collection="Linux", obs_container="Linux scene", obs_item_id=10)
            self.assertEqual(list(setup_issues(profile, [profile], None)), [])
            store = Store(root / "workspace.json")
            output = root / "windows.streamDeckProfile"
            plan = prepare_elgato_profile(store, profile, "Stream Deck MK.2")
            self.assertEqual(plan.omissions, [])
            plan.save(output)
            with zipfile.ZipFile(output) as archive:
                actions = {address: record for path in archive.namelist() if path.endswith("/manifest.json")
                           for controller in json.loads(archive.read(path)).get("Controllers", [])
                           if controller["Type"] == "Keypad"
                           for address, record in (controller["Actions"] or {}).items()}
            for address, original in originals.items():
                with self.subTest(address=address):
                    restored = actions[address]
                    self.assertEqual(restored["UUID"], original["UUID"])
                    self.assertEqual(restored["Settings"], original["Settings"])
                    self.assertEqual(restored["State"], 1)
                    self.assertEqual(restored["Plugin"]["UUID"], prefix)
                    self.assertEqual([state["Title"] for state in restored["States"]], ["First", "Second"])

    def test_unverified_obs_action_modes_keep_their_plugin_bindings(self):
        legacy = "com.elgato.streamdeck.obs.record"
        modern = "com.elgato.obsstudio.record"
        with tempfile.TemporaryDirectory() as work:
            source = Path(work) / "obs.streamDeckProfile"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("obs.sdProfile/manifest.json", json.dumps({"Name": "OBS", "Actions": {
                    "0,0": {"UUID": legacy, "Settings": {"longPress": True}},
                    "1,0": {"UUID": legacy, "OverrideState": 1},
                    "2,0": {"UUID": modern, "Settings": {"longPress": True}},
                    "3,0": {"UUID": "com.elgato.streamdeck.multiactions.routine",
                            "Actions": [{"Actions": [{"UUID": legacy, "State": 1}]}]},
                }}))
            profile, = read_profiles(source)
            keys = profile.pages[0].keys
            expected = (("0,0", legacy), ("1,0", legacy), ("2,0", modern))
            for address, action in expected:
                self.assertEqual((keys[address].kind, keys[address].value), ("plugin", action))
            step, = keys["3,0"].steps
            self.assertEqual((step.kind, step.value, step.multi_state), ("plugin", legacy, 1))

    def test_legacy_obs_multi_actions_preserve_explicit_modes_in_windows_exports(self):
        prefix = "com.elgato.streamdeck.obs"
        defaults = dict.fromkeys(("sceneCollection", "sceneId", "sceneItemId", "sourceId"), "")
        scene = {**defaults, "sceneCollection": "Studio", "sceneId": "original-scene"}
        source = {**scene, "sceneItemId": 5, "sourceId": "original-source"}
        microphone = {**defaults, "sceneCollection": "Studio", "sourceId": "original-mic"}
        cases = (
            ("scene", scene, 0, "obs_scene"),
            ("mixeraudio", microphone, 0, "obs_input_unmute"),
            ("mixeraudio", microphone, 1, "obs_input_mute"),
            ("source", source, 0, "obs_source"),
            ("source", source, 1, "obs_source"),
            ("record", defaults, 0, "obs_record_start"),
            ("record", defaults, 1, "obs_record_stop"),
            ("stream", defaults, 0, "obs_stream_start"),
            ("stream", defaults, 1, "obs_stream_stop"),
        )
        records = [{"UUID": f"{prefix}.{suffix}", "Settings": settings, "State": state,
                    "OverrideState": state, "States": [{"Title": "First"}, {"Title": "Second"}]}
                   for suffix, settings, state, _ in cases]
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            archive = root / "obs.streamDeckProfile"
            with zipfile.ZipFile(archive, "w") as package:
                package.writestr("obs.sdProfile/manifest.json", json.dumps({"Name": "OBS", "Actions": {
                    "0,0": {"UUID": "com.elgato.streamdeck.multiactions.routine",
                            "Settings": {"Routine": records, "RoutineAlt": []}},
                }}))
            profile, = read_profiles(archive)
            store = Store(root / "workspace.json")
            store.save(Workspace(profiles=[profile]))
            profile = store.load().profile
            steps = profile.page.keys["0,0"].steps
            self.assertEqual([step.kind for step in steps], [kind for _, _, _, kind in cases])
            self.assertEqual([step.settings["obs_visibility"] for step in steps[3:5]], ["Show", "Hide"])
            self.assertEqual([item.steps for item in setup_issues(profile, [profile], None)],
                             [(index,) for index in range(5)])
            for step in steps[:5]:
                step.value = "Local OBS target"
            plan = prepare_elgato_profile(store, profile, "Stream Deck (2017)")
            self.assertFalse(plan.omissions)
            output = root / "windows.streamDeckProfile"
            plan.save(output)
            with zipfile.ZipFile(output) as package:
                actions = [record for path in package.namelist() if path.endswith("/manifest.json")
                           for controller in json.loads(package.read(path)).get("Controllers", [])
                           for record in (controller.get("Actions") or {}).values()]
            multi, = actions
            restored = multi["Actions"][0]["Actions"]
            for original, record in zip(records, restored, strict=True):
                self.assertEqual({key: record[key] for key in original if key != "States"},
                                 {key: value for key, value in original.items() if key != "States"})
                self.assertEqual([state["Title"] for state in record["States"]], ["First", "Second"])
            windows_profile, = read_profiles(output)
            self.assertEqual([step.kind for step in windows_profile.page.keys["0,0"].steps],
                             [kind for _, _, _, kind in cases])

    def test_windows_profile_application_is_included_only_in_the_reviewed_opt_in_export(self):
        executable = r"C:\Apps\Studio.exe"
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            store = Store(root / "workspace.json")
            profile = Profile("Studio", source_application="Studio.exe", windows_application=executable)
            profile.application_id = "linux-studio.desktop"
            backup = root / "workspace.streamlux"
            export_backup(backup, Workspace(profiles=[profile]), store.images)
            restored, _ = read_backup(backup)
            self.assertEqual(restored.profile.windows_application, executable)
            for include in (False, True):
                output = root / "studio.streamDeckProfile"
                archive = prepare_elgato_profile(store, restored.profile, "Stream Deck MK.2",
                                                 include_windows_application=include)
                self.assertEqual(bool(archive.omissions), not include)
                self.assertEqual(archive.adjustments, [f"Original Windows application · {executable}"] if include else [])
                archive.save(output, compatible_only=not include)
                with zipfile.ZipFile(output) as package:
                    manifest = json.loads(package.read(str(archive.root / "manifest.json")))
                self.assertEqual(manifest.get("AppIdentifier"), executable if include else None)
                recovered, = read_profiles(output)
                self.assertEqual(recovered.windows_application, executable if include else "")
                self.assertFalse(recovered.application_id)

    def test_corsair_export_targets_preserve_the_device_addresses_and_model(self):
        cases = (
            ("Vanguard 96", "CORSAIR_NORD_KBD", 0, 6),
            ("Vanguard 96 Wireless", "CORSAIR_NUMARK_KBD", 0, 6),
            ("Vanguard Pro 96", "CORSAIR_NOVATION_KBD", 0, 6),
            ("Vanguard Pro 96 Gumayusi", "CORSAIR_NOVATION_GUMA_KBD", 0, 6),
            ("Vanguard Air 99", "CORSAIR_ROLAND_KBD", 0, 7),
            ("Nightsword v2 Wireless SD", "CORSAIR_ANCIENT_MICE", 7, 1),
        )
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            for name, model, first_row, rows in cases:
                with self.subTest(model=model):
                    profile = Profile(name, source_model="UI Stream Deck" if first_row == 0 else model)
                    for row in range(first_row, first_row + rows):
                        profile.page.keys[f"0,{row}"] = Binding("url", value=f"https://example.org/{row}")
                    output = base / "corsair.streamDeckProfile"
                    plan = prepare_elgato_profile(store, profile, name)
                    self.assertFalse(plan.omissions)
                    plan.save(output)
                    with zipfile.ZipFile(output) as archive:
                        self.assertEqual(json.loads(archive.read("package.json"))["DeviceModel"], model)
                    restored, = read_profiles(output)
                    self.assertEqual(restored.source_model, model)
                    self.assertEqual({key: binding.value for key, binding in restored.page.keys.items()},
                                     {key: binding.value for key, binding in profile.page.keys.items()})
                    layout = profile_preview(restored, PREVIEWS[0])
                    self.assertEqual((layout.name, layout.rows, layout.columns), (name, rows, 1))
                    self.assertEqual(fit_profile(layout, restored), layout)
                    self.assertEqual(layout.key_address_at(0), f"0,{first_row}")
                    self.assertEqual(layout.key_address_at(rows - 1), f"0,{first_row + rows - 1}")
                    if first_row:
                        restored.page.keys["0,0"] = Binding("url", value="https://example.org/older")
                        expanded = fit_profile(layout, restored)
                        self.assertEqual((expanded.key_address_at(0), expanded.key_address_at(7)), ("0,0", "0,7"))
                        review = prepare_elgato_profile(store, restored, name)
                        self.assertEqual(len(review.omissions), 1)
                        self.assertIn("Key 0,0", review.omissions[0])

    def test_two_state_plugin_faces_round_trip_through_backup_and_windows_shares(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            original = Store(root / "original" / "workspace.json")
            source = root / "Source.streamDeckProfile"
            style = (
                TitleStyle("top", 17, "#ff6040", "Arial", "Bold Italic", True, 2),
                TitleStyle("bottom", 12, "#66bb77", "Verdana", "Regular", False, 0),
            )
            artwork = {"idle.png": (220, 22, 36), "live.png": (36, 36, 220)}
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({"Actions": {"0,0": {
                    "UUID": "fixture.toggle.key", "Plugin": {"UUID": "fixture.toggle"}, "Name": "Toggle",
                    "State": 1, "Settings": {"target": 3}, "States": [
                        {"Title": "Idle", "Image": "idle.png", "ShowTitle": False, **style[0].elgato_fields()},
                        {"Title": "Live", "Image": "live.png", "ShowTitle": True, **style[1].elgato_fields()},
                    ],
                }}}))
                for name, rgb in artwork.items():
                    image = BytesIO()
                    Image.new("RGB", (72, 72), rgb).save(image, format="PNG")
                    archive.writestr(f"profile.sdProfile/{name}", image.getvalue())
            profile, = read_profiles(source, original.images)
            binding = profile.page.keys["0,0"]
            self.assertEqual(binding.plugin_initial_state, 1)
            self.assertEqual(binding.settings, {"target": 3})
            self.assertEqual(binding.multi_state, 0)
            for index, (title, rgb) in enumerate(zip(("Idle", "Live"), artwork.values(), strict=True)):
                face = binding.plugin_face(index)
                self.assertEqual((face.title, face.show_title, face.title_style), (title, index == 1, style[index]))
                with Image.open(original.images / face.image) as image:
                    self.assertEqual(image.convert("RGB").getpixel((0, 0)), rgb)

            backup = root / "Workspace.zip"
            export_backup(backup, Workspace(profiles=[profile]), original.images)
            restored, media = read_backup(backup)
            self.assertEqual(set(media), {binding.plugin_face(index).image for index in (0, 1)})
            self.assertEqual(restored.profile.page.keys["0,0"], binding)
            recipient = Store(root / "recipient" / "workspace.json")
            store_media(recipient, media)
            windows_profile = root / "Export.streamDeckProfile"
            prepare_elgato_profile(recipient, restored.profile, "Stream Deck Mini").save(windows_profile)
            reimported, = read_profiles(windows_profile, recipient.images)
            self.assertEqual(reimported.page.keys["0,0"], binding)

            windows_action = root / "Toggle.streamDeckAction"
            export_elgato_action(windows_action, recipient, restored.profile, restored.profile.page, "keys", "0,0")
            placement, _, shared_media = prepare_action(windows_action, Page("New page"), "keys", "0,0")
            self.assertEqual(placement.keys["0,0"], binding)
            self.assertEqual(shared_media, media)

    def test_title_appearance_follows_individual_faces_through_compatible_archives(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            store = Store(root / "workspace.json")
            top = TitleStyle("top", 17, "#ff6040")
            middle = TitleStyle("middle", 10, "#66bb77")
            bottom = TitleStyle("bottom", 9, "#aabbff")
            page = Page("Studio", keys={
                "0,0": Binding("play", "Play", title_style=top),
                "1,0": Binding("hotkey_switch", steps=[
                    Binding("hotkey", "Start", "F7", title_style=middle),
                    Binding("hotkey", "Stop", "F8", title_style=bottom, show_title=False),
                ]),
                "2,0": Binding("sequence_switch", steps=[
                    Binding("sequence", "One", title_style=bottom, steps=[Binding("play")]),
                    Binding("sequence", "Two", title_style=top, steps=[Binding("media_stop")]),
                ]),
            })
            profile = Profile("Title styles", pages=[page])
            target = root / "Style.streamDeckProfile"
            plan = prepare_elgato_profile(store, profile, "Stream Deck Mini")
            self.assertEqual(plan.omissions, [])
            plan.save(target)
            result, = read_profiles(target)
            self.assertEqual(result.page.keys["0,0"].title_style, top)
            self.assertEqual([face.title_style for face in result.page.keys["1,0"].steps], [middle, bottom])
            self.assertFalse(result.page.keys["1,0"].steps[1].show_title)
            self.assertEqual([face.title_style for face in result.page.keys["2,0"].steps], [bottom, top])

            share = root / "Switch.streamDeckAction"
            export_elgato_action(share, store, profile, page, "keys", "1,0")
            placement, _, _ = prepare_action(share, Page("Recipient"), "keys", "0,0")
            self.assertEqual([face.title_style for face in placement.keys["0,0"].steps], [middle, bottom])
            self.assertIsNone(Binding.from_data({"kind": "play"}).title_style)
            self.assertEqual(TitleStyle.from_elgato({
                "TitleAlignment": [], "TitleColor": "A1B2C3", "FontSize": 900,
            }), TitleStyle(color="#a1b2c3"))

    def test_round_trips_bundled_tutorials_and_bare_windows_open_targets(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            store = Store(root / "workspace.json")
            source = root / "Tutorials.streamDeckProfile"
            bare_targets = ("notepad", "mspaint", "calc", '"notepad.exe"', "unknown-relative")
            original_records = [{"UUID": f"{ELGATO_TUTORIALS}.{topic}", "Settings": {}} for topic in TUTORIALS]
            original_records.extend({"UUID": ELGATO_OPEN, "Settings": {"path": target}} for target in bare_targets)
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Actions": {f"{i % 5},{i // 5}": record for i, record in enumerate(original_records)},
                }))
            profile, = read_profiles(source)
            bindings = list(profile.page.keys.values())
            self.assertEqual([(b.kind, b.value) for b in bindings[:len(TUTORIALS)]],
                             [("tutorial", topic) for topic in TUTORIALS])
            self.assertTrue(all(not b.value for b in bindings[len(TUTORIALS):]))
            profile.page.keys["1,3"] = Binding("app", value="dev.example.Local.desktop")
            plan = prepare_elgato_profile(store, profile, "Stream Deck XL")
            self.assertEqual(len(plan.omissions), 2)
            self.assertTrue(all("cannot be represented" in note for note in plan.omissions))
            target = root / "Recovered.streamDeckProfile"
            plan.save(target, compatible_only=True)
            recovered, = read_profiles(target)
            self.assertEqual(recovered.page.keys["0,0"].value, "actions")
            self.assertEqual([b.settings["path"] for b in recovered.page.keys.values() if b.kind == "app"],
                             list(bare_targets[:-1]))
            with zipfile.ZipFile(target) as archive:
                plugins = json.loads(archive.read("package.json"))["RequiredPlugins"]
            self.assertIn(ELGATO_TUTORIALS, plugins)
            migrated = Binding.from_data({"kind": "plugin", "value": ELGATO_TUTORIALS + ".folders",
                                          "title": "My help", "settings": {}})
            self.assertEqual((migrated.kind, migrated.value, migrated.title), ("tutorial", "folders", "My help"))
            unknown = Binding.from_data({"kind": "plugin", "value": ELGATO_TUTORIALS + ".unknown"})
            self.assertEqual(unknown.kind, "plugin")

    def test_sleep_export_preserves_original_targets_and_reviews_linux_only_decks(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            store = Store(root / "workspace.json")
            windows_deck = "4fe65fab-395a-4c79-8a33-7333a024cee6"
            local_deck = "streamlux-" + "7" * 32
            page = Page("Home", keys={
                "0,0": Binding("sleep_deck", settings={"sleep_target": ALL_DECKS}),
                "1,0": Binding("sleep_deck", settings={"DeviceUUID": windows_deck, "sleep_target": local_deck}),
                "2,0": Binding("sleep_deck"),
                "0,1": Binding("sleep_deck", settings={"sleep_target": local_deck}),
            })
            plan = prepare_elgato_profile(store, Profile("Sleep", pages=[page]), "Stream Deck Mini")
            self.assertEqual(len(plan.omissions), 2)
            self.assertTrue(all("Choose All connected decks" in text for text in plan.omissions))
            destination = root / "Sleep.streamDeckProfile"
            plan.save(destination, compatible_only=True)
            with zipfile.ZipFile(destination) as archive:
                manifests = [json.loads(archive.read(path)) for path in archive.namelist()
                             if path.endswith("/manifest.json")]
                records = {address: record for manifest in manifests for controller in manifest.get("Controllers", [])
                           for address, record in (controller.get("Actions") or {}).items() if record}
            self.assertEqual({address: (record["UUID"], record["Settings"]) for address, record in records.items()},
                             {"0,0": (ELGATO_SLEEP, {"DeviceUUID": ""}),
                              "1,0": (ELGATO_SLEEP, {"DeviceUUID": windows_deck})})

    def test_open_app_export_recovers_windows_target_and_local_hold_override(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            store = Store(root / "workspace.json")
            source = r"C:\Program Files\Test Viewer\viewer.exe"
            original = {"app_name": "Test Viewer", "bundle_path": source, "exec": source,
                        "bring_to_front": True, "long_press": "quit"}
            mapped = Binding("app", value="dev.example.Viewer.desktop", settings={
                **original, "hold_to_close": False, "focus_existing": False,
            })
            page = Page("Home", keys={
                "0,0": Binding("app", settings=original),
                "1,0": mapped,
                "2,0": Binding("app", settings={**original, "bundle_path": "/Applications/Viewer.app",
                                                "exec": "/Applications/Viewer.app/Contents/MacOS/viewer"}),
                "0,1": Binding("app", settings={"elgato_open_app": True}),
                "1,1": Binding("app", value="dev.example.Viewer.desktop",
                               settings={"elgato_open": True, "path": source, "hold_to_close": True}),
            })
            profile = Profile("Apps", pages=[page])
            plan = prepare_elgato_profile(store, profile, "Stream Deck Mini")
            self.assertEqual(len(plan.omissions), 2)
            self.assertTrue(any("another operating system" in item for item in plan.omissions))
            self.assertTrue(any("needs an Open Application binding" in item for item in plan.omissions))
            destination = root / "Apps.streamDeckProfile"
            plan.save(destination, compatible_only=True)
            recovered, = read_profiles(destination)
            keys = recovered.page.keys
            self.assertEqual(set(keys), {"0,0", "1,0", "0,1"})
            self.assertEqual(keys["0,0"].settings, {**original, "elgato_open_app": True})
            self.assertTrue(hold_to_close(keys["0,0"].settings))
            self.assertTrue(focus_existing_window(keys["0,0"].settings))
            self.assertEqual(keys["1,0"].value, "")
            self.assertEqual(keys["1,0"].settings, {**original, "long_press": "none", "bring_to_front": False,
                                                    "elgato_open_app": True})
            self.assertFalse(focus_existing_window(keys["1,0"].settings))
            self.assertEqual(keys["0,1"].settings, {"elgato_open_app": True})

    def test_close_app_export_preserves_windows_paths_modes_and_unassigned_keys(self):
        cases = {
            "0,0": {"path": "C:/Program Files/Editor/editor.exe", "forceQuit": True},
            "1,0": {"path": "//server/share/Editor.lnk", "forceQuit": False},
            "2,0": {"path": "C:/Tools/editor.cmd"},
            "0,1": {"path": "", "forceQuit": False},
            "1,1": {"path": "", "forceQuit": True},
            "2,1": {},
        }
        with tempfile.TemporaryDirectory() as work:
            base = Path(work)
            store = Store(base / "workspace.json")
            source = base / "close.streamDeckProfile"
            style = TitleStyle("top", 13, "#aabbcc")
            artwork = BytesIO()
            Image.new("RGB", (72, 72), "green").save(artwork, format="PNG")
            with zipfile.ZipFile(source, "w") as archive:
                root = "fixture.sdProfile"
                archive.writestr(f"{root}/art.png", artwork.getvalue())
                archive.writestr(f"{root}/manifest.json", json.dumps({
                    "Name": "Close fixture",
                    "Actions": {address: {"UUID": ELGATO_CLOSE, "Settings": settings, "States": [{
                        "Title": f"Close {address}", "Image": "art.png", "ShowTitle": False,
                        **style.elgato_fields(),
                    }]} for address, settings in cases.items()},
                }))
            profile, = read_profiles(source, store.images)
            home = profile.page
            home.keys["0,0"].value = "org.example.LocalEditor.desktop"
            foreign = Binding.from_data({"kind": "unavailable", "value": ELGATO_CLOSE,
                                         "settings": {"path": "/Applications/Editor.app", "forceQuit": False}})
            bad = Page("Review", keys={
                "0,0": foreign,
                "1,0": Binding("close_app", value="org.example.LocalEditor.desktop"),
                "2,0": Binding("close_app", settings={"path": "C:/Editor.exe", "forceQuit": "yes"}),
            })
            profile.pages.append(bad)
            plan = prepare_elgato_profile(store, profile, "Stream Deck Mini")
            self.assertEqual(len(plan.omissions), 3)
            self.assertIn("invalid Force quit", plan.omissions[-1])
            destination = base / "export.streamDeckProfile"
            plan.save(destination, compatible_only=True)
            with zipfile.ZipFile(destination) as archive:
                manifest = next(name for name in archive.namelist() if f"/{plan.page_ids[home.id].upper()}/" in name
                                and name.endswith("manifest.json"))
                keys = json.loads(archive.read(manifest))["Controllers"][0]["Actions"]
                self.assertEqual({address: key["Settings"] for address, key in keys.items()}, cases)
                self.assertTrue(all(key["UUID"] == key["Plugin"]["UUID"] == ELGATO_CLOSE
                                    and key["Name"] == "Close" for key in keys.values()))
            recovered, = read_profiles(destination, store.images)
            self.assertEqual(set(recovered.page.keys), set(cases))
            for address, restored in recovered.page.keys.items():
                with self.subTest(address=address):
                    self.assertEqual(restored.kind, "close_app" if address.endswith(",0") else "unavailable")
                    self.assertEqual(restored.value, "" if address.endswith(",0") else ELGATO_CLOSE)
                    self.assertEqual((restored.title, restored.image, restored.show_title, restored.title_style),
                                     (f"Close {address}", home.keys[address].image, False, style))
            self.assertEqual(home.keys["0,0"].value, "org.example.LocalEditor.desktop")

            share = base / "close.streamDeckAction"
            export_elgato_action(share, store, profile, home, "keys", "0,0")
            placement, _, _ = prepare_action(share, Page("Recipient"), "keys", "0,0")
            copied = placement.keys["0,0"]
            self.assertEqual((copied.kind, copied.value, copied.settings),
                             ("close_app", "", recovered.page.keys["0,0"].settings))

    def test_website_export_keeps_windows_sources_and_reviews_local_browser_selection(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            store = Store(root / "workspace.json")
            windows_browser = r"C:\Program Files\Mozilla Firefox\firefox.exe"
            page = Page("Home", keys={
                "0,0": Binding("url", value="http://example.org", settings={"browser": windows_browser}),
                "1,0": Binding("app", settings={"path": "microsoft-edge:", "elgato_open": True}),
                "2,0": Binding("url", value="https://example.com", settings={"browser_id": "org.mozilla.firefox.desktop"}),
            })
            profile = Profile("Sites", pages=[page])
            plan = prepare_elgato_profile(store, profile, "Stream Deck Mini")
            self.assertEqual(len(plan.omissions), 1)
            self.assertIn("Choose System default", plan.omissions[0])
            target = root / "Sites.streamDeckProfile"
            plan.save(target, compatible_only=True)
            recovered, = read_profiles(target)
            self.assertEqual(recovered.page.keys["0,0"].settings["browser"], windows_browser)
            self.assertEqual(recovered.page.keys["1,0"].settings["app_name"], "Microsoft Edge")
            self.assertEqual(set(recovered.page.keys), {"0,0", "1,0"})

    def test_mouse_wheel_exports_only_when_the_encoder_behavior_matches(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            clockwise = Binding("scroll", "Browse", "up", settings={"wheel_held_direction": "right"})
            counterclockwise = Binding("scroll", "Browse", "down", settings={"wheel_held_direction": "left"})
            page = Page("Home", dials={"0:cw": clockwise, "0:ccw": counterclockwise})
            profile = Profile("Browsers", pages=[page])
            target = base / "mouse.streamDeckProfile"
            plan = prepare_elgato_profile(store, profile, "Stream Deck +")
            self.assertEqual(plan.omissions, [])
            plan.save(target)
            with zipfile.ZipFile(target) as archive:
                self.assertEqual(json.loads(archive.read("package.json"))["RequiredPlugins"],
                                 ["com.elgato.streamdeck.system.mouse"])
                manifests = [json.loads(archive.read(path)) for path in archive.namelist()
                             if path.endswith("/manifest.json")]
                records = [action for manifest in manifests for controller in manifest.get("Controllers", [])
                           for action in (controller.get("Actions") or {}).values()]
                self.assertEqual([(record["UUID"], record["Settings"]) for record in records], [(ELGATO_WHEEL, {})])
            loaded, = read_profiles(target)
            self.assertEqual(loaded.page.dial_binding(0, "cw").settings,
                             {"wheel_held_direction": "right", "wheel_steps": 1})
            self.assertEqual(loaded.page.dial_binding(0, "ccw").title, "Browse")
            clockwise.settings["wheel_steps"] = 2
            plan = prepare_elgato_profile(store, profile, "Stream Deck +")
            self.assertTrue(any("Dial 1" in omission for omission in plan.omissions), plan.omissions)

    def test_virtual_deck_toggle_round_trip_and_target_reassignment(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            profile = Profile("Panel shortcuts", pages=[Page("Home", keys={
                "0,0": Binding("toggle_panel", "Panel visibility"),
                "1,0": Binding("sequence", steps=[Binding("toggle_panel")]),
            })])
            output = base / "panel.streamDeckProfile"
            prepare_elgato_profile(store, profile, "Stream Deck Mini").save(output)
            with zipfile.ZipFile(output) as archive:
                required = json.loads(archive.read("package.json"))["RequiredPlugins"]
            self.assertIn("com.elgato.streamdeck.vsdtoggle", required)
            loaded, = read_profiles(output)
            self.assertEqual(loaded.page.keys["0,0"].kind, "toggle_panel")
            self.assertEqual(loaded.page.keys["0,0"].title, "Panel visibility")
            self.assertEqual(loaded.page.keys["1,0"].steps[0].kind, "toggle_panel")
            saved = {"kind": "plugin", "value": ELGATO_PANEL_TOGGLE, "title": "Toggle Virtual Stream Deck"}
            self.assertEqual(Binding.from_data(saved).kind, "toggle_panel")
            for field in ("DeviceID", "ProfileID"):
                with self.subTest(field=field):
                    foreign = Binding.from_data({**saved, "settings": {field: "foreign-target"}})
                    self.assertEqual(foreign.kind, "toggle_panel")
                    self.assertEqual(foreign.settings[field], "foreign-target")
                    reader = panel_target if field == "DeviceID" else lambda settings: panel_profile(settings, ())
                    self.assertIsNone(reader(foreign.settings))
            original = {"DeviceID": "windows-virtual-deck", "ProfileID": "abcd1000-0000-0000-0000-000000000123"}
            profile.page.keys["0,1"] = Binding("toggle_panel", settings={
                **original, "panel_target": "streamlux-panel-" + "0" * 32, "panel_profile": "local-profile",
            })
            profile.page.keys["1,1"] = Binding("toggle_panel", settings={"panel_target": "main"})
            plan = prepare_elgato_profile(store, profile, "Stream Deck Mini")
            self.assertEqual(len(plan.omissions), 1)
            self.assertIn("Streamlux panel", plan.omissions[0])
            plan.save(output, compatible_only=True)
            loaded, = read_profiles(output)
            self.assertEqual(loaded.page.keys["0,1"].settings, original)
            self.assertNotIn("1,1", loaded.page.keys)

    def test_virtual_deck_toggle_can_import_its_linked_windows_profile(self):
        shortcut = PurePosixPath("33333333-3333-4333-8333-333333333333.sdProfile/manifest.json")
        target = "44444444-4444-4444-8444-444444444444"
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "panels.streamDeckProfilesBackup"
            original = {"DeviceID": "windows-panel", "ProfileID": target.upper()}
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(str(shortcut), json.dumps({
                    "Name": "Shortcuts", "Actions": {"0,0": {"UUID": ELGATO_PANEL_TOGGLE, "Settings": original}},
                }))
                archive.writestr(f"{target}.sdProfile/manifest.json", json.dumps({"Name": "Launch", "Actions": {}}))
            profiles = read_profiles(path, selected_roots=[shortcut], include_linked=True)
            source, launch = profiles
            binding = source.page.keys["0,0"]
            self.assertEqual(binding.kind, "toggle_panel")
            self.assertEqual(panel_profile(binding.settings, profiles), launch.id)
            self.assertEqual(binding.settings["ProfileID"], original["ProfileID"])
            self.assertIsNone(panel_target(binding.settings))

    def test_profile_preserves_pages_folders_pins_dials_and_current_page(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            home, mixing = Page("Home"), Page("Mixing")
            folder, pinned_folder = Page("Clips", parent=mixing.id), Page("Tools", parent=PINNED_PARENT)
            layout = Profile("Studio", pages=[home, mixing, folder, pinned_folder], page_id=mixing.id,
                             source_model="20GBD9901LL")
            home.keys["0,0"] = Binding("page", value=mixing.id)
            home.keys["2,0"] = Binding("switch_profile", value=layout.id, settings={"target_page": mixing.id})
            mixing.keys["0,0"] = Binding("page", value=folder.id)
            mixing.keys["0,1"] = Binding("paste_text", value="Local override")
            folder.folder_exit_ms = 3000
            folder.keys["0,0"] = Binding("back")
            folder.keys["0,1"] = Binding("page", value=home.id)
            layout.pinned.keys["0,1"] = Binding("url", value="https://example.com")
            layout.pinned.keys["1,0"] = Binding("page", value=pinned_folder.id)
            pinned_folder.keys["0,0"] = Binding("back")
            layout.pinned.dial_stacks["3"] = DialStack([
                {"press": Binding("mute")}, {"press": Binding("url", value="https://example.com")},
            ], selected=1)
            plan = prepare_elgato_profile(store, layout, "Stream Deck +")
            self.assertEqual(plan.omissions, [])
            result = base / "studio.streamDeckProfile"
            plan.save(result)
            with zipfile.ZipFile(result) as archive:
                root_name = next(name for name in archive.namelist() if name.endswith(".sdProfile/manifest.json"))
                manifest = json.loads(archive.read(root_name))
                config = json.loads(archive.read("package.json"))
                self.assertEqual(manifest["Device"]["Model"], "20GBD9901LL")
                self.assertRegex(manifest["Device"]["UUID"], r"^[0-9a-f-]{36}$")
                self.assertEqual(config["DeviceModel"], "20GBD9901LL")
                self.assertNotIn(manifest["Pages"]["Default"], manifest["Pages"]["Pages"])
            copy, = read_profiles(result)
            self.assertEqual(copy.source_model, "20GBD9901LL")
            self.assertEqual([page.name for page in copy.pages[:2]], ["Home", "Mixing"])
            entry, second = copy.pages[:2]
            clips, tools = (next(page for page in copy.pages if page.name == name) for name in ("Clips", "Tools"))
            self.assertEqual(copy.page.id, second.id)
            self.assertEqual(entry.keys["0,0"].value, second.id)
            self.assertEqual(entry.keys["2,0"].value, copy.id)
            self.assertEqual(entry.keys["2,0"].settings["PageIndex"], 2)
            self.assertEqual(second.keys["0,0"].value, clips.id)
            self.assertEqual(clips.parent, second.id)
            self.assertEqual(clips.keys["0,1"].value, entry.id)
            self.assertEqual(clips.folder_exit_ms, 3000)
            self.assertEqual(tools.parent, PINNED_PARENT)
            self.assertEqual(copy.pinned.keys["1,0"].value, tools.id)
            self.assertEqual(copy.key_binding(entry, "0,1").value, "https://example.com")
            self.assertEqual(copy.key_binding(second, "0,1").value, "Local override")
            stack = copy.pinned.dial_stacks["3"]
            self.assertEqual(stack.selected, 1)
            self.assertEqual([layer["press"].kind for layer in stack.layers], ["mute", "url"])
            self.assertEqual(layout.page.id, mixing.id)

    def test_profile_review_omits_unsupported_controls_and_never_activates_hidden_pins(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            entry = Page("Home")
            nested = Page("Local folder", parent=entry.id)
            profile = Profile("Workspace", pages=[entry, nested])
            sound = base / "chime.wav"
            write_chime(sound)
            profile.pinned.keys["0,0"] = Binding("url", value="https://example.com")
            entry.keys["0,0"] = Binding()
            entry.keys["0,1"] = Binding("sequence", steps=[
                Binding("page", value=nested.id), Binding("sound", value=str(sound)), Binding("command", value="notify-send x")])
            entry.keys["3,1"] = Binding("paste_text", value="outside the Mini")
            entry.keys["1,0"] = Binding("mute")
            target = base / "mini.streamDeckProfile"
            target.write_bytes(b"existing file")
            plan = prepare_elgato_profile(store, profile, "Stream Deck Mini")
            self.assertTrue(any("pinned action was omitted" in item for item in plan.omissions))
            self.assertTrue(any("Local folder" in item for item in plan.omissions))
            self.assertTrue(any("Key 3,1" in item for item in plan.omissions))
            with self.assertRaisesRegex(ValueError, "Review the controls"):
                plan.save(target)
            self.assertEqual(target.read_bytes(), b"existing file")
            plan.save(target, compatible_only=True)
            with zipfile.ZipFile(target) as archive:
                self.assertFalse(any(name.startswith("Resources/") for name in archive.namelist()))
                plugins = json.loads(archive.read("package.json"))["RequiredPlugins"]
                self.assertEqual(plugins, ["com.elgato.streamdeck.system.multimedia"])
            copy, = read_profiles(target)
            self.assertEqual(len(copy.pages), 1)
            self.assertEqual(set(copy.page.keys), {"1,0"})
            self.assertEqual(copy.pinned.keys, {})
            self.assertEqual(entry.keys["0,1"].steps[1].value, str(sound))

    def test_windows_profile_round_trips_unassigned_controls_and_their_appearance(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            profile = Profile("Setup")
            with BytesIO() as pixels:
                Image.new("RGB", (72, 72), "green").save(pixels, format="PNG")
                image = store_image(store.images, pixels.getvalue())
            text = {"pastedText": "", "isTypingMode": False, "isSendingEnter": False, "Hotkey": {
                "QTKeyCode": 0x1FFFFFF, "VKeyCode": -1, "KeyModifiers": 0,
            }}
            default_style = TitleStyle("middle", 12, "#ffffff")
            profile.page.keys.update({
                "0,0": Binding("unavailable", "Choose shortcut", ELGATO_HOTKEY, image,
                               {"Coalesce": True, "Hotkeys": [windows_hotkey("") for _ in range(4)]}, False,
                               title_style=TitleStyle("bottom", 13, "#abcdef")),
                "1,0": Binding("unavailable", "Choose text", SYSTEM + "text",
                               settings=text, title_style=default_style),
                "2,0": Binding("unavailable", "Choose file", ELGATO_OPEN,
                               settings={"path": ""}, title_style=default_style),
                "0,1": Binding("unavailable", "Unknown shortcut", ELGATO_HOTKEY,
                               settings={"Hotkeys": [{**windows_hotkey(""), "VKeyCode": 14}]}),
                "1,1": Binding("unavailable", "Enter", SYSTEM + "text", settings={**text, "isSendingEnter": True}),
                "2,1": Binding("unavailable", "Unknown path", ELGATO_OPEN, settings={"path": "app.unknown"}),
            })
            target = base / "setup.streamDeckProfile"
            plan = prepare_elgato_profile(store, profile, "Stream Deck Mini")
            self.assertEqual(len(plan.omissions), 3)
            self.assertTrue(all(any(f"Key {index},1" in item for item in plan.omissions) for index in range(3)))
            plan.save(target, compatible_only=True)
            recovered, = read_profiles(target, store.images)
            self.assertEqual(set(recovered.page.keys), {"0,0", "1,0", "2,0"})
            for address in recovered.page.keys:
                self.assertEqual(recovered.page.keys[address], profile.page.keys[address])
            action = base / "shortcut.streamDeckAction"
            export_elgato_action(action, store, profile, profile.page, "keys", "0,0")
            placement, _, _ = prepare_action(action, Page("Recipient"), "keys", "0,0")
            self.assertEqual((placement.keys["0,0"].kind, placement.keys["0,0"].settings),
                             ("unavailable", profile.page.keys["0,0"].settings))

    def test_profile_export_reserves_the_windows_folder_back_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            home = Page("Home", keys={"0,0": Binding("paste_text", value="Root action")})
            folder = Page("Editing", parent=home.id, folder_exit_ms=4000, keys={
                "0,0": Binding("paste_text", value="Folder action"),
                "1,0": Binding("back", "Return to home"),
            })
            full = Page("Full", parent=home.id, keys={
                f"{x},{y}": Binding("paste_text", value=f"Action {x},{y}") for x in range(3) for y in range(2)
            })
            spare = Page("Spare", parent=home.id, keys={"0,0": Binding("paste_text", value="Move one key")})
            for index, child in enumerate((folder, full, spare), 1):
                home.keys[f"{index % 3},{index // 3}"] = Binding("page", child.name, child.id)
            profile = Profile("Test", pages=[home, folder, full, spare])
            profile.pinned.keys["1,0"] = Binding("paste_text", value="Pinned slot")
            plan = prepare_elgato_profile(store, profile, "Stream Deck Mini")
            self.assertTrue(any("Editing" in item and "moves to key 1,0" in item for item in plan.adjustments))
            self.assertTrue(any("Full" in item and "no free key" in item for item in plan.omissions))
            archive = base / "folders.streamDeckProfile"
            plan.save(archive, compatible_only=True)
            imported, = read_profiles(archive)
            pages = {page.name: page for page in imported.pages}
            self.assertEqual(pages["Home"].keys["0,0"].value, "Root action")
            self.assertEqual(pages["Editing"].keys["0,0"].title, "Return to home")
            self.assertEqual(pages["Editing"].keys["1,0"].value, "Folder action")
            self.assertEqual(pages["Editing"].folder_exit_ms, 4000)
            self.assertEqual(pages["Full"].keys["0,0"].kind, "back")
            self.assertEqual(pages["Spare"].keys["2,0"].value, "Move one key")
            self.assertEqual(imported.pinned.keys["1,0"].value, "Pinned slot")
            self.assertEqual(folder.keys["0,0"].value, "Folder action")
            self.assertEqual(folder.keys["1,0"].kind, "back")

    def test_profile_export_fits_extra_keys_with_reachable_folders(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            home, other = Page("Home"), Page("Other")
            profile = Profile("Test", pages=[home, other])
            profile.pinned.keys["0,0"] = Binding("mute")
            profile.pinned.keys["2,0"] = Binding("paste_text", value="Pinned")
            home.keys = {
                "1,0": Binding("page", value=other.id),
                "2,0": Binding("paste_text", value="Keep"),
                "0,1": Binding("paste_text", value="Keep here too"),
                "1,1": Binding("paste_text", value="Displaced"),
                "2,1": Binding("next"),
                **{f"{index},0": Binding("paste_text", value=f"Extra {index}") for index in range(3, 11)},
                "0,2": Binding("command", value="local command"),
                "1,2": Binding("page", value=other.id),
            }
            other.keys["3,0"] = Binding("paste_text", value="Fill a free key")
            original = home.keys.copy()
            standard = prepare_elgato_profile(store, profile, "Stream Deck Mini")
            self.assertEqual(len(standard.omissions), 11)
            plan = prepare_elgato_profile(store, profile, "Stream Deck Mini", fit_keys=True)
            self.assertEqual(len(plan.omissions), 1)
            self.assertIn("Key 0,2", plan.omissions[0])
            self.assertIn("Home · Key 1,2 moves to key 0,1.", plan.adjustments)
            self.assertIn("Other · Key 3,0 moves to key 1,0.", plan.adjustments)
            self.assertEqual(home.keys, original)
            self.assertEqual(len(profile.pages), 2)

            output = base / "fitted.streamDeckProfile"
            plan.save(output, compatible_only=True)
            restored, = read_profiles(output)
            by_id = {page.id: page for page in restored.pages}
            restored_home, restored_other = [page for page in restored.pages if not page.parent]
            self.assertEqual(restored_home.keys["1,0"].value, restored_other.id)
            self.assertEqual(restored_home.keys["0,1"].value, restored_other.id)
            self.assertEqual(restored_home.keys["2,1"].kind, "next")
            self.assertEqual(restored_home.keys["2,0"].value, "Keep")
            self.assertEqual(restored_other.keys["1,0"].value, "Fill a free key")
            self.assertEqual(restored.pinned.keys["0,0"].kind, "mute")
            self.assertEqual(restored.pinned.keys["2,0"].value, "Pinned")
            more = restored_home.keys["1,1"]
            values = []
            parent = restored_home
            for number in range(1, 4):
                child = by_id[more.value]
                self.assertEqual((child.name, child.parent), (f"Home · More {number}", parent.id))
                self.assertEqual(child.keys["0,0"].kind, "back")
                self.assertNotIn("2,0", child.keys)
                values.extend(binding.value for binding in child.keys.values() if binding.kind == "paste_text")
                more = next((binding for binding in child.keys.values() if binding.kind == "page"), None)
                parent = child
            self.assertIsNone(more)
            self.assertCountEqual(values, ["Displaced", "Keep here too", *(f"Extra {index}" for index in range(3, 11))])

    def test_profile_key_fitting_keeps_navigation_and_pinned_overrides_when_there_is_room(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            home, second = Page("Home"), Page("Second page")
            folder = Page("Utilities", parent=home.id, keys={
                "1,0": Binding("paste_text", value="Folder cue"),
            })
            home.keys = {
                "7,0": Binding("page", "Second page", second.id),
                "8,0": Binding("page", "Utilities", folder.id),
            }
            second.keys["9,0"] = Binding("paste_text", value="Page override")
            profile = Profile("Wide profile", pages=[home, second, folder])
            profile.pinned.keys["9,0"] = Binding("paste_text", value="Global cue")
            plan = prepare_elgato_profile(store, profile, "Stream Deck Mini", fit_keys=True)
            self.assertEqual(plan.omissions, [])
            self.assertIn("Pinned controls · Key 9,0 moves to key 2,0.", plan.adjustments)
            self.assertIn("Second page · The override at key 9,0 moves to key 2,0.", plan.adjustments)
            output = base / "navigation.streamDeckProfile"
            plan.save(output)
            restored, = read_profiles(output)
            fitted_home, fitted_second, fitted_folder = restored.pages
            self.assertEqual(fitted_home.keys["0,0"].value, fitted_second.id)
            self.assertEqual(fitted_home.keys["1,0"].value, fitted_folder.id)
            self.assertEqual(fitted_folder.parent, fitted_home.id)
            self.assertEqual(fitted_folder.keys["0,0"].kind, "back")
            self.assertEqual(fitted_folder.keys["1,0"].value, "Folder cue")
            self.assertEqual(restored.key_binding(fitted_home, "2,0").value, "Global cue")
            self.assertEqual(restored.key_binding(fitted_folder, "2,0").value, "Global cue")
            self.assertEqual(restored.key_binding(fitted_second, "2,0").value, "Page override")
            self.assertEqual(set(home.keys), {"7,0", "8,0"})
            self.assertEqual(set(second.keys), {"9,0"})
            self.assertEqual(set(profile.pinned.keys), {"9,0"})

    def test_profile_key_fitting_respects_back_timing_and_single_key_targets(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            home = Page("Home")
            folder = Page("Timed", parent=home.id, folder_exit_ms=4000, keys={
                "0,0": Binding("paste_text", value="Top left"),
                "1,0": Binding("paste_text", value="Existing"),
                **{f"{index},0": Binding("paste_text", value=f"Extra {index}") for index in range(3, 7)},
            })
            home.keys["0,0"] = Binding("page", value=folder.id)
            profile = Profile("Test", pages=[home, folder])
            output = base / "timed.streamDeckProfile"
            archive = prepare_elgato_profile(store, profile, "Stream Deck Mini", fit_keys=True)
            self.assertEqual(len(archive.omissions), 1)
            self.assertIn("Key 6,0", archive.omissions[0])
            archive.save(output, compatible_only=True)
            restored, = read_profiles(output)
            self.assertEqual(len(restored.pages), 2)
            preserved = restored.pages[1]
            self.assertEqual(preserved.folder_exit_ms, 4000)
            self.assertEqual(preserved.keys["0,0"].kind, "back")
            self.assertEqual(preserved.keys["2,0"].value, "Top left")
            self.assertCountEqual([key.value for key in preserved.keys.values() if key.kind == "paste_text"],
                                  ["Top left", "Existing", "Extra 3", "Extra 4", "Extra 5"])

            mouse = Profile("Mouse")
            mouse.page.keys.update({"0,0": Binding("command", value="unsupported"),
                                    "1,0": Binding("paste_text", value="Portable"),
                                    "2,0": Binding("paste_text", value="Second")})
            mouse_archive = prepare_elgato_profile(store, mouse, "Nightsword v2 Wireless SD", fit_keys=True)
            self.assertEqual(len(mouse_archive.omissions), 2)
            self.assertEqual(mouse_archive.adjustments, ["Home · Key 1,0 moves to key 0,7."])
            mouse_archive.save(output, compatible_only=True)
            restored, = read_profiles(output)
            self.assertEqual({key: binding.value for key, binding in restored.page.keys.items()}, {"0,7": "Portable"})

    def test_profile_dial_fitting_reuses_more_folders_and_keeps_complete_dials(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            profile = Profile("Wide controls", preview_model="Stream Deck + XL")
            home = profile.page
            home.keys = {f"{x},{y}": Binding("paste_text", value=f"Key {x},{y}")
                         for y in range(2) for x in range(5)}
            home.dials = {f"{index}:press": Binding("paste_text", value=f"Dial {index}") for index in range(4)}
            home.dials.update({
                "4:press": Binding("hotkey", value="space"),
                "4:ccw": Binding("hotkey", value="Left"),
                "4:cw": Binding("hotkey", value="Right"),
            })
            home.dial_stacks["5"] = DialStack([
                {"ccw": Binding("brightness", value="10"), "cw": Binding("brightness", value="10")},
                {"press": Binding("set_brightness", value="50")},
            ], selected=1, show_indicator=False)
            standard = prepare_elgato_profile(store, profile, "Stream Deck +", fit_keys=True)
            self.assertEqual(len(standard.omissions), 2)
            plan = prepare_elgato_profile(store, profile, "Stream Deck +", fit_keys=True, fit_dials=True)
            self.assertEqual(plan.omissions, [])
            output = base / "dials.streamDeckProfile"
            plan.save(output)
            restored, = read_profiles(output)
            root, more = restored.pages
            self.assertIn(more.id, [key.value for key in root.keys.values() if key.kind == "page"])
            self.assertEqual((more.parent, more.keys["0,0"].kind), (root.id, "back"))
            self.assertEqual([root.dial_binding(index, "press").value for index in range(4)],
                             [f"Dial {index}" for index in range(4)])
            self.assertEqual([more.dial_binding(0, mode).value for mode in ("press", "ccw", "cw")],
                             ["space", "Left", "Right"])
            stack = more.dial_stacks["1"]
            self.assertEqual((stack.selected, stack.show_indicator), (1, False))
            self.assertEqual(stack.layers[0]["ccw"].value, "10")
            self.assertEqual(stack.layers[1]["press"].value, "50")
            self.assertEqual(len(profile.pages), 1)
            self.assertEqual(home.dials["4:cw"].value, "Right")
            self.assertIn("5", home.dial_stacks)

    def test_backup_dial_fitting_keeps_pins_and_preserves_a_folder_back_slot(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            home, folder = Page("Home"), Page("Studio")
            folder.parent = home.id
            home.keys["0,0"] = Binding("page", value=folder.id)
            folder.keys["0,0"] = Binding("paste_text", value="Original top left")
            folder.keys.update({f"{x},1": Binding("paste_text", value=f"Bottom {x}") for x in range(3)})
            profile = Profile("Studio backup", pages=[home, folder])
            profile.pinned.keys["0,0"] = Binding("paste_text", value="Pinned top left")
            profile.pinned.dials = {f"{index}:press": Binding("paste_text", value=f"Pinned {index}") for index in range(2)}
            profile.pinned.dials["5:press"] = Binding("paste_text", value="Global cue")
            home.dials["2:press"] = Binding("paste_text", value="Home cue")
            folder.dials["2:press"] = Binding("paste_text", value="Existing studio cue")
            folder.dials["5:press"] = Binding("paste_text", value="Studio override")
            folder.dials["3:press"] = Binding("paste_text", value="Local cue")

            plan = prepare_elgato_backup(store, [(profile, "Stream Deck +")], fit_dials=True)
            self.assertEqual(plan.omissions, [])
            self.assertIn("Studio backup · Pinned controls · Dial 6 moves to dial 4.", plan.adjustments)
            output = base / "dials.StreamDeckProfilesBackup"
            plan.save(output)
            restored, = read_profiles(output)
            pages = {page.name: page for page in restored.pages}
            root, studio, more = (pages[name] for name in ("Home", "Studio", "Studio · More 1"))
            self.assertEqual(restored.visible_page(root).dial_binding(3, "press").value, "Global cue")
            self.assertEqual(restored.visible_page(studio).dial_binding(3, "press").value, "Studio override")
            self.assertEqual(more.dial_binding(2, "press").value, "Local cue")
            self.assertEqual((studio.parent, more.parent), (root.id, studio.id))
            self.assertEqual(studio.keys["0,0"].kind, "back")
            self.assertEqual(studio.keys["1,0"].value, "Original top left")
            self.assertEqual(more.keys["0,0"].kind, "back")
            self.assertIn(more.id, [key.value for key in studio.keys.values() if key.kind == "page"])

    def test_profile_dial_fitting_keeps_a_folder_opening_on_its_original_page(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            home, folder = Page("Home"), Page("Utilities")
            folder.parent = home.id
            folder.keys["1,0"] = Binding("paste_text", value="Deploy cue")
            profile = Profile("Stage", pages=[home, folder])
            home.dials = {f"{index}:press": Binding("paste_text", value=f"Dial {index + 1}") for index in range(3)}
            home.dials["4:press"] = Binding("page", "Open Utilities", folder.id)
            home.dials["5:press"] = Binding("command", "Run Linux command", "true")
            home.dial_stacks["3"] = DialStack([
                {"press": Binding("paste_text", value="Cue A")}, {"press": Binding("paste_text", value="Cue B")},
            ], selected=1)

            plan = prepare_elgato_profile(store, profile, "Stream Deck +", fit_keys=True, fit_dials=True)
            self.assertEqual(plan.omissions, [
                "Home · Dial 6. Run Linux command cannot be represented in a Windows action share",
            ])
            self.assertIn("Home · Dial 5 moves to dial 4.", plan.adjustments)
            self.assertIn("Home · Dial 4 moves to Home · More 1 · Dial 1.", plan.adjustments)
            output = base / "stage.streamDeckProfile"
            plan.save(output, compatible_only=True)
            restored, = read_profiles(output)
            pages = {page.name: page for page in restored.pages}
            root, utilities, more = (pages[name] for name in ("Home", "Utilities", "Home · More 1"))
            self.assertEqual(root.dial_binding(3, "press").value, utilities.id)
            self.assertEqual(root.keys["3,1"].value, more.id)
            self.assertEqual((utilities.parent, more.parent), (root.id, root.id))
            self.assertEqual(more.keys["0,0"].kind, "back")
            stack = more.dial_stacks["0"]
            self.assertEqual(stack.selected, 1)
            self.assertEqual([layer["press"].value for layer in stack.layers], ["Cue A", "Cue B"])
            self.assertEqual(home.dial_binding(4, "press").value, folder.id)
            self.assertEqual(folder.keys["1,0"].value, "Deploy cue")

    def test_profile_dial_fitting_reviews_unavailable_positions_on_a_timed_page(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = Store(Path(temporary) / "workspace.json")
            profile = Profile("Timed")
            folder = Page("Cues", parent=profile.page.id, folder_exit_ms=4000)
            profile.pages.append(folder)
            profile.page.keys["0,0"] = Binding("page", value=folder.id)
            folder.dials = {f"{index}:press": Binding("paste_text", value=f"Cue {index}") for index in range(4)}
            folder.dials.update({
                "4:press": Binding("back"),
                "5:press": Binding("paste_text", value="Extra cue"),
            })
            plan = prepare_elgato_profile(store, profile, "Stream Deck +", fit_dials=True)
            self.assertEqual(plan.omissions, [
                "Cues · Dial 5. This dial needs an available position on its original page",
                "Cues · Dial 6. There is no available position on this page or in a reachable folder",
            ])
            self.assertFalse(any("More" in note for note in plan.adjustments))

    def test_backup_fitting_reuses_a_direct_folder_and_reserves_its_dials(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            home, timed, studio = Page("Home"), Page("Timed"), Page("Studio")
            studio.parent = timed.parent = home.id
            timed.folder_exit_ms = 3000
            home.keys = {f"{x},{y}": Binding("next") for y in range(2) for x in range(4)}
            home.keys["0,0"] = Binding("page", value=timed.id)
            home.keys["1,0"] = Binding("page", value=studio.id)
            profile = Profile("Stage", pages=[home, timed, studio])
            home.dials = {f"{index}:press": Binding("paste_text", value=f"Dial {index}") for index in range(4)}
            home.dials.update({
                "4:press": Binding("paste_text", value="Extra cue"),
                "5:press": Binding("paste_text", value="Second extra cue"),
            })
            studio.dials.update({
                "0:press": Binding("paste_text", value="Studio local"),
                "4:press": Binding("paste_text", value="Studio overflow"),
            })
            plan = prepare_elgato_backup(store, [(profile, "Stream Deck +")], fit_dials=True)
            self.assertEqual(plan.omissions, [])
            output = base / "stage.streamDeckProfilesBackup"
            plan.save(output)
            restored, = read_profiles(output)
            pages = {page.name: page for page in restored.pages}
            self.assertEqual(set(pages), {"Home", "Studio", "Timed"})
            recovered = pages["Studio"]
            self.assertEqual(recovered.parent, pages["Home"].id)
            self.assertEqual(recovered.keys["0,0"].kind, "back")
            self.assertEqual([recovered.dial_binding(index, "press").value for index in range(4)],
                             ["Studio local", "Studio overflow", "Extra cue", "Second extra cue"])
            self.assertEqual(pages["Timed"].dials, {})
            self.assertEqual(pages["Timed"].folder_exit_ms, 3000)
            self.assertEqual(set(studio.dials), {"0:press", "4:press"})
            self.assertIn("4:press", home.dials)

    def test_backup_key_fitting_reuses_a_folder_without_consuming_its_back_space(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            home = Page("Home")
            timed, studio, cues = [Page(name, parent=home.id) for name in ("Timed", "Studio", "Cues")]
            timed.folder_exit_ms = 3000
            home.keys = {f"{x},{y}": Binding("next") for y in range(2) for x in range(3)}
            home.keys.update({
                "0,0": Binding("page", value=timed.id),
                "1,0": Binding("page", value=studio.id),
                "2,1": Binding("paste_text", value="Move for shortcut"),
                "4,0": Binding("page", value=cues.id),
                "5,0": Binding("paste_text", value="Extra cue"),
            })
            studio.keys = {
                "0,0": Binding("paste_text", value="Original top left"),
                "1,0": Binding("paste_text", value="Existing cue"),
                "4,0": Binding("paste_text", value="Studio overflow"),
            }
            profile = Profile("Stage", pages=[home, timed, studio, cues])
            plan = prepare_elgato_backup(store, [(profile, "Stream Deck Mini")], fit_keys=True)
            self.assertEqual(plan.omissions, [])
            output = base / "stage.streamDeckProfilesBackup"
            plan.save(output)
            restored, = read_profiles(output)
            pages = {page.name: page for page in restored.pages}
            self.assertEqual(set(pages), {"Home", "Studio", "Timed", "Cues"})
            self.assertEqual(pages["Home"].keys["2,1"].value, pages["Cues"].id)
            recovered = pages["Studio"]
            self.assertEqual(recovered.keys["0,0"].kind, "back")
            self.assertEqual({key: recovered.keys[key].value for key in ("1,0", "2,0", "0,1", "1,1", "2,1")}, {
                "1,0": "Existing cue", "2,0": "Original top left", "0,1": "Studio overflow",
                "1,1": "Move for shortcut", "2,1": "Extra cue",
            })
            self.assertEqual(set(pages["Timed"].keys), {"0,0"})
            self.assertEqual(pages["Timed"].folder_exit_ms, 3000)
            self.assertEqual(home.keys["4,0"].value, cues.id)
            self.assertEqual(set(studio.keys), {"0,0", "1,0", "4,0"})

    def test_windows_key_fitting_preserves_an_opener_displaced_by_back(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            home = Page("Home")
            utilities = Page("Utilities", parent=home.id)
            cues = Page("Cue bank", parent=utilities.id, keys={"1,0": Binding("paste_text", value="Run cue")})
            home.keys["0,0"] = Binding("page", value=utilities.id)
            utilities.keys["0,0"] = Binding("page", value=cues.id)
            ordinary = ("1,0", "2,0", "0,1", "1,1")
            utilities.keys.update({key: Binding("paste_text", value=f"Utility {key}") for key in ordinary})
            profile = Profile("Stage", pages=[home, utilities, cues])
            profile.pinned.keys["2,1"] = Binding("paste_text", value="Pinned cue")

            plan = prepare_elgato_backup(store, [(profile, "Stream Deck Mini")], fit_keys=True)
            self.assertEqual(plan.omissions, [])
            output = base / "stage.streamDeckProfilesBackup"
            plan.save(output)
            restored, = read_profiles(output)
            pages = {page.name: page for page in restored.pages}
            restored_home, folder, nested, more = (pages[name] for name in (
                "Home", "Utilities", "Cue bank", "Utilities · More 1",
            ))
            self.assertEqual(restored_home.keys["0,0"].value, folder.id)
            self.assertEqual(folder.keys["0,1"].value, nested.id)
            self.assertEqual(folder.keys["1,1"].value, more.id)
            self.assertEqual((nested.parent, more.parent), (folder.id, folder.id))
            self.assertEqual(nested.keys["1,0"].value, "Run cue")
            for page in (folder, nested, more):
                self.assertEqual(page.keys["0,0"].kind, "back")
                self.assertEqual(restored.key_binding(page, "2,1").value, "Pinned cue")
            values = [binding.value for page in (folder, more) for binding in page.keys.values()
                      if binding.kind == "paste_text"]
            self.assertCountEqual(values, [f"Utility {key}" for key in ordinary])
            self.assertEqual(utilities.keys["0,0"].value, cues.id)

    def test_backup_key_fitting_relocates_a_pin_without_losing_a_folder_opener(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            home = Page("Home")
            studio = Page("Studio", parent=home.id)
            cues = Page("Cue bank", parent=studio.id, keys={"1,0": Binding("paste_text", value="Run cue")})
            ordinary = ("1,0", "2,0", "0,1", "1,1")
            home.keys = {key: Binding("next") for key in ordinary}
            home.keys["0,0"] = Binding("page", value=studio.id)
            home.keys["1,0"] = Binding("command", "Linux cue", "true")
            studio.keys = {key: Binding("paste_text", value=f"Studio {key}") for key in ordinary}
            studio.keys["0,0"] = Binding("page", value=cues.id)
            studio.keys["4,0"] = Binding("paste_text", value="Local cue")
            profile = Profile("Stage", pages=[home, studio, cues])
            profile.pinned.keys["4,0"] = Binding("paste_text", value="Global cue")
            output = base / "stage.streamDeckProfilesBackup"
            command_omission = "Stage · Home · Key 1,0. Linux cue cannot be represented in a Windows action share"

            plan = prepare_elgato_backup(store, [(profile, "Stream Deck Mini")], fit_keys=True)
            self.assertEqual(plan.omissions, [command_omission])
            plan.save(output, compatible_only=True)
            restored, = read_profiles(output)
            pages = {page.name: page for page in restored.pages}
            self.assertEqual(restored.key_binding(pages["Home"], "2,1").value, "Global cue")
            self.assertEqual(restored.key_binding(pages["Studio"], "2,1").value, "Local cue")
            self.assertEqual(pages["Studio"].keys["0,1"].value, pages["Cue bank"].id)
            self.assertEqual(pages["Studio · More 1"].parent, pages["Studio"].id)
            self.assertEqual(pages["Studio"].keys["0,0"].kind, "back")
            self.assertEqual(profile.pinned.keys["4,0"].value, "Global cue")
            self.assertEqual(studio.keys["4,0"].value, "Local cue")

            studio.folder_exit_ms = 3000
            timed = prepare_elgato_backup(store, [(profile, "Stream Deck Mini")], fit_keys=True)
            self.assertEqual(len(timed.omissions), 3)
            self.assertIn(command_omission, timed.omissions)
            self.assertTrue(all("Key 4,0" in note for note in timed.omissions if note != command_omission))
            timed.save(output, compatible_only=True)
            restored, = read_profiles(output)
            pages = {page.name: page for page in restored.pages}
            self.assertEqual(set(pages), {"Home", "Studio", "Cue bank"})
            self.assertEqual(pages["Studio"].keys["2,1"].value, pages["Cue bank"].id)
            self.assertEqual(pages["Studio"].folder_exit_ms, 3000)

    def test_profile_round_trips_neo_infobar_and_plugin_resources(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            profile = Profile("Neo", pages=[Page("Clock"), Page("Status")])
            profile.pinned.infobar = Binding("clock", value="Local", settings={"clock_format": "12h"})
            source = {"UUID": "fixture.neo", "Name": "Neo fixture", "Version": "1.2"}
            reference = store_resource(store.resources, "status.txt", b"status")
            profile.pages[1].infobar = Binding("plugin", "Status", "fixture.neo.status", settings={"mode": "short"},
                                              resources={"file": reference}, plugin_source=source)
            output = base / "neo.streamDeckProfile"
            prepare_elgato_profile(store, profile, "Stream Deck Neo").save(output)
            copy, = read_profiles(output, resource_dir=base / "imported")
            self.assertEqual(copy.pinned.infobar.settings["clock_format"], "12h")
            self.assertEqual(copy.pages[1].infobar.settings, {"mode": "short"})
            self.assertEqual(copy.pages[1].infobar.resources, {"file": reference})
            self.assertEqual(copy.pages[1].infobar.plugin_source, source)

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

    def test_auto_volume_controller_round_trips_the_standalone_launcher(self):
        owner = {"UUID": "com.elgato.volume-controller", "Name": "Volume Controller", "Version": "2.0.0.25"}
        launcher = {"UUID": VOLUME_AUTO, "Name": "Auto Software Detection", "Plugin": owner, "Settings": {},
                    "States": [{"Title": "Mixer"}]}
        invalid = {**launcher, "Settings": {"unknown": True}}
        child = {**launcher, "UUID": owner["UUID"] + ".back-to-profile"}
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / "auto.streamDeckProfile"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("auto.sdProfile/manifest.json", json.dumps({"Name": "Auto volume", "Controllers": [
                    {"Type": "Keypad", "Actions": {"0,0": launcher, "1,0": invalid, "2,0": child}},
                    {"Type": "Encoder", "Actions": {"0,0": {"UUID": ADAPTOR, "Actions": [None, launcher, None]}}},
                ]}))
            profile, = read_profiles(source)
            binding = profile.page.keys["0,0"]
            self.assertEqual((binding.kind, binding.title, binding.plugin_source), ("audio_mixer", "Mixer", owner))
            self.assertIs(binding.settings["mixer_include_system"], True)
            self.assertEqual(profile.page.keys.pop("1,0").kind, "plugin")
            self.assertEqual(profile.page.keys.pop("2,0").kind, "plugin")
            self.assertTrue(profile.page.dials.pop("0:press").dial_keypad)
            binding.settings["mixer_step"] = 7

            output = root / "windows.streamDeckProfile"
            plan = prepare_elgato_profile(Store(root / "workspace.json"), profile, "Stream Deck +")
            self.assertFalse(plan.omissions)
            plan.save(output)
            with zipfile.ZipFile(output) as archive:
                pages = (json.loads(archive.read(path)) for path in archive.namelist()
                         if "/Profiles/" in path and path.endswith("manifest.json"))
                record = next(controller["Actions"]["0,0"] for page in pages for controller in page["Controllers"]
                              if controller["Type"] == "Keypad" and "0,0" in (controller.get("Actions") or {}))
            self.assertEqual((record["UUID"], record["Plugin"], record["Settings"]), (VOLUME_AUTO, owner, {}))
            restored, = read_profiles(output)
            self.assertEqual(restored.page.keys["0,0"].kind, "audio_mixer")

    def test_manual_volume_controller_round_trips_app_keys_and_dials(self):
        app = {"executableFile": r"C:\Apps\Player.exe", "displayName": "Windows Player"}
        plugin = {"UUID": "com.elgato.volume-controller", "Name": "Volume Controller", "Version": "2.0.3.187"}

        def action(controller, target, **settings):
            return {"UUID": VOLUME_MANUAL, "Plugin": plugin,
                    "Settings": {"controller": controller, "application": target, **settings},
                    "States": [{"Title": target["displayName"]}]}

        adjust = action("Keypad", app, volumeChange="adjust", volumeStep="-4")
        encoder = action("Encoder", app, volumeStep="3", iconStyle="vertical")
        system = action("Encoder", {"executableFile": "System", "displayName": "System"}, volumeStep="5")
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / "manual.streamDeckProfile"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("manual.sdProfile/manifest.json", json.dumps({"Name": "Manual volume", "Controllers": [
                    {"Type": "Encoder", "Actions": {
                        "0,0": encoder, "1,0": system, "2,0": {"UUID": ADAPTOR, "Actions": [adjust, None, None]},
                    }},
                    {"Type": "Keypad", "Actions": {
                        "0,0": action("Keypad", app, volumeChange="mute"),
                        "1,0": adjust,
                        "2,0": action("Keypad", app, volumeChange="set", volume="47"),
                        "3,0": action("Keypad", app, volumeChange="unrecognized"),
                    }},
                ]}))
            profile, = read_profiles(source)
            keys, dials = profile.page.keys, profile.page.dials
            native_keys = [keys[coordinate] for coordinate in ("0,0", "1,0", "2,0")]
            self.assertEqual([(item.kind, item.settings["audio_operation"], item.value) for item in native_keys],
                             [("audio_app", "toggle", ""), ("audio_app", "adjust", "-4"), ("audio_app", "set", "47")])
            unknown = keys.pop("3,0")
            self.assertEqual((unknown.kind, unknown.value), ("plugin", VOLUME_MANUAL))
            self.assertEqual(dials["2:ccw"].value, "4")
            self.assertEqual([dials[f"1:{mode}"].settings["audio_kind"] for mode in ("press", "cw", "ccw")], ["output"] * 3)
            self.assertTrue(all("Windows Player" in issue.message for issue in setup_issues(profile, [profile], None)))
            app_bindings = [item for item in profile.bindings() if item.kind == "audio_app"]
            self.assertEqual(len(app_bindings), 7)
            self.assertTrue(all(item.settings["audio_target"] == "" for item in app_bindings))
            for item in app_bindings:
                item.settings = {**item.settings, "audio_target": "id:linux.player", "audio_label": "Linux Player"}
            self.assertFalse(list(setup_issues(profile, [profile], None)))

            output = root / "windows.streamDeckProfile"
            plan = prepare_elgato_profile(Store(root / "workspace.json"), profile, "Stream Deck +")
            self.assertFalse(plan.omissions)
            plan.save(output)
            restored, = read_profiles(output)
            win_dials = restored.page.dials
            for mode in ("press", "cw", "ccw"):
                binding = win_dials[f"0:{mode}"]
                self.assertEqual(binding.settings[ELGATO_MANUAL_VOLUME], encoder["Settings"])
                self.assertEqual(binding.settings["audio_target"], "")
                self.assertEqual(binding.plugin_source, plugin)
            self.assertEqual(win_dials["1:cw"].settings[ELGATO_MANUAL_VOLUME], system["Settings"])
            self.assertEqual(win_dials["2:ccw"].value, "4")
            self.assertEqual(win_dials["2:ccw"].settings[ELGATO_MANUAL_VOLUME], adjust["Settings"])
            self.assertEqual([restored.page.keys[f"{index},0"].value for index in range(3)], ["", "-4", "47"])

    def test_imported_volume_controls_keep_their_source_device_after_linux_reassignment(self):
        windows_settings = {"deviceId": "{0.0.1.00000000}.{01234567-89ab-cdef-0123-456789abcdef}",
                            "friendlyName": "USB microphone", "style": "horizontal", "volume": "37",
                            "volumeStep": "3"}
        action = "com.elgato.volume-controller.input-device-control"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "Audio.streamDeckProfile"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({"Controllers": [
                    {"Type": "Keypad", "Actions": {"0,0": {
                        "UUID": action, "Settings": {**windows_settings, "action": "mute"},
                    }}},
                    {"Type": "Encoder", "Actions": {"0,0": {"UUID": action, "Settings": windows_settings}}},
                ]}))
            profile, = read_profiles(source)
            store = Store(root / "workspace.json")
            page = profile.page
            page.dials = {address: deepcopy(binding) for address, binding in page.dials.items()}
            dial = [page.dial_binding(0, mode) for mode in ("press", "cw", "ccw")]
            mute = page.keys["0,0"]
            controls = [mute, *dial]
            self.assertTrue(all(binding.settings["audio_reassign"] for binding in controls))

            def export_and_check(step):
                share = root / "Audio.streamDeckAction"
                for group, address, controller_type, expected in (
                    ("dials", "0:press", "Encoder", {**windows_settings, "volumeStep": step}),
                    ("keys", "0,0", "Keypad", {**windows_settings, "action": "mute"}),
                ):
                    export_elgato_action(share, store, profile, page, group, address)
                    with zipfile.ZipFile(share) as archive:
                        record = next(controller["Actions"]["0,0"] for path in archive.namelist()
                                      if path.endswith("/manifest.json")
                                      for controller in json.loads(archive.read(path)).get("Controllers", [])
                                      if controller["Type"] == controller_type and controller.get("Actions"))
                    self.assertEqual(record["UUID"], action)
                    self.assertEqual(record["Settings"], expected)

            export_and_check("3")
            for binding in controls:
                binding.settings = {**binding.settings, "audio_kind": "output", "audio_target": "alsa_output.usb",
                                    "audio_reassign": False, "audio_label": "Linux speakers"}
            dial[1].value = dial[2].value = "7"
            export_and_check("7")
            plan = prepare_elgato_profile(store, profile, "Stream Deck +")
            self.assertEqual(plan.omissions, [])
            restored_file = root / "Round trip.streamDeckProfile"
            plan.save(restored_file)
            restored, = read_profiles(restored_file)
            for mode in ("press", "cw", "ccw"):
                binding = restored.page.dial_binding(0, mode)
                self.assertEqual(binding.settings["deviceId"], windows_settings["deviceId"])
                self.assertEqual(binding.settings["audio_kind"], "input")
                self.assertEqual(binding.settings["audio_target"], "")
                self.assertTrue(binding.settings["audio_reassign"])

            for binding in controls:
                binding.settings.pop(ELGATO_VOLUME_ACTION)
                binding.settings.update(audio_kind="input", audio_target="")
            export_and_check("7")
            dial[2].settings["deviceId"] = "different Windows endpoint"
            split = root / "Split.streamDeckAction"
            export_elgato_action(split, store, profile, page, "dials", "0:press")
            placement, _, _ = prepare_action(split, Page("Recipient"), "dials", "0:press")
            self.assertEqual(placement.dials["0:ccw"].settings["deviceId"], "different Windows endpoint")
            self.assertEqual(placement.dials["0:cw"].settings["deviceId"], windows_settings["deviceId"])
            self.assertEqual(placement.dials["0:ccw"].value, "7")

    def test_system_volume_dial_exports_custom_steps_and_preserves_builtin_turns(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = Store(root / "workspace.json")
            profile = Profile("Volume dials")
            for index, step in enumerate(("", "7", "100", "-5")):
                for mode in ("cw", "ccw"):
                    profile.page.dials[f"{index}:{mode}"] = Binding("volume", "System sound", step)
                profile.page.dials[f"{index}:press"] = Binding("mute", "System sound")
            destination = root / "volume.streamDeckProfile"
            plan = prepare_elgato_profile(store, profile, "Stream Deck +")
            self.assertEqual(plan.omissions, [])
            plan.save(destination)
            with zipfile.ZipFile(destination) as archive:
                actions = next(controller["Actions"] for path in archive.namelist()
                               if path.endswith("/manifest.json")
                               for controller in json.loads(archive.read(path)).get("Controllers", [])
                               if controller["Type"] == "Encoder" and controller.get("Actions"))
            self.assertEqual((actions["0,0"]["UUID"], actions["0,0"]["Settings"]),
                             (SYSTEM + "multimedia", {"actionIdx": 18}))
            for index, step in ((1, "7"), (2, "100")):
                record = actions[f"{index},0"]
                self.assertEqual(VOLUME_CONTROLLER[record["UUID"]], "output")
                self.assertEqual(record["Plugin"]["UUID"], "com.elgato.volume-controller")
                self.assertEqual((record["Settings"]["deviceId"], record["Settings"]["volumeStep"]),
                                 ("default", step))
            self.assertEqual(actions["3,0"]["UUID"], ADAPTOR)
            restored, = read_profiles(destination)
            for index, step in ((1, "7"), (2, "100")):
                self.assertEqual(restored.page.dial_binding(index, "press").settings["audio_operation"], "toggle")
                for mode in ("cw", "ccw"):
                    binding = restored.page.dial_binding(index, mode)
                    self.assertEqual((binding.kind, binding.value), ("audio_device", step))
                    self.assertEqual((binding.settings["audio_kind"], binding.settings["audio_target"]),
                                     ("output", ""))
            self.assertEqual(restored.page.dial_binding(3, "ccw").value, "-5")
            self.assertEqual(restored.page.dial_binding(3, "cw").value, "-5")

            share = root / "volume.streamDeckAction"
            export_elgato_action(share, store, profile, profile.page, "dials", "1:press")
            placement, _, _ = prepare_action(share, Page("Recipient"), "dials", "2:press")
            self.assertEqual(placement.dials["2:press"].settings["audio_operation"], "toggle")
            self.assertEqual([placement.dials[f"2:{mode}"].value for mode in ("cw", "ccw")], ["7", "7"])
            profile.page.dials["1:ccw"].value = "3"
            export_elgato_action(share, store, profile, profile.page, "dials", "1:press")
            placement, _, _ = prepare_action(share, Page("Recipient"), "dials", "2:press")
            self.assertEqual(placement.dials["2:press"].kind, "mute")
            self.assertEqual([placement.dials[f"2:{mode}"].value for mode in ("cw", "ccw")], ["7", "3"])

    def test_default_playback_actions_keep_asymmetric_turns_and_custom_press(self):
        output = {"audio_kind": "output", "audio_target": ""}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = Store(root / "workspace.json")
            profile = Profile("Asymmetric volume")
            page = profile.page
            page.dials["0:ccw"] = Binding("audio_device", "Lower 3", "3", settings={
                **output, "audio_operation": "adjust"})
            page.dials["0:press"] = Binding("audio_device", "Reset to 45", "45", settings={
                **output, "audio_operation": "set"})
            page.dials["0:cw"] = Binding("volume", "Raise 7", "7")
            page.keys["0,0"] = Binding("volume", "Lower 8", "-8")
            page.keys["1,0"] = Binding("audio_device", "Default input", "7", settings={
                "audio_kind": "input", "audio_target": "", "audio_operation": "adjust"})
            page.keys["2,0"] = Binding("audio_device", "Named output", "7", settings={
                **output, "audio_target": "test.named.output", "audio_operation": "adjust"})

            plan = prepare_elgato_profile(store, profile, "Stream Deck +")
            self.assertEqual(len(plan.omissions), 1)
            self.assertEqual(len(plan.setup_notes), 1)
            self.assertIn("Volume Controller", plan.setup_notes[0])
            self.assertIn("2.0.0.25", plan.setup_notes[0])
            action = prepare_elgato_action(store, profile, page, "dials", "0:press")
            self.assertEqual(action.setup_notes, plan.setup_notes)

            other = deepcopy(profile)
            other.id = Profile("Second mixer").id
            backup = prepare_elgato_backup(store, [(profile, "Stream Deck +"), (other, "Stream Deck +")])
            self.assertEqual(backup.setup_notes, plan.setup_notes)
            destination = root / "Volume.streamDeckProfile"
            plan.save(destination, compatible_only=True)
            with zipfile.ZipFile(destination) as archive:
                requirements = json.loads(archive.read("package.json"))["RequiredPlugins"]
                self.assertEqual(requirements.count("com.elgato.volume-controller"), 1)
                actions = next(controller["Actions"] for path in archive.namelist()
                               if path.endswith("/manifest.json")
                               for controller in json.loads(archive.read(path)).get("Controllers", [])
                               if controller["Type"] == "Encoder" and controller.get("Actions"))
            dial = actions["0,0"]
            self.assertEqual(dial["UUID"], ADAPTOR)
            for record, (mode, field, value) in zip(dial["Actions"],
                                                     (("adjust", "volumeStep", "-3"),
                                                      ("set", "volume", "45"),
                                                      ("adjust", "volumeStep", "7")), strict=True):
                settings = record["Settings"]
                self.assertEqual(record["UUID"], VOLUME_OUTPUT)
                self.assertEqual(record["Plugin"]["Version"], "2.0.0.25")
                self.assertEqual(settings["deviceId"], "default")
                self.assertEqual((settings["action"], settings[field]), (mode, value))
            restored, = read_profiles(destination)
            for mode, operation, value in (("press", "set", "45"), ("cw", "adjust", "7"), ("ccw", "adjust", "3")):
                binding = restored.page.dial_binding(0, mode)
                self.assertEqual((binding.kind, binding.value), ("audio_device", value))
                self.assertEqual(binding.settings["audio_operation"], operation)
                self.assertEqual({key: binding.settings[key] for key in output}, output)
            self.assertEqual(restored.page.keys["0,0"].value, "-8")
            self.assertEqual(restored.page.keys["1,0"].settings["audio_kind"], "input")
            self.assertEqual(restored.page.keys["1,0"].value, "7")

    def test_setup_note_tracks_only_actions_included_in_the_windows_export(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = Store(Path(temporary) / "workspace.json")
            profile = Profile("Volume export")
            profile.page.keys["0,0"] = Binding("sequence", steps=[
                Binding("volume", value="7"),
                Binding("command", value="true"),
            ])
            profile.page.keys["1,0"] = Binding("mute")
            plan = prepare_elgato_profile(store, profile, "Stream Deck +")
            self.assertTrue(plan.omissions)
            self.assertFalse(plan.setup_notes)
            self.assertNotIn("com.elgato.volume-controller",
                             json.loads(plan.files["package.json"])["RequiredPlugins"])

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

    def test_profile_recovers_plugin_ownership_from_matching_actions_in_the_archive(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            source = base / "owners.streamDeckProfile"
            root = "Profiles/example.sdProfile"
            owner = {"UUID": "com.fixture.plugin", "Name": "Example", "Version": "2.2"}
            peer = {"UUID": "com.fixture.plugin.sound", "Settings": {"level": 12}}
            variant = {"UUID": "com.fixture.plugin.other"}
            conflict = {"UUID": "com.fixture.ambiguous.action"}
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("package.json", json.dumps({"RequiredPlugins": ["com.fixture.ambiguous"]}))
                archive.writestr(f"{root}/manifest.json", json.dumps({"Pages": {"Pages": ["HOME", "PEERS"]}}))
                archive.writestr(f"{root}/Profiles/HOME/manifest.json", json.dumps({"Actions": {
                    "0,0": peer, "1,0": variant, "2,0": conflict, "3,0": {"UUID": "com.fixture.plugin.unknown"},
                }}))
                archive.writestr(f"{root}/Profiles/PEERS/manifest.json", json.dumps({"Actions": {
                    "0,0": {**peer, "Plugin": owner},
                    "1,0": {**variant, "Plugin": owner}, "2,0": {**variant, "Plugin": {**owner, "Version": "3.0"}},
                    "3,0": {**conflict, "Plugin": owner},
                    "4,0": {**conflict, "Plugin": {"UUID": "com.fixture.ambiguous"}},
                }}))
            profile, = read_profiles(source)
            bound = profile.page.keys
            self.assertEqual(bound["0,0"].plugin_source, owner)
            self.assertEqual(bound["1,0"].plugin_source, {"UUID": owner["UUID"], "Name": owner["Name"]})
            self.assertEqual(bound["2,0"].plugin_source, {})
            self.assertEqual(bound["3,0"].plugin_source, {})
            self.assertEqual(profile.pages[1].keys["2,0"].plugin_source["Version"], "3.0")
            output = base / "export.streamDeckProfile"
            plan = prepare_elgato_profile(Store(base / "workspace.json"), profile, "Stream Deck MK.2")
            self.assertEqual(len(plan.omissions), 2)
            plan.save(output, compatible_only=True)
            reimported, = read_profiles(output)
            self.assertEqual(reimported.page.keys["0,0"].settings, peer["Settings"])
            self.assertEqual(reimported.page.keys["0,0"].plugin_source, owner)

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

    def test_soundboard_export_keeps_the_original_windows_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            profile = Profile("Soundboard")
            clip = base / "clip.wav"
            write_chime(clip)
            windows = "Studio Headphones (Windows)"
            local = "alsa_output.fixture"
            profile.page.keys.update({
                "0,0": Binding("sound", value=str(clip), settings={"outputType": windows}),
                "1,0": Binding("sound", value=str(clip), settings={
                    "outputType": windows, "output": local, "output_label": "Linux Headphones",
                }),
                "2,0": Binding("sound", value=str(clip), settings={"output": local}),
            })
            target = base / "Soundboard.streamDeckProfile"
            plan = prepare_elgato_profile(store, profile, "Stream Deck MK.2")
            self.assertEqual(len(plan.omissions), 1)
            plan.save(target, compatible_only=True)
            imported, = read_profiles(target, sound_dir=store.sounds)
            self.assertEqual(set(imported.page.keys), {"0,0", "1,0"})
            for binding in imported.page.keys.values():
                self.assertEqual(binding.settings["outputType"], windows)
                self.assertNotIn("output", binding.settings)
                self.assertNotIn("output_label", binding.settings)
                self.assertEqual((store.sounds / binding.settings["sound_asset"]).read_bytes(), clip.read_bytes())

    def test_dial_stack_exports_a_complete_encoder_and_preserves_turn_direction(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            profile = Profile("Deck")
            profile.pinned.dial_stacks["3"] = DialStack([
                {"ccw": Binding("brightness", value="10"), "cw": Binding("brightness", value="10")},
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
            self.assertEqual(placement.dial_stacks["1"].layers[0]["ccw"].value, "10")
            self.assertEqual(placement.dial_stacks["1"].layers[0]["cw"].value, "10")
            self.assertEqual(placement.dial_stacks["1"].selected, 1)
            self.assertFalse(placement.dial_stacks["1"].show_indicator)
            profile.page.keys["0,0"] = Binding("brightness", value="5")
            with self.assertRaisesRegex(ValueError, "Windows brightness keys require a step of 10 or -10"):
                export_elgato_action(output, store, profile, profile.page, "keys", "0,0")

    def test_windows_share_rejects_mixing_an_sdk_encoder_with_a_separate_turn(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            store = Store(base / "workspace.json")
            profile = Profile("Mixed encoder")
            encoder = Binding("plugin", "Meter", "fixture.dial.meter", plugin_source={"UUID": "fixture.dial"})
            profile.page.dials.update({"0:press": encoder, "0:cw": Binding()})
            output = base / "meter.streamDeckAction"
            export_elgato_action(output, store, profile, profile.page, "dials", "0:press")
            placement, _, _ = prepare_action(output, Page("Recipient"), "dials", "0:press")
            self.assertEqual(set(placement.dials), {"0:press"})
            self.assertFalse(placement.dials["0:press"].dial_keypad)
            self.assertEqual(placement.dials["0:press"].value, encoder.value)

            profile.page.dials["0:cw"] = Binding("brightness", value="10")
            with self.assertRaisesRegex(ValueError, "SDK encoder with separate dial turn actions"):
                export_elgato_action(output, store, profile, profile.page, "dials", "0:press")
            plan = prepare_elgato_profile(store, profile, "Stream Deck +")
            self.assertTrue(any("SDK encoder with separate dial turn actions" in note for note in plan.omissions))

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
        shortcuts = {
            "Ctrl+F": "Ctrl+f", "Ctrl+Shift+PageUp": "Shift+Ctrl+Page_Up", "Alt+KP_Divide": "Alt+KP_Divide",
            "RightCtrl+F": "RightCtrl+f", "LeftShift+RightAlt+KP_Divide": "LeftShift+RightAlt+KP_Divide",
            "Ctrl+RightShift": "LeftCtrl+RightShift", "RightCtrl": "RightCtrl", "Alt+Shift": "Shift+Alt",
        }
        for shortcut, expected in shortcuts.items():
            with self.subTest(shortcut=shortcut):
                self.assertEqual(elgato_shortcut({"Hotkeys": [windows_hotkey(shortcut)]}, "press"), expected)
        self.assertEqual(windows_hotkey("Ctrl+F")["VKeyCode"], 0x46)
        self.assertEqual(windows_hotkey("KP_Divide")["KeyModifiers"], 0x24000)
        self.assertEqual(windows_hotkey("RightCtrl+F")["KeyModifiers"], 0x10202)
        self.assertEqual(windows_hotkey("LeftCtrl+RightShift")["KeyModifiers"], 0x10123)
        self.assertEqual(windows_hotkey("RightCtrl"), {**ELGATO_UNASSIGNED_HOTKEY, "KeyCtrl": True,
                                                       "KeyModifiers": 0x10202})
        self.assertEqual(elgato_shortcut({"Hotkeys": [ELGATO_UNASSIGNED_HOTKEY]}, "press"), "")
        with self.assertRaisesRegex(ValueError, "cannot represent"):
            windows_hotkey("CapsLock+F")
        with self.assertRaisesRegex(ValueError, "repeats a modifier"):
            windows_hotkey("Ctrl+LeftCtrl+F")

    def test_hotkey_dial_export_preserves_native_slots_and_distinct_faces(self):
        with tempfile.TemporaryDirectory() as work:
            base = Path(work)
            store = Store(base / "workspace.json")
            profile = Profile("Keyboard cues")
            press = Binding("hotkey", "Cut", "RightCtrl", settings={"Coalesce": False})
            profile.page.dials.update({
                "0:press": press,
                "0:ccw": Binding("hotkey", "Cut", "LeftCtrl+F", settings={"Coalesce": False}),
                "0:cw": Binding("hotkey", "Cut", "RightCtrl+F", settings={"Coalesce": False}),
                "1:cw": Binding("hotkey", "Turn only", "LeftSuper+KP_Divide"),
                "2:cw": Binding("hotkey", "Next", "F2"),
                "2:ccw": Binding("hotkey", "Previous", "F1"),
            })
            profile.page.keys["0,0"] = Binding("hotkey_switch", steps=[
                Binding("hotkey", "Idle", "RightCtrl"), Binding("hotkey", "Live", "LeftShift+F2"),
            ])
            path = base / "keyboard.streamDeckProfile"
            plan = prepare_elgato_profile(store, profile, "Stream Deck +")
            self.assertFalse(plan.omissions)
            plan.save(path)
            with zipfile.ZipFile(path) as archive:
                manifests = [json.loads(archive.read(name)) for name in archive.namelist()
                             if "/Profiles/" in name and name.endswith("manifest.json")]
                encoder = next(controller["Actions"] for page in manifests for controller in page["Controllers"]
                               if controller["Type"] == "Encoder" and controller.get("Actions"))
            native = encoder["0,0"]
            self.assertEqual(native["UUID"], ELGATO_HOTKEY)
            self.assertEqual(native["Settings"], {"Coalesce": False, "Hotkeys": [
                windows_hotkey("LeftCtrl+F"), windows_hotkey("RightCtrl+F"), windows_hotkey("RightCtrl"),
                ELGATO_UNASSIGNED_HOTKEY,
            ]})
            self.assertEqual(encoder["1,0"]["UUID"], ELGATO_HOTKEY)
            self.assertEqual(encoder["2,0"]["UUID"], ADAPTOR)
            restored, = read_profiles(path)
            self.assertEqual({key: value.value for key, value in restored.page.dials.items()}, {
                "0:press": "RightCtrl", "0:ccw": "LeftCtrl+f", "0:cw": "RightCtrl+f",
                "1:cw": "LeftSuper+KP_Divide", "2:ccw": "F1", "2:cw": "F2",
            })
            self.assertFalse(restored.page.dials["0:press"].settings["Coalesce"])
            self.assertEqual(restored.page.dials["2:ccw"].title, "Previous")
            self.assertEqual(restored.page.dials["2:cw"].title, "Next")
            self.assertEqual([state.value for state in restored.page.keys["0,0"].steps], ["RightCtrl", "LeftShift+F2"])

    def test_windows_special_keys_export_with_distinct_keypad_assignments(self):
        cases = {
            "Return": (0x01000004, 0x0D, 0),
            "KP_Enter": (0x01000005, -1, 0x4000),
            "Clear": (0x0100000B, 0xFE, 0),
            "KP_Begin": (0x0100000B, -1, 0x4000),
            "Help": (0x01000058, 0x2F, 0),
            "Sleep": (0x01020004, 0x5F, 0),
        }
        with tempfile.TemporaryDirectory() as work:
            base = Path(work)
            store = Store(base / "workspace.json")
            profile = Profile("Keypad shortcuts")
            for index, value in enumerate(cases):
                profile.page.keys[f"{index % 4},{index // 4}"] = Binding("hotkey", value=value)
            profile.page.dials["0:press"] = Binding("hotkey", value="RightCtrl+KP_Enter")
            profile.page.dials["0:ccw"] = Binding("hotkey", value="KP_Begin")
            profile.page.dials["0:cw"] = Binding("hotkey", value="Clear")
            output = base / "keyboard.streamDeckProfile"
            archive = prepare_elgato_profile(store, profile, "Stream Deck +")
            self.assertFalse(archive.omissions)
            archive.save(output)
            recovered, = read_profiles(output)
            for original, restored in zip(profile.page.keys.values(), recovered.page.keys.values(), strict=True):
                self.assertEqual(restored.value, original.value)
                record = restored.settings["Hotkeys"][0]
                self.assertEqual((record["QTKeyCode"], record["VKeyCode"], record["KeyModifiers"]), cases[original.value])
            self.assertEqual(recovered.page.dials["0:press"].value, "RightCtrl+KP_Enter")
            self.assertEqual(recovered.page.dials["0:ccw"].value, "KP_Begin")
            self.assertEqual(recovered.page.dials["0:cw"].value, "Clear")
            shared = base / "keypad.streamDeckAction"
            export_elgato_action(shared, store, profile, profile.page, "dials", "0:press")
            placed, _, _ = prepare_action(shared, Page("Recipient"), "dials", "1:press")
            self.assertEqual(placed.dials["1:press"].value, "RightCtrl+KP_Enter")
            with self.assertRaisesRegex(ValueError, "cannot represent"):
                windows_hotkey("KP_Separator")

    def test_imports_windows_key_table_flags_from_existing_bindings(self):
        cases = (
            (0x01000004, -1, 0x40000, "Return"),
            (0x01000016, 0x21, 0x70202, "RightCtrl+Page_Up"),
            (0x01000058, -1, 0x40000, "Help"),
            (ord(";"), 0xBA, 0x40000000, "semicolon"),
            (ord("\\"), 0xDC, 0x40000000, "backslash"),
            (ord(";"), 0xBC, 0x40000000, ""),
            (ord("z"), -1, 0x40000000, ""),
        )
        for qt, vk, flags, expected in cases:
            with self.subTest(qt=qt, flags=flags):
                record = {"QTKeyCode": qt, "VKeyCode": vk, "KeyModifiers": flags}
                settings = {"Hotkeys": [record]}
                self.assertEqual(elgato_shortcut(settings, "press"), expected)
                saved = Binding.from_data({"kind": "unavailable", "value": ELGATO_HOTKEY, "settings": settings})
                self.assertEqual((saved.kind, saved.value), ("hotkey", expected) if expected
                                 else ("unavailable", ELGATO_HOTKEY))
