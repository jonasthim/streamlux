"""Exercise routed Galleon profiles and dial gestures on an isolated desktop."""

import argparse
import json
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def exercise(path, desktop, compact):
    from test_hardware import Deck

    from streamlux.actions import ELGATO_BRIGHTNESS
    from streamlux.elgato_export import prepare_elgato_profile
    from streamlux.hardware import DeviceIdentity, Hardware
    from streamlux.importer import read_profiles
    from streamlux.layouts import (
        GALLEON_100_MODEL,
        GALLEON_100_NAME,
        PREVIEW_MODELS,
        PREVIEWS,
        profile_preview,
    )
    from streamlux.model import Page, Store, Workspace
    from streamlux.profile_sharing import (
        prepare_profile_export,
        prepare_profile_import,
        save_profile_bundle,
    )
    from streamlux.ui import Application, GLib

    class GalleonDeck(Deck):
        def __init__(self):
            super().__init__("galleon-fixture", "fixture")
            self.identity = DeviceIdentity(self.id(), 0x1B1C, 0x2B18, "fixture")

        def deck_type(self):
            return GALLEON_100_NAME

        def key_layout(self):
            return 4, 3

        def key_count(self):
            return 12

        def dial_count(self):
            return 2

        def is_touch(self):
            return False

    def light(operation, title):
        return {"UUID": ELGATO_BRIGHTNESS, "Settings": {"actionIdx": operation}, "States": [{"Title": title}]}

    deck = GalleonDeck()

    def hardware(dispatch, on_event):
        manager = Hardware(dispatch, on_event, identity=lambda fixture: fixture.identity)
        manager.manager = SimpleNamespace(enumerate=lambda: (deck,))
        return manager

    source = path.with_suffix(".streamDeckProfile")
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("galleon.sdProfile/manifest.json", json.dumps({
            "Name": "Galleon fixture", "Device": {"Model": GALLEON_100_MODEL}, "Controllers": [
                {"Type": "Encoder", "Routers": {"1,0": "1,1"}, "Actions": {
                    "1,0": light(5, "Dim"), "1,1": light(3, "Bright"),
                }},
            ],
        }))
    profile, = read_profiles(source)
    layout = PREVIEW_MODELS[GALLEON_100_NAME]
    assert profile_preview(profile, PREVIEWS[0]) == layout and (layout.rows, layout.columns, layout.dials) == (4, 3, 2)
    home, other = profile.page, Page("Alternate")
    profile.pages.append(other)
    stack = home.dial_stacks["1"]
    assert stack.routed and stack.selected == 1 and [layer["press"].title for layer in stack.layers] == ["Dim", "Bright"]

    state, store = Workspace(profiles=[profile]), Store(path)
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
        assert encoder["Routers"] == {"1,0": "1,1"}
        assert set(encoder["Actions"]) == {"1,0", "1,1"}
    imported, = read_profiles(export)
    assert imported.page.dial_stacks["1"].routed and imported.page.dial_stacks["1"].selected == 1
    generic = prepare_elgato_profile(store, profile, "Stream Deck +")
    assert not generic.omissions and any("regular dial stack" in note for note in generic.adjustments)

    app = Application(SimpleNamespace(config=path, preview=False, background=False))
    with patch("streamlux.ui.Hardware", side_effect=hardware):
        app.register(None)
        app.activate()
    win = app.window
    if compact:
        win.set_default_size(960, 660)
    assert desktop in type(win.get_display()).__name__.casefold()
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

    def press(down):
        deck.dial_callback(deck, 1, SimpleNamespace(name="PUSH"), down)
        wait_until(lambda: (("dials", 1) in win.hardware.held_buttons) == down)

    try:
        wait_until(lambda: win.hardware.deck is deck and win.panel.dial_routes.get(1))
        current = win.page.dial_stacks["1"]
        route = win.panel.dial_routes[1]
        wait_until(lambda: route.get_label() == "Layer 2/2 · Switch")
        press(True)
        now[0] += .2
        press(False)
        assert current.selected == 1 and win.brightness.get_value() == 75

        press(True)
        now[0] += 3
        press(False)
        wait_until(lambda: route.get_label() == "Layer 1/2 · Switch")
        assert current.selected == 0 and win.brightness.get_value() == 75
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
        print(f"{desktop}: Galleon restored both dial slots and their route, recognized tap and hold, and exported the selection")
    finally:
        app.close_application()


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
