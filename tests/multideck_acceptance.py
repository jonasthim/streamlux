"""Verify simultaneous USB decks, independent input routing, and SDK views."""

import argparse
import io
import json
import os
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PLUGIN = "fixture.multideck"
ACTION = PLUGIN + ".key"
RETURN = PLUGIN + ".return"
FACE = PLUGIN + ".face"
TOGGLE = PLUGIN + ".toggle"
CACHE = PLUGIN + ".cache"
NO_CACHE = PLUGIN + ".direct"
UPGRADED = PLUGIN + ".upgraded"


def plugin_fixture(store, target, version="1.0.0", *, broken=False):
    from bundled_profiles_acceptance import bundled_profile
    from PIL import Image

    package = store.path.parent / f"multi-{version}.streamDeckPlugin"
    with zipfile.ZipFile(package, "w") as archive:
        root = (PLUGIN if version == "1.0.0" else PLUGIN + "-candidate") + ".sdPlugin/"
        archive.writestr(root + "manifest.json", json.dumps({
            "Name": "Simultaneous Decks", "UUID": PLUGIN, "CodePath": "plugin.mjs", "Version": version,
            "PropertyInspectorPath": "settings.html",
            "Actions": [{"Name": "Deck counter", "UUID": ACTION}, {"Name": "Return", "UUID": RETURN},
                        {"Name": "Face", "UUID": FACE, "DisableAutomaticStates": True, "States": [
                            {"Title": "Idle", "Image": "inactive"}, {"Title": "Ready", "Image": "fallback"},
                        ]}, {"Name": "Toggle", "UUID": TOGGLE, "States": [
                            {"Name": "Off", "Title": "Off", "Image": "inactive"},
                            {"Name": "On", "Title": "On", "Image": "fallback"},
                        ]}, {"Name": "Animated feedback", "UUID": CACHE, "States": [{"Image": "inactive"}]},
                        ({"Name": "Uncached feedback", "UUID": NO_CACHE, "DisableCaching": True,
                          "States": [{"Image": "inactive"}]} if version == "1.0.0"
                         else {"Name": "New action", "UUID": UPGRADED})],
            "Profiles": [{"Name": "Extra", "DeviceType": 7, "AutoInstall": False}],
        }))
        archive.writestr(root + "settings.html", "<html><body></body></html>")
        for name, color in (("inactive", "#dd3222"), ("fallback", "#1322ef"), ("hardware", "#22cc55")):
            with io.BytesIO() as data:
                Image.new("RGB", (72, 72), color).save(data, format="PNG")
                archive.writestr(root + name + ".png", data.getvalue())
        archive.writestr(root + "Extra.streamDeckProfile", bundled_profile("Extra controls", [
            ("Temporary", {"0,0": {"UUID": RETURN, "States": [{"Title": "Return"}]}}),
        ]))
        if version != "1.0.0":
            archive.writestr(root + "startup.ready", "")
        archive.writestr(root + "plugin.mjs", "console.error('Replacement startup failed'); process.exitCode = 1;"
                         if broken else """
            import { appendFileSync, existsSync, mkdirSync } from 'node:fs';
            import { setTimeout } from 'node:timers/promises';
            const args = process.argv.slice(2);
            const options = Object.fromEntries(args.filter((_, n) => n % 2 === 0)
                .map((key, n) => [key, args[n * 2 + 1]]));
            const target = """ + json.dumps(target) + """;
            while (!existsSync(new URL('startup.ready', import.meta.url))) await setTimeout(15);
            mkdirSync('logs', {recursive: true});
            appendFileSync('logs/fixture.1.log', 'SDK file previous entry\\n');
            appendFileSync('logs/fixture.0.log', 'SDK file startup entry\\n');
            console.log('Plugin startup output');
            const socket = new WebSocket('ws://127.0.0.1:' + options['-port']);
            const send = body => socket.send(JSON.stringify(body));
            const history = [];
            socket.onopen = () => {
                send({event: options['-registerEvent'], uuid: options['-pluginUUID']});
                send({event: 'logMessage', payload: {message: 'Startup SDK message'}});
            };
            socket.onmessage = ({ data }) => {
                const { event, action, context, payload, device, deviceInfo } = JSON.parse(data);
                if (action?.endsWith('.face')) {
                    if (event === 'willAppear') {
                        send({event: 'setTitle', context, payload: {title: 'USB ready', state: 1, target: 1}});
                        send({event: 'setTitle', context, payload: {title: 'Panel ready', state: 1, target: 2}});
                        send({event: 'setImage', context, payload: {image: 'hardware.png', state: 1, target: 1}});
                        const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="72" height="72">'
                            + '<rect width="72" height="72" fill="#eed322"/></svg>';
                        send({event: 'setImage', context, payload: {image: svg, state: 1, target: 2}});
                        send({event: 'setSettings', context, payload: {ready: true}});
                    } else if (event === 'keyDown') {
                        send({event: 'setState', context, payload: {state: 1 - payload.state}});
                    }
                    return;
                }
                if (event === 'willAppear' || event === 'willDisappear' || event === 'keyDown' || event === 'keyUp'
                    || event === 'titleParametersDidChange'
                    || event === 'deviceDidDisconnect' || event === 'deviceDidConnect' || event === 'systemDidWakeUp') {
                    history.push({event, action, context, device, payload, deviceInfo});
                    send({event: 'setGlobalSettings', payload: {history}});
                }
                if (action?.endsWith('.toggle')) {
                    if (event === 'willAppear') {
                        send({event: 'setTitle', context, payload: {title: 'Plugin active', state: 1}});
                        send({event: 'setImage', context, payload: {image: 'hardware.png', state: 1}});
                    }
                    return;
                }
                if (action?.endsWith('.cache') || action?.endsWith('.direct')) {
                    if (event === 'keyDown') {
                        const paint = (color, target) => send({event: 'setImage', context, payload: {
                            image: '<svg xmlns="http://www.w3.org/2000/svg" width="72" height="72">'
                                + '<rect width="72" height="72" fill="' + color + '"/></svg>', target,
                        }});
                        if (action.endsWith('.cache')) {
                            for (let i = 0; i < 16; i++) paint('rgb(' + i + ',70,90)', 1);
                            paint(payload.settings.hardware, 1);
                            paint(payload.settings.software, 2);
                        } else {
                            paint('#0055fe', 0);
                        }
                    }
                    return;
                }
                if (event === 'willAppear') {
                    send({event: 'setTitle', context, payload: {title: payload.settings.title || 'Return'}});
                } else if (event === 'titleParametersDidChange' && payload.title === 'Named Studio') {
                    send({event: 'setTitle', context, payload: {title: 'Named Studio (SDK)'}});
                } else if (event === 'keyDown') {
                    if (action.endsWith('.return')) send({event: 'switchToProfile', device});
                    else if (payload.settings.switch) send({event: 'switchToProfile', device: target,
                                                             payload: {profile: 'Extra', page: 0}});
                    else send({event: 'setTitle', context, payload: {title: payload.settings.title + '!'}});
                }
            };
        """)
    return package


def exercise_suspend(win, first, second, inventory, wait_until, packet_history, sequence):
    from streamlux.session_lock import LOGIN, LOGIN_PATH, MANAGER
    from streamlux.ui import Gio, GLib

    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    service = Gio.DBusConnection.new_for_address_sync(os.environ["DBUS_SESSION_BUS_ADDRESS"], flags)
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    request = service.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                                GLib.Variant("(su)", (LOGIN, 4)), GLib.VariantType.new("(u)"),
                                Gio.DBusCallFlags.NONE, 1500, None)
    assert request.unpack() == (1,)

    def signal(sleeping, sender=service):
        sender.emit_signal(None, LOGIN_PATH, MANAGER, "PrepareForSleep", GLib.Variant("(b)", (sleeping,)))

    def wakes():
        return [p for p in packet_history() if p["event"] == "systemDidWakeUp"]

    first_id, second_id = first.identity.sdk_id, second.identity.sdk_id
    studio = win.usb_views[first_id]
    studio_slot = win.plugins._slot("keys", "0,0", first_id)
    office_slot = win.plugins._slot("keys", "0,0", second_id)
    office_session = win.hardware.session
    assert win.hardware.deck is second
    try:
        wait_until(lambda: win.system_sleep_watch.subscription is not None)
        win.set_deck_sleep(True, device=studio)
        wait_until(lambda: studio.hardware.last_brightness == 0)
        press_start = len(packet_history())
        second.key_callback(second, 0, True)
        wait_until(lambda: office_slot.pressed_by and any(
            p["event"] == "keyDown" and p["context"] == office_slot.context for p in packet_history()[press_start:]))
        win.trigger(sequence("Queued before suspend", 12), 1, deck=True)
        assert win.sequences.active
        start = len(packet_history())
        signal(True)
        wait_until(lambda: win.system_sleeping and any(
            p["event"] == "keyUp" and p["context"] == office_slot.context for p in packet_history()[start:]))
        assert not win.sequences.active and not office_slot.pressed_by
        assert ("keys", 0) in win.deck_view.locked_presses
        second.writes.clear()
        win.hardware.invalidate_outputs()
        win.sync_deck()
        assert not second.writes
        received = []
        echo = bus.signal_subscribe(bus.get_unique_name(), MANAGER, "PrepareForSleep", LOGIN_PATH, None,
                                    Gio.DBusSignalFlags.NONE, lambda *_: received.append(True))
        try:
            signal(False, sender=bus)
            wait_until(lambda: received)
        finally:
            bus.signal_unsubscribe(echo)
        win.scan(now=True)
        assert win.system_sleeping and not wakes()

        inventory[:] = [second]
        signal(False)
        signal(False)
        wait_until(lambda: len(wakes()) == 1 and not first.opened and
                   all(write in second.writes for write in (("brightness", 65), ("key", 0), ("strip", 800, 100))))
        assert win.hardware.session is office_session
        assert win.plugins._slot("keys", "0,0", second_id) is office_slot
        assert win.plugins._slot("keys", "0,0", first_id) is None
        resumed = packet_history()[start:]
        office_events = [p["event"] for p in resumed if p.get("context") == office_slot.context]
        assert office_events == ["keyUp", "willAppear"], office_events
        assert not any(p["event"] == "willAppear" and p.get("context") == studio_slot.context for p in resumed)

        second.key_callback(second, 0, False)
        wait_until(lambda: not win.deck_view.locked_presses)
        assert [p["event"] for p in packet_history()[start:] if p.get("context") == office_slot.context] == [
            "keyUp", "willAppear"]
        inventory.append(first)
        win.scan(now=True)
        wait_until(lambda: first.opened and studio.hardware.sleeping and studio.hardware.last_brightness == 0
                   and win.plugins._slot("keys", "0,0", first_id) is not None)
        assert win.plugins._slot("keys", "0,0", first_id) is not studio_slot
        win.set_deck_sleep(False, device=studio)
        wait_until(lambda: studio.hardware.last_brightness == 47)
        assert wakes() == [{"event": "systemDidWakeUp"}]

        contexts = {win.plugins._slot("keys", "0,0", first_id).context, office_slot.context}
        start = len(packet_history())
        signal(True)
        wait_until(lambda: win.system_sleeping)
        signal(False)
        wait_until(lambda: len(wakes()) == 2)
        appearances = [p["context"] for p in packet_history()[start:]
                       if p["event"] == "willAppear" and p["context"] in contexts]
        assert sorted(appearances) == sorted(contexts)

        signal(True)
        wait_until(lambda: win.system_sleeping)
        service.close_sync()
        wait_until(lambda: not win.system_sleeping and not win.hardware.input_locked)
        assert len(wakes()) == 2
    finally:
        if not service.is_closed():
            service.close_sync()


def exercise_uninstall(win, store, fixture, first_id, second_id, wait_until, click, settings):
    from streamlux.model import Binding
    from streamlux.plugins import Plugin
    from streamlux.ui import Gtk

    identity = "fixture.neighbour"
    action = identity + ".key"
    root = store.plugins / f"{identity}.sdPlugin"
    root.mkdir()
    (root / "manifest.json").write_text(json.dumps({
        "UUID": identity, "CodePath": "plugin.mjs", "Actions": [{"UUID": action}],
    }))
    (root / "plugin.mjs").write_text("""
        const args = process.argv.slice(2);
        const options = Object.fromEntries(args.filter((_, n) => n % 2 === 0)
            .map((key, n) => [key, args[n * 2 + 1]]));
        const socket = new WebSocket('ws://127.0.0.1:' + options['-port']);
        socket.onopen = () => socket.send(JSON.stringify({
            event: options['-registerEvent'], uuid: options['-pluginUUID'],
        }));
    """)
    other = Plugin.load(root)
    win.plugins.add(other)
    studio = win.usb_views[first_id]
    win.deck_position(studio)[1].keys["2,1"] = Binding("plugin", "Adjacent SDK action", action)
    win.refresh()
    wait_until(lambda: other.connected)
    neighbour = win.plugins._slot("keys", "2,1", first_id)
    other_process = other.process
    plugin = win.plugins.installed[PLUGIN]
    installed = plugin.root
    prior = win.deck_page
    saved = prior.keys["0,0"].settings.copy()
    sessions = {view.sdk_id: view.hardware.session for view in win.active_deck_views()}
    win.switch_plugin_profile(plugin, "Extra", 0, second_id)
    assert win.deck_page is not prior and win.active_plugin_profile is not None
    bundled = win.active_plugin_profile
    win.plugins.open_inspector("keys", "0,0")
    inspector = win.plugins.inspector

    def confirm(answer):
        click(settings, "Uninstall Simultaneous Decks")
        dialog = next(item for item in Gtk.Window.list_toplevels() if isinstance(item, Gtk.MessageDialog))
        assert dialog.get_property("text") == "Uninstall Simultaneous Decks?"
        dialog.response(answer)

    confirm(Gtk.ResponseType.CANCEL)
    assert installed.is_dir() and plugin.connected and inspector.server is not None
    assert win.active_plugin_profile is bundled and win.plugins.installed[PLUGIN] is plugin
    confirm(Gtk.ResponseType.OK)
    assert PLUGIN not in win.plugins.installed and not installed.exists()
    assert plugin.process is None and plugin.socket is None and inspector.server is None
    assert win.plugins.inspector is None and win.active_plugin_profile is None and win.deck_page is prior
    assert bundled in win.workspace.profiles
    assert other.connected and other.process is other_process
    assert win.plugins._slot("keys", "2,1", first_id) is neighbour
    assert {view.sdk_id: view.hardware.session for view in win.active_deck_views()} == sessions
    assert win.plugins._slot("keys", "0,0", second_id) is None
    assert prior.keys["0,0"].settings == saved and prior.keys["0,0"].kind == "plugin"
    assert win.plugins.display("keys", "0,0", prior.keys["0,0"], view=second_id).kind == "unavailable"
    archive, = store.plugins.glob(f"removed/*/{installed.name}")
    assert (archive / "manifest.json").is_file() and (archive / "logs/fixture.0.log").is_file()

    with patch.object(win, "pick_file", side_effect=lambda _label, _patterns, callback, **_: callback(fixture)):
        win.install_plugin()
    dialog = next(item for item in Gtk.Window.list_toplevels() if isinstance(item, Gtk.MessageDialog))
    assert dialog.get_property("text") == "Install Simultaneous Decks?"
    dialog.response(Gtk.ResponseType.OK)
    wait_until(lambda: win.plugins.installed[PLUGIN].connected and win.plugins._slot("keys", "0,0", second_id) is not None)
    restored = win.plugins._slot("keys", "0,0", second_id)
    assert restored.plugin is win.plugins.installed[PLUGIN] and restored.plugin is not plugin
    assert restored.binding.settings == saved and restored.binding is prior.keys["0,0"]
    assert win.plugins._slot("keys", "2,1", first_id) is neighbour
    assert other.process is other_process


def exercise(folder, desktop, compact):
    from PIL import Image
    from test_hardware import Deck

    from streamlux.action_sharing import prepare_action
    from streamlux.elgato_export import export_elgato_action
    from streamlux.hardware import IDLE, Hardware
    from streamlux.importer import read_profiles
    from streamlux.action_picker import ActionPicker
    from streamlux.model import Binding, Layout, Page, Profile, Store, Workspace
    from streamlux.plugins import install
    from streamlux.sequence_editor import SequenceEditor
    from streamlux.session_lock import SystemSleep
    from streamlux.sleep_target import ALL_DECKS
    from streamlux.sleep_target_editor import SleepTargetField
    from streamlux.title_style_editor import TitleStyleField
    from streamlux.ui import Application, Gio, GLib, Gtk

    first = Deck("usb-1", "fixture-first")
    second = Deck("usb-3", "fixture-second")
    relocated = Deck("usb-4", "fixture-second")
    first_id, second_id = first.identity.sdk_id, second.identity.sdk_id
    inventory = [first, second]

    def hardware(dispatch, on_event):
        manager = Hardware(dispatch, on_event, identity=lambda deck: deck.identity)
        manager.manager = SimpleNamespace(enumerate=lambda: inventory)
        return manager

    def sequence(name, value):
        return Binding("sequence", title=name, steps=[
            Binding("delay", value="850"), Binding("set_brightness", value=str(value)),
        ])

    page_a, extra_a, page_b = Page("Studio"), Page("Source"), Page("Office")
    profile_a, profile_b = Profile("Studio Deck", pages=[page_a, extra_a]), Profile("Office Deck", pages=[page_b])
    page_a.keys["0,0"] = Binding("plugin", value=ACTION, settings={"title": "Studio"})
    page_a.keys["1,0"] = sequence("Studio delayed brightness", 46)
    page_a.keys["2,0"] = Binding("page", value=extra_a.id)
    page_a.keys["3,0"] = Binding("plugin", value=NO_CACHE)
    page_a.keys["2,1"] = Binding("plugin", value=CACHE, settings={"hardware": "#10cb44", "software": "#eecc11"})
    page_a.keys["3,1"] = Binding("plugin", value=FACE)
    extra_a.keys["0,0"] = Binding("plugin", value=ACTION, settings={"title": "Source"})
    extra_a.keys["1,0"] = sequence("Source delayed brightness", 47)
    extra_a.keys["2,0"] = Binding("page", value=page_a.id)
    extra_a.keys["3,0"] = Binding("sleep_deck", settings={"DeviceUUID": "fixture-windows-deck"})
    page_b.keys["0,0"] = Binding("plugin", value=ACTION, settings={"title": "Office"})
    page_b.keys["1,0"] = sequence("Office delayed brightness", 80)
    page_b.keys["2,0"] = Binding("plugin", value=ACTION, settings={"switch": True, "title": "Studio mode"})
    page_b.keys["3,0"] = Binding("sleep_deck")
    page_b.keys["2,1"] = Binding("plugin", value=CACHE, settings={"hardware": "#c018b3", "software": "#19c4f2"})
    page_b.keys["0,1"] = Binding("sequence", steps=[Binding("sleep_deck")])
    page_b.keys["1,1"] = Binding("plugin", value=ACTION, settings={"title": "Startup"})
    page_b.keys["3,1"] = Binding("plugin", value=UPGRADED, settings={"title": "New action"})
    page_b.dials["0:cw"] = Binding("brightness", value="2")
    store = Store(folder / "workspace.json")
    imported = folder / "Two faces.streamDeckProfile"
    with zipfile.ZipFile(imported, "w") as archive:
        archive.writestr("profile.sdProfile/manifest.json", json.dumps({"Actions": {"0,1": {
            "UUID": TOGGLE, "State": 1, "States": [
                {"Title": "Archived off", "Image": "off.png", "ShowTitle": False,
                 "FontSize": 15, "TitleAlignment": "top", "TitleColor": "#dd9922"},
                {"Title": "Archived on", "Image": "on.png", "FontSize": 20, "TitleColor": "#55bdff"},
            ],
        }}}))
        for name, color in (("off.png", "#e94225"), ("on.png", "#27a9ef")):
            with io.BytesIO() as data:
                Image.new("RGB", (72, 72), color).save(data, format="PNG")
                archive.writestr(f"profile.sdProfile/{name}", data.getvalue())
    recovered, = read_profiles(imported, store.images)
    page_a.keys["0,1"] = recovered.page.keys["0,1"]
    state = Workspace(profiles=[profile_a, profile_b], multi_deck=True)
    layout = Layout("Stream Deck +", 2, 4, 4)
    for identity, profile, brightness in ((second_id, profile_b, 61), (first_id, profile_a, 35)):
        state.preferred_deck, state.profile_id, state.brightness = identity, profile.id, brightness
        state.remember_deck(layout)
    store.save(state)
    install(plugin_fixture(store, first_id), store.plugins)

    app = Application(SimpleNamespace(config=store.path, preview=False, background=False))
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    with patch("streamlux.ui.Hardware", side_effect=hardware), patch(
            "streamlux.ui.SystemSleep", side_effect=lambda callback: SystemSleep(callback, connection=bus)):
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
        raise AssertionError(f"Multi-deck fixture timed out. {win.activity[-12:]}")

    def key(deck, index):
        deck.key_callback(deck, index, True)
        deck.key_callback(deck, index, False)

    def descendants(widget, kind):
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, kind):
                yield child
            yield from descendants(child, kind)
            child = child.get_next_sibling()

    def click(root, label):
        next(widget for widget in descendants(root, Gtk.Button)
             if label in (widget.get_label(), widget.get_tooltip_text())).emit("clicked")

    def select(device):
        win.device_picker.set_selected(win.picker_ids.index(device.id()))
        wait_until(lambda: win.hardware.deck is device)

    def slot_title(identity, title):
        slot = win.plugins._slot("keys", "0,0", identity)
        return slot is not None and slot.title == title

    def packet_history():
        return win.workspace.plugin_settings.get(PLUGIN, {}).get("history", [])

    try:
        plugin = win.plugins.actions[ACTION]
        wait_until(lambda: first.opened and second.opened and plugin.process is not None)
        retired = win.plugins._slot("keys", "0,0", first_id)
        startup = win.plugins._slot("keys", "1,1", second_id)
        key(first, 0)
        key(second, 5)
        wait_until(lambda: len(plugin.pending_inputs) == 4)
        assert not plugin.connected
        win.navigate("page", extra_a.id, deck=True)
        win.navigate("page", page_a.id, deck=True)
        assert len(plugin.pending_inputs) == 2
        win.open_control_panel()
        win.panel.tap("keys", 0)
        assert len(plugin.pending_inputs) == 4
        win.toggle_control_panel()
        assert len(plugin.pending_inputs) == 2
        key(first, 0)
        wait_until(lambda: len(plugin.pending_inputs) == 4)
        win.open_control_panel()
        win.panel.tap("keys", 0)
        assert len(plugin.pending_inputs) == 6
        win.show_view("activity")
        win.usb_input_test_button.emit("clicked")
        assert win.usb_input_test is win.deck_view
        assert len(plugin.pending_inputs) == 4
        assert all(pending.slot.view != first_id or pending.source is win.panel for pending in plugin.pending_inputs)
        print(f"{desktop}: input testing kept queued panel and other-deck events while clearing the selected deck's USB input")
        win.toggle_control_panel()
        assert len(plugin.pending_inputs) == 2
        win.show_view("deck")
        key(first, 0)
        wait_until(lambda: len(plugin.pending_inputs) == 4)
        win.set_deck_sleep(True)
        win.set_deck_sleep(False)
        assert len(plugin.pending_inputs) == 2
        (plugin.root / "startup.ready").touch()
        wait_until(lambda: startup.title == "Startup!" and any(p["context"] == startup.context
                   and p["event"] == "keyUp" for p in packet_history()))
        assert [(p["event"], p["device"]) for p in packet_history() if p["context"] == startup.context] == [
            ("willAppear", second_id), ("keyDown", second_id), ("keyUp", second_id),
        ]
        studio_slot = win.plugins._slot("keys", "0,0", first_id)
        assert studio_slot is not retired
        assert not any(p.get("context") in {retired.context, studio_slot.context}
                       and p["event"] in {"keyDown", "keyUp"} for p in packet_history())
        print(f"{desktop}: delivered startup input on the live deck and canceled input on page change, panel hide and sleep")

        wait_until(lambda: slot_title(first_id, "Studio") and slot_title(second_id, "Office"))
        assert first.opened and second.opened and win.hardware.deck is first
        assert set(win.plugins.devices) == {first_id, second_id}
        assert first.key_images[0] != second.key_images[0] and win.brightness.get_value() == 35
        wait_until(lambda: ("brightness", 61) in second.writes)
        office_slot = win.plugins._slot("keys", "0,0", second_id)
        studio_image = first.key_images[0]
        office_image = second.key_images[0]
        key(second, 0)
        wait_until(lambda: slot_title(second_id, "Office!") and second.key_images[0] != office_image)
        assert first.key_images[0] == studio_image and win.plugins.slots["keys", "0,0"] is studio_slot
        assert any(p["event"] == "keyDown" and p["context"] == office_slot.context and p["device"] == second_id
                   for p in packet_history())

        def title_events():
            return [packet for packet in packet_history() if packet["event"] == "titleParametersDidChange"]

        first.key_callback(first, 0, True)
        wait_until(lambda: slot_title(first_id, "Studio!") and studio_slot.pressed_by)
        win.pick("keys", "0,0")
        style = next(descendants(win.editor, TitleStyleField))
        style.set_expanded(True)
        style.position.set_selected(1)
        style.custom_size.set_active(True)
        style.size.set_value(18)
        style.set_color("#ff5533")
        style.family.set_text("Arial")
        style.font_style.set_selected(4)
        style.underline.set_selected(2)
        style.custom_outline.set_active(True)
        style.outline.set_value(2)
        click(win.editor, "Save binding")
        wait_until(lambda: len(title_events()) == 1)
        first_event = title_events()[0]
        assert first_event["payload"]["title"] == "Studio!"
        assert first_event["payload"]["titleParameters"] == {
            "fontFamily": "Arial", "fontSize": 18, "fontStyle": "Bold Italic", "fontUnderline": True,
            "showTitle": True, "titleAlignment": "top", "titleColor": "#ff5533",
        }
        assert studio_slot.pressed_by and win.plugins.slots["keys", "0,0"] is studio_slot
        saved_style = store.load().profile.page.keys["0,0"].title_style
        assert saved_style.family == "Arial" and saved_style.font_style == "Bold Italic"
        assert saved_style.underline and saved_style.outline == 2
        title = next(item for item in descendants(win.editor, Gtk.Entry)
                     if item.get_placeholder_text() == "Use action name")
        title.set_text("Named Studio")
        click(win.editor, "Save binding")
        wait_until(lambda: len(title_events()) == 2 and slot_title(first_id, "Named Studio (SDK)"))
        assert title_events()[1]["payload"]["title"] == "Named Studio"
        assert all(packet["context"] == studio_slot.context and packet["device"] == first_id
                   and packet["payload"]["coordinates"] == {"column": 0, "row": 0} for packet in title_events())
        assert all("state" not in packet["payload"] for packet in title_events())
        click(win.editor, "Save binding")
        first.key_callback(first, 0, False)
        wait_until(lambda: any(p["event"] == "keyUp" and p["context"] == studio_slot.context for p in packet_history()))
        assert len(title_events()) == 2
        assert win.plugins.slots["keys", "0,0"] is studio_slot and not studio_slot.pressed_by
        assert win.plugins._slot("keys", "0,0", second_id) is office_slot and slot_title(second_id, "Office!")
        print(f"{desktop}: applied title typography on the existing SDK device and held-input context")

        def usb_color(index=7, *, deck=first):
            with Image.open(io.BytesIO(deck.key_images[index])) as frame:
                return frame.convert("RGB").getpixel((36, 36))

        def panel_color(index=7):
            image = Image.frombytes("RGB", (96, 96), win.panel.rendered[index][2])
            return image.getpixel((48, 48))

        face_slot = win.plugins.slots["keys", "3,1"]
        wait_until(lambda: face_slot.binding.settings.get("ready") and 7 in first.key_images)
        win.open_control_panel()
        wait_until(lambda: 7 in win.panel.rendered)
        assert face_slot.state == 0 and win.panel.rendered[7][0] == "Idle"
        assert usb_color()[0] > 170 and panel_color()[0] > 170
        key(first, 7)
        wait_until(lambda: face_slot.state == 1 and win.panel.rendered[7][0] == "Panel ready" and usb_color()[1] > 140)
        assert usb_color()[0] < 80 and panel_color()[0] > 190 and panel_color()[1] > 170
        assert win.plugins.display("keys", "3,1", face_slot.binding, hardware=True).title == "USB ready"
        assert win.plugins.slots["keys", "3,1"] is face_slot
        win.panel.tap("keys", 7)
        wait_until(lambda: face_slot.state == 0 and win.panel.rendered[7][0] == "Idle" and usb_color()[0] > 170)
        print(f"{desktop}: switched SDK state and rendered separate USB and software faces")

        toggle = win.plugins.slots["keys", "0,1"]

        def toggle_events(context):
            return [(p["event"], p["payload"]["state"]) for p in packet_history() if p.get("context") == context]

        def editor_face(name):
            field = next(widget for widget in descendants(win.editor, Gtk.Expander)
                         if widget.get_label() == f"{name} appearance")
            field.set_expanded(True)
            return field

        def select_option(picker, name):
            picker.set_selected(next(i for i, item in enumerate(picker.get_model()) if item.get_string() == name))

        def start_picker():
            return next(picker for picker in descendants(win.editor, Gtk.DropDown)
                        if picker.get_model() is not None
                        and [item.get_string() for item in picker.get_model()] == ["Off", "On"])

        wait_until(lambda: toggle_events(toggle.context) == [("willAppear", 1)]
                   and win.panel.rendered[4][0] == "Archived on" and usb_color(4)[1] > 130)
        assert toggle.state == 1
        win.pick("keys", "0,1")
        alternate_title = next(descendants(editor_face("Off"), Gtk.Entry))
        assert alternate_title.get_text() == "Archived off" and start_picker().get_selected() == 1
        alternate_title.set_text("Edited off")
        click(win.editor, "Save binding")
        wait_until(lambda: toggle_events(toggle.context)[-1:] == [("titleParametersDidChange", 0)])
        assert win.plugins.slots["keys", "0,1"] is toggle and toggle.state == 1
        assert win.panel.rendered[4][0] == "Archived on"
        saved_toggle = store.load().profile.page.keys["0,1"]
        assert saved_toggle.plugin_face(0).title == "Edited off" and saved_toggle.plugin_face(1).title == "Archived on"
        first.key_callback(first, 4, True)
        wait_until(lambda: toggle_events(toggle.context)[-1:] == [("keyDown", 0)] and usb_color(4)[0] > 170)
        off = win.plugins.display("keys", "0,1", toggle.binding, hardware=True)
        assert off.title == "Edited off" and not off.show_title and off.title_style.position == "top"
        assert toggle.pressed_by
        first.key_callback(first, 4, False)
        wait_until(lambda: toggle_events(toggle.context)[-1:] == [("keyUp", 0)])
        win.panel.tap("keys", 4)
        wait_until(lambda: toggle_events(toggle.context)[-2:] == [("keyDown", 1), ("keyUp", 1)]
                   and win.panel.rendered[4][0] == "Archived on" and usb_color(4)[1] > 130)
        win.panel.tap("keys", 4)
        wait_until(lambda: toggle_events(toggle.context)[-2:] == [("keyDown", 0), ("keyUp", 0)])

        win.pick("keys", "1,1")
        action_picker = next(descendants(win.editor, ActionPicker))
        action_picker.set_selected([choice.name for choice in action_picker.choices].index("Toggle"))
        select_option(start_picker(), "On")
        for state_name, color in (("Off", "#e83412"), ("On", "#3217ed")):
            field = editor_face(state_name)
            next(descendants(field, Gtk.Entry)).set_text(f"Custom {state_name}")
            image_path = folder / f"custom-{state_name}.png"
            Image.new("RGB", (72, 72), color).save(image_path)
            with patch.object(win, "pick_file", side_effect=lambda _title, _filters, use, path=image_path: use(path)):
                click(field, "Choose image")
        click(win.editor, "Save binding")
        authored = win.plugins.slots["keys", "1,1"]
        wait_until(lambda: toggle_events(authored.context) == [("willAppear", 1)]
                   and authored.title == "Plugin active" and bool(authored.face(hardware=True).image)
                   and win.panel.rendered[5][0] == "Custom On" and usb_color(5)[2] > 200)
        saved = store.load().profile.page.keys["1,1"]
        assert saved.plugin_initial_state == 1 and saved.plugin_face(0).title == "Custom Off"
        assert saved.plugin_face(0).image != saved.plugin_face(1).image
        share = folder / "New toggle.streamDeckAction"
        export_elgato_action(share, store, win.profile, win.page, "keys", "1,1", plugins=win.plugins.actions)
        imported_action, _, media = prepare_action(share, Page("New deck"), "keys", "0,0")
        shared = imported_action.keys["0,0"]
        assert shared.plugin_initial_state == 1
        assert [shared.plugin_face(i).title for i in (0, 1)] == ["Custom Off", "Custom On"]
        assert set(media) == {saved.plugin_face(i).image for i in (0, 1)}
        key(first, 5)
        wait_until(lambda: toggle_events(authored.context)[-1:] == [("keyUp", 0)]
                   and win.panel.rendered[5][0] == "Custom Off" and usb_color(5)[0] > 190)
        field = editor_face("On")
        click(field, "Remove image")
        next(descendants(field, Gtk.Entry)).set_text("")
        click(win.editor, "Save binding")
        wait_until(lambda: toggle_events(authored.context)[-1:] == [("titleParametersDidChange", 1)])
        assert win.plugins.slots["keys", "1,1"] is authored and authored.state == 0
        win.panel.tap("keys", 5)
        wait_until(lambda: win.panel.rendered[5][0] == "Plugin active" and usb_color(5)[1] > 140)
        select_option(start_picker(), "Off")
        click(win.editor, "Save binding")
        new_context = win.plugins.slots["keys", "1,1"].context
        assert new_context != authored.context
        wait_until(lambda: toggle_events(new_context) == [("willAppear", 0)]
                   and win.panel.rendered[5][0] == "Custom Off" and usb_color(5)[0] > 190)
        saved = store.load().profile.page.keys["1,1"]
        assert saved.plugin_initial_state == 0 and saved.title == "Custom Off" and not saved.plugin_face(1).image
        print(f"{desktop}: authored both SDK faces, changed the starting state and restored live plugin feedback")

        image_dir = Path(win.plugins.images.name)
        baseline_assets = set(image_dir.glob("*.png"))
        key(first, 6)
        key(second, 6)
        key(first, 3)
        wait_until(lambda: usb_color(6)[1] > 170 and panel_color(6)[0] > 190 and panel_color(6)[1] > 170
                   and usb_color(6, deck=second)[0] > 150 and usb_color(6, deck=second)[2] > 145
                   and usb_color(3)[2] > 190)
        assert len(set(image_dir.glob("*.png")) - baseline_assets) == 5
        cache_context = win.plugins.slots["keys", "2,1"]
        cached_panel_image = Path(str(cache_context.face().image))
        uncached_image = Path(str(win.plugins.slots["keys", "3,0"].face().image))
        win.close_control_panel(win.panel)

        second.dial_callback(second, 0, SimpleNamespace(name="TURN"), 2)
        wait_until(lambda: ("brightness", 65) in second.writes)
        assert win.brightness.get_value() == 35

        key(first, 1)
        wait_until(lambda: win.sequences.active)
        select(second)
        assert first.opened and second.opened and win.profile.id == profile_b.id
        assert win.plugins.slots["keys", "0,0"] is office_slot
        wait_until(lambda: ("brightness", 46) in first.writes and not win.sequences.active)
        assert win.brightness.get_value() == 65
        key(first, 2)
        wait_until(lambda: slot_title(first_id, "Source"))
        assert cached_panel_image.is_file() and not uncached_image.exists()
        assert win.profile.id == profile_b.id and win.page.id == page_b.id
        assert store.load().deck_assignments[first_id].page_id == extra_a.id

        key(first, 2)
        wait_until(lambda: slot_title(first_id, "Studio") and usb_color(4)[0] > 170)
        returned = win.plugins._slot("keys", "0,1", first_id)
        assert returned.context != toggle.context and returned.state == 0
        wait_until(lambda: toggle_events(returned.context) == [("willAppear", 0)])
        wait_until(lambda: usb_color(6)[1] > 170 and usb_color(3)[0] > 170)
        cached_return = win.plugins._slot("keys", "2,1", first_id)
        assert cached_return.context != cache_context.context and cached_return.face().image == str(cached_panel_image)
        assert usb_color(6, deck=second)[0] > 150 and usb_color(6, deck=second)[2] > 145
        print(f"{desktop}: reclaimed animation frames and restored SDK images by deck and display target")
        key(first, 2)
        wait_until(lambda: slot_title(first_id, "Source"))
        print(f"{desktop}: rendered both imported SDK faces, edited one face and restored the live state on page return")

        key(second, 2)
        wait_until(lambda: slot_title(first_id, "Return"))
        assert win.profile.id == profile_b.id and win.deck_page.id == page_b.id
        key(first, 0)
        wait_until(lambda: slot_title(first_id, "Source"))
        assert win.plugins.slots["keys", "0,0"] is office_slot

        key(second, 3)
        wait_until(lambda: win.hardware.sleeping and win.hardware.last_brightness == 0)
        assert win.usb_views[first_id].hardware.last_brightness == 46
        key(second, 0)
        wait_until(lambda: not win.hardware.sleeping and win.hardware.last_brightness == 65)
        assert slot_title(second_id, "Office!")

        win.pick("keys", "0,1")
        click(win.editor, "Edit 1 step")
        dialog = next(item for item in Gtk.Window.list_toplevels() if isinstance(item, SequenceEditor))
        field = next(descendants(dialog, SleepTargetField))
        field.picker.set_selected(field.targets.index(ALL_DECKS))
        dialog.response(Gtk.ResponseType.OK)
        click(win.editor, "Save binding")
        first_transport = win.usb_views[first_id].hardware
        second_transport = win.usb_views[second_id].hardware
        key(second, 4)
        wait_until(lambda: first_transport.last_brightness == second_transport.last_brightness == 0)
        key(first, 0)
        wait_until(lambda: first_transport.last_brightness == 46)
        assert slot_title(first_id, "Source") and second_transport.sleeping
        key(second, 0)
        wait_until(lambda: second_transport.last_brightness == 65)
        assert slot_title(second_id, "Office!")

        key(first, 3)
        wait_until(lambda: ("Choose a local deck for this Sleep action", True) in win.activity)
        assert not first_transport.sleeping and not second_transport.sleeping
        select(first)
        win.pick("keys", "3,0")
        field = next(descendants(win.editor, SleepTargetField))
        assert field.targets[field.picker.get_selected()] is None
        field.picker.set_selected(field.targets.index(second_id))
        click(win.editor, "Save binding")
        assert store.load().profile.page.keys["3,0"].settings == {
            "DeviceUUID": "fixture-windows-deck", "sleep_target": second_id,
        }
        key(first, 3)
        wait_until(lambda: second_transport.last_brightness == 0)
        assert not first_transport.sleeping
        key(second, 0)
        wait_until(lambda: second_transport.last_brightness == 65)

        key(second, 1)
        key(first, 1)
        wait_until(lambda: len(win.sequences.active) == 2)
        select(first)
        inventory[:] = [first]
        win.scan(now=True)
        assert not second.opened and first.opened and len(win.sequences.active) == 1
        key(first, 3)
        wait_until(lambda: ("The deck selected for Sleep is offline or inactive", True) in win.activity)
        assert not first_transport.sleeping
        wait_until(lambda: ("brightness", 47) in first.writes and not win.sequences.active)
        wait_until(lambda: any(p["event"] == "deviceDidDisconnect" and p["device"] == second_id
                               for p in packet_history()))
        assert win.workspace.deck_assignments[second_id].brightness == 65
        assert not any(p["event"] == "deviceDidDisconnect" and p["device"] == first_id for p in packet_history())

        inventory.append(relocated)
        win.scan(now=True)
        wait_until(lambda: relocated.opened and slot_title(second_id, "Office") and ("brightness", 65) in relocated.writes)
        assert win.hardware.deck is first and first.opened
        key(first, 3)
        wait_until(lambda: win.usb_views[second_id].hardware.last_brightness == 0)
        assert not first_transport.sleeping
        key(relocated, 0)
        wait_until(lambda: win.usb_views[second_id].hardware.last_brightness == 65)
        select(relocated)
        inventory[:] = [first]
        win.scan(now=True)
        assert not relocated.opened and win.device == IDLE and first.opened
        key(first, 2)
        wait_until(lambda: slot_title(first_id, "Studio"))
        assert win.profile.id == profile_b.id
        inventory.append(relocated)
        win.scan(now=True)
        wait_until(lambda: win.hardware.deck is relocated and slot_title(second_id, "Office"))

        studio_slot = win.plugins._slot("keys", "0,0", first_id)
        office_slot = win.plugins._slot("keys", "0,0", second_id)
        old_contexts = {studio_slot.context, office_slot.context}
        saved = dict(studio_slot.binding.settings)
        sessions = {view.sdk_id: view.hardware.session for view in win.active_deck_views()}
        first.key_callback(first, 0, True)
        wait_until(lambda: studio_slot.pressed_by and slot_title(first_id, saved["title"] + "!"))
        process, old_token = plugin.process, plugin.token
        win.show_view("settings")
        settings = win.views.get_child_by_name("settings")
        status, restart, uninstall = win.sdk_plugin_rows[PLUGIN]
        assert status.get_text() == "1.0.0 · Connected"
        click(settings, "Restart Simultaneous Decks")
        assert not restart.get_sensitive() and not uninstall.get_sensitive()
        assert status.get_text() == "1.0.0 · Restarting"
        assert not studio_slot.pressed_by and studio_slot.binding.settings == saved
        first.key_callback(first, 0, False)
        wait_until(lambda: plugin.connected and plugin.process is not process
                   and slot_title(first_id, saved["title"]) and slot_title(second_id, "Office"))
        assert restart.get_sensitive() and status.get_text() == "1.0.0 · Connected"
        assert plugin.token != old_token
        assert not old_contexts.intersection({studio_slot.context, office_slot.context})
        assert {view.sdk_id: view.hardware.session for view in win.active_deck_views()} == sessions
        assert not any(p.get("context") == studio_slot.context and p["event"] == "keyUp" for p in packet_history())
        key(first, 0)
        wait_until(lambda: slot_title(first_id, saved["title"] + "!") and any(
            p.get("context") == studio_slot.context and p["event"] == "keyUp" for p in packet_history()))
        print(f"{desktop}: restarted the SDK plugin from Settings while both USB decks kept their sessions")

        def update_plugin(package, response):
            with patch.object(win, "pick_file", side_effect=lambda _label, _patterns, callback, **_: callback(package)):
                win.install_plugin()
            dialog = next(item for item in Gtk.Window.list_toplevels() if isinstance(item, Gtk.MessageDialog))
            assert dialog.get_property("text") == "Replace Simultaneous Decks?"
            dialog.response(response)

        replacement = plugin_fixture(store, first_id, "2.0.0")
        root = plugin.root
        process = plugin.process
        saved_page = win.deck_page
        profiles = tuple(win.workspace.profiles)
        update_plugin(replacement, Gtk.ResponseType.CANCEL)
        assert plugin.process is process and plugin.version == "1.0.0" and plugin.connected
        assert not list(store.plugins.glob(".streamlux-plugin-*"))

        update_plugin(replacement, Gtk.ResponseType.OK)
        wait_until(lambda: plugin.connected and plugin.version == "2.0.0" and plugin.update is None)
        assert plugin.root == root and plugin.process is not process and win.deck_page is saved_page
        assert tuple(win.workspace.profiles) == profiles
        assert win.plugins._slot("keys", "0,0", first_id).binding.settings == saved
        assert NO_CACHE not in win.plugins.actions and UPGRADED in win.plugins.actions
        assert win.plugins._slot("keys", "3,0", first_id) is None
        assert win.deck_position(win.usb_views[first_id])[1].keys["3,0"].value == NO_CACHE
        wait_until(lambda: win.plugins._slot("keys", "3,1", second_id).title == "New action")
        assert win.sdk_plugin_rows[PLUGIN][0].get_text() == "2.0.0 · Connected"
        assert not list(store.plugins.glob(".streamlux-plugin-*"))

        process = plugin.process
        broken = plugin_fixture(store, first_id, "3.0.0", broken=True)
        update_plugin(broken, Gtk.ResponseType.OK)
        wait_until(lambda: plugin.connected and plugin.update is None and plugin.process is not process)
        assert plugin.version == json.loads((root / "manifest.json").read_text())["Version"] == "2.0.0"
        assert any("Restored version 2.0.0" in message and error for message, error in win.activity)
        assert {view.sdk_id: view.hardware.session for view in win.active_deck_views()} == sessions
        assert not list(store.plugins.glob(".streamlux-plugin-*"))
        print(f"{desktop}: updated an SDK plugin from a local package and restored the prior version after failed startup")

        wait_until(lambda: "Replacement startup failed" in plugin.log.text())
        click(settings, "View logs for Simultaneous Decks")
        logs = next(item for item in Gtk.Window.list_toplevels() if item.get_title() == "Simultaneous Decks logs")
        session, files = list(descendants(logs, Gtk.TextView))

        def contents(view):
            buffer = view.get_buffer()
            return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

        text = contents(session)
        assert "stdout  [2.0.0] Plugin startup output" in text
        assert "stderr  [3.0.0] Replacement startup failed" in text
        assert "SDK  [2.0.0] Startup SDK message" in text and "Process exited with status 1" in text
        assert "SDK file startup entry" in contents(files) and "SDK file previous entry" in contents(files)
        with (plugin.root / "logs" / "fixture.0.log").open("a") as handle:
            handle.write("SDK file refresh entry\n")
        assert "SDK file refresh entry" not in contents(files)
        logs.response(Gtk.ResponseType.APPLY)
        assert "SDK file refresh entry" in contents(files)
        logs.response(Gtk.ResponseType.CLOSE)
        print(f"{desktop}: read SDK messages, startup output and rotated files through the plugin settings log view")

        exercise_suspend(win, first, relocated, inventory, wait_until, packet_history, sequence)
        print(f"{desktop}: refreshed SDK actions once on resume, restored deck displays and preserved deck sleep")
        exercise_uninstall(win, store, replacement, first_id, second_id, wait_until, click, settings)
        print(f"{desktop}: uninstalled and reinstalled an SDK plugin, kept its assignments and the other plugin active")

        win.device_picker.set_selected(win.picker_ids.index(IDLE))
        wait_until(lambda: not win.hardware.deck and win.device == IDLE)
        assert first.opened and relocated.opened
        win.multi_deck_switch.set_active(False)
        wait_until(lambda: not first.opened and not relocated.opened)
        assert not store.load().multi_deck
        print(f"{desktop}: simultaneous decks kept independent sleep, brightness, pages, sequences, SDK feedback and reconnects")
    finally:
        app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["x11", "wayland"], default="x11")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.payload.resolve()), str(Path(__file__).parent)]
    with tempfile.TemporaryDirectory(prefix="streamlux-multideck-") as directory:
        exercise(Path(directory), args.desktop, args.compact)


if __name__ == "__main__":
    main()
