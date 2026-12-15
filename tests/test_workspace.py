import json
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path

from PIL import Image

from streamlux.backup import export_backup, read_backup, restore_backup
from streamlux.importer import store_image
from streamlux.model import (
    Binding,
    DialStack,
    KeyAppearance,
    Page,
    PanelSettings,
    PreviewGrid,
    Profile,
    Store,
    VirtualPanel,
    Workspace,
)
from streamlux.resource_assets import store_resource
from streamlux.screensaver import Screensaver, store_artwork
from streamlux.sound_assets import store_sound
from streamlux.volume_controller import (
    ELGATO_MANUAL_VOLUME,
    ELGATO_VOLUME_ACTION,
    VOLUME_AUTO,
    VOLUME_MANUAL,
    VOLUME_OUTPUT,
    VOLUME_PLUGIN,
)


class HistoryTests(unittest.TestCase):
    def test_upgrades_saved_volume_keys_and_preserves_plugin_only_contexts(self):
        workspace = Workspace()
        auto = Binding("plugin", "My mixer", VOLUME_AUTO, show_title=False,
                       plugin_source={"UUID": VOLUME_PLUGIN, "Version": "2.0.0.25"})
        manual = Binding("plugin", "Lower system volume", VOLUME_MANUAL, settings={
            "controller": "Keypad", "application": {"executableFile": "System"},
            "volumeChange": "adjust", "volumeStep": "-3",
        })
        page = workspace.profile.page
        page.keys.update({"0,0": auto, "1,0": manual, "2,0": Binding("sequence", steps=[auto]),
                          "3,0": Binding("plugin", value=VOLUME_AUTO, settings={"unrecognized": True}),
                          "4,0": Binding("plugin", value=VOLUME_AUTO, plugin_alternate=KeyAppearance("Other"))})
        workspace.profile.pinned.keys["0,0"] = auto
        page.dials["0:ccw"] = Binding("plugin", manual.title, VOLUME_MANUAL, settings=manual.settings,
                                      dial_keypad=True)
        page.dials["1:press"] = Binding("plugin", auto.title, VOLUME_AUTO, dial_keypad=True)
        page.infobar = auto

        loaded = Workspace.from_data(workspace.to_data()).profile
        mixer = loaded.page.keys["0,0"]
        self.assertEqual((mixer.kind, mixer.title, mixer.show_title), ("audio_mixer", "My mixer", False))
        self.assertEqual(mixer.plugin_source, auto.plugin_source)
        self.assertIs(mixer.settings["mixer_include_system"], True)
        self.assertEqual(loaded.pinned.keys["0,0"], mixer)
        key = loaded.page.keys["1,0"]
        self.assertEqual((key.kind, key.value, key.settings[ELGATO_MANUAL_VOLUME]), ("audio_device", "-3", manual.settings))
        self.assertEqual(loaded.page.dials["0:ccw"].value, "3")
        self.assertFalse(loaded.page.dials["0:ccw"].dial_keypad)
        self.assertEqual(loaded.page.dials["1:press"].kind, "plugin")
        self.assertEqual(loaded.page.keys["2,0"].steps[0], auto)
        self.assertEqual(loaded.page.keys["3,0"], page.keys["3,0"])
        self.assertEqual(loaded.page.keys["4,0"], page.keys["4,0"])
        self.assertEqual(loaded.page.infobar, auto)

    def test_upgrades_saved_device_volume_presets_and_dial_turns(self):
        workspace = Workspace()
        page = workspace.profile.page
        owner = {"UUID": VOLUME_PLUGIN, "Name": "Volume Controller", "Version": "2.0.0.25"}

        def action(title, operation, *, keypad=False, **settings):
            return Binding("plugin", title, VOLUME_OUTPUT,
                           settings={"action": operation, "deviceId": "default", **settings},
                           show_title=False, plugin_source=owner, dial_keypad=keypad)

        keypad = action("Reset", "set", volume="50")
        clockwise = action("Raise", "adjust", keypad=True, volumeStep="9")
        counterclockwise = action("Lower", "adjust", keypad=True, volumeStep="-9")
        preset = action("Night", "set", keypad=True, volume="45", deviceId="Windows output", friendlyName="Monitor")
        page.keys["0,0"] = keypad
        page.keys["1,0"] = Binding("sequence", steps=[keypad])
        page.keys["2,0"] = action("Original plugin setting", "adjust", volumeStep="0")
        page.dials.update({"0:cw": clockwise, "0:ccw": counterclockwise, "0:press": preset,
                           "1:press": action("SDK encoder", "adjust", volumeStep="7")})
        page.dial_stacks["2"] = DialStack([{"cw": clockwise, "ccw": counterclockwise, "press": preset}])

        data = Workspace.from_data(workspace.to_data()).to_data()
        restored = Workspace.from_data(data)
        self.assertEqual(restored.to_data(), data)
        dial = restored.profile.page
        self.assertEqual((dial.keys["0,0"].kind, dial.keys["0,0"].value), ("audio_device", "50"))
        self.assertEqual(dial.keys["1,0"].steps[0], keypad)
        self.assertEqual(dial.keys["2,0"], page.keys["2,0"])
        self.assertEqual(dial.dials["1:press"], page.dials["1:press"])
        self.assertNotIn("1:ccw", dial.dials)
        for mode, value, operation in (("cw", "9", "adjust"), ("ccw", "9", "adjust"), ("press", "45", "set")):
            binding = dial.dials[f"0:{mode}"]
            self.assertEqual((binding.kind, binding.value), ("audio_device", value))
            self.assertEqual(binding.settings["audio_operation"], operation)
            self.assertEqual(binding.settings[ELGATO_VOLUME_ACTION], VOLUME_OUTPUT)
            self.assertEqual(binding.plugin_source, owner)
            self.assertFalse(binding.dial_keypad)
            self.assertFalse(binding.show_title)
            self.assertEqual(dial.dial_stacks["2"].active[mode], binding)
        self.assertEqual(dial.dials["0:ccw"].settings["volumeStep"], "9")
        self.assertEqual(dial.dials["0:press"].settings["deviceId"], "Windows output")
        self.assertEqual(dial.dials["0:press"].settings["friendlyName"], "Monitor")
        self.assertTrue(dial.dials["0:press"].settings["audio_reassign"])

    def test_upgrades_saved_manual_encoders_without_overriding_dial_turns(self):
        workspace = Workspace()
        page = workspace.profile.page
        original = Binding("plugin", "Player", VOLUME_MANUAL, settings={
            "controller": "Encoder", "application": {"executableFile": r"C:\Apps\Player.exe"}, "volumeStep": "7",
        })
        page.dials.update({"0:press": original, "1:press": original, "1:cw": Binding("hotkey", value="Ctrl+A")})
        page.dial_stacks["2"] = DialStack([{"press": original}, {"press": Binding("mute")}], selected=1)
        page.dial_stacks["3"] = DialStack([{"press": original}], wheel=True)

        data = Workspace.from_data(workspace.to_data()).to_data()
        loaded = Workspace.from_data(data)
        self.assertEqual(loaded.to_data(), data)
        dial = loaded.profile.page
        levels = [dial.dial_binding(0, mode) for mode in ("cw", "ccw", "press")]
        self.assertEqual([item.kind for item in levels], ["audio_app"] * 3)
        self.assertEqual([item.value for item in levels], ["7", "7", ""])
        self.assertEqual([item.settings["audio_operation"] for item in levels], ["adjust", "adjust", "toggle"])
        self.assertEqual([item.settings["audio_target"] for item in levels], [""] * 3)
        self.assertEqual([item.settings[ELGATO_MANUAL_VOLUME] for item in levels], [original.settings] * 3)
        self.assertEqual(dial.dials["1:press"], original)
        self.assertEqual(dial.dials["1:cw"].value, "Ctrl+A")
        self.assertNotIn("1:ccw", dial.dials)
        self.assertEqual(dial.dial_stacks["2"].layers[0], dict(zip(("cw", "ccw", "press"), levels)))
        self.assertEqual(dial.dial_stacks["2"].selected, 1)
        self.assertEqual(dial.dial_stacks["3"].active, {"press": original})

    def test_workspace_defaults_legacy_and_invalid_panel_appearance(self):
        data = Workspace().to_data()
        del data["panel_opacity"], data["panel_frame_color"]
        loaded = Workspace.from_data(data)
        self.assertEqual((loaded.panel_opacity, loaded.panel_frame_color), (100, ""))
        for value in (True, 39, 101, "70"):
            loaded = Workspace.from_data(dict(data, panel_opacity=value, panel_frame_color="#0f0; color:red"))
            self.assertEqual((loaded.panel_opacity, loaded.panel_frame_color), (100, ""))
        loaded = Workspace.from_data(dict(data, panel_opacity=40, panel_frame_color="#51B4E2"))
        self.assertEqual((loaded.panel_opacity, loaded.panel_frame_color), (40, "#51b4e2"))

    def test_edit_history_keeps_the_other_decks_current_profile_and_page(self):
        studio, travel = Profile("Studio"), Profile("Travel")
        controls = Page("During playback")
        travel.pages.append(controls)
        workspace = Workspace(profiles=[studio, travel], preferred_deck="streamlux-" + "0" * 32)
        before = workspace.snapshot()
        studio.page.keys["0,0"] = Binding("mute")
        workspace.record("configure studio", before)

        workspace.preferred_deck = "streamlux-" + "1" * 32
        workspace.profile_id = travel.id
        travel.page_id = controls.id
        self.assertEqual(workspace.move_history(revert=True), "configure studio")
        self.assertEqual(workspace.profile.id, travel.id)
        self.assertEqual(workspace.profile.page.id, controls.id)
        self.assertEqual(workspace.profiles[0].page.keys, {})
        self.assertEqual(workspace.move_history(revert=False), "configure studio")
        self.assertEqual(workspace.profile.id, travel.id)
        self.assertEqual(workspace.profile.page.id, controls.id)
        self.assertEqual(workspace.profiles[0].page.keys["0,0"].kind, "mute")

    def test_undo_redo_survive_reload_and_new_edit_replaces_redo(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "workspace.json")
            workspace = Workspace()
            legacy = workspace.to_data()
            for key in ("deck_idle_minutes", "deck_assignments", "preferred_deck", "screensaver"):
                del legacy[key]
            store.path.write_text(json.dumps(legacy))
            self.assertEqual(store.load().deck_idle_minutes, 0)
            self.assertEqual(store.load().deck_assignments, {})
            self.assertIsNone(store.load().preferred_deck)
            self.assertEqual(store.load().screensaver, Screensaver())
            before = workspace.snapshot()
            workspace.profile.page.keys["0,0"] = Binding("url", "Docs", "https://example.org")
            workspace.record("edit binding", before)
            store.save(workspace)
            restored = store.load()
            self.assertEqual(restored.move_history(revert=True), "edit binding")
            self.assertEqual(restored.profile.page.keys, {})
            store.save(restored)
            restored = store.load()
            self.assertEqual(restored.move_history(revert=False), "edit binding")
            self.assertEqual(restored.profile.page.keys["0,0"].title, "Docs")
            restored.move_history(revert=True)
            edit = restored.snapshot()
            restored.profile.page.keys["0,0"] = Binding("mute")
            restored.record("replace binding", edit)
            self.assertFalse(restored.redo)


class BackupTests(unittest.TestCase):
    def test_workspace_backup_and_recovery_include_media_used_only_by_undo_and_redo(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = Store(base / "original" / "workspace.json")
            workspace = Workspace(panel_key_size="large", panel_hide_empty_keys=True, panel_hide_after_action=True,
                                  panel_dock="top-right", panel_display="HDMI-A-1", panel_hide_on_leave=True,
                                  panel_opacity=73, panel_frame_color="#e64895")
            workspace.profile.preview_grid = PreviewGrid(5, 6)
            workspace.virtual_panels["streamlux-panel-" + "a" * 32] = VirtualPanel(
                "Production", workspace.profile.id, workspace.profile.page.id, 65,
                PanelSettings(panel_dock="top-left", panel_opacity=73, panel_frame_color="#e64895"))
            image = BytesIO()
            Image.new("RGB", (4, 4), "red").save(image, format="PNG")
            picture = store_image(store.images, image.getvalue())
            sound = store_sound(store.sounds, b"History audio fixture", ".wav")
            attached = store_resource(store.resources, "preset.json", b'{"value":6}')

            keys = workspace.profile.page.keys
            keys["0,0"] = Binding("plugin", image=picture, value="fake.test.preset",
                                  resources={"preset": attached})
            before = workspace.snapshot()
            del keys["0,0"]
            workspace.record("Remove artwork", before)
            before = workspace.snapshot()
            keys["0,0"] = Binding("sound", settings={"sound_asset": sound})
            workspace.record("Add audio", before)
            self.assertEqual(workspace.move_history(revert=True), "Add audio")
            self.assertEqual(workspace.profile.page.keys, {})

            path = base / "history.streamlux"
            export_backup(path, workspace, store.images, include_history=True)
            target = Store(base / "new" / "workspace.json")
            restored, _ = restore_backup(path, target, Workspace())
            self.assertEqual(restored, workspace)
            self.assertEqual(target.load(), restored)
            self.assertEqual((target.images / picture).read_bytes(), (store.images / picture).read_bytes())
            self.assertEqual((target.sounds / sound).read_bytes(), b"History audio fixture")
            self.assertEqual((target.resources / attached).read_bytes(), b'{"value":6}')
            self.assertEqual(restored.move_history(revert=True), "Remove artwork")
            self.assertEqual(restored.profile.page.keys["0,0"].image, picture)
            self.assertEqual(restored.profile.page.keys["0,0"].resources, {"preset": attached})
            self.assertEqual(restored.move_history(revert=False), "Remove artwork")
            self.assertEqual(restored.move_history(revert=False), "Add audio")
            self.assertEqual(restored.profile.page.keys["0,0"].settings["sound_asset"], sound)

            replacement = base / "replacement.streamlux"
            export_backup(replacement, Workspace(), target.images)
            old = target.load()
            _, recovery = restore_backup(replacement, target, old)
            historical, media = read_backup(recovery)
            self.assertEqual(historical, old)
            self.assertEqual(set(media), {picture, sound, attached})

    def test_malformed_backup_history_cannot_replace_the_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = Store(base / "workspace.json")
            old = Workspace()
            target.save(old)
            contents = old.to_data()
            contents["undo"] = [{"label": "Broken old page",
                                 "state": {"profiles": [], "profile_id": ""}}]
            bad = base / "invalid.streamlux"
            with zipfile.ZipFile(bad, "w") as archive:
                archive.writestr("workspace.json",
                                 json.dumps({"format": "streamlux-workspace", "includes_history": True,
                                             "workspace": contents}))
            with self.assertRaisesRegex(ValueError, "profiles with unique identifiers"):
                restore_backup(bad, target, old)
            self.assertEqual(target.load(), old)
            self.assertFalse((base / "backups").exists())

    def test_recovery_can_preserve_current_state_when_history_media_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = Store(base / "workspace.json")
            old = Workspace()
            old.profile.page.keys["0,0"] = Binding("mute", image=f"{'0' * 64}.png")
            before = old.snapshot()
            del old.profile.page.keys["0,0"]
            old.record("Remove missing artwork", before)
            store.save(old)
            incoming = base / "backup.streamlux"
            intended = Workspace(brightness=20)
            export_backup(incoming, intended, store.images)
            warnings = []
            _, recovery = restore_backup(incoming, store, old, recovery_warning=warnings.append)
            previous, _ = read_backup(recovery)
            self.assertEqual(previous.to_data(include_history=False), old.to_data(include_history=False))
            self.assertEqual(previous.undo, [])
            self.assertEqual(store.load(), intended)
            self.assertEqual(len(warnings), 1)

    def test_round_trip_and_recovery_before_replacing_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = Store(base / "original" / "workspace.json")
            target = Store(base / "new" / "workspace.json")
            source = Workspace(brightness=28, deck_idle_minutes=15)
            source.profile.name = "Source"
            source.profile.source_model = "20GBX9901"
            source.profile.preview_model = "Stream Deck Mini"
            image = BytesIO()
            Image.new("RGB", (4, 4), "red").save(image, format="PNG")
            name = store_image(store.images, image.getvalue())
            source.profile.page.keys["0,0"] = Binding(
                "sequence", "Sequence", image=name, steps=[Binding("delay", value="500")])
            icon = BytesIO()
            Image.new("RGBA", (16, 8), "cyan").save(icon, format="PNG")
            source.profile.page.icon = store_image(store.images, icon.getvalue())
            sound = store_sound(store.sounds, b"Audio asset fixture", ".wav")
            source.profile.page.keys["0,0"].steps.append(Binding("sound", settings={"sound_asset": sound}))
            animation = BytesIO()
            Image.new("RGB", (20, 10), "red").save(
                animation, format="GIF", save_all=True, append_images=[Image.new("RGB", (20, 10), "blue")],
                duration=[40, 250],
            )
            artwork, decoded = store_artwork(store.screensavers, animation.getvalue())
            source.screensaver = Screensaver(artwork, "fit", 24, on_lock=True)
            self.assertEqual(decoded.sample(0)[0].getpixel((0, 0)), (255, 0, 0))
            self.assertEqual(decoded.sample(125)[0].getpixel((0, 0)), (0, 0, 255))
            self.assertEqual(decoded.sample(375)[0].getpixel((0, 0)), (255, 0, 0))
            source.plugin_settings["local.plugin"] = {"saved": True}
            before = source.snapshot()
            source.profile.page.keys["0,1"] = Binding("mute")
            source.record("add action", before)
            path = base / "portable.streamlux"
            export_backup(path, source, store.images)
            old = Workspace()
            old.profile.name = "Old"
            target.save(old)
            result, recovery = restore_backup(path, target, old)
            self.assertEqual(read_backup(recovery)[0].profile.name, "Old")
            self.assertEqual(target.load(), result)
            self.assertEqual(result.profile.source_model, "20GBX9901")
            self.assertEqual(result.profile.preview_model, "Stream Deck Mini")
            self.assertEqual(result.profile.page.keys["0,0"].steps[0].value, "500")
            self.assertEqual((target.images / name).read_bytes(), (store.images / name).read_bytes())
            self.assertEqual(result.profile.page.icon, source.profile.page.icon)
            self.assertEqual((target.images / result.profile.page.icon).read_bytes(), icon.getvalue())
            self.assertEqual((target.sounds / sound).read_bytes(), (store.sounds / sound).read_bytes())
            self.assertEqual((target.screensavers / artwork).read_bytes(), animation.getvalue())
            self.assertEqual(result.screensaver, source.screensaver)
            self.assertEqual(result.plugin_settings, source.plugin_settings)
            self.assertEqual(result.deck_idle_minutes, 15)
            self.assertEqual(result.undo, [])

    def test_invalid_archive_preserves_current_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = Store(base / "workspace.json")
            old = Workspace(brightness=30)
            target.save(old)
            bad = base / "invalid.streamlux"
            export_backup(bad, old, target.images)
            with zipfile.ZipFile(bad, "a") as archive:
                archive.writestr("../outside", "invalid")
            with self.assertRaises(ValueError):
                restore_backup(bad, target, old)
            self.assertFalse((base / "backups").exists())
            self.assertEqual(target.load(), old)

    def test_backup_with_an_invalid_page_name_cannot_replace_the_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = Store(base / "workspace.json")
            old = Workspace()
            store.save(old)
            workspace = old.to_data()
            workspace["profiles"][0]["pages"][0]["name"] = ["invalid"]
            path = base / "invalid.streamlux"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("workspace.json",
                                 json.dumps({"format": "streamlux-workspace", "workspace": workspace}))
            with self.assertRaisesRegex(ValueError, "Invalid page"):
                restore_backup(path, store, old)
            self.assertEqual(store.load(), old)
