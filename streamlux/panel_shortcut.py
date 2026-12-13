"""Use the desktop's Global Shortcuts portal to toggle on-screen controls."""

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
UNASSIGNED = "Assign a key to Show or hide Streamlux controls in your desktop shortcut settings."


class PanelShortcut:
    def __init__(self, preference, activate, changed):
        self.preference = preference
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
        self.trigger = ""
        self.pressed = False
        self.app_id = ""
        self.restore_only = False
        self.message = "Global shortcut is off."

    @property
    def busy(self):
        return self.connecting is not None or self.request_watch is not None

    @property
    def can_configure(self):
        return self.session is not None and self.version >= 2 and not self.busy

    def report(self, message):
        self.message = message
        self.changed()

    def restore(self):
        try:
            if self.preference.read_text().strip() in (DESKTOP_NAME, PORTABLE_NAME):
                self.enable(restore_only=True)
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError) as error:
            self.report(f"The global shortcut preference could not be opened. {error}")

    def enable(self, *, restore_only=False):
        if self.bus is not None or self.connecting is not None:
            return
        app_id = next((name for name in (DESKTOP_NAME, PORTABLE_NAME)
                       if desktop_application(f"{name}.desktop") is not None), "")
        if not app_id:
            self.report("Install Streamlux or register the portable desktop launcher to assign a global shortcut.")
            return
        if restore_only and self.preference.read_text().strip() != app_id:
            self.report("Set the global shortcut again for this desktop launcher.")
            return
        try:
            address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION)
        except GLib.Error:
            self.report(UNAVAILABLE)
            return
        self.app_id = app_id
        self.restore_only = restore_only
        connection = self.connecting = Gio.Cancellable.new()
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION

        def connected(_source, result):
            try:
                bus = Gio.DBusConnection.new_for_address_finish(result)
            except GLib.Error:
                if self.connecting is connection:
                    self.connecting = None
                    self.report(UNAVAILABLE)
                return
            if self.connecting is not connection:
                bus.close(None, None)
                return
            self.connecting = None
            self.bus = bus
            # This connection is dedicated to shortcuts. The registry must be its first portal call.
            bus.call(DESTINATION, DESKTOP, REGISTRY, "Register", GLib.Variant("(sa{sv})", (app_id, {})),
                     None, Gio.DBusCallFlags.NONE, CALL_TIMEOUT, None, self._registered)

        self.report("Restoring the global shortcut…" if restore_only else "Waiting for the desktop shortcut dialog…")
        Gio.DBusConnection.new_for_address(address, flags, None, connection, connected)

    def _registered(self, bus, result):
        try:
            bus.call_finish(result)
        except GLib.Error:
            if bus is self.bus:
                self.close(UNAVAILABLE)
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
                self.close(UNAVAILABLE)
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
                self.close("The desktop did not assign a global shortcut.")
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
                    self.close(UNAVAILABLE)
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
            self.close("The desktop did not provide a global shortcuts session.")
            return
        self.session = session
        self.signals.append(self.bus.signal_subscribe(
            DESTINATION, SESSION, "Closed", session, None, Gio.DBusSignalFlags.NONE, self._closed))
        for signal in ("Activated", "Deactivated", "ShortcutsChanged"):
            self.signals.append(self.bus.signal_subscribe(
                DESTINATION, GLOBAL, signal, DESKTOP, None, Gio.DBusSignalFlags.NONE, self._signal))
        if self.restore_only:
            self._request("ListShortcuts", "(oa{sv})", (session,), {}, self._saved)
        else:
            self._bind()

    @staticmethod
    def _trigger(result):
        return next((details.get("trigger_description", "") for name, details in result if name == SHORTCUT), "")

    def _saved(self, result):
        if self._trigger(result.get("shortcuts", [])):
            self._bind()
        else:
            self.close("The desktop has no saved Streamlux shortcut. Set it in Settings.")

    def _bind(self):
        shortcuts = [(SHORTCUT, {"description": GLib.Variant("s", "Show or hide Streamlux on-screen controls"),
                                 "preferred_trigger": GLib.Variant("s", "CTRL+SHIFT+F12")})]
        self._request("BindShortcuts", "(oa(sa{sv})sa{sv})", (self.session, shortcuts, ""), {}, self._bound)

    def _bound(self, result):
        self._update_binding(result.get("shortcuts", []))

    def _update_binding(self, result):
        self.trigger = self._trigger(result)
        if not self.trigger:
            self.pressed = False
            self.report(UNASSIGNED)
            return
        try:
            if not self.restore_only:
                with atomic_file(self.preference, "w") as handle:
                    handle.write(self.app_id + "\n")
        except OSError as error:
            self.report(f"Global shortcut {self.trigger} is active for this session. Could not save it. {error}")
            return
        self.report(f"Global shortcut is {self.trigger}.")

    def _signal(self, bus, _sender, _path, _interface, signal, parameters):
        session, *args = parameters.unpack()
        if bus is not self.bus or session != self.session:
            return
        if signal == "ShortcutsChanged":
            if not self.busy:
                self._update_binding(args[0])
            return
        shortcut, _timestamp, options = args
        if shortcut != SHORTCUT or not self.trigger:
            return
        if signal == "Deactivated":
            self.pressed = False
        elif not self.pressed:
            self.pressed = True
            self.activate(options.get("activation_token"))

    def _closed(self, bus, *_):
        if bus is self.bus:
            self.close("The desktop ended the global shortcut session.")

    def configure(self):
        if self.can_configure:
            self.bus.call(DESTINATION, DESKTOP, GLOBAL, "ConfigureShortcuts",
                          GLib.Variant("(osa{sv})", (self.session, "", {})), None,
                          Gio.DBusCallFlags.NONE, CALL_TIMEOUT, None, None)

    def disable(self):
        try:
            self.preference.unlink(missing_ok=True)
            message = "Global shortcut is off."
        except OSError as error:
            message = f"The global shortcut is off for this session. Could not remove its preference. {error}"
        self.close(message)

    def close(self, message=None):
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
        self.trigger = ""
        self.pressed = False
        if message is not None:
            self.report(message)
