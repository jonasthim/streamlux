import io
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageChops
from StreamDeck.Transport.Transport import TransportError

from streamlux.action_status import ActionStatus, ObsStatus
from streamlux.audio_devices import volume_dial_bindings
from streamlux.audio_monitor import AudioReading
from streamlux.hardware import DIAL_LAYOUT_SIZE, IDLE, DeviceIdentity, Hardware, paint_key, paint_strip
from streamlux.importer import store_image
from streamlux.model import Binding, DialStack, Page
from streamlux.title_style import TitleStyle


class Deck:
    def __init__(self, path, serial):
        self.identity = DeviceIdentity(path, 0x0FD9, 0x0084, serial)
        self.opened = False
        self.fail_open = False
        self.writes = []
        self.key_images = {}
        self.strip = None

    def id(self):
        return self.identity.path

    def deck_type(self):
        return "Stream Deck +"

    def key_layout(self):
        return 2, 4

    def key_count(self):
        return 8

    def dial_count(self):
        return 4

    def is_touch(self):
        return True

    def is_visual(self):
        return True

    def is_open(self):
        return self.opened

    def open(self):
        if self.fail_open:
            raise TransportError("Interface is busy")
        self.opened = True

    def close(self):
        self.opened = False

    def set_key_callback(self, callback):
        self.key_callback = callback

    def set_dial_callback(self, callback):
        self.dial_callback = callback

    def set_touchscreen_callback(self, callback):
        self.touch_callback = callback

    def key_image_format(self):
        return {"size": (72, 72), "format": "JPEG", "flip": (False, False), "rotation": 0}

    def touchscreen_image_format(self):
        return {**self.key_image_format(), "size": (800, 100)}

    def set_key_image(self, index, image):
        assert image.startswith(b"\xff\xd8")
        self.writes.append(("key", index))
        self.key_images[index] = image

    def set_touchscreen_image(self, image, *, width, height):
        assert image.startswith(b"\xff\xd8")
        self.writes.append(("strip", width, height))
        self.strip = image

    def set_brightness(self, value):
        self.writes.append(("brightness", value))


class HardwareTest(unittest.TestCase):
    def test_native_obs_keys_render_and_repaint_when_live_state_changes(self):
        deck = Deck("usb-1", "demo-A")
        self.scan(deck)
        self.hardware.open(deck.id())
        keys = {"0,0": Binding("obs_mute", "Microphone", "Mic"),
                "1,0": Binding("obs_source", "Overlay", "Overlay")}
        page = Page("Home", keys=keys)
        self.hardware.sync(page, 67, Path("."), key_statuses={"0,0": ObsStatus.LIVE, "1,0": ObsStatus.SHOWN})
        initial = deck.key_images.copy()
        deck.writes.clear()
        self.hardware.sync(page, 67, Path("."), key_statuses={"0,0": ObsStatus.MUTED, "1,0": ObsStatus.HIDDEN})
        self.assertEqual(deck.writes, [("key", 0), ("key", 1)])
        self.assertNotEqual(deck.key_images[0], initial[0])
        self.assertNotEqual(deck.key_images[1], initial[1])

    def test_title_font_style_underline_and_outline_change_only_the_caption(self):
        style = TitleStyle("bottom", 16, "#ffffff", "DejaVu Sans", "Regular")
        binding = Binding("play", "Play", title_style=style)
        baseline = paint_key((72, 72), binding, Path("."))
        for change in ({"font_style": "Bold Italic"}, {"underline": True}, {"outline": 2}):
            with self.subTest(change=change):
                binding.title_style = replace(style, **change)
                styled = paint_key((72, 72), binding, Path("."))
                difference = ImageChops.difference(baseline, styled).getbbox()
                self.assertIsNotNone(difference)
                self.assertGreaterEqual(difference[1], 48)

    def setUp(self):
        self.now = 10
        self.queued = []
        self.received = []
        self.inventory = []
        self.hardware = Hardware(lambda *args: self.queued.append(args),
                                 lambda *event: self.received.append(event),
                                 identity=lambda deck: deck.identity, clock=lambda: self.now)
        self.hardware.manager = SimpleNamespace(enumerate=lambda: self.inventory)
        self.addCleanup(self.hardware.close)

    def scan(self, *decks):
        self.inventory = decks
        self.hardware.scan()

    def test_temporary_open_error_keeps_preference_for_retry(self):
        target = Deck("usb-1", "demo-A")
        other = Deck("usb-2", "demo-B")
        target.fail_open = True
        self.scan(target, other)
        with self.assertRaises(TransportError):
            self.hardware.open(target.id())
        self.assertIsNone(self.hardware.reconnect_candidate())
        self.assertEqual(self.hardware.reconnect_candidate(now=True), target.id())

        self.now += 4
        self.scan(other)
        self.assertIsNone(self.hardware.reconnect_candidate())
        self.scan(other, target)
        target.fail_open = False
        self.hardware.open(self.hardware.reconnect_candidate())
        self.assertIs(self.hardware.deck, target)

    def test_serial_matches_across_ports_without_adopting_another_deck(self):
        target = Deck("usb-1", "demo-A")
        replacement = Deck("usb-1", "demo-B")
        moved = Deck("usb-2", "demo-A")
        self.scan(target)
        self.hardware.open(target.id())
        self.scan(replacement)
        self.assertFalse(target.is_open())
        self.assertIsNone(self.hardware.reconnect_candidate())
        self.scan(replacement, moved)
        self.assertEqual(self.hardware.reconnect_candidate(), moved.id())
        self.hardware.open(moved.id())
        self.assertEqual(target.identity.sdk_id, moved.identity.sdk_id)
        self.assertNotEqual(target.identity.sdk_id, replacement.identity.sdk_id)
        self.hardware.open(IDLE)
        self.assertEqual(self.hardware.reconnect_candidate(), replacement.id())

    def test_startup_waits_for_the_saved_deck_and_handles_ambiguous_ids(self):
        original = Deck("usb-1", "demo-A")
        other = Deck("usb-1", "demo-B")
        moved = Deck("usb-2", "demo-A")
        duplicate = Deck("usb-3", "demo-A")
        remembered = original.identity.sdk_id
        self.scan(other)
        self.assertIsNone(self.hardware.reconnect_candidate(remembered=remembered))
        self.scan(other, moved)
        self.assertEqual(self.hardware.reconnect_candidate(remembered=remembered), moved.id())
        self.scan(other, moved, duplicate)
        self.assertIsNone(self.hardware.reconnect_candidate(remembered=remembered))

    def test_reconnect_repaints_and_drops_callbacks_queued_on_old_handle(self):
        target = Deck("usb-1", "demo-A")
        reconnected = Deck("usb-1", "demo-A")
        page = Page("Home")
        self.scan(target)
        self.hardware.open(target.id())
        self.hardware.sync(page, 67, Path("."))
        self.hardware.sync(page, 67, Path("."))
        target.key_callback(target, 0, False)
        target.close()
        self.scan(reconnected)
        self.hardware.open(self.hardware.reconnect_candidate())
        self.hardware.sync(page, 67, Path("."))
        reconnected.key_callback(reconnected, 1, True)

        for callback, *args in self.queued:
            callback(*args)
        expected = [("brightness", 67), *(("key", i) for i in range(8)), ("strip", 800, 100)]
        self.assertEqual(target.writes, expected)
        self.assertEqual(reconnected.writes, expected)
        self.assertEqual(self.received, [("keys", 1, "press", True)])

    def test_animation_updates_key_and_strip_without_retransmitting_static_controls(self):
        deck = Deck("usb-1", "demo-A")
        self.scan(deck)
        self.hardware.open(deck.id())
        with TemporaryDirectory() as work, io.BytesIO() as raw:
            red, blue = (Image.new("RGB", (72, 72), color) for color in ("red", "blue"))
            red.save(raw, "GIF", save_all=True, append_images=[blue], duration=[50, 50], loop=0)
            directory = Path(work)
            image = store_image(directory, raw.getvalue())
            animated = Binding("paste_text", value="Animated", image=image, show_title=False)
            page = Page("Home", keys={"0,0": animated, "1,0": Binding("paste_text", "Static")},
                        dial_stacks={"0": DialStack([{"press": animated}], wheel=True)})
            with patch("streamlux.image_animation.elapsed_ms", return_value=0) as clock:
                self.hardware.sync(page, 67, directory)
                self.assertEqual(self.hardware.animated_keys, {0})
                self.assertTrue(self.hardware.animated_strip)
                first = deck.key_images[0], deck.strip
                deck.writes.clear()
                clock.return_value = 100
                self.hardware.sync(page, 67, directory, animated_only=True)
                second = deck.key_images[0], deck.strip
                self.assertNotEqual(second[0], first[0])
                self.assertNotEqual(second[1], first[1])
                self.assertEqual(deck.writes, [("key", 0), ("strip", 800, 100)])
                self.hardware.sync(page, 67, directory, animated_only=True)
                self.assertEqual(len(deck.writes), 2)
                clock.return_value = 200
                self.hardware.sync(page, 67, directory, animated_only=True)
                self.assertEqual((deck.key_images[0], deck.strip), first)

    def test_audio_updates_skip_unchanged_generated_keys_and_repaint_after_idle(self):
        deck = Deck("usb-1", "demo-A")
        self.scan(deck)
        self.hardware.open(deck.id())
        audio = Binding("audio_app", "Music", settings={"audio_target": "test"})
        shortcut = Binding("hotkey", "Save", "Ctrl+S")
        page = Page("Home", keys={"0,0": audio, "1,0": shortcut})
        directory = Path(".")

        with patch("streamlux.hardware.paint_key", wraps=paint_key) as render:
            self.hardware.sync(page, 67, directory, audio_frames={"test": AudioReading("20%", "mint")})
            self.assertEqual(render.call_count, 8)
            saved = deck.key_images.copy()
            render.reset_mock()
            deck.writes.clear()
            levels = {"test": AudioReading("40%", "mint")}
            self.hardware.sync(page, 67, directory, audio_frames=levels)
            self.assertEqual(render.call_count, 1)
            self.assertEqual(deck.writes, [("key", 0)])
            self.assertNotEqual(deck.key_images[0], saved[0])

            shortcut.title = "Save As"
            self.hardware.sync(page, 67, directory, audio_frames=levels)
            edited = deck.key_images[1]
            self.assertNotEqual(edited, saved[1])
            self.hardware.sync(page, 67, directory, audio_frames=levels, key_statuses={"1,0": ActionStatus.OK})
            self.assertNotEqual(deck.key_images[1], edited)
            self.hardware.sync(page, 67, directory, audio_frames=levels)
            self.assertEqual(deck.key_images[1], edited)
            self.assertEqual(render.call_count, 4)

            active = deck.key_images.copy()
            self.hardware.sync_idle()
            self.assertNotEqual(deck.key_images[1], edited)
            render.reset_mock()
            self.hardware.sync(page, 67, directory, audio_frames=levels)
            self.assertEqual(render.call_count, 8)
            self.assertEqual(deck.key_images, active)

    def test_system_volume_badge_preserves_custom_key_artwork(self):
        size = (72, 72)
        with TemporaryDirectory() as work, io.BytesIO() as raw:
            Image.new("RGB", size, "#265378").save(raw, "PNG")
            directory = Path(work)
            image = store_image(directory, raw.getvalue())
            binding = Binding("mute", "Speakers", image=image, show_title=False)
            static = paint_key(size, binding, directory)
            active = paint_key(size, binding, directory, audio=AudioReading("65%", "mint", level=65))
            muted = paint_key(size, binding, directory, audio=AudioReading("Muted", "amber", "65%", 65))
            for frame in (active, muted):
                bounds = ImageChops.difference(static, frame).getbbox()
                self.assertIsNotNone(bounds)
                self.assertLess(bounds[3], 24)
            self.assertIsNotNone(ImageChops.difference(active, muted).getbbox())

    def test_layer_position_stays_visible_on_volume_and_sdk_strip_faces(self):
        layer = volume_dial_bindings(Binding("volume", "Volume", "5"))
        stack = DialStack([layer, layer.copy()])
        page = Page("Home", dial_stacks={"0": stack})
        readings = {("output", ""): AudioReading("Muted", "amber", "50%", 50)}
        tile = Image.new("RGB", DIAL_LAYOUT_SIZE, "#271a30").tobytes()
        for frames in ({}, {0: tile}):
            with self.subTest(sdk=bool(frames)):
                def render(*, selected=0, indicator=True):
                    stack.selected = selected
                    stack.show_indicator = indicator
                    return paint_strip(800, 100, 4, page, audio_frames=readings, dial_frames=frames)

                first, second = render(), render(selected=1)
                hidden = render(indicator=False)
                for difference in (ImageChops.difference(first, second), ImageChops.difference(first, hidden)):
                    left, top, right, bottom = difference.getbbox()
                    self.assertGreater(left, 145)
                    self.assertGreater(top, 79)
                    self.assertLessEqual(right, 200)
                    self.assertLessEqual(bottom, 100)

    def test_strip_renders_and_updates_each_independent_dial_trigger(self):
        output = {"audio_kind": "output", "audio_target": ""}
        page = Page("Mixed dial", dials={
            "0:ccw": Binding("audio_device", "Lower 3", "3", settings={**output, "audio_operation": "adjust"}),
            "0:press": Binding("audio_device", "Set 45", "45", settings={**output, "audio_operation": "set"}),
            "0:cw": Binding("volume", "Raise 7", "7"),
        })
        target = ("output", "")
        for width, dials in ((800, 4), (1200, 6)):
            with self.subTest(dials=dials):
                def render(level):
                    return paint_strip(width, 100, dials, page, audio_frames={target: AudioReading(level, "mint")})

                reference = render("45%")
                for mode, top, bottom in (("ccw", 0, 30), ("press", 30, 55), ("cw", 55, 80)):
                    binding = page.dials[f"0:{mode}"]
                    previous, binding.title = binding.title, "Edited action"
                    changed = ImageChops.difference(reference, render("45%")).getbbox()
                    binding.title = previous
                    self.assertIsNotNone(changed, mode)
                    self.assertGreaterEqual(changed[1], top)
                    self.assertLessEqual(changed[2], 200)
                    self.assertLessEqual(changed[3], bottom)
                meter = ImageChops.difference(reference, render("70%")).getbbox()
                self.assertIsNotNone(meter)
                self.assertGreaterEqual(meter[1], 77)

    def test_strip_keeps_live_readings_with_their_independent_dial_targets(self):
        left, middle, right = "id:music", ("input", "microphone"), ("output", "")
        page = Page("Three audio targets", dials={
            "0:ccw": Binding("audio_app", "Music", "3", settings={"audio_target": left, "audio_operation": "adjust"}),
            "0:press": Binding("audio_device", "Microphone", settings={"audio_kind": "input",
                                "audio_target": "microphone", "audio_operation": "toggle"}),
            "0:cw": Binding("volume", "Speakers", "7"),
        })
        readings = dict.fromkeys((left, middle, right), AudioReading("48%", "mint", level=48))
        for width, dials in ((800, 4), (1200, 6)):
            with self.subTest(dials=dials):
                reference = paint_strip(width, 100, dials, page, audio_frames=readings)
                for target, top, bottom in ((left, 0, 34), (middle, 34, 64), (right, 64, 100)):
                    updated = {**readings, target: AudioReading("Muted", "amber", "48%", 48)}
                    frame = paint_strip(width, 100, dials, page, audio_frames=updated)
                    bounds = ImageChops.difference(reference, frame).getbbox()
                    self.assertIsNotNone(bounds, target)
                    self.assertGreater(bounds[0], 95)
                    self.assertGreaterEqual(bounds[1], top)
                    self.assertLessEqual(bounds[2], 200)
                    self.assertLessEqual(bounds[3], bottom)

    def test_input_queued_across_a_lock_is_discarded(self):
        deck = Deck("usb-1", "demo-A")
        self.scan(deck)
        self.hardware.open(deck.id())
        suppressed = []
        self.hardware.locked_input = lambda *event: suppressed.append(event)
        deck.key_callback(deck, 0, True)
        self.hardware.set_input_locked(True)
        deck.key_callback(deck, 0, False)
        deck.dial_callback(deck, 2, SimpleNamespace(name="PUSH"), True)
        self.hardware.set_input_locked(False)
        deck.dial_callback(deck, 2, SimpleNamespace(name="PUSH"), False)
        deck.key_callback(deck, 1, True)
        for callback, *args in self.queued:
            callback(*args)
        self.assertEqual(suppressed, [
            ("keys", 0, "press", True), ("keys", 0, "press", False), ("dials", 2, "press", True),
        ])
        self.assertEqual(self.received, [("dials", 2, "press", False), ("keys", 1, "press", True)])
        self.assertEqual(self.hardware.held_buttons, {("keys", 1)})
