"""Verify that window placement reaches a real window manager."""

import argparse
import json
import os
import subprocess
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
GNOME_TARGET = "dev.streamlux.QaLayout"
GNOME_OTHER = "dev.streamlux.QaOtherSession"
GNOME_CHILD = "dev.streamlux.QaIndependentSession"


def set_gnome_window_id(window, identity):
    import gi

    gi.require_version("GdkWayland", "4.0")
    from gi.repository import GdkWayland

    GdkWayland.WaylandToplevel.set_application_id(window.get_surface(), identity)


def gnome_focused(identity):
    from streamlux.foreground import GNOME_FOCUS, GNOME_FOCUS_PATH, GNOME_SHELL
    from streamlux.ui import Gio, GLib

    connection = Gio.bus_get_sync(Gio.BusType.SESSION)
    _, desktop, window_class = connection.call_sync(
        GNOME_SHELL, GNOME_FOCUS_PATH, GNOME_FOCUS, "GetFocus", None,
        GLib.VariantType.new("(sss)"), Gio.DBusCallFlags.NO_AUTO_START, 2000, None,
    ).unpack()
    return identity.casefold() in {desktop.removesuffix(".desktop").casefold(), window_class.casefold()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["x11", "kde", "gnome"], required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))
    with tempfile.TemporaryDirectory(prefix="streamlux-window-") as directory:
        exercise(Path(directory), args.desktop)


def exercise_session_focus(win, target, wait_until, directory, desktop):
    child_script = """
import sys
from pathlib import Path
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk
window = Gtk.Window(title="Independent focus fixture", default_width=300, default_height=150)
window.connect("notify::is-active", lambda window, _: Path(sys.argv[1]).touch() if window.is_active() else None)
def mapped(window):
    if sys.argv[3]:
        gi.require_version("GdkWayland", "4.0")
        from gi.repository import GdkWayland
        GdkWayland.WaylandToplevel.set_application_id(window.get_surface(), sys.argv[3])
    Path(sys.argv[2]).touch()

window.connect("map", mapped)
window.present()
GLib.MainLoop().run()
"""
    marker = directory / "other-window-focused"
    mapped = directory / "other-window-mapped"
    child = subprocess.Popen([sys.executable, "-I", "-c", child_script, str(marker), str(mapped),
                              GNOME_CHILD if desktop == "gnome" else ""])
    identity = "30458b02-a38e-4e78-9ff2-b2b1ef349070"
    fallback = []

    def request_focus(title):
        results = []
        request = win.window_actions.focus_session(
            identity, title, lambda: fallback.append(True), pids=(os.getpid(),),
        )
        request.callback = results.append
        wait_until(lambda: bool(results))
        assert results == [None], results

    try:
        if desktop == "gnome":
            wait_until(mapped.is_file)
            results = []
            request = win.window_actions.focus_session(
                identity, "Independent focus fixture", lambda: fallback.append(True), pids=(child.pid,),
            )
            request.callback = results.append
            wait_until(lambda: bool(results))
            assert results == [None] and not fallback, (results, fallback)
            wait_until(lambda: gnome_focused(GNOME_CHILD))
        else:
            wait_until(lambda: marker.is_file() and not target.is_active())
        request_focus("No matching caption")
        wait_until(lambda: gnome_focused(GNOME_TARGET) if desktop == "gnome" else target.is_active())
        assert not fallback
        print(f"{desktop}: raised the window by its owning process while an independent window had focus")
        if desktop == "gnome":
            from streamlux.claude_sessions import ClaudeSession
            from streamlux.model import Binding
            from streamlux.ui import GLib, Gtk

            other = Gtk.Window(application=win.get_application(), title="Other window from the same process",
                               default_width=280, default_height=130)
            try:
                other.present()
                wait_until(other.get_mapped)
                set_gnome_window_id(other, GNOME_OTHER)
                request_focus(other.get_title())
                wait_until(lambda: gnome_focused(GNOME_OTHER))
                blocked = subprocess.run(
                    ["gdbus", "call", "--session", "--dest", "org.gnome.Shell", "--object-path",
                     "/dev/streamlux/GnomeFocus", "--method", "dev.streamlux.GnomeFocus.FocusClaudeSession",
                     os.environ["WAYLAND_DISPLAY"], "wrong-token", identity, target.get_title(), f"[{os.getpid()}]"],
                    check=True, capture_output=True, text=True, timeout=4,
                )
                assert "did not allow the Claude Code focus request" in blocked.stdout
                assert gnome_focused(GNOME_OTHER)
                request_focus("No matching caption")
                assert fallback == [True] and gnome_focused(GNOME_OTHER)

                session = ClaudeSession(identity, target.get_title(), str(directory), "Waiting", "", 0, 0)
                def refresh_sessions(done=None):
                    if done is not None:
                        GLib.idle_add(lambda: done((session,)) or GLib.SOURCE_REMOVE)

                with (patch.object(win.claude_sessions, "sessions", (session,)),
                      patch.object(win.claude_sessions, "refresh", side_effect=refresh_sessions),
                      patch("streamlux.ui.session_pids", return_value=(os.getpid(),))):
                    win.trigger(Binding("claude_session", value=identity), 1)
                    wait_until(lambda: gnome_focused(GNOME_TARGET) and not win.window_actions.active)
                target.minimize()
                wait_until(lambda: not gnome_focused(GNOME_TARGET))
                request_focus(target.get_title())
                wait_until(lambda: gnome_focused(GNOME_TARGET))
                assert fallback == [True]
                assert win.window_actions.focus_session(identity, target.get_title(), lambda: None) is None
                print("gnome: rejected an invalid token, resolved shared ownership, and restored the minimized target")
            finally:
                other.destroy()
    finally:
        child.terminate()
        child.wait(timeout=5)


def exercise(directory, desktop):
    from streamlux.layout_editor import WindowLayoutPicker
    from streamlux.action_picker import ActionPicker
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
    picker = next(widget for widget in children if isinstance(widget, ActionPicker))
    picker.set_selected([choice.name for choice in picker.choices]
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
    if desktop == "gnome":
        wait_until(target.get_mapped)
        set_gnome_window_id(target, GNOME_TARGET)
        activated = []
        request = win.window_actions.focus_session(
            "30458b02-a38e-4e78-9ff2-b2b1ef349070", target.get_title(), lambda: activated.append("missing"),
            pids=(os.getpid(),),
        )
        request.callback = activated.append
        wait_until(lambda: bool(activated))
        assert activated == [None], activated
        wait_until(lambda: gnome_focused(GNOME_TARGET))
    else:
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
    if desktop in {"gnome", "kde"}:
        exercise_session_focus(win, target, wait_until, directory, desktop)
    target.destroy()
    app.close_application()


if __name__ == "__main__":
    main()
