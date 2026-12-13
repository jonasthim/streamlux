"""USB discovery and the Galleon 100 SD's Stream Deck interface."""

import os
from pathlib import Path
from struct import unpack_from
from threading import Lock
from time import CLOCK_BOOTTIME, clock_gettime, sleep

from StreamDeck.DeviceManager import DeviceManager
from StreamDeck.Devices.StreamDeck import ControlType, DialEventType
from StreamDeck.Devices.StreamDeckPlus import StreamDeckPlus
from StreamDeck.Transport.Transport import TransportError

from .layouts import GALLEON_100_NAME

GALLEON_USB = (0x1B1C, 0x2B18)
USB_SYSFS = Path("/sys/bus/usb/devices")
KEEPALIVE_INTERVAL = 0.5
HOST_MODE_TIMEOUT = 2.0
HOST_MODE_SETTLE = 1.0
DEVICE_OPEN_SETTLE = 0.2
FEATURE_REPORT_SPACING = 0.002


def host_clock():
    return clock_gettime(CLOCK_BOOTTIME)


def usb_port(path, vendor, product, sysfs=USB_SYSFS):
    if not path or Path(path).name != path:
        return None
    try:
        # The libusb interface entry resolves to the parent device with its USB descriptors.
        parent = (sysfs / path).resolve(strict=True).parent
        if (int((parent / "idVendor").read_text(), 16),
                int((parent / "idProduct").read_text(), 16)) == (vendor, product):
            return parent
    except (OSError, ValueError):
        pass
    return None


def usb_device_permissions(path, vendor, product, *, sysfs=USB_SYSFS, devices=Path("/dev/bus/usb")):
    parent = usb_port(path, vendor, product, sysfs)
    if parent is None:
        return None, "device node could not be located"
    try:
        bus, number = (int((parent / field).read_text()) for field in ("busnum", "devnum"))
    except (OSError, ValueError):
        return None, "device node could not be located"
    node = devices / f"{bus:03d}" / f"{number:03d}"
    try:
        node.stat()
    except FileNotFoundError:
        return None, f"device node missing ({node})"
    except OSError:
        return None, f"device node could not be checked ({node})"
    if os.access(node, os.R_OK | os.W_OK):
        return True, "read/write permissions present"
    return False, "read/write permissions denied"


def is_galleon_interface(path, sysfs):
    if not path or Path(path).name != path:
        return False
    try:
        interface = (sysfs / path).resolve(strict=True)
        parent = interface.parent
        return (int((interface / "bInterfaceNumber").read_text(), 16) == 0
                and (int((parent / "idVendor").read_text(), 16),
                     int((parent / "idProduct").read_text(), 16)) == GALLEON_USB)
    except (OSError, ValueError):
        return False


class USBDeviceManager(DeviceManager):
    def __init__(self, *, sysfs=USB_SYSFS):
        super().__init__()
        self.sysfs = sysfs

    def enumerate(self):
        decks = super().enumerate()
        for transport in self.transport.enumerate(*GALLEON_USB):
            if is_galleon_interface(transport.path(), self.sysfs):
                decks.append(Galleon100SD(transport, sysfs=self.sysfs))
        return decks


class Galleon100SD(StreamDeckPlus):
    """Share the Plus JPEG writers for the Galleon's keys and upper display."""

    DECK_TYPE = GALLEON_100_NAME
    DECK_TOUCH = False
    KEY_COUNT = 12
    KEY_ROWS = 4
    KEY_COLS = 3
    KEY_PIXEL_WIDTH = 160
    KEY_PIXEL_HEIGHT = 160
    DIAL_COUNT = 2
    TOUCHSCREEN_PIXEL_WIDTH = 720
    TOUCHSCREEN_PIXEL_HEIGHT = 384
    # Hardware LED indices in clockwise order, starting at the top of each ring.
    RING_LEDS = ((5, 4, 7, 6), (3, 2, 1, 0))

    def __init__(self, transport, *, sysfs=USB_SYSFS):
        super().__init__(transport)
        self.sysfs = sysfs
        self.host_lock = Lock()
        self.last_keepalive = None
        self.next_feature_at = 0.0
        self.first_keepalive_at = 0.0
        self.display_ready_at = 0.0
        self.stream_ready = False
        self.display_reset = False
        self.output_ready = None

    def open(self):
        if self.is_open():
            return
        self._verify_interface()
        self._setup_reader(None)
        self.last_key_states = [False] * self.KEY_COUNT
        self.last_dial_states = [False] * self.DIAL_COUNT
        try:
            super().open()
        except (OSError, TransportError, ValueError):
            self.close()
            raise

    def close(self):
        self.run_read_thread = False
        with self.host_lock:
            self.stream_ready = False
            super().close()

    def _maintain_host_mode(self, now):
        if self.last_keepalive is None or now - self.last_keepalive >= KEEPALIVE_INTERVAL:
            self._write_feature(0x27)
            sent_at = host_clock()
            if self.last_keepalive is None or sent_at - self.last_keepalive >= HOST_MODE_TIMEOUT:
                self.display_ready_at = sent_at + HOST_MODE_SETTLE
                self.stream_ready = False
            self.last_keepalive = sent_at

    def _write_feature(self, command, *args):
        delay = self.next_feature_at - host_clock()
        if delay > 0:
            sleep(delay)
        self.device.write_feature(bytes((0x03, command, *args)).ljust(32, b"\0"))
        self.next_feature_at = host_clock() + FEATURE_REPORT_SPACING

    def prepare_display(self):
        """Return None while settling, or whether the output cache needs redrawing."""
        with self.host_lock:
            if not self.stream_ready or host_clock() - self.last_keepalive >= HOST_MODE_TIMEOUT:
                return None
            reset, self.display_reset = self.display_reset, False
            return reset

    def _reset_key_stream(self):
        self._verify_interface()
        # The reader observes the firmware's open and host-mode settling deadlines.
        self.first_keepalive_at = host_clock() + DEVICE_OPEN_SETTLE
        self.last_keepalive = None
        self.stream_ready = False

    def _verify_interface(self):
        if not is_galleon_interface(self.device.path(), self.sysfs):
            raise TransportError("Galleon Stream Deck interface changed before opening")

    def _read_control_states(self):
        with self.host_lock:
            now = host_clock()
            if not self.run_read_thread or now < self.first_keepalive_at:
                return None
            self._maintain_host_mode(now)
            if now < self.display_ready_at:
                return None
            notify = not self.stream_ready
            if notify:
                super()._reset_key_stream()
                self.stream_ready = True
                self.display_reset = True
        if notify and self.output_ready is not None:
            self.output_ready()
        report = self.device.read(512)
        if not report:
            return None
        if report[:4] == b"\x01\x00\x0c\x00" and len(report) >= 4 + self.KEY_COUNT:
            return {ControlType.KEY: list(map(bool, report[4:4 + self.KEY_COUNT]))}
        if report[:4] == b"\x01\x03\x03\x00" and len(report) >= 7:
            if report[4] == 0:
                return {ControlType.DIAL: {DialEventType.PUSH: list(map(bool, report[5:7]))}}
            if report[4] == 1:
                return {ControlType.DIAL: {DialEventType.TURN: unpack_from("bb", report, 5)}}
        return None

    def screen_image_format(self):
        return self.touchscreen_image_format()

    def set_screen_image(self, image):
        self.set_touchscreen_image(image, width=self.TOUCHSCREEN_PIXEL_WIDTH, height=self.TOUCHSCREEN_PIXEL_HEIGHT)

    def set_brightness(self, percent):
        if isinstance(percent, float):
            percent = int(100 * percent)
        with self.host_lock:
            self._write_feature(0x08, min(max(percent, 0), 100))

    def set_encoder_ring_colors(self, index, colors):
        with self.host_lock:
            for led, rgb in zip(self.RING_LEDS[index], colors, strict=True):
                self._write_feature(0x24, led, *rgb)
