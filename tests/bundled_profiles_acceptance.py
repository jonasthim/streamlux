"""Verify SDK bundled profiles through installation, switching, and return."""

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

ACTION = "fixture.profiles.switch"
RETURN = "fixture.profiles.return"
STUDIO = "layouts/Studio"
CAMERA = "layouts/Camera"
OTHER_MODEL = "layouts/Compact"


def button_action(title, *, action=ACTION, **settings):
    return {"UUID": action, "Settings": settings, "States": [{"Title": title}]}


def bundled_profile(name, pages):
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as archive:
        order = ["P" + str(index) for index in range(len(pages))]
        archive.writestr("profile.sdProfile/manifest.json", json.dumps({
            "Name": name, "Pages": {"Pages": order, "Current": order[0]},
        }))
        for identity, (page, keys) in zip(order, pages, strict=True):
            archive.writestr(f"profile.sdProfile/Profiles/{identity}/manifest.json", json.dumps({
                "Name": page, "Controllers": [{"Type": "Keypad", "Actions": keys}],
            }))
    return blob.getvalue()


def make_plugin(path, *, auto_switch):
    with zipfile.ZipFile(path, "w") as archive:
        root = "fixture.profiles.sdPlugin/"
        archive.writestr(root + "manifest.json", json.dumps({
            "Name": "Streamlux profile fixture", "UUID": "fixture.profiles", "SDKVersion": 3,
            "CodePath": "plugin.mjs", "Software": {"MinimumVersion": "7.6"},
            "Actions": [{"Name": "Switch profile", "UUID": ACTION},
                        {"Name": "Return from profile", "UUID": RETURN, "VisibleInActionsList": False}],
            "Profiles": [
                {"Name": STUDIO, "DeviceType": 7, "Readonly": True, "DontAutoSwitchWhenInstalled": not auto_switch},
                {"Name": CAMERA, "DeviceType": 7, "AutoInstall": False},
                {"Name": OTHER_MODEL, "DeviceType": 1, "AutoInstall": False},
            ],
        }))
        archive.writestr(root + STUDIO + ".streamDeckProfile", bundled_profile("Plugin studio", [
            ("Overview", {"0,0": button_action("Return", action=RETURN)}),
            ("Mix", {"0,0": button_action("Camera", profile=CAMERA), "1,0": button_action("Return", action=RETURN)}),
        ]))
        archive.writestr(root + CAMERA + ".streamdeckprofile", bundled_profile("Plugin camera", [
            ("Cameras", {"0,0": button_action("Return", action=RETURN), "1,0": button_action("Other model", profile=OTHER_MODEL),
                         "2,0": button_action("Unavailable name", profile="User workspace")}),
        ]))
        archive.writestr(root + OTHER_MODEL + ".streamDeckProfile", bundled_profile("Plugin mini", [("Mini", {})]))
        archive.writestr(root + "plugin.mjs", """
            const args = process.argv.slice(2);
            const options = Object.fromEntries(args.filter((_, n) => n % 2 === 0)
                .map((key, n) => [key, args[n * 2 + 1]]));
            const ws = new WebSocket('ws://127.0.0.1:' + options['-port']);
            ws.onopen = () => ws.send(JSON.stringify({
                event: options['-registerEvent'], uuid: options['-pluginUUID']
            }));
            ws.onmessage = ({ data }) => {
                const { event, device, payload } = JSON.parse(data);
                if (event === 'keyDown') {
                    ws.send(JSON.stringify({context: options['-pluginUUID'],
                        device: payload.settings.device || device, event: 'switchToProfile',
                        payload: {page: payload.settings.page, profile: payload.settings.profile}}));
                    ws.send(JSON.stringify({event: 'setGlobalSettings', payload: {last: payload.settings}}));
                }
            };
        """)


def exercise(folder, desktop, compact):
    from test_hardware import Deck

    from streamlux.backup import export_backup, read_backup
    from streamlux.hardware import Hardware
    from streamlux.importer import read_profiles
    from streamlux.model import Binding, Page, Store, Workspace
    from streamlux.tutorial_editor import TutorialField
    from streamlux.tutorials import ELGATO_TUTORIALS
    from streamlux.ui import Application, GLib, Gtk

    physical = desktop == "x11"
    auto_switch = not physical
    simulated = Deck("plus-usb", "fixture-profile")

    def hardware(dispatch, on_event):
        manager = Hardware(dispatch, on_event, identity=lambda deck: deck.identity)
        manager.manager = SimpleNamespace(enumerate=lambda: [simulated] if physical else [])
        return manager

    store = Store(folder / "workspace.json")
    workspace = Workspace()
    profile = workspace.profile
    source_id = profile.id
    profile.name = "User workspace"
    profile.pages.append(Page("User tools"))
    page_id = profile.pages[-1].id
    profile.page_id = page_id
    profile.page.keys["0,0"] = Binding("plugin", "Open studio", ACTION, settings={"profile": STUDIO, "page": 1})
    profile.page.keys["1,0"] = Binding("plugin", "Invalid page", ACTION, settings={"profile": STUDIO, "page": 90})
    profile.page.keys["2,0"] = Binding("plugin", "Stale device", ACTION,
                                       settings={"profile": STUDIO, "device": "stale-usb"})
    profile.page.keys["3,0"] = Binding("plugin", "Resume studio", ACTION, settings={"profile": STUDIO})
    tutorials = folder / "tutorials.streamDeckProfile"
    tutorials.write_bytes(bundled_profile("Tutorials", [("Help", {
        "0,1": {"UUID": ELGATO_TUTORIALS + ".folders", "Settings": {}},
    })]))
    imported, = read_profiles(tutorials)
    profile.page.keys.update(imported.page.keys)
    store.save(workspace)
    package = folder / "profiles.streamDeckPlugin"
    make_plugin(package, auto_switch=auto_switch)
    app = Application(SimpleNamespace(config=store.path, preview=not physical, background=False))
    with patch("streamlux.ui.Hardware", side_effect=hardware):
        app.register(None)
        app.activate()
    win = app.window
    if compact:
        win.set_default_size(960, 660)
    context = GLib.MainContext.default()
    assert desktop in type(win.get_display()).__name__.casefold()

    def wait_until(predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.005)
        raise AssertionError(f"Bundled profile fixture timed out. {win.activity[-7:]}")

    def press(index):
        if physical:
            simulated.key_callback(simulated, index, True)
            simulated.key_callback(simulated, index, False)
        else:
            wait_until(lambda: win.panel.context == win.panel_context)
            win.panel.tap("keys", index)

    def descendants(widget, kind):
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, kind):
                yield child
            yield from descendants(child, kind)
            child = child.get_next_sibling()

    try:
        with patch.object(win, "pick_file", side_effect=lambda _label, _patterns, callback, **_: callback(package)):
            win.install_plugin()
        confirmation = next(item for item in Gtk.Window.list_toplevels() if isinstance(item, Gtk.MessageDialog))
        confirmation.response(Gtk.ResponseType.OK)
        wait_until(lambda: ACTION in win.plugins.actions and win.plugins.actions[ACTION].socket is not None)
        assert win.plugins.choices("keys") == [(ACTION, "Switch profile")]
        assert [p.name for p in win.workspace.profiles] == ["User workspace", "Plugin studio"]
        studio = win.workspace.profiles[1]
        assert studio.readonly and studio.plugin_source.name == STUDIO
        if auto_switch:
            assert win.deck_profile.id == studio.id and win.deck_page.name == "Overview"
            assert win.profile.id == source_id
            win.return_profile.emit("clicked")
        assert win.deck_profile.id == source_id
        win.open_control_panel()
        original_key = simulated.key_images.get(0) if physical else None

        win.set_visible(False)
        press(4)
        wait_until(lambda: win.tutorial_window is not None and win.tutorial_window.get_mapped())
        help_window = win.tutorial_window
        assert help_window.get_title() == "Streamlux Help · Folders" and not win.get_visible()
        assert any("Create folder on this key" in item.get_label() for item in descendants(help_window, Gtk.Label))
        help_window.close()
        win.present()
        win.pick("keys", "0,1")
        topic = next(descendants(win.editor, TutorialField))
        topic.picker.set_selected(topic.topics.index("accounts"))
        next(item for item in descendants(win.editor, Gtk.Button) if item.get_label() == "Save binding").emit("clicked")
        assert store.load().profile.page.keys["0,1"].value == "accounts"
        press(4)
        wait_until(lambda: help_window.get_mapped() and help_window.get_title() == "Streamlux Help · Service accounts")
        assert next(descendants(help_window, Gtk.LinkButton)).get_uri().startswith("https://help.elgato.com/")
        help_window.close()
        print(f"{desktop}: opened imported Streamlux help and edited its topic")

        press(1)
        wait_until(lambda: any("page does not exist" in message for message, _ in win.activity))
        assert win.deck_page.id == page_id
        press(2)
        wait_until(lambda: win.workspace.plugin_settings.get("fixture.profiles", {}).get("last", {}).get("device")
                   == "stale-usb")
        assert win.deck_profile.id == source_id
        press(0)
        wait_until(lambda: win.deck_profile.id == studio.id and win.deck_page.name == "Mix" and win.return_profile.get_visible())
        assert win.page.id == page_id and win.profile.id == source_id
        if physical:
            assert original_key is not None and simulated.key_images[0] != original_key
        press(0)
        wait_until(lambda: win.deck_profile.name == "Plugin camera")
        camera_id = win.deck_profile.id
        assert win.deck_page.name == "Cameras" and win.profile.id == source_id
        press(1)
        wait_until(lambda: any("no matching bundled profile" in message for message, _ in win.activity))
        press(2)
        wait_until(lambda: win.workspace.plugin_settings.get("fixture.profiles", {}).get("last", {}).get("profile")
                   == "User workspace")
        assert win.deck_profile.id == camera_id
        press(0)
        wait_until(lambda: win.deck_profile.id == studio.id)
        assert win.deck_page.name == "Mix"
        press(1)
        wait_until(lambda: win.deck_profile.id == source_id and not win.return_profile.get_visible())
        assert win.deck_page.id == page_id
        if physical:
            assert simulated.key_images[0] == original_key
        press(3)
        wait_until(lambda: win.deck_profile.id == studio.id and win.deck_page.name == "Mix")
        win.panel.pages["back"].emit("clicked")
        wait_until(lambda: win.deck_profile.id == source_id)
        assert len(win.workspace.profiles) == 3 and win.workspace.profiles[2].id == camera_id
        assert store.load().profile.id == source_id
        assert store.load().profile.page.id == page_id

        win.choose_profile(studio)
        assert not win.editor.get_sensitive() and not win.rename_button.get_sensitive()
        before = win.workspace.snapshot()
        win.profile.name = "User change"
        assert not win.commit_edit("rename read-only fixture", before)
        assert win.profile.name == "Plugin studio"
        backup = folder / "workspace.streamlux"
        export_backup(backup, win.workspace, store.images)
        restored, _ = read_backup(backup)
        assert [p.plugin_source for p in restored.profiles] == [p.plugin_source for p in win.workspace.profiles]
        print(f"{desktop}: plugin profiles installed, selected pages, ran profile-only returns and preserved the user workspace")
    finally:
        app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), default="x11")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.payload.resolve()), str(Path(__file__).parent)]
    with tempfile.TemporaryDirectory(prefix="streamlux-bundled-") as directory:
        exercise(Path(directory), args.desktop, args.compact)


if __name__ == "__main__":
    main()
