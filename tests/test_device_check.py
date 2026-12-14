import json
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlux.device_check import (
    DeviceCheck,
    load_completed_report,
    verify_report,
    write_report,
)
from streamlux.hardware import DeviceIdentity
from streamlux.layouts import PREVIEWS


class DeviceCheckTests(unittest.TestCase):
    def setUp(self):
        self.session = object()
        self.identity = DeviceIdentity("private-usb-port", 0x0FD9, 0x0084, "private-device-serial")
        self.check = DeviceCheck(PREVIEWS[0], self.identity, self.session, 67)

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
        self.assertEqual(self.check.confirmation, "I see CHECK 1")
        self.assertEqual(self.check.input_results()["key_press"], ("Key 2", ""))
        self.assertEqual(self.check.input_results()["counterclockwise"], ("Dial 3 · 1 detent", ""))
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
        self.assertEqual(self.check.confirmation, "I see CHECK 2")
        self.check.capture(reopened, "touch", "SHORT", "touch", {"x": 1, "y": 2})
        self.check.confirm_display()
        self.assertEqual(self.check.phase, "reconnected_input")
        self.assertIn("After reconnect", self.check.prompt)
        self.collect_inputs()
        self.check.frame_written(reopened, 40)
        self.assertEqual(self.check.observed["reconnected_input"], {})
        self.assertEqual(self.check.phase, "reconnected_input")
        self.session = reopened
        self.capture("dials", 0, "turn", 2)
        self.assertEqual(self.check.input_results()["clockwise"], ("Dial 3 · 1 detent", "Dial 1 · 2 detents"))
        self.collect_inputs()
        self.assertEqual(self.check.phase, "restore")
        self.assertTrue(self.check.active)
        self.check.confirm_display()
        self.assertEqual(self.check.phase, "restore")
        self.check.frame_written(reopened, 67)
        self.assertEqual(self.check.phase, "verify_restored_display")
        self.assertTrue(self.check.confirmable)
        self.assertEqual(self.check.confirmation, "Confirm restored profile")
        self.assertIn("67% brightness", self.check.prompt)
        self.assertFalse(self.check.test_pattern)
        with self.assertRaisesRegex(ValueError, "did not complete"):
            verify_report(self.check.report("wayland"))
        self.check.confirm_display()
        report = self.check.report("wayland")
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["version"], 3)
        self.assertTrue(report["observed"]["restored_display_confirmed"])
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

    def test_a_lost_connection_cancels_even_when_the_deck_is_still_listed(self):
        self.check.observe_connection(True, None)
        self.assertEqual(self.check.phase, "canceled")
        self.assertIn("disconnected", self.check.reason)

    def test_a_failed_reopen_can_be_retried_or_the_deck_removed_again(self):
        self.check.frame_written(self.session, 40)
        self.collect_inputs()
        self.check.confirm_display()
        self.check.observe_connection(False, None)
        self.assertFalse(self.check.retryable)
        self.check.observe_connection(True, None)
        self.assertTrue(self.check.retryable)
        self.check.reopen_failed("Test interface busy")
        self.assertIn("Test interface busy", self.check.prompt)
        self.assertNotIn("same_device_reopened", self.check.observed)
        self.check.observe_connection(False, None)
        self.assertFalse(self.check.retryable)
        self.assertNotIn("Test interface busy", self.check.prompt)
        self.check.observe_connection(True, object())
        self.assertEqual(self.check.phase, "repaint")
        self.assertTrue(self.check.observed["same_device_reopened"])
        self.assertFalse(self.check.retryable)

    def restore_profile_display(self):
        self.check.frame_written(self.session, self.check.test_brightness)
        self.collect_inputs()
        self.check.confirm_display()
        self.check.observe_connection(False, None)
        self.session = object()
        self.check.observe_connection(True, self.session)
        self.check.frame_written(self.session, self.check.test_brightness)
        self.check.confirm_display()
        self.collect_inputs()
        self.check.frame_written(self.session, self.check.starting_brightness)

    def completed_report(self):
        self.restore_profile_display()
        self.check.confirm_display()
        return self.check.report("wayland")

    def test_disconnect_before_restored_display_confirmation_cancels_the_check(self):
        self.restore_profile_display()
        self.check.observe_connection(False, None)
        self.check.confirm_display()
        self.assertEqual(self.check.phase, "canceled")
        self.assertNotIn("restored_display_confirmed", self.check.observed)

    def test_a_brightness_change_during_restored_display_confirmation_cancels_the_check(self):
        self.restore_profile_display()
        self.check.frame_written(self.session, 20)
        self.check.confirm_display()
        self.assertEqual(self.check.phase, "canceled")
        self.assertNotIn("restored_display_confirmed", self.check.observed)

    def test_report_requires_a_distinct_test_brightness_at_the_previous_fixed_level(self):
        self.check = DeviceCheck(PREVIEWS[0], self.identity, self.session, 40)
        self.assertEqual(self.check.test_brightness, 80)
        self.check.frame_written(self.session, 40)
        self.assertNotIn("initial_frame_written", self.check.observed)
        report = self.completed_report()
        self.assertEqual(report["test_brightness"], 80)
        self.assertEqual(report["observed"]["restored_brightness"], 40)
        verify_report(report)
        report["test_brightness"] = 40
        with self.assertRaisesRegex(ValueError, "expected change in brightness"):
            verify_report(report)

    def test_report_verifier_rejects_mismatched_release_and_incomplete_evidence(self):
        with patch("streamlux.device_check.release_source", return_value="1" * 40):
            report = self.completed_report()
            self.assertEqual(verify_report(report), ("Stream Deck +", "1" * 40))
            for path, value, message in (
                (("source",), "2" * 40, "release source commit"),
                (("streamlux_version",), "0.0.0", "Streamlux 0.0.0"),
                (("version",), 2, "Unsupported USB device check report version"),
                (("status",), "in_progress", "did not complete"),
                (("finished",), "2010-01-01T00:00:00+00:00", "start or finish times"),
                (("hardware", "product"), "00c6", "does not identify"),
                (("observed", "same_device_reopened"), False, "reopening the same deck"),
                (("observed", "reconnected_display_confirmed"), False, "display confirmation after reconnect"),
                (("observed", "restored_display_confirmed"), False, "restored profile display confirmation"),
                (("observed", "reconnected_input", "clockwise", "ticks"), -1, "clockwise turn"),
                (("observed", "reconnected_input", "touch_tap"), None, "touch-strip tap"),
                (("observed", "restored_brightness"), 68, "restoration of the starting brightness"),
            ):
                with self.subTest(path=path):
                    changed = deepcopy(report)
                    entry = changed
                    for field in path[:-1]:
                        entry = entry[field]
                    entry[path[-1]] = value
                    with self.assertRaisesRegex(ValueError, message):
                        verify_report(changed)

    def test_cli_verifies_a_saved_report_without_the_window(self):
        report = self.completed_report()
        with TemporaryDirectory() as work:
            path = Path(work) / "device-check.json"
            command = [sys.executable, "-m", "streamlux", "--verify-device-check", path]
            repo = Path(__file__).resolve().parents[1]
            path.write_text(json.dumps(report))
            checked = subprocess.run(command, cwd=repo, capture_output=True, text=True, check=False)
            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertIn("Verified the recorded Stream Deck + inputs", checked.stdout)
            path.write_text("[]")
            invalid = subprocess.run(command, cwd=repo, capture_output=True, text=True, check=False)
            self.assertEqual(invalid.returncode, 1)
            self.assertIn("Expected a Streamlux USB device check report", invalid.stderr)

    def test_loads_a_completed_report_from_an_older_release_unchanged(self):
        report = self.completed_report()
        report.update(streamlux_version="1.0.0rc156", source="1" * 40)
        with TemporaryDirectory() as work:
            path = Path(work) / "device-check.json"
            self.assertIsNone(load_completed_report(path))
            write_report(path, report)
            self.assertEqual(load_completed_report(path), report)
            with self.assertRaisesRegex(ValueError, "Open this report with Streamlux 1.0.0rc156"):
                verify_report(report)
            report["status"] = "in_progress"
            write_report(path, report)
            self.assertIsNone(load_completed_report(path))
            path.write_text("invalid JSON")
            self.assertIsNone(load_completed_report(path))
