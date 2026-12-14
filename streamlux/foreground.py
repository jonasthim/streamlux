"""Identify focused applications and windows on supported desktops."""

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from gi.repository import Gio, GLib

from .applications import desktop_application
from .x11 import X11Session

KWIN = "org.kde.KWin"
SCRIPTING = "org.kde.kwin.Scripting"
OBSERVER = "dev.streamlux.Foreground"
GNOME_FOCUS = "dev.streamlux.GnomeFocus"
GNOME_FOCUS_PATH = "/dev/streamlux/GnomeFocus"
GNOME_SHELL = "org.gnome.Shell"
OBSERVE_XML = Gio.DBusNodeInfo.new_for_xml(f"""<node><interface name="{OBSERVER}">
  <method name="Changed"><arg type="s" direction="in"/></method>
</interface></node>""")
KWIN_SCRIPT = """
let active = null;
let sequence = 0;
function report() {
    const observation = JSON.stringify([++sequence, active ? String(active.desktopFileName || "") : "",
                                        active ? String(active.resourceClass) : "",
                                        active ? String(active.internalId || "") : ""]);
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
    window_id: str = field(default="", compare=False)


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


class X11Focus(X11Session):
    def __init__(self, display, changed):
        super().__init__(display)
        self.changed = changed
        self.source = GLib.timeout_add(220, self.poll)

    def poll(self):
        if self.xcb.xcb_connection_has_error(self.connection):
            self.changed(None, "X11 focus detection is unavailable")
            return True
        window = self.active_window()
        identity = Identity(*self.window_identity(window)) if window else Identity()
        self.changed(identity, "")
        return True

    def close(self):
        GLib.source_remove(self.source)
        super().close()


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
            sequence, desktop, window_class, window_id = json.loads(parameters.unpack()[0])
            if type(sequence) is not int or not all(isinstance(value, str) for value in (desktop, window_class, window_id)):
                raise ValueError("Invalid focus observation")
        except (TypeError, ValueError):
            invocation.return_dbus_error("org.freedesktop.DBus.Error.InvalidArgs", "Invalid focus observation")
            return
        invocation.return_value(None)
        if sequence > self.sequence:
            self.sequence = sequence
            self.changed(Identity(desktop, window_class, window_id), "")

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
            self.bus.call(GNOME_SHELL, GNOME_FOCUS_PATH, GNOME_FOCUS, "GetFocus", None,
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


class GnomeTextFocus:
    def __init__(self, display, changed, *, bus=None):
        self.display = display
        self.changed = changed
        self.bus = bus if bus is not None else Gio.bus_get_sync(Gio.BusType.SESSION)
        self.handle = Gio.Cancellable()
        self.owner = None
        self.revision = 0
        self.signal = self.bus.signal_subscribe(GNOME_SHELL, GNOME_FOCUS, "TextTargetChanged", GNOME_FOCUS_PATH,
                                                display, Gio.DBusSignalFlags.NONE, self.observed)
        self.watch = Gio.bus_watch_name_on_connection(self.bus, GNOME_SHELL, Gio.BusNameWatcherFlags.NONE,
                                                      self.appeared, self.vanished)

    def appeared(self, _bus, _name, owner):
        self.owner = owner
        revision = self.revision

        def received(bus, result):
            try:
                display, window_id = bus.call_finish(result).unpack()
            except GLib.Error:
                return
            if self.owner == owner and self.revision == revision and display == self.display:
                self.changed(f"{owner}/{window_id}" if window_id else "")

        self.bus.call(owner, GNOME_FOCUS_PATH, GNOME_FOCUS, "GetTextTarget", None,
                      GLib.VariantType.new("(ss)"), Gio.DBusCallFlags.NO_AUTO_START, 1100, self.handle, received)

    def observed(self, _bus, sender, _path, _interface, _member, parameters):
        if self.owner != sender or parameters.get_type_string() != "(ssb)":
            return
        display, window_id, available = parameters.unpack()
        if display == self.display:
            self.revision += 1
            self.changed((f"{sender}/{window_id}" if window_id else "") if available else None)

    def vanished(self, _bus, _name):
        self.owner = None
        self.changed(None)

    def close(self):
        self.owner = None
        self.handle.cancel()
        self.bus.signal_unsubscribe(self.signal)
        Gio.bus_unwatch_name(self.watch)


def watch_text_focus(display, changed):
    if is_gnome_wayland(display):
        return GnomeTextFocus(display.get_name(), changed)
    if "kde" in os.environ.get("XDG_CURRENT_DESKTOP", "").casefold().split(":"):
        return KWinFocus(lambda identity, _error: changed(identity.window_id if identity is not None else None))
    return None


def watch_focus(display, changed):
    backend = type(display).__name__.casefold()
    if "x11" in backend:
        return X11Focus(display.get_name(), changed)
    if is_gnome_wayland(display):
        return GnomeFocus(display.get_name(), changed)
    if "wayland" in backend:
        return KWinFocus(changed)
    raise OSError("Focus detection requires X11, KDE Wayland or GNOME Wayland")
