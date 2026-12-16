import unittest

from streamlux.gestures import DOUBLE_PRESS_MS, HOLD_MS, SYSTEM_HOLD_CONFIRMED, SYSTEM_HOLD_MS, KeyGestures, PowerHold
from streamlux.model import Binding
from streamlux.obs_compat import OBS_OUTPUT_HOLD, OBS_OUTPUT_HOLD_MS, obs_output_hold


class GestureTest(unittest.TestCase):
    def setUp(self):
        self.timers = {}
        self.next_timer = 0
        self.events = []
        self.gestures = KeyGestures(self.record, schedule=self.schedule, remove=self.timers.pop)
        self.binding = Binding("key_gestures", steps=[
            Binding("brightness", value="1"), Binding("brightness", value="2"), Binding("brightness", value="3"),
        ])

    def record(self, action, direction, location):
        self.events.append((action.value, direction, location))

    def schedule(self, delay, callback, *args):
        self.next_timer += 1
        self.timers[self.next_timer] = (delay, callback, args)
        return self.next_timer

    def fire(self, expected):
        index, = self.timers
        delay, callback, args = self.timers.pop(index)
        self.assertEqual(delay, expected)
        self.assertFalse(callback(*args))

    def press(self, down, address="0,0"):
        self.gestures.event(address, self.binding, down)

    def tap(self):
        self.press(True)
        self.press(False)

    def test_press_and_double_press_are_exclusive(self):
        self.tap()
        self.assertEqual(self.events, [])
        self.fire(DOUBLE_PRESS_MS)
        self.assertEqual(self.events, [("1", 1, ("keys", "0,0"))])
        self.tap()
        self.tap()
        self.assertEqual(self.events[-1], ("2", 1, ("keys", "0,0")))
        self.assertEqual(len(self.events), 2)
        self.assertEqual(self.timers, {})

    def test_hold_runs_once_and_a_release_cannot_trigger_a_second_action(self):
        self.press(True)
        self.press(True)
        self.fire(HOLD_MS)
        self.press(False)
        self.assertEqual(self.events, [("3", 1, ("keys", "0,0"))])
        self.assertEqual(self.timers, {})

    def test_protected_obs_output_cancels_on_early_release_or_context_loss(self):
        self.binding = Binding("obs_stream", settings={OBS_OUTPUT_HOLD: True})
        self.gestures.dispatch = lambda action, *_: self.events.append((action.kind, action.settings))
        self.tap()
        self.assertEqual(self.events, [])
        self.assertEqual(self.timers, {})
        self.press(True)
        _, callback, args = next(iter(self.timers.values()))
        self.gestures.cancel()
        callback(*args)
        self.assertEqual(self.events, [])
        self.press(True)
        self.fire(OBS_OUTPUT_HOLD_MS)
        self.press(False)
        self.assertEqual(self.events, [("obs_stream", {OBS_OUTPUT_HOLD: False})])
        self.assertTrue(obs_output_hold(self.binding.kind, self.binding.settings))

    def test_power_actions_wait_for_release_after_a_complete_hold(self):
        self.binding = Binding("session_shutdown", settings={"system_hold": True})
        self.gestures.dispatch = lambda action, *_: self.events.append(action)
        self.tap()
        self.press(True)
        self.fire(SYSTEM_HOLD_MS)
        self.gestures.cancel()
        self.press(False)
        self.assertEqual(self.events, [])
        self.press(True)
        self.fire(SYSTEM_HOLD_MS)
        self.assertEqual(self.events, [])
        self.press(False)
        self.assertEqual(len(self.events), 1)
        self.assertIs(self.events[0].settings["system_hold"], SYSTEM_HOLD_CONFIRMED)

    def test_power_progress_displays_the_grace_period_and_clears_on_cancel(self):
        readings = []
        time_us = 0
        self.gestures.clock = lambda: time_us
        self.gestures.power_changed = lambda: readings.append(self.gestures.power_holds())
        self.binding = Binding("session_restart")
        self.press(True)
        self.assertEqual(readings[-1], {"0,0": PowerHold(0, False)})
        time_us = SYSTEM_HOLD_MS * 500
        self.assertEqual(self.gestures.power_holds(), {"0,0": PowerHold(50, False)})
        time_us = SYSTEM_HOLD_MS * 1000
        self.assertEqual(self.gestures.power_holds(), {"0,0": PowerHold(99, False)})
        self.fire(SYSTEM_HOLD_MS)
        self.assertEqual(readings[-1], {"0,0": PowerHold(100, True)})
        self.gestures.cancel_key("0,0")
        self.assertEqual(readings[-1], {})
        self.press(False)
        self.assertEqual(self.events, [])

    def test_application_tap_and_hold_share_the_reassigned_desktop_entry(self):
        target = "dev.streamlux.QaClose.desktop"
        self.gestures.dispatch = lambda action, *_: self.events.append((action.kind, action.value))
        self.binding = Binding.from_data({
            "kind": "app", "value": target, "settings": {"app_name": "Prior import", "long_press": "quit"},
            "folder_exit_ms": 500,
        })
        self.tap()
        self.press(True)
        self.fire(HOLD_MS)
        self.press(False)
        self.assertEqual(self.events, [("app", target), ("close_app", target)])
        self.assertEqual(self.timers, {})

        self.binding.settings["hold_to_close"] = False
        self.assertFalse(self.gestures.event("0,0", self.binding, True))
        self.binding.settings.update(long_press="force_kill")
        del self.binding.settings["hold_to_close"]
        self.assertFalse(self.gestures.event("0,0", self.binding, True))
        self.binding.settings["hold_to_close"] = True
        self.assertTrue(self.gestures.event("0,0", self.binding, True, available=lambda: False))
        self.fire(HOLD_MS)
        self.assertEqual(len(self.events), 2)

    def test_no_double_binding_runs_on_release_and_context_loss_cancels_pending_actions(self):
        self.binding.steps[1] = Binding()
        self.tap()
        self.assertEqual(self.events, [("1", 1, ("keys", "0,0"))])
        self.press(True, "1,0")
        _, callback, args = next(iter(self.timers.values()))
        self.gestures.cancel()
        callback(*args)
        self.press(False, "1,0")
        self.assertEqual(len(self.events), 1)
        self.assertEqual(self.timers, {})

    def test_plugin_hold_keeps_its_context_pressed_until_release_or_cancel(self):
        events = []
        self.gestures.plugin_event = lambda address, index, action, event, notify=True: events.append(
            (address, index, action.folder_exit_ms, event, notify))
        self.binding.folder_exit_ms = 500
        self.binding.steps[2] = Binding("plugin", value="fixture.gesture.hold")
        self.press(True)
        self.fire(HOLD_MS)
        self.assertEqual(events, [("0,0", 2, 500, "keyDown", True)])
        self.press(False)
        self.assertEqual(events[-1], ("0,0", 2, 500, "keyUp", True))
        self.press(True)
        self.fire(HOLD_MS)
        self.gestures.cancel()
        self.press(False)
        self.assertEqual(events[-2:], [("0,0", 2, 500, "keyDown", True), ("0,0", 2, 500, "keyUp", False)])
        self.assertEqual(self.events, [])
        self.assertEqual(self.gestures.pending, {})
