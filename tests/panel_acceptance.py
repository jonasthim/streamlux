"""Exercise the controls without attaching a USB deck."""

import argparse
import ctypes
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

RECIPIENT = """
import sys
from pathlib import Path
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkX11", "4.0")
from gi.repository import Gdk, GdkX11, GLib, Gtk
window = Gtk.Window(title="Streamlux test recipient", default_width=180, default_height=80)
keys = Gtk.EventControllerKey()
def write_receipt(path, text):
    final = Path(path)
    temporary = final.with_suffix(".tmp")
    temporary.write_text(text)
    temporary.replace(final)
def record(_, keyval, __, state):
    if keyval == Gdk.KEY_F7 and state & Gdk.ModifierType.CONTROL_MASK:
        write_receipt(sys.argv[2], "Ctrl+F7")
    return True
keys.connect("key-pressed", record)
window.add_controller(keys)
window.present()
write_receipt(sys.argv[1], str(GdkX11.X11Surface.get_xid(window.get_surface())))
GLib.MainLoop().run()
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["x11", "wayland"], required=True)
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--layer", action="store_true")
    parser.add_argument("--virtual-output-change", action="store_true")
    parser.add_argument("--separate-workspace", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))

    import gi

    gi.require_version("Graphene", "1.0")
    from streamlux.model import Binding, Page, Store, Workspace
    from streamlux.ui import Application, GLib

    with tempfile.TemporaryDirectory(prefix="streamlux-controls-") as directory:
        work = Path(directory)
        path = work / ("test workspace.json" if args.separate_workspace else "workspace.json")
        workspace = Workspace()
        home, child = workspace.profile.page, Page("Scenes", parent=workspace.profile.page.id)
        workspace.profile.pages.append(child)
        home.keys.update({
            "0,0": Binding("set_brightness", "Desk", "65"),
            "1,0": Binding("page", child.name, child.id),
            "2,0": Binding("hotkey", "Test shortcut", "Ctrl+F7"),
            "3,0": Binding("sequence", "Delayed change", steps=[
                Binding("delay", value="500"), Binding("set_brightness", value="10"),
            ]),
            "4,0": Binding("toggle_panel"),
            "5,0": Binding("sequence", "Broken sequence", steps=[
                Binding("app", value="missing-streamlux-panel-fixture.desktop"),
            ]),
            "6,0": Binding("close_app", "Close fixture", "test.streamlux.Fixture.desktop"),
            "0,1": Binding("key_gestures", "Hold to dim", steps=[
                Binding(), Binding(), Binding("set_brightness", value="55"),
            ]),
        })
        home.dials["0:cw"] = Binding("brightness", value="5")
        child.keys["0,0"] = Binding("set_brightness", "Stage", "35")
        child.keys["8,3"] = Binding("set_brightness", "Wide layout", "45")
        child.dials["5:press"] = Binding("set_brightness", "Sixth dial", "50")
        workspace.profile.pinned_keys["8,2"] = Binding("set_brightness", "Pinned", "42")
        Store(path).save(workspace)
        app = Application(SimpleNamespace(config=path if args.separate_workspace else None,
                                          preview=False, background=False))
        # A unique app receives real remote CLI invocations on the fixture's private session bus.
        app.args.preview = True
        app.store = Store(path)
        app.register(None)
        app.activate()
        editor = app.window
        panel = None

        def wait_until(predicate):
            context = GLib.MainContext.default()
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                while context.pending():
                    context.iteration(False)
                if predicate():
                    return
                time.sleep(.01)
            raise AssertionError(f"Control window did not settle. {editor.activity}")

        def remote_option(*options, expected=0):
            entry = "import sys; sys.path.insert(0,sys.argv.pop(1)); from streamlux.__main__ import main; sys.exit(main())"
            config = ["--config", str(path)] if args.separate_workspace else []
            command = [sys.executable, "-I", "-c", entry, str(args.payload.resolve()), *config, *options]
            with subprocess.Popen(command) as sender:
                try:
                    wait_until(lambda: sender.poll() is not None)
                finally:
                    if sender.poll() is None:
                        sender.kill()
                assert sender.returncode == expected

        try:
            remote_option("--panel")
            panel = editor.panel
            wait_until(lambda: panel.get_mapped() and panel.buttons[("keys", 0)].get_mapped())
            assert editor.hardware.session is None
            assert panel.layered == args.layer
            assert panel.options_button.get_mapped(), "the display options toolbar must be visible"
            initial_layout = panel.layout
            assert (initial_layout.rows, initial_layout.columns, initial_layout.dials) == (4, 9, 6)
            assert editor.editor_layout == initial_layout and len(panel.buttons) == 36 + 3 * 6
            assert not panel.buttons[("keys", 35)].get_sensitive()
            panel.options_button.set_active(True)
            wait_until(panel.hide_empty.get_mapped)
            key = panel.buttons[("keys", 0)]
            key_image = key.get_child()
            wait_until(lambda: key.get_width() > 0 and key_image.get_width() > 0)
            standard_key = key.get_width()
            standard = key_image.get_width()
            panel.key_sizes["small"].set_active(True)
            panel.hide_empty.set_active(True)
            wait_until(lambda: 0 < key.get_width() < standard_key and 0 < key_image.get_width() < standard)
            assert not panel.buttons[("keys", 35)].get_visible()
            assert panel.buttons[("keys", 26)].get_visible()
            saved = Store(path).load()
            assert saved.panel_key_size == "small" and saved.panel_hide_empty_keys
            panel = check_appearance(editor, panel, path, wait_until)
            key = panel.buttons[("keys", 0)]
            key_image = key.get_child()
            panel.options_button.set_active(False)
            panel.buttons[("keys", 0)].emit("clicked")
            assert workspace.brightness != editor.workspace.brightness and editor.workspace.brightness == 65
            panel.buttons[("cw", 0)].emit("clicked")
            assert editor.workspace.brightness == 70
            panel.buttons[("keys", 1)].emit("clicked")
            panel.buttons[("keys", 0)].emit("clicked")
            assert editor.workspace.brightness == 70, "the previous page was still painted"
            wait_until(lambda: panel.pages["back"].get_sensitive())
            assert panel.title_text.get_label().endswith(" · Scenes")
            assert panel.layout == initial_layout
            assert panel.buttons[("keys", 35)].get_visible() and not panel.buttons[("keys", 1)].get_visible()
            assert panel.buttons[("keys", 26)].get_visible()
            panel.buttons[("keys", 0)].emit("clicked")
            assert editor.workspace.brightness == 35
            panel.buttons[("keys", 35)].emit("clicked")
            assert editor.workspace.brightness == 45
            panel.buttons[("dials", 5)].emit("clicked")
            assert editor.workspace.brightness == 50
            panel.pages["back"].emit("clicked")
            wait_until(lambda: not panel.pages["back"].get_sensitive())
            panel.key_sizes["large"].set_active(True)
            wait_until(lambda: key.get_width() > standard_key and key_image.get_width() > standard)
            assert not panel.buttons[("keys", 35)].get_visible()
            panel.hide_empty.set_active(False)
            wait_until(panel.buttons[("keys", 35)].get_visible)
            assert not panel.buttons[("keys", 35)].get_sensitive()
            panel.key_sizes["standard"].set_active(True)
            wait_until(lambda: key.get_width() == standard_key and key_image.get_width() == standard)

            if args.desktop == "x11":
                check_x11_focus(panel, work, wait_until)
            elif not args.layer:
                panel.buttons[("keys", 2)].emit("clicked")
                assert "cannot keep another app focused" in panel.status.get_text()

            before = editor.workspace.brightness
            panel.buttons[("keys", 3)].emit("clicked")
            assert editor.sequences.active
            panel.buttons[("keys", 4)].emit("clicked")
            assert editor.panel is panel and not editor.panel_visible and not editor.sequences.active
            panel.buttons[("keys", 0)].emit("clicked")
            assert editor.workspace.brightness == before
            remote_option("--toggle-panel")
            wait_until(panel.get_mapped)
            assert editor.panel is panel and panel.title_text.get_label().endswith(" · Home")
            remote_option("--panel")
            assert editor.panel_visible
            editor.set_visible(False)
            remote_option("--toggle-panel")
            assert not editor.panel_visible and not editor.get_visible()
            remote_option("--toggle-panel")
            wait_until(panel.get_mapped)
            assert editor.panel is panel and not editor.get_visible()
            editor.present()
            editor.lookup_action("panel").activate(None)
            assert not editor.panel_visible
            editor.lookup_action("panel").activate(None)
            wait_until(panel.get_mapped)
            assert editor.workspace.brightness == before
            check_auto_hide(editor, panel, path, GLib, wait_until)
            check_pointer_leave(editor, panel, path, GLib, wait_until)
            if panel.dock is not None:
                check_docking(panel, path, wait_until, args.virtual_output_change)
                if panel.dock.pointer_supported:
                    check_pointer(panel, path, wait_until, args.virtual_output_change)
            else:
                assert args.desktop == "wayland" and not args.layer
            panel.close()
            assert editor.panel is None and not editor.sequences.active and editor.get_visible()
            check_saved_panels(editor, path, wait_until, remote_option, args.virtual_output_change)
            print(f"{args.desktop}: fitted all pages to the Plus XL layout without USB, ran keys and dials, "
                  "hid empty keys, resized visible keys, kept pinned keys and positions across page changes, "
                  "checked shortcut focus, toggled the same panel using an action and the CLI, "
                  "and canceled a delayed control-window action")
        finally:
            app.close_application()


def check_saved_panels(editor, path, wait_until, remote_option, output_change=False):
    from streamlux.model import Binding, Page, PreviewGrid, Profile, Store
    from streamlux.panel_target_editor import PanelTargetField
    from streamlux.sequence_editor import SequenceEditor
    from streamlux.ui import Gtk

    original = editor.profile
    brightness = editor.workspace.brightness
    studio = Profile("Studio fixture", preview_model="Stream Deck MK.2", preview_grid=PreviewGrid(2, 3))
    folder = Page("Cameras", parent=studio.page.id)
    studio.pages.append(folder)
    studio.page.keys["0,0"] = Binding("page", "Camera folder", folder.id)
    folder.keys["0,0"] = Binding("sequence", "Camera prep", steps=[Binding("delay", value="100"),
                                                                  Binding("set_brightness", value="47")])
    live = Profile("Live fixture", preview_model="Stream Deck +", preview_grid=PreviewGrid(3, 5))
    live.page.keys["0,0"] = Binding("switch_profile", value=studio.id)
    live.page.dials["3:press"] = Binding("set_brightness", "Studio dimmer", "26")
    editor.workspace.profiles.extend((studio, live))
    editor.refresh()

    def find(parent, kind, match=lambda _: True):
        child = parent.get_first_child()
        while child is not None:
            if isinstance(child, kind) and match(child):
                return child
            if found := find(child, kind, match):
                return found
            child = child.get_next_sibling()
        return None

    def add(name, profile):
        editor.edit_virtual_panel()
        dialog = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Add on-screen panel")
        find(dialog, Gtk.Entry).set_text(name)
        find(dialog, Gtk.DropDown).set_selected(editor.workspace.profiles.index(profile))
        dialog.response(Gtk.ResponseType.OK)
        identity = next(key for key, config in editor.workspace.virtual_panels.items() if config.name == name)
        panel = editor.virtual_panels[identity]
        wait_until(panel.get_mapped)
        return identity, panel

    first_id, first = add("Cameras", studio)
    second_id, second = add("Live", live)
    assert first.get_mapped() and second.get_mapped() and editor.panel is None
    assert (first.layout.rows, first.layout.columns, first.layout.dials) == (2, 3, 0)
    assert (second.layout.rows, second.layout.columns, second.layout.dials) == (3, 5, 4)
    assert first.settings.panel_dock == "top-left" and second.settings.panel_dock == "top-right"
    assert {first_id, second_id} <= set(editor.plugins.devices)
    assert (editor.plugins.devices[first_id].name, editor.plugins.devices[second_id].name) == ("Cameras", "Live")
    first.find_button.emit("clicked")
    finder = first.finder
    wait_until(finder.get_mapped)
    if first.layered:
        shell = first.dock.layer
        assert shell.get_layer(finder) == shell.Layer.OVERLAY
        assert shell.get_keyboard_mode(finder) == shell.KeyboardMode.EXCLUSIVE
        assert shell.get_keyboard_mode(first) == shell.KeyboardMode.NONE
    finder.search.set_text("unassigned fixture search")
    assert not finder.matches
    finder.search.emit("activate")
    assert first.finder is finder
    first_brightness = editor.deck_brightness(first.view)
    if hasattr(finder.results, "scroll_to"):
        finder.search.set_text("camera")
        assert [match.title for match in finder.matches] == ["Camera folder", "Camera prep"]
        finder.search.emit("next-match")
        assert finder.selection.get_selected() == 1
        finder.search.emit("next-match")
        assert finder.selection.get_selected() == 1
        finder.search.emit("previous-match")
        assert finder.selection.get_selected() == 0
        finder.search.emit("next-match")
    else:
        finder.search.set_text("camera prep cameras")
        assert [match.title for match in finder.matches] == ["Camera prep"]
    finder.search.emit("activate")
    wait_until(lambda: first.title_text.get_label() == "Cameras · Cameras" and first.reveal_tick is None)
    assert first.finder is None and first.highlighted_control is first.buttons[("keys", 0)]
    assert first.highlighted_control.has_css_class("located-control")
    assert editor.deck_brightness(first.view) == first_brightness
    assert editor.deck_position(second.view) == (live, live.page) and editor.profile is original
    editor.navigate("back", deck=True, device=first.view)
    wait_until(lambda: first.highlighted_control is None)

    second_brightness = editor.deck_brightness(second.view)
    second.find_button.emit("clicked")
    finder = second.finder
    wait_until(finder.get_mapped)
    finder.search.set_text("studio dimmer dial 4")
    assert [match.title for match in finder.matches] == ["Studio dimmer"]
    finder.results.emit("activate", 0)
    wait_until(lambda: second.finder is None and second.reveal_tick is None)
    assert second.highlighted_control is second.buttons[("dials", 3)]
    assert editor.deck_brightness(second.view) == second_brightness
    print("Found a folder key and dial on separate panels and verified that each action needs its own press")
    if output_change:
        check_saved_panel_displays(first, second, path, wait_until)
    copied = []
    editor.copy_panel_command(first_id)
    editor.get_clipboard().read_text_async(None, lambda clipboard, result: copied.append(clipboard.read_text_finish(result)))
    wait_until(lambda: copied)
    shortcut = shlex.split(copied[0])
    assert shortcut[-3:] == ["--toggle-panel", "--panel-id", first_id]
    if editor.app.args.config:
        assert shortcut[-5:-3] == ["--config", str(path)]

    first.appearance.opacity.set_value(68)
    first.appearance.set_color("#6bc08d")
    assert abs(first.get_opacity() - .68) < .005 and second.get_opacity() == 1
    assert first.settings.panel_frame_color == "#6bc08d" and second.settings.panel_frame_color == ""
    first.buttons[("keys", 0)].emit("clicked")
    wait_until(lambda: first.title_text.get_label() == "Cameras · Cameras")
    assert studio.page.id != folder.id and editor.profile is original
    second.buttons[("dials", 3)].emit("clicked")
    assert editor.deck_brightness(second.view) == 26 and editor.workspace.brightness == brightness
    second.buttons[("keys", 0)].emit("clicked")
    wait_until(lambda: second.layout.columns == 3)
    assert editor.deck_position(second.view) == (studio, studio.page)
    assert editor.deck_position(first.view) == (studio, folder)
    first.hide_after_action.set_active(True)
    first.buttons[("keys", 0)].emit("clicked")
    wait_until(lambda: not first.get_visible())
    assert second.get_mapped() and editor.deck_brightness(first.view) == 47 and editor.deck_brightness(second.view) == 26

    remote_option("--panel", "--panel-id", first_id)
    wait_until(first.get_mapped)
    assert first.title_text.get_label() == "Cameras · Cameras" and second.get_mapped()
    remote_option("--toggle-panel", "--panel-id", first_id)
    assert not first.get_visible() and second.get_mapped()
    remote_option("--panel", "--panel-id", "missing", expected=1)
    assert editor.panel is None and second.get_mapped()
    saved = Store(path).load().virtual_panels
    assert (saved[first_id].page_id, saved[first_id].settings.panel_opacity) == (folder.id, 68)
    assert (saved[second_id].page_id, saved[second_id].profile_id) == (studio.page.id, studio.id)
    assert saved[second_id].settings.panel_opacity == 100

    editor.set_visible(False)
    first.close()
    assert not editor.app.exiting and second.get_mapped()
    remote_option("--panel", "--panel-id", first_id)
    reopened = editor.virtual_panels[first_id]
    wait_until(reopened.get_mapped)
    assert reopened is not first and reopened.title_text.get_label() == "Cameras · Cameras"
    assert abs(reopened.get_opacity() - .68) < .005

    original_target = {"DeviceID": "windows-panel", "ProfileID": "windows-profile"}
    folder.keys["1,0"] = Binding("toggle_panel", settings=original_target.copy())
    editor.choose_profile(studio)
    editor.choose_page(folder)
    editor.present()
    editor.pick("keys", "1,0")
    field = find(editor.editor, PanelTargetField)
    assert field.targets[field.target_picker.get_selected()] is None
    field.target_picker.set_selected(field.targets.index(second_id))
    field.profile_picker.set_selected(field.destinations.index(live.id))
    find(editor.editor, Gtk.Button, lambda button: button.get_label() == "Save binding").emit("clicked")
    assigned = Store(path).load().profile.page.keys["1,0"]
    assert assigned.settings["DeviceID"] == "windows-panel"
    assert assigned.settings["panel_target"] == second_id and assigned.settings["panel_profile"] == live.id
    reopened.buttons[("keys", 1)].emit("clicked")
    wait_until(lambda: not second.get_visible())
    assert editor.deck_position(second.view)[0] is studio and reopened.get_mapped()
    reopened.buttons[("keys", 1)].emit("clicked")
    wait_until(lambda: second.get_mapped() and second.layout.columns == 5)
    assert editor.deck_position(second.view)[0] is live
    second.close()

    sequence = SequenceEditor(editor, [Binding("toggle_panel")], lambda _: None)
    field = find(sequence, PanelTargetField)
    field.target_picker.set_selected(field.targets.index(second_id))
    folder.keys["2,0"] = Binding("sequence", steps=sequence.read_steps(validate=True))
    sequence.destroy()
    editor.refresh()
    wait_until(lambda: reopened.buttons[("keys", 2)].get_sensitive())
    reopened.buttons[("keys", 2)].emit("clicked")
    wait_until(lambda: second_id in editor.virtual_panels and editor.virtual_panels[second_id].get_mapped())
    assert reopened.get_mapped()
    print("A key and a sequence toggled another panel, and the launch profile changed only when opening")

    reopened.close()
    editor.confirm_remove_virtual_panel(second_id)
    dialog = next(window for window in Gtk.Window.list_toplevels() if isinstance(window, Gtk.MessageDialog))
    dialog.response(Gtk.ResponseType.OK)
    assert second_id not in Store(path).load().virtual_panels and second_id not in editor.plugins.devices
    assert live in editor.workspace.profiles and first_id in editor.workspace.virtual_panels
    remote_option("--panel", "--panel-id", first_id)
    editor.choose_profile(studio)
    editor.delete_profile()
    dialog = next(window for window in Gtk.Window.list_toplevels() if isinstance(window, Gtk.MessageDialog))
    assert "One saved panel keeps its settings" in dialog.get_property("secondary-text")
    dialog.response(Gtk.ResponseType.OK)
    assert first_id not in editor.virtual_panels and first_id in editor.workspace.virtual_panels
    before = Store(path).load().virtual_panels[first_id]
    assert before.profile_id == studio.id and before.page_id == folder.id
    remote_option("--panel", "--panel-id", first_id, expected=1)

    editor.change_history(True)
    remote_option("--panel", "--panel-id", first_id)
    restored = editor.virtual_panels[first_id]
    wait_until(restored.get_mapped)
    assert restored.title_text.get_label() == "Cameras · Cameras"
    editor.change_history(False)
    assert not restored.get_mapped() and first_id not in editor.virtual_panels

    repair = find(editor.saved_panel_choices, Gtk.Button, lambda item: "Choose profile" in item.get_label())
    repair.emit("clicked")
    selection = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Choose a panel profile")
    picker = find(selection, Gtk.DropDown)
    assign = selection.get_widget_for_response(Gtk.ResponseType.OK)
    assert picker.get_selected_item().get_string() == "Choose a profile" and not assign.get_sensitive()
    selection.response(Gtk.ResponseType.OK)
    assert Store(path).load().virtual_panels[first_id] == before
    choice = 1 + next(i for i, profile in enumerate(editor.workspace.profiles) if profile.id == live.id)
    picker.set_selected(choice)
    assert assign.get_sensitive()
    with patch.object(editor.store, "save", side_effect=OSError("test write failure")):
        selection.response(Gtk.ResponseType.OK)
    assert editor.workspace.virtual_panels[first_id] == before and selection.get_visible()
    selection.response(Gtk.ResponseType.OK)
    saved = Store(path).load().virtual_panels[first_id]
    assert (saved.name, saved.profile_id, saved.page_id) == (before.name, live.id, live.page.id)
    assert saved.settings == before.settings and saved.brightness == before.brightness
    remote_option("--panel", "--panel-id", first_id)
    recovered = editor.virtual_panels[first_id]
    wait_until(recovered.get_mapped)
    assert recovered.layout.columns == 5

    editor.choose_profile(editor.profile_by_id(live.id))
    editor.delete_profile()
    dialog = next(window for window in Gtk.Window.list_toplevels() if isinstance(window, Gtk.MessageDialog))
    dialog.response(Gtk.ResponseType.OK)
    assert first_id not in editor.virtual_panels
    action = Binding("toggle_panel", settings={"panel_target": first_id, "panel_profile": original.id})
    editor.profile.page.keys["0,0"] = action
    editor.refresh()
    editor.open_control_panel()
    wait_until(editor.panel.get_mapped)
    with patch.object(editor.store, "save", side_effect=OSError("test write failure")):
        editor.panel.buttons[("keys", 0)].emit("clicked")
    assert first_id not in editor.virtual_panels and editor.workspace.virtual_panels[first_id] == saved
    editor.panel.buttons[("keys", 0)].emit("clicked")
    wait_until(lambda: first_id in editor.virtual_panels and editor.virtual_panels[first_id].get_mapped())
    recovered = Store(path).load().virtual_panels[first_id]
    assert recovered.profile_id == original.id and recovered.page_id == editor.profile.page.id
    assert recovered.settings == before.settings and recovered.brightness == before.brightness
    print("Recovered a saved panel after profile deletion through undo, the profile picker, and a launch action")
    print("Saved panels used independent pages, appearance, actions, SDK identities and CLI shortcuts")


def check_saved_panel_displays(first, second, path, wait_until):
    from streamlux.model import Store

    def on_display(panel, output):
        display = panel.dock.display
        monitor = display.get_monitor_at_surface(panel.get_surface())
        return panel.get_mapped() and monitor is not None and monitor.get_connector() == output

    first_output, second_output = (monitor.get_connector() for monitor in first.dock.monitors)
    assert first_output.startswith("Virtual-") and second_output.startswith("Virtual-")
    for panel, output in ((first, first_output), (second, second_output)):
        selection = next(i for i, (connector, _, _) in enumerate(panel.dock.choices) if connector == output)
        panel.dock.monitor_picker.set_selected(selection)
        wait_until(lambda panel=panel, output=output: on_display(panel, output))
    environment = dict(os.environ, QT_QPA_PLATFORM="wayland")
    try:
        subprocess.run(["kscreen-doctor", f"output.{first_output}.disable"], env=environment, check=True)
        wait_until(lambda: on_display(first, second_output) and on_display(second, second_output))
        saved = Store(path).load().virtual_panels
        assert saved[first.view.panel_id].settings.panel_display == first_output
        assert saved[second.view.panel_id].settings.panel_display == second_output
    finally:
        subprocess.run(["kscreen-doctor", f"output.{first_output}.enable"], env=environment, check=True)
    wait_until(lambda: on_display(first, first_output) and on_display(second, second_output))
    print("Two saved panels kept their own display assignments through a disconnect and reconnect")


def check_appearance(editor, panel, path, wait_until):
    from streamlux.model import Store

    appearance = panel.appearance
    assert panel.get_opacity() == 1 and not appearance.reset.get_sensitive()
    with patch.object(editor, "save", wraps=editor.save) as save:
        for value in (84, 79, 73):
            appearance.opacity.set_value(value)
            assert abs(panel.get_opacity() - value / 100) < .005
        assert editor.get_opacity() == 1
        assert save.call_count == 0
        wait_until(lambda: Store(path).load().panel_opacity == 73)
        assert save.call_count == 1
    appearance.color_button.popup()
    wait_until(appearance.chooser.get_mapped)
    for (channel, _), component in zip(appearance.channels, (230, 72, 149)):
        channel.set_value(component)
    assert editor.workspace.panel_frame_color == "#e64895"
    panel.options_button.set_active(False)
    wait_until(lambda: not appearance.chooser.get_mapped())
    wait_until(lambda: Store(path).load().panel_frame_color == "#e64895")
    panel.close()
    editor.open_control_panel()
    panel = editor.panel
    wait_until(panel.get_mapped)
    assert abs(panel.get_opacity() - .73) < .005 and panel.appearance.frame_color == "#e64895"
    panel.options_button.set_active(True)
    panel.appearance.reset.emit("clicked")
    panel.appearance.opacity.set_value(100)
    panel.close()
    saved = Store(path).load()
    assert saved.panel_opacity == 100 and not saved.panel_frame_color
    editor.open_control_panel()
    panel = editor.panel
    wait_until(lambda: panel.get_mapped() and panel.buttons[("keys", 0)].get_width() > 0)
    assert panel.get_opacity() == 1 and not panel.appearance.reset.get_sensitive()
    print("Adjusted opacity and frame color live, kept the editor opaque, and saved and reset appearance")
    return panel


def check_auto_hide(editor, panel, path, glib, wait_until):
    from streamlux.model import Store

    def key(index):
        return panel.buttons[("keys", index)]

    def allow_dismissal_time():
        elapsed = []
        glib.timeout_add(160, lambda: elapsed.append(True) or glib.SOURCE_REMOVE)
        wait_until(lambda: elapsed)

    panel.options_button.set_active(True)
    panel.hide_after_action.set_active(True)
    assert Store(path).load().panel_hide_after_action
    panel.options_button.set_active(False)

    key(1).emit("clicked")
    wait_until(lambda: panel.title_text.get_label().endswith(" · Scenes"))
    assert editor.panel_visible
    editor.deck_page.folder_exit_ms = 300
    key(0).emit("clicked")
    assert editor.deck_page.name == "Scenes"
    wait_until(lambda: not editor.panel_visible)
    assert panel.automatically_hidden and editor.workspace.brightness == 35
    wait_until(lambda: editor.deck_page.name == "Home")
    editor.open_control_panel()

    key(3).emit("clicked")
    wait_until(lambda: any(run.position == 1 for run in editor.sequences.active.values()))
    allow_dismissal_time()
    assert editor.sequences.active and editor.panel_visible and editor.workspace.brightness == 35
    wait_until(lambda: not editor.panel_visible)
    assert not editor.sequences.active and editor.workspace.brightness == 10
    editor.open_control_panel()
    key(5).emit("clicked")
    wait_until(lambda: any("Broken sequence stopped" in message and error for message, error in editor.activity))
    allow_dismissal_time()
    assert editor.panel_visible

    pressed = SimpleNamespace(set_state=lambda _state: None)
    panel.key_pressed(pressed, 1, 0, 0, panel.layout.columns)
    wait_until(lambda: editor.workspace.brightness == 55)
    allow_dismissal_time()
    assert editor.panel_visible
    panel.key_released(pressed, 1, 0, 0, panel.layout.columns)
    wait_until(lambda: not editor.panel_visible)
    editor.open_control_panel()

    request = SimpleNamespace(callback=None)
    with patch.object(editor.window_actions, "close_windows", return_value=request):
        key(6).emit("clicked")
        allow_dismissal_time()
        assert editor.panel_visible and request.callback is not None
        request.callback(None)
        wait_until(lambda: not editor.panel_visible)
        editor.open_control_panel()

        key(6).emit("clicked")
        editor.toggle_control_panel()
        editor.open_control_panel()
        request.callback(None)
        allow_dismissal_time()
        assert editor.panel_visible

    print("Auto-hide waited for the sequence, hold release and desktop delivery, preserved folder return, "
          "and left the panel open after failure or manual reopening")


def warp_x11(session, point):
    warp = session.xcb.xcb_warp_pointer
    warp.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int16, ctypes.c_int16,
                     ctypes.c_uint16, ctypes.c_uint16, ctypes.c_int16, ctypes.c_int16]
    warp(session.connection, 0, session.root, 0, 0, 0, 0, *point)
    session.flush()


def check_pointer_leave(editor, panel, path, glib, wait_until):
    from streamlux.model import Store

    motion = panel.pointer_motion
    pointer_inside = False

    def wait_ms(duration):
        elapsed = []
        glib.timeout_add(duration, lambda: elapsed.append(True) or glib.SOURCE_REMOVE)
        wait_until(lambda: elapsed)

    def move(inside):
        nonlocal pointer_inside
        if panel.x11 is not None:
            cx, cy = panel.x11.window_center(panel.xid)
            point = (cx, cy) if inside else (1350 if cx < 680 else 10, 870 if cy < 440 else 10)
            warp_x11(panel.x11, point)
            wait_until(lambda: motion.contains_pointer() == inside)
        else:
            pointer_inside = inside
            motion.notify("contains-pointer")

    panel.hide_after_action.set_active(False)
    panel.hide_on_leave.set_active(True)
    assert Store(path).load().panel_hide_on_leave
    simulated = panel.x11 is None
    if simulated:
        patcher = patch.object(motion, "contains_pointer", side_effect=lambda: pointer_inside)
        patcher.start()
    try:
        move(True)
        move(False)
        assert panel.pointer_leave_source is not None
        move(True)
        wait_ms(290)
        assert panel.get_visible() and panel.pointer_leave_source is None

        panel.options_button.set_active(True)
        move(False)
        wait_ms(290)
        assert panel.get_visible() and panel.pointer_leave_source is None
        move(True)
        panel.options_button.set_active(False)

        panel.buttons[("keys", 3)].emit("clicked")
        move(False)
        wait_ms(300)
        assert editor.sequences.active and panel.get_visible()
        wait_until(lambda: not panel.get_visible())
        assert panel.automatically_hidden and not editor.sequences.active

        editor.open_control_panel()
        wait_until(panel.get_mapped)
        wait_ms(290)
        assert panel.get_visible()
        move(True)
        move(False)
        wait_until(lambda: not panel.get_visible())
        editor.open_control_panel()
        wait_until(panel.get_mapped)
        panel.hide_on_leave.set_active(False)
    finally:
        if simulated:
            patcher.stop()
    print("Pointer departure respected the return grace period, open settings and a running sequence")


def check_docking(panel, path, wait_until, output_change):
    from streamlux.model import PANEL_DOCKS, Store

    dock = panel.dock
    editor = panel.owner
    if output_change:
        assert dock.layer is not None and len(dock.monitors) == 2
    assert not dock.monitor_picker.get_sensitive()
    dock.position_picker.set_selected(PANEL_DOCKS.index("top-left"))
    wait_until(dock.monitor_picker.get_sensitive)
    if dock.layer is not None:
        shell = dock.layer
        wait_until(lambda: shell.get_anchor(panel, shell.Edge.TOP) and shell.get_anchor(panel, shell.Edge.LEFT))
        assert not shell.get_anchor(panel, shell.Edge.BOTTOM)
        assert shell.get_keyboard_mode(panel) == shell.KeyboardMode.NONE
        assert shell.get_exclusive_zone(panel) == 0
    else:
        wait_until(lambda: x11_at_dock(panel, "top-left"))

    if len(dock.choices) > 1:
        active = dock.display.get_monitor_at_surface(panel.get_surface())
        selected = next((index for index, (_, _, monitor) in enumerate(dock.choices)
                         if monitor is not None and monitor != active), 1)
        connector, _, monitor = dock.choices[selected]
        dock.monitor_picker.set_selected(selected)
        wait_until(lambda: dock.target == monitor)
        wait_until(lambda: dock.display.get_monitor_at_surface(panel.get_surface()) == monitor)
        assert Store(path).load().panel_display == connector
        if output_change:
            assert connector.startswith("Virtual-")
            environment = dict(os.environ, QT_QPA_PLATFORM="wayland")
            subprocess.run(["kscreen-doctor", f"output.{connector}.disable"], env=environment, check=True)
            wait_until(lambda: panel.get_mapped() and dock.target is None and len(dock.monitors) == 1)
            assert Store(path).load().panel_display == connector
            subprocess.run(["kscreen-doctor", f"output.{connector}.enable"], env=environment, check=True)
            wait_until(lambda: dock.target is not None and dock.target.get_connector() == connector)
            wait_until(lambda: panel.get_mapped() and dock.display.get_monitor_at_surface(panel.get_surface()) == dock.target)
            print("Returned to the selected display after a virtual disconnect and reconnect")
            check_compact_display(panel, wait_until, connector, environment)
        editor.workspace.panel_display = "disconnected-display-fixture"
        dock.sync()
        assert "(disconnected)" in dock.monitor_picker.get_selected_item().get_string()
        assert dock.target is None
        if dock.layer is not None:
            assert dock.layer.get_monitor(panel) is None
        dock.monitor_picker.set_selected(selected)

    dock.position_picker.set_selected(PANEL_DOCKS.index("bottom-right"))
    if dock.layer is not None:
        wait_until(lambda: shell.get_anchor(panel, shell.Edge.BOTTOM) and shell.get_anchor(panel, shell.Edge.RIGHT))
        assert not shell.get_anchor(panel, shell.Edge.LEFT)
    else:
        wait_until(lambda: x11_at_dock(panel, "bottom-right"))
        surface = panel.get_surface()
        width, height = surface.get_width(), surface.get_height()
        panel.set_default_size(width + 40, height + 20)
        wait_until(lambda: surface.get_width() > width and x11_at_dock(panel, "bottom-right"))
    assert Store(path).load().panel_dock == "bottom-right"
    editor.toggle_control_panel()
    editor.open_control_panel()
    wait_until(panel.get_mapped)
    if dock.layer is not None:
        assert shell.get_anchor(panel, shell.Edge.BOTTOM) and shell.get_anchor(panel, shell.Edge.RIGHT)
        assert shell.get_monitor(panel) == dock.target
    else:
        wait_until(lambda: x11_at_dock(panel, "bottom-right"))
    print(f"Docked at both corners, retained placement on reopening, and checked {len(dock.choices) - 1} selectable displays")


def check_compact_display(panel, wait_until, connector, environment):
    from streamlux.ui import Gtk

    dock = panel.dock
    before_width = panel.get_width()
    panel.key_sizes["large"].set_active(True)
    control = panel.buttons[("keys", 26)]
    scroller = control.get_ancestor(Gtk.ScrolledWindow)

    def fits():
        monitor = dock.target
        if not panel.get_mapped() or monitor is None:
            return False
        area = monitor.get_geometry()
        surface = panel.get_surface()
        return surface.get_width() <= area.width and surface.get_height() <= area.height

    try:
        subprocess.run(["kscreen-doctor", f"output.{connector}.scale.3"], env=environment, check=True)
        wait_until(lambda: dock.target.get_geometry().width < 500)
        wait_until(fits)
        panel.options_button.set_active(True)
        wait_until(lambda: fits() and panel.hide_empty.get_mapped())
        horizontal, vertical = scroller.get_hadjustment(), scroller.get_vadjustment()
        wait_until(lambda: horizontal.get_upper() > horizontal.get_page_size()
                   and vertical.get_upper() > vertical.get_page_size())
        wait_until(lambda: horizontal.get_value() == 0 and vertical.get_value() == 0)
        panel.find_button.emit("clicked")
        finder = panel.finder
        wait_until(finder.get_mapped)
        finder.search.set_text("pinned key 27")
        assert [match.title for match in finder.matches] == ["Pinned"]
        finder.search.emit("activate")
        wait_until(lambda: panel.finder is None and panel.reveal_tick is None)
        assert panel.highlighted_control is control and not panel.options_button.get_active()
        valid, bounds = control.compute_bounds(panel.panel_content)
        assert valid
        center = (bounds.get_x() + bounds.get_width() / 2, bounds.get_y() + bounds.get_height() / 2)
        assert all(adjustment.get_value() <= coordinate < adjustment.get_value() + adjustment.get_page_size()
                   for adjustment, coordinate in zip((horizontal, vertical), center, strict=True))
        assert fits() and panel.pages["next"].get_mapped()
        control.emit("clicked")
        assert panel.owner.deck_brightness(panel.view) == 42
    finally:
        panel.options_button.set_active(False)
        panel.key_sizes["standard"].set_active(True)
        subprocess.run(["kscreen-doctor", f"output.{connector}.scale.1"], env=environment, check=True)
    wait_until(lambda: panel.get_mapped() and dock.target.get_geometry().width >= 1000
               and panel.get_width() >= before_width)
    print("A wide control grid fit a small display and kept its settings, navigation, and far key reachable")


def x11_at_dock(panel, position):
    surface = panel.get_surface()
    monitor = panel.get_display().get_monitor_at_surface(surface)
    if monitor is None:
        return False
    area = monitor.get_workarea()
    scale = monitor.get_scale_factor()
    extents = panel.x11.values(panel.xid, "_NET_FRAME_EXTENTS")
    left, right, top, bottom = extents if len(extents) == 4 else (0, 0, 0, 0)
    cx, cy = panel.x11.window_center(panel.xid)
    width, height = (value * surface.get_scale_factor() for value in (surface.get_width(), surface.get_height()))
    if position == "top-left":
        return (abs(cx - width // 2 - left - (area.x + 24) * scale) <= 3
                and abs(cy - height // 2 - top - (area.y + 24) * scale) <= 3)
    return (abs(cx + (width + 1) // 2 + right - (area.x + area.width - 24) * scale) <= 3
            and abs(cy + (height + 1) // 2 + bottom - (area.y + area.height - 24) * scale) <= 3)


def check_pointer(panel, path, wait_until, output_change=False):
    from streamlux.model import PANEL_DOCKS, Store
    from streamlux.panel_pointer import near_pointer

    editor, dock = panel.owner, panel.dock
    dock.position_picker.set_selected(PANEL_DOCKS.index("pointer"))
    wait_until(lambda: Store(path).load().panel_dock == "pointer")
    editor.toggle_control_panel()
    if dock.layer is not None:
        editor.open_control_panel()
        assert panel.opening and not panel.get_visible()
        editor.toggle_control_panel()
        assert not panel.opening and not panel.get_visible()
        editor.open_control_panel()
        wait_until(lambda: panel.get_mapped() and dock.pointer is not None and dock.layer_size != (0, 0))
        output, point, bounds = dock.pointer
        assert dock.target.get_connector() == output
        wait_until(lambda: dock.display.get_monitor_at_surface(panel.get_surface()) == dock.target)
        expected = near_pointer(point, bounds, dock.layer_size, 12)
        shell = dock.layer
        assert shell.get_margin(panel, shell.Edge.LEFT) + bounds[0] == expected[0]
        assert shell.get_margin(panel, shell.Edge.TOP) + bounds[1] == expected[1]
        assert shell.get_keyboard_mode(panel) == shell.KeyboardMode.NONE
        if output_change:
            check_pointer_output_change(panel, wait_until)
    else:
        x11 = panel.x11
        for point, after in (((70, 65), True), ((1320, 860), False)):
            warp_x11(x11, point)
            editor.open_control_panel()
            wait_until(lambda point=point: panel.get_mapped() and dock.pointer == point)

            def at_pointer(point=point, after=after):
                cx, cy = x11.window_center(panel.xid)
                surface = panel.get_surface()
                width, height = surface.get_width(), surface.get_height()
                if after:
                    return abs(cx - width // 2 - point[0] - 12) <= 4 and abs(cy - height // 2 - point[1] - 12) <= 4
                return abs(cx + width // 2 - point[0] + 12) <= 4 and abs(cy + height // 2 - point[1] + 12) <= 4

            wait_until(at_pointer)
            assert x11.input_focus() != panel.xid
            editor.toggle_control_panel()
        editor.open_control_panel()
        wait_until(panel.get_mapped)
    print("Summoned the controls beside the live pointer without grabbing keyboard focus")


def check_pointer_output_change(panel, wait_until):
    dock = panel.dock
    old_output = dock.target.get_connector()
    remaining = next(monitor.get_connector() for monitor in dock.monitors if monitor != dock.target)
    assert old_output.startswith("Virtual-") and remaining.startswith("Virtual-")
    environment = dict(os.environ, QT_QPA_PLATFORM="wayland")
    panel.hide_on_leave.set_active(True)
    panel.pointer_visited = True
    try:
        subprocess.run(["kscreen-doctor", f"output.{old_output}.disable"], env=environment, check=True)
        wait_until(lambda: len(dock.monitors) == 1)
        wait_until(lambda: panel.get_mapped() and dock.target is not None
                   and dock.target.get_connector() == remaining and dock.pointer is not None
                   and dock.pointer[0] == remaining)
        assert dock.display.get_monitor_at_surface(panel.get_surface()) == dock.target
    finally:
        subprocess.run(["kscreen-doctor", f"output.{old_output}.enable"], env=environment, check=True)
        panel.hide_on_leave.set_active(False)
    wait_until(lambda: len(dock.monitors) == 2)
    wait_until(lambda: panel.get_mapped() and dock.target is not None
               and dock.target.get_connector() == remaining)
    print("Near-pointer controls sampled the surviving output and kept their position after reconnection")

    before_scale = dock.pointer
    before_width = dock.target.get_geometry().width

    def positioned_after_scale():
        target = dock.target
        point = dock.pointer
        return (panel.get_mapped() and target is not None and point is not None and point != before_scale
                and point[0] == target.get_connector() and point[2][2] <= target.get_geometry().width
                and dock.display.get_monitor_at_surface(panel.get_surface()) == target)

    try:
        subprocess.run(["kscreen-doctor", f"output.{remaining}.scale.1.5"], env=environment, check=True)
        wait_until(lambda: dock.monitor_by_connector(remaining).get_geometry().width < before_width)
        wait_until(positioned_after_scale)
    finally:
        subprocess.run(["kscreen-doctor", f"output.{remaining}.scale.1"], env=environment, check=True)
    wait_until(lambda: panel.get_mapped() and dock.monitor_by_connector(remaining).get_geometry().width == before_width)
    print("Near-pointer controls stayed reachable after changing display scale")


def check_x11_focus(panel, work, wait_until):
    from gi.repository import Graphene

    assert panel.x11 is not None
    session = panel.x11
    from gi.repository import GdkX11

    window = GdkX11.X11Surface.get_xid(panel.get_surface())
    hints = session.values(window, "WM_HINTS")
    assert hints[0] & 1 and hints[1] == 0
    assert session.atom("WM_TAKE_FOCUS") not in session.values(window, "WM_PROTOCOLS")
    if session.values(session.root, "_NET_SUPPORTED"):
        above = session.atom("_NET_WM_STATE_ABOVE")
        wait_until(lambda: above in session.values(window, "_NET_WM_STATE"))
    recipient_id, receipt = work / "recipient.txt", work / "keyboard.txt"
    receiver = subprocess.Popen([sys.executable, "-c", RECIPIENT, str(recipient_id), str(receipt)])
    lib = ctypes.CDLL("libX11.so.6")
    xtest = ctypes.CDLL("libXtst.so.6")
    pointer = ctypes.c_void_p
    xid = ctypes.c_ulong
    xid_pointer = ctypes.POINTER(xid)
    lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    lib.XOpenDisplay.restype = pointer
    lib.XCloseDisplay.argtypes = [pointer]
    lib.XMoveWindow.argtypes = [pointer, ctypes.c_ulong, ctypes.c_int, ctypes.c_int]
    lib.XSetInputFocus.argtypes = [pointer, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    lib.XTranslateCoordinates.argtypes = [pointer, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                                         ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                                         ctypes.POINTER(ctypes.c_ulong)]
    lib.XSync.argtypes = [pointer, ctypes.c_int]
    lib.XQueryTree.argtypes = [pointer, xid, xid_pointer, xid_pointer, ctypes.POINTER(xid_pointer),
                               ctypes.POINTER(ctypes.c_uint)]
    lib.XFree.argtypes = [pointer]
    xtest.XTestFakeMotionEvent.argtypes = [pointer, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
    xtest.XTestFakeButtonEvent.argtypes = [pointer, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
    display = lib.XOpenDisplay(None)

    def aim(index):
        key = panel.buttons[("keys", index)]
        valid, position = key.compute_point(panel, Graphene.Point().init(key.get_width() / 2, key.get_height() / 2))
        assert valid
        x, y, child = ctypes.c_int(), ctypes.c_int(), ctypes.c_ulong()
        lib.XTranslateCoordinates(display, window, session.root, int(position.x), int(position.y),
                                  ctypes.byref(x), ctypes.byref(y), ctypes.byref(child))
        assert xtest.XTestFakeMotionEvent(display, -1, x, y, 0)

    try:
        wait_until(recipient_id.exists)
        target = int(recipient_id.read_text())
        lib.XMoveWindow(display, target, 925, 600)
        lib.XSync(display, 0)
        lib.XSetInputFocus(display, target, 1, 0)
        lib.XSync(display, 0)
        wait_until(panel.target_focused)
        aim(2)
        assert xtest.XTestFakeButtonEvent(display, 1, 1, 0)
        assert xtest.XTestFakeButtonEvent(display, 1, 0, 0)
        lib.XSync(display, 0)
        wait_until(receipt.exists)
        assert receipt.read_text() == "Ctrl+F7"
        focused = session.input_focus()
        if focused != target:
            # GTK can direct X input to its child focus window.
            root, parent, children, count = xid(), xid(), xid_pointer(), ctypes.c_uint()
            assert lib.XQueryTree(display, focused, ctypes.byref(root), ctypes.byref(parent),
                                  ctypes.byref(children), ctypes.byref(count))
            if children:
                lib.XFree(children)
            assert parent.value == target, (focused, parent.value, target)
        aim(panel.layout.columns)
        assert xtest.XTestFakeButtonEvent(display, 1, 1, 0)
        lib.XSync(display, 0)
        try:
            wait_until(lambda: panel.owner.workspace.brightness == 55)
        finally:
            assert xtest.XTestFakeButtonEvent(display, 1, 0, 0)
            lib.XSync(display, 0)
    finally:
        if display:
            lib.XCloseDisplay(display)
        if receiver.poll() is None:
            receiver.terminate()
        receiver.wait(timeout=5)


if __name__ == "__main__":
    main()
