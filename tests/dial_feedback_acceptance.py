"""Verify dial SDK feedback and input using the Stream Deck Plus USB driver."""

import argparse
import io
import json
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def install_fixture(store):
    from streamlux.plugins import install

    source = store.plugins.parent / "meter.streamDeckPlugin"
    layout = {"id": "alternate", "controller": "Encoder", "items": [
        {"type": "pixmap", "key": "pattern", "rect": [0, 0, 200, 100]},
        {"type": "text", "key": "title", "rect": [10, 8, 180, 34], "zOrder": 1, "font": {"size": 20}},
    ]}
    with zipfile.ZipFile(source, "w") as archive:
        root = "fixture.dial.sdPlugin/"
        archive.writestr(root + "manifest.json", json.dumps({
            "Name": "Streamlux dial fixture", "UUID": "fixture.dial", "SDKVersion": 3,
            "CodePath": "plugin.mjs", "Software": {"MinimumVersion": "7.6"},
            "Actions": [{"Name": "Meter", "UUID": "fixture.dial.meter", "Controllers": ["Encoder"],
                         "Encoder": {"layout": "$B1", "Icon": "meter", "background": "backdrop"}}],
        }))
        archive.writestr(root + "alternate.json", json.dumps(layout))
        for name, width, height, shade in (("meter", 36, 36, "#6144e0"), ("backdrop", 200, 100, "#302608"),
                                           ("alternate", 200, 100, "#23468d")):
            archive.writestr(root + f"{name}.svg", f"""
                <svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">
                  <rect width="{width}" height="{height}" fill="{shade}" />
                </svg>""")
        archive.writestr(root + "plugin.mjs", """
            const args = process.argv.slice(2);
            const options = Object.fromEntries(args.filter((_, n) => n % 2 === 0)
                .map((key, n) => [key, args[n * 2 + 1]]));
            const ws = new WebSocket('ws://127.0.0.1:' + options['-port']);
            const send = (event, context, payload) => ws.send(JSON.stringify({event, context, payload}));
            const states = new Map();
            ws.onopen = () => ws.send(JSON.stringify({
                event: options['-registerEvent'], uuid: options['-pluginUUID']
            }));
            ws.onmessage = ({ data }) => {
                const { context, event, payload } = JSON.parse(data);
                if (event === 'willAppear' && payload.controller === 'Encoder') {
                    states.set(context, {level: payload.settings.level ?? 35,
                        column: payload.coordinates.column, mode: 'meter'});
                }
                const state = states.get(context);
                if (!state) return;
                if (event === 'willDisappear') {
                    states.delete(context);
                    send('setFeedback', context, {pattern: 'meter.svg', title: 'Retired'});
                    send('setGlobalSettings', context, {retired: context});
                    return;
                }
                if (event === 'dialRotate') {
                    state.level += payload.ticks;
                    state.pressed = payload.pressed;
                }
                if (event === 'dialUp') {
                    state.mode = 'wide';
                    send('setFeedbackLayout', context, {layout: 'alternate.json'});
                }
                if (event === 'touchTap') {
                    state.tap = payload.tapPos;
                    state.hold = payload.hold;
                    state.taps = (state.taps ?? 0) + 1;
                }
                if (state.mode === 'wide') {
                    send('setFeedback', context, {pattern: 'alternate.svg', title: 'Alternate view'});
                } else {
                    send('setFeedback', context, {title: 'Live meter', value: state.level + '%',
                        indicator: state.level});
                }
                send('setSettings', context, state);
            };
        """)
    install(source, store.plugins)


def exercise(path, desktop, compact, xl):
    from PIL import Image
    from StreamDeck.Devices.StreamDeckPlus import StreamDeckPlus
    from StreamDeck.Devices.StreamDeckPlusXL import StreamDeckPlusXL
    from usb_fixture import ReportTransport

    from streamlux.hardware import DIAL_LAYOUT_SIZE, DeviceIdentity, Hardware
    from streamlux.model import Binding, Page, Store, Workspace
    from streamlux.ui import Application, GLib

    model = StreamDeckPlusXL if xl else StreamDeckPlus
    report_size = 64 if xl else 14
    dial = model.DIAL_COUNT - 1 if xl else 0
    left = dial * DIAL_LAYOUT_SIZE[0]

    class PlusTransport(ReportTransport):
        screen = None

        def __init__(self, path):
            super().__init__(path)
            self.chunks = bytearray()

        def write(self, report):
            if report[:2] == b"\x02\x0c":
                if report[11:13] == b"\0\0":
                    self.chunks.clear()
                length = int.from_bytes(report[13:15], "little")
                self.chunks.extend(report[16:16 + length])
                if report[10]:
                    self.screen = bytes(self.chunks)

        def write_feature(self, _report):
            pass

        def turn(self, dial, ticks):
            report = bytearray(report_size)
            report[1], report[4], report[5 + dial] = 3, 1, ticks % 256
            self.reports.put(bytes(report))

        def press(self, dial, pressed):
            report = bytearray(report_size)
            report[1], report[5 + dial] = 3, int(pressed)
            self.reports.put(bytes(report))

        def touch(self, x, y, *, hold=False):
            report = bytearray(report_size)
            report[1], report[4] = 2, 2 if hold else 1
            report[6:10] = x.to_bytes(2, "little") + y.to_bytes(2, "little")
            self.reports.put(bytes(report))

        def key(self, index):
            report = bytearray(report_size)
            report[4 + index] = 1
            self.reports.put(bytes(report))
            self.reports.put(bytes(report_size))

    transport = PlusTransport("fixture-plus")
    deck = model(transport)

    def hardware(dispatch, on_event):
        manager = Hardware(dispatch, on_event, identity=lambda _: DeviceIdentity(deck.id(), 0x0FD9, 0x0084, "plus"))
        manager.manager = SimpleNamespace(enumerate=lambda: [deck])
        return manager

    workspace = Workspace()
    home, other = workspace.profile.page, Page("Other")
    dial_address = f"{dial}:press"
    home.dials[dial_address] = Binding("plugin", "Meter", "fixture.dial.meter")
    home.keys["0,0"] = Binding("next")
    other.keys["0,0"] = Binding("previous")
    workspace.profile.pages.append(other)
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
        raise AssertionError(f"Plus fixture did not settle. {win.device_status()} · {win.activity[-6:]}")

    def binding():
        return win.deck_page.dial_binding(dial, "press")

    def image():
        with Image.open(io.BytesIO(transport.screen)) as frame:
            display = frame.rotate(-model.TOUCHSCREEN_ROTATION, expand=True)
            assert display.size == (model.TOUCHSCREEN_PIXEL_WIDTH, 100)
            return display

    address = ("dials", dial_address)
    try:
        wait_until(lambda: win.hardware.deck is deck and transport.screen and binding().settings.get("level") == 35)
        win.open_control_panel()
        panel = win.panel
        wait_until(lambda: panel.dial_feedback[dial][1].frame)
        initial = image()
        before = panel.dial_feedback[dial][1].frame
        picture = Image.frombytes("RGB", DIAL_LAYOUT_SIZE, before)
        assert picture.getpixel((30, 59)) == (97, 68, 224)
        assert picture.getpixel((5, 6)) == (48, 38, 8)
        assert picture.getpixel((85, 82)) == (117, 215, 182)
        assert picture.getpixel((130, 82)) == (64, 64, 68)
        expected = initial.getpixel((left + 85, 82))
        assert expected[1] > 170 and expected[2] > 140
        assert binding().settings["column"] == dial
        assert win.editor_dial_feedback[dial][0].get_visible_child_name() == "feedback"
        assert win.editor_dial_feedback[dial][1].frame == before
        assert not panel.dial_feedback[(dial + 1) % model.DIAL_COUNT][0].get_visible()

        transport.press(dial, True)
        transport.turn(dial, 25)
        wait_until(lambda: binding().settings["level"] == 60 and panel.dial_feedback[dial][1].frame != before)
        assert binding().settings["pressed"] is True
        assert image().getpixel((left + 129, 81))[1] > 170
        assert image().crop((400, 0, 600, 100)).tobytes() == initial.crop((400, 0, 600, 100)).tobytes()
        transport.press(dial, False)
        wait_until(lambda: binding().settings["mode"] == "wide" and image().getpixel((left + 3, 3))[2] > 120)

        transport.touch(left + 123, 43)
        wait_until(lambda: binding().settings.get("tap") == [123, 43])
        assert binding().settings["hold"] is False
        transport.touch(left + 47, 21, hold=True)
        wait_until(lambda: binding().settings.get("tap") == [47, 21] and binding().settings["hold"])
        panel.dial_feedback[dial][0].emit("clicked")
        wait_until(lambda: binding().settings.get("tap") == [100, 50] and not binding().settings["hold"])
        assert store.load().profile.page.dials[dial_address].settings["taps"] == 3

        win.set_deck_sleep(True)
        wait_until(lambda: image().getbbox() is None)
        transport.touch(left + 21, 33)
        wait_until(lambda: not win.hardware.sleeping and image().getpixel((left + 3, 3))[2] > 120)
        assert binding().settings["taps"] == 3

        previous = win.plugins.slots[address].context
        transport.key(0)
        wait_until(lambda: win.deck_page.id == other.id and not panel.dial_feedback[dial][0].get_visible()
                   and win.workspace.plugin_settings.get("fixture.dial", {}).get("retired") == previous)
        assert address not in win.plugins.slots
        assert image().getpixel((left + 3, 3))[2] < 60
        transport.key(0)
        wait_until(lambda: win.deck_page.id == home.id and panel.dial_feedback[dial][0].get_visible())
        assert win.plugins.slots[address].context != previous
        assert panel.dial_feedback[dial][1].frame is not None
        print(f"{desktop}: {deck.deck_type()} SDK preset and custom feedback matched live turns, presses and taps")
    finally:
        app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), default="x11")
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--xl", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.payload.resolve()), str(Path(__file__).parent)]
    with tempfile.TemporaryDirectory(prefix="streamlux-dial-") as temp:
        exercise(Path(temp) / "workspace.json", args.desktop, args.compact, args.xl)


if __name__ == "__main__":
    main()
