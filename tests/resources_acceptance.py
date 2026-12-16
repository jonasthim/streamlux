"""Verify SDK resource paths, native attachment, and a portable workspace restore."""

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


def install_fixture(folder, store):
    from PIL import Image

    from streamlux.plugins import install

    package = folder / "resources.streamDeckPlugin"
    if not package.exists():
        pixels = io.BytesIO()
        Image.new("RGB", (36, 36), "#7b42f4").save(pixels, format="PNG")
        with zipfile.ZipFile(package, "w") as archive:
            root = "fixture.files.sdPlugin/"
            archive.writestr(root + "manifest.json", json.dumps({
                "Name": "Streamlux resource fixture", "UUID": "fixture.files", "SDKVersion": 3,
                "CodePath": "plugin.mjs", "Software": {"MinimumVersion": "7.1"},
                "Actions": [{"Name": "Visible fixture", "UUID": "fixture.files.public"}, {
                    "Name": "Show attached image", "UUID": "fixture.files.image", "VisibleInActionsList": False,
                    "UserTitleEnabled": False, "States": [{"Name": "Idle"}, {"Name": "Active"}],
                }],
            }))
            archive.writestr(root + "sample.png", pixels.getvalue())
            archive.writestr(root + "plugin.mjs", """
                import { readFileSync } from 'node:fs';
                import { basename } from 'node:path';
                const args = process.argv.slice(2);
                const opts = Object.fromEntries(args.filter((_, n) => n % 2 === 0)
                    .map((key, n) => [key, args[n * 2 + 1]]));
                const ws = new WebSocket('ws://127.0.0.1:' + opts['-port']);
                const send = (event, context, payload, id) => ws.send(JSON.stringify({event, context, payload, id}));
                const show = (event, context, path) => {
                    if (!path) return;
                    const bytes = readFileSync(path).length;
                    send('setTitle', context, {title: basename(path)});
                    send('setImage', context, {image: path});
                    send('setSettings', context, {bytes, event});
                };
                ws.onopen = () => ws.send(JSON.stringify({
                    event: opts['-registerEvent'], uuid: opts['-pluginUUID']
                }));
                ws.onmessage = ({ data }) => {
                    const { context, event, payload, id } = JSON.parse(data);
                    if (event === 'willAppear') {
                        if (!payload.resources.image) send('setResources', context, {image: 'sample.png'});
                        send('getResources', context, undefined, 'read-files');
                    }
                    if (event === 'didReceiveResources') {
                        show(id === 'read-files' ? 'read' : 'change', context, payload.resources.image);
                    }
                    if (event === 'keyDown') show('press', context, payload.resources.image);
                };
            """)
    install(package, store.plugins)


def exercise(folder, desktop, compact):
    from PIL import Image

    from streamlux.backup import restore_backup
    from streamlux.action_picker import ActionPicker
    from streamlux.model import Binding, KeyAppearance, Page, Store, Workspace
    from streamlux.title_style import TitleStyle
    from streamlux.ui import Application, GLib, Gtk

    store = Store(folder / "original" / "workspace.json")
    workspace = Workspace()
    saved_style = TitleStyle(family="Arial", font_style="Bold")
    alternate = KeyAppearance("Original idle label", show_title=False)
    workspace.profile.page.keys["0,0"] = Binding("plugin", "Original active label", "fixture.files.image",
                                                show_title=False, title_style=saved_style,
                                                plugin_alternate=alternate, plugin_initial_state=1)
    workspace.profile.pages.append(Page("Page number", infobar=Binding("page_indicator")))
    store.save(workspace)
    install_fixture(folder, store)
    context = GLib.MainContext.default()

    def launch(store):
        app = Application(SimpleNamespace(config=store.path, preview=True, background=False))
        app.set_application_id(f"dev.streamlux.ResourceFixture.{store.path.parent.name}")
        app.register(None)
        app.activate()
        if compact:
            app.window.set_default_size(960, 660)
        assert desktop in type(app.window.get_display()).__name__.casefold()
        return app

    def wait_until(predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.005)
        raise AssertionError(f"Resource fixture timed out. {win.activity[-6:]}")

    def editor_button(window, title):
        widget = window.editor.get_first_child()
        while widget:
            if isinstance(widget, Gtk.Button) and widget.get_label() == title:
                return widget
            widget = widget.get_next_sibling()
        raise AssertionError(f"Missing editor button {title}")

    def descendants(widget, kind):
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, kind):
                yield child
            yield from descendants(child, kind)
            child = child.get_next_sibling()

    app = launch(store)
    win = app.window

    def binding():
        return win.page.keys["0,0"]

    def display():
        return win.plugins.display("keys", "0,0", binding())

    try:
        wait_until(lambda: display().title == "sample.png" and display().image and binding().settings.get("event") == "read")
        assert display().show_title and display().title_style is None
        assert list(binding().resources) == ["image"]
        win.pick("keys", "1,0")
        picker = next(descendants(win.editor, ActionPicker))
        names = [choice.name for choice in picker.choices]
        assert "Visible fixture" in names and "Show attached image" not in names
        win.pick("keys", "0,0")
        picker = next(descendants(win.editor, ActionPicker))
        assert picker.choices[picker.get_selected()].name == "Show attached image"
        faces = [field for field in descendants(win.editor, Gtk.Expander) if field.get_label() in {
            "Idle appearance", "Active appearance",
        }]
        assert len(faces) == 2
        for field in faces:
            field.set_expanded(True)
            assert not next(descendants(field, Gtk.Entry)).get_visible()
            assert any(button.get_visible() and button.get_tooltip_text() == "Choose image"
                       for button in descendants(field, Gtk.Button))
        editor_button(win, "Plugin files").emit("clicked")
        dialog = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Plugin files")
        body = dialog.get_content_area().get_first_child()
        rows = body.get_first_child().get_child()
        if isinstance(rows, Gtk.Viewport):
            rows = rows.get_child()
        rows.select_row(rows.get_row_at_index(0))
        inputs = body.get_first_child().get_next_sibling()
        assert inputs.get_first_child().get_text() == "image"
        selected = folder / "selected image.png"
        Image.new("RGB", (48, 48), "#43bb8b").save(selected, format="PNG")
        with patch.object(win, "pick_file", side_effect=lambda _label, _patterns, attach, **_: attach(selected)):
            inputs.get_last_child().emit("clicked")
        dialog.response(Gtk.ResponseType.OK)
        selected.unlink()
        wait_until(lambda: display().title == "selected image.png" and binding().settings.get("event") == "change")
        resource = binding().resources["image"]
        assert resource.endswith("/selected image.png")
        assert (store.resources / resource).is_file()
        with Image.open(display().image) as shown:
            assert shown.getpixel((24, 24))[:3] == (67, 187, 139)
        slot = win.plugins.slots["keys", "0,0"]
        editor_button(win, "Save binding").emit("clicked")
        assert binding().resources["image"] == resource
        assert binding().title == "Original active label" and binding().title_style == saved_style
        assert binding().plugin_alternate == alternate and not binding().show_title
        win.open_control_panel()
        wait_until(lambda: win.panel.context == win.panel_context)
        assert win.plugins.slots["keys", "0,0"] is slot and binding().settings.get("event") == "change"
        win.panel.tap("keys", 0)
        wait_until(lambda: binding().settings.get("event") == "press")
        backup = folder / "workspace.streamlux"
        with patch.object(win, "pick_file", side_effect=lambda _label, _patterns, save, **_: save(backup)):
            win.export_workspace()
        assert backup.exists()
    finally:
        app.close_application()

    target = Store(folder / "fresh" / "workspace.json")
    restored, _ = restore_backup(backup, target, Workspace())
    assert restored.profile.pages[1].infobar.kind == "page_indicator"
    install_fixture(folder, target)
    app = launch(target)
    win = app.window
    try:
        wait_until(lambda: display().title == "selected image.png" and binding().settings.get("event") == "read")
        actual = Path(win.plugins.resource_paths(binding())["image"])
        assert actual == target.resources / resource
        assert actual.read_bytes() == (store.resources / resource).read_bytes()
        assert (target.plugins / "fixture.files.sdPlugin" / "sample.png").exists()
        print(f"{desktop}: SDK get/set and live image passed, with native attachment and fresh-workspace restore")
        print(f"{desktop}: kept profile-only actions runnable and let their plugins control titles")
    finally:
        app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), default="x11")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))
    with tempfile.TemporaryDirectory(prefix="streamlux-resources-") as directory:
        exercise(Path(directory), args.desktop, args.compact)


if __name__ == "__main__":
    main()
