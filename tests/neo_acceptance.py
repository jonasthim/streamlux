"""Exercise Neo reports, page navigation, and the Infobar on an isolated desktop."""

import argparse
import io
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, Queue
from types import SimpleNamespace
from unittest.mock import patch


class NeoTransport:
    def __init__(self, path):
        self.uri = path
        self.opened = False
        self.reports = Queue()
        self.screen = None
        self.screen_chunks = bytearray()
        self.colors = {}
        self.screen_writes = 0

    def path(self):
        return self.uri

    def open(self):
        self.opened = True

    def close(self):
        self.opened = False

    def is_open(self):
        return self.opened

    def read(self, length):
        from StreamDeck.Transport.Transport import TransportError

        if not self.opened:
            raise TransportError("Test device disconnected")
        try:
            report = self.reports.get(timeout=.01)
        except Empty:
            return None
        assert len(report) == length
        return report

    def write(self, report):
        if report[:2] == b"\x02\x0b":
            if report[6:8] == b"\0\0":
                self.screen_chunks.clear()
            length = int.from_bytes(report[4:6], "little")
            self.screen_chunks.extend(report[8:8 + length])
            if report[3] == 1:
                self.screen = bytes(self.screen_chunks)
                self.screen_writes += 1

    def write_feature(self, report):
        if report[:2] == b"\x03\x06":
            self.colors[report[2]] = tuple(report[3:6])

    def tap(self, index):
        self.reports.put(bytes(4) + bytes(int(key == index) for key in range(10)))
        self.reports.put(bytes(14))


def exercise(path, desktop, compact):
    from PIL import Image
    from StreamDeck.Devices.StreamDeckNeo import StreamDeckNeo

    from streamlux.hardware import DeviceIdentity, Hardware
    from streamlux.model import Binding, Page, Store, Workspace
    from streamlux.ui import Application, GLib, Gtk

    first, moved = NeoTransport("neo-port-1"), NeoTransport("neo-port-2")
    original, reconnected = StreamDeckNeo(first), StreamDeckNeo(moved)
    inventory = [original]

    def hardware(dispatch, on_event):
        manager = Hardware(dispatch, on_event, identity=lambda deck: DeviceIdentity(deck.id(), 0x0FD9, 0x009A, "neo-fixture"))
        manager.manager = SimpleNamespace(enumerate=lambda: inventory)
        return manager

    workspace = Workspace()
    home = workspace.profile.page
    second, folder = Page("Media"), Page("Links", parent=home.id)
    home.keys["0,0"] = Binding("page", folder.name, folder.id)
    workspace.profile.pages.extend((second, folder))
    Store(path).save(workspace)
    app = Application(SimpleNamespace(config=path, preview=False, background=False))
    with patch("streamlux.ui.Hardware", side_effect=hardware):
        app.register(None)
        app.activate()
    win = app.window
    if compact:
        win.set_default_size(960, 660)
    assert desktop in type(win.get_display()).__name__.casefold()
    context = GLib.MainContext.default()

    def wait_until(predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.005)
        raise AssertionError(f"Neo did not settle. {win.device_status()} · {win.activity[-5:]}")

    def enabled(transport, index):
        return any(transport.colors.get(index, ()))

    def visible_image(transport):
        with Image.open(io.BytesIO(transport.screen)) as image:
            assert image.size == (248, 58)
            return image.getbbox() is not None

    try:
        wait_until(lambda: win.hardware.deck is original and first.screen is not None and enabled(first, 9))
        assert win.layout.infobar and not enabled(first, 8) and visible_image(first)
        start = first.screen
        first.tap(9)
        wait_until(lambda: win.deck_page.id == second.id and enabled(first, 8) and not enabled(first, 9))
        assert first.screen != start
        first.tap(8)
        wait_until(lambda: win.deck_page.id == home.id)
        first.tap(0)
        wait_until(lambda: win.deck_page.id == folder.id and enabled(first, 8))
        assert first.colors[8][0] > first.colors[8][1]
        first.tap(8)
        wait_until(lambda: win.deck_page.id == home.id)

        win.open_control_panel()
        panel = win.panel
        wait_until(lambda: panel.infobar is not None and panel.buttons["touch_point", 1].get_sensitive())
        panel.buttons["touch_point", 1].emit("clicked")
        wait_until(lambda: win.deck_page.id == second.id and panel.infobar.reading.title == "Media")

        with patch("streamlux.clocks.clock_now") as now:
            now.return_value = datetime(2026, 12, 12, 19, 34, tzinfo=UTC)
            win.editor_infobar.get_parent().emit("clicked")
            editor = next(w for w in Gtk.Window.list_toplevels() if w.get_title() == "Neo Infobar")
            content = editor.get_content_area().get_first_child()
            mode = content.get_first_child()
            fields = mode.get_next_sibling()
            zone = fields.get_first_child().get_next_sibling()
            format_picker = zone.get_next_sibling()
            mode.set_selected(1)
            zone.set_text("invalid/timezone")
            editor.response(Gtk.ResponseType.OK)
            assert editor.get_visible() and win.page.infobar is None
            zone.set_text("UTC")
            format_picker.set_selected(1)
            editor.response(Gtk.ResponseType.OK)
            wait_until(lambda: panel.infobar.reading.title == "7:34 PM" and first.screen_writes > 2)
            assert win.editor_infobar.reading.title == "7:34 PM"
            restored = Store(path).load().profile.page.infobar
            assert restored.value == "UTC" and restored.settings["clock_format"] == "12h"
            frame = first.screen
            now.return_value = datetime(2026, 12, 12, 19, 35, tzinfo=UTC)
            context.find_source_by_id(win.clock_source).set_ready_time(0)
            wait_until(lambda: panel.infobar.reading.title == "7:35 PM" and first.screen != frame)
            writes = first.screen_writes
            win.schedule_sync()
            wait_until(lambda: win.sync_source is None)
            assert first.screen_writes == writes

        win.set_deck_sleep(True)
        wait_until(lambda: not enabled(first, 8) and not enabled(first, 9) and not visible_image(first))
        first.tap(8)
        wait_until(lambda: not win.hardware.sleeping and visible_image(first))
        assert win.deck_page.id == second.id
        first.tap(8)
        wait_until(lambda: win.deck_page.id == home.id)

        inventory[:] = [reconnected]
        first.close()
        win.scan(now=True)
        wait_until(lambda: win.hardware.deck is None)
        win.scan(now=True)
        wait_until(lambda: win.hardware.deck is reconnected and moved.screen is not None and enabled(moved, 9))
        original.key_callback(original, 9, True)
        while context.pending():
            context.iteration(False)
        assert win.deck_page.id == home.id
        moved.tap(9)
        wait_until(lambda: win.deck_page.id == second.id and enabled(moved, 8) and not enabled(moved, 9))
        print(f"{desktop}: Neo reports paged and left a folder, redrew an edited clock, slept and recovered after reconnect")
    finally:
        app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), default="x11")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))
    with tempfile.TemporaryDirectory(prefix="streamlux-neo-") as temp:
        exercise(Path(temp) / "workspace.json", args.desktop, args.compact)


if __name__ == "__main__":
    main()
