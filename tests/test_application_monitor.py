import tempfile
import unittest
from pathlib import Path

from streamlux.application_monitor import MonitoredApplications, process_snapshot


class ApplicationMonitorTest(unittest.TestCase):
    def test_wine_long_name_and_deleted_native_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            for pid in ("100", "101", "102", "103", "self"):
                (proc / pid).mkdir()
            (proc / "100/exe").symlink_to("/usr/lib/wine/wine64-preloader")
            (proc / "100/cmdline").write_bytes(b"C:\\Program Files\\Recorder Long Name.EXE\0ignored.exe\0")
            (proc / "101/exe").symlink_to("/usr/bin/obs (deleted)")
            (proc / "102/exe").symlink_to("/app/bin/CaseSensitive")
            (proc / "102/cmdline").write_bytes(b"/unrelated.exe\0")
            (proc / "self/exe").symlink_to("/usr/bin/ignored")

            snapshot = process_snapshot(proc)
            self.assertEqual(snapshot.native, {"obs", "CaseSensitive"})
            self.assertEqual(snapshot.wine, {"recorder long name.exe"})
            watch = MonitoredApplications.read({
                "linux": ["CaseSensitive", "casesensitive", "/app/bin/CaseSensitive", None],
                "windows": ["Recorder Long Name.exe", "OBS64.exe", "unrelated.exe", "ignored.exe"],
                "mac": ["ignored"],
            })
            self.assertEqual(watch.running(snapshot.native, snapshot.wine),
                             {"CaseSensitive", "Recorder Long Name.exe", "OBS64.exe"})

    def test_launcher_snapshot_uses_full_executable_paths_and_application_units(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            for pid, unit in {
                "101": "app-KDE-org.kde.dolphin@4b802bef.service",
                "102": "app-flatpak-org.mozilla.firefox-102.scope",
                "103": r"app-foo\x2dbar.service",
                "104": "background.scope",
            }.items():
                process = proc / pid
                process.mkdir()
                (process / "cgroup").write_text(f"0::/user.slice/app.slice/{unit}/main.scope\n")
            (proc / "101/exe").symlink_to("/usr/bin/dolphin (deleted)")
            (proc / "104/exe").symlink_to("/opt/other/dolphin")
            snapshot = process_snapshot(proc, launchers=True)
            self.assertEqual(snapshot.executables, {"/usr/bin/dolphin", "/opt/other/dolphin"})
            self.assertEqual(snapshot.desktop_ids, {"org.kde.dolphin.desktop", "org.mozilla.firefox.desktop",
                                                   "foo-bar.desktop"})

    def test_absent_process_view_is_not_an_empty_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(process_snapshot(Path(directory) / "missing"))
