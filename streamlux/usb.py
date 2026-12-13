"""USB discovery and the Galleon 100 SD's Stream Deck interface."""

from pathlib import Path
from struct import unpack_from
from time import monotonic, sleep

from StreamDeck.DeviceManager import DeviceManager
from StreamDeck.Devices.StreamDeck import ControlType, DialEventType
from StreamDeck.Devices.StreamDeckPlus import StreamDeckPlus
from StreamDeck.Transport.Transport import TransportError

from .layouts import GALLEON_100_NAME

GALLEON_USB = (0x1B1C, 0x2B18)
USB_SYSFS = Path("/sys/bus/usb/devices")
KEEPALIVE_INTERVAL = 0.5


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

    def __init__(self, transport, *, sysfs=USB_SYSFS):
        super().__init__(transport)
        self.sysfs = sysfs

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
        super().close()

    def _send_keepalive(self):
        self.device.write_feature(b"\x03\x27" + bytes(30))
        self.next_keepalive = monotonic() + KEEPALIVE_INTERVAL

    def _reset_key_stream(self):
        self._verify_interface()
        self._send_keepalive()
        # Give the firmware time to enter host mode before sending images.
        sleep(0.2)
        super()._reset_key_stream()

    def _verify_interface(self):
        if not is_galleon_interface(self.device.path(), self.sysfs):
            raise TransportError("Galleon Stream Deck interface changed before opening")

    def _read_control_states(self):
        if monotonic() >= self.next_keepalive:
            self._send_keepalive()
        report = self.device.read(4 + self.KEY_COUNT)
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
