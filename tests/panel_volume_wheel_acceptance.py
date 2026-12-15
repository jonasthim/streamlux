"""Send wheel events through nested Weston to the packaged controls panel."""

import argparse
import ctypes
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dial_feedback_acceptance import action_share, install_fixture
from sound_acceptance import create_sink, isolated_pipewire


@contextmanager
def pointer_at(panel, widget, wait_for_pointer):
    found, bounds = widget.compute_bounds(panel)
    assert found and bounds.get_width() > 0 and bounds.get_height() > 0
    x = int(bounds.get_x() + bounds.get_width() / 2)
    y = int(bounds.get_y() + bounds.get_height() / 2)
    libx11 = ctypes.CDLL("libX11.so.6")
    xtest = ctypes.CDLL("libXtst.so.6")
    display_type = ctypes.c_void_p
    libx11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    libx11.XOpenDisplay.restype = display_type
    libx11.XCloseDisplay.argtypes = [display_type]
    libx11.XFlush.argtypes = [display_type]
    xtest.XTestFakeMotionEvent.argtypes = [display_type, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
    xtest.XTestFakeButtonEvent.argtypes = [display_type, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
    display = libx11.XOpenDisplay(None)
    assert display, "The private Xvfb display is unavailable"

    def button(number, pressed):
        assert xtest.XTestFakeButtonEvent(display, number, pressed, 0)
        libx11.XFlush(display)

    try:
        assert xtest.XTestFakeMotionEvent(display, -1, x, y, 0)
        libx11.XFlush(display)
        wait_for_pointer(x, y)
        yield button
    finally:
        libx11.XCloseDisplay(display)


def mouse(panel, widget, wait_for_pointer, *buttons):
    with pointer_at(panel, widget, wait_for_pointer) as button:
        for number in buttons:
            button(number, True)
            button(number, False)


def wpctl(*args):
    return subprocess.check_output(["wpctl", *args], text=True, timeout=5).strip()


def exercise(work, runtime, payload):
    from streamlux import control_panel
    from streamlux.action_sharing import prepare_action
    from streamlux.actions import ELGATO_BRIGHTNESS
    from streamlux.audio_devices import list_devices
    from streamlux.importer import ACTION_WHEEL
    from streamlux.model import Binding, Store
    from streamlux.ui import Application, GLib, Gtk

    assert Path(control_panel.__file__).resolve().is_relative_to(payload)
    context = GLib.MainContext.default()

    def wait_until(predicate, description):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.015)
        raise AssertionError(description)

    wait_until(lambda: (runtime / "pipewire-0").is_socket(), "PipeWire socket did not appear")
    name = "streamlux-wheel-fixture"
    create_sink(name, "WheelFixture")
    available = []
    list_devices("output", lambda devices, error: available.append((devices, error)))
    wait_until(lambda: bool(available), "Could not list PipeWire devices")
    devices, error = available[0]
    assert error is None and name in devices, available
    output = str(devices[name].id)
    wpctl("set-volume", output, "68%")

    config = work / "workspace.json"
    store = Store(config)
    workspace = store.load()
    workspace.brightness = 63
    workspace.profile.preview_model = "Stream Deck +"
    workspace.profile.page.dials.update({
        f"0:{mode}": Binding("audio_device", title, level,
                            settings={"audio_kind": "output", "audio_target": name, "audio_operation": operation})
        for mode, title, level, operation in (("cw", "Raise 7", "7", "adjust"),
                                               ("ccw", "Lower 3", "3", "adjust"),
                                               ("press", "Preset 45", "45", "set"))
    })
    workspace.profile.pinned.dials["1:press"] = Binding(
        "plugin", "Touch only", "fixture.dial.touch-only", settings={"touchOnly": True})
    brightness_share = work / "brightness.streamDeckAction"
    action_share(brightness_share, "Encoder", {"UUID": ELGATO_BRIGHTNESS, "Settings": {"actionIdx": 0}})
    imported, _, _ = prepare_action(brightness_share, workspace.profile.page, "dials", "2:press")
    assert imported.dials.keys() == {"2:cw", "2:ccw"}
    workspace.profile.page.dials.update(imported.dials)
    wheel_share = work / "wheel.streamDeckAction"
    action_share(wheel_share, "Encoder", {
        "UUID": ACTION_WHEEL, "Settings": {"CurrentIdx": 0, "InvertRotation": True},
        "Actions": [{"UUID": ELGATO_BRIGHTNESS, "Settings": {"actionIdx": operation},
                     "States": [{"Title": f"Stage {level}%"}]}
                    for operation, level in ((5, 25), (4, 50), (3, 75))],
    })
    imported, _, _ = prepare_action(wheel_share, workspace.profile.page, "dials", "3:press")
    workspace.profile.page.dial_stacks.update(imported.dial_stacks)
    store.save(workspace)
    install_fixture(store)
    app = Application(SimpleNamespace(config=config, preview=True, background=False))
    app.register(None)
    app.activate()
    window = app.window

    def expect_volume(expected):
        def reached():
            nonlocal level
            level = round(float(wpctl("get-volume", output).split()[1]) * 100)
            return level == expected

        level = None
        try:
            wait_until(reached, f"Expected {expected}% after wheel or click")
        except AssertionError as error:
            raise AssertionError(f"{error}. Last reading was {level}%.") from error

    try:
        assert "wayland" in type(window.get_display()).__name__.casefold()
        assert window.hardware.deck is None
        window.set_visible(False)
        window.open_control_panel()
        panel = window.panel
        panel.fullscreen()
        wait_until(lambda: panel.is_fullscreen() and (panel.get_width(), panel.get_height()) == (1360, 880),
                   "Controls did not fill the nested Wayland output")
        position = None

        def pointer_moved(_controller, x, y):
            nonlocal position
            position = (int(x), int(y))

        panel.pointer_motion.connect("enter", pointer_moved)
        panel.pointer_motion.connect("motion", pointer_moved)

        def wait_for_pointer(x, y):
            wait_until(lambda: position == (x, y) and panel.pointer_motion.contains_pointer(),
                       f"The compositor did not move the pointer to {x}, {y}")

        dial = panel.buttons[("dials", 0)]
        expect_volume(68)
        mouse(panel, dial, wait_for_pointer, 4)
        expect_volume(75)
        mouse(panel, dial, wait_for_pointer, 5, 5)
        expect_volume(69)
        mouse(panel, dial, wait_for_pointer, 1)
        expect_volume(45)
        window.page.dials.pop("0:press")
        panel.sync()
        assert not dial.get_sensitive()
        mouse(panel, dial, wait_for_pointer, 4)
        expect_volume(52)

        encoder = window.deck_dial_binding(1, "press")
        wait_until(lambda: encoder.settings.get("level") == 35, "The SDK encoder did not connect")
        sdk_dial = panel.buttons[("dials", 1)]
        mouse(panel, sdk_dial, wait_for_pointer, 4, 4)
        wait_until(lambda: encoder.settings.get("level") == 37, "Clockwise wheel turns did not reach the SDK encoder")
        mouse(panel, sdk_dial, wait_for_pointer, 5)
        wait_until(lambda: encoder.settings.get("level") == 36, "Counterclockwise wheel turns did not reach the SDK encoder")
        assert encoder.settings["pressed"] is False
        assert "Scroll to turn" in sdk_dial.get_tooltip_text()
        print("Wayland wheel events sent both turn directions to a pinned SDK encoder.")

        with pointer_at(panel, sdk_dial, wait_for_pointer) as button:
            button(1, True)
            try:
                wait_until(lambda: encoder.settings.get("downs") == 1, "The SDK encoder did not receive mouse-down")
                button(4, True)
                button(4, False)
                wait_until(lambda: encoder.settings["level"] == 37 and encoder.settings["pressed"] is True,
                           "The SDK encoder did not receive a held clockwise turn")
                button(5, True)
                button(5, False)
                wait_until(lambda: encoder.settings["level"] == 36 and encoder.settings["pressed"] is True,
                           "The SDK encoder did not receive a held counterclockwise turn")
            finally:
                button(1, False)
        wait_until(lambda: encoder.settings.get("ups") == 1, "The SDK encoder did not receive mouse-up")
        mouse(panel, sdk_dial, wait_for_pointer, 4)
        wait_until(lambda: encoder.settings["level"] == 37 and encoder.settings["pressed"] is False,
                   "The SDK encoder remained held after mouse-up")
        assert encoder.settings["downs"] == encoder.settings["ups"] == 1
        print("Wayland mouse press, wheel and release reported held and ordinary SDK turns.")

        brightness = panel.buttons[("dials", 2)]

        def expect_brightness(level, reason):
            wait_until(lambda: window.workspace.brightness == level, reason)

        mouse(panel, brightness, wait_for_pointer, 4)
        expect_brightness(65, "The brightness dial did not step clockwise to 65%")
        window.brightness.set_value(63)
        mouse(panel, brightness, wait_for_pointer, 5)
        expect_brightness(60, "The brightness dial did not step counterclockwise to 60%")
        assert brightness.get_sensitive()
        with pointer_at(panel, brightness, wait_for_pointer) as button:
            button(1, True)
            try:
                wait_until(lambda: 2 in panel.held_dials, "The brightness dial did not accept the hold")
                button(4, True)
                button(4, False)
                expect_brightness(61, "The held brightness dial did not increase by one point")
                button(5, True)
                button(5, False)
                expect_brightness(60, "The held brightness dial did not decrease by one point")
            finally:
                button(1, False)
        wait_until(lambda: 2 not in panel.held_dials, "The brightness dial remained held after mouse-up")
        mouse(panel, brightness, wait_for_pointer, 4)
        expect_brightness(65, "The brightness dial did not return to five-point steps")
        wait_until(lambda: "65%" in brightness.get_child().caption.get_text(), "Brightness feedback did not refresh")
        print("Wayland mouse turns applied five-point brightness steps and one-point held steps.")

        action_wheel = window.page.dial_stacks["3"]
        wheel_button = panel.buttons[("dials", 3)]
        assert action_wheel.wheel and action_wheel.inverted and action_wheel.selected == 0
        mouse(panel, wheel_button, wait_for_pointer, 4)
        wait_until(lambda: action_wheel.selected == 2, "The mouse wheel did not wrap to the last action")
        mouse(panel, wheel_button, wait_for_pointer, 5, 5)
        wait_until(lambda: action_wheel.selected == 1, "The mouse wheel did not select the middle action")
        assert window.workspace.brightness == 65, "Turning the Action Wheel ran an action"
        assert "Action 2 of 3" in wheel_button.get_child().caption.get_text()
        assert panel.buttons[("cw", 3)].get_tooltip_text().endswith("Stage 25%")
        assert panel.buttons[("ccw", 3)].get_tooltip_text().endswith("Stage 75%")
        mouse(panel, wheel_button, wait_for_pointer, 1)
        expect_brightness(50, "The center press did not run the selected Action Wheel binding")
        wait_until(lambda: Store(config).load().profile.page.dial_stacks["3"].selected == 1,
                   "The Action Wheel selection was not saved")
        print("Wayland mouse turns selected across an inverted Action Wheel and its press ran the saved choice.")

        panel.controls.append(Gtk.Box(height_request=1000))
        adjustment = panel.scroller.get_vadjustment()
        wait_until(lambda: adjustment.get_upper() > adjustment.get_page_size() + 30,
                   "Controls did not gain a vertical scrollbar")
        adjustment.set_value(0)
        mouse(panel, panel.buttons[("keys", 0)], wait_for_pointer, 5, 5)
        wait_until(lambda: adjustment.get_value() > 0, "Wheel outside the dial did not scroll the panel")
        expect_volume(52)
    finally:
        app.close_application()
    print("Wayland wheel events turned the volume dial both ways and scrolled the panel outside the dial.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["wayland"], required=True)
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    assert os.environ.get("STREAMLUX_TEST_NESTED_X11") == "1", "Start the test in the private nested compositor"
    payload = args.payload.resolve()
    sys.path.insert(0, str(payload))
    with tempfile.TemporaryDirectory(prefix="streamlux-panel-wheel-") as directory:
        work = Path(directory)
        with isolated_pipewire(work, args.desktop) as runtime:
            exercise(work, runtime, payload)


if __name__ == "__main__":
    main()
