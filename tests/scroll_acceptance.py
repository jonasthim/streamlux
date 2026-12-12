"""Save wheel bindings and deliver scroll events into a private GTK window."""

import argparse
import ctypes
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def warp_x11(surface):
    import gi

    gi.require_version("GdkX11", "4.0")
    from gi.repository import GdkX11

    x11 = ctypes.CDLL("libX11.so.6")
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XWarpPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int,
                                ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ctypes.c_int]
    connection = x11.XOpenDisplay(None)
    assert connection
    try:
        x11.XWarpPointer(connection, 0, GdkX11.X11Surface.get_xid(surface), 0, 0, 0, 0, 80, 80)
    finally:
        x11.XCloseDisplay(connection)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["x11", "wayland"], required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))
    sys.path.insert(0, str(Path(__file__).resolve().parent))

    import gi
    from StreamDeck.Devices.StreamDeckPlus import StreamDeckPlus
    from usb_fixture import ReportTransport

    gi.require_version("Gtk", "4.0")
    from streamlux.hardware import DeviceIdentity, Hardware
    from streamlux.model import Binding
    from streamlux.portal_keyboard import DESKTOP, DESTINATION, REMOTE, Gio, GLib
    from streamlux.scroll_editor import ScrollField
    from streamlux.ui import Application, Gtk

    context = GLib.MainContext.default()
    events = []
    entered = []

    class WheelTransport(ReportTransport):
        def write(self, _report):
            pass

        def write_feature(self, _report):
            pass

    transport = WheelTransport("wheel-fixture-plus")
    connected = [StreamDeckPlus(transport)]

    def hardware(dispatch, on_event):
        manager = Hardware(dispatch, on_event, identity=lambda deck: DeviceIdentity(deck.id(), 0x0FD9, 0x0084, "wheel"))
        manager.manager = SimpleNamespace(enumerate=lambda: connected)
        return manager

    def send(group, index, mode, amount):
        report = bytearray(14)
        if group == "keys":
            report[4 + index] = amount
        else:
            report[1], report[4], report[5 + index] = 3, int(mode == "turn"), amount % 256
        transport.reports.put(bytes(report))

    def wait_until(predicate):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.015)
        status = win.shortcut_access.get_text() if args.desktop == "wayland" else ""
        raise RuntimeError(f"Mouse wheel timed out. {events} {win.activity[-5:]} {status}")

    def scroll(_controller, dx, dy):
        events.append((dx, dy))
        return True

    def edit(group, address, direction, steps, held=None):
        win.pick(group, address)
        children = list(win.editor)
        pick = next(widget for widget in children if isinstance(widget, Gtk.DropDown)
                    and any(item.get_string() == "Mouse wheel" for item in widget.get_model()))
        pick.set_selected(next(i for i, item in enumerate(pick.get_model()) if item.get_string() == "Mouse wheel"))
        field = next(widget for widget in children if isinstance(widget, ScrollField))
        assert field.get_visible()
        field.direction.set_selected(field.directions.index(direction))
        field.steps.set_value(steps)
        if held is not None:
            field.held_direction.set_selected(field.held_directions.index(held))
        next(widget for widget in children if isinstance(widget, Gtk.Button)
             and widget.get_label() == "Save binding").emit("clicked")

    def expect(group, index, mode, amount, vector):
        events.clear()
        send(group, index, mode, amount)
        wait_until(lambda: (sum(dx for dx, _ in events), sum(dy for _, dy in events)) == vector)

    with tempfile.TemporaryDirectory(prefix="streamlux-wheel-") as directory:
        workspace = Path(directory) / "workspace.json"
        app = Application(SimpleNamespace(config=workspace, preview=False, background=False))
        with patch("streamlux.ui.Hardware", side_effect=hardware):
            app.register(None)
            app.activate()
        win = app.window
        try:
            wait_until(win.get_mapped)
            assert args.desktop in type(win.get_display()).__name__.casefold()
            wait_until(lambda: win.hardware.last.get(0) is not None)
            unassigned_face = win.hardware.last[0]
            edit("keys", "0,0", "down", 2)
            edit("dials", "0:ccw", "down", 2, "left")
            edit("dials", "0:cw", "up", 1, "right")
            saved = win.page.dial_binding(0, "ccw")
            assert (saved.kind, saved.value, saved.settings) == (
                "scroll", "down", {"wheel_steps": 2, "wheel_held_direction": "left"})
            wait_until(lambda: win.hardware.last[0] != unassigned_face and win.hardware.last_strip is not None)
            if args.desktop == "wayland":
                win.show_view("settings")
                win.allow_mouse_wheel.set_active(True)
                win.allow_shortcuts(None)
                wait_until(lambda: win.keyboard.portal.pointer_enabled)

            target = Gtk.Window(application=app, title="Wheel acceptance recipient",
                                default_width=400, default_height=300)
            controller = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.BOTH_AXES)
            controller.connect("scroll", scroll)
            target.add_controller(controller)
            motion = Gtk.EventControllerMotion()
            motion.connect("enter", lambda *_: entered.append(True))
            target.add_controller(motion)
            if args.desktop == "wayland":
                target.fullscreen()
            target.present()
            wait_until(target.get_mapped)
            if args.desktop == "x11":
                warp_x11(target.get_surface())
            else:
                wait_until(target.is_fullscreen)
                portal = win.keyboard.portal
                portal.bus.call_sync(DESTINATION, DESKTOP, REMOTE, "NotifyPointerMotion",
                                     GLib.Variant("(oa{sv}dd)", (portal.session, {}, 350.0, 250.0)), None,
                                     Gio.DBusCallFlags.NONE, 3000)
            wait_until(lambda: bool(entered))
            expect("keys", 0, "press", 1, (0, 2))
            expect("dials", 0, "turn", -2, (0, 4))
            expect("dials", 0, "turn", 3, (0, -3))
            send("dials", 0, "press", 1)
            expect("dials", 0, "turn", -2, (-4, 0))
            expect("dials", 0, "turn", 3, (3, 0))
            send("dials", 0, "press", 0)
            expect("dials", 0, "turn", 2, (0, -2))
            send("dials", 0, "press", 1)
            wait_until(lambda: 0 in win.hardware.held_dials)
            connected.clear()
            win.scan(now=True)
            wait_until(lambda: win.hardware.deck is None)
            transport = WheelTransport("wheel-fixture-plus")
            connected.append(StreamDeckPlus(transport))
            win.scan(now=True)
            wait_until(lambda: win.hardware.deck is connected[0] and win.hardware.last.get(0) is not None)
            expect("dials", 0, "turn", -1, (0, 2))
            events.clear()
            win.trigger(Binding("sequence", "Wheel acceptance", steps=[Binding("scroll", value="up")]), 1)
            wait_until(lambda: not win.sequences.active and bool(events))
            assert ("Wheel acceptance completed", False) in win.activity, win.activity
            assert events == [(0, -1)], events
            target.destroy()
        finally:
            app.close_application()
    print(f"{args.desktop}: scrolled in four directions with a key, held dial turn and sequence, then reconnected")


if __name__ == "__main__":
    main()
