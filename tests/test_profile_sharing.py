import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlux.backup import export_backup
from streamlux.countdowns import write_chime
from streamlux.layouts import PREVIEWS
from streamlux.model import (
    Binding,
    DeckAssignment,
    Page,
    PluginProfileSource,
    PreviewGrid,
    Profile,
    Store,
    VirtualPanel,
    Workspace,
    uid,
)
from streamlux.profile_setup import setup_issues
from streamlux.profile_sharing import (
    add_profile_bundle,
    prepare_profile_export,
    prepare_profile_import,
    save_profile_bundle,
)
from streamlux.profile_switch import switch_profile_target
from streamlux.resource_assets import store_resource


class ProfileBundleTest(unittest.TestCase):
    def test_panel_action_carries_its_launch_profile_and_reports_a_missing_panel(self):
        source, launch = Profile("Shortcuts"), Profile("Launch")
        identity = "streamlux-panel-" + "0" * 32
        panel = VirtualPanel("Cameras", launch.id, launch.page.id)
        source.page.keys["0,0"] = Binding("toggle_panel", settings={
            "panel_target": identity, "panel_profile": launch.id,
        })
        workspace = Workspace(profiles=[source, launch], virtual_panels={identity: panel})
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = Store(root / "workspace.json")
            output = root / "panels.streamlux-profiles"
            subset = prepare_profile_export(workspace, [source.id])
            self.assertTrue(any("Choose a profile to open" in note for note in subset.notes))
            bundle = prepare_profile_export(workspace, [source.id], include_linked=True)
            self.assertEqual(bundle.notes, [])
            self.assertEqual([profile.id for profile in bundle.profiles], [source.id, launch.id])
            save_profile_bundle(output, store, bundle)
            prepared = prepare_profile_import(output, Workspace())
            copied, copied_launch = prepared.profiles
            settings = copied.page.keys["0,0"].settings
            self.assertEqual(settings["panel_profile"], copied_launch.id)
            self.assertNotEqual(copied_launch.id, launch.id)
            self.assertEqual((settings["panel_target"], settings["panel_target_name"]), (identity, "Cameras"))
            self.assertTrue(any("Reassign Cameras" in note for note in prepared.notes))
            issues = list(setup_issues(copied, prepared.profiles, plugins=None))
            self.assertEqual([issue.message for issue in issues], ["Choose a local on-screen panel."])
            self.assertEqual(list(setup_issues(copied, prepared.profiles, plugins=None, panels={identity: panel})), [])
            settings["panel_profile"] = ""
            issues = list(setup_issues(copied, prepared.profiles, plugins=None, panels={identity: panel}))
            self.assertEqual([issue.message for issue in issues], [
                "Choose a profile for this saved on-screen panel in Settings or set Profile when opening.",
            ])

    def test_linked_profiles_keep_their_cycle_settings_and_media_when_added(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            origin = Store(root / "source" / "workspace.json")
            directory = root / "destination"
            destination = Store(directory / "workspace.json")
            source_deck = "streamlux-" + "0" * 32
            destination_deck = "streamlux-" + "1" * 32
            studio, live, unused = Profile("Studio"), Profile("Live"), Profile("Unused")
            studio.source_model = "20GBD9901"
            studio.preview_model = "Stream Deck Neo"
            studio.preview_grid = PreviewGrid(5, 6)
            studio.plugin_source = PluginProfileSource("test.plugin", "Studio", 7, True)
            studio.application_id = "fixture.desktop"
            studio.source_application = "Studio.exe"
            studio.windows_application = r"C:\Private\Studio.exe"
            backstage = Page("Backstage")
            live.pages.append(backstage)
            studio.page.keys["0,0"] = Binding("sequence", steps=[
                Binding("switch_profile", "Run show", live.id, settings={"target_page": backstage.id}),
            ])
            live.pinned.dials["0:press"] = Binding("switch_profile", "Return to studio", studio.id,
                                                   settings={"target_deck": source_deck})
            clap = root / "clap.wav"
            write_chime(clap)
            live.page.keys["1,0"] = Binding("sound", value=str(clap))
            resource = store_resource(origin.resources, "cue.json", b'{"value":7}')
            studio.page.keys["1,0"] = Binding("plugin", value="test.plugin.cue", resources={"file": resource})
            source = Workspace(profiles=[studio, live, unused], profile_id=studio.id,
                               deck_assignments={source_deck: DeckAssignment(PREVIEWS[0], studio.id, studio.page.id, 38)},
                               plugin_settings={"test.plugin": {"global": True}}, brightness=38)

            existing = Profile("Studio", id=studio.id, application_id="fixture.desktop")
            workspace = Workspace(profiles=[existing], profile_id=existing.id, brightness=72, preferred_deck=destination_deck,
                                  deck_assignments={destination_deck: DeckAssignment(PREVIEWS[0], existing.id,
                                                                                   existing.page.id, 72)})
            destination.save(workspace)
            output = root / "studio.streamlux-profiles"

            preview = prepare_profile_export(source, [studio.id], include_linked=True)
            self.assertEqual([profile.id for profile in preview.profiles], [studio.id, live.id])
            self.assertEqual(preview.notes, [])
            self.assertEqual(preview.profiles[0].windows_application, "")
            self.assertEqual(studio.windows_application, r"C:\Private\Studio.exe")
            save_profile_bundle(output, origin, preview)
            prepared = prepare_profile_import(output, workspace)
            added_studio, added_live = prepared.profiles
            self.assertEqual(added_studio.name, "Studio (2)")
            self.assertTrue(any("already linked" in note for note in prepared.notes))
            self.assertTrue(any("Originally linked to Studio.exe" in note for note in prepared.notes))
            self.assertTrue(any("Reassign Stream Deck +" in note for note in prepared.notes))
            self.assertNotEqual(added_live.id, live.id)
            add_profile_bundle(destination, workspace, prepared)

            self.assertIs(workspace.profile, existing)
            self.assertEqual(workspace.brightness, 72)
            self.assertEqual(list(workspace.deck_assignments), [destination_deck])
            self.assertEqual(workspace.plugin_settings, {})
            self.assertEqual(added_studio.application_id, "")
            self.assertIsNone(added_studio.plugin_source)
            self.assertTrue(studio.readonly)
            self.assertEqual((added_studio.source_model, added_studio.preview_model), ("20GBD9901", "Stream Deck Neo"))
            self.assertEqual(added_studio.preview_grid, PreviewGrid(5, 6))
            switch = added_studio.page.keys["0,0"].steps[0]
            self.assertEqual((switch.value, switch.settings["target_page"]), (added_live.id, backstage.id))
            back = added_live.pinned.dials["0:press"]
            self.assertEqual(back.value, added_studio.id)
            self.assertIsNone(back.settings["target_deck"])
            self.assertEqual((destination.resources / resource).read_bytes(), b'{"value":7}')
            sound = added_live.page.keys["1,0"].settings["sound_asset"]
            self.assertEqual((destination.sounds / sound).read_bytes(), clap.read_bytes())
            self.assertEqual(live.page.keys["1,0"].value, str(clap))

            reloaded = destination.load()
            self.assertEqual(reloaded.profiles[-2].source_application, "Studio.exe")
            self.assertEqual(reloaded.profiles[-2].windows_application, "")
            self.assertEqual(reloaded.move_history(revert=True), "import profile bundle")
            self.assertEqual([profile.name for profile in reloaded.profiles], ["Studio"])
            self.assertEqual(reloaded.move_history(revert=False), "import profile bundle")
            self.assertEqual(reloaded.profiles[-1].id, added_live.id)

    def test_external_profile_is_left_unresolved_even_if_the_destination_has_a_match(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = Store(root / "workspace.json")
            source, external = Profile("Shortcuts"), Profile("Elsewhere", source_uuid=uid())
            source.page.keys["0,0"] = Binding("switch_profile",
                                              settings={"ProfileUUID": external.source_uuid, "PageIndex": 1})
            workspace = Workspace(profiles=[source, external])
            bundle = prepare_profile_export(workspace, [source.id])
            self.assertTrue(any("Elsewhere" in note for note in bundle.notes))
            output = root / "subset.streamlux-profiles"
            save_profile_bundle(output, store, bundle)
            prepared = prepare_profile_import(output, workspace)
            binding = prepared.profiles[0].page.keys["0,0"]
            self.assertEqual(binding.settings["shared_profile_name"], "Elsewhere")
            self.assertNotIn("ProfileUUID", binding.settings)
            self.assertIsNone(switch_profile_target(binding, workspace.profiles))

    def test_failed_import_leaves_the_workspace_and_history_intact(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = Store(root / "workspace.json")
            workspace = Workspace()
            store.save(workspace)
            before = workspace.to_data()
            output = root / "bundle.streamlux-profiles"
            save_profile_bundle(output, store, prepare_profile_export(workspace, [workspace.profile.id]))
            prepared = prepare_profile_import(output, workspace)
            with patch.object(store, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
                add_profile_bundle(store, workspace, prepared)
            self.assertEqual(workspace.to_data(), before)
            self.assertEqual(store.load().to_data(), before)
            export_backup(output, workspace, store.images)
            with self.assertRaisesRegex(ValueError, "profile bundle"):
                prepare_profile_import(output, workspace)
