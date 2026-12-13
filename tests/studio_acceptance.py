"""Exercise Studio key, dial, and light reports on an isolated desktop."""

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


def exercise(path, desktop, compact):
    from PIL import Image
    from StreamDeck.Devices.StreamDeckStudio import StreamDeckStudio
    from usb_fixture import ReportTransport

    from streamlux.audio_monitor import CHECKING, AudioMonitor, summarize_application
    from streamlux.elgato_export import EXPORT_TARGETS
    from streamlux.hardware import DeviceIdentity, Hardware
    from streamlux.importer import read_profiles
    from streamlux.layouts import PREVIEW_MODELS, PREVIEWS, profile_preview
    from streamlux.model import Binding, Page, Store, Workspace
    from streamlux.profile_sharing import (
        prepare_profile_export,
        prepare_profile_import,
        save_profile_bundle,
    )
    from streamlux.ui import Application, GLib

    class StudioTransport(ReportTransport):
        def __init__(self, path):
            super().__init__(path)
            self.key_frames = {}
            self.lights = {}
            self.light_writes = 0
            self.brightness = None

        def write(self, data):
            if data[:2] == bytes((2, 7)):
                index = data[2]
                length = int.from_bytes(data[4:6], "little")
                page = int.from_bytes(data[6:8], "little")
                prior = self.key_frames[index] if page else b""
                self.key_frames[index] = prior + data[8:8 + length]
            elif data[0] == 2 and data[1] in (15, 16):
                self.lights[data[1], data[2]] = bytes(data[3:])
                self.light_writes += 1

        def write_feature(self, data):
            if data[:2] == bytes((3, 8)):
                self.brightness = data[2]

        def key(self, index):
            self.reports.put(bytes(4) + bytes(int(key == index) for key in range(32)) + bytes(7))
            self.reports.put(bytes(43))

        def dial(self, *, press=False, left=0, right=0):
            self.reports.put(bytes((0, 3, 0, 0, not press, left % 256, right % 256)) + bytes(36))
            if press:
                self.reports.put(bytes((0, 3)) + bytes(41))

        def segments(self, index):
            ring = self.lights.get((15, index), b"")
            return sum(any(ring[offset:offset + 3]) for offset in range(0, len(ring), 3))

        def knob(self, index):
            return self.lights.get((16, index))

    first, moved = StudioTransport("studio-port-1"), StudioTransport("studio-port-2")
    original, reconnected = StreamDeckStudio(first), StreamDeckStudio(moved)
    inventory = [original]

    def hardware(dispatch, on_event):
        manager = Hardware(dispatch, on_event, identity=lambda deck:
                           DeviceIdentity(deck.id(), 0x0FD9, 0x00AA, "studio-fixture"))
        manager.manager = SimpleNamespace(enumerate=lambda: inventory)
        return manager

    archive_path = path.with_suffix(".streamDeckProfile")
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("package.json", json.dumps({"DeviceModel": "20GBO9901"}))
        archive.writestr("studio.sdProfile/manifest.json", json.dumps({"Name": "Studio fixture", "Actions": {"0,0": {
            "UUID": "com.elgato.streamdeck.system.website", "Settings": {"path": "https://example.com"},
            "States": [{"Title": "First key"}],
        }}}))
    profile, = read_profiles(archive_path)
    studio_layout = PREVIEW_MODELS["Stream Deck Studio"]
    assert profile.source_model == "20GBO9901" and profile_preview(profile, PREVIEWS[0]) == studio_layout
    assert studio_layout.name not in EXPORT_TARGETS

    audio_target = "id:org.streamlux.StudioFixture"
    audio = Binding("audio_app", settings={"audio_target": audio_target})
    home, second = profile.page, Page("Alternate")
    profile.pages.append(second)
    home.keys["15,1"] = Binding("toggle_panel", "Last key")
    home.dials = {"0:cw": audio, "0:ccw": audio, "0:press": Binding("set_brightness", value="60"),
                  "1:press": Binding("page", value=second.id), "1:cw": Binding("brightness", value="5"),
                  "1:ccw": Binding("brightness", value="5")}
    second.dials = {"0:cw": audio,
                    "0:ccw": Binding("audio_app", settings={"audio_target": "id:org.streamlux.OtherFixture"}),
                    "1:press": Binding("page", value=home.id)}
    state, store = Workspace(profiles=[profile]), Store(path)
    share = path.with_suffix(".streamlux-profiles")
    save_profile_bundle(share, store, prepare_profile_export(state, [profile.id]))
    shared, = prepare_profile_import(share, Workspace()).profiles
    assert profile_preview(shared, PREVIEWS[0]) == studio_layout
    assert shared.page.keys["15,1"].title == "Last key" and shared.page.dials["0:cw"].settings == audio.settings
    store.save(state)

    app = Application(SimpleNamespace(config=store.path, preview=False, background=False))
    with patch("streamlux.ui.Hardware", side_effect=hardware), patch.object(AudioMonitor, "start", lambda monitor:
                                                                           monitor.publish_status(CHECKING)):
        app.register(None)
        app.activate()
        try:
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
                raise AssertionError(f"Studio fixture timed out. {win.activity[-10:]}")

            def publish(percent, muted=False):
                app_state = SimpleNamespace(streams=[SimpleNamespace(percent=percent, muted=muted)])
                win.audio_monitor.publish({audio_target: summarize_application(app_state)}, {}, None)

            wait_until(lambda: win.hardware.deck is original and len(first.key_frames) == 32)
            assert win.editor_layout == studio_layout and win.layout == studio_layout
            assert win.plugins.device_type(win.layout) == 10
            with Image.open(io.BytesIO(first.key_frames[31])) as frame:
                assert frame.size == (80, 120)
            assert win.audio_monitor.targets == {audio_target}
            publish(40)
            wait_until(lambda: first.segments(0) == 8 and first.knob(0) == bytes((58, 115, 94)))
            assert first.segments(1) == 0 and first.knob(1) == bytes(3)
            writes = first.light_writes
            win.sync_deck()
            assert first.light_writes == writes

            first.dial(press=True, left=1)
            wait_until(lambda: first.brightness == 60 and first.knob(0) == bytes((50, 98, 81)))
            first.dial(right=-2)
            wait_until(lambda: first.brightness == 50 and first.knob(0) == bytes((42, 82, 68)))
            publish(70, muted=True)
            wait_until(lambda: first.segments(0) == 15 and first.knob(0) == bytes((128, 83, 34)))
            first.key(31)
            wait_until(lambda: win.panel_visible and len(win.panel.buttons) >= 32)
            assert win.panel.buttons["keys", 31].get_tooltip_text() == "Key 32 · Last key"

            first.dial(press=True, right=1)
            wait_until(lambda: win.deck_page.id == second.id and first.knob(0) == bytes(3))
            publish(80)
            win.sync_deck()
            assert first.knob(0) == bytes(3) and first.segments(0) == 0
            first.dial(press=True, right=1)
            wait_until(lambda: win.deck_page.id == home.id)
            publish(70, muted=True)
            wait_until(lambda: first.segments(0) == 15)
            win.set_deck_sleep(True)
            wait_until(lambda: first.brightness == 0 and first.knob(0) == bytes(3) and first.segments(0) == 0)
            first.dial(right=1)
            wait_until(lambda: first.brightness == 50)
            publish(70, muted=True)
            wait_until(lambda: first.segments(0) == 15)

            inventory.clear()
            win.scan(now=True)
            wait_until(lambda: win.hardware.deck is None)
            inventory.append(reconnected)
            win.scan(now=True)
            wait_until(lambda: win.hardware.deck is reconnected and moved.brightness == 50)
            publish(90)
            wait_until(lambda: moved.segments(0) == 19 and moved.knob(0) == bytes((42, 82, 68)))
            assert win.deck_page.id == home.id and len(moved.key_frames) == 32
            print(f"{desktop}: Studio imported and shared full geometry, routed keys and dials, restored volume LEDs")
        finally:
            app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), default="x11")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.payload.resolve()), str(Path(__file__).parent)]
    with tempfile.TemporaryDirectory(prefix="streamlux-studio-") as temp:
        exercise(Path(temp) / "workspace.json", args.desktop, args.compact)


if __name__ == "__main__":
    main()
