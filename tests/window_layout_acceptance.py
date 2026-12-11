"""Verify that window placement reaches a real window manager."""

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

KWIN_GEOMETRY = """
const w = workspace.activeWindow;
const rect = w.frameGeometry;
callDBus(@BUS@, @PATH@, "dev.streamlux.WindowPlacement", "Result",
    JSON.stringify([rect.x, rect.y, rect.width, rect.height]));
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["x11", "kde", "gnome"], required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))
    with tempfile.TemporaryDirectory(prefix="streamlux-window-") as directory:
        exercise(Path(directory), args.desktop)


def exercise(directory, desktop):
    from streamlux.layout_editor import WindowLayoutPicker
    from streamlux.model import Binding, Store
    from streamlux.ui import Application, Gio, GLib, Gtk
    from streamlux.window_layout import WindowRequest, place_kwin
    from streamlux.x11 import X11Session

    app = Application(SimpleNamespace(config=directory / "workspace.json", preview=True, background=False))
    app.register(None)
    app.activate()
    win = app.window
    context = GLib.MainContext.default()

    def wait_until(predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.01)
        raise AssertionError(f"Window-placement fixture timed out: {win.activity[-8:]}")

    wait_until(win.get_mapped)
    win.pick("keys", "0,0")
    children = list(win.editor)
    picker = next(widget for widget in children if isinstance(widget, Gtk.DropDown))
    options = picker.get_model()
    picker.set_selected([options.get_string(index) for index in range(options.get_n_items())]
                        .index("Place focused window"))
    layout = next(widget for widget in children if isinstance(widget, WindowLayoutPicker))
    layout.set_selected(0)
    save = next(widget for widget in children if isinstance(widget, Gtk.Button) and widget.get_label() == "Save binding")
    save.emit("clicked")
    saved = Store(win.store.path).load().profile.page.keys["0,0"]
    assert (saved.kind, saved.value) == ("window_layout", "left")
    win.workspace.keep_running = True
    win.close()

    target = Gtk.Window(application=app, title="Window Placement Fixture", decorated=False,
                        default_width=360, default_height=240)
    target.present()
    wait_until(lambda: target.get_mapped() and target.is_active())
    display = target.get_display()
    monitor = display.get_monitor_at_surface(target.get_surface())
    area = monitor.get_workarea() if desktop == "x11" else monitor.get_geometry()

    def size():
        return target.get_surface().get_width(), target.get_surface().get_height()

    def position():
        if desktop == "x11":
            session = X11Session(display.get_name())
            try:
                center, _ = session.window_center(session.active_window())
                return round(center / monitor.get_scale_factor() - size()[0] / 2)
            finally:
                session.close()
        if desktop == "kde":
            observed = []
            bus = Gio.bus_get_sync(Gio.BusType.SESSION)
            request = WindowRequest(lambda _: None)
            request.callback = observed.append
            with patch("streamlux.window_layout.KWIN_PLACEMENT", KWIN_GEOMETRY):
                place_kwin(bus, display, "left", request)
                wait_until(lambda: bool(observed))
            return json.loads(observed[0])[0]
        return None

    def wait_half():
        try:
            wait_until(lambda: abs(size()[0] - area.width // 2) <= 1 and size()[1] >= area.height - 44)
        except AssertionError as error:
            raise AssertionError(f"{error}. Observed size {size()} on an area of {(area.width, area.height)}") from error

    win.on_hardware("keys", 0, "press", True)
    wait_half()
    left = position()
    win.trigger(Binding("sequence", "Right placement", steps=[
        Binding("window_layout", value="right"), Binding("brightness", value="-10")]), 1)
    wait_until(lambda: not win.sequences.active)
    assert win.workspace.brightness == 60 and ("Right placement completed", False) in win.activity
    wait_half()
    if desktop != "gnome":
        right = area.x + area.width // 2
        try:
            wait_until(lambda: abs(position() - right) <= 1)
        except AssertionError as error:
            raise AssertionError(f"{error}. Expected x={right}, observed {position()}. Initial left: {left}") from error
        assert abs(left - area.x) <= 1, left
    win.trigger(Binding("window_layout", value="maximize"), 1)
    if desktop == "x11":
        def x11_maximized():
            session = X11Session(display.get_name())
            try:
                supported = session.values(session.active_window(), "_NET_WM_STATE")
                return all(session.atom(f"_NET_WM_STATE_MAXIMIZED_{axis}") in supported for axis in ("VERT", "HORZ"))
            finally:
                session.close()
        wait_until(x11_maximized)
    else:
        wait_until(target.is_maximized)
    win.trigger(Binding("window_layout", value="maximize"), 1)
    wait_until(lambda: not win.window_actions.active)
    assert x11_maximized() if desktop == "x11" else target.is_maximized()
    win.trigger(Binding("window_layout", value="left"), 1)
    wait_half()
    if desktop != "gnome":
        wait_until(lambda: abs(position() - area.x) <= 1)
    print(f"{desktop}: placed a focused GTK window on both halves and maximized it twice")
    target.destroy()
    app.close_application()


if __name__ == "__main__":
    main()
