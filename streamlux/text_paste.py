"""Paste text into the focused application and restore the prior selection."""

from gi.repository import Gio, GLib

from .actions import PASTE_LIMIT
from .keyboard import parse
from .text_clipboard import X11Clipboard

PASTE_DELAY_MS = 400
SNAPSHOT_TIMEOUT_MS = 2500
TRANSFER_TIMEOUT_MS = 2500
TRANSFER_POLL_MS = 100
DEFAULT_PASTE = "Ctrl+V"


def validate_text(content, shortcut=DEFAULT_PASTE):
    if not content or "\0" in content:
        raise ValueError("Enter text to paste")
    if len(content.encode()) > PASTE_LIMIT:
        raise ValueError("Text to paste is limited to 256 KiB")
    parse(shortcut if isinstance(shortcut, str) else "")


class PasteDelivery:
    def __init__(self, backend, keyboard, content, shortcut, send_enter, finished, *, available, target_focused):
        self.backend = backend
        self.keyboard = keyboard
        self.content = content
        self.shortcut = shortcut
        self.send_enter = send_enter
        self.finished = finished
        self.available = available
        self.target_focused = target_focused
        self.callback = None
        self.selection = None
        self.cancellable = Gio.Cancellable()
        self.cancelled = False
        self.timeout = GLib.timeout_add(SNAPSHOT_TIMEOUT_MS, self.timed_out)
        self.delivery_timer = None
        self.awaiting_transfer = False
        self.received = False
        GLib.idle_add(self.start)

    def start(self):
        if self.cancelled or self.timeout is None:
            return False
        if error := self.destination_error():
            GLib.source_remove(self.timeout)
            self.timeout = None
            self.complete(error)
        else:
            self.backend.snapshot(self.cancellable, self.saved)
        return False

    def destination_error(self):
        if self.available is not None and not self.available():
            return "Text delivery canceled because the deck disconnected"
        if self.target_focused is not None and not self.target_focused():
            return "Text delivery canceled because the focused window changed"
        return None

    def timed_out(self):
        self.timeout = None
        self.cancellable.cancel()
        self.complete("Timed out while preserving the previous clipboard")
        return False

    def saved(self, snapshot, error):
        if self.cancelled or self.timeout is None:
            return
        GLib.source_remove(self.timeout)
        self.timeout = None
        if error := error or self.destination_error():
            self.complete(error)
            return
        self.selection = snapshot
        self.backend.replace(self.content, snapshot, self.prepared, transferred=self.transferred)

    def prepared(self, error):
        error = error or self.destination_error()
        if error or self.cancelled:
            self.restore(error)
            return
        self.awaiting_transfer = True
        self.send(self.shortcut, self.pasted)

    def send(self, shortcut, done):
        try:
            delivery = self.keyboard.send(shortcut, 1)
        except (OSError, ValueError, GLib.Error) as error:
            done(str(error))
            return
        if delivery is None:
            done(None)
        else:
            delivery.callback = done

    def pasted(self, error):
        if error or self.cancelled:
            self.restore(error)
        elif self.received:
            self.delivery_timer = GLib.timeout_add(PASTE_DELAY_MS, self.settled)
        else:
            deadline = GLib.get_monotonic_time() + TRANSFER_TIMEOUT_MS * 1000
            self.delivery_timer = GLib.timeout_add(TRANSFER_POLL_MS, self.check_transfer, deadline)

    def settled(self):
        self.delivery_timer = None
        self.restore(None)
        return GLib.SOURCE_REMOVE

    def transferred(self):
        if self.awaiting_transfer:
            self.awaiting_transfer = False
            self.received = True
            if self.delivery_timer is not None:
                GLib.source_remove(self.delivery_timer)
                self.delivery_timer = GLib.timeout_add(PASTE_DELAY_MS, self.settled)

    def check_transfer(self, deadline):
        error = self.destination_error()
        if error is None and GLib.get_monotonic_time() < deadline:
            return GLib.SOURCE_CONTINUE
        self.delivery_timer = None
        self.restore(error or "Timed out waiting for the destination to read the paste")
        return GLib.SOURCE_REMOVE

    def restore(self, error):
        self.awaiting_transfer = False
        if self.delivery_timer is not None:
            GLib.source_remove(self.delivery_timer)
            self.delivery_timer = None

        def restored(problem):
            message = problem or error
            if not message and not self.cancelled and self.send_enter:
                if message := self.destination_error():
                    self.complete(message)
                else:
                    self.send("Return", self.complete)
            else:
                self.complete(message)

        self.backend.restore(self.selection, restored)

    def cancel(self):
        self.callback = None
        self.cancelled = True
        if self.timeout is not None:
            GLib.source_remove(self.timeout)
            self.timeout = None
            self.cancellable.cancel()
            self.complete(None)
        elif self.delivery_timer is not None:
            self.restore(None)

    def complete(self, error):
        self.finished(self)
        if self.callback is not None:
            self.callback(error)


class TextPaste:
    def __init__(self, keyboard):
        self.keyboard = keyboard
        self.x11 = None
        self.active = None
        self.after = None

    def start(self, content, shortcut=DEFAULT_PASTE, send_enter=False, *, available=None):
        validate_text(content, shortcut)
        if self.active is not None:
            raise ValueError("A text paste is already in progress")
        portal = self.keyboard.portal
        if portal is not None:
            if portal.clipboard is None or not portal.enabled:
                raise ValueError("Allow keyboard and clipboard control in Streamlux Settings before pasting text")
            if portal.deliveries:
                raise ValueError("Wait for the current keyboard shortcut to finish")
            backend = portal.clipboard
        else:
            if self.x11 is None:
                self.x11 = X11Clipboard(self.keyboard.display)
            backend = self.x11
        self.active = PasteDelivery(backend, self.keyboard, content, shortcut, send_enter, self.finished,
                                    available=available, target_focused=self.keyboard.text_target())
        return self.active

    def finished(self, delivery):
        if self.active is delivery:
            self.active = None
            if self.after is not None:
                callback, self.after = self.after, None

                def after_paste():
                    callback()
                    return False

                GLib.idle_add(after_paste)

    def finish_before(self, callback):
        if self.active is None:
            return False
        self.after = callback
        self.active.cancel()
        return True
