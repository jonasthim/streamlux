import unittest

from streamlux.audio_mixer import ApplicationMixer, MixerDialGroup, mixer_channels, mixer_dial_slots, mixer_step_key
from streamlux.audio_monitor import audio_target
from streamlux.hardware import PREVIEWS, Layout
from streamlux.infobar import read_infobar
from streamlux.model import Binding, Page


class ApplicationMixerTest(unittest.TestCase):
    def test_mixer_dials_keep_the_original_keys_and_explicit_turns(self):
        layout = PREVIEWS[0]
        home_key = Binding("page", "Home", "home")
        explicit = Binding("brightness", value="5")
        page = Page("Audio", keys={"0,0": home_key}, dials={
            "0:press": Binding("audio_mixer_channel"), "1:press": Binding("audio_mixer_channel"),
            "2:press": Binding("audio_mixer_channel"), "2:ccw": explicit, "3:cw": Binding("volume", value="2"),
        })
        group = MixerDialGroup(("profile", page.id), mixer_dial_slots(page, layout))
        group.update(layout, {"a": ("Browser", "app.Browser"), "b": ("Game", "app.Game")}, None)
        visible = group.controls(page)
        self.assertIs(visible.keys["0,0"], home_key)
        self.assertIs(visible.dials["2:ccw"], explicit)
        self.assertEqual(audio_target(visible.dials["1:cw"]), "a")
        self.assertEqual(audio_target(visible.dials["0:press"]), ("input", ""))
        self.assertEqual(group.pages, 2)
        self.assertTrue(group.choose_page(1))
        self.assertEqual(audio_target(group.controls(page).dials["1:ccw"]), "b")
        self.assertEqual(page.dials["1:press"].kind, "audio_mixer_channel")

    def test_system_volume_has_its_own_stable_slot_and_uses_the_mixer_step(self):
        mixer = ApplicationMixer(include_system=True, step=7)
        mixer.update(PREVIEWS[0], {}, "No apps playing audio")
        page = mixer.profile.page
        self.assertEqual(audio_target(page.keys["0,0"]), ("output", ""))
        self.assertEqual(page.dial_binding(0, "press").settings["audio_operation"], "toggle")
        self.assertEqual([page.dial_binding(0, mode).value for mode in ("cw", "ccw")], ["7", "7"])

        mixer.update(PREVIEWS[0], {"Music": ("Music", "org.example.music")}, None)
        self.assertEqual(mixer.profile.page.dial_binding(0, "cw"), page.dial_binding(0, "cw"))
        self.assertEqual(audio_target(mixer.profile.page.dial_binding(1, "cw")), "Music")
        self.assertEqual(mixer.profile.page.dial_binding(1, "ccw").value, "7")
        mixer.update(PREVIEWS[2], {}, None)
        keys = mixer.profile.page.keys
        self.assertEqual(audio_target(keys["1,0"]), ("output", ""))
        self.assertEqual([(keys[f"{col},0"].value, mixer_step_key(keys[f"{col},0"])) for col in (0, 2)],
                         [("-7", "−"), ("7", "+")])

    def test_keeps_app_slots_for_the_session_and_reflows_on_device_change(self):
        mixer = ApplicationMixer()
        applications = {name: (name, f"org.streamlux.{name}") for name in ("Browser", "Calls", "Game", "Music", "Video")}
        mixer.update(PREVIEWS[0], applications, None)
        self.assertEqual(len(mixer.profile.pages), 2)
        first, second = mixer.profile.pages
        self.assertEqual(first.dial_binding(0, "press").settings["audio_target"], "Browser")
        self.assertEqual(second.dial_binding(0, "cw").settings["audio_target"], "Video")
        mixer.profile.page_id = second.id
        applications.pop("Browser")
        self.assertFalse(mixer.update(PREVIEWS[0], applications, None))
        self.assertIs(mixer.profile.page, second)
        applications["Alarm"] = ("Alarm", "org.streamlux.Alarm")
        mixer.update(PREVIEWS[0], applications, None)
        self.assertIs(mixer.profile.pages[0], first)
        self.assertEqual(mixer.profile.page.dial_binding(1, "press").settings["audio_target"], "Alarm")
        mixer.update(PREVIEWS[2], applications, None)
        self.assertEqual(mixer.profile.page.keys["1,0"].settings["audio_target"], "Video")
        self.assertEqual([mixer_step_key(mixer.profile.page.keys[f"{column},0"]) for column in (0, 2)], ["−", "+"])

    def test_pins_selected_audio_devices_across_pages(self):
        apps = {name: (name, f"app.{name}") for name in ("Browser", "Calls", "Music", "Video", "Game")}
        options = (
            (ApplicationMixer(include_system=True), {0: ("output", "")}),
            (ApplicationMixer(include_microphone=True), {0: ("input", "")}),
            (ApplicationMixer(include_microphone=True, include_system=True), {0: ("input", ""), 3: ("output", "")}),
        )
        for mixer, pinned in options:
            with self.subTest(pinned=pinned):
                mixer.update(PREVIEWS[0], apps, None)
                self.assertGreater(len(mixer.profile.pages), 1)
                seen = set()
                for page in mixer.profile.pages:
                    for index, target in pinned.items():
                        self.assertEqual(audio_target(page.dial_binding(index, "press")), target)
                    for index in set(range(4)) - pinned.keys():
                        if target := audio_target(page.dial_binding(index, "press")):
                            seen.add(target)
                self.assertEqual(seen, apps.keys())

    def test_active_only_reserves_the_slots_of_stopped_apps(self):
        mixer = ApplicationMixer(active_only=True, include_system=True)
        layout = PREVIEWS[0]
        apps = {"Browser": ("Browser", "org.example.browser"), "Music": ("Music", "org.example.music"),
                "Idle": ("Idle", "org.example.idle")}

        def targets():
            return [audio_target(mixer.profile.page.dial_binding(index, "press")) for index in range(4)]

        mixer.update(layout, apps, None, playing={"Browser", "Music"})
        self.assertEqual(targets(), [("output", ""), "Browser", "Music", None])
        self.assertTrue(mixer.update(layout, apps, None, playing={"Music"}))
        self.assertEqual(targets(), [("output", ""), None, "Music", None])
        apps["Call"] = ("Call", "org.example.call")
        self.assertTrue(mixer.update(layout, apps, None, playing={"Music", "Call"}))
        self.assertEqual(targets(), [("output", ""), None, "Music", "Call"])
        self.assertTrue(mixer.update(layout, apps, None, playing={"Browser", "Music", "Call"}))
        self.assertEqual(targets(), [("output", ""), "Browser", "Music", "Call"])
        self.assertFalse(mixer.update(layout, apps, None, playing={"Browser", "Music", "Call"}))

    def test_application_pins_and_hidden_channels_survive_playback_and_layout_changes(self):
        channels = mixer_channels({"mixer_channels": {
            "Music": {"mode": "first", "label": "Music"},
            "Calls": {"mode": "last", "label": "Calls"},
            "Alerts": {"mode": "hidden", "label": "Alerts"},
            "Invalid": {"mode": ["first"], "label": "Bad"},
        }})
        self.assertEqual(list(channels), ["Music", "Calls", "Alerts"])
        mixer = ApplicationMixer(channels=channels)
        layout = PREVIEWS[0]
        apps = {name: (name, f"app.{name}") for name in ("Alerts", "Browser", "Game", "Video")}
        mixer.update(layout, apps, None)

        def targets(page):
            return [audio_target(page.dial_binding(index, "press")) for index in range(layout.dials)]

        self.assertEqual([targets(page) for page in mixer.profile.pages],
                         [["Music", "Browser", "Game", "Calls"], ["Music", "Video", None, "Calls"]])
        apps["Music"] = ("Music Player", "app.Music")
        mixer.update(layout, apps, None)
        self.assertEqual(mixer.profile.page.dial_binding(0, "press").title, "Music Player")
        self.assertEqual(targets(mixer.profile.page), ["Music", "Browser", "Game", "Calls"])

        layout = Layout("Small deck", 2, 4, dials=2)
        mixer.update(layout, apps, None)
        self.assertEqual([targets(page) for page in mixer.profile.pages],
                         [["Music", app] for app in ("Browser", "Game", "Video", "Calls")])

        active = ApplicationMixer(channels=channels, active_only=True)
        active.update(PREVIEWS[0], apps, None, playing={"Game"})
        self.assertIsNone(active.profile.page.dial_binding(0, "press"))
        self.assertEqual(audio_target(active.profile.page.dial_binding(1, "press")), "Game")
        active.update(PREVIEWS[0], apps, None, playing={"Game", "Music"})
        self.assertEqual(audio_target(active.profile.page.dial_binding(0, "press")), "Music")
        self.assertEqual(audio_target(active.profile.page.dial_binding(1, "press")), "Game")

    def test_pedal_has_volume_mute_navigation_and_exit(self):
        mixer = ApplicationMixer()
        mixer.update(Layout("Pedal", 1, 3), {"One": ("One", "app.One"), "Two": ("Two", "app.Two")}, None)
        left, middle, right = (mixer.profile.page.keys[f"{col},0"] for col in range(3))
        self.assertEqual(middle.settings["audio_operation"], "toggle")
        self.assertEqual([(left.steps[0].value, left.steps[2].kind),
                          (right.steps[0].value, right.steps[2].kind)], [("-5", "back"), ("5", "back")])
        self.assertEqual(right.steps[1].kind, "next")
        self.assertEqual(mixer.profile.pages[1].keys["0,0"].steps[1].kind, "previous")

    def test_pedal_empty_active_page_keeps_navigation(self):
        mixer = ApplicationMixer(active_only=True)
        layout = Layout("Pedal", 1, 3)
        apps = {name: (name, f"app.{name}") for name in ("Browser", "Calls", "Music")}
        mixer.update(layout, apps, None, playing=apps)
        mixer.profile.page_id = mixer.profile.pages[1].id
        mixer.update(layout, apps, None, playing={"Music"})
        page = mixer.profile.page
        self.assertIs(page, mixer.profile.pages[1])
        self.assertEqual([page.keys[f"{column},0"].kind for column in range(3)],
                         ["previous", "back", "next"])

    def test_neo_mixer_uses_touch_points_for_navigation(self):
        mixer = ApplicationMixer()
        neo = next(layout for layout in PREVIEWS if layout.infobar)
        applications = {name: (name, f"app.{name}") for name in ("Browser", "Calls", "Music")}
        mixer.update(neo, applications, None)
        first, second = mixer.profile.pages
        self.assertEqual(len(first.keys), 6)
        self.assertEqual({binding.kind for binding in first.keys.values()}, {"audio_app"})
        self.assertEqual(first.keys["1,1"].settings["audio_target"], "Calls")
        self.assertEqual(second.keys["1,0"].settings["audio_target"], "Music")
        first_bar = read_infobar(mixer.profile, first, back_at_root=True)
        second_bar = read_infobar(mixer.profile, second, back_at_root=True)
        self.assertEqual((first_bar.left, first_bar.right), ("back", "next"))
        self.assertEqual((second_bar.left, second_bar.right), ("previous", ""))
