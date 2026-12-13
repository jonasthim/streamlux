"""Export an Elgato backup through the desktop and verify the restored profiles."""

import argparse
import io
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image


def descendants(parent, kind):
    child = parent.get_first_child()
    while child is not None:
        if isinstance(child, kind):
            yield child
        yield from descendants(child, kind)
        child = child.get_next_sibling()


def exercise(config, output, desktop, compact):
    from streamlux.countdowns import write_chime
    from streamlux.elgato_export import ELGATO_BACKUP_EXTENSION
    from streamlux.image_animation import stored_animation
    from streamlux.importer import read_profiles, store_image
    from streamlux.layouts import DEVICE_MODELS
    from streamlux.model import Binding, DialStack, Page, Profile, Store, Workspace
    from streamlux.profile_switch import switch_page_id
    from streamlux.ui import Application, Gtk

    store = Store(config)
    mixer = Profile("Mixer", preview_model="Stream Deck +")
    stage = Profile("Stage", pages=[Page("Overview"), Page("Meters")], preview_model="Stream Deck +")
    stage.page_id = stage.pages[1].id
    mini = Profile("Travel", preview_model="Stream Deck Mini")
    leave_out = Profile("Excluded profile")
    mixer.page.keys["0,0"] = Binding("switch_profile", "Meters", stage.id,
                                    settings={"target_page": stage.page_id, "target_deck": ""})
    mixer.page.keys["1,0"] = Binding("command", "Linux-only action", "true")
    mixer.pinned.keys["2,0"] = Binding("paste_text", "Pinned note", "Pinned content")
    stage.page.keys["0,0"] = Binding("paste_text", "Stage target", "Stage content")
    cue = config.with_name("stage-cue.wav")
    write_chime(cue)
    stage.page.keys["1,0"] = Binding("sound", "Stage cue", str(cue))
    with io.BytesIO() as raw:
        amber, blue = (Image.new("RGB", (72, 72), color) for color in ("orange", "blue"))
        amber.save(raw, "GIF", save_all=True, append_images=[blue], duration=[50, 90], loop=0)
        artwork = store_image(store.images, raw.getvalue())
    with io.BytesIO() as raw:
        Image.new("RGB", (72, 72), "green").save(raw, "PNG")
        static = store_image(store.images, raw.getvalue())
    with io.BytesIO() as raw:
        Image.new("RGB", (72, 72), "purple").save(raw, "PNG")
        mini.page.icon = store_image(store.images, raw.getvalue())
    mixer.page.dial_stacks["0"] = DialStack([
        {"press": Binding("paste_text", "Still", "Still content", image=static)},
        {"press": Binding("paste_text", "Animated", "Animated content", image=artwork)},
    ], wheel=True, selected=1, inverted=True)
    store.save(Workspace(profiles=[mixer, stage, mini, leave_out]))

    app = Application(SimpleNamespace(config=config, preview=True, background=False))
    app.register(None)
    app.activate()
    window = app.window

    def titled(title):
        return next(item for item in Gtk.Window.list_toplevels() if item.get_title() == title)

    def open_review():
        menu = next(item for item in descendants(window.sidebar, Gtk.MenuButton)
                    if item.get_label() == "Export profiles")
        menu.popup()
        next(item for item in descendants(menu.get_popover(), Gtk.Button)
             if item.get_label() == "Export Elgato backup").emit("clicked")
        dialog = titled("Export Elgato backup")
        choices = {item.get_label(): item for item in descendants(dialog, Gtk.CheckButton)}
        assert choices["Mixer"].get_active()
        assert not choices["Stage"].get_next_sibling().get_sensitive()
        for profile in (mixer, stage, mini):
            check = choices[profile.name]
            check.set_active(True)
            picker = check.get_next_sibling()
            assert picker.get_sensitive()
            assert picker.get_selected_item().get_string() == profile.preview_model
        dialog.response(Gtk.ResponseType.OK)
        review = titled("Review Elgato backup")
        assert any("replaces its existing profiles" in item.get_text() for item in descendants(review, Gtk.Label))
        buffer = next(descendants(review, Gtk.TextView)).get_buffer()
        details = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        assert "Mixer · Stream Deck +" in details and "Travel · Stream Deck Mini" in details
        assert "Excluded profile" not in details and "Linux-only action" in details
        assert review.get_widget_for_response(Gtk.ResponseType.OK).get_label() == "Save compatible backup"
        return review

    try:
        assert desktop in type(window.get_display()).__name__.casefold()
        assert window.hardware.deck is None
        if compact:
            window.set_default_size(960, 660)
        original = config.read_bytes()
        open_review().response(Gtk.ResponseType.CANCEL)
        assert not output.exists()

        def save_backup(title, patterns, apply, *, save_name):
            assert title == "Save Elgato backup" and f"*{ELGATO_BACKUP_EXTENSION}" in patterns
            assert save_name.endswith(ELGATO_BACKUP_EXTENSION)
            apply(output)

        review = open_review()
        with patch.object(window, "pick_file", side_effect=save_backup):
            review.response(Gtk.ResponseType.OK)
        assert config.read_bytes() == original
        recipient = Store(config.with_name("recipient") / "workspace.json")
        profiles = {profile.name: profile for profile in read_profiles(output, recipient.images,
                                                                       sound_dir=recipient.sounds)}
        assert set(profiles) == {"Mixer", "Stage", "Travel"}
        restored, destination = profiles["Mixer"], profiles["Stage"]
        assert restored.source_model == destination.source_model == DEVICE_MODELS["Stream Deck +"]
        assert profiles["Travel"].source_model == DEVICE_MODELS["Stream Deck Mini"]
        switch = restored.page.keys["0,0"]
        assert switch.value == destination.id and switch_page_id(switch, destination) == destination.page.id
        assert destination.page.name == "Meters" and "1,0" not in restored.page.keys
        assert (recipient.sounds / destination.page.keys["1,0"].settings["sound_asset"]).read_bytes() == cue.read_bytes()
        assert restored.pinned.keys["2,0"].value == "Pinned content"
        wheel = restored.page.dial_stacks["0"]
        assert wheel.wheel and wheel.inverted and wheel.selected == 1
        assert [layer["press"].title for layer in wheel.layers] == ["Still", "Animated"]
        assert stored_animation(recipient.images / wheel.active["press"].image).ends == (50, 140)
        print(f"{desktop}: reviewed and saved a native Elgato backup, then recovered three profiles, "
              "both device models, the profile switch, the pinned key, a bundled sound, and the animated wheel")
    finally:
        app.close_application()

    check_selective_import(config.with_name("selective") / "workspace.json", output, desktop, compact, mini.page.icon)


def check_selective_import(config, archive, desktop, compact, excluded_icon):
    from streamlux.model import Profile, Store, Workspace
    from streamlux.profile_switch import switch_page_id
    from streamlux.ui import Application, Gtk

    store = Store(config)
    original = Profile("Mixer")
    store.save(Workspace(profiles=[original]))
    before = config.read_bytes()
    app = Application(SimpleNamespace(config=config, preview=True, background=False))
    app.set_application_id("dev.streamlux.SelectiveImportTest")
    app.register(None)
    app.activate()
    window = app.window

    def titled(title):
        return next(item for item in Gtk.Window.list_toplevels() if item.get_title() == title)

    def open_review(*, include_linked):
        window.import_file(archive)
        chooser = titled("Choose profiles from Elgato backup")
        checks = {item.get_label(): item for item in descendants(chooser, Gtk.CheckButton)}
        for choice in ("Mixer · Stream Deck +", "Stage · Stream Deck +", "Travel · Stream Deck Mini"):
            assert checks[choice].get_active()
        clear = next(item for item in descendants(chooser, Gtk.Button) if item.get_label() == "Clear selection")
        clear.emit("clicked")
        assert not chooser.get_widget_for_response(Gtk.ResponseType.OK).get_sensitive()
        checks["Mixer · Stream Deck +"].set_active(True)
        checks["Include profiles linked by Switch profile"].set_active(include_linked)
        chooser.response(Gtk.ResponseType.OK)
        review = titled("Review Elgato import")
        buffer = next(descendants(review, Gtk.TextView)).get_buffer()
        details = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        assert "Mixer (2)" in details and "Travel" not in details
        assert ("Stage · 2 pages · Stream Deck +" in details) == include_linked
        assert ("Choose an available destination profile" in details) != include_linked
        return review

    try:
        if compact:
            window.set_default_size(960, 660)
        invalid = config.with_name("Damaged profile.streamDeckProfile")
        root = "Profiles/Example.sdProfile"
        with ZipFile(invalid, "w") as damaged:
            damaged.writestr(f"{root}/manifest.json", json.dumps({"Name": "Damaged", "Pages": {"Pages": ["HOME"]}}))
            damaged.writestr(f"{root}/Profiles/HOME/manifest.json", json.dumps({"Controllers": ["Keypad"]}))
        with patch.object(window, "flash") as flash:
            window.import_file(invalid)
        message, failure = flash.call_args.args
        assert failure and "Profile import failed" in message and "Profiles/HOME/manifest.json" in message
        assert config.read_bytes() == before and not list(store.images.glob("*.png"))
        print(f"{desktop}: identified an invalid Elgato page without adding profiles or staged media")
        open_review(include_linked=False).response(Gtk.ResponseType.CANCEL)
        assert config.read_bytes() == before and not list(store.images.glob("*.png"))
        open_review(include_linked=True).response(Gtk.ResponseType.OK)
        imported = {profile.name: profile for profile in store.load().profiles}
        assert set(imported) == {"Mixer", "Mixer (2)", "Stage"} and imported["Mixer"].id == original.id
        switch = imported["Mixer (2)"].page.keys["0,0"]
        assert switch.value == imported["Stage"].id and switch_page_id(switch, imported["Stage"]) == imported["Stage"].page.id
        assert not (store.images / excluded_icon).exists()
        window.change_history(True)
        assert [profile.id for profile in store.load().profiles] == [original.id]
        print(f"{desktop}: imported selected Elgato backup profiles with linked destinations and undid the import")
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
    with TemporaryDirectory(prefix="streamlux-elgato-backup-") as work:
        config = Path(work) / "workspace.json"
        exercise(config, args.output or config.with_suffix(".streamDeckProfilesBackup"), args.desktop, args.compact)


if __name__ == "__main__":
    main()
