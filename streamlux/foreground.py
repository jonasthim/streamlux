"""Identify the focused application on X11 and KDE Wayland."""

import ctypes
import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from gi.repository import Gio, GLib

from .applications import desktop_application

KWIN = "org.kde.KWin"
SCRIPTING = "org.kde.kwin.Scripting"
OBSERVER = "dev.streamlux.Foreground"
GNOME_FOCUS = "dev.streamlux.GnomeFocus"
GNOME_SHELL = "org.gnome.Shell"
OBSERVE_XML = Gio.DBusNodeInfo.new_for_xml(f"""<node><interface name="{OBSERVER}">
  <method name="Changed"><arg type="s" direction="in"/></method>
</interface></node>""")
KWIN_SCRIPT = """
let active = null;
let sequence = 0;
function report() {
    const observation = JSON.stringify([++sequence, active ? String(active.desktopFileName || "") : "",
                                        active ? String(active.resourceClass) : ""]);
    callDBus("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
        "NameHasOwner", @OWNER@, (present) => {
            if (present) {
                callDBus(@OWNER@, @PATH@, "dev.streamlux.Foreground", "Changed", observation);
            } else {
                callDBus("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "unloadScript", @NAME@);
            }
        });
}
function changed() {
    if (active) {
        active.windowClassChanged.disconnect(report);
        if (active.desktopFileNameChanged) active.desktopFileNameChanged.disconnect(report);
    }
    active = workspace.activeWindow;
    if (active) {
        active.windowClassChanged.connect(report);
        if (active.desktopFileNameChanged) active.desktopFileNameChanged.connect(report);
    }
    report();
}
workspace.windowActivated.connect(changed);
changed();
"""


def desktop_key(value):
    return value.rsplit("/", 1)[-1].removesuffix(".desktop").casefold()


@dataclass(frozen=True)
class Identity:
    desktop: str = ""
    window_class: str = ""


def match_profile(profiles, identity):
    if identity is None:
        return None
    linked = [profile for profile in profiles if profile.application_id]
    desktop = desktop_key(identity.desktop)
    if desktop:
        exact = [profile for profile in linked if desktop_key(profile.application_id) == desktop]
        if exact:
            return exact[0] if len(exact) == 1 else None
        # A registered desktop ID can distinguish windows that share the same class.
        desktop_id = identity.desktop.rsplit("/", 1)[-1].removesuffix(".desktop") + ".desktop"
        if desktop_application(desktop_id) is not None:
            return None
    window_class = identity.window_class.casefold()
    if not window_class:
        return None
    matches = []
    for profile in linked:
        app = desktop_application(profile.application_id)
        startup_class = app.get_startup_wm_class() if app is not None else None
        if window_class in {desktop_key(profile.application_id), (startup_class or "").casefold()}:
            matches.append(profile)
    return matches[0] if len(matches) == 1 else None


class XcbScreenIterator(ctypes.Structure):
    _fields_ = [("screen", ctypes.POINTER(ctypes.c_uint32)), ("remaining", ctypes.c_int), ("index", ctypes.c_int)]


class XcbCookie(ctypes.Structure):
    _fields_ = [("sequence", ctypes.c_uint)]


class XcbAtomReply(ctypes.Structure):
    _fields_ = [("header", ctypes.c_uint32 * 2), ("atom", ctypes.c_uint32)]


class XcbPropertyReply(ctypes.Structure):
    _fields_ = [("response", ctypes.c_uint8), ("format", ctypes.c_uint8), ("sequence", ctypes.c_uint16),
                ("length", ctypes.c_uint32), ("type", ctypes.c_uint32)]


class X11Focus:
    def __init__(self, display, changed):
        xcb = self.xcb = ctypes.CDLL("libxcb.so.1")
        self.free = ctypes.CDLL(None).free
        self.free.argtypes = [ctypes.c_void_p]
        self.free.restype = None
        pointer, integer = ctypes.c_void_p, ctypes.c_uint32
        for name, result, arguments in (
            ("connect", pointer, (ctypes.c_char_p, ctypes.POINTER(ctypes.c_int))),
            ("disconnect", None, (pointer,)),
            ("connection_has_error", ctypes.c_int, (pointer,)),
            ("get_setup", pointer, (pointer,)),
            ("setup_roots_iterator", XcbScreenIterator, (pointer,)),
            ("screen_next", None, (ctypes.POINTER(XcbScreenIterator),)),
            ("intern_atom", XcbCookie, (pointer, ctypes.c_uint8, ctypes.c_uint16, ctypes.c_char_p)),
            ("intern_atom_reply", ctypes.POINTER(XcbAtomReply), (pointer, XcbCookie, pointer)),
            ("get_property", XcbCookie, (pointer, ctypes.c_uint8, integer, integer, integer, integer, integer)),
            ("get_property_reply", ctypes.POINTER(XcbPropertyReply), (pointer, XcbCookie, pointer)),
            ("get_property_value", pointer, (ctypes.POINTER(XcbPropertyReply),)),
            ("get_property_value_length", ctypes.c_int, (ctypes.POINTER(XcbPropertyReply),)),
        ):
            function = getattr(xcb, "xcb_" + name)
            function.restype = result
            function.argtypes = arguments
        screen = ctypes.c_int()
        self.connection = xcb.xcb_connect(display.encode(), ctypes.byref(screen))
        if xcb.xcb_connection_has_error(self.connection):
            xcb.xcb_disconnect(self.connection)
            raise OSError("Could not observe the X11 display")
        roots = xcb.xcb_setup_roots_iterator(xcb.xcb_get_setup(self.connection))
        for _ in range(screen.value):
            xcb.xcb_screen_next(ctypes.byref(roots))
        self.root = roots.screen[0]
        self.atoms = {name: self.atom(name) for name in (
            "_NET_ACTIVE_WINDOW", "_GTK_APPLICATION_ID", "_KDE_NET_WM_DESKTOP_FILE", "WM_CLASS")}
        self.changed = changed
        self.source = GLib.timeout_add(220, self.poll)

    def atom(self, name):
        code = name.encode()
        cookie = self.xcb.xcb_intern_atom(self.connection, False, len(code), code)
        reply = self.xcb.xcb_intern_atom_reply(self.connection, cookie, None)
        try:
            return reply.contents.atom if reply else 0
        finally:
            self.free(reply)

    def property(self, window, name, size):
        atom = self.atoms[name]
        if not atom:
            return b""
        xcb = self.xcb
        cookie = xcb.xcb_get_property(self.connection, False, window, atom, 0, 0, 256)
        reply = xcb.xcb_get_property_reply(self.connection, cookie, None)
        try:
            if not reply or reply.contents.format != size:
                return b""
            return ctypes.string_at(xcb.xcb_get_property_value(reply), xcb.xcb_get_property_value_length(reply))
        finally:
            self.free(reply)

    def poll(self):
        if self.xcb.xcb_connection_has_error(self.connection):
            self.changed(None, "X11 focus detection is unavailable")
            return True
        active = self.property(self.root, "_NET_ACTIVE_WINDOW", 32)
        window = int.from_bytes(active[:4], byteorder=sys.byteorder)
        identity = Identity()
        if window:
            desktop = (self.property(window, "_GTK_APPLICATION_ID", 8)
                       or self.property(window, "_KDE_NET_WM_DESKTOP_FILE", 8))
            classes = self.property(window, "WM_CLASS", 8).split(b"\0")
            window_class = classes[1] if len(classes) > 1 else classes[0]
            identity = Identity(desktop.rstrip(b"\0").decode(errors="replace"),
                                window_class.decode(errors="replace"))
        self.changed(identity, "")
        return True

    def close(self):
        GLib.source_remove(self.source)
        self.xcb.xcb_disconnect(self.connection)


class KWinFocus:
    def __init__(self, changed):
        self.changed = changed
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        token = uuid4().hex
        self.name = f"streamlux-focus-{token}"
        self.path = f"/dev/streamlux/Foreground/{token}"
        self.owner = ""
        self.sequence = 0
        self.pending_files = set()
        self.registration = self.bus.register_object(self.path, OBSERVE_XML.interfaces[0], self.observe)
        self.watch = Gio.bus_watch_name_on_connection(self.bus, KWIN, Gio.BusNameWatcherFlags.NONE,
                                                      self.appeared, self.vanished)

    def call(self, owner, path, interface, method, params, callback=None):
        self.bus.call(owner, path, interface, method, params, None, Gio.DBusCallFlags.NONE, 3000, None, callback)

    def appeared(self, _bus, _name, owner):
        self.owner, self.sequence = owner, 0
        script = KWIN_SCRIPT.replace("@OWNER@", json.dumps(self.bus.get_unique_name()))
        script = script.replace("@PATH@", json.dumps(self.path)).replace("@NAME@", json.dumps(self.name))
        try:
            with tempfile.NamedTemporaryFile(mode="w", prefix="streamlux-focus-", suffix=".js", delete=False) as file:
                file.write(script)
            path = Path(file.name)
            self.pending_files.add(path)
        except OSError:
            self.changed(None, "Could not prepare KDE focus detection")
            return

        def loaded(bus, result):
            try:
                script_id, = bus.call_finish(result).unpack()
                if script_id < 0:
                    raise ValueError("KWin declined the focus script")
            except (GLib.Error, ValueError):
                self.remove_script(path)
                if self.owner == owner:
                    self.changed(None, "KDE focus detection could not start")
                return
            if self.owner == owner:
                self.call(owner, f"/Scripting/Script{script_id}", "org.kde.kwin.Script", "run", None, started)
            else:
                self.remove_script(path)

        def started(bus, result):
            self.remove_script(path)
            try:
                bus.call_finish(result)
            except GLib.Error:
                if self.owner == owner:
                    self.changed(None, "KDE focus detection could not start")

        self.call(owner, "/Scripting", SCRIPTING, "loadScript", GLib.Variant("(ss)", (str(path), self.name)), loaded)

    def vanished(self, _bus, _name):
        self.owner = ""
        self.changed(None, "Wayland focus detection requires KDE Plasma or GNOME integration")

    def remove_script(self, path):
        self.pending_files.discard(path)
        path.unlink(missing_ok=True)

    def observe(self, _bus, sender, _path, _interface, _method, parameters, invocation):
        if sender != self.owner:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "Only KWin can report focus")
            return
        try:
            sequence, desktop, window_class = json.loads(parameters.unpack()[0])
            if type(sequence) is not int or not isinstance(desktop, str) or not isinstance(window_class, str):
                raise ValueError("Invalid focus observation")
        except (TypeError, ValueError):
            invocation.return_dbus_error("org.freedesktop.DBus.Error.InvalidArgs", "Invalid focus observation")
            return
        invocation.return_value(None)
        if sequence > self.sequence:
            self.sequence = sequence
            self.changed(Identity(desktop, window_class), "")

    def close(self):
        Gio.bus_unwatch_name(self.watch)
        self.bus.unregister_object(self.registration)
        if self.owner:
            self.call(self.owner, "/Scripting", SCRIPTING, "unloadScript", GLib.Variant("(s)", (self.name,)))
            self.owner = ""
        for path in self.pending_files.copy():
            self.remove_script(path)


def is_gnome_wayland(display):
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").casefold().split(":")
    return "wayland" in type(display).__name__.casefold() and "gnome" in desktop


class GnomeFocus:
    def __init__(self, display, changed):
        self.display = display
        self.changed = changed
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.handle = Gio.Cancellable()
        self.pending = False
        self.source = GLib.timeout_add(250, self.poll)
        self.poll()

    def poll(self):
        if not self.pending:
            self.pending = True
            self.bus.call(GNOME_SHELL, "/dev/streamlux/GnomeFocus", GNOME_FOCUS, "GetFocus", None,
                          GLib.VariantType.new("(sss)"), Gio.DBusCallFlags.NO_AUTO_START, 1100, self.handle,
                          self.received)
        return True

    def received(self, bus, result):
        self.pending = False
        if self.handle.is_cancelled():
            return
        try:
            display, desktop, window_class = bus.call_finish(result).unpack()
        except GLib.Error:
            self.changed(None, "Enable Streamlux App Profiles in GNOME Extensions")
            return
        if not display or display != self.display:
            self.changed(None, "GNOME focus detection belongs to a different display")
            return
        self.changed(Identity(desktop, window_class), "")

    def close(self):
        GLib.source_remove(self.source)
        self.handle.cancel()


def watch_focus(display, changed):
    backend = type(display).__name__.casefold()
    if "x11" in backend:
        return X11Focus(display.get_name(), changed)
    if is_gnome_wayland(display):
        return GnomeFocus(display.get_name(), changed)
    if "wayland" in backend:
        return KWinFocus(changed)
    raise OSError("Focus detection requires X11, KDE Wayland or GNOME Wayland")
