"""Exercise Galleon USB reports and routed profiles on an isolated desktop."""

import argparse
import io
import json
import sys
import tempfile
import time
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def exercise(path, desktop, compact):
    from PIL import Image, ImageDraw
    from StreamDeck.DeviceManager import DeviceManager
    from StreamDeck.Transport.Transport import TransportError
    from usb_fixture import ReportTransport

    from streamlux.__main__ import main as streamlux_main
    from streamlux.actions import ELGATO_BRIGHTNESS
    from streamlux.audio_monitor import CHECKING, AudioMonitor, summarize_application
    from streamlux.elgato_export import prepare_elgato_profile
    from streamlux.hardware import Hardware, physical_identity
    from streamlux.importer import read_profiles
    from streamlux.layouts import (
        GALLEON_100_MODEL,
        GALLEON_100_NAME,
        PREVIEW_MODELS,
        PREVIEWS,
        profile_preview,
    )
    from streamlux.model import Binding, Page, Store, Workspace
    from streamlux.profile_sharing import (
        prepare_profile_export,
        prepare_profile_import,
        save_profile_bundle,
    )
    from streamlux.screensaver import Screensaver, store_artwork
    from streamlux.ui import Application, GLib
    from streamlux.usb import GALLEON_USB, Galleon100SD, USBDeviceManager, host_clock

    host_offset = 0.0

    def device_time():
        return host_clock() + host_offset

    sysfs = path.parent / "sysfs"
    sysfs.mkdir()

    def module(port, interface, product=GALLEON_USB[1]):
        parent = path.parent / "devices" / port
        name = f"{port}:1.{interface}"
        address = parent / name
        address.mkdir(parents=True)
        (parent / "idVendor").write_text(f"{GALLEON_USB[0]:04x}\n")
        (parent / "idProduct").write_text(f"{product:04x}\n")
        (parent / "serial").write_text("Fixture-Galleon\n")
        number = address / "bInterfaceNumber"
        number.write_text(f"{interface:02x}\n")
        (sysfs / name).symlink_to(address)
        fixture = ReportTransport(name)
        return SimpleNamespace(path=name, number=number, product=product, reports=fixture.reports, present=True,
                               opens=0, closes=0, pings=0, screen=None, screen_writes=0, brightness=None, keys={},
                               last_feature_at=None, last_ping=None, mode_ready_at=None, leds={}, ring_writes=[])

    first, moved, interrupted = module("1-1", 0), module("1-2", 0), module("1-4", 0)
    keypad, consumer, keyboard = module("1-1", 1), module("1-1", 2), module("1-3", 0, 0x2B0C)
    inventory = [first, keypad, consumer, keyboard]

    class GalleonTransport(ReportTransport):
        def __init__(self, state):
            super().__init__(state.path)
            self.module = state
            self.reports = state.reports
            self.screen_chunks = bytearray()
            self.key_chunks = {}

        def vendor_id(self):
            return GALLEON_USB[0]

        def product_id(self):
            return self.module.product

        def open(self):
            self.module.opens += 1
            super().open()
            self.module.opened_at = device_time()

        def close(self):
            if self.opened:
                self.module.closes += 1
            super().close()

        def read(self, length):
            if not self.module.present:
                raise TransportError("Test device unplugged")
            return super().read(length)

        def write_feature(self, payload):
            if not self.module.present:
                raise TransportError("Test device unplugged")
            assert self.opened and len(payload) == 32
            now = time.monotonic()
            if self.module.last_feature_at is not None:
                assert now - self.module.last_feature_at >= .0019, "Galleon feature reports arrived too quickly"
            self.module.last_feature_at = now
            if payload[:2] == b"\x03\x27":
                assert not any(payload[2:])
                ping = device_time()
                assert ping - self.module.opened_at >= .199
                if self.module.last_ping is None or ping - self.module.last_ping >= 2.0:
                    self.module.mode_ready_at = ping + 1
                self.module.last_ping = ping
                self.module.pings += 1
            elif payload[:2] == b"\x03\x24":
                index = payload[2]
                assert self.module.pings and index < 8 and not any(payload[6:])
                self.module.leds[index] = tuple(payload[3:6])
                self.module.ring_writes.append(index)
            else:
                assert self.module.pings and payload[:2] == b"\x03\x08"
                self.module.brightness = payload[2]

        def write(self, payload):
            assert self.opened and self.module.pings and len(payload) == 1024
            assert device_time() >= self.module.mode_ready_at
            if payload[:2] == b"\x02\x07":
                index = payload[2]
                assert 0 <= index < 12
                length = int.from_bytes(payload[4:6], "little")
                if payload[6:8] == b"\0\0":
                    self.key_chunks[index] = bytearray()
                self.key_chunks[index].extend(payload[8:8 + length])
                if payload[3]:
                    self.module.keys[index] = bytes(self.key_chunks[index])
            elif payload[:2] == b"\x02\x0c":
                assert tuple(int.from_bytes(payload[n:n + 2], "little") for n in (2, 4, 6, 8)) == (0, 0, 720, 384)
                if payload[11:13] == b"\0\0":
                    self.screen_chunks.clear()
                length = int.from_bytes(payload[13:15], "little")
                self.screen_chunks.extend(payload[16:16 + length])
                if payload[10]:
                    self.module.screen = bytes(self.screen_chunks)
                    self.module.screen_writes += 1
            else:
                assert payload[:2] == b"\x02\0"

    def enumerate_devices(vid, pid):
        if vid != GALLEON_USB[0]:
            return []
        return [GalleonTransport(state) for state in inventory if state.present and state.product == pid]

    def device_manager():
        with patch.object(DeviceManager, "_get_transport", return_value=SimpleNamespace(enumerate=enumerate_devices)):
            return USBDeviceManager(sysfs=sysfs)

    manager = device_manager()
    candidate, = manager.enumerate()
    assert isinstance(candidate, Galleon100SD) and candidate.id() == first.path
    first.number.write_text("01\n")
    try:
        candidate.open()
    except TransportError:
        assert first.opens == 0
    else:
        raise AssertionError("An interface changed role after discovery and was opened")
    first.number.write_text("00\n")

    with (patch("streamlux.usb.USBDeviceManager", return_value=manager),
          patch.object(sys, "argv", ["streamlux", "--list-devices"]), redirect_stdout(io.StringIO()) as output):
        assert streamlux_main() == 0
    assert output.getvalue().splitlines() == [f"{GALLEON_100_NAME}  1b1c:2b18"]

    def light(operation, title):
        return {"UUID": ELGATO_BRIGHTNESS, "Settings": {"actionIdx": operation}, "States": [{"Title": title}]}

    def hardware(dispatch, on_event):
        device = Hardware(dispatch, on_event, identity=lambda fixture: physical_identity(fixture, sysfs))
        device.manager = manager
        return device

    source = path.with_suffix(".streamDeckProfile")
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("galleon.sdProfile/manifest.json", json.dumps({
            "Name": "Galleon fixture", "Device": {"Model": GALLEON_100_MODEL}, "Controllers": [
                {"Type": "Keypad", "Actions": {"0,0": {"UUID": ELGATO_BRIGHTNESS}}},
                {"Type": "Encoder", "Routers": {"0,0": "0,7", "1,0": "1,1"}, "Actions": {
                    "0,0": {"UUID": ELGATO_BRIGHTNESS},
                    "1,0": light(5, "Dim"), "1,1": light(3, "Bright"),
                }},
            ],
        }))
    profile, = read_profiles(source)
    layout = PREVIEW_MODELS[GALLEON_100_NAME]
    assert profile_preview(profile, PREVIEWS[0]) == layout and (layout.rows, layout.columns, layout.dials) == (4, 3, 2)
    home, other = profile.page, Page("Alternate")
    profile.pages.append(other)
    home.keys["2,3"] = Binding("toggle_panel", "Last key")
    stack = home.dial_stacks["1"]
    assert stack.routed and stack.selected == 1 and [layer["press"].title for layer in stack.layers] == ["Dim", "Bright"]

    state, store = Workspace(profiles=[profile]), Store(path)
    idle_art = Image.new("RGB", (480, 896), "blue")
    ImageDraw.Draw(idle_art).rectangle((0, 0, 479, 255), fill="red")
    with io.BytesIO() as data:
        idle_art.save(data, format="PNG")
        asset, _ = store_artwork(store.screensavers, data.getvalue())
    state.screensaver = Screensaver(asset=asset, brightness=20)
    store.save(state)
    share = path.with_suffix(".streamlux-profiles")
    save_profile_bundle(share, store, prepare_profile_export(state, [profile.id]))
    shared, = prepare_profile_import(share, Workspace()).profiles
    assert shared.page.dial_stacks["1"] == stack

    plan = prepare_elgato_profile(store, profile, GALLEON_100_NAME)
    assert not plan.omissions and not plan.adjustments
    export = path.with_name("export.streamDeckProfile")
    plan.save(export)
    with zipfile.ZipFile(export) as archive:
        assert json.loads(archive.read("package.json"))["DeviceModel"] == GALLEON_100_MODEL
        controllers = [controller for name in archive.namelist() if name.endswith("manifest.json")
                       for controller in json.loads(archive.read(name)).get("Controllers", [])
                       if controller["Type"] == "Encoder" and controller["Actions"]]
        encoder, = controllers
        assert encoder["Routers"] == {"0,0": "0,0", "1,0": "1,1"}
        assert set(encoder["Actions"]) == {"0,0", "1,0", "1,1"}
        assert encoder["Actions"]["0,0"]["UUID"] == ELGATO_BRIGHTNESS
        assert encoder["Actions"]["0,0"]["Settings"] == {"actionIdx": 0}
    imported, = read_profiles(export)
    assert imported.page.dial_stacks["1"].routed and imported.page.dial_stacks["1"].selected == 1
    assert imported.page.keys["0,0"].value == "10"
    assert imported.page.dials["0:cw"].settings["elgato_brightness_dial"] is True
    print(f"{desktop}: recovered the Galleon dial with a missing route and re-exported its normal address")
    generic = prepare_elgato_profile(store, profile, "Stream Deck +")
    assert len(generic.omissions) == 1 and "Key 2,3" in generic.omissions[0]
    assert any("regular dial stack" in note for note in generic.adjustments)

    left_target, right_target = "id:org.streamlux.Left", "id:org.streamlux.Right"
    other.dials.update(home.dials)
    home.dials["0:press"] = Binding("audio_app", settings={"audio_target": left_target})
    stack.layers[1]["cw"] = Binding("audio_app", settings={"audio_target": right_target})
    store.save(state)

    app = Application(SimpleNamespace(config=path, preview=False, background=False))
    audio_start = patch.object(AudioMonitor, "start", lambda monitor: monitor.publish_status(CHECKING))
    audio_start.start()
    clock = patch("streamlux.usb.host_clock", new=device_time)
    clock.start()
    with patch("streamlux.ui.Hardware", side_effect=hardware):
        app.register(None)
        started = time.monotonic()
        app.activate()
        activate_time = time.monotonic() - started
    win = app.window
    if compact:
        win.set_default_size(960, 660)
    assert desktop in type(win.get_display()).__name__.casefold()
    GLib.source_remove(win.tick_source)
    win.tick_source = None
    context = GLib.MainContext.default()
    now = [0.0]
    win.countdowns.clock = lambda: now[0]
    win.open_control_panel()

    def wait_until(predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.005)
        raise AssertionError(f"Galleon fixture timed out. {win.activity[-10:]}")

    def dial(state, *, left=0, right=0, turn=False):
        state.reports.put(bytes((1, 3, 3, 0, turn, left % 256, right % 256)) + bytes(505))

    def press(down, state=first):
        dial(state, right=int(down))
        wait_until(lambda: (("dials", 1) in win.hardware.held_buttons) == down)

    def key(state, index):
        state.reports.put(bytes((1, 0, 12, 0)) + bytes(int(number == index) for number in range(12)) + bytes(496))
        state.reports.put(bytes((1, 0, 12, 0)) + bytes(508))

    def pixel(image, point):
        with Image.open(io.BytesIO(image)) as frame:
            return frame.getpixel(point)

    def publish_audio(left, right=0):
        readings = {}
        for target, percent, muted in ((left_target, left, False), (right_target, right, True)):
            stream = SimpleNamespace(percent=percent, muted=muted)
            readings[target] = summarize_application(SimpleNamespace(streams=[stream]))
        win.audio_monitor.publish(readings, {}, None)

    def ring(module, index):
        leds = (5, 4, 7, 6) if index == 0 else (3, 2, 1, 0)
        return tuple(module.leds.get(led) for led in leds)

    def check_editor_responsive(module, screen_writes):
        on_idle = []
        GLib.idle_add(lambda: on_idle.append(module.screen_writes))
        wait_until(lambda: on_idle)
        assert on_idle == [screen_writes]

    try:
        check_editor_responsive(first, 0)
        wait_until(lambda: win.hardware.deck and win.panel.dial_routes.get(1) and first.screen is not None)
        assert win.hardware.deck.id() == first.path and win.layout == layout and not win.hardware.deck.is_touch()
        assert win.plugins.device_type(win.layout) == 12
        assert first.brightness == 70 and set(first.keys) == set(range(12))
        with Image.open(io.BytesIO(first.keys[11])) as frame:
            assert frame.size == (160, 160)
        with Image.open(io.BytesIO(first.screen)) as frame:
            assert frame.size == (720, 384)
        assert first.pings >= 2
        dark = (0, 0, 0)
        assert ring(first, 0) == ring(first, 1) == (dark,) * 4
        assert win.audio_monitor.targets == {left_target, right_target}
        publish_audio(40)
        wait_until(lambda: ring(first, 0) == ((58, 115, 94), (58, 115, 94), dark, dark))
        assert ring(first, 1) == ((178, 116, 48), dark, dark, dark)
        ring_writes = len(first.ring_writes)
        publish_audio(41)
        win.sync_deck()
        assert len(first.ring_writes) == ring_writes
        screen_writes = first.screen_writes
        win.sync_deck()
        assert first.screen_writes == screen_writes
        host_offset += 3.0
        started = time.monotonic()
        win.sync_deck()
        recovery_time = time.monotonic() - started
        assert first.screen_writes == screen_writes
        check_editor_responsive(first, screen_writes)
        wait_until(lambda: first.screen_writes == screen_writes + 1 and first.brightness == 70)
        assert first.ring_writes[ring_writes:] == [5, 4, 7, 6, 3, 2, 1, 0]
        assert pixel(first.screen, (500, 198))[1] > 170
        assert pixel(first.screen, (500, 6))[1] < 100
        current = win.page.dial_stacks["1"]
        route = win.panel.dial_routes[1]
        wait_until(lambda: route.get_label() == "Layer 2/2 · Switch")
        press(True)
        now[0] += .2
        press(False)
        assert current.selected == 1 and win.brightness.get_value() == 75
        dial(first, turn=True, left=-2)
        wait_until(lambda: first.brightness == 65)
        dial(first, turn=True, left=2)
        wait_until(lambda: first.brightness == 75)
        assert ring(first, 0) == ((62, 123, 101), (62, 123, 101), dark, dark)

        press(True)
        now[0] += 3
        press(False)
        wait_until(lambda: route.get_label() == "Layer 1/2 · Switch")
        assert current.selected == 0 and win.brightness.get_value() == 75
        wait_until(lambda: pixel(first.screen, (500, 6))[1] > 170 and ring(first, 1) == (dark,) * 4)
        win.panel.buttons["dials", 1].emit("clicked")
        wait_until(lambda: win.brightness.get_value() == 25)

        press(True)
        win.choose_page(win.profile.pages[1])
        win.choose_page(win.profile.pages[0])
        now[0] += 4
        press(False)
        assert current.selected == 0 and win.brightness.get_value() == 25
        wait_until(lambda: route.get_visible())
        route.emit("clicked")
        wait_until(lambda: current.selected == 1)
        assert store.load().profile.page.dial_stacks["1"].selected == 1
        publish_audio(41, right=51)
        wait_until(lambda: ring(first, 1) == ((64, 42, 17), (64, 42, 17), (64, 42, 17), dark))
        key(first, 11)
        wait_until(lambda: not win.panel_visible)

        win.set_deck_sleep(True)
        wait_until(lambda: first.brightness == 20 and pixel(first.screen, (360, 192))[0] > 200)
        assert pixel(first.keys[11], (80, 80))[2] > 200
        assert ring(first, 0) == ring(first, 1) == (dark,) * 4
        screen_writes = first.screen_writes
        host_offset += 3.0
        win.sync_deck()
        check_editor_responsive(first, screen_writes)
        wait_until(lambda: first.screen_writes == screen_writes + 1)
        assert first.brightness == 20 and ring(first, 0) == ring(first, 1) == (dark,) * 4
        dial(first, turn=True, left=1)
        wait_until(lambda: not win.hardware.sleeping and first.brightness == 25)
        publish_audio(41, right=51)
        wait_until(lambda: ring(first, 0) == ((21, 41, 34), (21, 41, 34), dark, dark))

        first.present = False
        wait_until(lambda: first.closes == 1)
        pings = first.pings
        inventory[:] = [interrupted, keyboard]
        win.scan(now=True)
        win.scan(now=True)
        wait_until(lambda: interrupted.pings >= 1)
        check_editor_responsive(interrupted, 0)
        interrupted_session = win.hardware.session
        interrupted.present = False
        inventory[:] = [moved, keyboard]
        started = time.monotonic()
        win.scan(now=True)
        win.scan(now=True)
        reconnect_time = time.monotonic() - started
        assert interrupted.closes == 1
        check_editor_responsive(moved, 0)
        with patch.object(win.hardware, "output_ready") as ready:
            win.hardware.redraw_after_settling(interrupted_session)
            ready.assert_not_called()
        wait_until(lambda: win.hardware.deck and win.hardware.deck.id() == moved.path and moved.screen is not None)
        assert win.page.dial_stacks["1"].selected == 1 and moved.brightness == 25
        wait_until(lambda: moved.pings >= 2)
        assert first.pings == pings and interrupted.screen_writes == 0
        assert not any(state.opens for state in (keypad, consumer, keyboard))
        publish_audio(41, right=51)
        wait_until(lambda: ring(moved, 1) == ((64, 42, 17), (64, 42, 17), (64, 42, 17), dark))
        press(True, moved)
        now[0] += .2
        press(False, moved)
        wait_until(lambda: moved.brightness == 75)
        key(moved, 0)
        wait_until(lambda: moved.brightness == 85)
        win.choose_page(win.profile.pages[1])
        win.brightness.set_value(73)
        for ticks, expected in ((1, 75), (-1, 70)):
            dial(moved, left=ticks, turn=True)
            wait_until(lambda expected=expected: moved.brightness == expected)
        dial(moved, left=1)
        wait_until(lambda: ("dials", 0) in win.hardware.held_buttons)
        dial(moved, left=2, turn=True)
        wait_until(lambda: moved.brightness == 72)
        dial(moved)
        wait_until(lambda: ("dials", 0) not in win.hardware.held_buttons)
        print(f"{desktop}: Galleon restored both dial slots and their route, recognized tap and hold, and exported the selection")
        print(f"{desktop}: Galleon USB discovery, keepalive recovery, key images, upper display, sleep, and reconnect passed")
        print(f"{desktop}: Galleon dial rings followed volume and mute, respected brightness, and recovered after sleep and reconnect")
        print(f"{desktop}: Galleon editor remained responsive during USB settling "
              f"(activation {activate_time:.3f}s, recovery sync {recovery_time:.3f}s, reconnect scans {reconnect_time:.3f}s)")
        print(f"{desktop}: Windows brightness import restored a default key and normal and held dial adjustments")
    finally:
        app.close_application()
        clock.stop()
        audio_start.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), default="x11")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.payload.resolve()), str(Path(__file__).parent)]
    with tempfile.TemporaryDirectory(prefix="streamlux-galleon-") as temp:
        exercise(Path(temp) / "workspace.json", args.desktop, args.compact)


if __name__ == "__main__":
    main()
