"""Verify dial feedback and composite SDK controls through the Stream Deck Plus USB driver."""

import argparse
import io
import json
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def install_fixture(store):
    from streamlux.plugins import install

    source = store.plugins.parent / "meter.streamDeckPlugin"
    layout = {"id": "alternate", "controller": "Encoder", "items": [
        {"type": "pixmap", "key": "pattern", "rect": [0, 0, 200, 100]},
        {"type": "text", "key": "title", "rect": [10, 8, 180, 34], "zOrder": 1, "font": {"size": 20}},
    ]}
    with zipfile.ZipFile(source, "w") as archive:
        root = "fixture.dial.sdPlugin/"
        archive.writestr(root + "manifest.json", json.dumps({
            "Name": "Streamlux dial fixture", "UUID": "fixture.dial", "SDKVersion": 3,
            "CodePath": "plugin.mjs", "Software": {"MinimumVersion": "7.6"},
            "Actions": [{"Name": "Meter", "UUID": "fixture.dial.meter", "Controllers": ["Encoder"],
                         "Encoder": {"layout": "$B1", "Icon": "meter", "background": "backdrop",
                                     "TriggerDescription": {"Rotate": "Adjust meter", "Push": "Switch display",
                                                            "Touch": "Read value", "LongTouch": "Reset meter"}}},
                        {"Name": "Touch only", "UUID": "fixture.dial.touch-only", "Controllers": ["Encoder"],
                         "States": [{"Image": "meter"}],
                         "Encoder": {"TriggerDescription": {"Touch": "Read value", "LongTouch": "Reset meter"}}},
                        {"Name": "Automation", "UUID": "fixture.dial.automation", "Controllers": ["Keypad"],
                         "States": [{"Name": "Off"}, {"Name": "On"}]},
                        {"Name": "Standalone", "UUID": "fixture.dial.standalone", "Controllers": ["Keypad"],
                         "SupportedInMultiActions": False}],
        }))
        archive.writestr(root + "alternate.json", json.dumps(layout))
        for name, width, height, shade in (("meter", 36, 36, "#6144e0"), ("backdrop", 200, 100, "#302608"),
                                           ("alternate", 200, 100, "#23468d")):
            archive.writestr(root + f"{name}.svg", f"""
                <svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">
                  <rect width="{width}" height="{height}" fill="{shade}" />
                </svg>""")
        archive.writestr(root + "plugin.mjs", """
            const args = process.argv.slice(2);
            const options = Object.fromEntries(args.filter((_, n) => n % 2 === 0)
                .map((key, n) => [key, args[n * 2 + 1]]));
            const ws = new WebSocket('ws://127.0.0.1:' + options['-port']);
            const send = (event, context, payload) => ws.send(JSON.stringify({event, context, payload}));
            const states = new Map();
            const keyEvents = [];
            ws.onopen = () => ws.send(JSON.stringify({
                event: options['-registerEvent'], uuid: options['-pluginUUID']
            }));
            ws.onmessage = ({ data }) => {
                const { context, event, payload } = JSON.parse(data);
                if (payload?.controller === 'Keypad') {
                    keyEvents.push({ context, event, trigger: payload.settings.trigger, coordinates: payload.coordinates,
                        inSequence: payload.isInMultiAction, desiredState: payload.userDesiredState });
                    send('setGlobalSettings', context, {keyEvents});
                    if (event === 'willAppear') send('setTitle', context, {title: 'SDK ' + payload.settings.trigger});
                    if (payload.settings.trigger === 'status' && event === 'keyDown') send('showOk', context);
                    if (payload.isInMultiAction && event === 'keyUp')
                        send('setSettings', context, { ...payload.settings, delivered: true });
                    return;
                }
                if (event === 'willAppear' && payload.controller === 'Encoder') {
                    states.set(context, {level: payload.settings.level ?? 35,
                        column: payload.coordinates.column, mode: 'meter', sdkContext: context,
                        touchOnly: payload.settings.touchOnly});
                }
                const state = states.get(context);
                if (!state) return;
                if (event === 'willDisappear') {
                    states.delete(context);
                    send('setFeedback', context, {pattern: 'meter.svg', title: 'Retired'});
                    send('setTriggerDescription', context, {rotate: 'Retired dial'});
                    send('showAlert', context);
                    send('setGlobalSettings', context, {retired: context});
                    return;
                }
                if (event === 'dialRotate') {
                    state.level += payload.ticks;
                    state.pressed = payload.pressed;
                }
                if (event === 'dialDown') {
                    state.downs = (state.downs ?? 0) + 1;
                }
                if (event === 'dialUp') {
                    state.ups = (state.ups ?? 0) + 1;
                    state.mode = 'wide';
                    if (!state.touchOnly) {
                        send('setFeedbackLayout', context, {layout: 'alternate.json'});
                        send('setTriggerDescription', context, {rotate: 'Fine adjustment', push: 'Toggle view',
                                                                touch: 'Show meter details'});
                    }
                }
                if (event === 'touchTap') {
                    if (payload.tapPos[0] === 18) {
                        send('showAlert', context);
                        return;
                    }
                    state.tap = payload.tapPos;
                    state.hold = payload.hold;
                    state.taps = (state.taps ?? 0) + 1;
                    if (payload.hold) send('setTriggerDescription', context, {});
                }
                if (state.touchOnly) {
                    send('setSettings', context, state);
                    return;
                }
                if (state.mode === 'wide') {
                    send('setFeedback', context, {pattern: 'alternate.svg', title: 'Alternate view'});
                } else {
                    send('setFeedback', context, {title: 'Live meter', value: state.level + '%',
                        indicator: state.level});
                }
                send('setSettings', context, state);
            };
        """)
    install(source, store.plugins)


def action_share(path, controller, action):
    root = "Profiles/action.sdProfile"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("package.json", json.dumps({"FormatVersion": 1, "RequiredPlugins": ["fixture.dial"]}))
        archive.writestr(root + "/manifest.json", json.dumps({"Pages": {"Pages": ["ROOT"]}}))
        archive.writestr(root + "/Profiles/ROOT/manifest.json", json.dumps({"Controllers": [
            {"Type": controller, "Actions": {"0,0": action}},
        ]}))


def automation(trigger, state=0):
    return {"UUID": "fixture.dial.automation", "Settings": {"trigger": trigger}, "State": state}


def panel_dial_gesture(panel, index):
    from streamlux.ui import Gtk

    middle = panel.buttons["dials", index]
    dial = middle.get_parent()
    gesture = next(item for item in dial.observe_controllers() if isinstance(item, Gtk.GestureClick))
    found, bounds = middle.compute_bounds(dial)
    assert found and bounds.get_width() > 0 and bounds.get_height() > 0
    return gesture, (bounds.get_x() + bounds.get_width() / 2, bounds.get_y() + bounds.get_height() / 2)


def exercise_panel_brightness(win, transport, wait_until, dial):
    from streamlux.action_sharing import prepare_action
    from streamlux.actions import ELGATO_BRIGHTNESS
    from streamlux.ui import Gtk

    page = win.deck_page
    address = f"{dial}:press"
    original = page.dials.pop(address)
    original_brightness = win.workspace.brightness
    share = win.store.path.with_name("brightness.streamDeckAction")
    action_share(share, "Encoder", {"UUID": ELGATO_BRIGHTNESS, "Settings": {"actionIdx": 0}})
    imported, _, _ = prepare_action(share, page, "dials", address)
    page.dials.update(imported.dials)
    win.brightness.set_value(63)
    win.refresh()

    middle = win.panel.buttons["dials", dial]
    wait_until(lambda: "63%" in middle.get_child().caption.get_text() and transport.brightness == 63)
    assert "Hold while scrolling for 1% steps" in middle.get_tooltip_text()
    wheel = next(item for item in middle.get_parent().observe_controllers()
                 if isinstance(item, Gtk.EventControllerScroll))
    assert wheel.emit("scroll", 0.0, -1.0)
    wait_until(lambda: transport.brightness == 65)
    gesture, point = panel_dial_gesture(win.panel, dial)
    gesture.emit("pressed", 1, *point)
    assert wheel.emit("scroll", 0.0, 1.0)
    wait_until(lambda: transport.brightness == 64)
    assert wheel.emit("scroll", 0.0, -1.0)
    wait_until(lambda: transport.brightness == 65)
    gesture.emit("released", 1, *point)
    assert wheel.emit("scroll", 0.0, 1.0)
    wait_until(lambda: transport.brightness == 60 and "60%" in middle.get_child().caption.get_text())

    for slot in imported.dials:
        page.dials.pop(slot)
    page.dials[address] = original
    win.brightness.set_value(original_brightness)
    win.refresh()
    wait_until(lambda: transport.brightness == original_brightness)
    print("The panel brightness dial sent fine and coarse turns to the USB display and showed the saved level.")


def exercise_panel_dial_hold(win, transport, wait_until, dial):
    panel = win.panel
    address = f"{dial}:press"
    encoder = win.deck_page.dial_binding(dial, "press")
    slot = win.plugins.slots["dials", address]
    wait_until(lambda: encoder.settings.get("sdkContext") == slot.context)
    gesture, point = panel_dial_gesture(panel, dial)
    initial_downs = encoder.settings.get("downs", 0)
    initial_ups = encoder.settings.get("ups", 0)

    gesture.emit("pressed", 1, *point)
    wait_until(lambda: encoder.settings.get("downs") == initial_downs + 1)
    win.hide_control_panel(panel)
    wait_until(lambda: encoder.settings.get("ups") == initial_ups + 1)
    assert not panel.held_dials
    gesture.emit("released", 1, *point)
    win.open_control_panel()
    gesture, point = panel_dial_gesture(panel, dial)

    transport.press(dial, True)
    wait_until(lambda: encoder.settings.get("downs") == initial_downs + 2)
    gesture.emit("pressed", 1, *point)
    assert slot.pressed_by == {None, panel}
    win.hide_control_panel(panel)
    assert slot.pressed_by == {None}
    transport.press(dial, False)
    wait_until(lambda: encoder.settings.get("ups") == initial_ups + 2)
    assert not slot.pressed_by and encoder.settings.get("downs") == initial_downs + 2
    win.open_control_panel()
    print("Hiding the panel released its SDK dial hold and preserved an overlapping physical press.")


def exercise_mixed_dial(win, transport, wait_until, dial):
    from copy import deepcopy

    from streamlux.model import Binding, DialStack
    from streamlux.ui import Gtk

    page = win.deck_page
    encoder = page.dial_binding(dial, "press")
    panel_dial = win.panel.buttons["dials", dial]
    wheel = next(item for item in panel_dial.get_parent().observe_controllers()
                 if isinstance(item, Gtk.EventControllerScroll))
    level = encoder.settings["level"]
    assert wheel.emit("scroll", 0.0, -2.0)
    wait_until(lambda: encoder.settings["level"] == level + 2 and encoder.settings["pressed"] is False)
    assert wheel.emit("scroll", 0.0, 2.0)
    wait_until(lambda: encoder.settings["level"] == level and encoder.settings["pressed"] is False)
    print("Both wheel directions reached the active SDK encoder from the floating panel.")
    cw, ccw = f"{dial}:cw", f"{dial}:ccw"
    left = win.panel.buttons["ccw", dial]
    right = win.panel.buttons["cw", dial]
    initial_brightness = win.workspace.brightness
    initial_level = encoder.settings["level"]
    page.dials[cw] = Binding("brightness", "Light up by four", "4")
    win.refresh()
    wait_until(lambda: right.get_tooltip_text().endswith("Light up by four")
               and left.get_tooltip_text().endswith("Adjust meter"))
    transport.turn(dial, 2)
    wait_until(lambda: win.workspace.brightness == initial_brightness + 8)
    right.emit("clicked")
    wait_until(lambda: win.workspace.brightness == initial_brightness + 12)
    assert encoder.settings["level"] == initial_level

    transport.press(dial, True)
    transport.turn(dial, -3)
    wait_until(lambda: encoder.settings["level"] == initial_level - 3 and encoder.settings["pressed"])
    left.emit("clicked")
    wait_until(lambda: encoder.settings["level"] == initial_level - 4 and not encoder.settings["pressed"])
    transport.press(dial, False)
    wait_until(lambda: encoder.settings["mode"] == "wide")

    page.dials[ccw] = Binding("brightness", "Light down by three", "3")
    win.refresh()
    wait_until(lambda: left.get_tooltip_text().endswith("Light down by three"))
    transport.turn(dial, -2)
    wait_until(lambda: win.workspace.brightness == initial_brightness + 6)
    left.emit("clicked")
    wait_until(lambda: win.workspace.brightness == initial_brightness + 3)
    assert encoder.settings["level"] == initial_level - 4
    del page.dials[cw], page.dials[ccw]
    win.brightness.set_value(initial_brightness)
    win.refresh()

    next_encoder = deepcopy(encoder)
    next_encoder.settings = {"level": 45}
    stack = DialStack([{"press": page.dials.pop(f"{dial}:press")}, {"press": next_encoder}])
    page.dial_stacks[str(dial)] = stack
    win.refresh()
    transport.press(dial, True)
    wait_until(lambda: stack.selected == 1 and next_encoder.settings.get("mode") == "meter")
    transport.turn(dial, -2)
    wait_until(lambda: next_encoder.settings["level"] == 43 and next_encoder.settings["pressed"] is True)
    transport.press(dial, False)
    transport.turn(dial, 1)
    wait_until(lambda: next_encoder.settings["level"] == 44 and next_encoder.settings["pressed"] is False)
    assert next_encoder.settings["mode"] == "meter", "The stack press belongs to layer switching"
    win.activate_dial_layer(stack, 0)
    gesture, point = panel_dial_gesture(win.panel, dial)
    gesture.emit("pressed", 1, *point)
    wait_until(lambda: stack.selected == 1 and next_encoder.settings.get("mode") == "meter")
    level = next_encoder.settings["level"]
    assert wheel.emit("scroll", 0.0, -1.0)
    wait_until(lambda: next_encoder.settings["level"] == level + 1 and next_encoder.settings["pressed"] is True)
    gesture.emit("released", 1, *point)
    assert wheel.emit("scroll", 0.0, 1.0)
    wait_until(lambda: next_encoder.settings["level"] == level and next_encoder.settings["pressed"] is False)
    assert next_encoder.settings["mode"] == "meter", "An on-screen stack press only switches layers"
    print("Holding an on-screen stack preserved the turn gesture across its layer change.")
    page.dial_stacks.pop(str(dial))
    page.dials[f"{dial}:press"] = encoder
    win.refresh()
    print("SDK turns reported the physical hold across a stack change and kept on-screen turns independent.")


def controls(container):
    child = container.get_first_child()
    while child is not None:
        yield child
        child = child.get_next_sibling()


def exercise_touch_without_layout(win, transport, wait_until, dial, left):
    from streamlux.model import Binding
    from streamlux.ui import Gtk

    panel = win.panel
    address = f"{dial}:press"
    page = win.deck_page
    original = page.dials[address]
    touch_only = Binding("plugin", "Touch only", "fixture.dial.touch-only", settings={"touchOnly": True})
    page.dials[address] = touch_only
    win.refresh()
    wait_until(lambda: panel.buttons["dials", dial].get_tooltip_text().splitlines()[0].endswith("Touch only"))
    transport.touch(left + 62, 39)
    wait_until(lambda: touch_only.settings.get("tap") == [62, 39])
    strip, preview = panel.dial_feedback[dial]
    assert preview.frame is None
    assert strip.get_visible(), "The on-screen touch strip is missing for the SDK encoder with no layout"
    assert preview.placeholder.get_visible() and preview.placeholder.get_text() == "Tap strip"
    strip.emit("clicked")
    wait_until(lambda: touch_only.settings.get("tap") == [100, 50] and not touch_only.settings["hold"])

    wait_until(lambda: preview.get_mapped() and preview.get_width() > 0)
    gesture = next(item for item in preview.observe_controllers() if isinstance(item, Gtk.GestureClick))
    x, y = preview.get_width() / 2, preview.get_height() / 2
    with patch.object(win.countdowns, "clock", side_effect=[100.0, 101.0]):
        gesture.emit("pressed", 1, x, y)
        gesture.emit("released", 1, x, y)
    wait_until(lambda: touch_only.settings.get("tap") == [100, 50] and touch_only.settings["hold"])
    assert touch_only.settings["taps"] == 3
    assert preview.frame is None and strip.get_visible()
    page.dials[address] = original
    win.refresh()
    print("The on-screen strip delivered a tap and hold to an SDK encoder with no feedback layout.")


def exercise_gestures(win, store, transport, wait_until, events):
    from streamlux.action_sharing import prepare_action
    from streamlux.elgato_export import export_elgato_action
    from streamlux.model import Page
    from streamlux.ui import Gtk

    share = store.path.parent / "gestures.streamDeckAction"
    action_share(share, "Keypad", {"UUID": "com.elgato.streamdeck.keys.logic",
                                 "Actions": [automation(trigger) for trigger in ("single", "double", "hold")]})
    home = win.deck_page.id
    location = "1,0"
    win.import_shared_action(share, win.profile, win.page, "keys", location)
    triggers = ("single", "double", "hold")
    wait_until(lambda: all(events(name) for name in triggers))
    identities = [events(name)[0][1] for name in triggers]
    assert len(set(identities)) == 3
    packets = win.workspace.plugin_settings["fixture.dial"]["keyEvents"]
    assert all(packet["coordinates"] == {"column": 1, "row": 0}
               for packet in packets if packet["context"] in identities)

    transport.key(1)
    wait_until(lambda: len(events("single")) == 3)
    transport.key(1)
    transport.key(1)
    wait_until(lambda: len(events("double")) == 3)
    for name, identity in zip(triggers[:2], identities, strict=False):
        assert events(name) == [(event, identity) for event in ("willAppear", "keyDown", "keyUp")]

    transport.key(1, pressed=True)
    wait_until(lambda: len(events("hold")) == 2)
    hold = identities[2]
    assert events("hold")[-1] == ("keyDown", hold)
    assert win.plugins.slots["gestures", f"{location}:2"].pressed_by
    transport.key(1, pressed=False)
    wait_until(lambda: events("hold")[-1] == ("keyUp", hold))

    transport.key(1, pressed=True)
    wait_until(lambda: len(events("hold")) == 4)
    win.navigate("next", deck=True)
    wait_until(lambda: len(events("hold")) == 6)
    assert events("hold")[-3:] == [(event, hold) for event in ("keyDown", "keyUp", "willDisappear")]
    assert [event for event, _ in events("single")] == ["willAppear", "keyDown", "keyUp", "willDisappear"]
    transport.key(1, pressed=False)
    transport.key(0)
    wait_until(lambda: win.deck_page.id == home and len(events("hold")) == 7)
    assert events("hold")[-1][1] != hold

    exported = store.path.parent / "exported-gestures.streamDeckAction"
    export_elgato_action(exported, store, win.profile, win.page, "keys", location, plugins=win.plugins.actions)
    placed, _, _ = prepare_action(exported, Page("Target"), "keys", "0,0")
    assert [step.settings["trigger"] for step in placed.keys["0,0"].steps] == list(triggers)

    win.pick("keys", location)
    next(child for child in controls(win.editor) if isinstance(child, Gtk.Button)
         and child.get_label() == "Edit gestures").emit("clicked")
    dialog = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Edit key gestures")
    _, choices, picker, *_, settings = dialog.fields[1]
    picker.set_selected(next(i for i, choice in enumerate(choices) if choice[0] == "empty"))
    picker.set_selected(next(i for i, choice in enumerate(choices) if choice[2] == "Automation"))
    settings.set_text('{"trigger":"edited"}')
    dialog.response(Gtk.ResponseType.OK)
    next(child for child in controls(win.editor) if isinstance(child, Gtk.Button)
         and child.get_label() == "Save binding").emit("clicked")
    saved = store.load().profile.page.keys[location].steps[1]
    assert (saved.value, saved.settings) == ("fixture.dial.automation", {"trigger": "edited"})
    wait_until(lambda: events("edited"))
    transport.key(1)
    transport.key(1)
    wait_until(lambda: [event for event, _ in events("edited")] == ["willAppear", "keyDown", "keyUp"])

    panel = win.panel
    panel.key_pressed(SimpleNamespace(set_state=lambda *_: None), 1, 0, 0, 1)
    wait_until(lambda: events("hold")[-1][0] == "keyDown")
    panel.close()
    wait_until(lambda: events("hold")[-1][0] == "keyUp")
    assert win.deck_page.id == home


def exercise_multi_actions(win, store, transport, wait_until, events):
    from streamlux.action_sharing import prepare_action
    from streamlux.elgato_export import export_elgato_action
    from streamlux.model import Page
    from streamlux.ui import Gtk

    def install(suffix, coord, groups):
        path = store.path.parent / f"{suffix}.streamDeckAction"
        action_share(path, "Keypad", {"UUID": f"com.elgato.streamdeck.multiactions.{suffix}",
                                     "Actions": [{"Actions": group} for group in groups]})
        win.import_shared_action(path, win.profile, win.page, "keys", coord)

    origin = win.deck_page.id
    delay = {"UUID": "com.elgato.streamdeck.multiactions.delay", "Settings": {"delay": 100}}
    install("routine", "2,0", [[automation("first", 1), delay, {"UUID": "com.elgato.streamdeck.page.next"},
                                automation("second"), delay]])
    saved = win.deck_page.keys["2,0"]
    assert [step.multi_state for step in saved.steps if step.kind == "plugin"] == [1, 0]
    wait_until(lambda: events("first") and events("second"))
    transport.key(2)
    wait_until(lambda: not win.sequences.active and len(events("second")) == 4)
    assert win.deck_page.id != origin
    packets = win.workspace.plugin_settings["fixture.dial"]["keyEvents"]
    steps = [packet for packet in packets if packet.get("trigger") in {"first", "second"}
             and packet["event"] in {"keyDown", "keyUp"}]
    assert [(packet["trigger"], packet["event"], packet["desiredState"]) for packet in steps] == [
        ("first", "keyDown", 1), ("first", "keyUp", 1), ("second", "keyDown", 0), ("second", "keyUp", 0)]
    assert all(packet["inSequence"] and "coordinates" not in packet for packet in steps)
    assert {packet["context"] for packet in steps} == {events("first")[0][1], events("second")[0][1]}
    assert saved.steps[0].settings.get("delivered") and saved.steps[3].settings.get("delivered")
    transport.key(0)
    wait_until(lambda: win.deck_page.id == origin)

    exported = store.path.parent / "exported-multi.streamDeckAction"
    export_elgato_action(exported, store, win.profile, win.page, "keys", "2,0", plugins=win.plugins.actions)
    placed, _, _ = prepare_action(exported, Page("Recipient"), "keys", "0,0")
    assert placed.keys["0,0"].steps[0].multi_state == 1
    assert placed.keys["0,0"].steps[0].settings["delivered"]

    install("routine2", "3,0", [[automation("first-state")], [automation("second-state", 1)]])
    row, col = divmod(4, win.hardware.layout.columns)
    install("random", f"{col},{row}", [[automation("random")]])
    wait_until(lambda: all(events(name) for name in ("first-state", "second-state", "random")))
    transport.key(3)
    wait_until(lambda: win.deck_page.keys["3,0"].settings.get("sequence_next") == 1 and len(events("first-state")) == 3)
    transport.key(3)
    wait_until(lambda: win.deck_page.keys["3,0"].settings.get("sequence_next") == 0 and len(events("second-state")) == 3)
    transport.key(4)
    wait_until(lambda: len(events("random")) == 3 and not win.sequences.active)

    win.pick("keys", "2,0")
    next(child for child in controls(win.editor) if isinstance(child, Gtk.Button)
         and child.get_label() == "Edit 5 steps").emit("clicked")
    dialog = next(window for window in Gtk.Window.list_toplevels() if window.get_title() == "Edit action sequence")
    _, choices, picker, *_, state, settings = dialog.fields[0]
    assert not any(name == "Standalone" for _, _, name in choices)
    assert choices[picker.get_selected()][2] == "Automation" and state.get_selected() == 1
    state.set_selected(0)
    settings.set_text('{"trigger":"authored"}')
    dialog.response(Gtk.ResponseType.OK)
    next(child for child in controls(win.editor) if isinstance(child, Gtk.Button)
         and child.get_label() == "Save binding").emit("clicked")
    edited = store.load().profile.page.keys["2,0"].steps[0]
    assert (edited.value, edited.multi_state, edited.settings) == ("fixture.dial.automation", 0, {"trigger": "authored"})


def exercise_panel_toggle(win, transport, wait_until):
    from streamlux.model import Binding

    page = win.deck_page
    binding = page.keys["0,0"]
    page.keys["0,0"] = Binding("toggle_panel")
    session = win.hardware.session
    win.sync_deck_controls()
    transport.key(0)
    wait_until(lambda: win.panel_visible and win.panel.get_mapped())
    panel = win.panel
    transport.key(0)
    wait_until(lambda: not win.panel_visible)
    assert win.panel is panel and win.hardware.owns_input(session) and win.deck_page is page
    panel.close()
    page.keys["0,0"] = binding
    win.sync_deck_controls()


def exercise_device_check_interruptions(win, inventory, deck, transport, wait_until):
    win.show_view("activity")
    win.brightness.set_value(63)
    page_id = win.deck_page.id
    win.sync_deck_controls()
    wait_until(lambda: transport.brightness == 63)
    profile_strip = transport.screen

    queued = []
    with patch.object(win.hardware, "dispatch", side_effect=lambda *event: queued.append(event)):
        transport.key(0)
        wait_until(lambda: len(queued) == 2)
        win.check_start.emit("clicked")
    check = win.device_check
    for callback, *args in queued:
        callback(*args)
    assert "key_press" not in check.observed
    assert win.deck_page.id == page_id
    wait_until(lambda: check.observed.get("initial_frame_written"))
    assert transport.screen != profile_strip and transport.brightness == 40
    queued = []
    with patch.object(win.hardware, "dispatch", side_effect=lambda *event: queued.append(event)):
        transport.key(0)
        wait_until(lambda: len(queued) == 2)
        win.check_stop.emit("clicked")
    assert check.phase == "canceled"
    for callback, *args in queued:
        callback(*args)
    assert win.deck_page.id == page_id, "A key queued during the canceled check ran on the active profile"
    wait_until(lambda: transport.screen == profile_strip and transport.brightness == 63)

    win.check_start.emit("clicked")
    check = win.device_check
    wait_until(lambda: check.observed.get("initial_frame_written"))
    inventory.clear()
    win.scan(now=True)
    wait_until(lambda: check.phase == "canceled" and win.hardware.deck is None)
    assert "disconnected before" in check.reason
    assert "same_device_reopened" not in check.observed
    inventory.append(deck)
    win.scan(now=True)
    wait_until(lambda: win.hardware.deck is deck and transport.screen == profile_strip and transport.brightness == 63)
    print("USB check cancellation and early disconnect restored the profile without running queued actions.")


def exercise_device_check(win, store, inventory, deck, transport, wait_until, dial, left):
    from StreamDeck.Transport.Transport import TransportError

    def exercise_inputs(key, knob):
        transport.key(key)
        transport.turn(knob, -1)
        transport.turn(knob, 1)
        transport.press(knob, True)
        transport.press(knob, False)

    def reject_confirmation_during_usb_failure(check):
        phase = check.phase
        with patch.object(win.hardware.manager, "enumerate", side_effect=TransportError("Test USB discovery failed")):
            win.check_confirm.emit("clicked")
            assert check.phase == phase, "Display confirmation advanced without fresh USB discovery"
            assert win.usb_problem_card.get_visible()
            assert "Test USB discovery failed" in win.usb_problem.get_text()
        win.usb_retry.emit("clicked")
        assert check.phase == phase and not win.usb_problem_card.get_visible()

    win.show_view("activity")
    assert win.check_start.get_sensitive()
    exercise_device_check_interruptions(win, inventory, deck, transport, wait_until)
    win.brightness.set_value(40)
    wait_until(lambda: transport.brightness == 40)
    first_write = len(transport.brightness_writes)
    page_id = win.deck_page.id
    win.check_start.emit("clicked")
    check = win.device_check
    wait_until(lambda: check.observed.get("initial_frame_written"))
    assert win.hardware.last_brightness == transport.brightness == 80
    assert win.check_results.get_visible()
    assert all(cell.get_text() == "Pending" for cells in win.check_input_cells.values() for cell in cells)
    pattern = transport.screen
    first_keys = dict(transport.keys)
    assert len(first_keys) == deck.key_count()

    exercise_inputs(0, dial)
    transport.touch(left + 30, 30)
    wait_until(lambda: win.check_confirm.get_visible())
    assert win.deck_page.id == page_id
    assert "CHECK 1" in win.check_prompt.get_text()
    assert win.check_confirm.get_label() == "I see CHECK 1"
    assert tuple(cell.get_text() for cell in win.check_input_cells["key_press"]) == ("Key 1", "Pending")
    assert win.check_input_cells["clockwise"][0].get_text() == f"Dial {dial + 1} · 1 detent"
    reject_confirmation_during_usb_failure(check)
    win.check_confirm.emit("clicked")
    assert check.phase == "unplug"
    inventory.clear()
    win.scan(now=True)
    wait_until(lambda: check.phase == "reconnect")
    inventory.append(deck)
    with patch.object(transport, "open", side_effect=TransportError("Test USB interface is busy")) as reopen:
        win.scan(now=True)
        assert check.phase == "reconnect" and win.hardware.deck is None
        assert "Test USB interface is busy" in win.check_prompt.get_text()
        assert win.check_retry.get_visible()
        assert "same_device_reopened" not in check.observed
        win.scan()
        reopen.assert_called_once()
    win.check_retry.emit("clicked")
    wait_until(lambda: check.phase == "verify_reconnected_display")
    assert not win.check_retry.get_visible()
    assert "CHECK 2" in win.check_prompt.get_text()
    assert win.check_confirm.get_label() == "I see CHECK 2"
    reconnected_pattern = transport.screen
    assert reconnected_pattern != pattern and transport.keys.keys() == first_keys.keys()
    assert all(transport.keys[index] != image for index, image in first_keys.items())
    reject_confirmation_during_usb_failure(check)
    queued = []
    with patch.object(win.hardware, "dispatch", side_effect=lambda *event: queued.append(event)):
        transport.touch(left + 30, 30)
        wait_until(lambda: len(queued) == 1)
        win.check_confirm.emit("clicked")
    for callback, *args in queued:
        callback(*args)
    assert check.phase == "reconnected_input" and check.observed["reconnected_input"] == {}
    assert win.check_prompt.get_text().startswith("After reconnect")
    assert win.hardware.last_brightness == transport.brightness == 80
    reopened_dial = (dial + 1) % deck.dial_count()
    exercise_inputs(1, reopened_dial)
    wait_until(lambda: len(check.observed["reconnected_input"]) == 4)
    assert tuple(cell.get_text() for cell in win.check_input_cells["key_press"]) == ("Key 1", "Key 2")
    assert win.check_input_cells["counterclockwise"][1].get_text() == f"Dial {reopened_dial + 1} · 1 detent"
    assert tuple(cell.get_text() for cell in win.check_input_cells["touch_tap"]) == ("Tap received", "Pending")
    assert check.phase == "reconnected_input" and transport.screen == reconnected_pattern
    assert win.deck_page.id == page_id and win.workspace.brightness == 40
    transport.press(dial, True)
    wait_until(lambda: dial in win.hardware.held_dials)
    transport.touch(left + 30, 30)
    wait_until(lambda: check.phase == "verify_restored_display")
    assert check.active and win.check_confirm.get_visible()
    assert "profile is back" in win.check_prompt.get_text() and "40% brightness" in win.check_prompt.get_text()
    assert win.check_confirm.get_label() == "Confirm restored profile"
    assert win.check_input_cells["touch_tap"][1].get_text() == "Tap received"
    print("The USB check showed both input passes and the expected display and brightness confirmations.")
    assert win.hardware.last_brightness == transport.brightness == win.workspace.brightness == 40
    assert transport.brightness_writes[first_write:] == [80, 80, 40]
    print("The USB check wrote 80% before and after reconnect, then restored the saved 40%.")
    assert transport.screen not in {pattern, reconnected_pattern}
    reject_confirmation_during_usb_failure(check)
    print("The USB check waited for fresh USB discovery at every display confirmation.")
    queued = []
    with patch.object(win.hardware, "dispatch", side_effect=lambda *event: queued.append(event)):
        transport.key(0)
        wait_until(lambda: len(queued) == 2)
        assert check.report("x11")["status"] == "in_progress"
        win.check_confirm.emit("clicked")
    assert check.phase == "complete"
    for callback, *args in queued:
        callback(*args)
    assert win.deck_page.id == page_id, "A key queued during display confirmation ran on the restored profile"
    print("The USB check waited for the restored profile confirmation before resuming key actions.")
    assert ("dials", dial) in win.deck_view.locked_presses
    transport.press(dial, False)
    wait_until(lambda: ("dials", dial) not in win.deck_view.locked_presses)

    output = store.path.parent / "device-check.json"
    with patch.object(win, "pick_file", side_effect=lambda _title, _patterns, write, **_: write(output)):
        win.check_save.emit("clicked")
    report = json.loads(output.read_text())
    assert win.device_check_path.read_bytes() == output.read_bytes()
    assert report["version"] == 3 and report["status"] == "complete"
    assert report["starting_brightness"] == report["observed"]["restored_brightness"] == 40
    assert report["test_brightness"] == 80
    assert set(report["observed"]) == {"key_press", "counterclockwise", "clockwise", "dial_press", "touch_tap",
                                      "initial_frame_written", "initial_display_confirmed", "device_disappeared",
                                      "same_device_reopened", "reconnected_frame_written",
                                      "reconnected_display_confirmed", "reconnected_input", "restored_brightness",
                                      "restored_display_confirmed"}
    assert report["observed"]["restored_display_confirmed"] is True
    assert report["observed"]["key_press"] == {"control": 1}
    assert report["observed"]["reconnected_input"] == {
        "key_press": {"control": 2}, "counterclockwise": {"dial": reopened_dial + 1, "ticks": -1},
        "clockwise": {"dial": reopened_dial + 1, "ticks": 1}, "dial_press": {"control": reopened_dial + 1},
        "touch_tap": True,
    }
    assert "fixture-plus" not in output.read_text()
    from streamlux.device_check import release_source, verify_report

    assert verify_report(report) == (win.hardware.layout.name, release_source())
    if report["source"] is not None:
        import streamlux

        entrypoint = Path(streamlux.__file__).resolve().parents[1] / "entrypoint.py"
        verified = subprocess.run([sys.executable, "-I", entrypoint, "--verify-device-check", output],
                                  check=True, capture_output=True, text=True)
        assert f"Release source {report['source']} matches the report." in verified.stdout
        print(f"Verified the simulated {report['hardware']['model']} USB report against release source {report['source']}.")
    transport.key(0)
    wait_until(lambda: win.deck_page.id != page_id)
    print("USB check reported the failed reopen and recovered on retry.")


def exercise_check_with_another_deck(win, inventory, deck, transport, other_deck, other_transport, other_id, wait_until,
                                    dial, left, events):
    from streamlux.foreground import Identity
    from streamlux.model import Binding, DeckAssignment, Page, Profile

    profile = win.profile
    win.choose_page(profile.pages[0])
    start_page, switch_page = profile.pages[:2]
    primary = win.deck_view
    other_page = Page("Other deck", keys={
        "0,0": Binding("set_brightness", value="71"),
        "1,0": Binding("switch_profile", value=profile.id,
                       settings={"target_deck": primary.sdk_id, "target_page": switch_page.id}),
        "2,0": Binding("set_brightness", value="72"),
    })
    other_profile = Profile("Other deck", pages=[other_page])
    foreground_page = Page("Foreground controls", keys={"0,0": Binding("mute", "Foreground mute")})
    foreground_profile = Profile("Foreground application", pages=[foreground_page], application_id="fixture-focus.desktop")
    win.workspace.profiles.extend((other_profile, foreground_profile))
    win.workspace.deck_assignments[other_id] = DeckAssignment(primary.hardware.layout, other_profile.id, other_page.id, 70)
    inventory.append(other_deck)
    win.multi_deck_switch.set_active(True)
    wait_until(lambda: other_id in win.usb_views and win.usb_views[other_id].hardware.deck is other_deck)
    other_view = win.usb_views[other_id]
    other_session = other_view.hardware.session
    original_key = transport.keys[0]

    win.show_view("activity")
    transport.press(dial, True)
    wait_until(lambda: bool(events("press")) and events("press")[-1][0] == "keyDown")
    press_context = events("press")[-1][1]
    running_callbacks = []
    with patch.object(win.hardware, "dispatch", side_effect=lambda *event: running_callbacks.append(event)):
        transport.key(0)
        wait_until(lambda: len(running_callbacks) == 2)
        win.usb_input_test_button.emit("clicked")
    for callback, *args in running_callbacks:
        callback(*args)
    assert win.usb_input_test is primary and win.deck_page is start_page
    wait_until(lambda: events("press")[-1] == ("keyUp", press_context))
    held_plugin_events = list(events("press"))
    assert win.usb_input_test_status.get_visible() and not win.check_start.get_sensitive()
    transport.press(dial, False)
    transport.key(0)
    transport.turn(dial, 3)
    transport.press(dial, True)
    transport.touch(left + 30, 30)
    other_transport.key(0)
    wait_until(lambda: (f"{deck.deck_type()} · Touch strip · short", False) in win.activity)
    wait_until(lambda: other_transport.brightness == 71)
    assert (f"{deck.deck_type()} · Dial {dial + 1} · +3", False) in win.activity
    assert (f"{deck.deck_type()} · Key 1 · down", False) in win.activity
    assert win.deck_page is start_page and list(events("press")) == held_plugin_events
    captured_callbacks = []
    with patch.object(win.hardware, "dispatch", side_effect=lambda *event: captured_callbacks.append(event)):
        transport.key(0)
        wait_until(lambda: len(captured_callbacks) == 2)
        win.usb_input_test_button.emit("clicked")
    for callback, *args in captured_callbacks:
        callback(*args)
    assert win.usb_input_test is None and not win.usb_input_test_status.get_visible()
    assert win.deck_page is start_page
    assert ("dials", dial) in primary.locked_presses
    transport.press(dial, False)
    wait_until(lambda: ("dials", dial) not in primary.locked_presses)
    assert list(events("press")) == held_plugin_events
    win.usb_input_test_button.emit("clicked")
    assert win.usb_input_test is primary
    win.show_view("deck")
    assert win.usb_input_test is None
    transport.key(0)
    wait_until(lambda: win.deck_page is switch_page)
    win.choose_page(start_page)
    print("The input test observed key, dial and touch events without running actions, and the other deck kept working.")
    print("The input test released the held plugin action and isolated queued input at both transitions.")

    win.show_view("activity")
    win.check_start.emit("clicked")
    check = win.device_check
    wait_until(lambda: check.observed.get("initial_frame_written"))
    other_transport.key(0)
    wait_until(lambda: other_transport.brightness == 71)
    other_transport.key(1)
    error = ("Finish the USB device check before switching this deck’s profile.", True)
    wait_until(lambda: error in win.activity or win.deck_page is not start_page)
    assert win.deck_page is start_page, "The other deck switched the profile under the active USB check"
    assert check.phase == "input"
    try:
        win.switch_plugin_profile(win.plugins.installed["fixture.dial"], None, None, primary.sdk_id)
    except ValueError as rejected:
        assert str(rejected) == error[0]
    else:
        raise AssertionError("The SDK route accepted a profile switch for the deck under test")

    def provide_test_inputs():
        transport.key(0)
        transport.turn(0, -1)
        transport.turn(0, 1)
        transport.press(0, True)
        transport.press(0, False)
        transport.touch(30, 30)

    provide_test_inputs()
    wait_until(lambda: win.check_confirm.get_visible())
    win.check_confirm.emit("clicked")
    inventory.remove(deck)
    win.scan(now=True)
    wait_until(lambda: check.phase == "reconnect" and win.hardware.deck is None)
    other_transport.key(2)
    wait_until(lambda: other_transport.brightness == 72)
    win.scan(now=True)
    assert other_view.hardware.session is other_session
    assert check.phase == "reconnect" and not check.retryable
    assert "same_device_reopened" not in check.observed

    inventory.append(deck)
    win.scan(now=True)
    wait_until(lambda: check.phase == "verify_reconnected_display")
    assert win.deck_view is primary and win.hardware.deck is deck
    assert other_view.hardware.session is other_session and other_transport.brightness == 72
    win.check_confirm.emit("clicked")
    win.focus_changed(Identity("fixture-focus.desktop"), "")
    assert win.deck_position(other_view) == (foreground_profile, foreground_page)
    assert win.deck_page is start_page, "The foreground application switched the checked deck"
    provide_test_inputs()
    wait_until(lambda: check.phase == "verify_restored_display")
    assert win.deck_page is start_page
    assert transport.keys[0] == original_key, "The restored frame should show the original key"
    win.check_confirm.emit("clicked")
    assert check.phase == "complete"
    assert win.deck_page is foreground_page
    wait_until(lambda: transport.keys[0] != original_key)
    win.focus_changed(None, "")
    assert win.deck_page is start_page
    other_transport.key(1)
    wait_until(lambda: win.deck_page is switch_page)
    print("The checked deck kept its original page through reconnect and resumed foreground profiles after confirmation.")


def exercise(path, desktop, compact, xl):
    from PIL import Image
    from StreamDeck.DeviceManager import USBProductIDs, USBVendorIDs
    from StreamDeck.Devices.StreamDeckPlus import StreamDeckPlus
    from StreamDeck.Devices.StreamDeckPlusXL import StreamDeckPlusXL
    from usb_fixture import ReportTransport

    from streamlux.action_sharing import prepare_action
    from streamlux.action_status import ActionStatus
    from streamlux.elgato_export import export_elgato_action
    from streamlux.hardware import DIAL_LAYOUT_SIZE, DeviceIdentity, Hardware
    from streamlux.model import DIAL_MODES, Binding, Page, Store, Workspace
    from streamlux.ui import Application, GLib, Gtk

    model = StreamDeckPlusXL if xl else StreamDeckPlus
    product = USBProductIDs.USB_PID_STREAMDECK_PLUS_XL if xl else USBProductIDs.USB_PID_STREAMDECK_PLUS
    report_size = 64 if xl else 14
    dial = model.DIAL_COUNT - 1 if xl else 0
    left = dial * DIAL_LAYOUT_SIZE[0]

    class PlusTransport(ReportTransport):
        screen = None

        def __init__(self, path):
            super().__init__(path)
            self.chunks = bytearray()
            self.key_chunks = {}
            self.keys = {}
            self.brightness = None
            self.brightness_writes = []

        def write(self, report):
            if report[:2] == b"\x02\x07":
                index = report[2]
                if report[6:8] == b"\0\0":
                    self.key_chunks[index] = bytearray()
                length = int.from_bytes(report[4:6], "little")
                self.key_chunks[index].extend(report[8:8 + length])
                if report[3]:
                    self.keys[index] = bytes(self.key_chunks[index])
            elif report[:2] == b"\x02\x0c":
                if report[11:13] == b"\0\0":
                    self.chunks.clear()
                length = int.from_bytes(report[13:15], "little")
                self.chunks.extend(report[16:16 + length])
                if report[10]:
                    self.screen = bytes(self.chunks)

        def write_feature(self, report):
            if report[:2] == b"\x03\x08":
                self.brightness = report[2]
                self.brightness_writes.append(self.brightness)

        def turn(self, dial, ticks):
            report = bytearray(report_size)
            report[1], report[4], report[5 + dial] = 3, 1, ticks % 256
            self.reports.put(bytes(report))

        def press(self, dial, pressed):
            report = bytearray(report_size)
            report[1], report[5 + dial] = 3, int(pressed)
            self.reports.put(bytes(report))

        def touch(self, x, y, *, hold=False):
            report = bytearray(report_size)
            report[1], report[4] = 2, 2 if hold else 1
            report[6:10] = x.to_bytes(2, "little") + y.to_bytes(2, "little")
            self.reports.put(bytes(report))

        def key(self, index, *, pressed=None):
            report = bytearray(report_size)
            report[4 + index] = int(pressed is not False)
            self.reports.put(bytes(report))
            if pressed is None:
                self.reports.put(bytes(report_size))

    transport = PlusTransport("fixture-plus")
    deck = model(transport)
    other_transport = PlusTransport("fixture-other-plus")
    other_deck = model(other_transport)
    identities = {item.id(): DeviceIdentity(item.id(), USBVendorIDs.USB_VID_ELGATO, product, serial)
                  for item, serial in ((deck, "plus"), (other_deck, "other-plus"))}
    inventory = [deck]

    def hardware(dispatch, on_event):
        manager = Hardware(dispatch, on_event, identity=lambda item: identities[item.id()])
        manager.manager = SimpleNamespace(enumerate=lambda: inventory)
        return manager

    workspace = Workspace()
    home, other = workspace.profile.page, Page("Other")
    dial_address = f"{dial}:press"
    home.dials[dial_address] = Binding("plugin", "Meter", "fixture.dial.meter")
    home.keys["0,0"] = Binding("next")
    home.keys["1,0"] = Binding("plugin", "Confirm", "fixture.dial.standalone", settings={"trigger": "status"})
    other.keys["0,0"] = Binding("previous")
    workspace.profile.pages.append(other)
    store = Store(path)
    store.save(workspace)
    install_fixture(store)
    app = Application(SimpleNamespace(config=path, preview=False, background=False))
    with patch("streamlux.ui.Hardware", side_effect=hardware):
        app.register(None)
        app.activate()
    win = app.window
    if compact:
        win.set_default_size(960, 660)
    assert desktop in type(win.get_display()).__name__.casefold()
    context = GLib.MainContext.default()

    def wait_until(predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.005)
        raise AssertionError(f"Plus fixture did not settle. {win.device_status()} · {win.activity[-6:]}")

    def binding():
        return win.deck_page.dial_binding(dial, "press")

    def image():
        with Image.open(io.BytesIO(transport.screen)) as frame:
            display = frame.rotate(-model.TOUCHSCREEN_ROTATION, expand=True)
            assert display.size == (model.TOUCHSCREEN_PIXEL_WIDTH, 100)
            return display

    address = ("dials", dial_address)
    try:
        wait_until(lambda: win.hardware.deck is deck and transport.screen and binding().settings.get("level") == 35)
        win.pick(*address)
        win.open_control_panel()
        panel = win.panel
        wait_until(lambda: panel.dial_feedback[dial][1].frame)
        turn = panel.buttons["cw", dial]
        press = panel.buttons["dials", dial]
        strip = panel.dial_feedback[dial][0]
        hint = next(child for child in controls(win.editor) if isinstance(child, Gtk.Label)
                    and child.get_text().startswith("Turn · Adjust meter"))
        assert hint.get_visible() and "Hold strip · Reset meter" in hint.get_text()
        assert turn.get_tooltip_text() == f"Turn dial {dial + 1} right · Adjust meter"
        assert press.get_tooltip_text() == f"Press dial {dial + 1} · Switch display\nScroll to turn"
        assert "Tap strip · Read value" in strip.get_tooltip_text()
        assert "Hold strip · Reset meter" in strip.get_tooltip_text()
        initial = image()
        before = panel.dial_feedback[dial][1].frame
        picture = Image.frombytes("RGB", DIAL_LAYOUT_SIZE, before)
        assert picture.getpixel((30, 59)) == (97, 68, 224)
        assert picture.getpixel((5, 6)) == (48, 38, 8)
        assert picture.getpixel((85, 82)) == (117, 215, 182)
        assert picture.getpixel((130, 82)) == (64, 64, 68)
        expected = initial.getpixel((left + 85, 82))
        assert expected[1] > 170 and expected[2] > 140
        assert binding().settings["column"] == dial
        assert win.editor_dial_feedback[dial][0].get_visible_child_name() == "feedback"
        assert win.editor_dial_feedback[dial][1].frame == before
        assert not panel.dial_feedback[(dial + 1) % model.DIAL_COUNT][0].get_visible()

        def result_key():
            return panel.rendered[1]

        def key_drawn():
            return panel.buttons["keys", 1].get_tooltip_text().endswith("SDK status")

        wait_until(key_drawn)
        key_base = result_key()
        usb_key_base = win.hardware.last[1]
        raw_strip = transport.screen
        store_base = path.read_bytes()
        editor_key, key_badge = win.editor_key_status["1,0"]
        _, dial_badge = win.editor_dial_status[dial]
        transport.key(1)
        transport.touch(left + 18, 30)
        wait_until(lambda: key_badge.status is ActionStatus.OK and dial_badge.status is ActionStatus.ALERT
                   and panel.dial_status[dial].status is ActionStatus.ALERT
                   and result_key()[2] != key_base[2] and win.hardware.last[1] != usb_key_base
                   and transport.screen != raw_strip)
        assert key_badge.badge.get_visible() and dial_badge.badge.get_visible()
        assert strip.get_tooltip_text().endswith("Action failed")
        assert panel.buttons["keys", 1].get_tooltip_text().endswith("Completed")
        assert image().getpixel((left + 5, 6)) == initial.getpixel((left + 5, 6))
        assert image().getpixel((left + 181, 7)) != initial.getpixel((left + 181, 7))
        assert panel.dial_feedback[dial][1].frame == before
        wait_until(lambda: key_drawn() and result_key() == key_base and win.hardware.last[1] == usb_key_base
                   and transport.screen == raw_strip and not dial_badge.badge.get_visible()
                   and panel.dial_status[dial].status is None)
        assert win.editor_key_status["1,0"][0] is editor_key and not key_badge.badge.get_visible()
        assert json.loads(path.read_bytes())["profiles"] == json.loads(store_base)["profiles"]
        print(f"{desktop}: showed temporary SDK results on USB and desktop keys and dial strips, then restored their artwork")

        transport.press(dial, True)
        transport.turn(dial, 25)
        wait_until(lambda: binding().settings["level"] == 60 and panel.dial_feedback[dial][1].frame != before)
        assert binding().settings["pressed"] is True
        assert image().getpixel((left + 129, 81))[1] > 170
        assert image().crop((400, 0, 600, 100)).tobytes() == initial.crop((400, 0, 600, 100)).tobytes()
        transport.press(dial, False)
        wait_until(lambda: binding().settings["mode"] == "wide" and image().getpixel((left + 3, 3))[2] > 120)
        wait_until(lambda: hint.get_text().startswith("Turn · Fine adjustment")
                   and turn.get_tooltip_text().endswith("Fine adjustment"))
        assert hint.get_parent() is win.editor and "Hold strip" not in hint.get_text()
        assert press.get_tooltip_text().splitlines()[0].endswith("Toggle view")
        assert strip.get_tooltip_text().endswith("Tap strip · Show meter details")

        transport.touch(left + 123, 43)
        wait_until(lambda: binding().settings.get("tap") == [123, 43])
        assert binding().settings["hold"] is False
        transport.touch(left + 47, 21, hold=True)
        wait_until(lambda: binding().settings.get("tap") == [47, 21] and binding().settings["hold"])
        wait_until(lambda: hint.get_text().startswith("Turn · Adjust meter")
                   and turn.get_tooltip_text().endswith("Adjust meter"))
        assert "Hold strip · Reset meter" in strip.get_tooltip_text()
        print(f"{desktop}: showed manifest and live SDK dial descriptions in the editor and controls, then restored defaults")
        panel.dial_feedback[dial][0].emit("clicked")
        wait_until(lambda: binding().settings.get("tap") == [100, 50] and not binding().settings["hold"])
        assert store.load().profile.page.dials[dial_address].settings["taps"] == 3

        win.set_deck_sleep(True)
        wait_until(lambda: image().getbbox() is None)
        transport.touch(left + 21, 33)
        wait_until(lambda: not win.hardware.sleeping and image().getpixel((left + 3, 3))[2] > 120)
        assert binding().settings["taps"] == 3

        previous = win.plugins.slots[address].context
        transport.touch(left + 18, 30)
        wait_until(lambda: panel.dial_status[dial].status is ActionStatus.ALERT)
        transport.key(0)
        wait_until(lambda: win.deck_page.id == other.id and not panel.dial_feedback[dial][0].get_visible()
                   and win.workspace.plugin_settings.get("fixture.dial", {}).get("retired") == previous)
        assert address not in win.plugins.slots
        assert image().getpixel((left + 3, 3))[2] < 60
        transport.key(0)
        wait_until(lambda: win.deck_page.id == home.id and panel.dial_feedback[dial][0].get_visible())
        assert win.plugins.slots[address].context != previous
        assert panel.dial_feedback[dial][1].frame is not None
        assert panel.dial_status[dial].status is None and win.editor_dial_status[dial][1].status is None
        assert panel.buttons["cw", dial].get_tooltip_text().endswith("Adjust meter")
        exercise_touch_without_layout(win, transport, wait_until, dial, left)
        exercise_mixed_dial(win, transport, wait_until, dial)
        exercise_panel_dial_hold(win, transport, wait_until, dial)
        exercise_panel_brightness(win, transport, wait_until, dial)

        share = path.parent / "triggers.streamDeckAction"
        action_share(share, "Encoder", {"UUID": "com.elgato.streamdeck.keys.adaptor",
                                        "Actions": [automation(trigger) for trigger in ("left", "press", "right")]})
        win.import_shared_action(share, win.profile, win.page, "dials", dial_address)
        for mode in DIAL_MODES:
            assert win.deck_page.dial_binding(dial, mode).dial_keypad

        def events(trigger):
            return [(item["event"], item["context"]) for item in
                    win.workspace.plugin_settings.get("fixture.dial", {}).get("keyEvents", [])
                    if item.get("trigger") == trigger]

        wait_until(lambda: all(events(name) for name in ("left", "press", "right")))
        left_context, press_context, right_context = (events(name)[0][1] for name in ("left", "press", "right"))
        assert len({left_context, press_context, right_context}) == 3
        assert all(win.plugins.slots["dials", f"{dial}:{mode}"].controller == "Keypad" for mode in DIAL_MODES)
        wait_until(lambda: panel.buttons["cw", dial].get_tooltip_text().endswith("SDK right"))
        transport.turn(dial, -2)
        transport.turn(dial, 3)
        wait_until(lambda: len(events("left")) == 5 and len(events("right")) == 7)
        for name, identity, repeats in (("left", left_context, 2), ("right", right_context, 3)):
            assert events(name) == [("willAppear", identity), *(("keyDown", identity), ("keyUp", identity)) * repeats]
        transport.press(dial, True)
        wait_until(lambda: events("press")[-1] == ("keyDown", press_context))
        transport.press(dial, False)
        wait_until(lambda: events("press")[-1] == ("keyUp", press_context))
        transport.touch(left + 123, 43)
        wait_until(lambda: len(events("press")) == 5)
        panel.buttons["dials", dial].emit("clicked")
        wait_until(lambda: len(events("press")) == 7)
        transport.press(dial, True)
        wait_until(lambda: len(events("press")) == 8)
        transport.key(0)
        wait_until(lambda: events("press")[-1] == ("willDisappear", press_context))
        assert events("press")[-3:] == [("keyDown", press_context), ("keyUp", press_context),
                                         ("willDisappear", press_context)]
        transport.press(dial, False)
        transport.key(0)
        wait_until(lambda: win.deck_page.id == home.id and len(events("press")) == 11)
        assert events("press")[-1][1] != press_context

        exported = path.parent / "exported.streamDeckAction"
        export_elgato_action(exported, store, win.profile, win.page, "dials", dial_address, plugins=win.plugins.actions)
        placed, _, _ = prepare_action(exported, Page("Target"), "dials", "1:press")
        assert [placed.dial_binding(1, mode).settings["trigger"] for mode in DIAL_MODES] == ["press", "right", "left"]

        def keypad_choice():
            for child in controls(win.editor):
                if isinstance(child, Gtk.DropDown):
                    choices = child.get_model()
                    names = [choices.get_string(i) for i in range(choices.get_n_items())]
                    if "Automation · Keypad" in names:
                        return child, names.index("Automation · Keypad")
            raise AssertionError("Keypad plugin action is missing from the dial editor")

        win.pick("dials", f"{dial}:cw")
        picker, index = keypad_choice()
        assert picker.get_selected() == index
        spare = (dial + 1) % model.DIAL_COUNT
        win.pick("dials", f"{spare}:ccw")
        picker, index = keypad_choice()
        picker.set_selected(index)
        save = next(child for child in controls(win.editor) if isinstance(child, Gtk.Button) and child.get_label() == "Save binding")
        save.emit("clicked")
        assigned = store.load().profile.page.dial_binding(spare, "ccw")
        assert assigned and assigned.dial_keypad and assigned.value == "fixture.dial.automation"
        exercise_gestures(win, store, transport, wait_until, events)
        exercise_multi_actions(win, store, transport, wait_until, events)
        exercise_panel_toggle(win, transport, wait_until)
        print(f"{desktop}: toggled on-screen controls from USB without changing the active page or connection")
        exercise_device_check(win, store, inventory, deck, transport, wait_until, dial, left)
        exercise_check_with_another_deck(win, inventory, deck, transport, other_deck, other_transport,
                                         identities[other_deck.id()].sdk_id, wait_until, dial, left, events)
        report = win.device_check_path.read_bytes()
        win.show_view("activity")
        win.start_device_check()
        assert win.device_check.active
        win.cancel_device_check("Canceled another run.")
        assert win.last_check_row.get_visible() and win.device_check_path.read_bytes() == report
        print(f"{desktop}: {deck.deck_type()} routed dial triggers, keypad gestures and Multi Action plugin steps")
        print(f"{desktop}: guided check sent different key and strip frames after reconnect and restored brightness")
    finally:
        app.close_application()

    restarted = Application(SimpleNamespace(config=path, preview=True, background=False))
    restarted.set_application_id("dev.streamlux.DeviceCheckRestartTest")
    restarted.register(None)
    restarted.activate()
    try:
        window = restarted.window
        window.show_view("activity")
        assert window.device_check is None and window.last_check_row.get_visible()
        assert ("Stream Deck + XL" if xl else "Stream Deck +") in window.last_check_summary.get_text()
        output = path.with_name("report-after-restart.json")
        with patch.object(window, "pick_file", side_effect=lambda _title, _patterns, write, **_: write(output)):
            window.check_save_last.emit("clicked")
        assert output.read_bytes() == report
        print(f"{desktop}: reopened Streamlux and exported the last completed USB report after a later cancellation")
    finally:
        restarted.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), default="x11")
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--xl", action="store_true")
    args = parser.parse_args()
    sys.path[:0] = [str(args.payload.resolve()), str(Path(__file__).parent)]
    with tempfile.TemporaryDirectory(prefix="streamlux-dial-") as temp:
        exercise(Path(temp) / "workspace.json", args.desktop, args.compact, args.xl)


if __name__ == "__main__":
    main()
