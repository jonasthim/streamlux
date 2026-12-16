"""Exercise app launch, window activation, and normal close requests."""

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
FOCUS = "dev.streamlux.QaFocusApp"


def register_fixtures(data_home, launch_marker):
    applications = data_home / "applications"
    applications.mkdir(parents=True, exist_ok=True)
    # Give the editor and panel their own desktop entry before GNOME can
    # associate their windows with another fixture from the same process.
    (applications / "dev.streamlux.Streamlux.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Streamlux\nExec=/usr/bin/true\nStartupWMClass=dev.streamlux.Streamlux\n")
    for identity, title in ((TARGET, "Close fixture"), (OTHER, "Keep fixture"), (ABSENT, "Absent fixture"),
                            (FOCUS, "Focus fixture")):
        command = f'/usr/bin/touch "{launch_marker}"' if identity != OTHER else "/usr/bin/true"
        (applications / (identity + ".desktop")).write_text(
            f"[Desktop Entry]\nType=Application\nName={title}\nExec={command}\nStartupWMClass={identity}\n")


def exercise(path, backend, launch_marker):
    from streamlux.applications import (
        ApplicationChooser,
        ApplicationField,
        ApplicationFocusField,
    )
    from streamlux.action_picker import ActionPicker
    from streamlux.model import Binding, Store
    from streamlux.sequence_editor import SequenceEditor
    from streamlux.ui import Application, Gio, GLib, Gtk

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
        raise AssertionError(f"Application window test timed out. {win.activity[-6:]}")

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
    choose = next(widget for widget in children if isinstance(widget, ActionPicker))
    choose.set_selected([choice.name for choice in choose.choices].index("Close application windows"))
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
    gnome = "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")
    if gnome:
        token = Path(os.environ["XDG_RUNTIME_DIR"]) / f"streamlux-window-{os.environ['WAYLAND_DISPLAY']}.token"
        assert token.stat().st_mode & 0o777 == 0o600
        denied = subprocess.run(
            ["gdbus", "call", "--session", "--dest", "org.gnome.Shell", "--object-path", "/dev/streamlux/GnomeFocus",
             "--method", "dev.streamlux.GnomeFocus.CloseWindows", os.environ["WAYLAND_DISPLAY"], TARGET + ".desktop", ""],
            check=True, capture_output=True, text=True, timeout=3).stdout
        assert "did not allow the window close request" in denied, denied
        denied = subprocess.run(
            ["gdbus", "call", "--session", "--dest", "org.gnome.Shell", "--object-path", "/dev/streamlux/GnomeFocus",
             "--method", "dev.streamlux.GnomeFocus.FocusApplication", os.environ["WAYLAND_DISPLAY"], FOCUS + ".desktop", ""],
            check=True, capture_output=True, text=True, timeout=3).stdout
        assert "did not allow the application focus request" in denied, denied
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
    win.profile.page.keys[address] = Binding("app", settings={
        "app_name": "Focus fixture", "long_press": "quit", "bring_to_front": True,
    })
    win.pick("keys", address)
    children = list(win.editor)
    hold = next(widget for widget in children if isinstance(widget, Gtk.CheckButton)
                and "Hold to close" in (widget.get_label() or ""))
    assert hold.get_visible() and hold.get_active()
    focus = next(widget for widget in children if isinstance(widget, ApplicationFocusField))
    assert focus.get_visible() and focus.get_active()
    field = next(widget for widget in children if isinstance(widget, ApplicationField))
    field.emit("clicked")
    chooser = next(item for item in Gtk.Window.list_toplevels() if isinstance(item, ApplicationChooser))
    assert chooser.search.get_text() == "Focus fixture"
    chooser.search.emit("activate")
    next(widget for widget in children if isinstance(widget, Gtk.Button)
         and widget.get_label() == "Save binding").emit("clicked")
    mapped = Store(path).load().profile.page.keys[address]
    assert mapped.value == FOCUS + ".desktop" and mapped.settings["long_press"] == "quit"

    sequence_editor = SequenceEditor(win, [mapped, Binding("brightness", value="10")], lambda *_: None)
    step_focus = next(widget for widget in sequence_editor.rows.get_first_child()
                      if isinstance(widget, ApplicationFocusField))
    assert step_focus.get_visible() and step_focus.get_active()
    step_focus.set_active(False)
    assert sequence_editor.read_steps(validate=True)[0].settings["focus_existing"] is False
    step_focus.set_active(True)
    focus_sequence = Binding("sequence", "Focus then brighten", steps=sequence_editor.read_steps(validate=True))
    sequence_editor.destroy()

    win.trigger(Binding("app", value=ABSENT + ".desktop", settings={"focus_existing": True}), 1)
    wait_until(launch_marker.exists)
    launch_marker.unlink()

    focus_app = Gtk.Application(application_id=FOCUS)
    focus_app.register(None)
    launch_window = window(focus_app, "Launch fixture window")

    def app_focused():
        if not gnome:
            return launch_window.is_active()
        # A headless GNOME compositor has a focused window even when GTK has no keyboard seat.
        bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        name, desktop_id, _ = bus.call_sync(
            "org.gnome.Shell", "/dev/streamlux/GnomeFocus", "dev.streamlux.GnomeFocus", "GetFocus", None,
            GLib.VariantType.new("(sss)"), Gio.DBusCallFlags.NO_AUTO_START, 1000, None,
        ).unpack()
        assert name == os.environ["WAYLAND_DISPLAY"]
        return desktop_id == FOCUS + ".desktop"

    win.trigger(mapped, 1)
    wait_until(lambda: app_focused() and not win.window_actions.active)
    launch_window.minimize()
    unrelated.present()
    wait_until(lambda: not app_focused())
    focus_before_next = []
    dispatch = win.sequences.dispatch

    def observe_dispatch(step, *args, **kwargs):
        if step.kind == "brightness":
            focus_before_next.append(app_focused())
        return dispatch(step, *args, **kwargs)

    win.sequences.dispatch = observe_dispatch
    win.trigger(focus_sequence, 1)
    wait_until(lambda: app_focused() and ("Focus then brighten completed", False) in win.activity)
    win.sequences.dispatch = dispatch
    assert focus_before_next == [True] and win.workspace.brightness == 70 and not launch_marker.exists()

    win.pick("keys", address)
    children = list(win.editor)
    focus = next(widget for widget in children if isinstance(widget, ApplicationFocusField))
    focus.set_active(False)
    next(widget for widget in children if isinstance(widget, Gtk.Button)
         and widget.get_label() == "Save binding").emit("clicked")
    assert Store(path).load().profile.page.keys[address].settings["focus_existing"] is False
    win.on_hardware("keys", 1, "press", True)
    win.on_hardware("keys", 1, "press", False)
    wait_until(launch_marker.exists)
    launch_marker.unlink()

    win.open_control_panel()
    panel = win.panel
    wait_until(panel.get_mapped)
    panel.hide_after_action.set_active(True)
    pressed = SimpleNamespace(set_state=lambda _state: None)
    panel.key_pressed(pressed, 1, 0, 0, 1)
    wait_until(lambda: not launch_window.get_mapped())
    assert panel.get_visible()
    panel.key_released(pressed, 1, 0, 0, 1)
    wait_until(lambda: not panel.get_visible())
    assert unrelated.get_mapped() and not launch_marker.exists()

    unrelated.destroy()
    app.close_application()
    print(f"{backend}: closed two windows from the selected application and respected its close veto")
    print(f"{backend}: tapped the reassigned Open Application key to launch and held the panel key to close")
    print(f"{backend}: launched when absent, restored a minimized app before the sequence advanced, and honored the focus override")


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
