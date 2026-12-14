"""Temporarily offer text while retaining the current clipboard selection."""

from dataclasses import dataclass

import gi

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, GObject

try:
    gi.require_version("GioUnix", "2.0")
    from gi.repository import GioUnix
except (ImportError, ValueError):
    GioUnix = None

CLIPBOARD_LIMIT = 32 * 1024 * 1024
READ_SIZE = 64 * 1024
PRIORITY = GLib.PRIORITY_DEFAULT
CLIPBOARD = "org.freedesktop.portal.Clipboard"
DESKTOP = "/org/freedesktop/portal/desktop"
PORTAL = "org.freedesktop.portal.Desktop"
FILE_TRANSFER = "application/vnd.portal.filetransfer"
TEXT_FORMATS = ("text/plain;charset=utf-8", "text/plain", "UTF8_STRING")


@dataclass
class Snapshot:
    revision: int
    content: object


class PasteContent(GObject.Object):
    def __init__(self, content, transferred):
        super().__init__()
        self.data = content.encode()
        self.transferred = transferred


def serialize_paste(serializer):
    content = serializer.get_value()
    stream = serializer.get_output_stream()

    def written(output, result):
        try:
            success, count = output.write_all_finish(result)
            if not success or count != len(content.data):
                raise GLib.Error.new_literal(Gio.io_error_quark(), "Could not transfer the text clipboard",
                                             Gio.IOErrorEnum.FAILED)
        except GLib.Error as error:
            serializer.return_error(error)
            return
        serializer.return_success()
        content.transferred()

    stream.write_all_async(content.data, serializer.get_priority(), serializer.get_cancellable(), written)


for mime_type in TEXT_FORMATS[:2]:
    Gdk.content_register_serializer(PasteContent, mime_type, serialize_paste)


def read_formats(formats, open_stream, cancel, done):
    if FILE_TRANSFER in formats:
        done(None, "The clipboard contains an active file transfer")
        return
    saved = {}
    pending = iter(formats)
    remaining = CLIPBOARD_LIMIT

    def advance():
        mime_type = next(pending, None)
        if mime_type is None:
            done(saved, None)
            return
        data = bytearray()

        def opened(stream, error):
            if error or stream is None:
                done(None, error or "Could not read the previous clipboard selection")
                return

            def read(source, result):
                nonlocal remaining
                try:
                    chunk = source.read_bytes_finish(result).get_data()
                except GLib.Error as failure:
                    stream.close_async(PRIORITY)
                    done(None, failure.message)
                    return
                if not chunk:
                    stream.close_async(PRIORITY)
                    saved[mime_type] = bytes(data)
                    advance()
                    return
                remaining -= len(chunk)
                if remaining < 0:
                    stream.close_async(PRIORITY)
                    done(None, "The previous clipboard selection is too large to preserve")
                    return
                data.extend(chunk)
                source.read_bytes_async(min(READ_SIZE, remaining + 1), PRIORITY, cancel, read)

            stream.read_bytes_async(min(READ_SIZE, remaining + 1), PRIORITY, cancel, read)

        open_stream(mime_type, opened)

    advance()


class X11Clipboard:
    def __init__(self, display):
        self.clipboard = display.get_clipboard()
        self.revision = 0
        self.temporary = None
        self.clipboard.connect("changed", self.changed)

    def changed(self, _clipboard):
        self.revision += 1

    def snapshot(self, cancel, done):
        revision = self.revision
        if self.clipboard.is_local():
            done(Snapshot(revision, self.clipboard.get_content()), None)
            return

        def open_stream(mime_type, ready):
            def opened(clipboard, result):
                try:
                    stream, _ = clipboard.read_finish(result)
                except GLib.Error as error:
                    ready(None, error.message)
                else:
                    ready(stream, None)

            self.clipboard.read_async([mime_type], PRIORITY, cancel, opened)

        def saved(contents, error):
            if error:
                done(None, error)
                return
            providers = [Gdk.ContentProvider.new_for_bytes(mime, GLib.Bytes.new(data))
                         for mime, data in contents.items()]
            provider = Gdk.ContentProvider.new_union(providers) if providers else None
            done(Snapshot(revision, provider), None)

        read_formats(self.clipboard.get_formats().get_mime_types(), open_stream, cancel, saved)

    def replace(self, content, snapshot, done, *, transferred):
        if self.revision != snapshot.revision:
            done("The clipboard changed before the text could be pasted")
            return
        self.temporary = Gdk.ContentProvider.new_for_value(GObject.Value(PasteContent, PasteContent(content, transferred)))
        success = self.clipboard.set_content(self.temporary)
        done(None if success else "Could not prepare the text clipboard")

    def restore(self, snapshot, done):
        if self.temporary is None or self.clipboard.get_content() is not self.temporary:
            self.temporary = None
            done(None)
            return
        success = self.clipboard.set_content(snapshot.content)
        self.temporary = None
        if not success or snapshot.content is None:
            done(None if success else "Could not restore the previous clipboard selection")
            return
        cancel = Gio.Cancellable()
        timeout = GLib.timeout_add(500, cancel.cancel)

        def stored(clipboard, result):
            if not cancel.is_cancelled():
                GLib.source_remove(timeout)
            try:
                clipboard.store_finish(result)
            except GLib.Error:
                # The restored clipboard remains available while Streamlux owns it.
                pass
            done(None)

        self.clipboard.store_async(PRIORITY, cancel, stored)


class PortalClipboard:
    def __init__(self, bus, session):
        self.bus = bus
        self.session = session
        self.revision = 0
        self.formats = None
        self.contents = {}
        self.owner = False
        self.paste_transfer = None
        self.watch = bus.signal_subscribe(PORTAL, CLIPBOARD, None, DESKTOP, None,
                                          Gio.DBusSignalFlags.NONE, self.signal)

    def call(self, method, parameters, done=None):
        self.bus.call(PORTAL, DESKTOP, CLIPBOARD, method, parameters, None, Gio.DBusCallFlags.NONE,
                      3000, None, done)

    def request(self, done):
        def answered(connection, result):
            try:
                connection.call_finish(result)
            except GLib.Error:
                done(False)
            else:
                done(True)

        self.call("RequestClipboard", GLib.Variant("(oa{sv})", (self.session, {})), answered)

    def snapshot(self, cancel, done):
        revision = self.revision
        if self.owner:
            done(Snapshot(revision, dict(self.contents)), None)
            return
        if self.formats is None:
            done(None, "The desktop has not reported its clipboard. Copy something or clear it, then retry")
            return

        def open_stream(mime_type, ready):
            self.fd_call("SelectionRead", GLib.Variant("(os)", (self.session, mime_type)),
                         GioUnix.InputStream if GioUnix is not None else Gio.UnixInputStream, cancel, ready)

        read_formats(self.formats, open_stream, cancel,
                     lambda data, error: done(Snapshot(revision, data) if error is None else None, error))

    def fd_call(self, method, arguments, stream_type, cancel, done):
        def answered(connection, result):
            try:
                reply, fds = connection.call_with_unix_fd_list_finish(result)
                fd = fds.get(reply.unpack()[0])
            except (GLib.Error, AttributeError) as error:
                done(None, str(error))
                return
            done(stream_type.new(fd, True), None)

        self.bus.call_with_unix_fd_list(PORTAL, DESKTOP, CLIPBOARD, method, arguments, None,
                                        Gio.DBusCallFlags.NONE, 3000, None, cancel, answered)

    def set_selection(self, contents, done):
        revision = self.revision
        previous = self.contents
        self.contents = contents
        options = {"mime_types": GLib.Variant("as", list(contents))}

        def answered(connection, result):
            try:
                connection.call_finish(result)
            except GLib.Error as error:
                if self.revision == revision:
                    self.contents = previous
                done(error.message)
                return
            if self.revision != revision:
                done("The clipboard changed during text delivery")
                return
            self.owner = bool(contents)
            done(None)

        self.call("SetSelection", GLib.Variant("(oa{sv})", (self.session, options)), answered)

    def replace(self, content, snapshot, done, *, transferred):
        if self.revision != snapshot.revision:
            done("The clipboard changed before the text could be pasted")
            return
        data = content.encode()
        self.paste_transfer = transferred
        self.set_selection(dict.fromkeys(TEXT_FORMATS, data), done)

    def restore(self, snapshot, done):
        self.paste_transfer = None
        if self.owner:
            self.set_selection(snapshot.content, done)
        else:
            done(None)

    def signal(self, _connection, _sender, _path, _interface, name, parameters):
        session, *values = parameters.unpack()
        if session != self.session:
            return
        if name == "SelectionOwnerChanged":
            properties, = values
            self.owner = properties.get("session_is_owner", False)
            if not self.owner:
                self.revision += 1
                self.formats = properties.get("mime_types", [])
                self.contents = {}
        elif name == "SelectionTransfer":
            self.transfer(*values)

    def transfer(self, mime_type, serial):
        transferred = self.paste_transfer

        def acknowledged(connection, result):
            try:
                connection.call_finish(result)
            except GLib.Error:
                return
            if self.paste_transfer is transferred:
                transferred()

        def done(success):
            self.call("SelectionWriteDone", GLib.Variant("(oub)", (self.session, serial, success)),
                      acknowledged if success and transferred is not None else None)

        data = self.contents.get(mime_type)
        if data is None:
            done(False)
            return

        def opened(stream, error):
            if error:
                done(False)
                return
            cancel = Gio.Cancellable()
            timeout = GLib.timeout_add_seconds(3, cancel.cancel)

            def close_stream(output, result, success):
                try:
                    output.close_finish(result)
                except GLib.Error:
                    success = False
                done(success)

            def written(output, result):
                if not cancel.is_cancelled():
                    GLib.source_remove(timeout)
                try:
                    success, count = output.write_all_finish(result)
                except GLib.Error:
                    success, count = False, 0
                output.close_async(PRIORITY, None, close_stream, success and count == len(data))

            stream.write_all_async(data, PRIORITY, cancel, written)

        self.fd_call("SelectionWrite", GLib.Variant("(ou)", (self.session, serial)),
                     GioUnix.OutputStream if GioUnix is not None else Gio.UnixOutputStream, None, opened)

    def close(self):
        self.bus.signal_unsubscribe(self.watch)
