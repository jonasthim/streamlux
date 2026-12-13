"""Exercise the packaged Pedal driver alongside a visual Stream Deck."""

import argparse
import json
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


def exercise(path, desktop, compact):
    from multideck_acceptance import ACTION, PLUGIN, plugin_fixture
    from StreamDeck.Devices.StreamDeckPedal import StreamDeckPedal
    from test_hardware import Deck
    from usb_fixture import ReportTransport

    from streamlux.elgato_export import prepare_elgato_profile
    from streamlux.hardware import DeviceIdentity, Hardware
    from streamlux.importer import read_profiles
    from streamlux.layouts import PREVIEW_MODELS, profile_preview
    from streamlux.model import PEDAL_MODEL, Binding, Page, Profile, Store, Workspace
    from streamlux.plugins import install
    from streamlux.sleep_target import ALL_DECKS, SLEEP_TARGET
    from streamlux.ui import Application, GLib

    def pedal(port):
        device = StreamDeckPedal(ReportTransport(port))
        device.identity = DeviceIdentity(port, 0x0FD9, 0x0086, "fixture-pedal")
        device.key_image_format = Mock(wraps=device.key_image_format)
        device.set_key_image = Mock(wraps=device.set_key_image)
        device.set_brightness = Mock(wraps=device.set_brightness)
        return device

    first, moved = pedal("pedal-1"), pedal("pedal-2")
    plus = Deck("plus-1", "fixture-plus")
    pedal_id, plus_id = first.identity.sdk_id, plus.identity.sdk_id
    inventory = [first, plus]

    def hardware(dispatch, on_event):
        manager = Hardware(dispatch, on_event, identity=lambda deck: deck.identity)
        manager.manager = SimpleNamespace(enumerate=lambda: inventory)
        return manager

    def tap(deck, index):
        deck.device.reports.put(bytes(4) + bytes(int(key == index) for key in range(3)))
        deck.device.reports.put(bytes(7))

    pedal_layout, plus_layout = PREVIEW_MODELS[PEDAL_MODEL], PREVIEW_MODELS["Stream Deck +"]
    store = Store(path)
    home, next_page = Page("Hands free"), Page("Editing")
    home.keys = {"0,0": Binding("page", "Editing", next_page.id),
                 "1,0": Binding("plugin", value=ACTION, settings={"title": "Center"},
                                plugin_source={"UUID": PLUGIN, "Version": "1.0.1"}),
                 "2,0": Binding("toggle_panel", "On-screen controls")}
    next_page.keys["0,0"] = Binding("page", "Hands free", home.id)
    pedal_profile = Profile("Pedal Controls", pages=[home, next_page])
    archive_path = path.with_suffix(".streamDeckProfile")
    plan = prepare_elgato_profile(store, pedal_profile, PEDAL_MODEL)
    assert not plan.omissions, plan.omissions
    plan.save(archive_path)
    with zipfile.ZipFile(archive_path) as archive:
        assert json.loads(archive.read("package.json"))["DeviceModel"] == "20GBF9901"
    pedal_profile, = read_profiles(archive_path)
    home, next_page = pedal_profile.pages
    assert pedal_profile.source_model == "20GBF9901"
    assert profile_preview(pedal_profile, plus_layout) == pedal_layout
    assert set(home.keys) == {"0,0", "1,0", "2,0"}

    plus_profile = Profile("Plus Controls")
    plus_profile.page.keys["0,0"] = Binding("plugin", value=ACTION, settings={"title": "Plus"})
    state = Workspace(profiles=[plus_profile, pedal_profile], multi_deck=True, deck_idle_minutes=1)
    for identity, profile, layout in ((plus_id, plus_profile, plus_layout), (pedal_id, pedal_profile, pedal_layout)):
        state.preferred_deck, state.profile_id = identity, profile.id
        state.remember_deck(layout)
    store.save(state)
    install(plugin_fixture(store, plus_id, "1.0.1"), store.plugins)

    app = Application(SimpleNamespace(config=store.path, preview=False, background=False))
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
        raise AssertionError(f"Pedal fixture timed out. {win.activity[-10:]}")

    def history():
        return win.workspace.plugin_settings.get(PLUGIN, {}).get("history", [])

    def inputs(device):
        return [packet for packet in history() if packet.get("device") == device
                and packet["event"] in {"keyDown", "keyUp"}]

    try:
        wait_until(lambda: win.hardware.deck is first and plus.strip is not None
                   and win.plugins.actions[ACTION].connected)
        assert win.layout == pedal_layout and win.device_status().startswith(f"{PEDAL_MODEL} connected")
        assert not win.brightness.get_visible() and not win.saver_test.get_sensitive()
        assert win.deck_view.deck_idle_source is None
        assert pedal_id in win.deck_target_choices() and pedal_id not in win.deck_target_choices(displays_only=True)
        tap(first, 0)
        wait_until(lambda: win.deck_page.id == next_page.id)
        tap(first, 0)
        wait_until(lambda: win.deck_page.id == home.id)
        tap(first, 2)
        wait_until(lambda: win.panel_visible and len(win.panel.buttons) == 3)
        tooltips = [win.panel.buttons["keys", index].get_tooltip_text() for index in range(3)]
        assert [tip.split(" · ")[0] for tip in tooltips] == ["Left pedal", "Center pedal", "Right pedal"]

        plus_view = win.usb_views[plus_id]
        plus_session = plus_view.hardware.session
        win.sleep_decks(Binding("sleep_deck", settings={SLEEP_TARGET: ALL_DECKS}), win.deck_view)
        wait_until(lambda: plus_view.hardware.sleeping and plus_view.hardware.last_brightness == 0)
        assert not win.hardware.sleeping
        tap(first, 1)
        wait_until(lambda: len(inputs(pedal_id)) == 2)
        assert [packet["event"] for packet in inputs(pedal_id)] == ["keyDown", "keyUp"]
        assert all(packet["payload"]["coordinates"] == {"column": 1, "row": 0} for packet in inputs(pedal_id))

        win.session_lock_changed(True)
        first.device.reports.put(bytes((0, 0, 0, 0, 0, 1, 0)))
        wait_until(lambda: ("keys", 1) in win.deck_view.locked_presses)
        win.session_lock_changed(False)
        first.device.reports.put(bytes(7))
        wait_until(lambda: not win.deck_view.locked_presses)
        assert len(inputs(pedal_id)) == 2
        win.set_deck_sleep(False, device=plus_view)
        wait_until(lambda: plus_view.hardware.last_brightness == 70)

        inventory[:] = [plus]
        win.scan(now=True)
        wait_until(lambda: not first.device.opened and pedal_id not in win.plugins.devices)
        inventory.append(moved)
        win.scan(now=True)
        wait_until(lambda: win.hardware.deck is moved and pedal_id in win.plugins.devices)
        wait_until(lambda: any(packet["event"] == "deviceDidConnect" and packet.get("device") == pedal_id
                               for packet in history()))
        connected = next(packet for packet in history()
                         if packet["event"] == "deviceDidConnect" and packet.get("device") == pedal_id)
        assert connected["deviceInfo"] == {
            "id": pedal_id, "name": PEDAL_MODEL, "type": 5, "size": {"columns": 3, "rows": 1},
        }
        assert win.deck_page.id == home.id and plus_view.hardware.session is plus_session
        tap(moved, 1)
        plus.key_callback(plus, 0, True)
        plus.key_callback(plus, 0, False)
        wait_until(lambda: len(inputs(pedal_id)) == 4 and len(inputs(plus_id)) == 2)
        for deck in (first, moved):
            deck.key_image_format.assert_not_called()
            deck.set_key_image.assert_not_called()
            deck.set_brightness.assert_not_called()
        assert store.load().deck_assignments[pedal_id].layout == pedal_layout
        print(f"{desktop}: routed three pedals with SDK input, display-only Sleep, profile export and independent reconnect")
    finally:
        app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), default="x11")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.payload.resolve()), str(Path(__file__).parent)]
    with tempfile.TemporaryDirectory(prefix="streamlux-pedal-") as temp:
        exercise(Path(temp) / "workspace.json", args.desktop, args.compact)


if __name__ == "__main__":
    main()
