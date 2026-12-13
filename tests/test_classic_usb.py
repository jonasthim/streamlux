import io
import unittest
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from StreamDeck.Devices.StreamDeckOriginal import StreamDeckOriginal
from StreamDeck.Devices.StreamDeckOriginalV2 import StreamDeckOriginalV2
from usb_fixture import ReportTransport

from streamlux.elgato_export import target_device_model
from streamlux.hardware import Hardware, physical_identity
from streamlux.importer import store_image
from streamlux.layouts import PREVIEW_MODELS
from streamlux.model import Binding, Profile
from streamlux.usb import USBDeviceManager


class ClassicTransport(ReportTransport):
    def __init__(self, product):
        super().__init__("legacy-usb-fixture")
        self.product = product
        self.images = []
        self.features = []

    def vendor_id(self):
        return 0x0FD9

    def product_id(self):
        return self.product

    def write(self, data):
        self.images.append(bytes(data))

    def write_feature(self, data):
        self.features.append(bytes(data))


class ClassicUSBTests(unittest.TestCase):
    def test_classic_revisions_keep_model_and_route_keys_through_their_own_drivers(self):
        cases = (
            (StreamDeckOriginal, 0x0060, "Stream Deck (2017)", "20GAA9901"),
            (StreamDeckOriginalV2, 0x006D, "Stream Deck (2019)", "20GAA9902"),
        )
        for driver, product, model, identity in cases:
            with self.subTest(model=model), TemporaryDirectory() as work:
                self.exercise(driver, product, model, identity, Path(work))

    def exercise(self, driver, product, model, identity, folder):
        transport = ClassicTransport(product)
        queued, events = Queue(), []
        hardware = Hardware(lambda *args: queued.put(args), lambda *args: events.append(args),
                            identity=lambda deck: physical_identity(deck, sysfs=folder))
        backend = SimpleNamespace(enumerate=lambda vid, pid: [transport] if (vid, pid) == (0x0FD9, product) else [])
        with patch.object(USBDeviceManager, "_get_transport", return_value=backend):
            hardware.scan()
        deck = hardware.options[transport.path()]
        self.assertIsInstance(deck, driver)
        hardware.open(deck.id())
        try:
            self.assertEqual(hardware.layout.model_name, model)
            self.assertEqual((hardware.layout.rows, hardware.layout.columns), (3, 5))
            self.assertEqual(target_device_model(Profile("Detected"), PREVIEW_MODELS[hardware.layout.model_name]),
                             identity)
            profile = Profile("Archive", source_model=identity)
            for position, color in (("0,0", "red"), ("4,2", "blue")):
                with io.BytesIO() as raw:
                    Image.new("RGB", (72, 72), color).save(raw, "PNG")
                    artwork = store_image(folder, raw.getvalue())
                profile.page.keys[position] = Binding("paste_text", value=color, image=artwork, show_title=False)
            transport.images.clear()
            hardware.sync(profile.page, 63, folder)
            self.assertTrue(all(len(report) == deck.IMAGE_REPORT_LENGTH for report in transport.images))

            if driver is StreamDeckOriginal:
                self.assertEqual(transport.features[-1][:6], bytes([5, 0x55, 0xAA, 0xD1, 1, 63]))
                self.assertEqual(len(transport.images), 30)
                self.assertEqual({report[5] for report in transport.images}, set(range(1, 16)))
                images = [self.legacy_image(transport.images, key) for key in (5, 11)]
                report_header, buttons = b"\x01", (4, 10)
            else:
                self.assertEqual(transport.features[-1][:3], b"\x03\x08\x3f")
                self.assertEqual({report[2] for report in transport.images}, set(range(15)))
                images = [b"".join(report[8:8 + int.from_bytes(report[4:6], "little")]
                                   for report in transport.images if report[2] == key) for key in (0, 14)]
                report_header, buttons = b"\x01\x00\x0f\x00", (0, 14)

            for raw, channel in zip(images, (0, 2), strict=True):
                with Image.open(io.BytesIO(raw)) as image:
                    self.assertEqual(image.format, deck.KEY_IMAGE_FORMAT)
                    pixel = image.convert("RGB").getpixel((36, 36))
                    self.assertEqual(max(range(3), key=pixel.__getitem__), channel)
                    self.assertGreater(pixel[channel], 245)

            transport.reports.put(report_header + bytes(int(index in buttons) for index in range(15)))
            transport.reports.put(report_header + bytes(15))
            for _ in range(4):
                deliver, *event = queued.get(timeout=3)
                deliver(*event)
            self.assertEqual(events, [("keys", key, "press", pressed) for pressed in (True, False) for key in (0, 14)])
        finally:
            hardware.close()

    def legacy_image(self, reports, key):
        first, second = [report for report in reports if report[5] == key]
        self.assertEqual((first[2], second[2], first[4], second[4]), (1, 2, 0, 1))
        image_size = int.from_bytes(first[18:22], "little")
        half = image_size // 2
        return first[16:16 + half] + second[16:16 + image_size - half]
