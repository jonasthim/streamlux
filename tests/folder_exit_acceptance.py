"""Verify folder exits in the editor and across two simulated USB decks."""

import argparse
import json
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PLUGIN = "fixture.folder"
ACTION = PLUGIN + ".key"


def install_fixture(store):
    from streamlux.plugins import install

    package = store.path.parent / "folder.streamDeckPlugin"
    with zipfile.ZipFile(package, "w") as archive:
        root = PLUGIN + ".sdPlugin/"
        archive.writestr(root + "manifest.json", json.dumps({
            "Name": "Folder fixture", "UUID": PLUGIN, "CodePath": "plugin.mjs",
            "Actions": [{"Name": "Folder press", "UUID": ACTION}],
        }))
        archive.writestr(root + "plugin.mjs", """
            const args = process.argv.slice(2);
            const options = Object.fromEntries(args.filter((_, n) => n % 2 === 0)
                .map((key, n) => [key, args[n * 2 + 1]]));
            const socket = new WebSocket('ws://127.0.0.1:' + options['-port']);
            const send = body => socket.send(JSON.stringify(body));
            const history = [];
            socket.onopen = () => send({event: options['-registerEvent'], uuid: options['-pluginUUID']});
            socket.onmessage = ({ data }) => {
                const { event, context } = JSON.parse(data);
                if (['keyDown', 'keyUp', 'willAppear', 'willDisappear'].includes(event)) {
                    history.push([event, context]);
                    send({event: 'setGlobalSettings', payload: {history}});
                }
            };
        """)
    install(package, store.plugins)


def exercise(folder, desktop, compact):
    from test_hardware import Deck

    from streamlux.backup import export_backup, read_backup
    from streamlux.folder_exit_editor import FolderExitField
    from streamlux.hardware import Hardware
    from streamlux.model import (
        PINNED_PARENT,
        Binding,
        Layout,
        Page,
        Profile,
        Store,
        Workspace,
    )
    from streamlux.ui import Application, GLib, Gtk

    left = Deck("usb-1", "fixture-folder-left")
    right = Deck("usb-2", "fixture-folder-right")
    left_id, right_id = left.identity.sdk_id, right.identity.sdk_id
    inventory = [left, right]

    def hardware(dispatch, on_event):
        manager = Hardware(dispatch, on_event, identity=lambda deck: deck.identity)
        manager.manager = SimpleNamespace(enumerate=lambda: inventory)
        return manager

    home = Page("Home")
    stage = Page("Stage", keys={"3,0": Binding("set_brightness", "Stage lights", "61")})
    stage.dials["1:press"] = Binding("set_brightness", "Stage dial", "62")
    tools = Page("Tools", parent=home.id)
    nested = Page("Nested", parent=tools.id, folder_exit_ms=0)
    home.keys["0,0"] = Binding("page", value=tools.id)
    tools.keys = {
        "0,0": Binding("back"),
        "1,0": Binding("set_brightness", "Delayed return", "65"),
        "2,0": Binding("set_brightness", "Stay in Tools", "42"),
        "3,0": Binding("plugin", value=ACTION, folder_exit_ms=0),
        "0,1": Binding("sequence", "Sequence then return", steps=[
            Binding("delay", value="500"), Binding("set_brightness", value="53"),
        ], folder_exit_ms=0),
        "1,1": Binding("page", value=nested.id),
        "2,1": Binding("app", value="fixture-missing.desktop", folder_exit_ms=0),
        "3,1": Binding("set_brightness", "Return now", "67", folder_exit_ms=0),
    }
    nested.keys["1,0"] = Binding("set_brightness", "Return to Tools", "59")
    profile = Profile("Folder test", pages=[home, stage, tools, nested])
    state = Workspace(profiles=[profile], multi_deck=True)
    layout = Layout("Stream Deck +", 2, 4, 4)
    for identity, brightness in ((right_id, 70), (left_id, 35)):
        state.preferred_deck, state.brightness = identity, brightness
        state.remember_deck(layout)
    store = Store(folder / "workspace.json")
    store.save(state)
    install_fixture(store)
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

    def wait_until(predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.005)
        raise AssertionError(f"Folder exit fixture timed out. {win.activity[-12:]}")

    def key(deck, index):
        deck.key_callback(deck, index, True)
        deck.key_callback(deck, index, False)

    def active(identity):
        return win.deck_position(win.usb_views[identity])[1].id

    def timer(identity):
        return win.usb_views[identity].folder_return.source

    def editor_widgets(widget, kind):
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, kind):
                yield child
            child = child.get_next_sibling()

    def click(label):
        next(item for item in editor_widgets(win.editor, Gtk.Button) if item.get_label() == label).emit("clicked")

    try:
        wait_until(lambda: left.opened and right.opened and active(left_id) == home.id)
        assert not win.folder_settings_button.get_visible()
        key(left, 0)
        wait_until(lambda: active(left_id) == tools.id)
        assert win.folder_settings_button.get_visible()
        win.folder_settings_button.emit("clicked")
        dialog = next(item for item in Gtk.Window.list_toplevels() if item.get_title() == "Folder settings")
        field = next(editor_widgets(dialog.get_content_area(), FolderExitField))
        field.mode.set_selected(field.return_index)
        field.delay.set_value(4)
        dialog.response(Gtk.ResponseType.OK)
        assert store.load().profile.page.folder_exit_ms == 4000

        win.pick("keys", "2,0")
        field = next(editor_widgets(win.editor, FolderExitField))
        field.mode.set_selected(field.return_index - 1)
        save = next(item for item in editor_widgets(win.editor, Gtk.Button) if item.get_label() == "Save binding")
        save.emit("clicked")
        assert store.load().profile.page.keys["2,0"].folder_exit_ms == -1

        win.test_action("keys", "1,0", win.page.keys["1,0"])
        assert win.workspace.brightness == 65 and timer(left_id) is None
        key(left, 1)
        key(right, 0)
        wait_until(lambda: timer(left_id) and active(right_id) == tools.id)
        assert 0 < context.find_source_by_id(timer(left_id)).get_ready_time() - GLib.get_monotonic_time() <= 4_000_000
        key(right, 1)
        wait_until(lambda: timer(right_id) and ("brightness", 65) in right.writes)
        right_timer = timer(right_id)

        key(left, 2)
        wait_until(lambda: win.workspace.brightness == 42)
        assert timer(left_id) is None and active(left_id) == tools.id and timer(right_id) == right_timer
        key(left, 1)
        wait_until(lambda: timer(left_id))
        stale = timer(left_id)
        key(left, 5)
        wait_until(lambda: active(left_id) == nested.id and timer(left_id) is None)
        assert context.find_source_by_id(stale) is None
        key(left, 1)
        wait_until(lambda: active(left_id) == tools.id and ("brightness", 59) in left.writes)
        context.find_source_by_id(right_timer).set_ready_time(0)
        wait_until(lambda: active(right_id) == home.id)
        assert active(left_id) == tools.id and timer(left_id) is None

        key(left, 4)
        wait_until(lambda: any(run.position == 1 for run in win.sequences.active.values()))
        assert active(left_id) == tools.id and win.workspace.brightness == 59
        win.sequences.stop()
        assert timer(left_id) is None and active(left_id) == tools.id
        key(left, 4)
        wait_until(lambda: active(left_id) == home.id and win.workspace.brightness == 53)
        assert not win.sequences.active

        key(left, 0)
        wait_until(lambda: active(left_id) == tools.id)
        key(left, 6)
        wait_until(lambda: any("fixture-missing.desktop is unavailable" in message and error
                               for message, error in win.activity))
        assert active(left_id) == tools.id and timer(left_id) is None
        slot = win.plugins.slots["keys", "3,0"]
        wait_until(lambda: slot.plugin.socket is not None)
        left.key_callback(left, 3, True)

        def received(event):
            return [event, slot.context] in win.workspace.plugin_settings.get(PLUGIN, {}).get("history", [])

        wait_until(lambda: received("keyDown"))
        assert active(left_id) == tools.id and timer(left_id) is None
        left.key_callback(left, 3, False)
        wait_until(lambda: received("keyUp") and received("willDisappear") and active(left_id) == home.id)

        key(left, 0)
        wait_until(lambda: active(left_id) == tools.id)
        win.open_control_panel()
        panel = win.panel
        wait_until(lambda: panel.get_mapped() and panel.context == win.panel_context)
        panel.tap("keys", 7)
        wait_until(lambda: active(left_id) == home.id and win.workspace.brightness == 67)
        panel.close()

        key(left, 0)
        wait_until(lambda: active(left_id) == tools.id)
        win.open_control_panel()
        panel = win.panel
        wait_until(lambda: panel.get_mapped() and panel.context == win.panel_context)
        panel.hide_after_action.set_active(True)
        slot = win.plugins.slots["keys", "3,0"]
        win.on_panel_input(panel, "keys", 3, "press", True)
        wait_until(lambda: received("keyDown"))
        assert panel.get_visible() and active(left_id) == tools.id
        win.on_panel_input(panel, "keys", 3, "press", False)
        wait_until(lambda: received("keyUp") and not panel.get_visible() and active(left_id) == home.id)
        assert panel.automatically_hidden
        panel.hide_after_action.set_active(False)
        panel.close()

        win.pick("keys", "0,0")
        click("Pin to profile")
        assert store.load().profile.pinned_keys["0,0"].value == tools.id
        assert active(right_id) == home.id
        win.navigate("page", stage.id, deck=True, device=win.usb_views[right_id])
        wait_until(lambda: active(right_id) == stage.id)
        key(left, 0)
        key(right, 0)
        wait_until(lambda: active(left_id) == active(right_id) == tools.id)
        key(right, 7)
        key(left, 0)
        wait_until(lambda: active(left_id) == home.id and active(right_id) == stage.id)

        win.page.dials["1:cw"] = Binding("set_brightness", "Shared dial", "64")
        win.pick("dials", "1:cw")
        click("Pin dial to profile")
        left.dial_callback(left, 1, SimpleNamespace(name="TURN"), 1)
        wait_until(lambda: ("brightness", 64) in left.writes)
        assert not win.profile.visible_page(win.profile.pages[1]).dial_binding(1, "cw")
        win.choose_page(next(page for page in win.profile.pages if page.id == stage.id))
        click("Restore pinned dial")
        right.writes.clear()
        right.dial_callback(right, 1, SimpleNamespace(name="TURN"), 1)
        wait_until(lambda: ("brightness", 64) in right.writes)

        win.choose_page(next(page for page in win.profile.pages if page.id == home.id))
        win.page.keys["3,0"] = Binding("plugin", "Shared SDK key", ACTION)
        win.pick("keys", "3,0")
        click("Pin to profile")
        assert win.plugins._slot("keys", "3,0", left_id) is not None
        assert win.plugins._slot("keys", "3,0", right_id) is None
        key(right, 3)
        wait_until(lambda: ("brightness", 61) in right.writes)
        win.choose_page(next(page for page in win.profile.pages if page.id == stage.id))
        click("Restore pinned binding")
        key(right, 3)
        slot = win.plugins._slot("keys", "3,0", right_id)
        wait_until(lambda: received("keyUp"))
        win.open_control_panel()
        panel = win.panel
        wait_until(lambda: panel.get_mapped() and panel.context == win.panel_context)
        assert panel.buttons[("keys", 3)].get_sensitive()
        win.pick("keys", "3,0")
        click("Customize on this page")
        assert "3,0" in win.page.keys and win.page.keys["3,0"] is not win.profile.pinned_keys["3,0"]
        click("Restore pinned binding")
        click("Unpin and keep on this page")
        assert "3,0" in win.page.keys and "3,0" not in win.profile.pinned_keys
        panel.close()

        key(right, 0)
        wait_until(lambda: active(right_id) == tools.id)
        key(right, 1)
        wait_until(lambda: timer(right_id))
        disconnected = timer(right_id)
        inventory[:] = [left]
        win.scan(now=True)
        assert context.find_source_by_id(disconnected) is None and not right.opened
        backup = folder / "folders.streamlux"
        export_backup(backup, win.workspace, store.images)
        restored, _ = read_backup(backup)
        saved = next(page for page in restored.profile.pages if page.id == tools.id)
        assert saved.parent == PINNED_PARENT and restored.profile.pinned_keys["0,0"].value == saved.id
        assert restored.profile.pinned.dial_binding(1, "cw").title == "Shared dial"
        assert saved.folder_exit_ms == 4000 and saved.keys["2,0"].folder_exit_ms == -1
        assert saved.keys["3,0"].folder_exit_ms == 0
        print(f"{desktop}: folder exits and pinned keys preserve overrides, SDK actions, and per-deck navigation. "
              "Auto-hide waited for the on-screen SDK key release")
    finally:
        app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["x11", "wayland"], default="x11")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.payload.resolve()), str(Path(__file__).parent)]
    with tempfile.TemporaryDirectory(prefix="streamlux-folder-exit-") as directory:
        exercise(Path(directory), args.desktop, args.compact)


if __name__ == "__main__":
    main()
