import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from PIL import Image

from streamlux.home_assistant import matching_room
from streamlux.model import Binding, Page, Profile, Store, Workspace
from streamlux.native_rack import media_dial_controls
from streamlux.profile_setup import STREAMCONTROLLER_PAGE
from streamlux.streamcontroller_import import (
    append_streamcontroller_pages, is_streamcontroller_export, prepare_streamcontroller_import,
    save_streamcontroller_append,
)


def action(plugin, key, **settings):
    return {"id": f"com_jonasthim_{plugin}::{key}", "settings": settings}


def control(*actions, media=None):
    state = {"actions": list(actions)}
    if media:
        state["media"] = {"path": media}
    return {"states": {"0": state}}


class StreamControllerImportTest(unittest.TestCase):
    def test_export_all_rebuilds_native_pages_and_keeps_link_and_artwork(self):
        image = io.BytesIO()
        Image.new("RGB", (40, 40), "teal").save(image, format="PNG")
        home = {"keys": {
            "0x0": control(action("DeckNavigation", "GoToPage", page="/pages/Audio.json"), media="assets/home.png"),
            "1x0": control(action("SystemDeck", "LaunchApp", app="org.example.Player.desktop")),
            "2x0": control(action("ClaudeCodeDeck", "SessionKey", slot="3")),
            "3x0": control(action("HomeAssistantDeck", "RoomKey", area="card:living_room")),
            "4x0": control({"id": "other::Action"}),
        }, "dials": {"2": control(action("HomeAssistantDeck", "RoomDial"))},
            "touchscreens": {"sd-plus": control(action("HomeAssistantDeck", "RoomRack"))}}
        spotify = action("SpotifyDeck", "PlayPause")
        nav = {**action("DeckNavigation", "GoBack"), "event-assignments": {"Key Hold Start": "legacy"}}
        audio = {"keys": {"0x0": control(spotify, nav)}, "dials": {
            "0": control(action("SpotifyDeck", "SpotifyDial", role="vol")),
            "1": control(action("VolumeStreamDeckPlus", "MixerDial")),
            "2": control(action("SpotifyDeck", "SpotifyDial", role="seek")),
            "3": control(action("ClaudeCodeDeck", "SessionDial")),
        }, "touchscreens": {"sd-plus": control(action("VolumeStreamDeckPlus", "MixerRack"),
                                                action("SpotifyDeck", "SpotifyRack"),
                                                action("ClaudeCodeDeck", "SessionRack"))}}
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            path = work / "StreamController.zip"
            with ZipFile(path, "w") as archive:
                archive.writestr("manifest.json", json.dumps({"format": "streamcontroller-pages", "version": 1,
                                                              "pages": ["Audio", "Home"]}))
                archive.writestr("pages/Home.json", json.dumps(home))
                archive.writestr("pages/Audio.json", json.dumps(audio))
                archive.writestr("assets/home.png", image.getvalue())
            staging = Store(work / "staging.json")
            self.assertTrue(is_streamcontroller_export(path))
            profiles, _, notes = prepare_streamcontroller_import(path, staging, Workspace(), SimpleNamespace(actions={}))
            profile, = profiles
            default, mixer = profile.pages
            self.assertEqual(default.name, "Home")
            self.assertEqual(default.keys["0,0"].value, mixer.id)
            self.assertTrue((staging.images / default.keys["0,0"].image).is_file())
            self.assertEqual(default.keys["1,0"].settings, {"focus_existing": True})
            self.assertEqual(default.keys["2,0"].settings, {"claude_slot": 3, "claude_running_only": True})
            self.assertEqual(default.keys["3,0"].value, "card:living_room")
            self.assertEqual(default.dials["2:press"].kind, "ha_room_channel")
            self.assertEqual(default.dials["2:press"].value, "card:living_room")
            self.assertTrue(any("Room keys select" in message for message in notes))
            self.assertEqual(default.keys["4,0"].kind, "unavailable")
            self.assertEqual([step.kind for step in mixer.keys["0,0"].steps], ["play", "empty", "page_history"])
            visible = media_dial_controls(mixer)
            self.assertEqual(mixer.dials["0:press"].kind, "media_dial")
            self.assertEqual([visible.dials[f"0:{slot}"].kind for slot in ("ccw", "press", "cw")],
                             ["media_volume", "media_mute", "media_volume"])
            self.assertEqual(mixer.dials["0:press"].settings["media_dial_role"], "vol")
            self.assertEqual(visible.dials["2:press"].kind, "media_restart")
            self.assertEqual(mixer.dials["2:press"].settings["media_dial_role"], "seek")
            self.assertEqual(mixer.dials["1:press"].kind, "audio_mixer_channel")
            self.assertEqual(mixer.dials["3:press"].kind, "claude_session_channel")
            self.assertTrue(any("Choose a Linux action" in message for message in notes))
            staging.save(Workspace(profiles=profiles))
            self.assertEqual(staging.load().profile.pages, profile.pages)

    def test_auto_spotify_roles_follow_the_rack_on_a_sparse_combined_page(self):
        data = {"dials": {
            "3": control(action("SpotifyDeck", "SpotifyDial", role="auto")),
            "1": control(action("SpotifyDeck", "SpotifyDial")),
            "0": control(action("VolumeStreamDeckPlus", "MixerDial")),
            "6": control(action("SpotifyDeck", "SpotifyDial", role="mode")),
        }}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Mixed.json"
            path.write_text(json.dumps(data))
            profiles, _, _ = prepare_streamcontroller_import(path, Store(path.with_name("workspace.json")),
                                                             Workspace(), SimpleNamespace(actions={}))
            page = profiles[0].page
            visible = media_dial_controls(page)
            self.assertEqual(visible.dial_binding(0, "press").kind, "audio_mixer_channel")
            self.assertEqual(visible.dial_binding(1, "press").kind, "play")
            self.assertEqual(visible.dial_binding(3, "press").kind, "media_restart")
            self.assertEqual(visible.dial_binding(6, "press").kind, "media_shuffle")
            self.assertEqual(visible.dial_binding(3, "cw").settings,
                             {"media_player": "spotify", "media_direct": True})

    def test_dashboard_card_alias_requires_an_unambiguous_room(self):
        self.assertEqual(matching_room({"Living room": {}}, "card:living_room"), "Living room")
        self.assertIsNone(matching_room({"Living room": {}, "Living-room": {}}, "card:living_room"))

    def test_append_restores_links_in_both_directions_as_one_undoable_edit(self):
        source = Profile("Source", pages=[Page("Start", keys={
            "0,0": Binding("page", "Open lighting", settings={STREAMCONTROLLER_PAGE: "Lights"}),
        })])
        added = Profile("More", pages=[Page("Lights", keys={
            "0,0": Binding("page", "Return", settings={STREAMCONTROLLER_PAGE: "Start"}),
        })])
        workspace = Workspace(profiles=[source])
        merged, pages, repaired = append_streamcontroller_pages(source, added)
        self.assertEqual(repaired, 2)
        self.assertEqual(merged.pages[0].keys["0,0"], Binding("page", "Open lighting", pages[0].id))
        self.assertEqual(pages[0].keys["0,0"].value, source.page.id)
        self.assertEqual(source.page.keys["0,0"].value, "")
        self.assertEqual(added.page.keys["0,0"].value, "")
        with tempfile.TemporaryDirectory() as work:
            store = Store(Path(work) / "workspace.json")
            save_streamcontroller_append(store, workspace, merged)
            restored = store.load()
            self.assertEqual(restored.profile.pages, merged.pages)
            self.assertEqual(restored.move_history(revert=True), "append StreamController pages")
            self.assertEqual(restored.profile.pages, source.pages)

    def test_append_leaves_ambiguous_names_unresolved(self):
        source = Profile("Source", pages=[Page("Start", keys={
            "0,0": Binding("page", "Open lighting", settings={STREAMCONTROLLER_PAGE: "Lights"}),
        }), Page("Lights")])
        added = Profile("Import", pages=[Page("Lights")])
        merged, pages, repaired = append_streamcontroller_pages(source, added)
        self.assertEqual(repaired, 0)
        self.assertEqual(pages[0].name, "Lights (2)")
        self.assertEqual(merged.pages[0].keys["0,0"], source.pages[0].keys["0,0"])

    def test_automatic_page_backup_resolves_links_between_flat_json_members(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            path = work / "backup.zip"
            with ZipFile(path, "w") as archive:
                archive.writestr("Home.json", json.dumps({"keys": {
                    "0x0": control(action("DeckNavigation", "GoToPage", page="/pages/Audio.json")),
                }}))
                archive.writestr("Audio.json", json.dumps({"keys": {}}))
            self.assertTrue(is_streamcontroller_export(path))
            profiles, _, notes = prepare_streamcontroller_import(path, Store(work / "staging.json"), Workspace(),
                                                                SimpleNamespace(actions={}))
            home, audio = profiles[0].pages
            self.assertEqual(home.keys["0,0"].value, audio.id)
            self.assertTrue(any("include key artwork" in item for item in notes))

    def test_bundle_rejects_parent_paths_and_ignores_external_artwork(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            staging = Store(work / "staging.json")
            path = work / "bad.scpage"
            with ZipFile(path, "w") as archive:
                archive.writestr("manifest.json", json.dumps({"format": "streamcontroller-page", "version": 1,
                                                              "pages": ["../outside"]}))
            with self.assertRaisesRegex(ValueError, "Invalid StreamController page bundle"):
                prepare_streamcontroller_import(path, staging, Workspace(), SimpleNamespace(actions={}))
            path = work / "Home.json"
            path.write_text(json.dumps({"keys": {"0x0": control(action("SystemDeck", "Lock"),
                                                                    media="/private/unknown.png")}}))
            profiles, _, _ = prepare_streamcontroller_import(path, staging, Workspace(), SimpleNamespace(actions={}))
            self.assertFalse(profiles[0].page.keys["0,0"].image)
