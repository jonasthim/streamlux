"""Verify that the window manager closes only the selected app's windows."""

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

TARGET = "dev.streamlux.QaClose"
OTHER = "dev.streamlux.QaKeep"
ABSENT = "dev.streamlux.QaAbsent"


def register_fixtures(data_home, launch_marker):
    applications = data_home / "applications"
    applications.mkdir(parents=True, exist_ok=True)
    for identity, title in ((TARGET, "Close fixture"), (OTHER, "Keep fixture"), (ABSENT, "Absent fixture")):
        command = f'/usr/bin/touch "{launch_marker}"' if identity == TARGET else "/usr/bin/true"
        (applications / (identity + ".desktop")).write_text(
            f"[Desktop Entry]\nType=Application\nName={title}\nExec={command}\nStartupWMClass={identity}\n")


def exercise(path, backend, launch_marker):
    from streamlux.applications import ApplicationChooser, ApplicationField
    from streamlux.model import Binding, Store
    from streamlux.ui import Application, GLib, Gtk

    context = GLib.MainContext.default()
    app = Application(SimpleNamespace(config=path, preview=True, background=False))
    app.register(None)
    app.activate()
    win = app.window

    def wait_until(predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.015)
        raise AssertionError(f"Close windows timed out. {win.activity[-6:]}")

    def window(owner, title):
        target = Gtk.ApplicationWindow(application=owner, title=title, default_width=370, default_height=235)
        target.present()
        wait_until(target.get_mapped)
        if backend == "x11":
            from focus_acceptance import set_x11_properties

            set_x11_properties(target, owner.get_application_id())
        else:
            import gi

            gi.require_version("GdkWayland", "4.0")
            from gi.repository import GdkWayland

            GdkWayland.WaylandToplevel.set_application_id(target.get_surface(), owner.get_application_id())
        return target

    wait_until(win.get_mapped)
    win.pick("keys", "0,0")
    children = list(win.editor)
    choose = next(widget for widget in children if isinstance(widget, Gtk.DropDown))
    options = choose.get_model()
    choose.set_selected([item.get_string() for item in options].index("Close application windows"))
    field = next(widget for widget in children if isinstance(widget, ApplicationField))
    assert field.get_visible()
    field.emit("clicked")
    chooser = next(item for item in Gtk.Window.list_toplevels() if isinstance(item, ApplicationChooser))
    chooser.search.set_text("Close fixture")
    chooser.search.emit("activate")
    next(widget for widget in children if isinstance(widget, Gtk.Button)
         and widget.get_label() == "Save binding").emit("clicked")
    binding = Store(path).load().profile.page.keys["0,0"]
    assert (binding.kind, binding.value) == ("close_app", TARGET + ".desktop")

    target_app = Gtk.Application(application_id=TARGET)
    target_app.register(None)
    other_app = Gtk.Application(application_id=OTHER)
    other_app.register(None)
    first = window(target_app, "Close window 1")
    second = window(target_app, "Close window 2")
    unrelated = window(other_app, "Keep window")
    requested = []
    veto = first.connect("close-request", lambda *_: requested.append("close") or True)
    if "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":"):
        token = Path(os.environ["XDG_RUNTIME_DIR"]) / f"streamlux-window-{os.environ['WAYLAND_DISPLAY']}.token"
        assert token.stat().st_mode & 0o777 == 0o600
        denied = subprocess.run(
            ["gdbus", "call", "--session", "--dest", "org.gnome.Shell", "--object-path", "/dev/streamlux/GnomeFocus",
             "--method", "dev.streamlux.GnomeFocus.CloseWindows", os.environ["WAYLAND_DISPLAY"], TARGET + ".desktop", ""],
            check=True, capture_output=True, text=True, timeout=3).stdout
        assert "did not allow the window close request" in denied, denied
        assert first.get_mapped() and second.get_mapped()
    else:
        wait_until(unrelated.is_active)
    win.on_hardware("keys", 0, "press", True)
    wait_until(lambda: requested == ["close"] and not second.get_mapped())
    assert first.get_mapped() and unrelated.get_mapped()
    first.disconnect(veto)
    sequence = Binding("sequence", "Close then dim", steps=[binding, Binding("brightness", value="-10")])
    win.trigger(sequence, 1)
    wait_until(lambda: not first.get_mapped() and ("Close then dim completed", False) in win.activity)
    assert unrelated.get_mapped() and win.workspace.brightness == 60
    win.trigger(Binding("close_app", value=ABSENT + ".desktop"), 1)
    wait_until(lambda: ("No closable windows were found for the selected application", True) in win.activity)
    assert unrelated.get_mapped()

    # This is the settings shape saved by earlier Elgato profile imports.
    address = "1,0"
    win.profile.page.keys[address] = Binding("app", settings={"app_name": "Close fixture", "long_press": "quit"})
    win.pick("keys", address)
    children = list(win.editor)
    hold = next(widget for widget in children if isinstance(widget, Gtk.CheckButton)
                and "Hold to close" in (widget.get_label() or ""))
    assert hold.get_visible() and hold.get_active()
    field = next(widget for widget in children if isinstance(widget, ApplicationField))
    field.emit("clicked")
    chooser = next(item for item in Gtk.Window.list_toplevels() if isinstance(item, ApplicationChooser))
    assert chooser.search.get_text() == "Close fixture"
    chooser.search.emit("activate")
    next(widget for widget in children if isinstance(widget, Gtk.Button)
         and widget.get_label() == "Save binding").emit("clicked")
    mapped = Store(path).load().profile.page.keys[address]
    assert mapped.value == TARGET + ".desktop" and mapped.settings["long_press"] == "quit"

    launch_window = window(target_app, "Launch fixture window")
    win.on_hardware("keys", 1, "press", True)
    assert not launch_marker.exists()
    win.on_hardware("keys", 1, "press", False)
    wait_until(launch_marker.exists)
    assert launch_window.get_mapped()
    launch_marker.unlink()
    win.open_control_panel()
    panel = win.panel
    wait_until(panel.get_mapped)
    win.on_panel_input(panel, "keys", 1, "press", True)
    wait_until(lambda: not launch_window.get_mapped())
    win.on_panel_input(panel, "keys", 1, "press", False)
    assert unrelated.get_mapped() and not launch_marker.exists()

    unrelated.destroy()
    app.close_application()
    print(f"{backend}: closed two windows from the selected application and respected its close veto")
    print(f"{backend}: tapped the reassigned Open Application key to launch and held the panel key to close")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["x11", "wayland"], required=True)
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.payload.resolve()), str(Path(__file__).resolve().parent)]
    with tempfile.TemporaryDirectory(prefix="streamlux-close-") as directory:
        work = Path(directory)
        os.environ["XDG_DATA_HOME"] = str(work / "data")
        launch_marker = work / "launched"
        register_fixtures(work / "data", launch_marker)
        exercise(work / "workspace.json", args.desktop, launch_marker)


if __name__ == "__main__":
    main()
