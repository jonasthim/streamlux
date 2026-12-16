import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlux import doctor, launcher


class LauncherTests(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = work / "data"
        self.legacy = self.data / "applications" / f"{launcher.DESKTOP_NAME}.desktop"
        self.legacy.parent.mkdir(parents=True)
        packaging = Path(__file__).resolve().parents[1] / "packaging"
        binary = work / "package/usr/bin/streamlux"
        binary.parent.mkdir(parents=True)
        shutil.copyfile(packaging / "streamlux", binary)
        binary.chmod(0o755)
        share = binary.parent.parent / "share"
        icons = share / "icons/hicolor/scalable/apps"
        icons.mkdir(parents=True)
        self.system_entry = share / "applications" / self.legacy.name
        self.system_entry.parent.mkdir()
        shutil.copyfile(packaging / self.legacy.name, self.system_entry)
        shutil.copyfile(packaging / f"{launcher.DESKTOP_NAME}.svg", icons / f"{launcher.DESKTOP_NAME}.svg")
        (share / launcher.PROFILE_MIME).parent.mkdir(parents=True)
        shutil.copyfile(packaging / launcher.PROFILE_MIME.name, share / launcher.PROFILE_MIME)
        self.enterContext(patch.dict(os.environ, {"STREAMLUX_LAUNCHER": str(binary), "XDG_DATA_HOME": str(self.data)},
                                     clear=True))
        self.enterContext(patch.object(launcher.GLib, "get_user_data_dir", return_value=str(self.data)))
        self.binary = binary

    def appimage_entry(self, *, wm_class=launcher.DESKTOP_NAME):
        image = self.binary.with_name("Streamlux QA 50%.AppImage")
        image.touch(mode=0o755)
        entry = self.data / "applications" / f"appimage-{launcher.DESKTOP_NAME}.desktop"
        command = f"env -- {launcher.desktop_exec_argument(image)} %u"
        entry.write_text(f"[Desktop Entry]\nType=Application\nName=Streamlux\n"
                         f"StartupWMClass={wm_class}\nExec={command}\n"
                         "MimeType=application/x-elgato-streamdeck-profile;\n")
        info = launcher.GioUnix.DesktopAppInfo.new_from_filename(str(entry))
        self.enterContext(patch.object(launcher.Gio.AppInfo, "get_all", return_value=[info]))
        self.enterContext(patch.dict(os.environ, {"APPIMAGE": str(image)}))
        return image, entry

    def test_portable_reregistration_migrates_the_old_managed_entry(self):
        contents = self.system_entry.read_text().replace("Type=Application\n",
                                                         "Type=Application\nX-Streamlux-Managed=true\n")
        self.legacy.write_text(contents)
        target, backup = launcher.install_desktop()
        self.assertEqual(target.name, "dev.streamlux.Streamlux.Portable.desktop")
        self.assertEqual(backup.read_text(), contents)
        self.assertFalse(self.legacy.exists())
        registered = target.read_text()
        self.assertIn("Name=Streamlux (Portable)", registered)
        self.assertIn(f'Exec="{self.binary}" %u', registered)
        self.assertIn("MimeType=x-scheme-handler/streamdeck;", registered)
        self.assertIn("application/x-elgato-streamdeck-profile;", registered)
        self.assertTrue((self.data / launcher.PROFILE_MIME).is_file())
        self.assertEqual(launcher.install_desktop(), (target, None))

    def test_portable_appimage_with_percent_in_its_name_is_resolved_by_gio(self):
        appimage = self.binary.with_name("Streamlux QA 50%.AppImage")
        appimage.touch(mode=0o755)
        with patch.dict(os.environ, {"APPIMAGE": str(appimage)}):
            target, _ = launcher.install_desktop()
        entry = launcher.GioUnix.DesktopAppInfo.new_from_filename(str(target))
        self.assertTrue(entry.should_show())
        keyfile = launcher.GLib.KeyFile.new()
        keyfile.load_from_file(str(target), launcher.GLib.KeyFileFlags.NONE)
        self.assertEqual(keyfile.get_string("Desktop Entry", "TryExec"), str(appimage))
        self.assertEqual(entry.get_commandline(), f"env -- {launcher.desktop_exec_argument(appimage)} %u")

    def test_existing_appimage_menu_entry_is_reported_and_reused(self):
        image, entry = self.appimage_entry()
        original = entry.read_bytes()
        self.assertIn(f"Streamlux (AppImage) menu entry · launches {image} · {entry}", list(doctor.desktop_status()))
        self.assertEqual(launcher.install_desktop(), (entry, None))
        self.assertEqual(entry.read_bytes(), original)
        self.assertEqual(list(entry.parent.glob("*.desktop")), [entry])
        self.assertTrue((self.data / launcher.PROFILE_MIME).is_file())
        self.assertIn(entry.name, entry.with_name("mimeinfo.cache").read_text())

    def test_normal_appimage_start_repairs_missing_profile_file_types_once(self):
        _, entry = self.appimage_entry()
        original = entry.read_bytes()
        with patch.object(launcher, "register_profile_mime", wraps=launcher.register_profile_mime) as register:
            launcher.repair_appimage_associations()
            launcher.repair_appimage_associations()
            register.assert_called_once()
        self.assertTrue((self.data / "mime/globs2").is_file())
        self.assertEqual(entry.read_bytes(), original)
        self.assertEqual(list(entry.parent.glob("*.desktop")), [entry])

    def test_other_appimages_are_not_used_as_streamlux_menu_entries(self):
        _, entry = self.appimage_entry(wm_class="org.example.OtherApp")
        self.assertEqual(list(launcher.appimage_menu_entries()), [])
        registered, _ = launcher.install_desktop()
        self.assertEqual(registered.name, "dev.streamlux.Streamlux.Portable.desktop")
        self.assertTrue(entry.is_file())

    def test_installed_launcher_recovers_the_known_legacy_bootstrap_but_preserves_custom_entries(self):
        with patch.object(launcher, "NATIVE_LAUNCHER", self.binary):
            user_script = self.data / "streamlux/launch"
            original = (f'[Desktop Entry]\nType=Application\nName=Streamlux\nIcon={launcher.DESKTOP_NAME}\n'
                        f'StartupWMClass={launcher.DESKTOP_NAME}\nExec="{user_script}"\nTryExec={user_script}\n')
            self.legacy.write_text(original)
            path, backup = launcher.install_desktop()
            self.assertEqual(path, self.system_entry)
            self.assertEqual(backup.read_text(), original)
            self.assertFalse(self.legacy.exists())
            self.legacy.write_text(original.replace(str(user_script), "/usr/bin/custom-streamlux"))
            custom = self.legacy.read_bytes()
            with self.assertRaisesRegex(ValueError, "custom launcher"):
                launcher.install_desktop()
            self.assertEqual(self.legacy.read_bytes(), custom)

    def test_native_startup_repairs_a_recognized_entry_and_leaves_other_launchers_alone(self):
        contents = self.system_entry.read_text()
        self.legacy.write_text(contents)
        with patch.object(launcher, "NATIVE_LAUNCHER", self.binary):
            self.assertIsNone(launcher.repair_native_launcher())
            self.assertEqual(self.legacy.read_text(), contents)

            old = contents.replace("Type=Application\n", "Type=Application\nX-Streamlux-Managed=true\n")
            self.legacy.write_text(old)
            with patch.dict(os.environ, {"APPIMAGE": str(self.binary)}):
                self.assertIsNone(launcher.repair_native_launcher())
            self.assertEqual(self.legacy.read_text(), old)

            backup = launcher.repair_native_launcher()
            self.assertEqual(backup.read_text(), old)
            self.assertFalse(self.legacy.exists())
            self.assertIsNone(launcher.repair_native_launcher())
            self.assertEqual(list(backup.parent.parent.glob(f"previous-*/{self.legacy.name}")), [backup])
