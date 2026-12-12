"""Exercise Neo reports, page navigation, and the Infobar on an isolated desktop."""

import argparse
import io
import json
import sys
import tempfile
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def install_fixture(store):
    from PIL import Image

    from streamlux.plugins import install

    source = store.plugins.parent / "fixture.streamDeckPlugin"
    pixels = io.BytesIO()
    Image.new("RGB", (18, 18), "#5b34dd").save(pixels, format="PNG")
    layout = {"id": "status", "controller": "Neo", "items": [
        {"type": "pixmap", "key": "icon", "rect": [4, 5, 18, 18]},
        {"type": "text", "key": "label", "rect": [27, 4, 170, 20], "font": {"size": 15}, "alignment": "left"},
        {"type": "bar", "key": "progress", "rect": [4, 33, 120, 10], "bar_fill_c": "#41c6a9"},
        {"type": "gbar", "key": "level", "rect": [142, 30, 80, 14], "bar_fill_c": "yellow"},
    ]}
    with zipfile.ZipFile(source, "w") as archive:
        root = "fixture.neo.sdPlugin/"
        archive.writestr(root + "manifest.json", json.dumps({
            "Name": "Streamlux Neo fixture",
            "UUID": "fixture.neo",
            "CodePath": "plugin.mjs",
            "SDKVersion": 3,
            "Software": {"MinimumVersion": "7.6"},
            "Actions": [{"Name": "Neo Status Fixture", "UUID": "fixture.neo.status", "Controllers": ["Neo"]}],
        }))
        archive.writestr(root + "status.json", json.dumps(layout))
        archive.writestr(root + "icon.png", pixels.getvalue())
        archive.writestr(root + "plugin.mjs", """
            const args = process.argv.slice(2);
            const options = Object.fromEntries(args.filter((_, n) => n % 2 === 0)
                .map((key, n) => [key, args[n * 2 + 1]]));
            const ws = new WebSocket('ws://127.0.0.1:' + options['-port']);
            const send = (event, context, payload) => ws.send(JSON.stringify({event, context, payload}));
            ws.onopen = () => ws.send(JSON.stringify({
                event: options['-registerEvent'], uuid: options['-pluginUUID']
            }));
            ws.onmessage = ({ data }) => {
                const { context, event, payload } = JSON.parse(data);
                if (event === 'willAppear' && payload.controller === 'Neo') {
                    send('setFeedbackLayout', context, {layout: 'status.json'});
                    send('setFeedback', context, {
                        label: {value: payload.settings.label, color: '#ffffff'},
                        icon: 'icon.png', progress: 75, level: 50
                    });
                    send('setSettings', context, {...payload.settings, controller: payload.controller});
                }
                if (event === 'willDisappear') {
                    send('setFeedback', context, {label: 'Late update', progress: 0});
                    send('setGlobalSettings', context, {retired: context});
                }
            };
        """)
    install(source, store.plugins)


def exercise(path, desktop, compact):
    from PIL import Image
    from StreamDeck.Devices.StreamDeckNeo import StreamDeckNeo
    from usb_fixture import ReportTransport

    from streamlux.hardware import DeviceIdentity, Hardware
    from streamlux.infobar import INFOBAR_ADDRESS, INFOBAR_LAYOUT_SIZE
    from streamlux.model import Binding, Page, Store, Workspace
    from streamlux.ui import Application, GLib, Gtk

    class NeoTransport(ReportTransport):
        def __init__(self, path):
            super().__init__(path)
            self.screen = None
            self.screen_chunks = bytearray()
            self.colors = {}
            self.screen_writes = 0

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
    store = Store(path)
    store.save(workspace)
    install_fixture(store)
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

    def open_infobar():
        win.editor_infobar.get_parent().emit("clicked")
        editor = next(w for w in Gtk.Window.list_toplevels() if w.get_title() == "Neo Infobar")
        return editor, editor.get_content_area().get_first_child().get_first_child()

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

        image_path = Path(path).with_name("neo-saver.png")
        Image.new("RGB", (192, 120), "#aa2288").save(image_path)
        win.choose_screensaver(image_path)
        previous_frame = first.screen
        win.saver_test.emit("clicked")
        wait_until(lambda: win.hardware.sleeping and visible_image(first) and first.screen != previous_frame)
        with Image.open(io.BytesIO(first.screen)) as frame:
            red, green, blue = frame.convert("RGB").getpixel((frame.width // 2, frame.height // 2))
            assert red > 130 and green < 65 and blue > 100
        assert not enabled(first, 8) and not enabled(first, 9)
        first.tap(9)
        wait_until(lambda: not win.hardware.sleeping and first.screen == previous_frame)
        assert win.deck_page.id == home.id
        win.saver_remove.emit("clicked")

        win.open_control_panel()
        panel = win.panel
        wait_until(lambda: panel.infobar is not None and panel.buttons["touch_point", 1].get_sensitive())
        panel.buttons["touch_point", 1].emit("clicked")
        wait_until(lambda: win.deck_page.id == second.id and panel.infobar.reading.title == "Media")

        with patch("streamlux.clocks.clock_now") as now:
            now.return_value = datetime(2026, 12, 12, 19, 34, tzinfo=UTC)
            editor, mode = open_infobar()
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

        editor, mode = open_infobar()
        mode.set_selected(2)
        editor.response(Gtk.ResponseType.OK)
        wait_until(lambda: panel.infobar.reading.position_only and panel.infobar.reading.title == "2 / 2")
        assert store.load().profile.page.infobar.kind == "page_indicator"

        editor, mode = open_infobar()
        mode.set_selected(3)
        settings = mode.get_next_sibling().get_next_sibling().get_first_child().get_next_sibling()
        settings.set_text("[]")
        editor.response(Gtk.ResponseType.OK)
        assert editor.get_visible() and win.page.infobar.kind == "page_indicator"
        settings.set_text('{"label": "Recording"}')
        editor.response(Gtk.ResponseType.OK)

        slot_address = ("infobar", INFOBAR_ADDRESS)
        wait_until(lambda: panel.infobar.reading.frame and win.page.infobar.settings.get("controller") == "Neo")
        assert win.editor_infobar.reading.frame == panel.infobar.reading.frame
        pixels = Image.frombytes("RGB", INFOBAR_LAYOUT_SIZE, panel.infobar.reading.frame)
        assert pixels.getpixel((12, 12)) == (91, 52, 221)
        assert any(red > 220 for red, _green, _blue in pixels.crop((27, 4, 197, 24)).getdata())
        assert pixels.getpixel((75, 38)) == (65, 198, 169) and pixels.getpixel((110, 38)) == (64, 64, 68)
        assert pixels.getpixel((181, 43)) == (255, 255, 0)
        assert store.load().profile.page.infobar.settings == {"label": "Recording", "controller": "Neo"}
        with Image.open(io.BytesIO(moved.screen)) as native:
            red, green, blue = native.rotate(180).getpixel((20, 16))
            assert blue > 180 and red < 130 and green < 110
        previous = win.plugins.slots[slot_address].context
        assert not win.plugins.event(*slot_address, "keyDown")
        panel.buttons["touch_point", 0].emit("clicked")
        wait_until(lambda: panel.infobar.reading.frame is None
                   and win.workspace.plugin_settings.get("fixture.neo", {}).get("retired") == previous)
        assert slot_address not in win.plugins.slots
        moved.tap(9)
        wait_until(lambda: panel.infobar.reading.frame is not None and slot_address in win.plugins.slots)
        assert win.plugins.slots[slot_address].context != previous

        editor, mode = open_infobar()
        scope = mode.get_next_sibling().get_next_sibling().get_next_sibling()
        scope.set_selected(1)
        editor.response(Gtk.ResponseType.OK)
        assert store.load().profile.pinned.infobar.kind == "plugin"
        wait_until(lambda: panel.infobar.reading.frame is not None)
        moved.tap(8)
        wait_until(lambda: win.page.id == home.id and panel.infobar.reading.frame is not None)
        inherited = win.plugins.slots[slot_address]
        assert inherited.binding is win.profile.pinned.infobar

        editor, mode = open_infobar()
        scope = mode.get_next_sibling().get_next_sibling().get_next_sibling()
        scope.set_selected(0)
        mode.set_selected(2)
        editor.response(Gtk.ResponseType.OK)
        wait_until(lambda: panel.infobar.reading.title == "1 / 2" and slot_address not in win.plugins.slots)
        editor, mode = open_infobar()
        mode.set_selected(0)
        editor.response(Gtk.ResponseType.OK)
        wait_until(lambda: panel.infobar.reading.frame is not None and win.plugins.slots[slot_address] is not inherited)
        print(f"{desktop}: Neo restored pinned SDK layouts, handled page overrides, slept and recovered after reconnect")
    finally:
        app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), default="x11")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.payload.resolve()), str(Path(__file__).parent)]
    with tempfile.TemporaryDirectory(prefix="streamlux-neo-") as temp:
        exercise(Path(temp) / "workspace.json", args.desktop, args.compact)


if __name__ == "__main__":
    main()
