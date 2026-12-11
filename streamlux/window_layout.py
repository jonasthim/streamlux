"""Place the focused window through the active desktop's own window manager."""

import json
import socket
import struct
import tempfile
from pathlib import Path
from uuid import uuid4

from gi.repository import Gio, GLib

from .foreground import GNOME_FOCUS, GNOME_SHELL, KWIN, SCRIPTING, is_gnome_wayland
from .x11 import X11Session

LAYOUTS = {"left": "Left half", "right": "Right half", "maximize": "Maximize"}
MAXIMIZED = ("_NET_WM_STATE_MAXIMIZED_VERT", "_NET_WM_STATE_MAXIMIZED_HORZ")
PLACER = "dev.streamlux.WindowPlacement"
PLACER_XML = Gio.DBusNodeInfo.new_for_xml(f"""<node><interface name="{PLACER}">
  <method name="Ready"><arg type="b" direction="out"/></method>
  <method name="Result"><arg type="s" direction="in"/></method>
</interface></node>""")
KWIN_PLACEMENT = """
function complete(message) {
    callDBus(@BUS@, @PATH@, "dev.streamlux.WindowPlacement", "Result", message);
}
function place(ready) {
    if (!ready) return;
    try {
        const w = workspace.activeWindow;
        if (!w || !w.normalWindow || w.fullScreen) {
            complete("Focus a normal window before placing it");
            return;
        }
        if (@LAYOUT@ === "maximize") {
            if (w.maximizable === false || w.maximizeable === false) {
                complete("The focused window cannot be maximized");
                return;
            }
            w.setMaximize(true, true);
        } else {
            if (!w.moveable || !w.resizeable) {
                complete("The focused window cannot be moved and resized");
                return;
            }
            const area = workspace.clientArea(KWin.MaximizeArea, w);
            const half = Math.floor(area.width / 2);
            const right = @LAYOUT@ === "right";
            w.tile = null;
            w.setMaximize(false, false);
            w.frameGeometry = {
                x: area.x + (right ? half : 0), y: area.y,
                width: right ? area.width - half : half, height: area.height
            };
        }
        complete("");
    } catch (error) {
        complete("KDE could not place the focused window. " + String(error));
    }
}
callDBus(@BUS@, @PATH@, "dev.streamlux.WindowPlacement", "Ready", place);
"""


def workarea(display, center):
    monitors = display.get_monitors()
    for index in range(monitors.get_n_items()):
        monitor = monitors.get_item(index)
        scale = monitor.get_scale_factor()
        x, y = (coordinate / scale for coordinate in center)
        rect = monitor.get_geometry()
        if rect.x <= x < rect.x + rect.width and rect.y <= y < rect.y + rect.height:
            area = monitor.get_workarea()
            return area.x * scale, area.y * scale, area.width * scale, area.height * scale
    raise ValueError("Could not locate the focused window on an X11 monitor")


def place_x11(display, operation):
    session = X11Session(display.get_name())
    try:
        window = session.active_window()
        types = session.values(window, "_NET_WM_WINDOW_TYPE") if window else ()
        normal = session.atom("_NET_WM_WINDOW_TYPE_NORMAL")
        if (not window or (types and normal not in types)
                or session.atom("_NET_WM_STATE_FULLSCREEN") in session.values(window, "_NET_WM_STATE")):
            raise ValueError("Focus a normal window before placing it")
        supported = session.values(session.root, "_NET_SUPPORTED")
        required = ("_NET_WM_STATE", *MAXIMIZED) if operation == "maximize" else ("_NET_MOVERESIZE_WINDOW",)
        if any(session.atom(name) not in supported for name in required):
            raise ValueError("The X11 window manager cannot place the focused window")
        if operation == "maximize":
            session.send(window, "_NET_WM_STATE", 1, *(session.atom(name) for name in MAXIMIZED), 1, 0)
        else:
            x, y, width, height = workarea(display, session.window_center(window))
            half = width // 2
            if operation == "right":
                x += half
                half = width - half
            extents = session.values(window, "_NET_FRAME_EXTENTS")
            left, right, top, bottom = extents if len(extents) == 4 else (0, 0, 0, 0)
            session.send(window, "_NET_WM_STATE", 0, *(session.atom(name) for name in MAXIMIZED), 1, 0)
            # Ask for the client size, with a northwest frame anchor and all geometry fields present.
            session.send(window, "_NET_MOVERESIZE_WINDOW", 0x1F01, x, y,
                         max(1, half - left - right), max(1, height - top - bottom))
        session.flush()
    finally:
        session.close()


class WindowRequest:
    def __init__(self, released):
        self.callback = None
        self.released = released
        self.cleanup = None
        self.done = False
        self.timeout = GLib.timeout_add_seconds(5, self.timed_out)

    def timed_out(self):
        self.timeout = None
        self.finish("The window placement request timed out")
        return GLib.SOURCE_REMOVE

    def finish(self, error):
        if self.done:
            return
        self.done = True
        if self.timeout is not None:
            GLib.source_remove(self.timeout)
        if self.cleanup is not None:
            self.cleanup()
        self.released(self)
        if self.callback is not None:
            self.callback(error)

    def cancel(self):
        self.callback = None
        self.finish(None)


def place_gnome(bus, display, operation, request):
    def received(connection, result):
        try:
            error, = connection.call_finish(result).unpack()
        except GLib.Error:
            error = "Install or reload the Streamlux GNOME integration to place windows"
        request.finish(error or None)

    bus.call(GNOME_SHELL, "/dev/streamlux/GnomeFocus", GNOME_FOCUS, "PlaceWindow",
             GLib.Variant("(ss)", (display.get_name(), operation)), GLib.VariantType.new("(s)"),
             Gio.DBusCallFlags.NO_AUTO_START, 3000, None, received)


def compositor_pid(display):
    path = Path(GLib.get_user_runtime_dir()) / display.get_name()
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(.25)
        connection.connect(str(path))
        credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        pid, _, _ = struct.unpack("3i", credentials)
    return pid


def place_kwin(bus, display, operation, request):
    dbus = "org.freedesktop.DBus"
    expected_pid = compositor_pid(display)

    def owner_received(connection, result):
        if request.done:
            return
        try:
            owner, = connection.call_finish(result).unpack()
            connection.call(dbus, "/org/freedesktop/DBus", dbus, "GetConnectionUnixProcessID",
                            GLib.Variant("(s)", (owner,)), GLib.VariantType.new("(u)"),
                            Gio.DBusCallFlags.NO_AUTO_START, 1000, None, lambda conn, res: identified(owner, conn, res))
        except GLib.Error:
            request.finish("Window placement needs KDE Plasma or the Streamlux GNOME integration on Wayland")

    def identified(owner, connection, result):
        if request.done:
            return
        try:
            actual_pid, = connection.call_finish(result).unpack()
            if expected_pid != actual_pid:
                raise ValueError("KDE window placement belongs to a different display")
            run_kwin(connection, owner, operation, request)
        except (OSError, ValueError, GLib.Error) as error:
            request.finish(str(error))

    bus.call(dbus, "/org/freedesktop/DBus", dbus, "GetNameOwner", GLib.Variant("(s)", (KWIN,)),
             GLib.VariantType.new("(s)"), Gio.DBusCallFlags.NO_AUTO_START, 1000, None, owner_received)


def run_kwin(bus, owner, operation, request):
    token = uuid4().hex
    path = f"/dev/streamlux/WindowPlacement/{token}"
    name = f"streamlux-window-{token}"

    def call(path, interface, method, params, callback=None):
        bus.call(owner, path, interface, method, params, None, Gio.DBusCallFlags.NO_AUTO_START, 2500, None, callback)

    def receive(_bus, sender, _path, _interface, method, parameters, invocation):
        if sender != owner:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "Only KWin can place the window")
        elif method == "Ready":
            invocation.return_value(GLib.Variant("(b)", (not request.done,)))
        else:
            invocation.return_value(None)
            request.finish(parameters.unpack()[0] or None)

    source = KWIN_PLACEMENT.replace("@BUS@", json.dumps(bus.get_unique_name()))
    source = source.replace("@PATH@", json.dumps(path)).replace("@LAYOUT@", json.dumps(operation))
    with tempfile.NamedTemporaryFile(mode="w", prefix="streamlux-window-", suffix=".js", delete=False) as file:
        source_path = Path(file.name)
        file.write(source)
    try:
        registration = bus.register_object(path, PLACER_XML.interfaces[0], receive)
    except GLib.Error:
        source_path.unlink(missing_ok=True)
        raise

    def cleanup():
        bus.unregister_object(registration)
        call("/Scripting", SCRIPTING, "unloadScript", GLib.Variant("(s)", (name,)))
        source_path.unlink(missing_ok=True)

    def started(connection, result):
        try:
            connection.call_finish(result)
        except GLib.Error:
            request.finish("KDE could not start the window placement script")

    def loaded(connection, result):
        if request.done:
            return
        try:
            index, = connection.call_finish(result).unpack()
            if index < 0:
                raise ValueError("KDE declined the window placement script")
            call(f"/Scripting/Script{index}", "org.kde.kwin.Script", "run", None, started)
        except (GLib.Error, ValueError):
            request.finish("KDE could not load the window placement script")

    request.cleanup = cleanup
    call("/Scripting", SCRIPTING, "loadScript", GLib.Variant("(ss)", (str(source_path), name)), loaded)


class WindowActions:
    def __init__(self, display):
        self.display = display
        self.active = set()

    def place(self, operation):
        if operation not in LAYOUTS:
            raise ValueError("Choose a placement for the focused window")
        backend = type(self.display).__name__.casefold()
        if "x11" in backend:
            place_x11(self.display, operation)
            return None
        if "wayland" not in backend:
            raise ValueError("Window placement needs X11, KDE Wayland or GNOME Wayland")
        bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        request = WindowRequest(self.active.discard)
        self.active.add(request)
        try:
            if is_gnome_wayland(self.display):
                place_gnome(bus, self.display, operation, request)
            else:
                place_kwin(bus, self.display, operation, request)
        except (OSError, GLib.Error):
            request.cancel()
            raise
        return request

    def close(self):
        for request in tuple(self.active):
            request.cancel()
