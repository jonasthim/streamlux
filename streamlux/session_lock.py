"""Observe session lock and system sleep through logind."""

import os
from collections import deque

from gi.repository import Gio, GLib

LOGIN = "org.freedesktop.login1"
LOGIN_PATH = "/org/freedesktop/login1"
MANAGER = f"{LOGIN}.Manager"
SESSION = f"{LOGIN}.Session"
PROPERTIES = "org.freedesktop.DBus.Properties"
TIMEOUT_MS = 1500


class SystemSleep:
    def __init__(self, changed, *, connection=None):
        self.changed = changed
        self.connection = None
        self.subscription = None
        self.sleeping = False
        flags = Gio.BusNameWatcherFlags.NONE
        if connection is None:
            self.watch = Gio.bus_watch_name(Gio.BusType.SYSTEM, LOGIN, flags, self._appeared, self._vanished)
        else:
            self.watch = Gio.bus_watch_name_on_connection(connection, LOGIN, flags, self._appeared, self._vanished)

    def _appeared(self, connection, _name, owner):
        if self.watch is not None:
            self._unsubscribe()
            self.connection = connection
            self.subscription = connection.signal_subscribe(
                owner, MANAGER, "PrepareForSleep", LOGIN_PATH, None, Gio.DBusSignalFlags.NONE, self._prepare_sleep)

    def _prepare_sleep(self, connection, _sender, _path, _interface, _signal, parameters, *_):
        if self.connection is not connection or parameters.get_type_string() != "(b)":
            return
        sleeping, = parameters.unpack()
        if sleeping != self.sleeping:
            self.sleeping = sleeping
            self.changed(sleeping)

    def _vanished(self, *_):
        self._unsubscribe()
        if self.watch is not None and self.sleeping:
            self.sleeping = False
            self.changed(None)

    def _unsubscribe(self):
        if self.connection is not None:
            self.connection.signal_unsubscribe(self.subscription)
            self.connection = self.subscription = None

    def close(self):
        if self.watch is not None:
            Gio.bus_unwatch_name(self.watch)
            self.watch = None
        self._unsubscribe()


class SessionLock:
    def __init__(self, changed, *, connection=None):
        self.changed = changed
        self.cancellable = None
        self.proxy = None
        self.handler = None
        flags = Gio.BusNameWatcherFlags.NONE
        if connection is None:
            self.watch = Gio.bus_watch_name(Gio.BusType.SYSTEM, LOGIN, flags, self._appeared, self._vanished)
        else:
            self.watch = Gio.bus_watch_name_on_connection(connection, LOGIN, flags, self._appeared, self._vanished)

    def _appeared(self, connection, _name, owner):
        if self.watch is None:
            return
        self._disconnect()
        cancellable = self.cancellable = Gio.Cancellable()
        candidates = deque([("GetSessionByPID", GLib.Variant("(u)", (os.getpid(),)))])
        if identity := os.environ.get("XDG_SESSION_ID"):
            candidates.append(("GetSession", GLib.Variant("(s)", (identity,))))
        # A graphical launcher can run from the user manager outside a session scope.
        candidates.append(("GetSession", GLib.Variant("(s)", ("auto",))))

        def find_session():
            if not candidates:
                self.changed(None)
                return
            method, parameters = candidates.popleft()
            connection.call(owner, LOGIN_PATH, MANAGER, method, parameters, GLib.VariantType.new("(o)"),
                            Gio.DBusCallFlags.NO_AUTO_START, TIMEOUT_MS, cancellable, resolved)

        def resolved(bus, result):
            if self.cancellable is not cancellable:
                return
            try:
                path, = bus.call_finish(result).unpack()
            except GLib.Error:
                find_session()
                return
            flags = Gio.DBusProxyFlags.DO_NOT_AUTO_START | Gio.DBusProxyFlags.GET_INVALIDATED_PROPERTIES
            Gio.DBusProxy.new(connection, flags, None, owner, path, SESSION, cancellable, connected)

        def connected(_source, result):
            if self.cancellable is not cancellable:
                return
            try:
                proxy = Gio.DBusProxy.new_finish(result)
            except GLib.Error:
                find_session()
                return
            user = proxy.get_cached_property("User")
            kind = proxy.get_cached_property("Type")
            locked = proxy.get_cached_property("LockedHint")
            if (user is None or user.get_type_string() != "(uo)" or user.unpack()[0] != os.getuid()
                    or kind is None or kind.unpack() not in ("wayland", "x11")
                    or locked is None or locked.get_type_string() != "b"):
                find_session()
                return
            self.proxy = proxy
            self.handler = proxy.connect("g-properties-changed", self._read)
            self._read(proxy)

        find_session()

    def _read(self, proxy, *_):
        if self.proxy is proxy:
            value = proxy.get_cached_property("LockedHint")
            self.changed(value.unpack() if value is not None and value.get_type_string() == "b" else None)

    def _vanished(self, *_):
        if self.watch is not None:
            self._disconnect()
            self.changed(None)

    def _disconnect(self):
        if self.cancellable is not None:
            self.cancellable.cancel()
            self.cancellable = None
        if self.proxy is not None:
            self.proxy.disconnect(self.handler)
            self.proxy = self.handler = None

    def close(self):
        if self.watch is not None:
            Gio.bus_unwatch_name(self.watch)
            self.watch = None
        self._disconnect()
