import json
import unittest

from streamlux.device_check import DeviceCheck
from streamlux.hardware import DeviceIdentity
from streamlux.layouts import PREVIEWS


class DeviceCheckTests(unittest.TestCase):
    def setUp(self):
        self.session = object()
        identity = DeviceIdentity("private-usb-port", 0x0FD9, 0x0084, "private-device-serial")
        self.check = DeviceCheck(PREVIEWS[0], identity, self.session, 67)

    def capture(self, group, index, mode, value):
        self.check.capture(self.session, group, index, mode, value)

    def collect_inputs(self):
        self.capture("keys", 1, "press", True)
        self.capture("keys", 1, "press", False)
        self.capture("dials", 2, "turn", -1)
        self.capture("dials", 2, "turn", 1)
        self.capture("dials", 2, "press", True)
        self.capture("dials", 2, "press", False)
        self.capture("touch", "SHORT", "touch", {"x": 1, "y": 2})

    def test_requires_matching_releases_the_target_session_and_a_successful_frame(self):
        self.capture("keys", 1, "press", False)
        self.capture("keys", 1, "press", True)
        self.capture("keys", 2, "press", False)
        self.check.capture(object(), "keys", 1, "press", False)
        self.assertNotIn("key_press", self.check.observed)
        self.capture("touch", "LONG", "touch", {"x": 1, "y": 2})
        self.assertNotIn("touch_tap", self.check.observed)
        self.collect_inputs()
        self.check.confirm_display()
        self.assertEqual(self.check.phase, "input")
        self.check.frame_written(object(), 40)
        self.assertFalse(self.check.confirmable)
        self.check.frame_written(self.session, 67)
        self.assertFalse(self.check.confirmable)
        self.check.frame_written(self.session, 40)
        self.assertTrue(self.check.confirmable)

    def test_requires_inventory_removal_fresh_input_and_a_restored_display(self):
        self.assertEqual(self.check.page.keys["0,0"].title, "CHECK 1")
        self.assertEqual(self.check.page.dials["0:press"].title, "CHECK 1")
        self.check.frame_written(self.session, 40)
        self.collect_inputs()
        self.assertIn("CHECK 1", self.check.prompt)
        self.check.confirm_display()
        reopened = object()
        self.check.observe_connection(True, reopened)
        self.assertEqual(self.check.phase, "unplug")
        self.check.observe_connection(False, None)
        self.check.observe_connection(True, self.session)
        self.assertEqual(self.check.phase, "reconnect")
        self.check.observe_connection(True, reopened)
        self.check.frame_written(reopened, 67)
        self.assertEqual(self.check.phase, "repaint")
        self.assertEqual(self.check.page.keys["0,0"].title, "CHECK 2")
        self.assertEqual(self.check.page.dials["0:press"].title, "CHECK 2")
        self.check.frame_written(reopened, 40)
        self.assertIn("CHECK 2", self.check.prompt)
        self.check.capture(reopened, "touch", "SHORT", "touch", {"x": 1, "y": 2})
        self.check.confirm_display()
        self.assertEqual(self.check.phase, "reconnected_input")
        self.assertIn("After reconnect", self.check.prompt)
        self.collect_inputs()
        self.check.frame_written(reopened, 40)
        self.assertEqual(self.check.observed["reconnected_input"], {})
        self.assertEqual(self.check.phase, "reconnected_input")
        self.session = reopened
        self.collect_inputs()
        self.assertEqual(self.check.phase, "restore")
        self.assertTrue(self.check.active)
        self.check.frame_written(reopened, 67)
        report = self.check.report("wayland")
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["version"], 2)
        self.assertEqual(report["starting_brightness"], 67)
        self.assertEqual(report["observed"]["restored_brightness"], 67)
        self.assertEqual(report["observed"]["reconnected_input"]["key_press"], {"control": 2})
        self.assertEqual(report["hardware"], {"model": "Stream Deck +", "vendor": "0fd9", "product": "0084"})
        self.assertNotIn("private-", json.dumps(report))

    def test_changed_brightness_is_recorded_without_passing_recovery(self):
        self.check.frame_written(self.session, 40)
        self.collect_inputs()
        self.check.confirm_display()
        self.check.observe_connection(False, None)
        self.session = object()
        self.check.observe_connection(True, self.session)
        self.check.frame_written(self.session, 40)
        self.check.confirm_display()
        self.collect_inputs()
        self.check.frame_written(self.session, 55)
        report = self.check.report("wayland")
        self.assertEqual(report["status"], "canceled")
        self.assertEqual(report["starting_brightness"], 67)
        self.assertEqual(report["observed"]["final_brightness"], 55)
        self.assertNotIn("restored_brightness", report["observed"])

    def test_disconnecting_during_input_cannot_complete_the_check(self):
        self.capture("keys", 0, "press", True)
        self.check.observe_connection(False, None)
        self.assertEqual(self.check.report("x11")["status"], "canceled")
        self.assertEqual(self.check.held, set())
        self.assertNotIn("same_device_reopened", self.check.observed)

    def test_an_unexpected_reopen_cannot_leave_the_check_waiting_on_an_old_session(self):
        self.check.observe_connection(True, object())
        self.assertEqual(self.check.phase, "canceled")
