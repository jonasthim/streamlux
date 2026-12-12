import tempfile
import unittest
from pathlib import Path

from streamlux.application_monitor import MonitoredApplications, process_names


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

            native, wine = process_names(proc)
            self.assertEqual(native, {"obs", "CaseSensitive"})
            self.assertEqual(wine, {"recorder long name.exe"})
            watch = MonitoredApplications.read({
                "linux": ["CaseSensitive", "casesensitive", "/app/bin/CaseSensitive", None],
                "windows": ["Recorder Long Name.exe", "OBS64.exe", "unrelated.exe", "ignored.exe"],
                "mac": ["ignored"],
            })
            self.assertEqual(watch.running(native, wine), {"CaseSensitive", "Recorder Long Name.exe", "OBS64.exe"})

    def test_absent_process_view_is_not_an_empty_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(process_names(Path(directory) / "missing"))
