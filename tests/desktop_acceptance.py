"""Exercise the installed GTK application on a private X11 or Wayland display."""

import argparse
import ctypes
import json
import os
import sys
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ID = "dev.streamlux.QaApplication.desktop"
FOREIGN_APP = r'"C:\Program Files\Acceptance Browser\Acceptance Browser.exe" --from-foreign-profile'
FOREIGN_FOLDER = r'"C:\Users\Sample User\Documents"'
FOREIGN_FILE = '"/Users/sample/Meeting Notes.txt"'


def register_application(directory):
    share = directory / "data"
    os.environ["XDG_DATA_HOME"] = str(share)
    applications = share / "applications"
    applications.mkdir(parents=True)
    launcher = directory / "launch fixture"
    marker = directory / "app-runs.txt"
    launcher.write_text("#!/usr/bin/python3\n"
                        "from pathlib import Path\n"
                        "import sys\n"
                        f"with Path({str(marker)!r}).open('a') as receipt:\n"
                        "    print(len(sys.argv) - 1, file=receipt)\n")
    launcher.chmod(0o755)
    entry = applications / APP_ID
    entry.write_text("[Desktop Entry]\nType=Application\nName=Acceptance Browser\n"
                     f'Exec="{launcher}" %U\nTerminal=false\nKeywords=graphfruit;\n')
    (applications / "dev.streamlux.HiddenQaApplication.desktop").write_text(
        entry.read_text().replace("Acceptance Browser", "Hidden Browser") + "NoDisplay=true\n")
    return entry, marker


def register_file_handler(directory):
    bin_dir = directory / "bin"
    bin_dir.mkdir()
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
    receipt = directory / "file-targets.txt"
    launcher = bin_dir / "xdg-open"
    launcher.write_text("#!/usr/bin/python3\n"
                        "from pathlib import Path\n"
                        "import json\n"
                        "import sys\n"
                        f"with Path({str(receipt)!r}).open('a') as output:\n"
                        "    print(json.dumps(sys.argv[1:]), file=output)\n")
    launcher.chmod(0o755)
    return receipt


def review_elgato_import(window, path):
    from gi.repository import Gtk

    window.import_file(path)
    return next(dialog for dialog in Gtk.Window.list_toplevels() if dialog.get_title() == "Review Elgato import")


def import_profile(window, path):
    root = "test.sdProfile"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{root}/manifest.json", json.dumps({
            "Pages": {"Pages": ["entry", "mix"], "Current": "entry"},
        }))
        archive.writestr(f"{root}/Profiles/entry/manifest.json", json.dumps({
            "Name": "Entry", "Actions": {
                "0,0": {"UUID": "com.elgato.streamdeck.page.goto", "Settings": {"PageIndex": 2}},
                "1,0": {"UUID": "com.elgato.streamdeck.keys.logic", "Actions": [
                    {"UUID": "com.elgato.streamdeck.system.keybrightness", "Settings": {"actionIdx": 1}},
                    {"UUID": "com.elgato.streamdeck.page.goto", "Settings": {"PageIndex": 2}},
                    {"UUID": "com.elgato.streamdeck.system.keybrightness", "Settings": {"actionIdx": 0}},
                ]},
                "3,0": {"UUID": "com.elgato.streamdeck.system.open", "Settings": {"path": FOREIGN_APP}},
                "0,1": {"UUID": "com.elgato.streamdeck.system.open", "Settings": {"path": FOREIGN_FOLDER}},
                "1,1": {"UUID": "com.elgato.streamdeck.multiactions.routine", "Actions": [
                    {"Actions": [{"UUID": "com.elgato.streamdeck.system.open", "Settings": {"path": FOREIGN_FILE}}]},
                ]},
                "2,1": {"UUID": "com.elgato.streamdeck.system.hotkey", "Settings": {"Hotkeys": [
                    {"QTKeyCode": 47, "NativeCode": 111, "VKeyCode": -1, "KeyModifiers": 0x24000},
                ]}},
                "3,1": {"UUID": "com.elgato.streamdeck.multiactions.routine2", "State": 0,
                        "States": [{"Title": "Bright room"}, {"Title": "Dim room"}], "Actions": [
                            {"Actions": [
                                {"UUID": "com.elgato.streamdeck.multiactions.delay", "Settings": {"delay": 30}},
                                {"UUID": "com.elgato.streamdeck.system.keybrightness", "Settings": {"actionIdx": 3}},
                            ]},
                            {"Actions": [
                                {"UUID": "com.elgato.streamdeck.system.keybrightness", "Settings": {"actionIdx": 5}},
                            ]},
                        ]},
            },
        }))
        archive.writestr(f"{root}/Profiles/mix/manifest.json", json.dumps({
            "Name": "Mix", "Actions": {
                "0,0": {"UUID": "com.elgato.streamdeck.system.keybrightness", "Settings": {"actionIdx": 1}},
                "1,0": {"UUID": "com.elgato.streamdeck.multiactions.random",
                        "States": [{"Title": "Random brightness"}], "Actions": [{"Actions": [
                            {"UUID": "com.elgato.streamdeck.system.keybrightness", "Settings": {"actionIdx": 3}},
                            {"UUID": "com.elgato.streamdeck.system.keybrightness", "Settings": {"actionIdx": 2}},
                            {"UUID": "test.streamlux.missing"},
                        ]}]},
            },
        }))
    from gi.repository import Gtk

    review = review_elgato_import(window, path)
    scroller = review.get_content_area().get_last_child()
    buffer = scroller.get_child().get_buffer()
    text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
    assert "Entry · Key 3,0 · Acceptance Browser. Choose an installed Linux application." in text
    assert "Entry · Key 1,1 · Step 1" in text and "Choose a local file or folder." in text
    assert "Mix · Key 1,0 · Step 3" in text and "Install an SDK plugin that provides test.streamlux.missing." in text
    review.response(Gtk.ResponseType.OK)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["x11", "wayland"], required=True)
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))

    with tempfile.TemporaryDirectory(prefix="streamlux-desktop-") as directory:
        directory = Path(directory)
        path = directory / "workspace.json"
        desktop_entry, marker = register_application(directory)
        file_receipt = register_file_handler(directory)
        local_folder = directory / "QA Documents"
        local_folder.mkdir()
        local_file = local_folder / "Local Meeting Notes.txt"
        local_file.write_text("A file chosen for an imported Stream Deck binding.")
        from gi.repository import GLib

        from streamlux.actions import (
            ELGATO_BRIGHTNESS,
            ELGATO_CLOSE,
            ELGATO_OPEN,
            switch_next,
        )
        from streamlux.applications import ApplicationChooser, ApplicationField
        from streamlux.backup import export_backup
        from streamlux.elgato_export import prepare_elgato_profile
        from streamlux.gestures import HOLD_MS
        from streamlux.importer import read_profiles
        from streamlux.model import (
            Binding,
            DialStack,
            Page,
            PreviewGrid,
            Profile,
            Store,
        )
        from streamlux.ui import Application, Gdk, Gtk

        app = Application(SimpleNamespace(config=path, preview=True, background=False))
        errors = []
        complete = set()

        def descendants(parent, kind):
            child = parent.get_first_child()
            while child:
                if isinstance(child, kind):
                    yield child
                yield from descendants(child, kind)
                child = child.get_next_sibling()

        def check_profile_export(win):
            original = win.profile
            home, mixing = Page("Export home"), Page("Export mixing")
            folder = Page("Export folder", parent=mixing.id)
            profile = Profile("Profile export fixture", pages=[home, mixing, folder])
            home.keys["0,0"] = Binding("page", value=mixing.id)
            home.keys["1,0"] = Binding("command", value="notify-send x")
            home.keys["0,1"] = Binding("unavailable", "Choose a file", ELGATO_OPEN, settings={"path": ""})
            home.keys["1,1"] = Binding("unavailable", "Choose an app to close", ELGATO_CLOSE,
                                       settings={"path": "", "forceQuit": False})
            home.keys["2,1"] = Binding("hotkey", "Right Ctrl", "RightCtrl")
            mixing.keys["0,0"] = Binding("page", value=home.id)
            mixing.keys["1,0"] = Binding("page", value=folder.id)
            source = directory / "plugin-peers.streamDeckProfile"
            action = {"UUID": "test.streamlux.soundboard.play"}
            owner = {"UUID": "test.streamlux.soundboard", "Name": "Soundboard", "Version": "1.2"}
            windows_close = {"path": "C:/Program Files/Editor/editor.exe", "forceQuit": True}
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("source.sdProfile/manifest.json", json.dumps({"Actions": {
                    "0,1": {**action, "Settings": {"sound": "tap"}},
                    "1,1": {**action, "Plugin": owner, "Settings": {"sound": "click"}},
                    "2,1": {"UUID": ELGATO_CLOSE, "Settings": windows_close},
                }}))
            peer, = read_profiles(source)
            mixing.keys.update(peer.page.keys)
            mixing.keys["2,1"].value = APP_ID
            folder.keys["0,0"] = Binding("paste_text", value="Keep this folder action")
            folder.keys["1,0"] = Binding("back")
            folder.keys["0,1"] = Binding("hotkey", "Keypad Enter", "KP_Enter")
            profile.pinned.keys["2,0"] = Binding("mute")
            win.workspace.profiles.append(profile)
            win.choose_profile(profile)
            output = directory / "shared.streamDeckProfile"

            def open_review():
                menu = next(item for item in descendants(win.sidebar, Gtk.MenuButton)
                            if item.get_label() == "Export profiles")
                menu.popup()
                next(item for item in descendants(menu.get_popover(), Gtk.Button)
                     if item.get_label() == "Export Elgato profile").emit("clicked")
                settings = next(window for window in Gtk.Window.list_toplevels()
                                if window.get_title() == "Export Elgato profile")
                target = next(descendants(settings, Gtk.DropDown))
                choices = target.get_model()
                target.set_selected(next(i for i in range(choices.get_n_items())
                                         if choices.get_string(i) == "Stream Deck Mini"))
                settings.response(Gtk.ResponseType.OK)
                return next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Review profile export")

            review = open_review()
            buffer = next(descendants(review, Gtk.TextView)).get_buffer()
            details = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
            assert "Key 1,0" in details and "The action at key 0,0 moves to key 1,0." in details
            assert "Choose a file" not in details and "Install the plugin" not in details
            review.response(Gtk.ResponseType.CANCEL)
            assert not output.exists()
            review = open_review()
            with patch.object(win, "pick_file", side_effect=lambda _title, _patterns, write, **_: write(output)):
                review.response(Gtk.ResponseType.OK)
            review_elgato_import(win, output).response(Gtk.ResponseType.OK)
            exported = win.profile
            assert exported is not profile and exported.name == f"{profile.name} (2)"
            assert [page.name for page in exported.pages] == ["Export home", "Export mixing", "Export folder"]
            assert exported.page.keys["0,0"].value == exported.pages[1].id
            assert exported.page.keys["0,1"].kind == "unavailable"
            assert exported.page.keys["0,1"].value == ELGATO_OPEN
            assert exported.page.keys["0,1"].settings == {"path": ""}
            draft_close = exported.page.keys["1,1"]
            assert (draft_close.kind, draft_close.value) == ("unavailable", ELGATO_CLOSE)
            assert draft_close.settings == {"path": "", "forceQuit": False}
            restored_hotkey = exported.page.keys["2,1"]
            assert (restored_hotkey.kind, restored_hotkey.value) == ("hotkey", "RightCtrl")
            hotkey = restored_hotkey.settings["Hotkeys"][0]
            assert hotkey["KeyModifiers"] == 0x10202 and hotkey["VKeyCode"] == -1
            restored_close = exported.pages[1].keys["2,1"]
            assert (restored_close.kind, restored_close.value) == ("close_app", "")
            assert restored_close.settings == {**windows_close, "elgato_close": True, "app_name": "editor"}
            assert mixing.keys["2,1"].value == APP_ID
            assert exported.pages[1].keys["0,1"].plugin_source == owner
            assert exported.pages[1].keys["0,1"].settings == {"sound": "tap"}
            assert exported.pages[1].keys["1,0"].value == exported.pages[2].id
            assert exported.pages[2].parent == exported.pages[1].id
            assert exported.pages[2].keys["0,0"].kind == "back"
            assert exported.pages[2].keys["1,0"].value == "Keep this folder action"
            keypad_enter = exported.pages[2].keys["0,1"]
            assert (keypad_enter.kind, keypad_enter.value) == ("hotkey", "KP_Enter")
            keypad_record = keypad_enter.settings["Hotkeys"][0]
            assert keypad_record["QTKeyCode"] == 0x01000005 and keypad_record["KeyModifiers"] == 0x4000
            assert exported.pinned.keys["2,0"].kind == "mute"
            assert "1,0" not in exported.page.keys
            assert exported.source_model == "20GAI9901" and win.editor_layout.name == "Stream Deck Mini"
            assert win.editor_layout.dials == 0
            win.preview_picker.set_selected(win.preview_choices.index("Stream Deck MK.2"))
            assert win.editor_layout.name == "Stream Deck MK.2"
            assert Store(path).load().profile.preview_model == "Stream Deck MK.2"

            neo_file = directory / "neo.streamDeckProfile"
            with zipfile.ZipFile(neo_file, "w") as archive:
                archive.writestr("source.sdProfile/manifest.json", json.dumps({
                    "Name": "Neo preview fixture", "Device": {"Model": "20GBJ9901"},
                    "Controllers": [
                        {"Type": "Neo", "Actions": {"1,0": {"UUID": "com.elgato.streamdeck.system.digitaltime"}}},
                        {"Type": "Keypad", "Actions": {"0,0": {
                            "UUID": "com.elgato.worldclock.action",
                            "Settings": {"locations": ["America/New_York"], "$timezone": "America/New_York", "hour12": True},
                        }}},
                    ],
                }))
            review_elgato_import(win, neo_file).response(Gtk.ResponseType.OK)
            neo = win.profile
            assert win.editor_layout.infobar and win.editor_layout.dials == 0
            assert win.preview_picker.get_selected() == 0
            assert win.clock_widgets, "The imported World Clock did not render as a native clock"
            clock, face, caption, _ = win.clock_widgets[0]
            win.refresh_clock_widgets(datetime(2026, 7, 4, 17, 15, tzinfo=UTC))
            assert clock is neo.page.keys["0,0"] and clock.kind == "clock"
            assert face.get_text() == "1:15 PM" and caption.get_text() == "New York"
            win.open_control_panel()
            panel = win.panel
            panel.sync()
            assert panel.layout.infobar and panel.infobar is not None
            assert ("touch_point", 0) in panel.buttons
            win.choose_profile(exported)
            panel.sync()
            assert panel.layout.name == "Stream Deck MK.2" and panel.infobar is None
            win.preview_picker.set_selected(0)
            assert win.editor_layout.name == "Stream Deck Mini"
            panel.close()

            win.choose_profile(original)
            win.workspace.profiles.remove(profile)
            win.workspace.profiles.remove(exported)
            win.workspace.profiles.remove(neo)
            win.save()
            win.refresh()

        def check_profile_bundle(win):
            original = win.profile
            studio, live = Profile("Bundle studio"), Profile("Bundle live")
            show = Page("Running order")
            live.pages.append(show)
            studio.page.keys["0,0"] = Binding("switch_profile", "Start show", live.id,
                                               settings={"target_page": show.id})
            win.workspace.profiles.extend([studio, live])
            win.choose_profile(studio)
            output = directory / "shared.streamlux-profiles"

            menu = next(item for item in descendants(win.sidebar, Gtk.MenuButton)
                        if item.get_label() == "Export profiles")
            menu.popup()
            next(item for item in descendants(menu.get_popover(), Gtk.Button)
                 if item.get_label() == "Export Streamlux profiles").emit("clicked")
            selections = next(window for window in Gtk.Window.list_toplevels()
                              if window.get_title() == "Export Streamlux profiles")
            next(item for item in descendants(selections, Gtk.CheckButton)
                 if item.get_label() == "Include destinations linked by Switch profile").set_active(True)
            selections.response(Gtk.ResponseType.OK)
            review = next(window for window in Gtk.Window.list_toplevels()
                          if window.get_title() == "Review Streamlux export")
            buffer = next(descendants(review, Gtk.TextView)).get_buffer()
            assert "Bundle live" in buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
            with patch.object(win, "pick_file", side_effect=lambda _title, _patterns, write, **_: write(output)):
                review.response(Gtk.ResponseType.OK)
            win.choose_profile(original)
            win.import_file(output)
            review = next(window for window in Gtk.Window.list_toplevels()
                          if window.get_title() == "Review Streamlux import")
            review.response(Gtk.ResponseType.OK)
            assert win.profile is original
            copies = win.workspace.profiles[-2:]
            assert [profile.name for profile in copies] == ["Bundle studio (2)", "Bundle live (2)"]
            win.choose_profile(copies[0])
            win.test_action("keys", "0,0", win.page.keys["0,0"])
            assert win.profile is copies[1] and win.page.name == "Running order"
            win.choose_profile(original)
            win.change_history(True)
            assert all(profile.id not in {copy.id for copy in copies} for profile in win.workspace.profiles)
            win.workspace.profiles[:] = [profile for profile in win.workspace.profiles if profile.id not in {studio.id, live.id}]
            win.save()
            win.refresh()

        def check_corsair_preview(win):
            original = win.profile
            brightness = win.workspace.brightness
            source = directory / "nightsword.streamDeckProfile"
            model = "CORSAIR_ANCIENT_MICE"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("source.sdProfile/manifest.json", json.dumps({
                    "Name": "Mouse buttons", "Device": {"Model": model}, "Actions": {
                        "0,7": {"UUID": ELGATO_BRIGHTNESS, "Settings": {"actionIdx": 5}},
                    },
                }))
            review_elgato_import(win, source).response(Gtk.ResponseType.OK)
            imported = win.profile
            layout = win.editor_layout
            assert layout.name == "Nightsword v2 Wireless SD" and (layout.columns, layout.rows) == (1, 1)
            assert win.selection == ("keys", "0,7")
            win.open_control_panel()
            panel = win.panel
            panel.sync()
            assert set(panel.buttons) == {("keys", 0)}
            panel.buttons["keys", 0].emit("clicked")
            assert win.workspace.brightness == 25
            panel.close()
            win.brightness.set_value(brightness)

            output = directory / "mouse-export.streamDeckProfile"
            win.export_profile()
            dialog = next(window for window in Gtk.Window.list_toplevels()
                          if window.get_title() == "Export Elgato profile")
            picker = next(descendants(dialog, Gtk.DropDown))
            assert picker.get_selected_item().get_string() == layout.name
            with patch.object(win, "pick_file", side_effect=lambda _title, _patterns, write, **_: write(output)):
                dialog.response(Gtk.ResponseType.OK)
            recovered, = read_profiles(output)
            assert recovered.source_model == model and set(recovered.page.keys) == {"0,7"}
            assert recovered.page.keys["0,7"].value == "25"
            win.choose_profile(original)
            win.workspace.profiles.remove(imported)
            win.save()
            win.refresh()

        def check_windows_profile_fit(win):
            original = win.profile
            brightness = win.workspace.brightness
            profile = Profile("Wide layout", preview_model="Stream Deck +")
            profile.page.keys = {
                f"{x},{y}": Binding("paste_text", value=f"Keep {x},{y}") for y in range(2) for x in range(4)
            }
            profile.page.keys["4,1"] = Binding("set_brightness", value="25")
            profile.page.dials = {f"{index}:press": Binding("set_brightness", value="50") for index in range(4)}
            profile.page.dials["3:press"] = Binding("set_brightness", value="75")
            folder = Page("Utilities", parent=profile.page.id, keys={
                "1,0": Binding("set_brightness", value="50"),
            })
            dial_folder = Page("Dial cues", parent=profile.page.id, keys={
                "1,0": Binding("set_brightness", value="100"),
            })
            profile.pages.extend((folder, dial_folder))
            profile.page.keys["4,0"] = Binding("page", "Utilities", folder.id)
            profile.page.dials["4:press"] = Binding("page", "Dial cues", dial_folder.id)
            profile.page.dials["5:press"] = Binding("command", "Linux cue", "true")
            win.workspace.profiles.append(profile)
            win.choose_profile(profile)

            def open_fitted_review():
                win.export_profile()
                settings = next(window for window in Gtk.Window.list_toplevels()
                                if window.get_title() == "Export Elgato profile")
                assert next(descendants(settings, Gtk.DropDown)).get_selected_item().get_string() == "Stream Deck +"
                fit = next(descendants(settings, Gtk.CheckButton))
                assert fit.get_label() == "Fit extra keys and dials to the target deck" and not fit.get_active()
                fit.set_active(True)
                settings.response(Gtk.ResponseType.OK)
                review = next(window for window in Gtk.Window.list_toplevels()
                              if window.get_title() == "Review profile export")
                buffer = next(descendants(review, Gtk.TextView)).get_buffer()
                return review, buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

            review, details = open_fitted_review()
            assert "Key 4,0 moves to key 2,1." in details, details
            assert "Key 4,1 moves to Home · More 1 · Key 3,0." in details, details
            assert "Key 3,1 opens Home · More 1." in details
            assert "Dial 4 moves to Home · More 1 · Dial 1." in details, details
            assert "Dial 5 moves to dial 4." in details, details
            assert "Dial 6. Linux cue cannot be represented in a Windows action share" in details, details
            assert "Export compatible controls" in [button.get_label() for button in descendants(review, Gtk.Button)]
            output = directory / "fitted-profile.streamDeckProfile"
            with patch.object(win, "pick_file", side_effect=lambda _title, _patterns, write, **_: write(output)):
                review.response(Gtk.ResponseType.OK)
            assert len(profile.pages) == 3 and profile.page.keys["4,1"].value == "25"
            assert profile.page.keys["4,0"].value == folder.id
            assert profile.page.dial_binding(4, "press").value == dial_folder.id
            review_elgato_import(win, output).response(Gtk.ResponseType.OK)
            restored = win.profile
            win.open_control_panel()
            panel = win.panel
            panel.sync()
            panel.buttons["keys", 7].emit("clicked")
            assert win.page.name == "Home · More 1"
            panel.sync()
            panel.buttons["keys", 3].emit("clicked")
            assert win.workspace.brightness == 25
            win.on_hardware("dials", 0, "press", True)
            win.on_hardware("dials", 0, "press", False)
            assert win.workspace.brightness == 75
            panel.buttons["keys", 0].emit("clicked")
            assert win.page.name == "Home"
            panel.sync()
            panel.buttons["keys", 6].emit("clicked")
            assert win.page.name == "Utilities"
            panel.sync()
            panel.buttons["keys", 1].emit("clicked")
            assert win.workspace.brightness == 50
            panel.buttons["keys", 0].emit("clicked")
            win.on_hardware("dials", 3, "press", True)
            win.on_hardware("dials", 3, "press", False)
            assert win.page.name == "Dial cues"
            panel.sync()
            panel.buttons["keys", 1].emit("clicked")
            assert win.workspace.brightness == 100
            panel.close()
            win.brightness.set_value(brightness)

            win.choose_profile(profile)
            profile.page.keys["0,0"] = profile.page.keys.pop("4,0")
            review, details = open_fitted_review()
            assert "Key 4,1 moves to Utilities · Key 2,0." in details, details
            assert "Dial 4 moves to Utilities · Dial 1." in details, details
            assert "Dial 5 moves to dial 4." in details and "More" not in details, details
            review.response(Gtk.ResponseType.CANCEL)

            del profile.page.dials["4:press"]
            del profile.page.dials["5:press"]
            del profile.page.keys["4,1"]
            del profile.page.keys["3,1"]
            dial_folder.parent = folder.id
            folder.keys = {f"{x},{y}": Binding("set_brightness", value="50")
                           for y in range(2) for x in range(4) if (x, y) != (3, 1)}
            folder.keys["0,0"] = Binding("page", "Dial cues", dial_folder.id)
            folder.keys["4,2"] = Binding("set_brightness", value="75")
            profile.pinned.keys["4,2"] = Binding("set_brightness", value="25")
            review, details = open_fitted_review()
            assert "Pinned controls · Key 4,2 moves to key 3,1." in details, details
            assert "The override at key 4,2 moves to key 3,1." in details, details
            assert "Utilities · Key 0,0 moves to key 1,1." in details, details
            assert "Utilities · Key 2,1 opens Utilities · More 1." in details, details
            assert "Save profile" in [button.get_label() for button in descendants(review, Gtk.Button)]
            review.response(Gtk.ResponseType.CANCEL)
            win.choose_profile(original)
            win.workspace.profiles.remove(profile)
            win.workspace.profiles.remove(restored)
            win.save()
            win.refresh()

        def check_native_profile_fit(win):
            original_id = win.profile.id
            brightness = win.workspace.brightness
            source = Profile("Wide Linux profile", preview_model="Stream Deck +")
            source.page.keys = {
                f"{x},{y}": Binding("paste_text", value=f"Keep {x},{y}") for y in range(2) for x in range(4)
            }
            source.page.keys["4,1"] = Binding("set_brightness", value="25")
            source.page.keys["4,2"] = Binding("command", title="Linux command", value="true")
            source.page.dials = {f"{index}:press": Binding("set_brightness", value="61") for index in range(4)}
            source.page.dial_stacks["4"] = DialStack([
                {"cw": Binding("set_brightness", value="31")}, {"cw": Binding("set_brightness", value="42")},
            ], selected=1)
            win.workspace.profiles.append(source)
            win.choose_profile(source)

            def open_review():
                editor_button(win.sidebar, "Fit profile to deck").emit("clicked")
                settings = next(window for window in Gtk.Window.list_toplevels()
                                if window.get_title() == "Fit profile to deck")
                picker = next(descendants(settings, Gtk.DropDown))
                assert picker.get_selected_item().get_string() == "Stream Deck +"
                settings.response(Gtk.ResponseType.OK)
                return next(window for window in Gtk.Window.list_toplevels()
                            if window.get_title() == "Review fitted profile")

            open_review().response(Gtk.ResponseType.CANCEL)
            assert win.profile is source
            count = len(win.workspace.profiles)
            review = open_review()
            buffer = next(descendants(review, Gtk.TextView)).get_buffer()
            details = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
            assert "Key 4,1 moves to Home · More 1 · Key 2,0." in details, details
            assert "Dial 5 moves to Home · More 1 · Dial 1." in details, details
            editor_button(review, "Create fitted copy").emit("clicked")
            fitted_id = win.profile.id
            assert len(win.workspace.profiles) == count + 1 and fitted_id != source.id
            saved = Store(path).load()
            assert saved.profile.id == fitted_id
            assert next(item for item in saved.profiles if item.id == source.id) == source
            assert saved.profile.pages[1].keys["3,0"].kind == "command"
            assert saved.profile.pages[1].dial_stacks["0"] == source.page.dial_stacks["4"]
            win.change_history(True)
            assert win.profile.id == source.id and len(win.workspace.profiles) == count
            win.change_history(False)
            assert win.profile.id == fitted_id
            win.on_hardware("keys", 7, "press", True)
            win.on_hardware("keys", 7, "press", False)
            assert win.page.name == "Home · More 1"
            win.on_hardware("keys", 2, "press", True)
            win.on_hardware("keys", 2, "press", False)
            assert win.workspace.brightness == 25
            win.on_hardware("dials", 0, "turn", 1)
            assert win.workspace.brightness == 42
            win.on_hardware("keys", 0, "press", True)
            win.on_hardware("keys", 0, "press", False)
            assert win.page.name == "Home"
            win.brightness.set_value(brightness)
            win.choose_profile(next(item for item in win.workspace.profiles if item.id == original_id))
            win.workspace.profiles[:] = [item for item in win.workspace.profiles if item.id not in {source.id, fitted_id}]
            win.save()
            win.refresh()

        def check_custom_key_grid(win):
            original_id = win.profile.id
            brightness = win.workspace.brightness
            source = Profile("Custom grid fixture", preview_model="Stream Deck +")
            source.page.keys["0,0"] = Binding("set_brightness", value="55")
            source.page.dials["3:press"] = Binding("set_brightness", value="57")
            win.workspace.profiles.append(source)
            win.choose_profile(source)
            win.show_view("settings")

            def open_grid(rows, columns):
                editor_button(win.views, "Custom key grid…").emit("clicked")
                dialog = next(window for window in Gtk.Window.list_toplevels()
                              if window.get_title() == "Custom key grid")
                row, column = descendants(dialog, Gtk.SpinButton)
                row.set_value(rows)
                column.set_value(columns)
                return dialog

            open_grid(8, 8).response(Gtk.ResponseType.OK)
            assert source.preview_grid == Store(path).load().profile.preview_grid == PreviewGrid(8, 8)
            assert (win.editor_layout.rows, win.editor_layout.columns, win.editor_layout.dials) == (8, 8, 4)
            source.page.keys["7,7"] = Binding("set_brightness", value="63")
            win.refresh()
            win.open_control_panel()
            panel = win.panel
            panel.sync()
            assert len([key for group, key in panel.buttons if group == "keys"]) == 64
            panel.buttons[("keys", 63)].emit("clicked")
            assert win.workspace.brightness == 63
            panel.close()

            dialog = open_grid(1, 1)
            dialog.response(Gtk.ResponseType.OK)
            assert dialog.get_visible() and win.profile is source
            assert any("stays outside the selected grid" in label.get_text() for label in descendants(dialog, Gtk.Label))
            dialog.response(Gtk.ResponseType.CANCEL)
            open_grid(2, 3).response(Gtk.ResponseType.OK)
            review = next(window for window in Gtk.Window.list_toplevels()
                          if window.get_title() == "Review fitted profile")
            assert win.profile is source and source.preview_grid == PreviewGrid(8, 8)
            editor_button(review, "Create fitted copy").emit("clicked")
            fitted = win.profile
            assert fitted.id != source.id and fitted.preview_grid == PreviewGrid(2, 3)
            assert fitted.page.keys["1,0"].value == "63" and source.page.keys["7,7"].value == "63"
            assert fitted.page.dials["3:press"] == source.page.dials["3:press"]
            assert (win.editor_layout.rows, win.editor_layout.columns) == (2, 3)
            open_grid(2, 3).response(Gtk.ResponseType.REJECT)
            assert fitted.preview_grid is None and win.editor_layout.columns == 4
            win.change_history(True)
            assert win.profile.preview_grid == PreviewGrid(2, 3)

            win.brightness.set_value(brightness)
            win.choose_profile(next(item for item in win.workspace.profiles if item.id == original_id))
            win.workspace.profiles[:] = [item for item in win.workspace.profiles if item.id not in {source.id, fitted.id}]
            win.show_view("deck")
            win.save()
            win.refresh()
            print("Custom key grid saved an 8 × 8 preview, ran its last key, and reviewed a smaller copy with dials")

        def check_page_icons(win):
            original_id = win.profile.id
            vector = ('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="24">'
                      '<circle cx="16" cy="12" r="10" fill="#40cfff"/></svg>')
            source = directory / "page-art.streamDeckProfile"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("source.sdProfile/manifest.json", json.dumps({
                    "Name": "Page artwork", "Icon": "Images/page.svg", "Actions": {},
                }))
                archive.writestr("source.sdProfile/Images/page.svg", vector)
            before = win.workspace.to_data()
            files = set(win.store.images.glob("*"))
            review_elgato_import(win, source).response(Gtk.ResponseType.CANCEL)
            assert before == win.workspace.to_data() and files == set(win.store.images.glob("*"))
            review = review_elgato_import(win, source)
            source.unlink()
            editor_button(review, "Add profiles").emit("clicked")
            profile_id, imported = win.profile.id, win.page.icon
            assert imported and (win.store.images / imported).is_file()
            assert next(descendants(win.pages, Gtk.Image)).get_paintable() is not None

            def open_settings():
                win.rename_button.emit("clicked")
                return next(window for window in Gtk.Window.list_toplevels()
                            if window.get_title() == "Edit profile and page")

            settings = open_settings()
            editor_button(settings, "Remove icon").emit("clicked")
            settings.response(Gtk.ResponseType.CANCEL)
            assert win.page.icon == imported
            settings = open_settings()
            editor_button(settings, "Remove icon").emit("clicked")
            settings.response(Gtk.ResponseType.OK)
            assert win.page.icon == "" and not list(descendants(win.pages, Gtk.Image))
            win.change_history(True)
            assert win.page.icon == imported and next(descendants(win.pages, Gtk.Image)).get_paintable() is not None

            selected = directory / "replacement.svg"
            selected.write_text(vector.replace("#40cfff", "#ed4080"))
            settings = open_settings()

            def choose(title, patterns, action, **kwargs):
                assert title == "Choose a page icon" and "*.svg" in patterns and kwargs["parent"] is settings
                action(selected)

            with patch.object(win, "pick_file", side_effect=choose):
                editor_button(settings, "Choose icon").emit("clicked")
            settings.response(Gtk.ResponseType.OK)
            updated = Store(path).load().profile.page.icon
            assert updated and updated != imported
            output = directory / "updated-page.streamDeckProfile"
            with patch.object(win, "pick_file", side_effect=lambda _title, _patterns, write, **_: write(output)):
                win.export_profile()
                target = next(window for window in Gtk.Window.list_toplevels()
                              if window.get_title() == "Export Elgato profile")
                target.response(Gtk.ResponseType.OK)
            recovered, = read_profiles(output, win.store.images)
            assert recovered.page.icon == updated
            win.choose_profile(next(item for item in win.workspace.profiles if item.id == original_id))
            win.workspace.profiles[:] = [item for item in win.workspace.profiles if item.id != profile_id]
            win.save()
            win.refresh()

        def assign_application(win):
            win.pick("keys", "3,1")
            choices = next(descendants(win.editor, Gtk.DropDown))
            models = choices.get_model()
            kinds = [models.get_string(index) for index in range(models.get_n_items())]
            choices.set_selected(kinds.index("Launch application"))
            field = next(descendants(win.editor, ApplicationField))
            assert field.get_visible()
            field.emit("clicked")
            chooser = next(window for window in Gtk.Window.list_toplevels()
                           if isinstance(window, ApplicationChooser))
            chooser.search.set_text("graphfruit browser")
            matches = [row.application.get_id() for row in chooser.rows if chooser.matches(row)]
            assert matches == [APP_ID], matches
            chooser.search.emit("activate")
            assert field.get_label() == "Acceptance Browser"
            next(descendants(win.editor, Gtk.Entry)).set_text("")
            next(item for item in descendants(win.editor, Gtk.Button)
                 if item.get_label() == "Save binding").emit("clicked")
            saved = Store(path).load().profile.page.keys["3,1"]
            assert (saved.kind, saved.value, saved.title) == ("app", APP_ID, "Acceptance Browser")
            win.on_hardware("keys", 7, "press", True)

        def editor_button(parent, title):
            return next(item for item in descendants(parent, Gtk.Button) if item.get_label() == title)

        def open_profile_setup(win):
            editor_button(win.sidebar, "Review profile setup").emit("clicked")
            dialog = next(window for window in Gtk.Window.list_toplevels()
                          if window.get_title() == "Review profile setup")
            entries = {}
            for item in descendants(dialog, Gtk.Button):
                row = item.get_child()
                if isinstance(row, Gtk.Box):
                    entries[row.get_first_child().get_text()] = item
            return dialog, entries

        def check_profile_setup(win):
            original = win.profile
            home, settings = Page("Home"), Page("Settings")
            profile = Profile("Setup checklist fixture", pages=[home, settings])
            profile.pinned_keys.update({"0,0": Binding("app", "Pinned Launch Cue"), "1,0": Binding("file")})
            home.keys.update({"0,0": Binding("mute"), "1,0": Binding("mute")})
            settings.keys["1,0"] = Binding("back")
            settings.infobar = Binding("plugin", "Missing Infobar", "test.streamlux.missing-infobar")
            settings.dial_stacks["1"] = DialStack([
                {"press": Binding("mute")},
                {"press": Binding("sequence_switch", steps=[
                    Binding("sequence", steps=[Binding("mute")]),
                    Binding("sequence", steps=[Binding("delay", value="10"), Binding("file", "Archive Playback Cue")]),
                ])},
            ])
            win.workspace.profiles.append(profile)
            win.choose_profile(profile)
            _, entries = open_profile_setup(win)
            assert not entries["Pinned controls · Key 1,0"].get_sensitive()
            entries["Pinned controls · Key 0,0"].emit("clicked")
            assert win.page is settings and win.selection == ("keys", "0,0")
            source, address = win.binding_target()
            assert source is profile.pinned_keys and address == "0,0"

            _, entries = open_profile_setup(win)
            location = "Settings · Dial 2 · Layer 2 · Press · State 2 · Step 2"
            entries[location].emit("clicked")
            editor = next(window for window in Gtk.Window.list_toplevels()
                          if window.get_title() == "Edit second sequence")
            focus = editor.get_focus()
            target = editor.fields[1][2]
            assert focus is target or focus.get_ancestor(Gtk.DropDown) is target
            assert win.selection == ("dials", "1:press")
            assert settings.dial_stacks["1"].selected == 0
            assert win.editing_layer(settings.dial_stacks["1"]) == 1
            editor.response(Gtk.ResponseType.CANCEL)
            _, entries = open_profile_setup(win)
            entries["Settings · Infobar"].emit("clicked")
            editor = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Neo Infobar")
            editor.response(Gtk.ResponseType.CANCEL)
            win.choose_profile(original)

            def search(query):
                assert win.activate_action("win.search", None)
                finder = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Search workspace")
                finder.search.set_text(query)
                return finder

            finder = search("setup checklist home")
            assert finder.matches[0].page is home and finder.matches[0].control is None
            assert finder.selection.get_selected() == 0 and len(finder.matches) > 1
            assert finder.navigate_results(None, Gdk.KEY_Down, 0, 0)
            assert finder.selection.get_selected() == 1
            assert finder.navigate_results(None, Gdk.KEY_Up, 0, 0)
            finder.search.emit("activate")
            assert win.profile is profile and win.page is home
            finder = search("pinned launch cue")
            assert [result.title for result in finder.matches] == ["Pinned Launch Cue"]
            finder.search.emit("activate")
            assert win.page is settings and win.binding_target()[0] is profile.pinned_keys

            finder = search("archive playback cue")
            assert len(finder.matches) == 1 and "Layer 2 · Press · State 2 · Step 2" in finder.matches[0].description
            finder.results.emit("activate", 0)
            editor = next(window for window in Gtk.Window.list_toplevels()
                          if window.get_title() == "Edit second sequence")
            assert win.selection == ("dials", "1:press") and win.editing_layer(settings.dial_stacks["1"]) == 1
            assert settings.dial_stacks["1"].selected == 0
            target = editor.fields[1][2]
            focus = editor.get_focus()
            assert focus is target or focus.get_ancestor(Gtk.DropDown) is target
            editor.response(Gtk.ResponseType.CANCEL)

            finder = search("missing infobar")
            assert len(finder.matches) == 1 and finder.matches[0].control.group == "infobar"
            finder.search.emit("activate")
            editor = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Neo Infobar")
            editor.response(Gtk.ResponseType.CANCEL)
            finder = search("no matching fixture assignment")
            assert not finder.matches and finder.empty.get_visible()
            assert finder.navigate_results(None, Gdk.KEY_Escape, 0, 0)

            home_tools, settings_tools = Page("Tools", parent=home.id), Page("Tools", parent=settings.id)
            home_output = Page("Output", parent=home_tools.id, keys={"0,0": Binding("hotkey", "Start capture", "Ctrl+F9")})
            settings_output = Page("Output", parent=settings_tools.id, keys={
                "0,0": Binding("hotkey", "Start capture", "Ctrl+F10"),
                "1,0": Binding("hotkey_switch", steps=[
                    Binding("hotkey", "Lower gain", "Ctrl+F11"), Binding("hotkey", "Raise gain", "Ctrl+Shift+F11"),
                ]),
            })
            profile.pages.extend((home_tools, settings_tools, home_output, settings_output))
            finder = search("start capture")
            assert [result.description for result in finder.matches] == [
                f"{profile.name} / Home / Tools / Output · Key 0,0 · Ctrl+F9",
                f"{profile.name} / Settings / Tools / Output · Key 0,0 · Ctrl+F10",
            ]
            finder.close()
            finder = search("settings tools output")
            page_hit, = [result for result in finder.matches if result.control is None and result.title == "Output"]
            assert page_hit.page is settings_output and page_hit.description.endswith("Settings / Tools")
            finder.close()
            finder = search("settings output start capture")
            assert [result.page.id for result in finder.matches] == [settings_output.id]
            finder.search.emit("activate")
            assert win.page is settings_output and win.selection == ("keys", "0,0")
            finder = search("ctrl+shift+f11")
            assert [result.title for result in finder.matches] == ["Raise gain"]
            finder.search.emit("activate")
            assert win.selection == ("keys", "1,0")
            focus = win.get_focus()
            focused_entry = focus if isinstance(focus, Gtk.Entry) else focus.get_ancestor(Gtk.Entry)
            assert focused_entry.get_text() == "Ctrl+Shift+F11"

            win.choose_profile(original)
            win.workspace.profiles.remove(profile)
            win.save()
            win.refresh()

        def check_action_sharing(win):
            from gi.repository import Gio

            share = directory / "playback.streamlux-action"

            def choose(title, patterns, action, **_):
                assert title in {"Export action", "Import action"}
                assert "*.streamlux-action" in patterns
                action(share)

            def share_menu(label):
                menu = next(item for item in descendants(win.editor, Gtk.MenuButton)
                            if item.get_label() == "Share action")
                editor_button(menu.get_popover(), label).emit("clicked")

            def drop_share(file):
                key = next(item for item in descendants(win.console, Gtk.Button)
                           if (item.get_tooltip_text() or "").startswith("Key 6 ·"))
                drop = next(controller for controller in key.observe_controllers()
                            if isinstance(controller, Gtk.DropTarget) and Gdk.FileList.__gtype__ in controller.get_gtypes())
                assert drop.emit("drop", Gdk.FileList.new_from_list([Gio.File.new_for_path(str(file))]), 0.0, 0.0)

            win.pick("keys", "0,0")
            with patch.object(win, "pick_file", side_effect=choose):
                share_menu("Export action")
                assert share.is_file()
                win.pick("dials", "1:press")
                share_menu("Import action")
                assert win.activity[-1] == ("Action import failed. This share belongs on a key", True)
                win.pick("keys", "1,1")
                share_menu("Import action")
            assert win.page.keys["1,1"].title == "Playback"
            win.change_history(True)
            assert win.page.keys["1,1"].title == "Elgato SDK"

            windows = directory / "playback.streamDeckAction"

            def choose_windows(title, patterns, action, **_):
                assert title == "Export for Elgato on Windows"
                assert patterns == ["*.streamDeckAction"]
                action(windows)

            win.pick("keys", "0,0")
            with patch.object(win, "pick_file", side_effect=choose_windows):
                share_menu("Export for Elgato on Windows")
            with zipfile.ZipFile(windows) as package:
                assert json.loads(package.read("package.json"))["OSType"] == "Windows"
            drop_share(windows)
            assert Store(path).load().profile.page.keys["1,1"].kind == "play"
            win.change_history(True)

            playback = win.page.keys["0,0"]
            win.page.keys["0,0"] = Binding("window_layout", "Right half", "right")
            win.pick("keys", "0,0")
            windows = directory / "window.streamDeckAction"
            with patch.object(win, "pick_file", side_effect=choose_windows):
                share_menu("Export for Elgato on Windows")
            with zipfile.ZipFile(windows) as package:
                manifests = [json.loads(package.read(member)) for member in package.namelist()
                             if "/Profiles/" in member and member.endswith("/manifest.json")]
                actions = [item["Actions"]["0,0"] for manifest in manifests for item in manifest["Controllers"]
                           if item["Type"] == "Keypad" and item["Actions"]]
                assert [action["Settings"] for action in actions] == [{"configuredBounds": "rightHalf"}]
            win.page.keys["0,0"] = playback

            drop_share(share)
            assert Store(path).load().profile.page.keys["1,1"].title == "Playback"
            win.change_history(True)
            assert win.page.keys["1,1"].title == "Elgato SDK"

            original = win.profile
            mixer = Profile("Windows volume setup", preview_model="Stream Deck +")
            for mode in ("cw", "ccw"):
                mixer.page.dials[f"0:{mode}"] = Binding("volume", value="9")
            mixer.page.dials["0:press"] = Binding("audio_device", "Preset 45", "45", settings={
                "audio_kind": "output", "audio_target": "", "audio_operation": "set",
            })
            win.workspace.profiles.append(mixer)
            win.choose_profile(mixer)

            def window(title):
                return next(item for item in Gtk.Window.list_toplevels() if item.get_title() == title)

            def check_setup(title):
                review = window(title)
                details = next(descendants(review, Gtk.TextView)).get_buffer()
                content = details.get_text(details.get_start_iter(), details.get_end_iter(), True)
                assert content.count("Install or update Volume Controller") == 1, content
                assert "Version in this export · 2.0.3.187" in content
                return review

            win.export_profile()
            window("Export Elgato profile").response(Gtk.ResponseType.OK)
            check_setup("Review profile export").response(Gtk.ResponseType.CANCEL)
            win.choose_elgato_backup()
            window("Export Elgato backup").response(Gtk.ResponseType.OK)
            check_setup("Review Elgato backup").response(Gtk.ResponseType.CANCEL)

            win.pick("dials", "0:press")
            windows = directory / "volume.streamDeckAction"
            with patch.object(win, "pick_file", side_effect=choose_windows):
                share_menu("Export for Elgato on Windows")
                assert not windows.exists()
                check_setup("Review Elgato action").response(Gtk.ResponseType.OK)
            with zipfile.ZipFile(windows) as package:
                requirements = json.loads(package.read("package.json"))["RequiredPlugins"]
                assert requirements.count("com.elgato.volume-controller") == 1
            win.choose_profile(original)
            win.workspace.profiles.remove(mixer)
            win.save()
            win.refresh()
            print(f"{args.desktop}: reviewed the Volume Controller requirement before saving Windows exports")

        def check_original(parent, target):
            assert any(entry.get_visible() and not entry.get_editable() and entry.get_text() == target
                       for entry in descendants(parent, Gtk.Entry))

        def reassign_imported_obs_target(win):
            previous = win.profile
            source = directory / "legacy-obs.streamDeckProfile"
            action = "com.elgato.streamdeck.obs.scene"
            settings = {"sceneId": "foreign-scene"}
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("source.sdProfile/manifest.json", json.dumps({
                    "Name": "Legacy OBS", "Actions": {"0,0": {"UUID": action, "Settings": settings,
                                                             "State": 1, "States": [{}, {}]}},
                }))
            review_elgato_import(win, source).response(Gtk.ResponseType.OK)
            _, entries = open_profile_setup(win)
            next(iter(entries.values())).emit("clicked")
            def obs_scene_list(operation, *, callback):
                assert operation == "GetSceneList"
                callback({"scenes": [{"sceneName": "Linux scene"}]}, None)

            with patch.object(win, "request_obs", side_effect=obs_scene_list):
                editor_button(win.editor, "Choose OBS scene").emit("clicked")
            chooser = next(dialog for dialog in Gtk.Window.list_toplevels()
                           if dialog.get_title() == "Choose OBS scene")
            chooser.response(Gtk.ResponseType.OK)
            editor_button(win.editor, "Save binding").emit("clicked")
            saved = Store(path).load().profile
            assert saved.page.keys["0,0"].value == "Linux scene"
            plan = prepare_elgato_profile(Store(path), saved, "Stream Deck MK.2")
            assert plan.omissions == []
            output = directory / "legacy-obs-reexport.streamDeckProfile"
            plan.save(output)
            reimported, = read_profiles(output)
            key = reimported.page.keys["0,0"]
            assert key.settings == {"elgato_obs": {"action": action, "settings": settings}}
            assert key.plugin_initial_state == 1
            win.choose_profile(previous)

        def reassign_imported_targets(win):
            _, entries = open_profile_setup(win)
            entries["Entry · Key 3,0"].emit("clicked")
            assert win.selection == ("keys", "3,0")
            check_original(win.editor, FOREIGN_APP)
            assert not editor_button(win.editor, "Run action").get_sensitive()
            app_field = next(descendants(win.editor, ApplicationField))
            app_field.emit("clicked")
            chooser = next(window for window in Gtk.Window.list_toplevels()
                           if isinstance(window, ApplicationChooser))
            assert chooser.search.get_text() == "Acceptance Browser"
            chooser.search.emit("activate")
            editor_button(win.editor, "Save binding").emit("clicked")
            app_binding = Store(path).load().profile.page.keys["3,0"]
            assert app_binding.value == APP_ID and app_binding.settings["path"] == FOREIGN_APP
            win.on_hardware("keys", 3, "press", True)

            _, entries = open_profile_setup(win)
            assert "Entry · Key 3,0" not in entries
            entries["Entry · Key 0,1"].emit("clicked")
            check_original(win.editor, FOREIGN_FOLDER)
            assert not editor_button(win.editor, "Run action").get_sensitive()

            def choose_folder(_, patterns, selected, *, folders, parent):
                assert folders and not patterns and parent is win
                selected(local_folder)

            with patch.object(win, "pick_file", side_effect=choose_folder):
                editor_button(win.editor, "Choose folder").emit("clicked")
            editor_button(win.editor, "Save binding").emit("clicked")
            folder_binding = Store(path).load().profile.page.keys["0,1"]
            assert folder_binding.value == str(local_folder) and folder_binding.settings["path"] == FOREIGN_FOLDER
            win.on_hardware("keys", 4, "press", True)

            _, entries = open_profile_setup(win)
            assert "Entry · Key 0,1" not in entries
            entries["Entry · Key 1,1 · Step 1"].emit("clicked")
            editor = next(window for window in Gtk.Window.list_toplevels()
                          if window.get_title() == "Edit action sequence")
            check_original(editor.get_content_area(), FOREIGN_FILE)

            def choose_file(_, patterns, selected, *, folders, parent):
                assert not folders and not patterns and parent is editor
                selected(local_file)

            with patch.object(win, "pick_file", side_effect=choose_file):
                editor_button(editor.get_content_area(), "Choose file").emit("clicked")
            editor.response(Gtk.ResponseType.OK)
            editor_button(win.editor, "Save binding").emit("clicked")
            file_binding = Store(path).load().profile.page.keys["1,1"].steps[0]
            assert file_binding.value == str(local_file) and file_binding.settings["path"] == FOREIGN_FILE
            review, entries = open_profile_setup(win)
            assert set(entries) == {"Mix · Key 1,0 · Step 3"}
            review.response(Gtk.ResponseType.CLOSE)
            win.on_hardware("keys", 5, "press", True)

        def assign_switch(win):
            win.pick("dials", "3:press")
            for choices in descendants(win.editor, Gtk.DropDown):
                models = choices.get_model()
                kinds = [models.get_string(index) for index in range(models.get_n_items())]
                if "Keyboard shortcut switch" in kinds:
                    choices.set_selected(kinds.index("Keyboard shortcut switch"))
                    break
            else:
                raise AssertionError("Keyboard shortcut switch is missing from the dial editor")
            next(item for item in descendants(win.editor, Gtk.Expander)
                 if item.get_label() == "Shortcut titles and images").set_expanded(True)
            entries = {item.get_placeholder_text(): item for item in descendants(win.editor, Gtk.Entry)
                       if item.get_visible()}
            entries["Ctrl+Shift+S"].set_text("F7")
            entries["Ctrl+Shift+R"].set_text("undefined-shortcut")
            editor_button(win.editor, "Save binding").emit("clicked")
            assert "3:press" not in win.page.dials
            entries["Ctrl+Shift+R"].set_text("F8")
            entries["Use shortcut as title"].set_text("Second shortcut title")
            editor_button(win.editor, "Save binding").emit("clicked")
            binding = Store(path).load().profile.page.dials["3:press"]
            assert binding.kind == "hotkey_switch" and switch_next(binding) == 0
            assert [face.value for face in binding.steps] == ["F7", "F8"]
            assert binding.steps[1].title == "Second shortcut title"

        def finish_shortcut():
            win = app.window
            win.pick("keys", "2,0")
            choices = next(descendants(win.editor, Gtk.DropDown))
            models = choices.get_model()
            kinds = [models.get_string(index) for index in range(models.get_n_items())]
            choices.set_selected(kinds.index("Keyboard shortcut"))
            entry = next(item for item in descendants(win.editor, Gtk.Entry)
                         if item.get_placeholder_text() == "Ctrl+Shift+S")
            entry.set_text("Ctrl+NoSuchKey")
            save = next(item for item in descendants(win.editor, Gtk.Button) if item.get_label() == "Save binding")
            save.emit("clicked")
            assert "2,0" not in win.page.keys
            entry.set_text("Ctrl+Shift+S")
            save.emit("clicked")
            saved = Store(path).load().profile.page.keys["2,0"]
            assert (saved.kind, saved.value) == ("hotkey", "Ctrl+Shift+S")
            win.pick("keys", "2,0")
            entry = next(item for item in descendants(win.editor, Gtk.Entry)
                         if item.get_placeholder_text() == "Ctrl+Shift+S")
            editor_button(win.editor, "Record shortcut").emit("clicked")
            recorder = next(window for window in Gtk.Window.list_toplevels()
                            if window.get_title() == "Record shortcut")
            controllers = recorder.observe_controllers()
            keys = next(controller for controller in controllers if isinstance(controller, Gtk.EventControllerKey)
                        and controller.get_propagation_phase() == Gtk.PropagationPhase.CAPTURE)
            keys.emit("key-pressed", Gdk.KEY_Control_R, 105, Gdk.ModifierType(0))
            keys.emit("key-pressed", Gdk.KEY_Shift_R, 62, Gdk.ModifierType.CONTROL_MASK)
            keys.emit("key-released", Gdk.KEY_Shift_R, 62,
                      Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK)
            assert entry.get_text() == "RightCtrl+RightShift"
            editor_button(win.editor, "Save binding").emit("clicked")
            saved = Store(path).load().profile.page.keys
            assert saved["2,0"].value == "RightCtrl+RightShift"
            assert (saved["2,1"].kind, saved["2,1"].value) == ("hotkey", "KP_Divide")
            assign_switch(win)
            if args.desktop == "wayland":
                assert win.shortcut_access.get_text() == "Desktop input control is off"
                win.on_hardware("keys", 2, "press", True)
                assert win.activity[-1] == (
                    "Allow keyboard control in Streamlux Settings before running a shortcut", True)
                win.on_hardware("dials", 3, "press", True)
                assert switch_next(win.page.dials["3:press"]) == 0
                assert win.activity[-1] == (
                    "Allow keyboard control in Streamlux Settings before running a shortcut", True)
                first, second, third = (SimpleNamespace(callback=None) for _ in range(3))
                with patch.object(win.keyboard, "send", side_effect=[first, second, third]) as send:
                    win.on_hardware("dials", 3, "press", True)
                    win.on_hardware("dials", 3, "press", True)
                    assert send.call_count == 1 and switch_next(win.page.dials["3:press"]) == 0
                    first.callback(None)
                    send.assert_called_with("F8", 1)
                    assert switch_next(Store(path).load().profile.page.dials["3:press"]) == 1
                    second.callback("Test delivery failed")
                    assert switch_next(win.page.dials["3:press"]) == 1
                    win.on_hardware("dials", 3, "press", True)
                    send.assert_called_with("F8", 1)
                    third.callback(None)
                    assert switch_next(Store(path).load().profile.page.dials["3:press"]) == 0
                complete.add("queue shortcut switch input and preserve its state on failure")
                complete.add("save shortcut and require Wayland permission")
                app.close_application()
                return

            # With no window manager, set X11 focus explicitly to the test recipient.
            import gi

            gi.require_version("GdkX11", "4.0")
            from gi.repository import GdkX11

            recipient = Gtk.Window(application=app, title="Shortcut recipient")
            events, released = [], []
            keys = Gtk.EventControllerKey()
            keys.connect("key-pressed", lambda _, key, _code, state: events.append((key, state)) or True)
            keys.connect("key-released", lambda _, key, _code, _state: released.append(key))
            recipient.add_controller(keys)
            recipient.present()

            def send():
                x11 = ctypes.CDLL("libX11.so.6")
                pointer = ctypes.c_void_p
                x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
                x11.XOpenDisplay.restype = pointer
                x11.XSetInputFocus.argtypes = [pointer, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
                x11.XSync.argtypes = [pointer, ctypes.c_int]
                x11.XCloseDisplay.argtypes = [pointer]
                display = x11.XOpenDisplay(None)
                try:
                    surface = recipient.get_surface()
                    x11.XSetInputFocus(display, GdkX11.X11Surface.get_xid(surface), 1, 0)
                    x11.XSync(display, 0)
                    win.keyboard.send("Ctrl+Shift+S", 1)
                    win.on_hardware("keys", 2, "press", True)
                    win.on_hardware("keys", 6, "press", True)
                    win.on_hardware("dials", 3, "press", True)
                    assert switch_next(Store(path).load().profile.page.dials["3:press"]) == 1
                    win.on_hardware("dials", 3, "press", False)
                    win.on_hardware("dials", 3, "press", True)
                    assert switch_next(Store(path).load().profile.page.dials["3:press"]) == 0
                except AssertionError as error:
                    errors.append(error)
                finally:
                    x11.XCloseDisplay(display)
                GLib.timeout_add(100, received)
                return False

            def received():
                try:
                    mask = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
                    assert any(key == Gdk.KEY_S and state & mask == mask for key, state in events), events
                    assert [key for key, _ in events][-5:] == [
                        Gdk.KEY_Control_R, Gdk.KEY_Shift_R, Gdk.KEY_KP_Divide, Gdk.KEY_F7, Gdk.KEY_F8]
                    assert released[-5:] == [
                        Gdk.KEY_Shift_R, Gdk.KEY_Control_R, Gdk.KEY_KP_Divide, Gdk.KEY_F7, Gdk.KEY_F8], released
                    assert win.activity[-1] == ("Keyboard shortcut sent", False)
                    complete.add("alternate shortcuts and persist the next state")
                    complete.add("deliver shortcut to a focused X11 window")
                except AssertionError as error:
                    errors.append(error)
                recipient.destroy()
                app.close_application()
                return False

            GLib.timeout_add(100, send)

        def run():
            win = app.window
            try:
                assert win.get_display().__class__.__name__.lower().find(args.desktop) >= 0
                assert win.get_width() >= 900 and win.get_height() >= 580, (
                    win.get_width(), win.get_height())
                win.sample()
                assert win.page.name == "Studio"
                win.pick("keys", "0,0")
                title = next(descendants(win.editor, Gtk.Entry))
                title.set_text("Playback")
                title.emit("activate")
                assert Store(path).load().profile.page.keys["0,0"].title == "Playback"
                win.change_history(True)
                assert win.page.keys["0,0"].title == "Play / pause"
                win.change_history(False)
                assert win.page.keys["0,0"].title == "Playback"
                assert win.drop_key('["wrong", "profile", "page", "0,0"]', "3,1") is False
                assert win.move_key("0,0", "3,1")
                win.copy_binding()
                win.pick("keys", "0,0")
                win.paste_binding()
                assert win.page.keys["0,0"].title == "Playback"
                assert win.page.keys["3,1"].title == "Playback"
                complete.add("edit, undo, redo, move and copy")

                check_action_sharing(win)
                complete.add("export, import and drop shared actions with undo")
                check_profile_export(win)
                complete.add("review, export and reimport a complete Elgato profile")
                complete.add("display an imported Elgato World Clock in the native editor")
                complete.add("preserve Windows Close settings, keypad Enter, modifier-only hotkeys and unassigned keys")
                complete.add("match imported device previews and save profile-specific overrides")
                check_corsair_preview(win)
                complete.add("preview, run and export the single Nightsword action at its source address")
                check_windows_profile_fit(win)
                complete.add("review fitted Windows export keys and dials and open the preserved folders")
                complete.add("review fitted keys and dials moving into an existing folder")
                complete.add("preserve a relocated pin and a nested folder when Windows Back replaces its opener")
                check_native_profile_fit(win)
                complete.add("fit profile keys and dials in a Linux copy and route simulated deck input")
                check_custom_key_grid(win)
                complete.add("save, use, shrink and reset a custom virtual grid")
                check_page_icons(win)
                complete.add("import, edit, undo and export page icons")
                complete.add("cancel an Elgato import before adding profiles or staged media")
                check_profile_setup(win)
                reassign_imported_obs_target(win)
                complete.add("jump from profile setup to a pin, an inactive dial layer and an Infobar action")
                complete.add("find and open a page, pinned key, nested dial step and Infobar through workspace search")
                complete.add("distinguish same-named folders and jump to a hotkey state by its shortcut")
                check_profile_bundle(win)
                complete.add("export, merge and undo linked Streamlux profiles")

                win.on_hardware("keys", 6, "press", True)
                assert win.page.name == "Web"
                win.on_hardware("keys", 0, "press", True)
                assert win.page.name == "Studio"
                win.on_hardware("dials", 1, "turn", -2)
                assert win.workspace.brightness == 60
                win.monitor_input = True
                win.on_hardware("keys", 4, "press", False)
                assert any("Key 5" in message for message, _ in win.activity)
                complete.add("key navigation, dial action and monitor")

                assign_application(win)
                backup = Path(directory) / "backup.streamlux"
                export_backup(backup, win.workspace, win.store.images)
                win.clear_binding()
                win.restore_file(backup)
                assert win.page.keys["0,0"].title == "Playback"
                backups = list((path.parent / "backups").glob("before-restore-*.streamlux"))
                assert len(backups) == 1
                complete.add("portable backup and recovery")

                win.background_switch.set_active(True)
                win.close()
                assert not win.get_visible()
                app.activate()
                assert win.get_visible()
                win.background_switch.set_active(False)
                complete.add("hide and reopen with the same workspace")

                import_profile(win, Path(directory) / "actions.streamDeckProfile")
                complete.add("review Elgato import setup for an application and nested actions")
                assert win.page.name == "Entry"
                reassign_imported_targets(win)
                win.pick("keys", "1,0")
                next(item for item in descendants(win.editor, Gtk.Button)
                     if item.get_label() == "Edit gestures").emit("clicked")
                dialog = next(window for window in Gtk.Window.list_toplevels()
                              if window.get_title() == "Edit key gestures")
                field = next(descendants(dialog.get_content_area(), Gtk.Entry))
                field.set_text("-2")
                dialog.response(Gtk.ResponseType.OK)
                next(item for item in descendants(win.editor, Gtk.Button)
                     if item.get_label() == "Save binding").emit("clicked")
                saved = Store(path).load().profile.page.keys["1,0"]
                assert saved.kind == "key_gestures" and saved.steps[0].value == "-2"
                for down in (True, False, True, False):
                    win.on_hardware("keys", 1, "press", down)
                assert win.page.name == "Mix" and win.workspace.brightness == 60
                win.choose_page(win.profile.pages[0])
                win.on_hardware("keys", 1, "press", True)
                GLib.timeout_add(HOLD_MS + 50, after_hold)
            except (AssertionError, KeyError, OSError, RuntimeError, StopIteration, TypeError, ValueError) as error:
                errors.append(error)
                app.close_application()
            return False

        def after_hold():
            win = app.window
            try:
                assert win.workspace.brightness == 70 and win.page.name == "Entry"
                win.on_hardware("keys", 1, "press", False)
                assert win.workspace.brightness == 70
                complete.add("edit and trigger key gestures")
                win.brightness.set_value(60)
                win.on_hardware("keys", 0, "press", True)
                assert win.page.name == "Mix" and not win.page.parent
                win.pick("keys", "0,0")
                title = next(descendants(win.editor, Gtk.Entry))
                title.set_text("Deck dimmer")
                title.emit("activate")
                assert win.page.keys["0,0"].value == "-10"
                win.on_hardware("keys", 0, "press", True)
                assert win.workspace.brightness == 50
                complete.add("imported page jumps and controls")

                entry = win.profile.pages[0]
                win.trigger(Binding("sequence", "QA delay", steps=[
                    Binding("delay", value="10"), Binding("page", value=entry.id),
                    Binding("app", value=APP_ID),
                    Binding("brightness", value="-5")]), 1)
                assert win.stop_sequences.get_visible()
                GLib.timeout_add(25, finish, GLib.get_monotonic_time() + 2_000_000)
            except (AssertionError, KeyError, OSError, RuntimeError, StopIteration, TypeError, ValueError) as error:
                errors.append(error)
                app.close_application()
            return False

        def finish(deadline):
            try:
                win = app.window
                launched = marker.read_text().splitlines() if marker.exists() else []
                receipts = file_receipt.read_text() if file_receipt.exists() else ""
                waiting = win.sequences.active or len(launched) < 3 or receipts.count("\n") < 2
                if waiting and GLib.get_monotonic_time() < deadline:
                    return GLib.SOURCE_CONTINUE
                assert win.workspace.brightness == 45
                assert win.page.name == "Entry"
                assert ("QA delay completed", False) in win.activity, win.activity[-8:]
                assert not win.stop_sequences.get_visible()
                complete.add("ordered non-blocking sequence")
                assert launched == ["0", "0", "0"], launched
                opened = [json.loads(row) for row in receipts.splitlines()]
                assert sorted(opened) == [[str(local_folder)], [str(local_file)]], opened
                complete.add("reassign imported application, folder and sequence file targets")
                desktop_entry.unlink()
                win.trigger(Binding("app", "Acceptance Browser", APP_ID), 1)
                assert any(error and "Acceptance Browser is unavailable" in message
                           for message, error in win.activity)
                complete.add("search, save and launch desktop applications")
                verify_sequence_switch(win)
            except (AssertionError, KeyError, OSError, RuntimeError, StopIteration, TypeError, ValueError) as error:
                errors.append(error)
                app.close_application()
            return False

        def verify_sequence_switch(win):
            win.pick("keys", "3,1")
            editor_button(win.editor, "First sequence · 2 steps").emit("clicked")
            dialog = next(window for window in Gtk.Window.list_toplevels()
                          if window.get_title() == "Edit first sequence")
            brightness = next(entry for entry in descendants(dialog.get_content_area(), Gtk.Entry)
                              if entry.get_text() == "75")
            brightness.set_text("80")
            dialog.response(Gtk.ResponseType.OK)
            editor_button(win.editor, "Save binding").emit("clicked")
            stored = Store(path).load().profile.page.keys["3,1"]
            assert stored.kind == "sequence_switch"
            assert [[step.value for step in branch.steps] for branch in stored.steps] == [["30", "80"], ["25"]]
            assert switch_next(stored) == 0

            def press():
                win.on_hardware("keys", 7, "press", True)
                win.on_hardware("keys", 7, "press", False)

            def after_branch(finished):
                deadline = GLib.get_monotonic_time() + 2_000_000

                def check():
                    if win.sequences.active and GLib.get_monotonic_time() < deadline:
                        return GLib.SOURCE_CONTINUE
                    return finished()

                GLib.timeout_add(25, check)

            def second_finished():
                try:
                    assert not win.sequences.active and win.workspace.brightness == 25, win.activity[-8:]
                    assert switch_next(Store(path).load().profile.page.keys["3,1"]) == 0
                    complete.add("edit, alternate and safely cancel two independent sequences")
                    verify_random_choices(win)
                except (AssertionError, KeyError, OSError, RuntimeError, StopIteration, TypeError, ValueError) as error:
                    errors.append(error)
                    app.close_application()
                return False

            def first_finished():
                try:
                    assert not win.sequences.active and win.workspace.brightness == 80, win.activity[-8:]
                    assert switch_next(Store(path).load().profile.page.keys["3,1"]) == 1
                    press()
                    after_branch(second_finished)
                except AssertionError as error:
                    errors.append(error)
                    app.close_application()
                return False

            press()
            assert win.sequences.active
            press()
            assert ("Bright room is already running", True) in win.activity
            win.sequences.stop()
            assert switch_next(win.page.keys["3,1"]) == 0 and win.workspace.brightness == 45
            press()
            after_branch(first_finished)

        def verify_random_choices(win):
            entry = win.page
            win.choose_page(next(page for page in win.profile.pages if page.name == "Mix"))
            win.pick("keys", "1,0")
            editor_button(win.editor, "Edit 3 choices").emit("clicked")
            dialog = next(window for window in Gtk.Window.list_toplevels()
                          if window.get_title() == "Edit random choices")
            content = dialog.get_content_area()
            editor_button(content, "Add choice").emit("clicked")
            dialog.response(Gtk.ResponseType.OK)
            assert dialog.get_visible() and dialog.error.get_text() == "Choose an action for each item"
            remove = [control for control in descendants(content, Gtk.Button)
                      if control.get_tooltip_text() == "Remove choice"][-1]
            remove.emit("clicked")
            brightness = next(field for field in descendants(content, Gtk.Entry) if field.get_text() == "75")
            brightness.set_text("60")
            dialog.response(Gtk.ResponseType.OK)
            next(control for control in descendants(win.editor, Gtk.CheckButton)
                 if control.get_label() == "Avoid repeating the last choice").set_active(True)
            editor_button(win.editor, "Save binding").emit("clicked")
            stored = Store(path).load().profile.page.keys["1,0"]
            assert stored.kind == "random_action" and stored.settings == {"avoid_repeat": True}
            assert [step.value for step in stored.steps] == ["60", "100", "test.streamlux.missing"]

            def press(choose_first=True):
                with patch("streamlux.sequence.choice", side_effect=lambda indices: indices[0 if choose_first else -1]):
                    win.on_hardware("keys", 1, "press", True)
                    win.on_hardware("keys", 1, "press", False)

            def after_choice(check):
                def poll():
                    if win.sequences.active:
                        return GLib.SOURCE_CONTINUE
                    return check()

                GLib.timeout_add(10, poll)

            def failed_choice():
                try:
                    assert not win.sequences.active and win.workspace.brightness == 100
                    assert Store(path).load().profile.page.keys["1,0"].settings["random_last"] == 1
                    assert any("test.streamlux.missing is unavailable" in message and error
                               for message, error in win.activity)
                    complete.add("edit random choices, run exactly one and omit only the last completion")
                    win.choose_page(entry)
                    finish_shortcut()
                except (AssertionError, KeyError, OSError, RuntimeError, StopIteration, TypeError, ValueError) as error:
                    errors.append(error)
                    app.close_application()
                return False

            def second_choice():
                try:
                    assert not win.sequences.active and win.workspace.brightness == 100
                    assert Store(path).load().profile.page.keys["1,0"].settings["random_last"] == 1
                    press(choose_first=False)
                    after_choice(failed_choice)
                except (AssertionError, KeyError) as error:
                    errors.append(error)
                    app.close_application()
                return False

            def first_choice():
                try:
                    assert not win.sequences.active and win.workspace.brightness == 60
                    assert Store(path).load().profile.page.keys["1,0"].settings["random_last"] == 0
                    press()
                    after_choice(second_choice)
                except (AssertionError, KeyError) as error:
                    errors.append(error)
                    app.close_application()
                return False

            press()
            after_choice(first_choice)

        def set_size():
            if args.compact:
                app.window.set_default_size(940, 640)
            GLib.timeout_add(500, run)
            return False

        def activated(*_):
            if not launch[0]:
                launch[0] = True
                GLib.idle_add(set_size)

        def watchdog():
            errors.append(RuntimeError("The desktop acceptance did not complete"))
            app.close_application()
            return False

        launch = [False]
        app.connect("activate", activated)
        watchdog_id = GLib.timeout_add_seconds(15, watchdog)
        app.run(["streamlux-acceptance"])
        if not errors or not isinstance(errors[-1], RuntimeError):
            GLib.source_remove(watchdog_id)
        if errors:
            raise errors[0]
        if len(complete) != 31:
            raise RuntimeError(f"Expected 31 desktop workflows, completed {len(complete)}")
        print(f"{args.desktop} {'compact' if args.compact else 'wide'}: {', '.join(sorted(complete))}")


if __name__ == "__main__":
    main()
