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

    def command(self, operation, target, path):
        return subprocess.run([sys.executable, "-I", CHECK, operation, target, path],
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
