import json
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

CHECK = Path(__file__).resolve().parents[1] / "scripts/windows_dial_check.py"


class WindowsDialCheckTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))

    def command(self, operation, target, path, *, fitted=False):
        options = ["--fitted"] if fitted else []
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
