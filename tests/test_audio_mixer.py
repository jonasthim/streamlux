import unittest

from streamlux.audio_mixer import ApplicationMixer, mixer_step_key
from streamlux.hardware import PREVIEWS, Layout
from streamlux.infobar import read_infobar


class ApplicationMixerTest(unittest.TestCase):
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

    def test_pedal_has_volume_mute_navigation_and_exit(self):
        mixer = ApplicationMixer()
        mixer.update(Layout("Pedal", 1, 3), {"One": ("One", "app.One"), "Two": ("Two", "app.Two")}, None)
        left, middle, right = (mixer.profile.page.keys[f"{col},0"] for col in range(3))
        self.assertEqual(middle.settings["audio_operation"], "toggle")
        self.assertEqual([(left.steps[0].value, left.steps[2].kind),
                          (right.steps[0].value, right.steps[2].kind)], [("-5", "back"), ("5", "back")])
        self.assertEqual(right.steps[1].kind, "next")
        self.assertEqual(mixer.profile.pages[1].keys["0,0"].steps[1].kind, "previous")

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
