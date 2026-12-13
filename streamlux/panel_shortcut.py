"""Use the desktop's Global Shortcuts portal to toggle on-screen controls and saved panels."""

import json
from uuid import uuid4

from gi.repository import Gio, GLib

from .applications import desktop_application
from .launcher import DESKTOP_NAME, PORTABLE_NAME
from .portal_keyboard import CALL_TIMEOUT, DESKTOP, DESTINATION, REQUEST, SESSION
from .storage import atomic_file

GLOBAL = "org.freedesktop.portal.GlobalShortcuts"
REGISTRY = "org.freedesktop.host.portal.Registry"
SHORTCUT = "toggle-on-screen-controls"
UNAVAILABLE = "The desktop global shortcuts portal is unavailable."
OFF = "Global shortcut is off."


class PanelShortcut:
    def __init__(self, preference, targets, activate, changed):
        self.preference = preference
        self.targets = targets
        self.activate = activate
        self.changed = changed
        self.bus = None
        self.connecting = None
        self.host_watch = None
        self.request_watch = None
        self.request_path = None
        self.session = None
        self.signals = []
        self.version = 0
        self.enabled = set()
        self.bindings = {}
        self.triggers = {}
        self.messages = {}
        self.pressed = set()
        self.app_id = ""
        self.adding = None
        self.starting = False

    @property
    def busy(self):
        return self.starting

    @property
    def can_configure(self):
        return self.session is not None and self.version >= 2 and not self.busy

    @property
    def trigger(self):
        return self.triggers.get(SHORTCUT, "")

    @property
    def message(self):
        return self.status(SHORTCUT)

    def status(self, shortcut):
        if shortcut in self.messages:
            return self.messages[shortcut]
        if trigger := self.triggers.get(shortcut):
            return f"Global shortcut is {trigger}."
        if self.busy and shortcut in self.bindings:
            return "Waiting for the desktop shortcut portal…"
        if shortcut in self.bindings:
            return "Assign a key in your desktop shortcut settings."
        if shortcut in self.enabled:
            return "The desktop did not restore this shortcut."
        return OFF

    def report(self, shortcut, message):
        self.messages[shortcut] = message
        self.changed()

    @staticmethod
    def desktop_id():
        return next((name for name in (DESKTOP_NAME, PORTABLE_NAME)
                     if desktop_application(f"{name}.desktop") is not None), "")

    def restore(self):
        try:
            raw = self.preference.read_text().strip()
            if raw in (DESKTOP_NAME, PORTABLE_NAME):
                app_id, enabled = raw, [SHORTCUT]
            else:
                data = json.loads(raw)
                app_id, enabled = data["desktop_id"], data["shortcuts"]
                if (app_id not in (DESKTOP_NAME, PORTABLE_NAME)
                        or not isinstance(enabled, list) or not all(isinstance(item, str) for item in enabled)):
                    raise ValueError("Invalid shortcut list.")
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.report(SHORTCUT, f"The global shortcut preferences could not be opened. {error}")
            return
        self.enabled = set(enabled) & self.targets().keys()
        self.app_id = app_id
        if app_id != self.desktop_id():
            for shortcut in self.enabled:
                self.messages[shortcut] = "Set the global shortcut again for this desktop launcher."
            self.changed()
            return
        if self.enabled != set(enabled):
            self._save(SHORTCUT)
        if self.enabled:
            self._start()

    def _save(self, shortcut):
        try:
            if not self.enabled:
                self.preference.unlink(missing_ok=True)
                return
            with atomic_file(self.preference, "w") as handle:
                if self.enabled == {SHORTCUT}:
                    handle.write(self.app_id + "\n")
                else:
                    json.dump({"desktop_id": self.app_id, "shortcuts": sorted(self.enabled)}, handle)
                    handle.write("\n")
        except OSError as error:
            self.messages[shortcut] = f"Could not save global shortcut preferences. {error}"

    def enable(self, shortcut=SHORTCUT):
        if not self.busy and shortcut in self.targets():
            self._start(shortcut)

    def _start(self, adding=None):
        self.close()
        app_id = self.desktop_id()
        self.adding = adding
        active = (self.enabled if self.app_id == app_id else set()) | ({adding} if adding else set())
        self.bindings = {key: title for key, title in self.targets().items() if key in active}
        for key in self.bindings:
            self.messages.pop(key, None)
        if not app_id:
            self._failed("Install Streamlux or register the portable desktop launcher to assign a global shortcut.")
            return
        try:
            address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION)
        except GLib.Error:
            self._failed(UNAVAILABLE)
            return
        if self.app_id != app_id:
            self.enabled.clear()
        self.app_id = app_id
        self.starting = True
        connection = self.connecting = Gio.Cancellable.new()
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION

        def connected(_source, result):
            try:
                bus = Gio.DBusConnection.new_for_address_finish(result)
            except GLib.Error:
                if self.connecting is connection:
                    self._failed(UNAVAILABLE, retry_existing=True)
                return
            if self.connecting is not connection:
                bus.close(None, None)
                return
            self.connecting = None
            self.bus = bus
            # This connection is dedicated to shortcuts. The registry must be its first portal call.
            bus.call(DESTINATION, DESKTOP, REGISTRY, "Register", GLib.Variant("(sa{sv})", (app_id, {})),
                     None, Gio.DBusCallFlags.NONE, CALL_TIMEOUT, None, self._registered)

        self.changed()
        Gio.DBusConnection.new_for_address(address, flags, None, connection, connected)

    def _failed(self, message, *, retry_existing=False):
        adding = self.adding
        affected = {adding} if adding else self.bindings.keys()
        self.messages.update(dict.fromkeys(affected, message))
        if retry_existing and adding and self.enabled - {adding}:
            self._start()
        else:
            self.close()
            self.changed()

    def _registered(self, bus, result):
        try:
            bus.call_finish(result)
        except GLib.Error:
            if bus is self.bus:
                self._failed(UNAVAILABLE)
            return
        if bus is self.bus:
            self.host_watch = Gio.bus_watch_name_on_connection(
                bus, DESTINATION, Gio.BusNameWatcherFlags.NONE, None, lambda connection, _: self._closed(connection))
            bus.call(DESTINATION, DESKTOP, "org.freedesktop.DBus.Properties", "Get",
                     GLib.Variant("(ss)", (GLOBAL, "version")), GLib.VariantType.new("(v)"),
                     Gio.DBusCallFlags.NONE, CALL_TIMEOUT, None, self._portal_version)

    def _portal_version(self, bus, result):
        try:
            version, = bus.call_finish(result).unpack()
        except GLib.Error:
            if bus is self.bus:
                self._failed(UNAVAILABLE)
            return
        if bus is self.bus:
            self.version = version
            self._request("CreateSession", "(a{sv})", (),
                          {"session_handle_token": GLib.Variant("s", "streamlux_" + uuid4().hex)}, self._created)

    def _forget_request(self):
        if self.request_watch is not None:
            self.bus.signal_unsubscribe(self.request_watch)
            self.request_watch = None
        self.request_path = None

    def _request(self, method, signature, values, options, done):
        bus = self.bus
        token = "streamlux_" + uuid4().hex
        owner = bus.get_unique_name().lstrip(":").replace(".", "_")
        path = f"{DESKTOP}/request/{owner}/{token}"
        options["handle_token"] = GLib.Variant("s", token)
        self.request_path = path

        def response(connection, _sender, received, _interface, _member, parameters):
            if connection is not self.bus or self.request_path != received:
                return
            self._forget_request()
            status, data = parameters.unpack()
            if status:
                self._failed("The desktop did not assign a global shortcut.", retry_existing=True)
            else:
                done(data)

        def subscribe(handle):
            self.request_watch = bus.signal_subscribe(
                DESTINATION, REQUEST, "Response", handle, None, Gio.DBusSignalFlags.NONE, response)

        def requested(connection, result):
            try:
                handle, = connection.call_finish(result).unpack()
            except GLib.Error:
                if connection is self.bus and self.request_path == path:
                    self._failed(UNAVAILABLE, retry_existing=True)
                return
            if connection is self.bus and self.request_path == path and handle != path:
                self._forget_request()
                self.request_path = handle
                subscribe(handle)

        subscribe(path)
        bus.call(DESTINATION, DESKTOP, GLOBAL, method, GLib.Variant(signature, (*values, options)),
                 GLib.VariantType.new("(o)"), Gio.DBusCallFlags.NONE, CALL_TIMEOUT, None, requested)
        self.changed()

    def _created(self, result):
        session = result.get("session_handle")
        if not isinstance(session, str) or not GLib.Variant.is_object_path(session):
            self._failed("The desktop did not provide a global shortcuts session.")
            return
        self.session = session
        self.signals.append(self.bus.signal_subscribe(
            DESTINATION, SESSION, "Closed", session, None, Gio.DBusSignalFlags.NONE, self._closed))
        for signal in ("Activated", "Deactivated", "ShortcutsChanged"):
            self.signals.append(self.bus.signal_subscribe(
                DESTINATION, GLOBAL, signal, DESKTOP, None, Gio.DBusSignalFlags.NONE, self._signal))
        if self.adding is None:
            self._request("ListShortcuts", "(oa{sv})", (session,), {}, self._saved)
        else:
            self._bind()

    def _saved(self, result):
        available = {name for name, _ in result.get("shortcuts", [])}
        self.bindings = {key: title for key, title in self.bindings.items() if key in available}
        if self.bindings:
            self._bind()
        else:
            self.close()
            self.changed()

    def _bind(self):
        shortcuts = []
        for key, title in self.bindings.items():
            options = {"description": GLib.Variant("s", title)}
            if key == SHORTCUT:
                options["preferred_trigger"] = GLib.Variant("s", "CTRL+SHIFT+F12")
            shortcuts.append((key, options))
        self._request("BindShortcuts", "(oa(sa{sv})sa{sv})", (self.session, shortcuts, ""), {}, self._bound)

    def _bound(self, result):
        self.starting = False
        shortcuts = result.get("shortcuts", [])
        returned = {key for key, _ in shortcuts}
        self.bindings = {key: title for key, title in self.bindings.items() if key in returned}
        if self.adding and self.adding not in returned:
            self.messages[self.adding] = "The desktop did not assign a global shortcut."
            self.adding = None
        self._update_binding(shortcuts)

    def _update_binding(self, result):
        self.triggers = {key: details["trigger_description"] for key, details in result
                         if key in self.bindings and details.get("trigger_description")}
        self.pressed.intersection_update(self.triggers)
        if self.adding in self.triggers:
            self.enabled.add(self.adding)
            self._save(self.adding)
            self.adding = None
        self.changed()

    def _signal(self, bus, _sender, _path, _interface, signal, parameters):
        session, *args = parameters.unpack()
        if bus is not self.bus or session != self.session:
            return
        if signal == "ShortcutsChanged":
            if not self.busy:
                self._update_binding(args[0])
            return
        shortcut, _timestamp, options = args
        if shortcut not in self.triggers:
            return
        if signal == "Deactivated":
            self.pressed.discard(shortcut)
        elif shortcut not in self.pressed:
            self.pressed.add(shortcut)
            self.activate(shortcut, options.get("activation_token"))

    def _closed(self, bus, *_):
        if bus is self.bus:
            self._failed("The desktop ended the global shortcut session.")

    def configure(self):
        if self.can_configure:
            self.bus.call(DESTINATION, DESKTOP, GLOBAL, "ConfigureShortcuts",
                          GLib.Variant("(osa{sv})", (self.session, "", {})), None,
                          Gio.DBusCallFlags.NONE, CALL_TIMEOUT, None, None)

    def disable(self, shortcut=SHORTCUT):
        if not self.busy or shortcut == self.adding:
            self._remove({shortcut})

    def sync_targets(self):
        targets = self.targets()
        removed = (self.enabled | self.bindings.keys()) - targets.keys()
        if removed:
            self._remove(removed)
        elif not self.busy and any(targets[key] != title for key, title in self.bindings.items()):
            self._start(self.adding)

    def _remove(self, shortcuts):
        self.enabled.difference_update(shortcuts)
        for shortcut in shortcuts:
            self.messages.pop(shortcut, None)
        self._save(next(iter(shortcuts)))
        adding = self.adding if self.adding not in shortcuts else None
        if self.enabled or adding:
            self._start(adding)
        else:
            self.close()
            self.changed()

    def close(self):
        if self.connecting is not None:
            self.connecting.cancel()
            self.connecting = None
        if self.bus is not None:
            self._forget_request()
            if self.host_watch is not None:
                Gio.bus_unwatch_name(self.host_watch)
                self.host_watch = None
            for signal in self.signals:
                self.bus.signal_unsubscribe(signal)
            self.signals.clear()
            # Requests and sessions belong to this private bus connection.
            self.bus.close(None, None)
            self.bus = None
        self.session = None
        self.version = 0
        self.bindings.clear()
        self.triggers.clear()
        self.pressed.clear()
        self.adding = None
        self.starting = False
