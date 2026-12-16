"""Verify native profile switches through the GTK editor and simulated USB."""

import argparse
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4


def exercise(folder, desktop, compact):
    from test_hardware import Deck

    from streamlux.backup import export_backup, read_backup
    from streamlux.foreground import Identity
    from streamlux.hardware import Hardware
    from streamlux.action_picker import ActionPicker
    from streamlux.model import Binding, Layout, Page, Profile, Store, Workspace
    from streamlux.profile_switch_editor import ProfileSwitchField
    from streamlux.sequence_editor import SequenceEditor
    from streamlux.ui import Application, GLib, Gtk

    left = Deck("usb-1", "fixture-profile-left")
    right = Deck("usb-3", "fixture-profile-right")
    moved = Deck("usb-2", "fixture-profile-right")
    left_id, right_id = left.identity.sdk_id, right.identity.sdk_id
    inventory = [left, right]

    def hardware(dispatch, on_event):
        manager = Hardware(dispatch, on_event, identity=lambda deck: deck.identity)
        manager.manager = SimpleNamespace(enumerate=lambda: inventory)
        return manager

    control, office = Page("Switchboard"), Page("Office")
    home, mix, detail = Page("Overview"), Page("Mixer"), Page("Meters")
    detail.parent = home.id
    studio = Profile("Studio", pages=[home, mix, detail], source_uuid=str(uuid4()))
    source, other = Profile("Control deck", pages=[control]), Profile("Office deck", pages=[office])
    mix.keys["0,0"] = Binding("set_brightness", "Mixer marker", "67")
    detail.keys["0,0"] = Binding("set_brightness", "Meter marker", "77")
    control.keys["1,0"] = Binding("sequence", "Show meters", steps=[
        Binding("switch_profile", value=studio.id),
        Binding("set_brightness", value="73"),
    ])
    control.keys["2,0"] = Binding("switch_profile", settings={
        "DeviceUUID": str(uuid4()), "ProfileUUID": studio.source_uuid, "PageIndex": 2,
    })
    workspace = Workspace(profiles=[source, other, studio], multi_deck=True)
    layout = Layout("Stream Deck +", 2, 4, 4)
    for identity, profile, brightness in ((right_id, other, 61), (left_id, source, 35)):
        workspace.preferred_deck, workspace.profile_id, workspace.brightness = identity, profile.id, brightness
        workspace.remember_deck(layout)
    store = Store(folder / "workspace.json")
    store.save(workspace)
    app = Application(SimpleNamespace(config=store.path, preview=False, background=False))
    with patch("streamlux.ui.Hardware", side_effect=hardware):
        app.register(None)
        app.activate()
    win = app.window
    if compact:
        win.set_default_size(960, 660)
    context = GLib.MainContext.default()
    assert desktop in type(win.get_display()).__name__.casefold()
    GLib.source_remove(win.tick_source)
    win.tick_source = None

    def descendants(widget, kind):
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, kind):
                yield child
            yield from descendants(child, kind)
            child = child.get_next_sibling()

    def select_item(widget, label):
        model = widget.get_model()
        widget.set_selected(next(i for i in range(model.get_n_items()) if model.get_string(i) == label))

    def button(root, text):
        return next(item for item in descendants(root, Gtk.Button) if item.get_label() == text)

    def wait_until(predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.005)
        raise AssertionError(f"Switch profile fixture timed out. {win.activity[-12:]}")

    def key(deck, index):
        deck.key_callback(deck, index, True)
        deck.key_callback(deck, index, False)

    def position(identity):
        profile, page = win.deck_position(win.usb_views[identity])
        return profile.id, page.id

    try:
        wait_until(lambda: ("brightness", 35) in left.writes and ("brightness", 61) in right.writes)
        assert position(left_id) == (source.id, control.id) and position(right_id) == (other.id, office.id)
        assert win.hardware.deck is left
        original_image = right.key_images[0]

        # A foreign device must be reassigned before this switch can dispatch.
        key(left, 2)
        wait_until(lambda: ("Choose a local destination deck for the profile switch", True) in win.activity)
        assert position(right_id) == (other.id, office.id)
        win.pick("keys", "2,0")
        field = next(descendants(win.editor, ProfileSwitchField))
        assert field.device.get_selected() == 0
        assert field.chosen_profile().id == studio.id and field.page_ids[field.page.get_selected()] == mix.id
        field.device.set_selected(field.device_ids.index(right_id))
        button(win.editor, "Save binding").emit("clicked")
        key(left, 2)
        wait_until(lambda: position(right_id) == (studio.id, mix.id) and right.key_images[0] != original_image)
        assert position(left_id) == (source.id, control.id) and win.profile.id == source.id
        saved = store.load()
        assert saved.deck_assignments[right_id].page_id == mix.id
        assert saved.profile.page.keys["2,0"].settings["target_deck"] == right_id

        # Author a second, purely local binding through the direct action picker.
        win.pick("keys", "0,0")
        picker = next(descendants(win.editor, ActionPicker))
        picker.set_selected([choice.name for choice in picker.choices].index("Switch profile"))
        field = next(descendants(win.editor, ProfileSwitchField))
        field.device.set_selected(field.device_ids.index(right_id))
        select_item(field.profile, "Studio")
        select_item(field.page, "Overview")
        button(win.editor, "Save binding").emit("clicked")
        key(left, 0)
        wait_until(lambda: position(right_id) == (studio.id, home.id))

        # The sequence continues on the source deck after it switches its own profile.
        win.pick("keys", "1,0")
        button(win.editor, "Edit 2 steps").emit("clicked")
        dialog = next(item for item in Gtk.Window.list_toplevels() if isinstance(item, SequenceEditor))
        field = next(descendants(dialog, ProfileSwitchField))
        select_item(field.page, "Meters")
        dialog.response(Gtk.ResponseType.OK)
        button(win.editor, "Save binding").emit("clicked")
        key(left, 1)
        wait_until(lambda: ("brightness", 73) in left.writes and not win.sequences.active)
        assert position(left_id) == (studio.id, detail.id)
        assert position(right_id) == (studio.id, home.id) and ("brightness", 73) not in right.writes

        # An absent physical target never falls back to the source device.
        win.choose_profile(win.profile_by_id(source.id))
        inventory[:] = [left]
        win.scan(now=True)
        before = store.load().deck_assignments
        key(left, 2)
        wait_until(lambda: ("The destination deck is offline or inactive", True) in win.activity)
        assert store.load().deck_assignments == before
        assert position(left_id) == (source.id, control.id)
        inventory.append(moved)
        win.scan(now=True)
        wait_until(lambda: moved.opened)
        key(left, 2)
        wait_until(lambda: position(right_id) == (studio.id, mix.id))
        key(moved, 0)
        wait_until(lambda: ("brightness", 67) in moved.writes)
        assert ("brightness", 67) not in left.writes

        linked = win.profile_by_id(other.id)
        linked.application_id = "fixture-linked.desktop"
        linked.page.keys["2,0"] = win.profile.page.keys["2,0"]
        win.workspace.follow_applications = True
        focus = Identity("fixture-linked", "")
        with patch.object(win, "update_focus_watch"):
            win.focus_changed(focus, "")
            assert position(left_id) == (other.id, office.id) and position(right_id) == (other.id, office.id)
            key(left, 2)
            wait_until(lambda: position(right_id) == (studio.id, mix.id))
            assert position(left_id) == (other.id, office.id)
            win.focus_changed(None, "")
            win.focus_changed(focus, "")
            assert position(right_id) == (other.id, office.id)
            win.workspace.follow_applications = False
            win.focus_changed(None, "")

        backup = folder / "switch.streamlux"
        export_backup(backup, win.workspace, store.images)
        restored, _ = read_backup(backup)
        assert restored.deck_assignments[right_id].page_id == mix.id
        assert restored.profile.page.keys["2,0"].value == studio.id
        print(f"{desktop}: switched native profiles across USB decks, continued a sequence, and restored the destination")
    finally:
        app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["x11", "wayland"], default="x11")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.payload.resolve()), str(Path(__file__).parent)]
    with tempfile.TemporaryDirectory(prefix="streamlux-profile-switch-") as directory:
        exercise(Path(directory), args.desktop, args.compact)


if __name__ == "__main__":
    main()
