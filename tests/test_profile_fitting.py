import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlux.layouts import (
    PREVIEW_MODELS,
    custom_key_layout,
    fit_profile,
    profile_preview,
)
from streamlux.model import (
    Binding,
    DialStack,
    Page,
    PreviewGrid,
    Profile,
    Store,
    Workspace,
)
from streamlux.profile_fitting import key_slots, prepare_fitted_profile
from streamlux.profile_sharing import add_profiles

MINI = PREVIEW_MODELS["Stream Deck Mini"]
PLUS = PREVIEW_MODELS["Stream Deck +"]


class ProfileFittingTest(unittest.TestCase):
    def test_virtual_grid_round_trip_and_fit_back_to_a_hardware_preset(self):
        source = Profile("Live", preview_model=PLUS.name, preview_grid=PreviewGrid(8, 8))
        source.page.keys["7,7"] = Binding("mute")
        source.page.keys["11,6"] = Binding()
        workspace = Workspace(profiles=[source])
        parsed = Workspace.from_data(workspace.to_data())
        self.assertEqual(parsed.profile.preview_grid, PreviewGrid(8, 8))
        preview = profile_preview(parsed.profile, MINI)
        self.assertEqual((preview.rows, preview.columns, preview.dials), (8, 8, 4))
        self.assertEqual(fit_profile(preview, parsed.profile), preview)

        target = custom_key_layout(PLUS, PreviewGrid(2, 3))
        fitted, _, remaining = prepare_fitted_profile(workspace, source, target)
        self.assertEqual(remaining, [])
        self.assertEqual(fitted.preview_grid, PreviewGrid(2, 3))
        self.assertEqual(profile_preview(fitted, MINI), target)
        self.assertEqual(fitted.page.keys["0,0"].kind, "mute")
        preset, _, _ = prepare_fitted_profile(workspace, source, MINI)
        self.assertIsNone(preset.preview_grid)
        self.assertEqual(profile_preview(preset, PLUS), MINI)

        data = workspace.to_data()
        for invalid in (None, {}, {"rows": 9, "columns": 3}, {"rows": 2, "columns": True}):
            data["profiles"][0]["preview_grid"] = invalid
            self.assertIsNone(Workspace.from_data(data).profile.preview_grid)

    def test_move_pin_and_override_keep_local_links_and_leave_timed_action_on_its_page(self):
        source = Profile("Live", application_id="live.desktop")
        home = source.page
        timed = Page("Timed", parent=home.id, folder_exit_ms=1000)
        source.pages.append(timed)
        source.page_id = timed.id
        source.pinned_keys["7,0"] = Binding("play", "Pinned")
        home.keys["7,0"] = Binding("mute", "Override")
        home.keys["4,0"] = Binding("page", "Open timed", timed.id)
        remote_id = "streamlux-" + "0" * 32
        home.dials["0:press"] = Binding("switch_profile", "Local", source.id,
                                       settings={"target_page": timed.id})
        home.dials["0:cw"] = Binding("switch_profile", "Remote", source.id,
                                    settings={"target_deck": remote_id, "target_page": timed.id})
        timed.keys = {address: Binding("command", title=address, value="true")
                      for address in key_slots(MINI) if address != "0,0"}
        timed.keys["4,0"] = Binding("play", "Bottom")
        workspace = Workspace(profiles=[source, Profile("Live · Stream Deck Mini")], profile_id=source.id)
        before = deepcopy(workspace)

        fitted, notes, remaining = prepare_fitted_profile(workspace, source, MINI)

        self.assertEqual(workspace, before)
        self.assertEqual(fitted.name, "Live · Stream Deck Mini (2)")
        self.assertEqual(fitted.preview_model, MINI.name)
        self.assertEqual(fitted.application_id, "")
        self.assertTrue(any("automatic application link" in note for note in notes))
        self.assertEqual(fitted.pinned_keys, {"0,0": Binding("play", "Pinned")})
        root, folder = fitted.pages
        self.assertIs(fitted.page, folder)
        self.assertEqual(folder.parent, root.id)
        self.assertEqual(folder.folder_exit_ms, timed.folder_exit_ms)
        self.assertEqual(root.keys["0,0"], Binding("mute", "Override"))
        self.assertEqual(root.keys["1,0"], Binding("page", "Open timed", folder.id))
        self.assertEqual((root.dials["0:press"].value, root.dials["0:press"].settings["target_page"]),
                         (fitted.id, folder.id))
        self.assertEqual(root.dials["0:cw"], home.dials["0:cw"])
        self.assertEqual(folder.keys["4,0"], Binding("play", "Bottom"))
        self.assertEqual(remaining, ["Timed · Key 4,0 stays outside the selected grid.",
                                     "Home · Dial 1 stays outside the selected layout."])

    def test_move_a_pinned_dial_and_its_override_with_all_target_dials_occupied(self):
        source = Profile("Live")
        original = source.page
        pinned = source.pinned.dial_stacks["5"] = DialStack([
            {"cw": Binding("volume", value="5")}, {"press": Binding("mute")},
        ], selected=1)
        override = Binding("hotkey", value="Ctrl+F1")
        original.dials["5:press"] = override
        shifted_stack = original.dial_stacks["0"] = DialStack([
            {"press": Binding("sound", value="/studio/intro.wav")}, {"ccw": Binding("scroll", value="down")},
        ], selected=1)
        for index in range(1, PLUS.dials):
            original.dials[f"{index}:press"] = Binding("play", title=f"Dial {index + 1}")
        extra_turn = Binding("set_brightness", value="66")
        original.dials["4:cw"] = extra_turn
        original.keys = {address: Binding("mute", title=address) for address in key_slots(PLUS)}
        before = deepcopy(source)

        fitted, _, remaining = prepare_fitted_profile(Workspace(profiles=[source]), source, PLUS)

        self.assertEqual(source, before)
        self.assertEqual(remaining, [])
        self.assertEqual(fitted.pinned.dial_stacks, {"0": pinned})
        home, more = fitted.pages
        self.assertEqual(home.dials["0:press"], override)
        self.assertEqual(more.dial_stacks["1"], shifted_stack)
        self.assertEqual(more.dials["2:cw"], extra_turn)
        self.assertEqual(more.keys["0,0"].kind, "back")
        self.assertEqual(home.keys["3,1"].value, more.id)
        self.assertEqual(more.keys["1,0"], original.keys["3,1"])
        self.assertIs(fitted.dial_source(more, 0), fitted.pinned)

    def test_timed_folders_keep_dial_actions_local(self):
        source = Profile("Live")
        timed = Page("Timed", parent=source.page.id, folder_exit_ms=1000)
        source.pages.append(timed)
        source.pinned.dials["5:press"] = Binding("mute")
        for index in range(PLUS.dials):
            timed.dials[f"{index}:press"] = Binding("play")
        timed.dials["4:cw"] = Binding("next")
        timed.infobar = Binding("clock", value="UTC")

        fitted, _, remaining = prepare_fitted_profile(Workspace(profiles=[source]), source, PLUS)

        self.assertEqual(fitted.pinned.dials, source.pinned.dials)
        self.assertEqual(len(fitted.pages), 2)
        self.assertEqual(fitted.pages[1].dials, timed.dials)
        self.assertEqual(remaining, ["Pinned controls · Dial 6 stays outside the selected layout.",
                                     "Timed · Dial 5 stays outside the selected layout.",
                                     "Timed · The Infobar stays outside the selected layout."])

    def test_configured_mixer_dials_stay_on_the_page_that_owns_the_settings(self):
        source = Profile("Mixer")
        page = source.page
        page.mixer_settings = {"mixer_step": 9, "mixer_include_microphone": False,
                               "mixer_channels": {"Game": {"mode": "hidden", "label": "Game"}}}
        page.dials = {"0:press": Binding("play"), "1:press": Binding("audio_mixer_channel"),
                      "2:press": Binding("audio_mixer_channel"), "3:press": Binding("audio_mixer_channel")}
        target = PREVIEW_MODELS["Stream Deck Studio"]

        fitted, _, remaining = prepare_fitted_profile(Workspace(profiles=[source]), source, target)

        root, more = fitted.pages
        self.assertEqual(root.mixer_settings, page.mixer_settings)
        self.assertEqual([root.dial_binding(index, "press").kind for index in range(2)],
                         ["audio_mixer_channel", "audio_mixer_channel"])
        self.assertEqual(more.dial_binding(0, "press").kind, "play")
        self.assertFalse(more.mixer_settings)
        self.assertEqual(remaining, ["Home · Dial 4 stays outside the selected layout."])

    def test_reuse_an_existing_folder_when_fitting_dials(self):
        source = Profile("Setup")
        home = source.page
        studio = Page("Studio", parent=home.id, keys={"0,0": Binding("back")})
        source.pages.append(studio)
        home.keys = {address: Binding("next") for address in key_slots(PLUS)}
        home.keys["0,0"] = Binding("page", value=studio.id)
        home.dials = {f"{index}:press": Binding("mute") for index in range(PLUS.dials)}
        home.dials["4:press"] = Binding("paste_text", value="Extra")
        studio.dials["4:press"] = Binding("paste_text", value="Studio")
        workspace = Workspace(profiles=[source])

        fitted, _, remaining = prepare_fitted_profile(workspace, source, PLUS)

        self.assertEqual(remaining, [])
        root, folder = fitted.pages
        self.assertEqual((root.keys["0,0"].value, folder.parent), (folder.id, root.id))
        self.assertEqual(folder.keys["0,0"].kind, "back")
        self.assertEqual([folder.dial_binding(index, "press").value for index in range(2)], ["Studio", "Extra"])
        self.assertEqual(set(studio.dials), {"4:press"})

    def test_reuse_an_existing_folder_when_fitting_keys(self):
        source = Profile("Setup")
        home = source.page
        studio = Page("Studio", parent=home.id, keys={"0,0": Binding("back")})
        source.pages.insert(0, studio)
        home.keys = {address: Binding("next") for address in key_slots(MINI)}
        home.keys["0,0"] = Binding("page", value=studio.id)
        home.keys["4,0"] = Binding("paste_text", value="Extra")
        studio.keys["4,0"] = Binding("paste_text", value="Studio")
        source.pinned_keys["1,0"] = Binding("mute")
        workspace = Workspace(profiles=[source])

        fitted, _, remaining = prepare_fitted_profile(workspace, source, MINI)

        self.assertEqual(remaining, [])
        folder, root = fitted.pages
        self.assertEqual((root.keys["0,0"].value, folder.parent), (folder.id, root.id))
        self.assertEqual(folder.keys["0,0"].kind, "back")
        self.assertEqual(fitted.key_binding(folder, "1,0").kind, "mute")
        self.assertEqual([folder.keys[key].value for key in ("2,0", "0,1")], ["Studio", "Extra"])
        self.assertEqual(set(studio.keys), {"0,0", "4,0"})

    def test_chain_keeps_pins_visible_and_allows_returning_from_each_folder(self):
        source = Profile("Live")
        source.pinned_keys["0,0"] = Binding("mute", "Pinned")
        source.pinned_keys["8,0"] = Binding("play", "Overflow pin")
        keys = source.page.keys
        keys.update({address: Binding("command", title=address, value="true")
                     for address in [*key_slots(MINI)[1:], *(f"{index},0" for index in range(3, 8))]})
        fitted, _, remaining = prepare_fitted_profile(Workspace(profiles=[source]), source, MINI)

        self.assertEqual(remaining, ["Pinned controls · Key 8,0 stays outside the selected grid."])
        self.assertEqual(len(fitted.pages), 3)
        for parent, child in zip(fitted.pages, fitted.pages[1:]):
            self.assertEqual(child.parent, parent.id)
            self.assertEqual(child.keys["1,0"], Binding("back", "Back"))
            self.assertEqual(fitted.key_binding(child, "0,0"), source.pinned_keys["0,0"])
            self.assertIn(Binding("page", "More", child.id), parent.keys.values())
        self.assertCountEqual([binding.title for page in fitted.pages for binding in page.keys.values()
                               if binding.kind == "command"], list(keys))
        self.assertTrue(all(address in key_slots(MINI) for page in fitted.pages for address in page.keys))

    def test_move_folder_shortcuts_onto_a_full_page_without_changing_their_parent(self):
        source = Profile("Live")
        original = source.page
        folder = Page("Utilities", parent=original.id)
        source.pages.append(folder)
        original.keys = {address: Binding("mute", title=address) for address in key_slots(MINI)}
        original.keys["4,0"] = Binding("page", "Utilities", folder.id)
        original.keys["5,0"] = Binding("next", "Next page")

        fitted, _, remaining = prepare_fitted_profile(Workspace(profiles=[source]), source, MINI)

        self.assertEqual(remaining, [])
        home, more, utilities = fitted.pages
        self.assertEqual(utilities.parent, home.id)
        self.assertEqual(home.keys["1,1"], Binding("page", "Utilities", utilities.id))
        self.assertEqual(home.keys["0,1"], Binding("next", "Next page"))
        self.assertEqual(home.keys["2,1"].value, more.id)
        self.assertEqual(more.keys["0,0"].kind, "back")
        self.assertCountEqual([binding.title for page in (home, more) for binding in page.keys.values()
                               if binding.kind == "mute"], key_slots(MINI))

    def test_save_selected_copy_and_deck_assignment_together(self):
        source = Profile("Live")
        deck_id = "streamlux-" + "0" * 32
        workspace = Workspace(profiles=[source], profile_id=source.id, preferred_deck=deck_id)
        workspace.remember_deck(MINI)
        fitted, _, _ = prepare_fitted_profile(workspace, source, MINI)
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "workspace.json")
            store.save(workspace)
            before = workspace.to_data()
            with patch.object(store, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
                add_profiles(store, workspace, [fitted], "fit profile keys", selected=fitted.id, deck_layout=MINI)
            self.assertEqual(workspace.to_data(), before)
            self.assertEqual(store.load().to_data(), before)
            add_profiles(store, workspace, [fitted], "fit profile keys", selected=fitted.id, deck_layout=MINI)
            saved = store.load()
            self.assertEqual(saved.profile.id, fitted.id)
            self.assertEqual(saved.deck_assignments[deck_id].profile_id, fitted.id)
            self.assertEqual(saved.undo[-1]["state"]["profile_id"], source.id)
