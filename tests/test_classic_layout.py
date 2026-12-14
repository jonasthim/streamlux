import io
import struct
import tempfile
import unittest
from datetime import UTC, datetime
from functools import reduce
from operator import xor
from pathlib import Path

from PIL import Image

from streamlux.actions import PASTE_LIMIT, switch_next
from streamlux.backup import export_backup, read_backup
from streamlux.classic_layout import classic_macro_sources
from streamlux.clocks import clock_reading
from streamlux.elgato_export import prepare_elgato_profile
from streamlux.importer import read_profiles
from streamlux.model import Store, Workspace
from streamlux.obs_compat import ClassicObsTarget
from streamlux.profile_setup import setup_issues
from streamlux.title_style import TitleStyle


def qt_text(text):
    data = text.encode("utf-16-be")
    return struct.pack(">I", len(data)) + data


def qt_value(value):
    if type(value) is bool:
        kind, payload = 1, bytes([value])
    elif type(value) is int:
        kind, payload = 2, struct.pack(">i", value)
    elif isinstance(value, str):
        kind, payload = 10, qt_text(value)
    elif isinstance(value, dict):
        kind, payload = 8, qt_map(value)
    else:
        kind, payload = value
    return struct.pack(">IB", kind, 0) + payload


def qt_map(settings):
    return (struct.pack(">I", len(settings))
            + b"".join(qt_text(key) + qt_value(value) for key, value in reversed(sorted(settings.items()))))


def layout_file(keys, *, version="1.0.0.708", key_count=15):
    settings = {"SettingsVersion": version, "KeyItemModel": {"KeyCnt": key_count, **keys}}
    payload = qt_map(settings)
    checksum = reduce(xor, (byte if byte < 128 else byte - 256 for byte in payload), 0xbb)
    return qt_map({**settings, "CHKSUM_TAG": checksum})


def key(index, action, settings=None, *, face=None):
    return {"actionTypeString": action, "keyIdx": index, "cfIdx": 1,
            "keyActionMap_0": {}, "keyActionMap_1": settings or {},
            "keyRenderMap_0": {"text": "Other face"}, "keyRenderMap_1": face or {}}


class ClassicLayoutTests(unittest.TestCase):
    def test_imports_hotkeys_and_open_targets_and_preserves_them_in_windows_exports(self):
        def shortcut(qt, native, *, ctrl=False, shift=False):
            return {"qtKeyCode": qt, "nativeCode": native, "keyCtrl": ctrl, "keyShift": shift,
                    "keyCmd": False, "keyOption": False}

        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            store = Store(root / "workspace.json")
            source = root / "System keys.iic"
            switch = key(1, "KAT_HOTKEY_TOGGLE", shortcut(16777271, 119), face={"text": "Second"})
            switch["keyRenderMap_0"] = {"text": "First", "textAlign": 36}
            switch["keyActionMap_0"] = shortcut(16777270, 118)
            document = r"C:\Users\Sample User\Notes.txt"
            application = r"C:\Windows\notepad.exe"
            source.write_bytes(layout_file({
                "keyMap_0": key(0, "KAT_HOTKEY", shortcut(16777271, 119, ctrl=True, shift=True)),
                "keyMap_1": switch,
                "keyMap_2": key(2, "KAT_EXE_APP_FILE", {"path": document}),
                "keyMap_3": key(3, "KAT_EXE_APP_FILE", {"path": application}),
                "keyMap_4": key(4, "KAT_HOTKEY", shortcut(47, 111, ctrl=True)),
                "keyMap_5": key(5, "KAT_HOTKEY", shortcut(-1, -1)),
                "keyMap_6": key(6, "KAT_HOTKEY_TOGGLE", shortcut(-1, -1)),
            }))
            profile, = read_profiles(source, store.images)
            profile = Workspace.from_data(Workspace(profiles=[profile]).to_data()).profile
            keys = profile.page.keys
            self.assertEqual(keys["0,0"].value, "Shift+Ctrl+F8")
            self.assertEqual(keys["4,0"].value, "Ctrl+KP_Divide")
            self.assertEqual((keys["2,0"].kind, keys["2,0"].value, keys["2,0"].settings["path"]),
                             ("file", "", document))
            self.assertEqual((keys["3,0"].kind, keys["3,0"].value, keys["3,0"].settings["path"]),
                             ("app", "", application))
            self.assertEqual(keys["3,0"].settings["app_name"], "Text Editor")
            two_faces = keys["1,0"]
            self.assertEqual((two_faces.kind, switch_next(two_faces)), ("hotkey_switch", 1))
            self.assertEqual([(face.title, face.value) for face in two_faces.steps], [("First", "F7"), ("Second", "F8")])
            self.assertEqual(two_faces.steps[0].title_style.position, "top")
            issues = {issue.location: issue.message for issue in setup_issues(profile, [profile], None)}
            self.assertEqual(issues, {
                "Home · Key 2,0": "Choose a local file or folder.",
                "Home · Key 3,0": "Choose an installed Linux application.",
                "Home · Key 0,1": "Choose a keyboard shortcut.",
                "Home · Key 1,1 · State 1": "Choose a keyboard shortcut.",
                "Home · Key 1,1 · State 2": "Choose a keyboard shortcut.",
            })

            keys["2,0"].value = "/home/sample/Notes.txt"
            keys["3,0"].value = "text-editor.desktop"
            output = root / "Windows.streamDeckProfile"
            plan = prepare_elgato_profile(store, profile, "Stream Deck (2017)")
            self.assertEqual(len(plan.omissions), 1)
            plan.save(output, compatible_only=True)
            windows, = read_profiles(output, store.images)
            keys = windows.page.keys
            self.assertEqual(keys["4,0"].value, "Ctrl+KP_Divide")
            self.assertEqual(switch_next(keys["1,0"]), 1)
            self.assertEqual([face.value for face in keys["1,0"].steps], ["F7", "F8"])
            self.assertEqual(keys["2,0"].settings["path"], document)
            self.assertEqual(keys["3,0"].settings["path"], application)

    def test_import_uses_original_coordinates_folders_current_titles_and_local_obs_setup(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            path = root / "Legacy.IIC"
            file = io.BytesIO()
            Image.new("RGB", (72, 72), "#bd3460").save(file, format="PNG")
            type_font = (64, qt_text("Aril") + qt_text("") + struct.pack(
                ">diBHBBBHBiiBB", 12, -1, 5, 1, 0, 50, 0x10, 0, 1, 0, 0, 0, 0,
            ))
            path.write_bytes(layout_file({
                "keyMap_0": key(7, "KAT_OPEN_WEBSITE", {"path": "https://example.test/"}),
                "keyMap_1": key(2, "KAT_OBS_TOGGLE_SOURCE", face={
                    "text": "Overlay", "textAlign": 36,
                    "textFont": type_font, "textColor": (67, struct.pack(">B5H", 1, 65535, 65535, 0, 0, 0)),
                    "userImg": (65, b"\0\0\0\1" + file.getvalue()),
                }),
                "keyMap_2": key(14, "KAT_FOLDER", {
                    "childListCnt": 2,
                    "childMap_0": key(0, "KAT_LINK_BUTTON"),
                    "childMap_1": key(6, "KAT_MULTIMEDIA", {"actionIdx": 1}),
                }, face={"text": "Media"}),
                "keyMap_3": key(4, "KAT_TWITCH_POST_CHAT_MSG", {"accountId": "foreign-account"}),
                "keyMap_4": key(12, "KAT_GAME_CAPTURE_SAVE_FLASHBACK_RECORDING", {"actionIdx": 5}),
                "keyMap_5": key(9, "KAT_GAME_CAPTURE_TAKE_SCREENSHOT", {"actionIdx": 0}),
                "keyMap_6": key(0, "KAT_GAME_CAPTURE_SECLECT_SCENE", {"actionIdx": 9}),
                "keyMap_7": key(8, "KAT_GAME_CAPTURE_TOGGLE_RECORDING", {"actionIdx": 0}),
                "keyMap_8": key(10, "KAT_GAME_CAPTURE_TOGGLE_STREAMING", {"actionIdx": 0}),
                "keyMap_9": key(11, "KAT_GAME_CAPTURE_TOGGLE_LIVE_COMMENTARY", {"actionIdx": 0}),
                "keyMap_10": key(3, "KAT_GAME_CAPTURE_SECLECT_SCENE", {"actionIdx": True}, face={"text": "Custom"}),
            }))
            images = root / "images"
            profile, = read_profiles(path, images)
            home, folder = profile.pages
            self.assertEqual((profile.name, profile.source_model), ("Legacy", "20GAA9901"))
            self.assertEqual(home.keys["2,1"].value, "https://example.test/")
            source = home.keys["2,0"]
            self.assertEqual((source.kind, source.value, source.title), ("obs_source", "", "Overlay"))
            self.assertEqual(source.title_style, TitleStyle("top", 12, "#ff0000", "Aril", "Regular", False))
            with Image.open(images / source.image) as image:
                self.assertEqual(image.getpixel((36, 36))[:3], (189, 52, 96))
            self.assertEqual((folder.name, folder.parent, home.keys["4,2"].value), ("Media", home.id, folder.id))
            self.assertEqual((folder.keys["0,0"].kind, folder.keys["1,1"].kind), ("back", "play"))
            unsupported = home.keys["4,0"]
            self.assertEqual((unsupported.kind, unsupported.value), ("unavailable", "KAT_TWITCH_POST_CHAT_MSG"))
            self.assertEqual(unsupported.settings, {})
            flashback = home.keys["2,2"]
            self.assertEqual((flashback.kind, flashback.title), ("unavailable", "Flashback Recording"))
            self.assertEqual(flashback.settings, {"classic_flashback_seconds": 300})
            screenshot = home.keys["4,1"]
            self.assertEqual((screenshot.kind, screenshot.value, screenshot.title),
                             ("unavailable", "KAT_GAME_CAPTURE_TAKE_SCREENSHOT", "Screenshot"))
            scene = home.keys["0,0"]
            self.assertEqual((scene.kind, scene.title, scene.settings),
                             ("unavailable", "Scene 10", {"classic_scene_number": 10}))
            self.assertEqual((home.keys["3,0"].title, home.keys["3,0"].settings), ("Custom", {}))
            for position, title in (("3,1", "Record"), ("0,2", "Stream"), ("1,2", "Live Commentary")):
                self.assertEqual((home.keys[position].kind, home.keys[position].title), ("unavailable", title))
            issues = [issue.message for issue in setup_issues(profile, [profile], None)]
            self.assertIn("Choose a local OBS scene source.", issues)
            self.assertIn("Original clip length was 5 minutes. Choose OBS save replay and set the duration in OBS.",
                          issues)
            self.assertIn("Choose OBS save scene screenshot to capture the active OBS program scene.", issues)
            self.assertIn("Original Game Capture scene 10. Choose a local OBS scene and an optional return scene.", issues)
            self.assertIn("Choose OBS toggle recording to use the recording output configured in OBS.", issues)
            self.assertIn("Choose OBS toggle streaming to use the stream destination configured in OBS.", issues)
            self.assertIn("Choose OBS toggle input mute and select your commentary microphone.", issues)

    def test_preserves_saved_obs_targets_for_explicit_local_setup(self):
        collection = {"sceneCollectionName": "Shows", "sceneName": "Studio"}
        overlay = {**collection, "sourceName": "Overlay", "sourceIdStr": "legacy-42"}
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "Original.iic"
            path.write_bytes(layout_file({
                "keyMap_0": key(0, "KAT_OBS_SECLECT_SCENE", {**collection, "sourceName": ""}),
                "keyMap_1": key(1, "KAT_OBS_TOGGLE_MIXER_AUDIO", {**collection, "sourceName": "Microphone"}),
                "keyMap_2": key(2, "KAT_OBS_TOGGLE_SOURCE", overlay),
                "keyMap_3": key(3, "KAT_OBS_TOGGLE_SOURCE", {"sceneName": "\0", "sourceName": 42}),
            }, key_count=4))
            profile, = read_profiles(path, path.parent / "images")
            scene, mute, source, blank = (profile.page.keys[f"{index},0"] for index in range(4))
            self.assertEqual([binding.value for binding in (scene, mute, source, blank)], [""] * 4)
            self.assertEqual(scene.settings, {"classic_obs": collection})
            self.assertEqual(mute.settings, {"classic_obs": {**collection, "sourceName": "Microphone"}})
            self.assertEqual(source.settings, {"classic_obs": overlay})
            self.assertEqual(blank.settings, {"classic_obs": {}})
            self.assertIsNone(ClassicObsTarget.from_binding(blank))
            self.assertEqual(ClassicObsTarget.from_binding(source), ClassicObsTarget("obs_source", "Shows", "Studio", "Overlay"))
            issues = [issue.message for issue in setup_issues(profile, [profile], None)]
            self.assertTrue(any("Shows · Studio · Overlay" in message for message in issues), issues)

    def test_original_obs_appearances_preserve_the_saved_face_and_both_images_in_a_backup(self):
        def face(title, tint, alignment):
            data = io.BytesIO()
            Image.new("RGB", (72, 72), tint).save(data, format="PNG")
            return {"text": title, "textAlign": alignment, "userImg": (65, b"\0\0\0\1" + data.getvalue())}

        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / "OBS.iic"
            original = key(0, "KAT_OBS_TOGGLE_SOURCE", face=face(" Hidden ", "#123456", 68))
            original["keyRenderMap_0"] = face("Visible", "#765432", 36)
            single = key(1, "KAT_OBS_SECLECT_SCENE", face={"text": "Only face"})
            del single["keyRenderMap_0"]
            source.write_bytes(layout_file({"keyMap_0": original, "keyMap_1": single}, key_count=2))
            profile, = read_profiles(source, root / "images")
            workspace = Workspace(profiles=[profile])
            backup = root / "OBS.streamlux"
            export_backup(backup, workspace, root / "images")
            restored, images = read_backup(backup)
            binding = restored.profile.page.keys["0,0"]
            self.assertEqual((binding.title, binding.plugin_initial_state), (" Hidden ", 1))
            off, on = binding.plugin_face(1), binding.plugin_face(0)
            self.assertEqual((off.title_style.position, on.title_style.position), ("bottom", "top"))
            self.assertEqual(on.title, "Visible")
            self.assertNotEqual(off.image, on.image)
            self.assertEqual({off.image, on.image}, set(images))
            simple = restored.profile.page.keys["1,0"]
            self.assertEqual(simple.title, "Only face")
            self.assertIsNone(simple.plugin_alternate)

    def test_original_game_capture_appearances_wait_for_reassignment(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / "Game Capture.iic"
            entries = {}
            actions = ("RECORDING", "STREAMING", "LIVE_COMMENTARY")
            for index, suffix in enumerate(actions):
                record = key(index, f"KAT_GAME_CAPTURE_TOGGLE_{suffix}", face={"text": "Idle"})
                record["keyRenderMap_0"] = {"text": suffix.title()}
                entries[f"keyMap_{index}"] = record
            source.write_bytes(layout_file(entries, key_count=len(actions)))
            profile, = read_profiles(source, root / "images")
            restored = Workspace.from_data(Workspace(profiles=[profile]).to_data()).profile
            for index, suffix in enumerate(actions):
                binding = restored.page.keys[f"{index},0"]
                self.assertEqual((binding.kind, binding.value), ("unavailable", f"KAT_GAME_CAPTURE_TOGGLE_{suffix}"))
                self.assertEqual(binding.plugin_initial_state, 1)
                self.assertEqual([binding.plugin_face(state).title for state in (0, 1)], [suffix.title(), "Idle"])

    def test_imports_both_original_macro_lists_and_uses_the_selected_one_for_playback(self):
        events = ((0x01000021, 0xA3, True), (0x0100003C, 0x7C, True), (0x0100003C, 0x7C, False),
                  (0x0100003D, 0x7D, True), (0x0100003D, 0x7D, False), (0x01000021, 0xA3, False))
        alternate = ((77, 77, True), (77, 77, False))

        def action_map(items):
            return {"MarcoKeyItemCnt": len(items), **{
                f"MarcoKeyItem_{index}": {"qtKeyCode": qt, "nativeKeyCode": vk, "isPress": down}
                for index, (qt, vk, down) in enumerate(items)
            }}

        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "Macro.iic"
            original = key(8, "KAT_MACROKEY", action_map(events), face={"text": "Two shortcuts"})
            original["keyActionMap_0"] = action_map(alternate)
            incomplete = key(9, "KAT_MACROKEY", {"MarcoKeyItemCnt": 2})
            invalid_alternate = {**original, "keyIdx": 10, "keyActionMap_0": {"MarcoKeyItemCnt": 2}}
            folder = key(0, "KAT_FOLDER", {"childMap_0": {**original, "keyIdx": 14}}, face={"text": "Tools"})
            path.write_bytes(layout_file({"keyMap_0": original, "keyMap_1": incomplete,
                                          "keyMap_2": invalid_alternate, "keyMap_3": folder}, key_count=4))
            profile, = read_profiles(path)
            sources = list(classic_macro_sources(path))
        restored = Workspace.from_data(Workspace(profiles=[profile]).to_data()).profile
        binding = restored.page.keys["3,1"]
        self.assertEqual((binding.kind, binding.title), ("key_macro", "Two shortcuts"))
        self.assertEqual(binding.settings["macro_events"], [
            ["Control_R", True], ["F13", True], ["F13", False], ["F14", True], ["F14", False], ["Control_R", False],
        ])
        self.assertEqual(binding.settings["macro_alternate_events"], [["m", True], ["m", False]])
        self.assertEqual(binding.settings["macro_original_slot"], 1)
        self.assertEqual(restored.page.keys["4,1"].kind, "unavailable")
        self.assertEqual(restored.page.keys["0,2"].settings, {"macro_events": binding.settings["macro_events"]})
        self.assertEqual(sources, [
            ("Home · Key 9 · Two shortcuts · List 1", binding.settings["macro_alternate_events"]),
            ("Home · Key 9 · Two shortcuts · List 2 (selected)", binding.settings["macro_events"]),
            ("Home · Key 11 · Two shortcuts · Saved list", binding.settings["macro_events"]),
            ("Home › Tools · Key 15 · Two shortcuts · List 1", binding.settings["macro_alternate_events"]),
            ("Home › Tools · Key 15 · Two shortcuts · List 2 (selected)", binding.settings["macro_events"]),
        ])

    def test_legacy_obs_aliases_keep_targets_and_appearances_for_explicit_reassignment(self):
        settings = {"sceneCollectionName": "Show", "sceneName": "Studio", "sourceName": "Fixture", "sourceIdStr": "3"}
        aliases = ("KAT_OBS_TOGGLE_MIC", "KAT_OBS_TOGGLE_AUDIO", "KAT_OBS_TOGGLE_IMAGE")
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "Legacy OBS.iic"
            path.write_bytes(layout_file({
                f"keyMap_{i}": key(i, alias, settings, face={"text": "Disabled"})
                for i, alias in enumerate(aliases)
            }, key_count=3))
            profile, = read_profiles(path)
        restored = Workspace.from_data(Workspace(profiles=[profile]).to_data()).profile
        for address, alias in zip(("0,0", "1,0", "2,0"), aliases, strict=True):
            binding = restored.page.keys[address]
            self.assertEqual((binding.kind, binding.value), ("unavailable", alias))
            self.assertEqual(binding.settings, {"classic_obs": settings})
            self.assertEqual((binding.plugin_face(0).title, binding.plugin_face(1).title), ("Other face", "Disabled"))
        issues = list(setup_issues(restored, [restored], None))
        self.assertTrue(all("Show · Studio · Fixture" in issue.message for issue in issues))
        self.assertEqual(len(issues), 3)

    def test_rejects_bad_checksum_invalid_version_duplicate_keys_and_invalid_image(self):
        keys = {"keyMap_0": key(0, "KAT_OBS_SECLECT_SCENE")}
        valid = layout_file(keys)
        cases = (
            (valid[:-1], "truncated"),
            (valid.replace(qt_text("Other face"), qt_text("Other care")), "checksum does not match"),
            (layout_file(keys, version="1.0.0.709"), "1.0.0.708"),
            (layout_file(keys, key_count=16), "invalid key count"),
            (layout_file(keys, key_count=True), "invalid key count"),
            (layout_file(keys, key_count=0), "more key records than declared"),
            (layout_file({**keys, "keyMap_1": key(0, "KAT_OPEN_WEBSITE")}), "duplicate key positions"),
            (layout_file({"keyMap_0": key(0, "KAT_OBS_SECLECT_SCENE",
                                         face={"userImg": (65, b"\0\0\0\1not-png!")})}), "unsupported embedded image"),
        )
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for data, error in cases:
                with self.subTest(error=error):
                    path = root / "bad.iic"
                    path.write_bytes(data)
                    images = root / "images"
                    with self.assertRaisesRegex(ValueError, error):
                        read_profiles(path, images)
                    self.assertFalse(images.exists())

    def test_imports_tipeee_scene_elements_with_unsigned_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "Scene element.iic"
            path.write_bytes(layout_file({
                "keyMap_0": key(0, "KAT_TIPEEE_STREAM_TOGGLE_SCENE_ELEMENT", {
                    "sceneId": (3, struct.pack(">I", 34)),
                    "sourceId": (3, struct.pack(">I", 0xffffffff)),
                    "accountId": "foreign-account",
                }, face={"text": "Game overlay"}),
                "keyMap_1": key(1, "KAT_GAME_CAPTURE_TOGGLE_RECORDING", {"actionIdx": 0}),
            }))
            profile, = read_profiles(path, root / "images")
            element = profile.page.keys["0,0"]
            self.assertEqual((element.kind, element.title, element.value),
                             ("unavailable", "Game overlay", "KAT_TIPEEE_STREAM_TOGGLE_SCENE_ELEMENT"))
            self.assertEqual(element.settings, {"sceneId": 34, "sourceId": 0xffffffff})
            self.assertEqual(profile.page.keys["1,0"].title, "Record")
            issues = [issue.message for issue in setup_issues(profile, [profile], None)]
            self.assertIn("Original TipeeeStream scene 34, element 4294967295. "
                          "Assign a scene element from your TipeeeStream account.", issues)

    def test_imports_twitch_message_and_positive_slow_face_without_arming_keys(self):
        slow = key(1, "KAT_TWITCH_SLOW_CHAT", {"slowSec": 0, "accountId": "foreign-account"},
                   face={"text": "No delay"})
        slow["keyActionMap_0"] = {"slowSec": 12, "accountId": "foreign-account"}
        slow["keyRenderMap_0"] = {"text": "Slow mode"}
        subscribers = key(2, "KAT_TWITCH_CTRL_SUBSCRIBER_MODE", {"turnOnSubscriberMode": False},
                          face={"text": "All chatters"})
        subscribers["keyRenderMap_0"] = {"text": "Subscribers only"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "Twitch chat.iic"
            path.write_bytes(layout_file({
                "keyMap_0": key(0, "KAT_TWITCH_POST_CHAT_MSG", {"msg": "  A configured message å  ",
                                                             "accountId": "foreign-account"}),
                "keyMap_1": slow,
                "keyMap_2": subscribers,
            }))
            profile, = read_profiles(path, root / "images")
            keys = profile.page.keys
            self.assertEqual([keys[f"{index},0"].kind for index in range(3)], ["unavailable"] * 3)
            self.assertEqual(keys["0,0"].settings, {"msg": "  A configured message å  "})
            self.assertEqual(keys["1,0"].settings, {"slowSec": 12})
            self.assertEqual(keys["2,0"].settings, {})
            saved = Store(root / "workspace.json")
            saved.save(Workspace(profiles=[profile]))
            keys = saved.load().profile.page.keys
            for address, titles in (("1,0", ("Slow mode", "No delay")), ("2,0", ("Subscribers only", "All chatters"))):
                binding = keys[address]
                self.assertEqual(binding.plugin_initial_state, 1)
                self.assertEqual(tuple(binding.plugin_face(state).title for state in (0, 1)), titles)
            self.assertEqual(len(list(setup_issues(profile, [profile], None))), 3)

    def test_imports_the_tweet_draft_for_reassignment_without_the_original_account(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "Twitter.iic"
            message = "  Live now! å\nhttps://example.test/?q=deck&show=1  "
            path.write_bytes(layout_file({
                "keyMap_0": key(5, "KAT_POST_TWEET", {"msg": message, "accountId": "foreign-account"},
                                face={"text": "Going live"}),
            }))
            profile, = read_profiles(path, root / "images")
            tweet = profile.page.keys["0,1"]
            self.assertEqual((tweet.kind, tweet.value, tweet.title), ("unavailable", "KAT_POST_TWEET", "Going live"))
            self.assertEqual(tweet.settings, {"msg": message})
            issue, = setup_issues(profile, [profile], None)
            self.assertIn("Compose post on X", issue.message)

    def test_imports_all_monitor_indices_and_preserves_a_clock_with_seconds(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "Monitor.iic"
            path.write_bytes(layout_file({
                f"keyMap_{index}": key(index, "KAT_MONITOR", {"actionIdx": option} if option is not None else {})
                for index, option in enumerate((0, 1, 2, 3, 4, True, None))
            }))
            profile, = read_profiles(path, root / "images")
            keys = profile.page.keys
            self.assertEqual([keys[f"{index},0"].kind for index in range(5)],
                             ["system_cpu", "system_memory", "system_network", "clock", "unavailable"])
            self.assertEqual(keys["0,1"].kind, "unavailable")
            self.assertEqual(keys["1,1"].kind, "system_cpu")
            time = datetime(2026, 12, 14, 11, 6, 8, tzinfo=UTC)
            self.assertEqual(clock_reading(keys["3,0"], time).text, time.astimezone().strftime("%H:%M:%S"))

    def test_imports_exact_paste_text_and_exports_a_modern_windows_text_key(self):
        message = "  Live now · åäö\nSecond line · 漢字 🎛️  "
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Paste String.iic"
            source.write_bytes(layout_file({
                "keyMap_0": key(7, "KAT_PAST_STRING", {"msg": message}, face={"text": "Status template"}),
            }, key_count=1))
            store = Store(root / "workspace.json")
            profile, = read_profiles(source, store.images)
            expected = ("paste_text", message, "Status template")
            paste = profile.page.keys["2,1"]
            self.assertEqual((paste.kind, paste.value, paste.title), expected)
            self.assertFalse(paste.settings.get("send_enter"))
            self.assertFalse(list(setup_issues(profile, [profile], None)))

            exported = root / "Windows.streamDeckProfile"
            prepare_elgato_profile(store, profile, "Stream Deck (2017)").save(exported)
            windows, = read_profiles(exported, store.images)
            text = windows.page.keys["2,1"]
            self.assertEqual((text.kind, text.value, text.title), expected)
            self.assertFalse(text.settings["send_enter"])

    def test_imports_an_empty_original_key_map(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Empty.iic"
            source.write_bytes(layout_file({}, key_count=0))
            profile, = read_profiles(source, root / "images")
            self.assertEqual(profile.source_model, "20GAA9901")
            self.assertEqual(profile.page.keys, {})

    def test_imported_paste_setup_reports_empty_oversize_or_invalid_text(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Paste setup.iic"
            long_message = "Å" * (PASTE_LIMIT // 2 + 1)
            maximum = "a" * PASTE_LIMIT
            source.write_bytes(layout_file({
                "keyMap_0": key(0, "KAT_PAST_STRING"),
                "keyMap_1": key(1, "KAT_PAST_STRING", {"msg": "Broken\x00text"}),
                "keyMap_2": key(2, "KAT_PAST_STRING", {"msg": 9}),
                "keyMap_3": key(3, "KAT_PAST_STRING", {"msg": long_message}),
                "keyMap_4": key(4, "KAT_PAST_STRING", {"msg": maximum}),
            }))
            profile, = read_profiles(source, root / "images")
            keys = profile.page.keys
            self.assertEqual((keys["0,0"].kind, keys["0,0"].value), ("paste_text", ""))
            self.assertEqual([keys[f"{index},0"].kind for index in (1, 2)], ["unavailable", "unavailable"])
            self.assertEqual(keys["3,0"].value, long_message)
            self.assertEqual(keys["4,0"].value, maximum)
            issues = {issue.address: issue.message for issue in setup_issues(profile, [profile], None)}
            self.assertEqual(issues, {
                "0,0": "Enter text to paste.",
                "1,0": "Choose Paste text and enter the text for this key.",
                "2,0": "Choose Paste text and enter the text for this key.",
                "3,0": "Text to paste is limited to 256 KiB.",
            })
