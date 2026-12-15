import json
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlux.elgato_export import prepare_elgato_profile
from streamlux.importer import read_profiles
from streamlux.model import Store
from streamlux.windows_dial_check import (
    TARGETS,
    build_marker,
    fitted_fixture,
    fixture,
    verify,
    verify_exports,
    volume_fixture,
)

CHECK = Path(__file__).resolve().parents[1] / "scripts/windows_dial_check.py"


class WindowsDialCheckTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))

    def command(self, operation, target, path, *, fitted=False, volume=False):
        options = ["--fitted"] if fitted else ["--volume-preset"] if volume else []
        return subprocess.run([sys.executable, "-I", CHECK, *options, operation, target, path],
                              check=False, capture_output=True, text=True)

    def rewrite(self, source, update):
        result = source.with_stem(source.stem + "-changed")
        with zipfile.ZipFile(source) as original, zipfile.ZipFile(result, "w") as archive:
            for name in original.namelist():
                data = original.read(name)
                if name.endswith("manifest.json"):
                    manifest = json.loads(data)
                    update(manifest)
                    data = json.dumps(manifest)
                archive.writestr(name, data)
        return result

    def test_both_target_profiles_preserve_their_dial_actions(self):
        for target in ("plus", "plus-xl"):
            with self.subTest(target=target):
                profile = self.directory / f"{target}.streamDeckProfile"
                created = self.command("create", target, profile)
                self.assertEqual(created.returncode, 0, created.stderr)
                reviewed = self.command("verify", target, profile)
                self.assertEqual(reviewed.returncode, 0, reviewed.stderr)
                imported, = read_profiles(profile)
                dial = imported.pages[0]
                for direction in ("cw", "ccw"):
                    turn = dial.dial_binding(1, direction)
                    self.assertEqual((turn.kind, turn.value), ("volume", "5"))
                self.assertEqual(dial.dial_binding(1, "press").kind, "mute")

    def test_standard_profile_rejects_an_overwritten_volume_dial(self):
        profile = self.directory / "plus.streamDeckProfile"
        created = self.command("create", "plus", profile)
        self.assertEqual(created.returncode, 0, created.stderr)

        def reassign(manifest):
            if manifest.get("Name") == "Dial check" and "Controllers" in manifest:
                encoder = next(control for control in manifest["Controllers"] if control["Type"] == "Encoder")
                self.assertEqual(encoder["Actions"]["1,0"]["UUID"], "com.elgato.streamdeck.system.multimedia")
                encoder["Actions"]["1,0"] = encoder["Actions"]["0,0"]

        observed = self.command("verify", "plus", self.rewrite(profile, reassign))
        self.assertNotEqual(observed.returncode, 0)
        self.assertIn("Dial check · dials · 1:ccw", observed.stderr)

    def test_application_verifies_the_optional_volume_preset_for_each_model(self):
        source = "a" * 40
        store = Store(self.directory / "workspace.json")
        for target in TARGETS:
            with self.subTest(target=target):
                profile = self.directory / f"{target}-volume-preset.streamDeckProfile"
                created = self.command("create", target, profile, volume=True)
                self.assertEqual(created.returncode, 0, created.stderr)
                args = [sys.executable, "-m", "streamlux", "--verify-windows-volume-check", target, profile]
                reviewed = subprocess.run(args, cwd=CHECK.parents[1], check=False, capture_output=True, text=True)
                self.assertEqual(reviewed.returncode, 0, reviewed.stderr)
                self.assertIn("the 45% press preset, and the 50% reset key", reviewed.stdout)

                marked = profile.with_stem(profile.stem + "-marked")
                with patch("streamlux.windows_dial_check.release_source", return_value=source):
                    source_profile = volume_fixture(target, marker=build_marker())
                    prepare_elgato_profile(store, source_profile, TARGETS[target]).save(marked)
                    self.assertIn(f"Verified [source {source}]", verify(marked, target, volume=True))
                    with self.assertRaisesRegex(ValueError, f"source {source}"):
                        verify(profile, target, volume=True)

    def test_volume_preset_rejects_a_changed_direction_operation_or_endpoint(self):
        profile = self.directory / "plus-volume-preset.streamDeckProfile"
        created = self.command("create", "plus", profile, volume=True)
        self.assertEqual(created.returncode, 0, created.stderr)
        for index, field, value, mode in (
            (0, "volumeStep", "9", "ccw"),
            (1, "action", "adjust", "press"),
            (2, "deviceId", "Different Windows device", "cw"),
        ):
            with self.subTest(mode=mode):
                def change(manifest):
                    if manifest.get("Name") == "Volume preset check" and "Controllers" in manifest:
                        encoder = next(control for control in manifest["Controllers"] if control["Type"] == "Encoder")
                        settings = encoder["Actions"]["0,0"]["Actions"][index]["Settings"]
                        settings[field] = value
                        if field == "action":
                            settings["volumeStep"] = settings["volume"]

                observed = self.command("verify", "plus", self.rewrite(profile, change), volume=True)
                self.assertNotEqual(observed.returncode, 0)
                self.assertIn(f"Volume preset check · dials · 0:{mode}", observed.stderr)

    def test_application_command_verifies_both_exports_before_reporting_success(self):
        standard = self.directory / "Windows export.streamDeckProfile"
        fitted = self.directory / "Windows fitted export.streamDeckProfile"
        for path, is_fitted in ((standard, False), (fitted, True)):
            created = self.command("create", "plus", path, fitted=is_fitted)
            self.assertEqual(created.returncode, 0, created.stderr)
        command = [sys.executable, "-m", "streamlux", "--verify-windows-dial-check", "plus", standard, fitted]
        verified = subprocess.run(command, cwd=CHECK.parents[1], check=False, capture_output=True, text=True)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertIn(f"{standard.name} preserved the Stream Deck + model", verified.stdout)
        self.assertIn(f"{fitted.name} preserved the Stream Deck + model", verified.stdout)
        self.assertIn("Verified both profiles with Streamlux", verified.stdout)

        fitted.write_text("invalid archive")
        rejected = subprocess.run(command, cwd=CHECK.parents[1], check=False, capture_output=True, text=True)
        self.assertEqual(rejected.returncode, 1)
        self.assertIn(fitted.name, rejected.stderr)
        self.assertEqual(rejected.stdout, "")

    def test_requires_matching_source_markers_in_both_packaged_profiles(self):
        target = "plus"
        store = Store(self.directory / "workspace.json")
        source = "a" * 40
        other = "b" * 40

        def save_profiles(commit):
            standard = self.directory / f"standard-{commit}.streamDeckProfile"
            fitted = self.directory / f"fitted-{commit}.streamDeckProfile"
            with patch("streamlux.windows_dial_check.release_source", return_value=commit):
                marker = build_marker()
            prepare_elgato_profile(store, fixture(target, marker=marker), TARGETS[target]).save(standard)
            prepare_elgato_profile(store, fitted_fixture(target, marker=marker), TARGETS[target],
                                   fit_keys=True, fit_dials=True).save(fitted)
            return standard, fitted

        standard, fitted = save_profiles(source)
        wrong_standard, wrong_fitted = save_profiles(other)
        unmarked_standard, unmarked_fitted = save_profiles(None)
        with patch("streamlux.windows_dial_check.release_source", return_value=source):
            results = verify_exports(target, standard, fitted)
            self.assertEqual(len(results), 2)
            self.assertTrue(all(f"Verified [source {source}]" in result for result in results))
            for pair in ((wrong_standard, fitted), (unmarked_standard, fitted),
                         (standard, wrong_fitted), (standard, unmarked_fitted)):
                with self.subTest(paths=pair), self.assertRaisesRegex(ValueError, f"source {source}"):
                    verify_exports(target, *pair)

        # A development build can still generate and verify its unstamped profiles.
        with patch("streamlux.windows_dial_check.release_source", return_value=None):
            self.assertEqual(len(verify_exports(target, unmarked_standard, unmarked_fitted)), 2)

    def test_fitted_profiles_verify_folder_links_independently_of_folder_names(self):
        def rename_folders(manifest):
            if manifest.get("Name") in {"Utilities", "Cue bank", "Utilities · More 1"}:
                manifest["Name"] = "Folder"

        for target in ("plus", "plus-xl"):
            with self.subTest(target=target):
                profile = self.directory / f"{target}-fitted.streamDeckProfile"
                created = self.command("create", target, profile, fitted=True)
                self.assertEqual(created.returncode, 0, created.stderr)
                reviewed = self.command("verify", target, self.rewrite(profile, rename_folders), fitted=True)
                self.assertEqual(reviewed.returncode, 0, reviewed.stderr)

    def test_windows_profile_copy_name_does_not_affect_verification(self):
        def append_copy(manifest):
            if "Device" in manifest:
                manifest["Name"] += " copy"

        for fitted in (False, True):
            with self.subTest(fitted=fitted):
                profile = self.directory / f"plus-{fitted}.streamDeckProfile"
                created = self.command("create", "plus", profile, fitted=fitted)
                self.assertEqual(created.returncode, 0, created.stderr)
                reviewed = self.command("verify", "plus", self.rewrite(profile, append_copy), fitted=fitted)
                self.assertEqual(reviewed.returncode, 0, reviewed.stderr)

    def test_fitted_profile_rejects_missing_pin_override_navigation_and_dial(self):
        profile = self.directory / "plus-fitted.streamDeckProfile"
        created = self.command("create", "plus", profile, fitted=True)
        self.assertEqual(created.returncode, 0, created.stderr)

        for name, controller, slot, error in (
            ("Pinned controls", "Keypad", "3,1", "Pinned controls · keys · 3,1"),
            ("Utilities", "Keypad", "3,1", "Utilities · keys · 3,1"),
            ("Utilities", "Keypad", "1,1", "Key 1,1 does not open the expected folder"),
            ("Utilities · More 1", "Keypad", "0,0", "More · keys · 0,0"),
            ("Utilities · More 1", "Encoder", "0,0", "More · dials · 0:ccw"),
        ):
            with self.subTest(name=name, slot=slot):
                def remove(manifest, name=name, controller=controller, slot=slot):
                    if manifest.get("Name") == name:
                        actions = next(item["Actions"] for item in manifest["Controllers"]
                                       if item["Type"] == controller)
                        del actions[slot]

                observed = self.command("verify", "plus", self.rewrite(profile, remove), fitted=True)
                self.assertNotEqual(observed.returncode, 0)
                self.assertIn(error, observed.stderr)

    def test_rejects_reassignment_to_a_keypad(self):
        profile = self.directory / "plus.streamDeckProfile"
        created = self.command("create", "plus", profile)
        self.assertEqual(created.returncode, 0, created.stderr)

        def reassign(manifest):
            if "Device" in manifest:
                manifest["Device"]["Model"] = "20GAA9901"

        observed = self.command("verify", "plus", self.rewrite(profile, reassign))
        self.assertNotEqual(observed.returncode, 0)
        self.assertIn("20GAA9901", observed.stderr)

    def test_rejects_swapped_turn_directions(self):
        profile = self.directory / "plus-xl.streamDeckProfile"
        created = self.command("create", "plus-xl", profile)
        self.assertEqual(created.returncode, 0, created.stderr)

        def swap(manifest):
            if manifest.get("Name") == "Dial check" and "Controllers" in manifest:
                encoder = next(control for control in manifest["Controllers"] if control["Type"] == "Encoder")
                hotkeys = encoder["Actions"]["0,0"]["Settings"]["Hotkeys"]
                hotkeys[0], hotkeys[1] = hotkeys[1], hotkeys[0]

        observed = self.command("verify", "plus-xl", self.rewrite(profile, swap))
        self.assertNotEqual(observed.returncode, 0)
        self.assertIn("Dial check · dials · 0:ccw", observed.stderr)
