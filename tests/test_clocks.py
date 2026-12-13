import unittest
from dataclasses import asdict
from datetime import UTC, datetime

from streamlux.clocks import (
    ELGATO_CLOCK,
    ELGATO_WORLD_CLOCK,
    clock_reading,
    parse_zones,
)
from streamlux.model import Binding


class ClocksTest(unittest.TestCase):
    def test_timezone_validation_and_aliases(self):
        self.assertEqual(parse_zones("  "), ("Local",))
        self.assertEqual(parse_zones("local, Europe/Stockholm, local"), ("Local", "Europe/Stockholm"))
        with self.assertRaisesRegex(ValueError, "Unknown time zone"):
            parse_zones("Europe/Stockholm, Nowhere/Test")

    def test_reading_applies_dst_and_per_city_name(self):
        binding = Binding("clock", "Studio", "UTC, America/New_York",
                          settings={"clock_format": "12h", "clock_selected": 1,
                                    "customNames": {"America/New_York": "New York team"}})
        before = clock_reading(binding, datetime(2026, 3, 8, 6, 59, tzinfo=UTC))
        after = clock_reading(binding, datetime(2026, 3, 8, 7, tzinfo=UTC))
        self.assertEqual((before.text, after.text, after.caption), ("1:59 AM", "3:00 AM", "Studio · New York team"))

    def test_older_saved_clocks_upgrade_and_keep_unrecognized_settings(self):
        saved = Binding("plugin", "Clocks", ELGATO_CLOCK,
                        settings={"locations": ["Asia/Tokyo"], "clock_style": {"template": "clock_font"}})
        loaded = Binding.from_data(asdict(saved))
        self.assertEqual((loaded.kind, loaded.title, loaded.value), ("clock", "", "Asia/Tokyo"))
        self.assertEqual(loaded.settings["locations"], ["Asia/Tokyo"])
        self.assertEqual(Binding.from_data(asdict(Binding("plugin", "Clocks", ELGATO_CLOCK))).kind, "plugin")

    def test_saved_world_clock_upgrades_without_retaining_plugin_dial_flags(self):
        saved = Binding("plugin", "World Clock ", ELGATO_WORLD_CLOCK, dial_keypad=True,
                        settings={"locations": ["Asia/Tokyo"], "hour12": True, "longDateAndTime": True})
        loaded = Binding.from_data(asdict(saved), dial=True)
        self.assertEqual((loaded.kind, loaded.title, loaded.value), ("clock", "", "Asia/Tokyo"))
        self.assertFalse(loaded.dial_keypad)
        self.assertTrue(loaded.settings["longDateAndTime"])
        self.assertEqual(Binding.from_data(asdict(loaded), dial=True), loaded)
        saved.settings["locations"] = ["Unknown/Zone"]
        self.assertEqual(Binding.from_data(asdict(saved), dial=True), saved)
