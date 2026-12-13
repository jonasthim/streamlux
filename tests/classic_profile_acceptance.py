"""Verify first-generation profile editing and model-preserving export."""

import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile


def descendants(parent, kind):
    child = parent.get_first_child()
    while child is not None:
        if isinstance(child, kind):
            yield child
        yield from descendants(child, kind)
        child = child.get_next_sibling()


def exercise(config, output, desktop, compact):
    from streamlux.elgato_export import ELGATO_BACKUP_EXTENSION
    from streamlux.importer import read_profiles
    from streamlux.model import Store
    from streamlux.ui import Application, Gtk

    fixture = config.with_name(f"Classic revisions{ELGATO_BACKUP_EXTENSION}")
    with ZipFile(fixture, "w") as archive:
        for directory, name, model in (
            ("ORIGINAL", "Legacy deck profile", "20GAA9901"),
            ("REVISION", "2019 deck profile", "20GAA9902"),
        ):
            archive.writestr(f"Profiles/{directory}.sdProfile/manifest.json", json.dumps({
                "Name": name,
                "Device": {"Model": model},
                "Actions": {"0,0": {"UUID": "com.elgato.streamdeck.system.text",
                                   "Settings": {"pastedText": "Top left"}}},
            }))

    app = Application(SimpleNamespace(config=config, preview=True, background=False))
    app.register(None)
    app.activate()
    window = app.window

    def titled(title):
        return next(item for item in Gtk.Window.list_toplevels() if item.get_title() == title)

    def click(parent, name):
        button = next(item for item in descendants(parent, Gtk.Button) if item.get_label() == name)
        button.emit("clicked")

    try:
        assert desktop in type(window.get_display()).__name__.casefold()
        assert window.hardware.deck is None
        if compact:
            window.set_default_size(960, 660)
        window.import_file(fixture)
        chooser = titled("Choose profiles from Elgato backup")
        checks = {item.get_label(): item for item in descendants(chooser, Gtk.CheckButton)}
        assert checks["Legacy deck profile · Stream Deck (2017)"].get_active()
        checks["2019 deck profile · Stream Deck (2019)"].set_active(False)
        chooser.response(Gtk.ResponseType.OK)
        titled("Review Elgato import").response(Gtk.ResponseType.OK)
        assert window.profile.source_model == "20GAA9901"
        assert window.layout.name == window.editor_layout.name == "Stream Deck (2017)"
        assert (window.editor_layout.rows, window.editor_layout.columns) == (3, 5)
        window.open_control_panel()
        assert sum(group == "keys" for group, _ in window.panel.buttons) == 15
        window.close_control_panel(window.panel)

        window.pick("keys", "4,2")
        action = next(descendants(window.editor, Gtk.DropDown))
        titles = action.get_model()
        action.set_selected(next(index for index in range(titles.get_n_items())
                                 if titles.get_string(index) == "Paste text"))
        next(descendants(window.editor, Gtk.TextView)).get_buffer().set_text("Bottom right")
        click(window.editor, "Save binding")
        assert Store(config).load().profile.page.keys["4,2"].value == "Bottom right"

        menu = next(item for item in descendants(window.sidebar, Gtk.MenuButton)
                    if item.get_label() == "Export profiles")
        menu.popup()
        click(menu.get_popover(), "Export Elgato profile")
        options = titled("Export Elgato profile")
        picker = next(descendants(options, Gtk.DropDown))
        assert picker.get_selected_item().get_string() == "Stream Deck (2017)"

        def save_profile(title, patterns, apply, *, save_name):
            assert title == "Save Elgato profile" and "*.streamDeckProfile" in patterns
            assert save_name.endswith(".streamDeckProfile")
            apply(output)

        with patch.object(window, "pick_file", side_effect=save_profile):
            options.response(Gtk.ResponseType.OK)
        with ZipFile(output) as archive:
            assert json.loads(archive.read("package.json"))["DeviceModel"] == "20GAA9901"
        restored, = read_profiles(output)
        assert restored.source_model == "20GAA9901"
        assert {address: binding.value for address, binding in restored.page.keys.items()} == {
            "0,0": "Top left", "4,2": "Bottom right",
        }
        print(f"{desktop}: identified both classic models, used all 15 editor and panel positions, "
              "and exported the edited first-generation profile with its original model")
    finally:
        app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), required=True)
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))
    with TemporaryDirectory(prefix="streamlux-classic-") as work:
        config = Path(work) / "workspace.json"
        exercise(config, args.output or config.with_suffix(".streamDeckProfile"), args.desktop, args.compact)


if __name__ == "__main__":
    main()
