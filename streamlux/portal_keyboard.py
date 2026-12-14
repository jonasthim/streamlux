"""Use the desktop portal's consented input session on Wayland."""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import uuid4

from gi.repository import Gio, GLib

from .text_clipboard import PortalClipboard

DESTINATION = "org.freedesktop.portal.Desktop"
DESKTOP = "/org/freedesktop/portal/desktop"
REMOTE = "org.freedesktop.portal.RemoteDesktop"
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"
KEYBOARD = 1
POINTER = 2
CALL_TIMEOUT = 5000


@dataclass
class InputDelivery:
    events: deque[tuple[int, int]]
    scroll: bool = False
    callback: Callable[[str | None], None] | None = None
    started: bool = False
    pressed: dict[int, None] = field(default_factory=dict, init=False)

    def cancel(self):
        # A shortcut already in flight must still release its pressed keys.
        self.callback = None
        if not self.started:
            self.events.clear()

    def release_only(self):
        self.callback = None
        self.events.clear()
        self.events.extend((key, 0) for key in reversed(self.pressed))


@dataclass
class TextDelivery(InputDelivery):
    available: Callable[[], bool] | None = None
    target_focused: Callable[[], bool] | None = None

    def cancel(self):
        self.release_only()

    def destination_error(self):
        if self.available is not None and not self.available():
            return "The source control is no longer available for typing"
        if self.target_focused is not None and not self.target_focused():
            return "Text delivery canceled because the focused window changed"
        return None


@dataclass
class MacroDelivery(InputDelivery):
    available: Callable[[], bool] | None = None
    stopped_error: str | None = None

    def cancel(self):
        self.release_only()


class PortalKeyboard:
    def __init__(self, status, *, connection=None):
        self.bus = connection
        self.status = status
        self.session = None
        self.session_watch = None
        self.request_watch = None
        self.request_path = None
        self.enabled = False
        self.deliveries = deque()
        self.allow_clipboard = False
        self.allow_pointer = False
        self.pointer_enabled = False
        self.clipboard = None

    def enable(self, *, clipboard=False, pointer=False):
        if (self.request_watch is not None or (self.session is not None and not self.enabled)
                or (self.enabled and pointer == self.pointer_enabled and (not clipboard or self.clipboard is not None))):
            return
        if self.enabled:
            self.disable()
        if self.bus is None:
            self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.allow_clipboard = clipboard
        self.allow_pointer = pointer
        self.status("Waiting for the desktop to allow input control" if pointer
                    else "Waiting for the desktop to allow keyboard control")
        self._request("CreateSession", "()", (),
                      {"session_handle_token": GLib.Variant("s", "streamlux_" + uuid4().hex)}, self._created)

    def _request(self, method, prefix, values, options, done):
        token = "streamlux_" + uuid4().hex
        options["handle_token"] = GLib.Variant("s", token)
        owner = self.bus.get_unique_name().lstrip(":").replace(".", "_")
        path = f"{DESKTOP}/request/{owner}/{token}"
        self.request_path = path

        def finish(_bus, _name, received_path, _interface, _member, parameters):
            if self.request_path != received_path:
                return
            self._forget_request()
            response, data = parameters.unpack()
            if response:
                self.disable("The desktop did not grant keyboard control")
            else:
                done(data)

        def watch(handle):
            self.request_watch = self.bus.signal_subscribe(
                DESTINATION, REQUEST, "Response", handle, None, Gio.DBusSignalFlags.NONE, finish)

        def called(bus, result):
            try:
                handle, = bus.call_finish(result).unpack()
            except GLib.Error as error:
                if self.request_path == path:
                    self._forget_request()
                    self.disable(f"Keyboard portal unavailable. {error.message}")
                return
            if self.request_path != path:
                return
            if handle != path:
                self._forget_request()
                self.request_path = handle
                watch(handle)

        watch(path)
        arguments = GLib.Variant(prefix[:-1] + "a{sv})", (*values, options))
        self.bus.call(DESTINATION, DESKTOP, REMOTE, method, arguments, GLib.VariantType.new("(o)"),
                      Gio.DBusCallFlags.NONE, CALL_TIMEOUT, None, called)

    def _created(self, result):
        session = result.get("session_handle")
        if not isinstance(session, str) or not GLib.Variant.is_object_path(session):
            self.disable("The desktop did not provide a keyboard session")
            return
        self.session = session
        self.session_watch = self.bus.signal_subscribe(
            DESTINATION, SESSION, "Closed", self.session, None, Gio.DBusSignalFlags.NONE, self._closed)
        types = KEYBOARD | POINTER if self.allow_pointer else KEYBOARD
        self._request("SelectDevices", "(o)", (self.session,), {"types": GLib.Variant("u", types)},
                      self._selected)

    def _selected(self, _result):
        if not self.allow_clipboard:
            self._start()
            return
        requested = self.clipboard = PortalClipboard(self.bus, self.session)

        def clipboard_ready(available):
            if self.clipboard is not requested:
                return
            if not available:
                self._close_clipboard()
            self._start()

        requested.request(clipboard_ready)

    def _start(self):
        self._request("Start", "(os)", (self.session, ""), {}, self._started)

    def _started(self, result):
        devices = result.get("devices", 0)
        if not devices & KEYBOARD:
            self.disable("The session did not grant keyboard control")
            return
        self.enabled = True
        self.pointer_enabled = self.allow_pointer and bool(devices & POINTER)
        if not result.get("clipboard_enabled", False):
            self._close_clipboard()
        if self.clipboard is not None:
            message = "Keyboard and clipboard control allowed for this session"
        elif self.allow_clipboard:
            message = "Keyboard control allowed. Clipboard control is unavailable"
        else:
            message = "Keyboard control allowed for this session"
        if self.allow_pointer:
            pointer_status = ("Mouse wheel control also allowed" if self.pointer_enabled
                              else "Mouse wheel control is unavailable")
            message = f"{message}. {pointer_status}"
        self.status(message)

    def _close_clipboard(self):
        if self.clipboard is not None:
            self.clipboard.close()
            self.clipboard = None

    def _closed(self, *_):
        self.session = None
        self.disable("Desktop keyboard control ended")

    def _forget_request(self):
        if self.request_watch is not None:
            self.bus.signal_unsubscribe(self.request_watch)
            self.request_watch = None
        self.request_path = None

    def _close(self, path, interface):
        if path:
            self.bus.call(DESTINATION, path, interface, "Close", None, None, Gio.DBusCallFlags.NONE,
                          CALL_TIMEOUT, None, None)

    def disable(self, message="Desktop input control is off"):
        self.enabled = False
        self.pointer_enabled = False
        self._close_clipboard()
        self._close(self.request_path, REQUEST)
        self._forget_request()
        if self.session_watch is not None:
            self.bus.signal_unsubscribe(self.session_watch)
            self.session_watch = None
        self._close(self.session, SESSION)
        self.session = None
        self.status(message)
        while self.deliveries:
            delivery = self.deliveries.popleft()
            if delivery.callback is not None:
                delivery.callback(message)

    def send(self, keys, repeat):
        if not self.enabled:
            raise ValueError("Allow keyboard control in Streamlux Settings before running a shortcut")
        events = ([(key, 1) for key in keys] + [(key, 0) for key in reversed(keys)]) * repeat
        return self._deliver(InputDelivery(deque(events)))

    def type_text(self, symbols, *, available=None, target_focused=None):
        if not self.enabled:
            raise ValueError("Allow keyboard control in Streamlux Settings before typing text")
        if any(isinstance(pending, TextDelivery) for pending in self.deliveries):
            raise ValueError("Wait for the current text action to finish")
        events = deque((key, state) for key in symbols for state in (1, 0))
        return self._deliver(TextDelivery(events, available=available, target_focused=target_focused))

    def send_macro(self, events, *, available=None):
        if not self.enabled:
            raise ValueError("Allow keyboard control in Streamlux Settings before running a keyboard macro")
        return self._deliver(MacroDelivery(deque(events), available=available))

    def scroll(self, axis, steps):
        if not self.pointer_enabled:
            raise ValueError("Include mouse wheel control when allowing keyboard control in Streamlux Settings")
        return self._deliver(InputDelivery(deque([(axis, steps)]), scroll=True))

    def release_keys(self):
        for delivery in self.deliveries:
            delivery.release_only()

    def _deliver(self, delivery):
        self.deliveries.append(delivery)
        if len(self.deliveries) == 1:
            if isinstance(delivery, (TextDelivery, MacroDelivery)):
                # Let the caller set its completion callback before checking availability.
                GLib.idle_add(self._start_delivery, delivery)
            else:
                self._send_event()
        return delivery

    def _start_delivery(self, delivery):
        if self.deliveries and self.deliveries[0] is delivery:
            self._send_event()
        return GLib.SOURCE_REMOVE

    def _send_event(self):
        while self.deliveries and not self.deliveries[0].events:
            self.deliveries.popleft()
        if not self.deliveries:
            return
        session = self.session
        delivery = self.deliveries[0]
        if (isinstance(delivery, TextDelivery) and not delivery.pressed and (error := delivery.destination_error())):
            self._finish_delivery(delivery, error)
            return
        if (isinstance(delivery, MacroDelivery) and delivery.events[0][1]
                and delivery.available is not None and not delivery.available()):
            delivery.stopped_error = "The source control is no longer available for the keyboard macro"
            delivery.events.clear()
            delivery.events.extend((key, 0) for key in reversed(delivery.pressed))
            if not delivery.events:
                self._finish_delivery(delivery, delivery.stopped_error)
                return
        delivery.started = True
        first, second = delivery.events.popleft()
        if not delivery.scroll:
            if second:
                delivery.pressed[first] = None
            else:
                delivery.pressed.pop(first, None)

        def sent(bus, result):
            try:
                bus.call_finish(result)
            except GLib.Error as error:
                if self.session == session:
                    action = ("text" if isinstance(delivery, TextDelivery) else
                              "keyboard macro" if isinstance(delivery, MacroDelivery) else
                              "mouse wheel event" if delivery.scroll else "shortcut")
                    self.disable(f"Could not send {action}. {error.message}")
                return
            if self.session != session:
                return
            # Keep each modifier press in front of the key on portal backends that process calls asynchronously.
            if delivery.events:
                self._send_event()
                return
            error = delivery.stopped_error if isinstance(delivery, MacroDelivery) else None
            self._finish_delivery(delivery, error)

        method, signature = (("NotifyPointerAxisDiscrete", "(oa{sv}ui)") if delivery.scroll
                             else ("NotifyKeyboardKeysym", "(oa{sv}iu)"))
        self.bus.call(DESTINATION, DESKTOP, REMOTE, method,
                      GLib.Variant(signature, (session, {}, first, second)), None,
                      Gio.DBusCallFlags.NONE, CALL_TIMEOUT, None, sent)

    def _finish_delivery(self, delivery, error=None):
        self.deliveries.popleft()
        if self.deliveries:
            self._send_event()
        if delivery.callback is not None:
            delivery.callback(error)
