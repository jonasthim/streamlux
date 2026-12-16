"""Verify login startup through the desktop entry and running editor."""

import argparse
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch


def launcher_fixture(work, payload, appimage):
    location = work / 'Streamlux & 100% É=$QA'
    location.mkdir()
    launcher = location / "streamlux"
    packaged = payload.parent.parent / "bin/streamlux"
    if appimage:
        image = location / "Streamlux QA.AppImage"
        image.symlink_to(appimage.resolve())
        os.environ["APPIMAGE"] = str(image)
        os.environ["STREAMLUX_APPDIR"] = str(payload)
        os.environ["STREAMLUX_LAUNCHER"] = str(packaged)
        return image, [image, "--appimage-extract-and-run"]
    if packaged.is_file():
        (location / "usr").symlink_to(packaged.parent.parent)
        launcher = location / "usr/bin/streamlux"
    else:
        launcher.write_text(f"#!/bin/sh\nexport PYTHONPATH={shlex.quote(str(payload))}\n"
                            f"exec {shlex.quote(sys.executable)} -m streamlux \"$@\"\n")
        launcher.chmod(0o755)
    os.environ["STREAMLUX_LAUNCHER"] = str(launcher)
    return launcher, [launcher]


def exercise(work, payload, desktop, compact, appimage):
    os.environ["XDG_CONFIG_HOME"] = str(work / "config")
    os.environ["XDG_CONFIG_DIRS"] = str(work / "system-config")
    os.environ["XDG_DATA_HOME"] = str(work / "share")
    executable, manual = launcher_fixture(work, payload, appimage)

    from streamlux.launcher import DESKTOP_NAME, PORTABLE_NAME, PROFILE_MIME, desktop_exec_argument
    from streamlux.login_startup import (
        GROUP,
        entry_path,
        login_command,
        read_entry,
        set_login_enabled,
    )
    from streamlux.ui import Application, Gio, GLib

    if appimage:
        share = payload.parent.parent / "share"
        launcher_path = Path(os.environ["XDG_DATA_HOME"]) / "applications" / f"appimage-{DESKTOP_NAME}.desktop"
        launcher_path.parent.mkdir(parents=True)
        entry = GLib.KeyFile.new()
        entry.load_from_file(str(share / f"applications/{DESKTOP_NAME}.desktop"), GLib.KeyFileFlags.NONE)
        entry.set_string(GROUP, "Exec", f"env -- {desktop_exec_argument(executable)} %u")
        registered = entry.to_data()[0]
        launcher_path.write_text(registered)
        assert not (work / "share" / PROFILE_MIME).exists()

    requests = []

    class ObservedApplication(Application):
        def do_command_line(self, request):
            requests.append(request.get_options_dict().contains("background"))
            return super().do_command_line(request)

    context = GLib.MainContext.default()

    def wait_until(predicate):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.01)
        raise AssertionError(f"Login launcher did not settle. Startup requests: {requests}")

    app = ObservedApplication(SimpleNamespace(config=None, preview=False, background=False))
    with patch("streamlux.hardware.Hardware.scan", return_value={}):
        assert app.register(None) and not app.get_is_remote()
        try:
            path = entry_path()
            assert not path.exists()
            assert app.window is None
            set_login_enabled(True)
            if shutil.which("desktop-file-validate"):
                subprocess.run(["desktop-file-validate", path], check=True)
            previous = work / "Removed launch path" / executable.name
            entry = read_entry(path)
            entry.set_string(GROUP, "TryExec", str(previous))
            entry.set_string(GROUP, "Exec", login_command(previous, bool(appimage)))
            path.write_text(entry.to_data()[0])
            with subprocess.Popen([*manual, "--background"]) as process:
                try:
                    wait_until(lambda: process.poll() is not None and app.window is not None)
                finally:
                    if process.poll() is None:
                        process.kill()
            assert process.returncode == 0
            if appimage:
                assert (work / "share" / PROFILE_MIME).read_bytes() == (share / PROFILE_MIME).read_bytes()
                assert launcher_path.read_text() == registered
                assert launcher_path.name in launcher_path.with_name("mimeinfo.cache").read_text()
                assert not launcher_path.with_name(f"{PORTABLE_NAME}.desktop").exists()
                print(f"{desktop}: the registered AppImage restored profile MIME types and reused its menu entry")
            info = Gio.DesktopAppInfo.new_from_filename(str(path))
            assert info.get_string("TryExec") == str(executable)
            print(f"{desktop}: opening Streamlux repaired the missing login launcher")
            win = app.window
            if compact:
                win.set_default_size(960, 660)
            assert desktop in type(win.get_display()).__name__.casefold()
            assert requests == [True] and not win.get_visible()
            assert info.launch([], None)
            wait_until(lambda: len(requests) == 2)
            assert app.window is win and not win.get_visible()

            with subprocess.Popen(manual) as process:
                try:
                    wait_until(lambda: process.poll() is not None and win.get_mapped())
                finally:
                    if process.poll() is None:
                        process.kill()
            assert process.returncode == 0
            assert app.window is win and requests == [True, True, False]

            win.show_view("settings")
            assert win.login_switch.get_active() and win.login_switch.get_sensitive()
            win.login_switch.set_active(False)
            assert not path.exists()
            win.login_switch.set_active(True)
            assert path.is_file() and win.login_switch.get_active()
            assert not win.workspace.keep_running

            generator = Path("/usr/lib/systemd/user-generators/systemd-xdg-autostart-generator")
            if generator.is_file():
                result = work / "generator"
                result.mkdir()
                subprocess.run([generator, result, result, result], check=True)
                unit = result / "app-dev.streamlux.Streamlux@autostart.service"
                assert unit.is_file()
                command = next(line for line in unit.read_text().splitlines() if line.startswith("ExecStart="))
                assert "100%%" in command and "--background" in command

            win.login_switch.set_active(False)
            assert not path.exists()
            print(f"{desktop}: login entry started with a hidden editor, manual launch reopened it, and opt-out removed the entry")
        finally:
            app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), required=True)
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--appimage", type=Path)
    args = parser.parse_args()
    payload = args.payload.resolve()
    sys.path.insert(0, str(payload))
    with TemporaryDirectory(prefix="streamlux-login-startup-") as directory:
        exercise(Path(directory), payload, args.desktop, args.compact, args.appimage)


if __name__ == "__main__":
    main()
