"""Exercise GTK input and recovery with a disconnectable Stream Deck transport."""

import argparse
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["x11", "wayland"], default="x11")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.payload.resolve()), str(Path(__file__).parent)]
    with tempfile.TemporaryDirectory(prefix="streamlux-device-") as directory:
        exercise(Path(directory), args.desktop, args.compact)


def exercise(directory, desktop, compact):
    from StreamDeck.Transport.Transport import TransportError
    from test_hardware import Deck

    from streamlux.hardware import IDLE, Hardware
    from streamlux.model import Binding, Page
    from streamlux.ui import Application, GLib, Gtk

    original = Deck("usb-1", "fixture-A")
    moved = Deck("usb-3", "fixture-A")
    other = Deck("usb-1", "fixture-B")
    inventory = [original]

    def hardware(dispatch, on_event):
        manager = Hardware(dispatch, on_event, identity=lambda deck: deck.identity)
        manager.manager = SimpleNamespace(enumerate=lambda: inventory)
        return manager

    app = Application(SimpleNamespace(config=directory / "workspace.json", preview=False, background=False))
    with patch("streamlux.ui.Hardware", side_effect=hardware):
        app.register(None)
        app.activate()
    win = app.window
    if compact:
        win.set_default_size(960, 660)
    context = GLib.MainContext.default()

    def wait_until(predicate):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.005)
        raise AssertionError(f"Device fixture timed out: {win.activity[-8:]}")

    def sequence(name, amount, delay="450"):
        return Binding("sequence", name, steps=[Binding("delay", value=delay), Binding("brightness", value=amount)])

    wait_until(lambda: win.get_mapped() and win.hardware.deck is original)
    assert desktop in type(win.get_display()).__name__.casefold()
    GLib.source_remove(win.tick_source)
    win.tick_source = None
    win.deck_page.keys.update({
        "0,0": Binding("key_gestures", steps=[Binding(), Binding(), Binding("brightness", value="10")]),
        "1,0": sequence("Unplug sequence", "20"),
        "2,0": sequence("Switch sequence", "20", "1100"),
    })
    original.key_callback(original, 0, True)
    original.key_callback(original, 1, True)
    win.trigger(sequence("Editor sequence", "-5", "750"), 1, ("keys", "3,0"))
    wait_until(lambda: bool(win.key_gestures.pending) and len(win.sequences.active) == 2)

    # The reader closed the handle first. The periodic USB inventory has yet to refresh.
    original.close()
    wait_until(lambda: not win.key_gestures.pending and not win.sequences.active)
    assert win.workspace.brightness == 65, (win.workspace.brightness, win.activity[-8:])
    assert ("Editor sequence completed", False) in win.activity

    inventory[:] = [other]
    win.scan(now=True)
    assert win.device == IDLE and win.hardware.deck is None
    win.scan(now=True)
    assert win.hardware.deck is None
    inventory.append(moved)
    win.scan(now=True)
    wait_until(lambda: win.hardware.deck is moved and ("strip", 800, 100) in moved.writes)
    assert ("brightness", 65) in moved.writes

    moved.key_callback(moved, 2, True)
    win.trigger(sequence("Editor during switch", "-5", "650"), 1, ("keys", "3,0"))
    wait_until(lambda: len(win.sequences.active) == 2)
    win.device_picker.set_selected(win.picker_ids.index(other.id()))
    wait_until(lambda: win.hardware.deck is other)
    assert all(not run.deck for run in win.sequences.active.values()), win.activity[-8:]
    wait_until(lambda: not win.sequences.active)
    assert win.workspace.brightness == 60

    win.deck_page.dials["3:press"] = Binding("brightness", value="3")
    moved.touch_callback(moved, SimpleNamespace(name="SHORT"), {"x": 799, "y": 45})
    other.touch_callback(other, SimpleNamespace(name="SHORT"), {"x": 799, "y": 45})
    wait_until(lambda: win.workspace.brightness == 63)

    next_page = Page("Touch swipe destination")
    win.profile.pages.append(next_page)
    other.touch_callback(other, SimpleNamespace(name="DRAG"), {"x": 680, "y": 55, "x_out": 80, "y_out": 55})
    wait_until(lambda: win.deck_page is next_page)
    with patch.object(other, "set_brightness", side_effect=TransportError("fixture disconnected during a write")):
        win.brightness.set_value(56)
        wait_until(lambda: win.hardware.deck is None)
    assert any("Deck disconnected during an update" in message for message, _ in win.activity)
    other.writes.clear()
    win.scan(now=True)
    wait_until(lambda: ("strip", 800, 100) in other.writes)
    assert win.hardware.deck is other and ("brightness", 56) in other.writes

    win.device_picker.set_selected(win.picker_ids.index(IDLE))
    wait_until(lambda: win.hardware.deck is None and not win.auto_connect)
    win.choose_dial(0)
    picker = win.editor.get_first_child()
    while not isinstance(picker, Gtk.DropDown):
        picker = picker.get_next_sibling()
    picker.set_selected(2)
    wait_until(lambda: win.selection == ("dials", "0:ccw"))
    print(f"{desktop}: canceled disconnected deck actions, kept editor runs, switched devices and recovered touch and display")
    app.close_application()


if __name__ == "__main__":
    main()
