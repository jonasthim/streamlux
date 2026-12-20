"""Exercise GTK input and recovery with a disconnectable Stream Deck transport."""

import argparse
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def exercise_session_lock(win, deck, wait_until, sequence):
    from streamlux.model import Store
    from streamlux.session_lock import (
        LOGIN,
        LOGIN_PATH,
        MANAGER,
        PROPERTIES,
        SESSION,
        SessionLock,
        SystemSleep,
    )
    from streamlux.ui import Gio, GLib

    interfaces = Gio.DBusNodeInfo.new_for_xml(f"""<node>
      <interface name="{MANAGER}">
        <method name="GetSessionByPID"><arg type="u" direction="in"/><arg type="o" direction="out"/></method>
        <method name="GetSession"><arg type="s" direction="in"/><arg type="o" direction="out"/></method>
      </interface>
      <interface name="{SESSION}">
        <property name="User" type="(uo)" access="read"/>
        <property name="Type" type="s" access="read"/>
        <property name="LockedHint" type="b" access="read"/>
      </interface>
    </node>""")
    client = Gio.bus_get_sync(Gio.BusType.SESSION)
    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    service = Gio.DBusConnection.new_for_address_sync(os.environ["DBUS_SESSION_BUS_ADDRESS"], flags)
    session = LOGIN_PATH + "/session/fixture"
    other_session = LOGIN_PATH + "/session/other"
    locked = False

    def resolve(_bus, _sender, _path, _interface, method, parameters, invocation):
        if method == "GetSessionByPID":
            assert parameters.unpack() == (os.getpid(),)
            path = other_session
        else:
            path = session
        invocation.return_value(GLib.Variant("(o)", (path,)))

    def property_value(_bus, _sender, path, _interface, key):
        return {
            "User": GLib.Variant("(uo)", (os.getuid(), LOGIN_PATH + "/user/fixture")),
            "Type": GLib.Variant("s", "wayland" if path == session else "tty"),
            "LockedHint": GLib.Variant("b", locked),
        }[key]

    def name(method):
        arguments = GLib.Variant("(su)", (LOGIN, 0)) if method == "RequestName" else GLib.Variant("(s)", (LOGIN,))
        service.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                          method, arguments, None, Gio.DBusCallFlags.NONE, 1500, None)

    def set_locked(value, path=session):
        nonlocal locked
        if path == session:
            locked = value
        service.emit_signal(None, path, PROPERTIES, "PropertiesChanged",
                            GLib.Variant("(sa{sv}as)", (SESSION, {"LockedHint": GLib.Variant("b", value)}, [])))

    service.register_object(LOGIN_PATH, interfaces.interfaces[0], resolve)
    service.register_object(session, interfaces.interfaces[1], None, property_value)
    service.register_object(other_session, interfaces.interfaces[1], None, property_value)
    view = win.deck_view
    win.system_sleep_watch.close()
    win.system_sleep_watch = SystemSleep(win.system_sleep_changed, connection=client)
    try:
        with patch("streamlux.ui.SessionLock", side_effect=lambda callback: SessionLock(callback, connection=client)):
            win.saver_on_lock.set_active(True)
        wait_until(lambda: win.saver_lock_status.get_text() == "Session lock status is unavailable")
        assert Store(win.store.path).load().screensaver.on_lock and not win.hardware.sleeping
        name("RequestName")
        wait_until(lambda: win.saver_lock_status.get_text() == "Session lock detection is active")

        win.trigger(sequence("Queued before lock", "-10", "1000"), 1, deck=True)
        assert win.sequences.active
        set_locked(True)
        wait_until(lambda: win.session_locked and win.hardware.sleeping and win.hardware.last_brightness == 26)
        assert not win.sequences.active and view.screensaver_source is not None
        assert not win.wake_button.get_visible() and not win.saver_test.get_sensitive()
        deck.key_callback(deck, 1, True)
        deck.dial_callback(deck, 3, SimpleNamespace(name="TURN"), 1)
        deck.touch_callback(deck, SimpleNamespace(name="SHORT"), {"x": 799, "y": 45})
        wait_until(lambda: ("keys", 1) in view.locked_presses)
        win.set_deck_sleep(False)
        win.trigger(sequence("Blocked during lock", "-10", "1"), 1, deck=True)
        set_locked(False, other_session)
        assert win.hardware.sleeping and win.workspace.brightness == 74 and not win.sequences.active

        name("ReleaseName")
        wait_until(lambda: win.saver_lock_status.get_text() == "Waiting for a confirmed unlock")
        assert win.session_locked and win.hardware.sleeping
        locked = False
        name("RequestName")
        wait_until(lambda: not win.session_locked and not win.hardware.sleeping and win.hardware.last_brightness == 74)
        assert view.screensaver_source is None and win.workspace.brightness == 74
        deck.key_callback(deck, 1, True)
        deck.key_callback(deck, 1, False)
        wait_until(lambda: not view.locked_presses)
        assert win.workspace.brightness == 74
        deck.key_callback(deck, 1, True)
        deck.key_callback(deck, 1, False)
        wait_until(lambda: win.workspace.brightness == 75)
        win.brightness.set_value(74)

        win.set_deck_sleep(True)
        set_locked(True)
        wait_until(lambda: win.session_locked)
        set_locked(False)
        wait_until(lambda: not win.session_locked)
        assert win.hardware.sleeping
        win.wake_button.emit("clicked")
        wait_until(lambda: not win.hardware.sleeping and win.hardware.last_brightness == 74)

        set_locked(True)
        wait_until(lambda: win.session_locked and win.hardware.sleeping)
        old_connection = win.hardware.session
        deck.close()
        win.scan(now=True)
        win.scan(now=True)
        wait_until(lambda: win.hardware.deck is deck and win.hardware.session is not old_connection
                   and win.hardware.sleeping and win.hardware.last_brightness == 26)
        set_locked(False)
        wait_until(lambda: not win.session_locked and not win.hardware.sleeping and win.hardware.last_brightness == 74)

        set_locked(True)
        wait_until(lambda: win.session_locked and win.hardware.sleeping and win.hardware.last_brightness == 26)
        service.emit_signal(None, LOGIN_PATH, MANAGER, "PrepareForSleep", GLib.Variant("(b)", (True,)))
        wait_until(lambda: win.system_sleeping)
        service.emit_signal(None, LOGIN_PATH, MANAGER, "PrepareForSleep", GLib.Variant("(b)", (False,)))
        wait_until(lambda: not win.system_sleeping and win.hardware.last_brightness == 26)
        assert win.session_locked and win.hardware.sleeping
        assert win.hardware.input_locked and view.lock_sleep_session is win.hardware.session
        set_locked(False)
        wait_until(lambda: not win.session_locked and not win.hardware.sleeping and win.hardware.last_brightness == 74)
    finally:
        win.saver_on_lock.set_active(False)
        service.close_sync()


def exercise_dial_arrangement(win, wait_until):
    import json
    from copy import deepcopy

    from streamlux.model import Binding, DialStack, Profile, Store
    from streamlux.ui import Gtk

    profile = Profile("Dial arrangement", preview_model="Stream Deck + XL")
    page = profile.page
    turns = {"press": Binding("set_brightness", "Restore", "55"),
             "cw": Binding("brightness", "Raise", "7"), "ccw": Binding("brightness", "Lower", "3")}
    page.dials.update({f"0:{mode}": binding for mode, binding in turns.items()})
    stack = DialStack([deepcopy(turns), {"press": Binding("mute", "Speakers")}], selected=1, show_indicator=False)
    page.dial_stacks["1"] = stack
    profile.pinned.dials["3:press"] = Binding("hotkey", "Pinned", "Ctrl+C")
    profile.pinned.dials["5:press"] = Binding("mute")
    page.dials["5:press"] = Binding("volume", "Local override", "5")
    win.workspace.profiles.append(profile)
    win.workspace.profile_id = profile.id
    win.refresh()
    initial_brightness = win.workspace.brightness

    def arrange(index):
        win.pick("dials", f"{index}:press")
        child = win.editor.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.Button) and child.get_label() == "Arrange dial":
                break
            child = child.get_next_sibling()
        assert child is not None, "Missing Arrange dial button"
        child.emit("clicked")
        dialog = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Arrange dial")
        wait_until(dialog.get_mapped)
        return dialog, dialog.get_content_area().get_last_child()

    def select(picker, index):
        names = [item.get_string() for item in picker.get_model()]
        assert all(not name.startswith(("Dial 4 ", "Dial 6 ")) for name in names), names
        picker.set_selected(next(i for i, name in enumerate(names) if name.startswith(f"Dial {index + 1} ")))

    dialog, picker = arrange(0)
    select(picker, 2)
    dialog.response(Gtk.ResponseType.YES)
    assert win.selection == ("dials", "2:press")
    assert all(page.dial_binding(2, mode) == action for mode, action in turns.items())
    assert page.dial_binding(2, "cw") is not page.dial_binding(0, "cw")

    payload = json.dumps([win.drag_token, profile.id, page.id, "dials", 0])
    assert not win.drop_dial(payload, 3)
    assert not win.drop_dial(payload, 5)
    dialog, picker = arrange(0)
    select(picker, 1)
    assert dialog.get_widget_for_response(Gtk.ResponseType.OK).get_label() == "Swap dials"
    assert not dialog.get_widget_for_response(Gtk.ResponseType.YES).get_sensitive()
    dialog.response(Gtk.ResponseType.OK)
    assert page.dial_stacks["0"] is stack and "1" not in page.dial_stacks
    assert all(page.dial_binding(1, mode) == action for mode, action in turns.items())
    win.change_history(True)
    assert win.page.dial_stacks["1"] == stack and "0" not in win.page.dial_stacks
    win.change_history(False)
    assert win.page.dial_stacks["0"] == stack and "1" not in win.page.dial_stacks

    dialog, picker = arrange(3)
    select(picker, 4)
    assert not dialog.get_widget_for_response(Gtk.ResponseType.OK).get_sensitive()
    dialog.response(Gtk.ResponseType.YES)
    assert win.page.dial_binding(4, "press") == profile.pinned.dials["3:press"]
    win.change_history(True)
    assert not win.page.has_dial(4)

    dialog, picker = arrange(0)
    select(picker, 4)
    dialog.response(Gtk.ResponseType.YES)
    saved = Store(win.store.path).load().profile
    assert saved.page.dial_stacks["4"] == saved.page.dial_stacks["0"] == stack
    assert win.page.dial_stacks["4"] is not win.page.dial_stacks["0"]
    assert saved.pinned.dials == profile.pinned.dials and saved.page.dials["5:press"].title == "Local override"
    assert win.workspace.brightness == initial_brightness


def exercise_dial_clipboard(win):
    from PIL import Image

    from streamlux.importer import store_image
    from streamlux.model import Binding, DialStack, Page, Profile, Store
    from streamlux.ui import Gtk

    source = Profile("Source dials", preview_model="Stream Deck +")
    root = source.page
    folder = Page("Cue folder", parent=root.id)
    nested = Page("Notes", parent=folder.id)
    other = Page("Unrelated page")
    same_profile_target = Page("Other deck page")
    source.pages.extend((folder, nested, other, same_profile_target))
    folder.keys.update({"0,0": Binding("back"), "1,0": Binding("page", value=nested.id)})
    nested.keys["0,0"] = Binding("page", "Return to deck", root.id)
    pixels = io.BytesIO()
    Image.new("RGB", (4, 4), "navy").save(pixels, format="PNG")
    image = store_image(win.store.images, pixels.getvalue())
    stack = DialStack([
        {"press": Binding("page", "Open cue folder", folder.id, image),
         "cw": Binding("volume", "Raise", "7"), "ccw": Binding("volume", "Lower", "3")},
        {"press": Binding("page", "Unrelated page", other.id)},
    ], selected=1, show_indicator=False)
    source.pinned.dial_stacks["0"] = stack

    recipient = Profile("Recipient dials", preview_model="Stream Deck +")
    target = recipient.page
    recipient.pinned.dials["3:press"] = Binding("mute", "Pinned output")
    win.workspace.profiles.extend((source, recipient))

    def select_profile(profile):
        win.workspace.profile_id = profile.id
        win.refresh()

    def sharing_button(index, name):
        win.pick("dials", f"{index}:press")
        child = win.editor.get_first_child()
        while child is not None and not (
                isinstance(child, Gtk.MenuButton) and child.get_label() == "Share action"):
            child = child.get_next_sibling()
        assert child is not None
        item = child.get_popover().get_child().get_first_child()
        while item is not None:
            if isinstance(item, Gtk.Button) and item.get_label() == name:
                return item
            item = item.get_next_sibling()
        raise AssertionError(f"Missing {name} in the dial editor")

    select_profile(source)
    sharing_button(0, "Copy dial").emit("clicked")
    stack.layers[0]["cw"].value = "99"
    folder.name = "Changed after copying"
    win.choose_page(same_profile_target)
    sharing_button(2, "Paste dial").emit("clicked")
    assert win.page.dial_stacks["2"].layers[1]["press"].value == other.id
    assert win.activity[-1][0] == "Pasted dial 3"
    select_profile(recipient)
    assert not sharing_button(3, "Paste dial").get_sensitive()
    sharing_button(1, "Paste dial").emit("clicked")
    assert win.selection == ("dials", "1:press")
    assert not sharing_button(1, "Paste dial").get_sensitive()

    copied = target.dial_stacks["1"]
    assert copied.selected == 1 and not copied.show_indicator
    assert (copied.layers[0]["cw"].value, copied.layers[0]["ccw"].value) == ("7", "3")
    assert copied.layers[0]["press"].image == image
    assert copied.layers[1]["press"].value == other.id
    assert "page shortcut" in win.activity[-1][0]
    new_folder = next(page for page in recipient.pages if page.id == copied.layers[0]["press"].value)
    new_nested = next(page for page in recipient.pages if page.id == new_folder.keys["1,0"].value)
    assert new_folder.name == "Cue folder"
    assert (new_folder.parent, new_nested.parent) == (target.id, new_folder.id)
    assert new_nested.keys["0,0"].value == target.id
    assert new_folder.id != folder.id and new_nested.id != nested.id
    win.trigger(copied.layers[0]["press"], 1)
    assert win.page.id == new_folder.id
    win.trigger(new_folder.keys["0,0"], 1)
    assert win.page.id == target.id

    sharing_button(2, "Paste dial").emit("clicked")
    second_folder = target.dial_stacks["2"].layers[0]["press"].value
    assert second_folder != new_folder.id
    win.change_history(True)
    assert not win.page.has_dial(2) and all(page.id != second_folder for page in win.profile.pages)
    win.change_history(False)
    saved = Store(win.store.path).load().profile
    assert saved.page.dial_stacks["2"].layers[0]["press"].value == second_folder
    assert any(page.id == second_folder and page.parent == target.id for page in saved.pages)
    assert saved.pinned.dials["3:press"].title == "Pinned output"


def exercise_home_assistant_setup(win, wait_until):
    from streamlux.model import Binding
    from streamlux.ui import Gtk

    profile, page = win.profile, win.page
    original = page.keys.get("0,0")
    page.keys["0,0"] = Binding("ha_toggle", value="light.desk")
    win.review_profile_setup()
    dialog = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Review profile setup")
    connect = next(widget for widget in dialog.get_content_area()
                   if isinstance(widget, Gtk.Button) and widget.get_label() == "Home Assistant settings")
    connect.emit("clicked")
    assert win.views.get_visible_child_name() == "settings"
    wait_until(lambda: (focus := win.get_focus()) is not None
               and (focus is win.home_assistant_url or focus.is_ancestor(win.home_assistant_url)))
    card = win.home_assistant_url.get_parent()
    save = next(widget for widget in card if isinstance(widget, Gtk.Button) and widget.get_label() == "Save connection")
    win.home_assistant_url.set_text("https://homeassistant.example.org")
    token = next(widget for widget in card if isinstance(widget, Gtk.PasswordEntry))
    token.set_text("draft-token")
    with patch.object(win.home_assistant, "save_connection") as request:
        save.emit("clicked")
        assert not save.get_sensitive()
        assert any(isinstance(widget, Gtk.Label) and widget.get_text() == "Checking Home Assistant connection…"
                   for widget in card)
        url, secret, dashboard, done = request.call_args.args
        assert (url, secret, dashboard) == ("https://homeassistant.example.org", "draft-token", "")
        done("Home Assistant rejected the access token")
        assert save.get_sensitive()
        assert any(isinstance(widget, Gtk.Label) and widget.get_text() == "Home Assistant rejected the access token"
                   for widget in card)

    win.home_assistant_url.set_text("")
    token.set_text("")
    if original is None:
        del page.keys["0,0"]
    else:
        page.keys["0,0"] = original
    assert win.profile is profile
    win.show_view("deck")
    print("Home Assistant profile setup opened connection settings and showed the result in place")


def exercise_launcher(win, deck, wait_until, executable):
    from streamlux.action_status import LauncherStatus
    from streamlux.model import Binding

    keys = win.deck_page.keys
    original = keys.get("0,0")
    keys["0,0"] = binding = Binding("app", "Fixture launcher", "dev.streamlux.FixtureLauncher.desktop")
    win.build_console()
    win.sync_deck_controls()
    editor_key, _ = win.editor_key_status["0,0"]
    win.open_control_panel()
    panel = win.panel
    wait_until(lambda: panel.get_mapped() and panel.buttons[("keys", 0)].get_tooltip_text())
    button = panel.buttons[("keys", 0)]
    wait_until(lambda: "Fixture launcher" in button.get_tooltip_text())
    idle_image = deck.key_images[0]
    with subprocess.Popen([executable, "20"]) as process:
        try:
            wait_until(lambda: win.key_status("0,0", binding) is LauncherStatus.RUNNING)
            wait_until(lambda: button.get_tooltip_text().endswith("Application running")
                       and editor_key.get_tooltip_text().endswith("Application running")
                       and deck.key_images[0] != idle_image)
        finally:
            process.terminate()
    wait_until(lambda: not button.get_tooltip_text().endswith("Application running")
               and not editor_key.get_tooltip_text().endswith("Application running")
               and deck.key_images[0] == idle_image)
    win.close_control_panel(panel)
    if original is None:
        del keys["0,0"]
    else:
        keys["0,0"] = original
    win.build_console()
    win.sync_deck_controls()
    assert not win.plugins.application_monitor.launchers and not win.plugins.application_monitor.timer
    print("Application launcher updated the key image and panel state when the process started and exited")


def exercise_native_controls(win, deck, wait_until):
    from PIL import Image

    from streamlux.action_picker import ActionPicker
    from streamlux.action_status import ClaudeStatus
    from streamlux.claude_sessions import ClaudeSession
    from streamlux.hardware import DIAL_LAYOUT_SIZE
    from streamlux.model import Binding, Page
    from streamlux.sequence_editor import SequenceEditor
    from streamlux.ui import GLib, Gtk

    profile, origin = win.deck_position(win.deck_view)
    destination = Page("Native navigation fixture")
    profile.pages.append(destination)
    win.navigate("page", destination.id, deck=True)
    assert win.deck_page is destination
    win.navigate("page_history", deck=True)
    assert win.deck_page is origin
    win.navigate("page", destination.id, deck=True)
    win.navigate("page_home", deck=True)
    assert win.deck_page is profile.pages[0]
    win.navigate("page", origin.id, deck=True)
    profile.pages.remove(destination)

    initial_strip = deck.strip
    playback = SimpleNamespace(callback=None)
    cover = win.store.path.with_name("fixture-cover.png")
    Image.new("RGB", (192, 192), "#237fbc").save(cover)
    title = "Fixture Track with a title long enough to extend past the entire touch strip " * 2
    media_labels = ("Track · Playing", "Seek", "Volume · 42%", "Shuffle off · Repeat off")
    with (patch.object(win.media, "track", return_value=(title, "Artist", cover.as_uri())),
          patch.object(win.media, "progress", return_value=.3),
          patch.object(win.media, "position_and_length", return_value=(30_000_000, 100_000_000)),
          patch.object(win.media, "track_identity", return_value=("fixture", "id", "Fixture Track")),
          patch.object(win.media, "can_preview_seek", return_value=True),
          patch.object(win.media, "strip_labels", return_value=media_labels) as labels,
          patch.object(win.media, "seek", return_value=playback) as seek,
          patch.object(win.media, "run", return_value=playback) as run):
        win.trigger(Binding("media_rack"), 1, deck=True)
        wait_until(lambda: deck.strip != initial_strip)
        wait_until(lambda: cover.as_uri() in win.media_artwork.cache and win.mixer.media_strip.strip.scrolling)
        assert win.strip_animation_source is not None
        win.open_control_panel()
        wait_until(lambda: win.panel is not None and 0 in win.panel.dial_feedback
                   and win.panel.dial_feedback[0][0].get_visible())
        turn = SimpleNamespace(name="TURN")
        deck.dial_callback(deck, 1, turn, 1)
        deck.dial_callback(deck, 1, turn, -2)
        wait_until(lambda: seek.call_count == 1)
        assert seek.call_args.args[2] == 20_000_000
        assert seek.call_args.args[0].settings.get("media_direct") is True
        push = SimpleNamespace(name="PUSH")
        feedback, preview = win.panel.dial_feedback[2]
        assert "Volume · 42%" in feedback.get_tooltip_text()
        initial_legend = preview.frame[80 * DIAL_LAYOUT_SIZE[0] * 3:]
        deck.dial_callback(deck, 2, push, True)
        deck.dial_callback(deck, 2, push, False)
        deck.dial_callback(deck, 3, turn, 2)
        deck.dial_callback(deck, 3, turn, -1)
        deck.dial_callback(deck, 3, push, True)
        deck.dial_callback(deck, 3, push, False)
        wait_until(lambda: run.call_count == 4)
        assert [(call.args[0].kind, call.args[1]) for call in run.call_args_list] == [
            ("media_mute", 1), ("media_repeat", 2), ("media_repeat", -1), ("media_shuffle", 1),
        ]
        assert all(call.args[0].settings.get("media_direct") is True for call in run.call_args_list)
        labels.return_value = (*media_labels[:2], "Volume · Muted", "Shuffle on · Repeat playlist")
        win.schedule_sync()
        wait_until(lambda: "Volume · Muted" in feedback.get_tooltip_text())
        assert preview.frame[80 * DIAL_LAYOUT_SIZE[0] * 3:] != initial_legend
        cover_key = 5
        assert win.deck_page.keys[win.layout.key_address_at(cover_key)].kind == "media_cover"

        def shows_album_cover():
            with Image.open(io.BytesIO(deck.key_images[cover_key])) as image:
                red, green, blue = image.convert("RGB").getpixel((36, 36))
                return red < 50 and 110 <= green <= 140 and blue > 165

        wait_until(shows_album_cover)
        wait_until(lambda: win.panel.rendered.get(cover_key, ("",))[0].startswith(title))
        win.close_control_panel(win.panel)
        deck.key_callback(deck, 7, True)
        deck.key_callback(deck, 7, False)
        wait_until(lambda: win.mixer is None)
        wait_until(lambda: win.strip_animation_source is None)

        authored = Page("Authored media dial", dials={"1:cw": Binding("brightness", value="5")})
        profile.pages.append(authored)
        win.choose_page(authored)
        win.pick("dials", "1:press")

        def editor_widgets(widget):
            for child in widget:
                yield child
                if isinstance(child, Gtk.Box):
                    yield from editor_widgets(child)

        def editor_button(text):
            return next(widget for widget in editor_widgets(win.editor)
                        if isinstance(widget, Gtk.Button) and widget.get_label() == text)

        picker = next(widget for widget in win.editor if isinstance(widget, ActionPicker))
        picker.set_selected([choice.name for choice in picker.choices].index("Media player dial"))
        role = next(widget for widget in editor_widgets(win.editor) if isinstance(widget, Gtk.DropDown)
                    and isinstance(widget.get_model(), Gtk.StringList) and widget.get_model().get_string(0) == "Track")
        role.set_selected(1)
        step = next(widget for widget in editor_widgets(role.get_parent()) if isinstance(widget, Gtk.SpinButton))
        step.set_value(7)
        editor_button("Media player · Automatic").emit("clicked")
        dialog = next(item for item in Gtk.Window.list_toplevels() if item.get_title() == "Choose media player")
        players = next(widget for widget in editor_widgets(dialog.get_content_area()) if isinstance(widget, Gtk.DropDown))
        model = players.get_model()
        players.set_selected(next(index for index in range(model.get_n_items())
                                  if model.get_string(index).startswith("Spotify")))
        dialog.response(Gtk.ResponseType.OK)
        editor_button("Save binding").emit("clicked")
        authored = profile.page
        assert authored.dials["1:press"].settings == {"media_player": "spotify", "media_dial_role": "seek"}
        assert authored.dials["1:press"].value == "7"
        assert authored.dials["1:cw"].kind == "brightness"
        assert win.deck_controls(win.deck_view, profile, authored).dial_binding(1, "ccw").value == "7"

        override = next(widget for widget in editor_widgets(win.editor) if isinstance(widget, Gtk.CheckButton)
                        and widget.get_label() == "Replace existing turn assignments")
        override.set_active(True)
        editor_button("Save binding").emit("clicked")
        authored = profile.page
        assert "1:cw" not in authored.dials
        assert win.deck_controls(win.deck_view, profile, authored).dial_binding(1, "cw").kind == "media_seek"
        assert win.media_strip_for(win.deck_view, 1).binding.settings["media_player"] == "spotify"
        seek.reset_mock()
        deck.dial_callback(deck, 1, turn, -2)
        deck.dial_callback(deck, 1, push, True)
        deck.dial_callback(deck, 1, push, False)
        wait_until(lambda: seek.call_count == 1)
        assert seek.call_args.args[2] == 16_000_000
        assert seek.call_args.args[0].settings.get("media_player") == "spotify"
        editor_button("Create dial stack").emit("clicked")
        authored = profile.page
        first = authored.dial_stacks["1"].layers[0]
        assert first["press"].kind == "media_restart"
        assert first["cw"].kind == first["ccw"].kind == "media_seek"
        win.choose_page(origin)
        win.profile.pages.remove(authored)
        print("Native media dial authoring saved its player and step, preserved overrides, and committed a signed seek")

    room = Binding("ha_room", value="Office")
    hub = win.home_assistant
    requests = []

    def request(payload, callback, *, available=None):
        requests.append((payload, callback))

    room_targets = {"Office": {"light.desk": "Desk lamp"}}
    light = {"entity_id": "light.desk", "state": "on", "attributes": {"friendly_name": "Office fixture", "brightness": 108}}
    with (patch.object(hub, "rooms", side_effect=lambda done: done(room_targets, None)),
          patch.object(hub, "states", {}),
          patch.object(hub, "observe"), patch.object(hub, "request", side_effect=request),
          patch.object(hub, "url", "http://127.0.0.1"), patch.object(hub, "token", "fixture")):
        hub.state_snapshot([{**light, "state": "off"}], None)
        win.trigger(room, 1, deck=True)
        wait_until(lambda: win.mixer is not None)
        assert win.deck_page.dial_binding(0, "press").title == "Desk lamp"
        win.open_control_panel()
        panel = win.panel
        wait_until(lambda: panel.get_mapped() and panel.dial_feedback.get(0) and panel.dial_feedback[0][1].frame)
        feedback, preview = panel.dial_feedback[0]
        assert "Desk lamp · off" in feedback.get_tooltip_text()
        before, before_usb = preview.frame, deck.strip
        hub.state_snapshot([light], None)
        wait_until(lambda: "Desk lamp · on · 42%" in feedback.get_tooltip_text()
                   and preview.frame != before and deck.strip != before_usb)
        wait_until(lambda: "Desk lamp\non · 42%" in panel.rendered.get(0, ("",))[0])
        win.close_control_panel(panel)
        deck.dial_callback(deck, 0, SimpleNamespace(name="TURN"), -1)
        wait_until(lambda: len(requests) == 1)
        assert requests[0][0]["service_data"] == {"brightness_step_pct": -10}
        requests[0][1](None, None)
        deck.touch_callback(deck, SimpleNamespace(name="LONG"), {"x": 85, "y": 45})
        wait_until(lambda: len(requests) == 2)
        assert requests[1][0]["service_data"] == {"brightness_pct": 100}
        requests[1][1](None, None)
        win.navigate("back", deck=True)
        editor = SequenceEditor(win, [Binding("ha_on", value="light.desk"),
                                      Binding("ha_brightness", value="light.desk", settings={"ha_step": 17})],
                                lambda *_: None)
        try:
            draft = Binding("sequence", "Lighting sequence", steps=editor.read_steps(validate=True))
            stored = Binding.from_data(asdict(draft))
            assert [step.kind for step in stored.steps] == ["ha_on", "ha_brightness"]
            assert stored.steps[1].settings["ha_step"] == 17
        finally:
            editor.destroy()
        win.trigger(stored, 1, deck=True, device=win.deck_view)
        wait_until(lambda: len(requests) == 3)
        assert requests[2][0]["service"] == "turn_on" and requests[2][0]["service_data"] == {}
        assert next(iter(win.sequences.active.values())).position == 1
        requests[2][1](None, None)
        wait_until(lambda: len(requests) == 4)
        assert requests[3][0]["service_data"] == {"brightness_step_pct": 17}
        requests[3][1](None, "Fixture server rejected the light")
        wait_until(lambda: not win.sequences.active and any("Lighting sequence stopped at step 2" in line
                                                           for line, _ in win.activity))
    assert win.deck_page is origin

    exercise_inline_rooms(win, deck, origin, wait_until)

    question = "Which branch should have the release build and the changes to the deployment notes?"
    session = ClaudeSession("30458b02-a38e-4e78-9ff2-b2b1ef349070", "Release work", "/tmp",
                            "Waiting", question, 12, 0, ((123, "fixture"),))
    def refresh_sessions(done=None):
        if done is not None:
            GLib.idle_add(lambda: done((session,)) or GLib.SOURCE_REMOVE)

    with (patch.object(win.claude_sessions, "refresh", side_effect=refresh_sessions),
          patch.object(win.claude_sessions, "sessions", (session,)),
          patch.object(win, "open_claude_session", return_value=None) as open_session):
        win.trigger(Binding("claude_rack"), 1, deck=True)
        binding = win.deck_page.dial_binding(0, "press")
        assert binding.value == session.identity
        assert win.key_status("0,0", binding) is ClaudeStatus.WAITING
        win.open_control_panel()
        panel = win.panel
        wait_until(lambda: panel.get_mapped() and panel.dial_feedback.get(0)
                   and panel.dial_feedback[0][1].frame)
        feedback, preview = panel.dial_feedback[0]
        assert question in feedback.get_tooltip_text()
        assert ClaudeStatus.WAITING.value in panel.buttons[("keys", 0)].get_tooltip_text()
        initial = preview.frame
        initial_usb = deck.strip
        detail = 58 * DIAL_LAYOUT_SIZE[0] * 3
        wait_until(lambda: preview.frame[detail:] != initial[detail:] and deck.strip != initial_usb)
        win.close_control_panel(panel)
        win.navigate("back", deck=True)
        wait_until(lambda: win.strip_animation_source is None)
        previous = origin.dials.get("0:press")
        origin.dials["0:press"] = binding
        win.build_console()
        _, editor_preview = win.editor_dial_feedback[0]
        assert question in editor_preview.get_tooltip_text()
        initial = editor_preview.frame
        wait_until(lambda: editor_preview.frame[detail:] != initial[detail:])
        if previous is None:
            del origin.dials["0:press"]
        else:
            origin.dials["0:press"] = previous
        win.build_console()
        win.sync_deck_controls()
        wait_until(lambda: win.strip_animation_source is None)
        print("Claude Code showed a waiting badge and scrolled the question on USB, the panel and editor")
        win.pick("keys", "1,0")
        controls = list(win.editor)
        actions = next(widget for widget in controls if isinstance(widget, ActionPicker))
        actions.set_selected([choice.name for choice in actions.choices].index("Open Claude Code session"))
        choose = next(widget for widget in controls if isinstance(widget, Gtk.Button) and widget.get_label() == "Choose session")
        choose.emit("clicked")
        dialog = next(item for item in Gtk.Window.list_toplevels() if item.get_title() == "Choose Claude Code session")
        picker = next(widget for content in dialog.get_content_area() for widget in content
                      if isinstance(widget, Gtk.DropDown))
        wait_until(lambda: picker.get_model() is not None)
        assert "Release work" in picker.get_model().get_string(1)
        picker.set_selected(1)
        dialog.response(Gtk.ResponseType.OK)
        assert any(isinstance(widget, Gtk.Entry) and widget.get_text() == session.identity for widget in controls)
        win.trigger(binding, 1, deck=True)
        wait_until(lambda: open_session.call_count == 1)
        assert open_session.call_args.args[0] is session

    exercise_inline_claude(win, deck, origin, wait_until, session)
    exercise_claude_usage(win, deck, origin, wait_until, session)

    old_binding = origin.keys.get("0,0")
    power_binding = origin.keys["0,0"] = Binding("session_shutdown")
    win.sync_deck_controls()
    with patch.object(win.session_actions, "run", return_value=SimpleNamespace(wait_async=lambda *_: None)) as run:
        win.open_control_panel()
        panel = win.panel
        wait_until(lambda: panel.get_mapped() and panel.buttons[("keys", 0)].get_tooltip_text().endswith("Hold to confirm"))
        key = panel.buttons[("keys", 0)]
        gesture = next(item for item in key.observe_controllers() if isinstance(item, Gtk.GestureClick))

        def usb_power_armed():
            with Image.open(io.BytesIO(deck.key_images[0])) as image:
                red, green, _ = image.convert("RGB").getpixel((59, 57))
                return green > red + 25

        deck.key_callback(deck, 0, True)
        deck.key_callback(deck, 0, False)
        wait_until(lambda: not win.deck_view.key_gestures.pending)
        run.assert_not_called()
        deck.key_callback(deck, 0, True)
        wait_until(usb_power_armed)
        origin.keys["0,0"] = Binding("session_restart")
        deck.key_callback(deck, 0, False)
        wait_until(lambda: not win.deck_view.key_gestures.pending and not usb_power_armed())
        run.assert_not_called()
        origin.keys["0,0"] = power_binding
        win.sync_deck_controls()

        deck.key_callback(deck, 0, True)
        wait_until(lambda: usb_power_armed())
        run.assert_not_called()
        deck.key_callback(deck, 0, False)
        wait_until(lambda: run.call_count == 1)
        run.assert_called_once_with("session_shutdown")
        wait_until(lambda: not usb_power_armed())

        gesture.emit("pressed", 1, 8, 8)
        wait_until(lambda: key.get_tooltip_text().endswith("Release to confirm"))
        gesture.emit("released", 1, -8, 8)
        wait_until(lambda: key.get_tooltip_text().endswith("Hold to confirm"))
        assert run.call_count == 1
        gesture.emit("pressed", 1, 8, 8)
        wait_until(lambda: key.get_tooltip_text().endswith("Release to confirm"))
        gesture.emit("released", 1, 8, 8)
        wait_until(lambda: run.call_count == 2)
        win.close_control_panel(panel)
    if old_binding is None:
        del origin.keys["0,0"]
    else:
        origin.keys["0,0"] = old_binding
    win.sync_deck_controls()
    print("Native controls exercised media scrub, room dials, light sequences, Claude session selection, navigation and power confirmation")
    exercise_page_mixer(win, deck, origin, wait_until)


def exercise_starter_profile(win, deck, wait_until):
    from streamlux.ui import Gtk

    def create(name, template_index):
        win.new_profile()
        dialog = next(item for item in Gtk.Window.list_toplevels() if item.get_title() == "New profile")
        form = dialog.get_content_area().get_first_child()
        entry = next(item for item in form if isinstance(item, Gtk.Entry))
        template = next(item for fields in form if isinstance(fields, Gtk.Box) for item in fields
                        if isinstance(item, Gtk.DropDown))
        assert template.get_selected() == 0
        entry.set_text(name)
        template.set_selected(template_index)
        dialog.response(Gtk.ResponseType.OK)

    original = win.profile.id
    create("Blank fixture", 0)
    assert len(win.profile.pages) == 1 and not win.profile.page.keys and not win.profile.page.dials
    win.change_history(True)
    assert win.profile.id == original
    create("Starter fixture", 1)
    starter = win.profile
    home = starter.page
    names = ("Mixer", "Media", "Home Assistant", "Claude Code", "Desktop")
    assert starter.preview_model == "Stream Deck +"
    assert [page.name for page in starter.pages] == ["Home", *names]
    assert all(binding.kind != "plugin" for binding in starter.bindings())
    assert win.store.load().profile == starter

    def key(index):
        deck.key_callback(deck, index, True)
        deck.key_callback(deck, index, False)

    for index, (page, dial_kind) in enumerate(zip(starter.pages[1:], (
            "audio_mixer_channel", "media_dial", "ha_room_channel", "claude_session_channel", None), strict=True)):
        key(index)
        wait_until(lambda: win.deck_page is page)
        if dial_kind is None:
            assert not page.dials
        else:
            assert [page.dial_binding(dial, "press").kind for dial in range(4)] == [dial_kind] * 4
        key(0)
        wait_until(lambda: win.deck_page is home)

    win.change_history(True)
    assert win.profile.id == original
    assert all(profile.id != starter.id for profile in win.workspace.profiles)
    win.change_history(False)
    assert win.profile == starter
    win.change_history(True)
    print("New profile created an editable Plus starter and opened all five native control pages")


def exercise_linked_page_creation(win, deck, wait_until):
    from streamlux.model import Binding
    from streamlux.profile_setup import STREAMCONTROLLER_PAGE
    from streamlux.ui import Gtk

    def widgets(root):
        while root is not None:
            yield root
            yield from widgets(root.get_first_child())
            root = root.get_next_sibling()

    start = win.page
    original = start.keys.get("0,0")
    missing = Binding("page", "Voice chat", settings={STREAMCONTROLLER_PAGE: "Voice chat"})
    start.keys["0,0"] = missing
    win.review_profile_setup()
    dialog = next(item for item in Gtk.Window.list_toplevels() if item.get_title() == "Review profile setup")
    row = next(item for item in widgets(dialog.get_content_area().get_first_child())
               if isinstance(item, Gtk.Label) and "Original StreamController destination · Voice chat" in item.get_text())
    row.get_parent().get_parent().emit("clicked")
    assert win.selection == ("keys", "0,0")
    hint = next(item for item in win.editor if isinstance(item, Gtk.Label)
                and item.get_text() == "Original destination · Voice chat")
    assert hint.get_visible()
    target = next(item for item in win.editor if isinstance(item, Gtk.DropDown)
                  and isinstance(model := item.get_model(), Gtk.StringList) and model.get_n_items()
                  and model.get_string(model.get_n_items() - 1) == "Create a page…")
    assert target.get_selected_item().get_string() == "Choose a destination"
    page_count = len(win.profile.pages)
    save = next(item for item in win.editor if isinstance(item, Gtk.Button) and item.get_label() == "Save binding")
    save.emit("clicked")
    assert len(win.profile.pages) == page_count and start.keys["0,0"] == missing
    target.set_selected(target.get_model().get_n_items() - 1)
    name = next(item for item in win.editor if isinstance(item, Gtk.Entry)
                and item.get_placeholder_text() == "New page name")
    assert name.get_visible() and name.get_text() == "Voice chat"
    assert len(win.profile.pages) == page_count and start.keys["0,0"] == missing

    save.emit("clicked")
    destination = win.profile.pages[-1]
    assert destination.name == "Voice chat"
    assert start.keys["0,0"] == Binding("page", "Voice chat", destination.id)
    assert win.store.load().profile.pages[-1] == destination
    deck.key_callback(deck, 0, True)
    deck.key_callback(deck, 0, False)
    wait_until(lambda: win.page is destination)
    deck.key_callback(deck, 0, True)
    deck.key_callback(deck, 0, False)
    wait_until(lambda: win.page is start)

    win.change_history(True)
    assert len(win.profile.pages) == page_count and win.page.keys["0,0"] == missing
    win.change_history(False)
    assert win.profile.pages[-1] == destination
    assert win.page.keys["0,0"].value == destination.id
    win.change_history(True)
    if original is None:
        win.page.keys.pop("0,0")
    else:
        win.page.keys["0,0"] = original
    print("Created and linked an imported missing destination in one undoable edit")


def exercise_page_mixer(win, deck, origin, wait_until):
    from streamlux.audio_editor import MixerOptions
    from streamlux.audio_monitor import audio_target
    from streamlux.model import Binding, Page
    from streamlux.ui import Gtk

    fixture = Page("Mixer dials", keys={"0,0": Binding("page", "Home", origin.id)},
                   dials={f"{index}:press": Binding("audio_mixer_channel") for index in (0, 1, 3)})
    win.profile.pages.append(fixture)
    monitor = win.audio_monitor
    applications = {"music": ("Music", ""), "game": ("Game", ""), "silent": ("Silent", "")}
    hidden = {"game": {"label": "Game", "mode": "hidden"}}

    def dial(index, mode):
        controls = win.deck_controls(win.deck_view, win.deck_profile, win.deck_page)
        return controls.dial_binding(index, mode)

    def options():
        return next(field for field in win.editor if isinstance(field, MixerOptions) and field.get_visible())

    def save():
        next(child for child in win.editor if isinstance(child, Gtk.Button)
             and child.get_label() == "Save binding").emit("clicked")

    with (patch.object(monitor, "watch"), patch.object(monitor, "applications", applications),
          patch.object(monitor, "playing", frozenset({"music", "game"})),
          patch.object(win.audio_devices, "control", side_effect=lambda *a, **k: SimpleNamespace(callback=None))
          as control):
        win.choose_page(fixture)
        assert audio_target(dial(0, "cw")) == ("input", "")
        assert audio_target(dial(3, "cw")) == ("output", "")
        win.pick("dials", "1:press")
        field = options()
        field.microphone.set_active(False)
        field.active_only.set_active(True)
        field.channels.channels = hidden
        field.step.set_value(9)
        save()
        assert win.page.mixer_settings["mixer_channels"] == hidden
        assert audio_target(dial(0, "cw")) == ("output", "")
        assert audio_target(dial(1, "ccw")) == "music"
        assert dial(3, "cw") is None
        turn = SimpleNamespace(name="TURN")
        deck.dial_callback(deck, 1, turn, -1)
        deck.dial_callback(deck, 1, turn, 1)
        wait_until(lambda: control.call_count == 2)
        assert [(call.args[0].value, call.args[1]) for call in control.call_args_list] == [("9", -1), ("9", 1)]
        win.pick("dials", "3:press")
        assert options().step.get_value_as_int() == 9
        assert win.store.load().profile.page.mixer_settings == win.page.mixer_settings
        win.change_history(True)
        assert not win.page.mixer_settings and audio_target(dial(0, "cw")) == ("input", "")
        win.change_history(False)
        assert win.page.mixer_settings["mixer_step"] == 9 and audio_target(dial(1, "cw")) == "music"

        win.pick("dials", "3:press")
        options().channels.channels = {"music": {"label": "Music", "mode": "last"}}
        save()
        assert audio_target(dial(0, "cw")) == ("output", "")
        assert audio_target(dial(1, "cw")) == "game"
        assert audio_target(dial(3, "cw")) == "music"

        deck.key_callback(deck, 0, True)
        deck.key_callback(deck, 0, False)
        wait_until(lambda: win.deck_page.id == origin.id)
        assert not win.page.mixer_settings
        win.profile.pages = [page for page in win.profile.pages if page.id != fixture.id]
    win.sync_deck_controls()
    print("Page mixer options controlled both turn directions, hid channels and survived undo and reload")


def exercise_claude_usage(win, deck, origin, wait_until, session):
    from dataclasses import replace

    from streamlux.model import Binding
    from streamlux.ui import GLib, Gtk

    saved = origin.keys.get("0,0")
    origin.keys["0,0"] = Binding("claude_usage", "My usage")
    recorded = replace(session, tokens=4800, input_tokens=40_250)

    def refresh(done=None):
        if done is not None:
            GLib.idle_add(lambda: done(win.claude_sessions.sessions) or GLib.SOURCE_REMOVE)

    def usage_chooser():
        win.pick("keys", "0,0")
        controls = list(win.editor)
        next(widget for widget in controls if isinstance(widget, Gtk.Button)
             and widget.get_label() == "Choose session").emit("clicked")
        dialog = next(item for item in Gtk.Window.list_toplevels() if item.get_title() == "Choose Claude Code session")
        picker = next(widget for content in dialog.get_content_area() for widget in content
                      if isinstance(widget, Gtk.DropDown))
        wait_until(lambda: picker.get_model() is not None)
        save = next(widget for widget in controls if isinstance(widget, Gtk.Button)
                    and widget.get_label() == "Save binding")
        return dialog, picker, save

    with (patch.object(win.claude_sessions, "refresh", side_effect=refresh),
          patch.object(win.claude_sessions, "sessions", (recorded,))):
        win.sync_deck_controls()
        win.open_control_panel()
        panel = win.panel
        key = panel.buttons[("keys", 0)]
        if panel.get_mapped():
            panel.queue_sync()
        wait_until(lambda: panel.get_mapped() and "4,800 recent output tokens" in (key.get_tooltip_text() or ""))
        assert "My usage" in key.get_tooltip_text() and "1 waiting" in key.get_tooltip_text()
        assert "40,250 input tokens" in key.get_tooltip_text()
        before = deck.key_images[0]
        win.claude_sessions.sessions = (replace(recorded, state="Idle", question="", tokens=5200),)
        win.refresh_claude_sessions()
        wait_until(lambda: "5,200 recent output tokens" in key.get_tooltip_text() and deck.key_images[0] != before)
        win.on_panel_input(panel, "keys", 0, "press", True)
        win.on_panel_input(panel, "keys", 0, "press", False)
        wait_until(lambda: any(message.startswith("5,200 recent output tokens") for message, _ in win.activity))
        selected = replace(recorded, identity="7d22d016-3918-4dd4-9255-6d3ecdcc1eca", title="Mixer fixture",
                           tokens=712, input_tokens=14_250, processes=())
        win.claude_sessions.sessions = (*win.claude_sessions.sessions, selected)
        dialog, picker, save = usage_chooser()
        assert picker.get_model().get_string(0) == "All recent sessions"
        picker.set_selected(2)
        dialog.response(Gtk.ResponseType.OK)
        save.emit("clicked")
        assert win.store.load().profile.page.keys["0,0"].value == selected.identity
        summary = "Mixer fixture · Saved · 712 recent output tokens"
        wait_until(lambda: summary in key.get_tooltip_text())
        win.on_panel_input(panel, "keys", 0, "press", True)
        win.on_panel_input(panel, "keys", 0, "press", False)
        wait_until(lambda: any(message.startswith(summary) for message, _ in win.activity))
        win.claude_sessions.sessions = (recorded,)
        win.refresh_claude_sessions()
        wait_until(lambda: "Selected Claude Code session is unavailable" in key.get_tooltip_text())
        dialog, picker, save = usage_chooser()
        assert picker.get_selected_item().get_string().startswith("Unavailable session")
        dialog.response(Gtk.ResponseType.OK)
        save.emit("clicked")
        assert win.store.load().profile.page.keys["0,0"].value == selected.identity
        dialog, picker, save = usage_chooser()
        picker.set_selected(0)
        dialog.response(Gtk.ResponseType.OK)
        save.emit("clicked")
        wait_until(lambda: "4,800 recent output tokens" in key.get_tooltip_text())
        win.close_control_panel(panel)

    if saved is not None:
        origin.keys["0,0"] = saved
    else:
        origin.keys.pop("0,0", None)
    win.sync_deck_controls()
    print("Claude usage showed live totals and could be scoped to a specific local session")


def exercise_inline_claude(win, deck, origin, wait_until, waiting):
    from dataclasses import replace

    from streamlux.model import Binding, Page

    working = replace(waiting, identity="plateau", title="Working fixture", state="Working", question="")
    idle = replace(working, identity="junction", title="Idle fixture", state="Idle")
    saved = replace(waiting, identity="archive", title="Saved fixture", processes=())
    session_key = Binding("claude_session", "Session 1", settings={"claude_slot": 1, "claude_running_only": True})
    page = Page("Session dials", keys={"0,0": session_key, "1,0": Binding("page", value=origin.id)}, dials={
        "0:press": Binding("claude_session_channel"),
        "1:press": Binding("volume", value="5"),
        "2:press": Binding("claude_rack", "Open Claude Code sessions"),
    })
    win.profile.pages.append(page)
    view = win.deck_view
    pending = []

    def refresh(done=None):
        if done is not None:
            pending.append(done)

    def dial(index):
        return win.deck_controls(view, win.deck_profile, win.deck_page).dial_binding(index, "press")

    with (patch.object(win.claude_sessions, "refresh", side_effect=refresh),
          patch.object(win.claude_sessions, "sessions", (saved, waiting, working, idle)),
          patch.object(win, "open_claude_session", return_value=None) as focus):
        win.choose_page(page)
        assert dial(0).value == waiting.identity and dial(2).value == working.identity
        assert dial(1) is page.dials["1:press"]
        win.open_control_panel()
        panel = win.panel
        wait_until(lambda: panel.get_mapped() and panel.dial_feedback.get(0)
                   and waiting.question in panel.dial_feedback[0][0].get_tooltip_text())
        win.claude_sessions.sessions = (working, saved, idle, waiting)
        win.refresh_claude_sessions()
        assert dial(0).value == waiting.identity and dial(2).value == working.identity
        strip = deck.strip
        deck.touch_callback(deck, SimpleNamespace(name="DRAG"), {"x": 180, "x_out": 40})
        wait_until(lambda: dial(0).value == idle.identity and deck.strip != strip)
        assert dial(2) is None and win.deck_page is page and win.mixer is None
        win.panel_dial_touch(panel, 0, (45, 93), hold=False)
        wait_until(lambda: dial(2) is not None and dial(2).value == working.identity)
        win.panel_dial_touch(panel, 2, (80, 46), hold=False)
        wait_until(lambda: len(pending) == 1)
        pending.pop()(win.claude_sessions.sessions)
        focus.assert_called_once()
        assert focus.call_args.args[0] is working and focus.call_args.kwargs["focus_only"]

        deck.dial_callback(deck, 0, SimpleNamespace(name="PUSH"), True)
        deck.dial_callback(deck, 0, SimpleNamespace(name="PUSH"), False)
        wait_until(lambda: len(pending) == 1)
        win.claude_sessions.sessions = (replace(waiting, processes=()), working, idle)
        win.refresh_claude_sessions()
        pending.pop()(win.claude_sessions.sessions)
        assert focus.call_count == 1 and dial(0) is None and dial(2).value == working.identity

        newcomer = replace(working, identity="concourse", title="New fixture")
        win.claude_sessions.sessions = (newcomer, working, idle)
        win.refresh_claude_sessions()
        assert dial(0).value == newcomer.identity and win.claude_binding_session(session_key) is newcomer
        deck.key_callback(deck, 0, True)
        deck.key_callback(deck, 0, False)
        wait_until(lambda: len(pending) == 1)
        replacement = replace(newcomer, identity="platform", title="Replacement fixture")
        win.claude_sessions.sessions = (replacement, idle, working)
        win.refresh_claude_sessions()
        pending.pop()(win.claude_sessions.sessions)
        assert focus.call_count == 1 and dial(0).value == replacement.identity and dial(2).value == working.identity

        deck.key_callback(deck, 1, True)
        deck.key_callback(deck, 1, False)
        wait_until(lambda: win.deck_page is origin)
        assert view.claude_dials is None
        win.close_control_panel(panel)
        win.profile.pages.remove(page)
    print("Claude session dials paged through live sessions and dismissed a stopped session without resuming it")


def exercise_inline_rooms(win, deck, origin, wait_until):
    from streamlux.action_status import RoomStatus
    from streamlux.model import Binding, Page

    hub = win.home_assistant
    rooms = {
        "Office": {"light.desk": "Desk lamp", "switch.monitor": "Monitor", "light.shelf": "Shelf lamp"},
        "Hall": {"light.entry": "Entry lamp"},
    }
    reads, commands = [], []
    office = Binding("ha_room", "Office", "card:office")
    hall = Binding("ha_room", "Hall", "card:hall")
    navigation = Binding("page", value=origin.id)
    page = Page("Room dials", keys={"0,0": office, "1,0": hall, "2,0": navigation}, dials={
        "0:press": Binding("ha_room_channel", value=office.value),
        "1:press": Binding("volume", value="5"),
        "2:press": Binding("ha_room", "Open Home Assistant room", office.value),
    })
    win.profile.pages.append(page)
    view = win.deck_view
    turn, push = SimpleNamespace(name="TURN"), SimpleNamespace(name="PUSH")

    def select(index):
        deck.key_callback(deck, index, True)
        deck.key_callback(deck, index, False)

    def reply(index):
        reads[index][0](rooms, None)

    def dial(index):
        return win.deck_controls(view, win.deck_profile, win.deck_page).dial_binding(index, "press")

    with (patch.object(hub, "rooms", side_effect=lambda done, *, available: reads.append((done, available))),
          patch.object(hub, "observe"),
          patch.object(hub, "request", side_effect=lambda payload, done, **_: commands.append((payload, done))),
          patch.object(hub, "url", "http://127.0.0.1"), patch.object(hub, "token", "fixture")):
        win.choose_page(page)
        wait_until(lambda: len(reads) == 1)
        assert dial(0) is None and dial(2) is None and dial(1) is page.dials["1:press"]
        reply(0)
        assert win.deck_page is page and win.mixer is None
        assert dial(0).value == "light.desk" and dial(2).value == "switch.monitor"
        assert win.key_status("0,0", office, device=view) is RoomStatus.SELECTED
        assert not commands
        win.open_control_panel()
        panel = win.panel
        wait_until(lambda: panel.get_mapped() and panel.dial_feedback.get(0)
                   and "Desk lamp" in panel.dial_feedback[0][0].get_tooltip_text())
        first_frame = panel.dial_feedback[0][1].frame
        initial_strip = deck.strip

        deck.touch_callback(deck, SimpleNamespace(name="DRAG"), {"x": 180, "x_out": 40})
        wait_until(lambda: dial(0).value == "light.shelf" and dial(2) is None
                   and deck.strip != initial_strip and panel.dial_feedback[0][1].frame != first_frame)
        assert win.deck_page is page
        win.panel_dial_touch(panel, 0, (45, 93), hold=False)
        wait_until(lambda: dial(0).value == "light.desk")
        win.panel_dial_touch(panel, 2, (80, 46), hold=False)
        wait_until(lambda: len(commands) == 1)
        assert commands[0][0]["service"] == "toggle" and commands[0][0]["target"] == {"entity_id": "switch.monitor"}
        commands[0][1](None, None)

        deck.dial_callback(deck, 0, push, True)
        select(1)
        wait_until(lambda: len(reads) == 2 and dial(0) is None)
        select(0)
        wait_until(lambda: len(reads) == 3)
        assert not reads[1][1]() and reads[2][1]()
        reply(2)
        reply(1)
        deck.dial_callback(deck, 0, push, False)
        assert dial(0).value == "light.desk" and len(commands) == 1
        select(1)
        wait_until(lambda: len(reads) == 4)
        reply(3)
        assert dial(0).value == "light.entry" and dial(2) is None
        assert win.key_status("1,0", hall, device=view) is RoomStatus.SELECTED
        assert win.key_status("0,0", office, device=view) is None
        assert win.deck_page is page and win.mixer is None

        for ticks, expected in ((2, 20), (-1, -10)):
            count = len(commands)
            deck.dial_callback(deck, 0, turn, ticks)
            wait_until(lambda: len(commands) == count + 1)
            assert commands[-1][0]["target"] == {"entity_id": "light.entry"}
            assert commands[-1][0]["service_data"] == {"brightness_step_pct": expected}
            commands[-1][1](None, None)
        deck.touch_callback(deck, SimpleNamespace(name="LONG"), {"x": 85, "y": 45})
        wait_until(lambda: len(commands) == 4)
        assert commands[-1][0]["service_data"] == {"brightness_pct": 100}
        commands[-1][1](None, None)

        select(0)
        wait_until(lambda: len(reads) == 5)
        select(2)
        wait_until(lambda: win.deck_page is origin)
        assert not reads[4][1]()
        reply(4)
        assert view.room_dials is None
        win.choose_page(page)
        wait_until(lambda: len(reads) == 6)
        reply(5)
        assert dial(0).value == "light.entry" and len(commands) == 4
        win.close_control_panel(panel)
        win.choose_page(origin)
        win.profile.pages.remove(page)
    print("Room dials changed in place, paged, and ignored late room lookups")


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
    executable = directory / "fixture-launcher"
    shutil.copy2(shutil.which("sleep"), executable)
    applications = directory / "data/applications"
    applications.mkdir(parents=True)
    os.environ["XDG_DATA_HOME"] = str(applications.parent)
    (applications / "dev.streamlux.FixtureLauncher.desktop").write_text(
        f'[Desktop Entry]\nType=Application\nName=Fixture launcher\nExec="{executable}" 20\n'
    )

    from PIL import Image, ImageDraw
    from StreamDeck.Transport.Transport import TransportError
    from test_hardware import Deck

    from streamlux.actions import switch_next
    from streamlux.audio_editor import AudioField
    from streamlux.backup import export_backup, read_backup
    from streamlux.elgato_export import prepare_elgato_profile
    from streamlux.hardware import IDLE, Hardware
    from streamlux.importer import read_profiles
    from streamlux.action_picker import ActionPicker
    from streamlux.model import Binding, Page, Profile, Store
    from streamlux.title_style import TitleStyle
    from streamlux.title_style_editor import TitleStyleField
    from streamlux.ui import Application, GLib, Gtk
    from streamlux.volume_controller import ELGATO_VOLUME_ACTION, VOLUME_OUTPUT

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

    def descendants(parent, kind):
        child = parent.get_first_child()
        while child is not None:
            if isinstance(child, kind):
                yield child
            yield from descendants(child, kind)
            child = child.get_next_sibling()

    from streamlux import __version__
    from streamlux.release_check import RELEASES, version_key
    settings = win.views.get_child_by_name("settings")
    assert any(item.get_text() == f"Version {__version__}" for item in descendants(settings, Gtk.Label))
    release_button = next(item for item in descendants(settings, Gtk.Button) if item.get_label() == "Check for updates")
    release_link = next(item for item in descendants(settings, Gtk.LinkButton) if item.get_uri() == RELEASES)
    include_previews = next(item for item in descendants(settings, Gtk.CheckButton) if item.get_label() == "Include prereleases")
    assert include_previews.get_active() == (not version_key(__version__)[3])
    include_previews.set_active(False)
    with patch("streamlux.ui.latest_release", return_value="v99.0.0") as check:
        release_button.emit("clicked")
        assert not release_button.get_sensitive() and not include_previews.get_sensitive()
        wait_until(release_button.get_sensitive)
        check.assert_called_once_with(False)
        assert release_link.get_uri() == f"{RELEASES}/tag/v99.0.0"
        assert release_link.get_label() == "View update"
    include_previews.set_active(True)
    assert release_link.get_uri() == RELEASES
    with patch("streamlux.ui.latest_release", side_effect=OSError("offline")) as check:
        release_button.emit("clicked")
        wait_until(release_button.get_sensitive)
        check.assert_called_once_with(True)
        assert include_previews.get_sensitive() and release_link.get_uri() == RELEASES
        assert any("Could not check for updates" in item.get_text() for item in descendants(settings, Gtk.Label))

    def sequence(name, amount, delay="450"):
        return Binding("sequence", name, steps=[Binding("delay", value=delay), Binding("brightness", value=amount)])

    def editor_fields(kind):
        widget = win.editor.get_first_child()
        while widget is not None:
            if isinstance(widget, kind):
                yield widget
            widget = widget.get_next_sibling()

    def editor_button(name):
        candidates = list(editor_fields(Gtk.Button))
        for box in editor_fields(Gtk.Box):
            widget = box.get_first_child()
            while widget is not None:
                if isinstance(widget, Gtk.Button):
                    candidates.append(widget)
                widget = widget.get_next_sibling()
        return next(widget for widget in candidates if name in {widget.get_label(), widget.get_tooltip_text()})

    def select_action(picker, name):
        picker.set_selected([choice.name for choice in picker.choices].index(name))

    wait_until(lambda: win.get_mapped() and win.hardware.deck is original)
    assert desktop in type(win.get_display()).__name__.casefold()
    GLib.source_remove(win.tick_source)
    win.tick_source = None
    exercise_home_assistant_setup(win, wait_until)
    exercise_native_controls(win, original, wait_until)
    exercise_launcher(win, original, wait_until, executable)
    win.deck_page.keys.update({
        "0,0": Binding("key_gestures", steps=[Binding(), Binding(), Binding("brightness", value="10")]),
        "1,0": sequence("Unplug sequence", "20"),
        "2,0": sequence("Switch sequence", "20", "1100"),
    })
    original.key_callback(original, 0, True)
    original.key_callback(original, 1, True)
    win.trigger(sequence("Editor sequence", "-5", "750"), 1, ("keys", "3,0"))
    wait_until(lambda: bool(win.deck_view.key_gestures.pending) and len(win.sequences.active) == 2)

    # The reader closed the handle first. The periodic USB inventory has yet to refresh.
    original.close()
    wait_until(lambda: not win.deck_view.key_gestures.pending and not win.sequences.active)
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

    win.deck_page.keys["0,0"] = Binding("sleep_deck")
    win.deck_page.keys["1,0"] = Binding("brightness", value="1")
    win.deck_page.dials["3:press"] = Binding("brightness", value="3")
    win.deck_page.dials["3:cw"] = Binding("brightness", value="4")

    def black(payload):
        with Image.open(io.BytesIO(payload)) as frame:
            return frame.convert("RGB").getbbox() is None

    def sleep():
        other.key_callback(other, 0, True)
        other.key_callback(other, 0, False)
        wait_until(lambda: win.hardware.sleeping and win.hardware.last_brightness == 0)
        assert len(other.key_images) == 8 and all(map(black, other.key_images.values())) and black(other.strip)
        assert win.wake_button.get_visible()

    sleep()
    win.brightness.set_value(73)
    with patch.object(win.plugins, "event", wraps=win.plugins.event) as events:
        other.key_callback(other, 1, True)
        other.key_callback(other, 1, False)
        wait_until(lambda: not win.hardware.sleeping and win.hardware.last_brightness == 73)
        events.assert_not_called()
    assert win.workspace.brightness == 73 and not black(other.key_images[1]) and not black(other.strip)
    other.key_callback(other, 1, True)
    other.key_callback(other, 1, False)
    wait_until(lambda: win.workspace.brightness == 74)

    sleep()
    other.dial_callback(other, 3, SimpleNamespace(name="TURN"), 2)
    wait_until(lambda: not win.hardware.sleeping and win.hardware.last_brightness == 74)
    sleep()
    other.touch_callback(other, SimpleNamespace(name="SHORT"), {"x": 799, "y": 45})
    wait_until(lambda: not win.hardware.sleeping and win.hardware.last_brightness == 74)
    sleep()
    win.wake_button.emit("clicked")
    wait_until(lambda: not win.hardware.sleeping and win.hardware.last_brightness == 74)
    print(f"{desktop}: slept the deck, woke without firing bindings and restored the updated brightness")

    win.deck_idle_picker.set_selected(1)
    assert Store(win.store.path).load().deck_idle_minutes == 1
    first = win.deck_view.deck_idle_source
    due_in = context.find_source_by_id(first).get_ready_time() - GLib.get_monotonic_time()
    assert 58_000_000 < due_in < 62_000_000, due_in
    win.refresh_deck()
    assert win.deck_view.deck_idle_source == first
    other.key_callback(other, 7, True)
    other.key_callback(other, 7, False)
    wait_until(lambda: win.deck_view.deck_idle_source != first)
    assert context.find_source_by_id(first) is None
    idle = win.deck_view.deck_idle_source
    win.background_switch.set_active(True)
    win.close()
    assert not win.get_visible() and win.deck_view.deck_idle_source == idle
    context.find_source_by_id(idle).set_ready_time(0)
    wait_until(lambda: win.hardware.sleeping and win.hardware.last_brightness == 0)
    assert win.deck_view.deck_idle_source is None and black(other.strip)
    other.key_callback(other, 1, True)
    other.key_callback(other, 1, False)
    wait_until(lambda: not win.hardware.sleeping and win.deck_view.deck_idle_source is not None)
    assert win.workspace.brightness == 74
    app.activate()
    win.background_switch.set_active(False)
    idle = win.deck_view.deck_idle_source
    win.deck_idle_picker.set_selected(0)
    assert win.deck_view.deck_idle_source is None and context.find_source_by_id(idle) is None
    print(f"{desktop}: saved the idle interval, reset on input, slept in the background and canceled when disabled")

    art_path = directory / "idle.png"
    pixels = Image.new("RGB", (480, 300), "blue")
    art = ImageDraw.Draw(pixels)
    art.rectangle((0, 0, 239, 239), fill="red")
    art.rectangle((240, 0, 479, 239), fill="green")
    pixels.save(art_path)
    original_bytes = art_path.read_bytes()
    win.choose_screensaver(art_path)
    art_path.unlink()
    win.saver_brightness.set_value(26)
    persisted = Store(win.store.path).load().screensaver
    assert persisted.brightness == 26 and (win.store.screensavers / persisted.asset).read_bytes() == original_bytes
    assert win.saver_preview.get_paintable() is not None and win.saver_test.get_sensitive()

    def center(payload):
        with Image.open(io.BytesIO(payload)) as frame:
            return frame.convert("RGB").getpixel((frame.width // 2, frame.height // 2))

    win.saver_test.emit("clicked")
    wait_until(lambda: win.hardware.sleeping and win.hardware.last_brightness == 26)
    assert center(other.key_images[0])[0] > 200 and center(other.key_images[3])[1] > 100
    assert center(other.strip)[2] > 200
    assert win.deck_view.screensaver_source is None
    other.key_callback(other, 1, True)
    other.key_callback(other, 1, False)
    wait_until(lambda: not win.hardware.sleeping and win.hardware.last_brightness == 74)
    assert win.workspace.brightness == 74

    art_path = directory / "idle.gif"
    Image.new("RGB", (160, 100), "red").save(
        art_path, save_all=True, append_images=[Image.new("RGB", (160, 100), "blue")], duration=[300, 300],
    )
    win.choose_screensaver(art_path)
    win.saver_fit.set_selected(1)
    assert Store(win.store.path).load().screensaver.fit == "fit"
    win.deck_idle_picker.set_selected(1)
    idle = win.deck_view.deck_idle_source
    context.find_source_by_id(idle).set_ready_time(0)
    wait_until(lambda: win.hardware.sleeping and win.deck_view.screensaver_source is not None)
    wait_until(lambda: center(other.key_images[0])[2] > 200 and center(other.strip)[2] > 200)
    animation = win.deck_view.screensaver_source
    other.dial_callback(other, 3, SimpleNamespace(name="TURN"), 1)
    wait_until(lambda: not win.hardware.sleeping and win.hardware.last_brightness == 74)
    assert win.workspace.brightness == 74 and win.deck_view.screensaver_source is None
    assert context.find_source_by_id(animation) is None
    win.deck_idle_picker.set_selected(0)
    exercise_session_lock(win, other, wait_until, sequence)
    print(f"{desktop}: honored lock and unlock, canceled pending actions, and kept a reconnected deck asleep")
    win.saver_test.emit("clicked")
    wait_until(lambda: win.hardware.sleeping and win.deck_view.screensaver_source is not None)
    win.saver_remove.emit("clicked")
    assert Store(win.store.path).load().screensaver.asset == "" and not win.saver_test.get_sensitive()
    wait_until(lambda: win.hardware.last_brightness == 0 and black(other.strip))
    assert win.hardware.sleeping and win.deck_view.screensaver_source is None
    win.wake_button.emit("clicked")
    wait_until(lambda: not win.hardware.sleeping and win.hardware.last_brightness == 74)
    print(f"{desktop}: rendered still artwork and GIF frames across the keys and strip, then woke without running a binding")

    sleep()
    win.device_picker.set_selected(win.picker_ids.index(IDLE))
    wait_until(lambda: win.hardware.deck is None and not win.auto_connect)
    assert not win.wake_button.get_visible() and other.writes[-1] == ("strip", 800, 100)
    assert not black(other.strip) and ("brightness", 74) in other.writes
    win.device_picker.set_selected(win.picker_ids.index(other.id()))
    wait_until(lambda: win.hardware.deck is other)
    win.pick("keys", "2,0")
    select_action(next(editor_fields(ActionPicker)), "Set deck brightness")
    _, amount, *_ = editor_fields(Gtk.Entry)
    save = editor_button("Save binding")
    amount.set_text("101")
    save.emit("clicked")
    assert "2,0" not in win.deck_page.keys
    assert any("whole brightness percentage" in message and error for message, error in win.activity[-3:])
    appearance = next(editor_fields(TitleStyleField))
    appearance.set_expanded(True)
    appearance.position.set_selected(2)
    appearance.custom_size.set_active(True)
    appearance.size.set_value(11)
    appearance.set_color("#77aaff")
    amount.set_text("0")
    save.emit("clicked")
    saved = Store(win.store.path).load().profile.page.keys["2,0"]
    assert saved.value == "0" and saved.title_style == TitleStyle("middle", 11, "#77aaff")
    other.key_callback(other, 2, True)
    other.key_callback(other, 2, False)
    wait_until(lambda: win.hardware.last_brightness == 0)
    assert win.workspace.brightness == 0 and not win.hardware.sleeping and not black(other.strip)
    win.deck_page.dials["3:ccw"] = Binding("sequence", steps=[Binding("set_brightness", value="25")])
    other.dial_callback(other, 3, SimpleNamespace(name="TURN"), -2)
    wait_until(lambda: win.hardware.last_brightness == 25)
    assert win.workspace.brightness == 25
    print(f"{desktop}: edited brightness presets, set zero on a key and applied a fixed level on dial turn")

    win.editor_dial_status[2][0].emit("clicked")
    editor_button("Set up volume dial").emit("clicked")
    assert win.selection == ("dials", "2:cw") and not win.deck_page.has_dial(2)
    target = next(editor_fields(Gtk.DropDown))
    assert target.get_selected_item().get_string() == "System volume"
    editor_button("Save binding").emit("clicked")
    saved = Store(win.store.path).load().profile.page.dials
    assert [saved[f"2:{mode}"].value for mode in ("ccw", "cw")] == ["5", "5"]
    assert saved["2:press"].kind == "mute"
    win.pick("keys", "0,0")
    dial = win.editor_dial_status[2][0]
    tooltip = dial.get_tooltip_text()
    assert "Left · −5%" in tooltip and "Right · +5%" in tooltip and "Press · Mute" in tooltip
    dial.emit("clicked")
    assert win.selection == ("dials", "2:cw")
    _, step, *_ = editor_fields(Gtk.Entry)
    assert step.get_text() == "5"
    step.set_text("7")
    editor_button("Save binding").emit("clicked")
    saved = Store(win.store.path).load().profile.page.dials
    assert [saved[f"2:{mode}"].value for mode in ("ccw", "cw")] == ["7", "7"]
    assert saved["2:press"].kind == "mute"
    win.change_history(True)
    win.change_history(True)
    print(f"{desktop}: assigned a whole volume dial and edited both turns directly from its card")

    night = Binding("set_brightness", "Night", "15")
    turn = Binding("volume", "System volume", "6")
    win.deck_page.dials["2:press"] = night
    win.choose_dial(2, "press")
    editor_button("Set up volume dial").emit("clicked")
    _, step, *_ = editor_fields(Gtk.Entry)
    step.set_text("6")
    editor_button("Save binding").emit("clicked")
    saved = Store(win.store.path).load().profile.page.dials
    assert saved["2:press"] == night
    assert [saved[f"2:{mode}"].value for mode in ("ccw", "cw")] == ["6", "6"]
    win.change_history(True)
    assert win.deck_page.dials["2:press"] == night
    assert all(f"2:{mode}" not in win.deck_page.dials for mode in ("ccw", "cw"))

    win.deck_page.dials["2:cw"] = turn
    win.choose_dial(2, "cw")
    assert not any(widget.get_label() == "Set up volume dial" for widget in editor_fields(Gtk.Button))
    linked_volume = next(toggle for toggle in editor_fields(Gtk.CheckButton)
                         if toggle.get_label() == "Use both volume turns")
    assert linked_volume.get_visible() and not linked_volume.get_active()
    editor_button("Add counterclockwise volume").emit("clicked")
    saved = Store(win.store.path).load().profile.page.dials
    assert saved["2:press"] == night and saved["2:cw"] == saved["2:ccw"] == turn
    linked_volume = next(toggle for toggle in editor_fields(Gtk.CheckButton)
                         if toggle.get_label() == "Use both volume turns")
    assert linked_volume.get_visible() and linked_volume.get_active()
    _, step, *_ = editor_fields(Gtk.Entry)
    step.set_text("9")
    editor_button("Save binding").emit("clicked")
    saved = Store(win.store.path).load().profile.page.dials
    assert saved["2:press"] == night
    assert [saved[f"2:{mode}"].value for mode in ("ccw", "cw")] == ["9", "9"]
    win.change_history(True)
    saved = Store(win.store.path).load().profile.page.dials
    assert saved["2:press"] == night and saved["2:cw"] == saved["2:ccw"] == turn
    win.deck_page.clear_dial(2)
    print(f"{desktop}: completed a one-way volume dial and changed both steps without replacing its press action")

    mixer = Profile("Windows mixer")
    output = {"audio_kind": "output", "audio_target": ""}
    for mode in ("cw", "ccw"):
        mixer.page.dials[f"0:{mode}"] = Binding(
            "audio_device", "Monitor", "7", settings={**output, "audio_operation": "adjust"})
    mixer.page.dials["0:press"] = Binding(
        "audio_device", "Restore level", "45", settings={**output, "audio_operation": "set"})
    profile_file = directory / "mixer.streamDeckProfile"
    plan = prepare_elgato_profile(win.store, mixer, "Stream Deck +")
    assert not plan.omissions
    plan.save(profile_file)
    imported, = read_profiles(profile_file)
    original_turns = {mode: imported.page.dial_binding(0, mode) for mode in ("press", "cw", "ccw")}
    assert original_turns["cw"] == original_turns["ccw"]
    assert original_turns["ccw"].settings[ELGATO_VOLUME_ACTION] == VOLUME_OUTPUT
    assert original_turns["ccw"].value == "7"
    win.deck_page.dials.update({f"2:{mode}": binding for mode, binding in original_turns.items()})
    win.choose_dial(2, "ccw")
    linked_volume = next(toggle for toggle in editor_fields(Gtk.CheckButton)
                         if toggle.get_label() == "Use both volume turns")
    assert linked_volume.get_visible() and linked_volume.get_active()
    audio = next(editor_fields(AudioField))
    audio.amount.set_value(11)
    editor_button("Save binding").emit("clicked")
    saved = Store(win.store.path).load().profile.page.dials
    assert saved["2:press"] == original_turns["press"]
    for mode in ("cw", "ccw"):
        binding = saved[f"2:{mode}"]
        assert binding.value == "11" and binding.settings["audio_operation"] == "adjust"
        assert binding.settings[ELGATO_VOLUME_ACTION] == original_turns[mode].settings[ELGATO_VOLUME_ACTION]
    mixer.page.dials = {f"0:{mode}": saved[f"2:{mode}"] for mode in original_turns}
    plan = prepare_elgato_profile(win.store, mixer, "Stream Deck +")
    assert not plan.omissions
    revised_file = directory / "revised-mixer.streamDeckProfile"
    plan.save(revised_file)
    revised, = read_profiles(revised_file)
    for mode in ("cw", "ccw"):
        assert revised.page.dial_binding(0, mode).value == "11"
    assert revised.page.dial_binding(0, "press").value == "45"
    win.change_history(True)
    saved = Store(win.store.path).load().profile.page.dials
    assert all(saved[f"2:{mode}"] == binding for mode, binding in original_turns.items())
    win.deck_page.clear_dial(2)
    print(f"{desktop}: edited both turns of a reimported Windows volume dial and kept the press preset")

    win.choose_dial(2, "press")
    action = next(editor_fields(ActionPicker))
    select_action(action, "Adjust brightness")
    linked_brightness = next(toggle for toggle in editor_fields(Gtk.CheckButton) if toggle.get_label() == "Use both turns")
    assert linked_brightness.get_visible() and linked_brightness.get_active()
    _, amount, *_ = editor_fields(Gtk.Entry)
    amount.set_text("7")
    editor_button("Save binding").emit("clicked")
    saved = Store(win.store.path).load().profile.page.dials
    assert saved["2:cw"] == saved["2:ccw"] == Binding("brightness", value="7")
    assert "2:press" not in saved
    dial = win.editor_dial_status[2][0]
    assert "Left · −7%" in dial.get_tooltip_text() and "Right · +7%" in dial.get_tooltip_text()
    other.dial_callback(other, 2, SimpleNamespace(name="TURN"), 2)
    wait_until(lambda: win.hardware.last_brightness == 39)
    other.dial_callback(other, 2, SimpleNamespace(name="TURN"), -2)
    wait_until(lambda: win.hardware.last_brightness == 25)

    # An imported brightness dial retains its fine turns at five points and accepts a custom step.
    imported_turn = Binding("brightness", "Brightness", "5", settings={"elgato_brightness_dial": True})
    win.deck_page.dials["2:cw"] = imported_turn
    win.deck_page.dials["2:ccw"] = imported_turn
    win.build_console()
    win.editor_dial_status[2][0].emit("clicked")
    assert win.selection == ("dials", "2:cw")
    _, amount, *_ = editor_fields(Gtk.Entry)
    assert amount.get_text() == "5"
    amount.set_text("8")
    editor_button("Save binding").emit("clicked")
    saved = Store(win.store.path).load().profile.page.dials
    assert saved["2:cw"] == saved["2:ccw"] == Binding("brightness", "Brightness", "8")
    other.dial_callback(other, 2, SimpleNamespace(name="TURN"), 1)
    wait_until(lambda: win.hardware.last_brightness == 33)
    other.dial_callback(other, 2, SimpleNamespace(name="TURN"), -1)
    wait_until(lambda: win.hardware.last_brightness == 25)
    win.deck_page.clear_dial(2)
    print(f"{desktop}: assigned both brightness turns in one save and used a custom step on an imported dial")

    def trigger_control(index, name):
        dial, _ = win.editor_dial_status[index]
        pending = [dial]
        while pending:
            widget = pending.pop()
            if isinstance(widget, Gtk.Button) and (widget.get_tooltip_text() or "").startswith(name):
                return widget
            child = widget.get_first_child()
            while child is not None:
                pending.append(child)
                child = child.get_next_sibling()
        raise AssertionError(f"Missing editor control for {name}")

    win.deck_page.dials["0:press"] = Binding("set_brightness", "Night", "15")
    win.deck_page.dials["0:cw"] = Binding("brightness", "Raise", "1")
    win.deck_page.dials["0:ccw"] = Binding("brightness", "Lower", "3")
    win.pick("dials", "0:press")
    clockwise = trigger_control(0, "Edit dial 1 clockwise turn")
    assert clockwise.grab_focus()
    assert clockwise.activate()
    wait_until(lambda: win.selection == ("dials", "0:cw"))
    assert win.get_focus() is trigger_control(0, "Edit dial 1 clockwise turn")
    linked_brightness = next(toggle for toggle in editor_fields(Gtk.CheckButton) if toggle.get_label() == "Use both turns")
    assert linked_brightness.get_visible() and not linked_brightness.get_active()
    _, amount, *_ = editor_fields(Gtk.Entry)
    amount.set_text("7")
    editor_button("Save binding").emit("clicked")
    saved = Store(win.store.path).load().profile.page.dials
    assert [saved[f"0:{mode}"].value for mode in ("ccw", "press", "cw")] == ["3", "15", "7"]
    trigger_control(0, "Edit dial 1 counterclockwise turn").emit("clicked")
    assert win.selection == ("dials", "0:ccw") and win.workspace.brightness == 25
    linked_brightness = next(toggle for toggle in editor_fields(Gtk.CheckButton) if toggle.get_label() == "Use both turns")
    linked_brightness.set_active(True)
    _, amount, *_ = editor_fields(Gtk.Entry)
    amount.set_text("6")
    editor_button("Save binding").emit("clicked")
    saved = Store(win.store.path).load().profile.page.dials
    assert [saved[f"0:{mode}"].value for mode in ("ccw", "press", "cw")] == ["6", "15", "6"]
    win.deck_page.dials["1:cw"] = Binding("brightness", "Single turn", "2")
    win.build_console()
    win.editor_dial_status[1][0].emit("clicked")
    assert win.selection == ("dials", "1:cw")
    win.deck_page.dials.pop("1:cw")
    win.deck_page.dials.pop("0:ccw")
    win.deck_page.dials["0:press"] = Binding("set_brightness", "Night", "15")
    win.deck_page.dials["0:cw"] = Binding("brightness", value="1")
    win.pick("dials", "0:press")
    editor_button("Create dial stack").emit("clicked")
    stack = win.deck_page.dial_stacks["0"]
    assert "0:press" not in win.deck_page.dials and stack.layers[0]["press"].title == "Night"
    _, layer, *_ = editor_fields(Gtk.DropDown)
    action = next(editor_fields(ActionPicker))
    assert layer.get_selected() == 1
    select_action(action, "Set deck brightness")
    title, amount, *_ = editor_fields(Gtk.Entry)
    title.set_text("Day")
    amount.set_text("80")
    editor_button("Save binding").emit("clicked")
    next(editor_fields(Gtk.DropDown)).set_selected(1)
    _, layer, *_ = editor_fields(Gtk.DropDown)
    action = next(editor_fields(ActionPicker))
    select_action(action, "Adjust brightness")
    _, amount, *_ = editor_fields(Gtk.Entry)
    amount.set_text("4")
    editor_button("Save binding").emit("clicked")

    _, layer, *_ = editor_fields(Gtk.DropDown)
    assert layer.get_selected() == 1 and stack.selected == 0
    assert not trigger_control(0, "Edit dial 1 clockwise turn").has_css_class("selected")
    layer.set_selected(0)
    assert trigger_control(0, "Edit dial 1 clockwise turn").has_css_class("selected")
    _, draft, *_ = editor_fields(Gtk.Entry)
    draft.set_text("9")
    wait_until(lambda: ("strip", 800, 100) in other.writes)
    first_strip = other.strip
    push = SimpleNamespace(name="PUSH")
    other.dial_callback(other, 0, push, True)
    other.dial_callback(other, 0, push, False)
    wait_until(lambda: stack.selected == 1 and other.strip != first_strip)
    assert win.workspace.brightness == 25
    assert win.editing_layer(stack) == 0 and draft.get_text() == "9"
    trigger_control(0, "Edit dial 1 clockwise turn").emit("clicked")
    assert win.editing_layer(stack) == stack.selected == 1 and win.selection == ("dials", "0:cw")
    assert trigger_control(0, "Edit dial 1 clockwise turn").has_css_class("selected")
    other.dial_callback(other, 0, SimpleNamespace(name="TURN"), 2)
    wait_until(lambda: win.hardware.last_brightness == 33)
    other.touch_callback(other, SimpleNamespace(name="SHORT"), {"x": 99, "y": 45})
    wait_until(lambda: win.hardware.last_brightness == 80)
    assert stack.selected == 1
    other.dial_callback(other, 0, push, True)
    other.dial_callback(other, 0, push, False)
    other.touch_callback(other, SimpleNamespace(name="SHORT"), {"x": 99, "y": 45})
    wait_until(lambda: stack.selected == 0 and win.hardware.last_brightness == 15)

    trigger_control(0, "Edit dial 1 clockwise turn").emit("clicked")
    editor_button("Move layer later").emit("clicked")
    assert stack.selected == 1 and stack.active["press"].title == "Night"
    backup = directory / "dial-stack.streamlux"
    export_backup(backup, win.workspace, win.store.images)
    restored, _ = read_backup(backup)
    assert restored.profile.page.dial_stacks["0"] == stack
    editor_button("Remove layer").emit("clicked")
    assert "0" not in win.deck_page.dial_stacks and win.deck_page.dials["0:press"].title == "Day"
    win.change_history(True)
    assert win.deck_page.dial_stacks["0"].active["press"].title == "Night"
    next(editor_fields(Gtk.DropDown)).set_selected(2)
    wait_until(lambda: win.selection == ("dials", "0:ccw"))
    win.choose_dial(1)
    editor_button("Create dial stack").emit("clicked")
    assert win.deck_page.dial_stacks["1"].layers == [{}]
    editor_button("Add layer").emit("clicked")
    assert win.deck_page.dial_stacks["1"].layers == [{}, {}]
    print(f"{desktop}: created, edited, cycled and reordered dial layers, tapped the active layer and restored the stack")
    print(f"{desktop}: selected an independent dial trigger directly, kept keyboard focus and edited its displayed layer")

    win.choose_dial(2)
    editor_button("Create action wheel").emit("clicked")
    wheel = win.deck_page.dial_stacks["2"]
    assert wheel.wheel and win.selection == ("dials", "2:press")
    for index, value in enumerate(("42", "60", "90")):
        if index:
            editor_button("Add action").emit("clicked")
        action = next(editor_fields(ActionPicker))
        select_action(action, "Set deck brightness")
        title, amount, *_ = editor_fields(Gtk.Entry)
        title.set_text(f"Deck {value}%")
        amount.set_text(value)
        editor_button("Save binding").emit("clicked")

    turn = SimpleNamespace(name="TURN")
    short = SimpleNamespace(name="SHORT")
    assert wheel.selected == 0
    before_wheel = win.workspace.brightness
    first_strip = other.strip
    other.dial_callback(other, 2, turn, 2)
    wait_until(lambda: wheel.selected == 2 and other.strip != first_strip)
    assert win.workspace.brightness == before_wheel
    other.dial_callback(other, 2, push, True)
    other.dial_callback(other, 2, push, False)
    wait_until(lambda: win.hardware.last_brightness == 90)
    other.touch_callback(other, short, {"x": 410, "y": 45})
    wait_until(lambda: wheel.selected == 1)
    assert win.workspace.brightness == 90
    other.touch_callback(other, short, {"x": 499, "y": 45})
    wait_until(lambda: win.hardware.last_brightness == 60)
    other.touch_callback(other, short, {"x": 590, "y": 45})
    wait_until(lambda: wheel.selected == 2)
    other.dial_callback(other, 2, turn, -2)
    wait_until(lambda: wheel.selected == 0)
    reverse = next(check for check in editor_fields(Gtk.CheckButton) if check.get_label() == "Reverse dial rotation")
    reverse.set_active(True)
    other.dial_callback(other, 2, turn, -1)
    wait_until(lambda: wheel.selected == 1)
    wait_until(lambda: Store(win.store.path).load().profile.page.dial_stacks["2"] == wheel)
    export_backup(backup, win.workspace, win.store.images)
    restored, _ = read_backup(backup)
    assert restored.profile.page.dial_stacks["2"] == wheel
    print(f"{desktop}: edited an action wheel, selected by turn and side tap, ran by press and center tap, and restored it")

    was_visible = win.panel_visible
    win.open_control_panel()
    panel = win.panel
    middle = panel.buttons[("dials", 2)]
    scroll = next(controller for controller in middle.get_parent().observe_controllers()
                  if isinstance(controller, Gtk.EventControllerScroll))
    win.brightness.set_value(71)
    wait_until(lambda: win.hardware.last_brightness == 71)
    assert scroll.emit("scroll", 0.0, -1.0)
    wait_until(lambda: wheel.selected == 0 and "Action 1 of 3" in middle.get_child().caption.get_text())
    assert scroll.emit("scroll", 0.0, 1.0)
    wait_until(lambda: wheel.selected == 1 and "Action 2 of 3" in middle.get_child().caption.get_text())
    assert win.workspace.brightness == 71
    middle.emit("clicked")
    wait_until(lambda: win.hardware.last_brightness == 60)
    if not was_visible:
        win.hide_control_panel(panel)
    print(f"{desktop}: scrolled an inverted on-screen Action Wheel both ways and ran its selected action by clicking")

    with patch("streamlux.clocks.clock_now") as now:
        now.return_value = datetime(2026, 12, 12, 9, 14, tzinfo=UTC)
        win.pick("keys", "3,0")
        kind = next(editor_fields(ActionPicker))
        face = next(editor_fields(Gtk.DropDown))
        select_action(kind, "World clock")
        face.set_selected(1)
        _, zones, *_ = editor_fields(Gtk.Entry)
        zones.set_text("Europe/Stockholm, Nowhere/Test")
        editor_button("Save binding").emit("clicked")
        assert "3,0" not in win.deck_page.keys
        zones.set_text("Europe/Stockholm, America/New_York")
        editor_button("Save binding").emit("clicked")
        win.deck_page.keys["0,1"] = Binding("clock", value="UTC", settings={"clock_format": "analog"})
        wheel.active["press"] = Binding("clock", value="Asia/Tokyo")
        win.refresh()
        digital = win.deck_page.keys["3,0"]
        analog = win.deck_page.keys["0,1"]
        wait_until(lambda: win.clock_source is not None and win.sync_source is None)
        assert any(binding is digital and time.get_text() == "10:14 AM" for binding, time, *_ in win.clock_widgets)
        assert any(binding is wheel.active["press"] and time.get_text() == "18:14"
                   for binding, time, *_ in win.clock_widgets)
        old_digital, old_analog, old_strip = other.key_images[3], other.key_images[4], other.strip
        now.return_value = datetime(2026, 12, 12, 9, 15, tzinfo=UTC)
        context.find_source_by_id(win.clock_source).set_ready_time(0)
        wait_until(lambda: other.key_images[3] != old_digital and other.key_images[4] != old_analog
                   and other.strip != old_strip)
        assert any(binding is analog and isinstance(face, Gtk.Picture) and face.get_paintable()
                   for binding, face, *_ in win.clock_widgets)
        other.key_callback(other, 3, True)
        other.key_callback(other, 3, False)
        wait_until(lambda: any(binding is digital and time.get_text() == "4:15 AM"
                               for binding, time, *_ in win.clock_widgets))
        assert Store(win.store.path).load().profile.page.keys["3,0"].settings["clock_selected"] == 1
        win.deck_page.dials.pop("3:cw", None)
        win.deck_page.dials.pop("3:ccw", None)
        dial_clock = win.deck_page.dials["3:press"] = Binding("clock", value="UTC, Asia/Tokyo")
        win.refresh()
        other.dial_callback(other, 3, turn, 1)
        wait_until(lambda: dial_clock.settings.get("clock_selected") == 1)
        assert any(binding is dial_clock and time.get_text() == "18:15" for binding, time, *_ in win.clock_widgets)
        export_backup(backup, win.workspace, win.store.images)
        restored, _ = read_backup(backup)
        assert restored.profile.page.keys["3,0"] == digital
        assert restored.profile.page.dial_stacks["2"].active["press"].value == "Asia/Tokyo"
        print(f"{desktop}: edited and rotated clocks and refreshed digital, analog and wheel displays at a minute boundary")

    win.pick("keys", "2,1")
    select_action(next(editor_fields(ActionPicker)), "Countdown timer")
    title, amount, *_ = editor_fields(Gtk.Entry)
    title.set_text("Break")
    amount.set_text("0")
    editor_button("Save binding").emit("clicked")
    assert "2,1" not in win.deck_page.keys
    amount.set_text("5")
    editor_button("Save binding").emit("clicked")
    timer = win.deck_page.keys["2,1"]
    timer_now = [100.0]
    win.countdowns.clock = lambda: timer_now[0]

    def timer_press():
        other.key_callback(other, 6, True)
        other.key_callback(other, 6, False)

    def timer_text(text, state=None):
        frame = win.countdown_frames.get(id(timer))
        return (any(binding is timer and face.get_text() == text for binding, face, _ in win.countdown_widgets)
                and (state is None or frame and frame.status == state))

    timer_press()
    wait_until(lambda: timer_text("0:05", "running") and win.countdown_source is not None)
    initial = other.key_images[6]
    timer_now[0] += 2.2
    context.find_source_by_id(win.countdown_source).set_ready_time(0)
    wait_until(lambda: timer_text("0:03", "running") and other.key_images[6] != initial)
    timer_press()
    wait_until(lambda: timer_text("0:03", "paused"))
    timer_now[0] += 100
    wait_until(lambda: win.countdown_source is None)
    assert timer_text("0:03", "paused")
    timer_press()
    wait_until(lambda: timer_text("0:03", "running") and win.countdown_source is not None)

    win.set_deck_sleep(True)
    wait_until(lambda: win.hardware.sleeping and black(other.key_images[6]))
    win.background_switch.set_active(True)
    win.close()
    assert not win.get_visible()
    with patch.object(win, "play_countdown_alarm") as alarm:
        timer_now[0] += 3
        context.find_source_by_id(win.countdown_source).set_ready_time(0)
        wait_until(lambda: timer_text("0:00", "finished") and win.countdown_source is None)
        alarm.assert_called_once_with(timer)
    assert black(other.key_images[6])
    app.activate()
    win.background_switch.set_active(False)
    timer_press()
    wait_until(lambda: not win.hardware.sleeping and not black(other.key_images[6]))
    assert timer_text("0:00", "finished")
    other.key_callback(other, 6, True)
    wait_until(lambda: ("keys", 6) in win.deck_view.countdown_presses)
    timer_now[0] += 1
    other.key_callback(other, 6, False)
    wait_until(lambda: timer_text("0:05") and id(timer) not in win.countdown_frames)
    export_backup(backup, win.workspace, win.store.images)
    restored, _ = read_backup(backup)
    assert restored.profile.page.keys["2,1"] == timer
    print(f"{desktop}: edited a countdown, paused and resumed it, expired in the background and reset by holding")

    switch = Binding("hotkey_switch", steps=[Binding("hotkey", "Connect", "F7"), Binding("hotkey", "Disconnect", "F8")])
    win.deck_page.keys["1,1"] = switch
    win.pick("keys", "1,1")

    def descendants(widget, kind):
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, kind):
                yield child
            yield from descendants(child, kind)
            child = child.get_next_sibling()

    faces = next(item for item in descendants(win.editor, Gtk.Expander) if item.get_label() == "Shortcut titles and images")
    faces.set_expanded(True)
    first, second = descendants(faces.get_child(), TitleStyleField)
    for field, alignment, points, color in ((first, 1, 16, "#ff2222"), (second, 3, 10, "#22ff22")):
        field.set_expanded(True)
        field.position.set_selected(alignment)
        field.custom_size.set_active(True)
        field.size.set_value(points)
        field.set_color(color)
    editor_button("Save binding").emit("clicked")
    switch = win.deck_page.keys["1,1"]
    styles = [TitleStyle("top", 16, "#ff2222"), TitleStyle("bottom", 10, "#22ff22")]
    assert [face.title_style for face in switch.steps] == styles
    assert [face.title_style for face in Store(win.store.path).load().profile.page.keys["1,1"].steps] == styles

    def color_rows(image, channel):
        rgb = image.convert("RGB")
        # A saturated caption separates from the status icon even after the HID JPEG encoding.
        return [i // rgb.width for i, pixel in enumerate(rgb.getdata())
                if pixel[channel] > 170 and max(value for j, value in enumerate(pixel) if j != channel) < 105]

    def key_rows(payload, channel):
        with Image.open(io.BytesIO(payload)) as frame:
            return color_rows(frame, channel)

    wait_until(lambda: bool(key_rows(other.key_images[5], 0)))
    before_switch = other.key_images[5]
    assert max(key_rows(before_switch, 0)) < 25
    preview = win.console.get_first_child().get_child_at(1, 1).get_child()
    assert preview.get_start_widget().get_label() == "Connect"
    assert "foreground" in preview.get_start_widget().get_attributes().to_string()
    win.open_control_panel()
    wait_until(lambda: 5 in win.panel.rendered)
    assert max(color_rows(Image.frombytes("RGB", (96, 96), win.panel.rendered[5][2]), 0)) < 33
    with patch.object(win.keyboard, "send", return_value=None) as send:
        other.key_callback(other, 5, True)
        other.key_callback(other, 5, False)
        wait_until(lambda: switch_next(switch) == 1 and key_rows(other.key_images[5], 1))
        assert min(key_rows(other.key_images[5], 1)) > 48
        preview = win.console.get_first_child().get_child_at(1, 1).get_child()
        assert preview.get_end_widget().get_label() == "Disconnect"
        send.assert_called_once_with("F7", 1)
        other.key_callback(other, 5, True)
        other.key_callback(other, 5, False)
        wait_until(lambda: switch_next(switch) == 0 and other.key_images[5] == before_switch)
        send.assert_called_with("F8", 1)
        assert send.call_count == 2
    win.close_control_panel(win.panel)
    print(f"{desktop}: advanced the active shortcut and redrew its face on the simulated deck")
    print(f"{desktop}: edited each switch face and checked title size, color and position in the editor, panel and HID image")

    win.deck_page.keys["0,1"] = Binding("set_brightness", "Physical row two", "41")
    win.deck_page.keys["8,3"] = Binding("set_brightness", "Extra key", "42")
    win.deck_page.dials["5:press"] = Binding("set_brightness", "Extra dial", "43")
    win.deck_page.infobar = Binding("page_indicator")
    win.preview_picker.set_selected(win.preview_choices.index("Stream Deck Mini"))
    win.refresh()
    win.console.get_first_child().get_child_at(8, 3).emit("clicked")
    assert win.selection == ("keys", "8,3") and any(
        item.get_label() == "Key 36" for item in editor_fields(Gtk.Label))
    win.open_control_panel()
    panel = win.panel
    wait_until(lambda: panel.get_mapped() and panel.buttons[("keys", 35)].get_sensitive())
    assert win.layout.columns == 4 and panel.layout.columns == 9
    assert not win.layout.infobar and panel.layout.infobar and panel.infobar is not None
    assert win.plugins.devices[other.identity.sdk_id].columns == 4
    assert win.plugins.devices["streamlux-controls"].dials == 6
    assert win.plugins.devices["streamlux-controls"].infobar
    other.key_callback(other, 4, True)
    other.key_callback(other, 4, False)
    wait_until(lambda: win.workspace.brightness == 41)
    panel.buttons[("keys", 35)].emit("clicked")
    assert win.workspace.brightness == 42
    panel.buttons[("dials", 5)].emit("clicked")
    assert win.workspace.brightness == 43
    panel.close()
    print(f"{desktop}: used overflow keys, dials and a virtual Infobar while keeping the USB mapping")

    print(f"{desktop}: canceled disconnected deck actions, kept editor runs, switched devices and recovered touch and display")
    win.on_hardware("dials", 2, "turn", -1)
    assert win.dial_selection_save is not None and wheel.selected == 2
    app.close_application()
    assert Store(win.store.path).load().profile.page.dial_stacks["2"].selected == 2

    saved = Store(win.store.path).load()
    setup_a = saved.deck_assignments[original.identity.sdk_id]
    setup_b = saved.deck_assignments[other.identity.sdk_id]
    assert saved.preferred_deck == other.identity.sdk_id
    assert setup_a.profile_id == setup_b.profile_id and setup_a.page_id != setup_b.page_id
    assert setup_a.brightness == 65 and setup_b.brightness == 43

    def reopen(instance, *, preview=False):
        nonlocal app, win
        app = Application(SimpleNamespace(config=directory / "workspace.json", preview=preview, background=False))
        app.set_application_id(f"dev.streamlux.Streamlux.{instance}")
        with patch("streamlux.ui.Hardware", side_effect=hardware):
            app.register(None)
            app.activate()
        win = app.window
        if win.tick_source is not None:
            GLib.source_remove(win.tick_source)
            win.tick_source = None

    inventory[:] = [moved]
    reopen("Recall")
    try:
        assert not moved.is_open() and win.device == IDLE
        assert (win.profile.id, win.page.id, win.brightness.get_value()) == (
            setup_b.profile_id, setup_b.page_id, setup_b.brightness)
        assert win.layout == setup_b.layout and "Waiting for" in win.device_status()
        relocated = Deck("usb-4", "fixture-B")
        inventory.append(relocated)
        with patch.object(relocated, "open", side_effect=PermissionError("Permission denied")):
            win.scan(now=True)
            assert win.device == IDLE and win.hardware.deck is None
            assert win.workspace.preferred_deck == other.identity.sdk_id
            win.show_view("activity")
            win.flash("Unrelated action completed")
            assert win.usb_problem_card.get_visible()
            assert "USB access denied" in win.usb_problem.get_text()
            assert win.usb_retry.get_sensitive()
            win.scan(now=True)
            assert win.status.get_text() == "Unrelated action completed"

            inventory.remove(relocated)
            win.scan(now=True)
            assert not win.usb_problem_card.get_visible()
            inventory.append(relocated)
            win.scan(now=True)
            assert win.usb_problem_card.get_visible()
        win.usb_retry.emit("clicked")
        wait_until(lambda: win.hardware.deck is relocated and ("brightness", 43) in relocated.writes)
        assert not win.usb_problem_card.get_visible()
        with patch.object(win.hardware.manager, "enumerate", side_effect=TransportError("Discovery fixture failed")):
            win.scan()
            win.flash("Another action completed")
            assert win.usb_problem_card.get_visible() and "Discovery fixture failed" in win.usb_problem.get_text()
            assert win.hardware.deck is relocated
        win.usb_retry.emit("clicked")
        assert win.hardware.deck is relocated and not win.usb_problem_card.get_visible()
        print(f"{desktop}: kept USB errors visible after action feedback and recovered with Retry USB connection")
        names = win.device_picker.get_model()
        assert names.get_string(win.picker_ids.index(moved.id())).endswith("ture-A")
        assert names.get_string(win.picker_ids.index(relocated.id())).endswith("ture-B")

        def select_device(device):
            win.device_picker.set_selected(win.picker_ids.index(device.id()))
            wait_until(lambda: win.hardware.deck is device)

        select_device(moved)
        assert (win.profile.id, win.page.id, win.brightness.get_value()) == (
            setup_a.profile_id, setup_a.page_id, setup_a.brightness)
        alternate = Profile("Second desk", pages=[Page("Dedicated controls")])
        alternate.page.keys["0,0"] = Binding("set_brightness", "Second desk only", "33")
        win.workspace.profiles.append(alternate)
        win.choose_profile(alternate)
        moved.key_callback(moved, 0, True)
        moved.key_callback(moved, 0, False)
        wait_until(lambda: ("brightness", 33) in moved.writes and win.workspace.brightness == 33)

        select_device(relocated)
        assert (win.profile.id, win.page.id, win.brightness.get_value()) == (
            setup_b.profile_id, setup_b.page_id, setup_b.brightness)
        select_device(moved)
        assert win.profile.id == alternate.id and win.page.id == alternate.page.id
        assert win.brightness.get_value() == 33
        target = directory / "deck-assignments.streamlux"
        export_backup(target, win.workspace, win.store.images)
        restored, _ = read_backup(target)
        assert restored.deck_assignments == win.workspace.deck_assignments
        assert restored.preferred_deck == moved.identity.sdk_id

        win.device_picker.set_selected(win.picker_ids.index(IDLE))
        wait_until(lambda: not win.auto_connect and win.hardware.deck is None)
        win.brightness.set_value(59)
    finally:
        app.close_application()

    reopen("Preview")
    try:
        assert win.device == IDLE and not win.auto_connect and win.brightness.get_value() == 59
        assert not moved.is_open() and not relocated.is_open()
        win.restore_file(target)
        wait_until(lambda: win.hardware.deck is moved and win.hardware.last_brightness == 33)
        assert win.profile.id == alternate.id and win.page.id == alternate.page.id
        assert win.workspace.deck_assignments[relocated.identity.sdk_id] == setup_b
        exercise_starter_profile(win, moved, wait_until)
        exercise_linked_page_creation(win, moved, wait_until)
    finally:
        app.close_application()

    reopen("ForcedPreview", preview=True)
    try:
        assert win.hardware.deck is None
        win.brightness.set_value(10)
        forced = Store(win.store.path).load()
        assert forced.preferred_deck == moved.identity.sdk_id
        assert forced.deck_assignments[moved.identity.sdk_id].brightness == 33
        exercise_dial_arrangement(win, wait_until)
        print(f"{desktop}: duplicated a dial and stack, swapped complete controls, undid and redid, and preserved pins")
        exercise_dial_clipboard(win)
        print(f"{desktop}: copied a complete dial between profiles, rebased nested folders and restored the paste through undo and redo")
    finally:
        app.close_application()
    print(f"{desktop}: restored USB profile, page and brightness per device across restart, relocation and backup")


if __name__ == "__main__":
    main()
