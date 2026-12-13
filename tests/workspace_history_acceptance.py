"""Verify workspace history export, recovery and replay in the editor."""

import argparse
import sys
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch


def descendants(parent, kind):
    child = parent.get_first_child()
    while child is not None:
        if isinstance(child, kind):
            yield child
        yield from descendants(child, kind)
        child = child.get_next_sibling()


def exercise(root, desktop, compact):
    from PIL import Image

    from streamlux.backup import read_backup
    from streamlux.importer import store_image
    from streamlux.model import Binding, Store, Workspace
    from streamlux.ui import Application, Gtk

    config = root / "workspace.json"
    store = Store(config)
    workspace = Workspace()
    picture = BytesIO()
    Image.new("RGBA", (18, 12), "deepskyblue").save(picture, "PNG")
    asset = store_image(store.images, picture.getvalue())
    workspace.profile.page.keys["0,0"] = Binding("mute", "Old artwork", image=asset)
    before = workspace.snapshot()
    workspace.profile.page.keys.clear()
    assert workspace.record("Remove artwork", before)
    before = workspace.snapshot()
    workspace.profile.page.keys["0,0"] = Binding("paste_text", "Next edit", "An edited value")
    assert workspace.record("Add text", before)
    assert workspace.move_history(revert=True) == "Add text"
    store.save(workspace)

    app = Application(SimpleNamespace(config=config, preview=True, background=False))
    app.register(None)
    app.activate()
    win = app.window

    def click(label):
        next(button for button in descendants(win, Gtk.Button) if button.get_label() == label).emit("clicked")

    def confirm_restore(path):
        with patch.object(win, "pick_file", side_effect=lambda _title, _types, action, **_: action(path)):
            click("Restore backup")
        dialog = next(window for window in Gtk.Window.list_toplevels() if isinstance(window, Gtk.MessageDialog))
        assert dialog.get_property("text") == "Restore this workspace?"
        dialog.response(Gtk.ResponseType.OK)

    try:
        assert desktop in type(win.get_display()).__name__.casefold()
        if compact:
            win.set_default_size(960, 660)
        win.show_view("settings")
        full = root / "full.streamlux"
        simple = root / "simple.streamlux"

        assert win.backup_history.get_active()
        with patch.object(win, "pick_file", side_effect=lambda _title, _types, write, **_: write(full)):
            click("Export backup")
        copy, media = read_backup(full)
        assert copy.undo == workspace.undo and copy.redo == workspace.redo
        assert set(media) == {asset}

        win.backup_history.set_active(False)
        with patch.object(win, "pick_file", side_effect=lambda _title, _types, write, **_: write(simple)):
            click("Export backup")
        copy, media = read_backup(simple)
        assert not copy.undo and not copy.redo and not media

        confirm_restore(simple)
        assert not win.workspace.undo and not win.workspace.redo
        recovery, = (root / "backups").glob("before-restore-*.streamlux")
        copy, media = read_backup(recovery)
        assert copy.undo == workspace.undo and copy.redo == workspace.redo and set(media) == {asset}
        (store.images / asset).unlink()
        assert not (store.images / asset).exists()

        confirm_restore(recovery)
        assert (store.images / asset).is_file()
        assert win.workspace.undo == workspace.undo and win.workspace.redo == workspace.redo
        assert win.page.keys == {}
        win.show_view("deck")
        win.change_history(True)
        assert win.page.keys["0,0"].title == "Old artwork" and win.page.keys["0,0"].image == asset
        win.change_history(False)
        assert win.page.keys == {}
        win.change_history(False)
        assert win.page.keys["0,0"].value == "An edited value"
        assert store.load().profile.page.keys["0,0"].value == "An edited value"
        print(f"{desktop}: exported both backup modes and restored undo and redo with history-only artwork")
    finally:
        app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), required=True)
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))
    with TemporaryDirectory(prefix="streamlux-workspace-history-") as work:
        exercise(Path(work), args.desktop, args.compact)


if __name__ == "__main__":
    main()
