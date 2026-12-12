import unittest
from copy import deepcopy
from dataclasses import asdict

from streamlux.countdowns import ELGATO_TIMER, Countdowns, Reading, duration_seconds
from streamlux.model import Binding


class CountdownsTest(unittest.TestCase):
    def test_deadlines_pause_resume_and_expire_once(self):
        now = [120.0]
        timers = Countdowns(clock=lambda: now[0])
        first = Binding("countdown", value="10")
        second = deepcopy(first)
        timers.toggle(first)
        now[0] += 3.25
        timers.toggle(first)
        timers.toggle(second)
        self.assertEqual(timers.frames(), {id(first): Reading(7, "paused"), id(second): Reading(10, "running")})
        now[0] += 20
        self.assertEqual(timers.expire(), [second])
        self.assertEqual(timers.expire(), [])
        timers.toggle(first)
        now[0] += 6.8
        self.assertEqual(timers.expire(), [first])
        self.assertFalse(timers.running)
        timers.reset(first)
        timers.retain([first])
        self.assertEqual(timers.frames(), {})

    def test_older_timer_migrates_and_keeps_foreign_custom_sound_setting(self):
        old = Binding("unavailable", "Timer", ELGATO_TIMER, settings={
            "duration": 65, "sound": "custom", "custom_sound_file": r"C:\Sounds\bell.wav",
        })
        timer = Binding.from_data(asdict(old))
        self.assertEqual((timer.kind, timer.value, timer.settings["timer_alarm"]), ("countdown", "65", "custom"))
        self.assertEqual(timer.settings["custom_sound_file"], r"C:\Sounds\bell.wav")
        self.assertNotIn("timer_file", timer.settings)
        self.assertEqual(Reading(3662, "ready").text, "1:01:02")
        with self.assertRaises(ValueError):
            duration_seconds("0")
