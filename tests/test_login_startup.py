import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gi.repository import GLib

from streamlux import login_startup


class LoginStartupTests(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = work / "config"
        self.entry = self.config / "autostart" / login_startup.ENTRY_NAME
        self.launcher = work / "Copy & 100% Å=QA" / "streamlux"
        self.launcher.parent.mkdir()
        self.launcher.write_text("#!/bin/sh\nexit 0\n")
        self.launcher.chmod(0o755)
        self.enterContext(patch.dict(os.environ, {"STREAMLUX_LAUNCHER": str(self.launcher)}, clear=True))
        self.enterContext(patch.object(GLib, "get_user_config_dir", return_value=str(self.config)))
        self.system_config = work / "system"
        self.enterContext(patch.object(GLib, "get_system_config_dirs", return_value=[str(self.system_config)]))

    def test_enable_disable_and_repair_a_moved_launcher(self):
        self.assertFalse(login_startup.login_enabled())
        self.assertFalse(self.entry.parent.exists())
        login_startup.set_login_enabled(True)
        self.assertTrue(login_startup.login_enabled())
        generated = self.entry.read_bytes()
        self.assertIn(b"--background", generated)

        renamed = self.launcher.parent.with_name("Moved")
        self.launcher.parent.rename(renamed)
        self.assertFalse(login_startup.login_enabled())
        with patch.dict(os.environ, {"STREAMLUX_LAUNCHER": str(renamed / self.launcher.name)}):
            login_startup.set_login_enabled(True)
        self.assertTrue(login_startup.login_enabled())
        self.assertNotEqual(self.entry.read_bytes(), generated)
        login_startup.set_login_enabled(False)
        login_startup.set_login_enabled(False)
        self.assertFalse(login_startup.login_enabled())
        self.assertFalse(self.entry.exists())

    def test_appimage_uses_the_original_file_and_extraction_runtime(self):
        image = self.launcher.with_name("Streamlux.AppImage")
        self.launcher.rename(image)
        self.launcher.symlink_to(image)
        with patch.dict(os.environ, {"APPIMAGE": str(image), "STREAMLUX_APPDIR": str(self.launcher.parent)}):
            login_startup.set_login_enabled(True)
        entry = login_startup.read_entry(self.entry)
        self.assertEqual(entry.get_string("Desktop Entry", "TryExec"), str(image))
        self.assertTrue(entry.get_string("Desktop Entry", "Exec").endswith("--appimage-extract-and-run --background"))
        with patch.dict(os.environ, {"APPIMAGE": str(image)}):
            self.assertEqual(login_startup.running_launcher(), (self.launcher, False))

    def test_declines_to_modify_a_custom_command_or_external_entry(self):
        login_startup.set_login_enabled(True)
        changed = self.entry.read_text().replace("--background", "--preview")
        self.entry.write_text(changed)
        for enabled in (True, False):
            with self.assertRaisesRegex(ValueError, "managed by your desktop"):
                login_startup.set_login_enabled(enabled)
        self.assertEqual(self.entry.read_text(), changed)

        self.entry.unlink()
        shared = self.system_config / "autostart" / self.entry.name
        shared.parent.mkdir(parents=True)
        shared.write_text(changed)
        with self.assertRaisesRegex(ValueError, "managed by your desktop"):
            login_startup.set_login_enabled(True)
        self.assertFalse(self.entry.exists())
        self.entry.symlink_to(shared)
        with self.assertRaisesRegex(ValueError, "managed by your desktop"):
            login_startup.set_login_enabled(False)
        self.assertEqual(shared.read_text(), changed)

    def test_desktop_can_disable_a_managed_entry(self):
        login_startup.set_login_enabled(True)
        with self.entry.open("a") as entry:
            entry.write("Hidden=true\n")
        self.assertFalse(login_startup.login_enabled())
        login_startup.set_login_enabled(True)
        self.assertTrue(login_startup.login_enabled())

    def test_repairs_a_missing_launcher_and_preserves_desktop_fields(self):
        login_startup.set_login_enabled(True)
        with self.entry.open("a") as entry:
            entry.write("# Keep the desktop's startup preferences.\nOnlyShowIn=KDE;\n")
        previous = self.entry.read_bytes()
        moved = self.launcher.parent.with_name("Moved App")
        self.launcher.parent.rename(moved)
        executable = moved / self.launcher.name

        with patch.dict(os.environ, {"STREAMLUX_LAUNCHER": str(executable)}):
            self.assertTrue(login_startup.repair_login_launcher())
            self.assertTrue(login_startup.login_enabled())
            entry = login_startup.read_entry(self.entry)
            self.assertEqual(entry.get_string(login_startup.GROUP, "TryExec"), str(executable))
            self.assertEqual(entry.get_string(login_startup.GROUP, "Exec"),
                             login_startup.login_command(executable, False))
            self.assertEqual(entry.get_string(login_startup.GROUP, "OnlyShowIn"), "KDE;")
            self.assertIn(b"# Keep the desktop's startup preferences.", self.entry.read_bytes())
            self.assertNotEqual(self.entry.read_bytes(), previous)
            self.assertFalse(login_startup.repair_login_launcher())

    def test_keeps_available_disabled_and_custom_login_entries(self):
        login_startup.set_login_enabled(True)
        original = self.entry.read_text()
        alternative = self.launcher.with_name("Other") / "streamlux"
        alternative.parent.mkdir()
        alternative.write_text("#!/bin/sh\nexit 0\n")
        alternative.chmod(0o755)
        with patch.dict(os.environ, {"STREAMLUX_LAUNCHER": str(alternative)}):
            self.assertFalse(login_startup.repair_login_launcher())
            self.assertEqual(self.entry.read_text(), original)
            self.launcher.unlink()
            for contents in (original + "Hidden=true\n",
                             original + "X-GNOME-Autostart-enabled=false\n",
                             original.replace("--background", "--preview")):
                self.entry.write_text(contents)
                self.assertFalse(login_startup.repair_login_launcher())
                self.assertEqual(self.entry.read_text(), contents)
            self.entry.unlink()
            self.assertFalse(login_startup.repair_login_launcher())
            self.assertFalse(self.entry.exists())
