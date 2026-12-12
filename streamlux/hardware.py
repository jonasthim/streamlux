import hashlib
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic

from PIL import Image, ImageDraw, ImageFont, ImageOps
from StreamDeck.DeviceManager import DeviceManager
from StreamDeck.ImageHelpers import PILHelper
from StreamDeck.Transport.Transport import TransportError

from .actions import ACTIONS, COLORS
from .model import DIAL_MODES

WHEEL_SIDE_FRACTION = .22

IDLE = "preview"
AUTO = "auto"
SYMBOLS = {
    "empty": "+", "url": "↗", "app": "↗", "window_layout": "◧", "command": "›_", "obs_scene": "▦", "obs_record": "●",
    "file": "▰", "play": "▶", "hotkey": "⌨", "paste_text": "T", "sound": "♪", "stop_sound": "■",
    "next_track": "≫", "prev_track": "≪", "media_stop": "■", "mute": "×", "volume": "♪", "audio_device": "♪",
    "brightness": "☀", "set_brightness": "☀", "sleep_deck": "☾", "page": "▣", "next": "→", "previous": "←",
    "back": "↑", "sequence": "≡", "key_gestures": "◇", "delay": "◷", "plugin": "◆", "unavailable": "!",
}


@dataclass(frozen=True)
class Layout:
    name: str
    rows: int
    columns: int
    dials: int = 0


PREVIEWS = [
    Layout("Stream Deck +", 2, 4, 4),
    Layout("Stream Deck MK.2", 3, 5),
    Layout("Stream Deck Mini", 2, 3),
    Layout("Stream Deck XL", 4, 8),
    Layout("Stream Deck Neo", 2, 4),
]


def font(size):
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default(size=size)


def fit(draw, text, width, face):
    if draw.textlength(text, font=face) <= width:
        return text
    while text and draw.textlength(text + "…", font=face) > width:
        text = text[:-1]
    return text + "…"


def paint_key(size, binding, image_dir):
    if not binding:
        return Image.new("RGB", size, "#0d0d0f")
    width, height = size
    label, _, color, _ = ACTIONS[binding.kind]
    background, foreground = COLORS[color]
    image = Image.new("RGB", size, background)
    if binding.image:
        try:
            with Image.open(image_dir / binding.image) as icon:
                icon = ImageOps.contain(icon.convert("RGBA"), size, Image.Resampling.LANCZOS)
                image.paste(icon, ((width - icon.width) // 2, (height - icon.height) // 2), icon)
        except OSError:
            pass
    draw = ImageDraw.Draw(image)
    if not binding.image:
        draw.text((width / 2, height * .37), SYMBOLS[binding.kind], fill=foreground,
                  font=font(max(12, width // 3)), anchor="mm")
    if binding.show_title:
        face = font(max(9, width // 7))
        title = fit(draw, " ".join((binding.title or label).split()), width - 8, face)
        draw.rectangle((0, height * .69, width, height), fill="#111113")
        draw.text((width / 2, height * .85), title, fill="white", font=face, anchor="mm")
    return image


@dataclass(frozen=True)
class DeviceIdentity:
    path: str
    vendor: int
    product: int
    serial: str = ""

    @property
    def sdk_id(self):
        descriptor = f"{self.vendor:04x}:{self.product:04x}:{self.serial or self.path}"
        return "streamlux-" + hashlib.sha256(descriptor.encode()).hexdigest()[:32]

    def matches(self, other):
        if (self.vendor, self.product) != (other.vendor, other.product):
            return False
        return self.serial == other.serial if self.serial else self.path == other.path


def physical_identity(deck, sysfs=Path("/sys/bus/usb/devices")):
    path = deck.id()
    vendor, product = deck.vendor_id(), deck.product_id()
    serial = ""
    if path and Path(path).name == path:
        # The libusb interface entry resolves to the parent device with its USB descriptors.
        try:
            port = (sysfs / path).resolve().parent
            if (int((port / "idVendor").read_text(), 16),
                    int((port / "idProduct").read_text(), 16)) == (vendor, product):
                serial = (port / "serial").read_text().strip()
        except (OSError, ValueError):
            pass
    return DeviceIdentity(path, vendor, product, serial)


class Hardware:
    def __init__(self, dispatch, callback, *, identity=physical_identity, clock=monotonic):
        self.dispatch = dispatch
        self.callback = callback
        self.identify = identity
        self.clock = clock
        self.manager = None
        self.deck = None
        self.session = None
        self.layout = PREVIEWS[0]
        self.options = {}
        self.identities = {}
        self.preference = None
        self.preferred_name = ""
        self.retry_after = 0.0
        self.sleeping = False
        self.last = {}
        self.last_strip = None
        self.last_brightness = None

    def scan(self):
        if self.manager is None:
            self.manager = DeviceManager()
        self.options = {d.id(): d for d in self.manager.enumerate()
                        if d.key_count() and d.is_visual()}
        self.identities = {path: self.identify(deck) for path, deck in self.options.items()}
        if self.deck:
            current = self.identities.get(self.deck.id())
            if not current or not self.preference or not self.preference.matches(current) or not self.deck.is_open():
                self.close()
        return {key: deck.deck_type() for key, deck in self.options.items()}

    def allow_any_device(self):
        self.preference = None
        self.preferred_name = ""
        self.retry_after = 0.0

    def reconnect_candidate(self, *, now=False):
        if self.deck or not self.options or (not now and self.clock() < self.retry_after):
            return None
        if not self.preference:
            return next(iter(self.options))
        matches = [path for path, identity in self.identities.items() if self.preference.matches(identity)]
        if self.preference.path in matches:
            return self.preference.path
        return matches[0] if len(matches) == 1 else None

    def open(self, identifier):
        self.close()
        if identifier == IDLE:
            self.allow_any_device()
            return
        deck = self.options[identifier]
        self.preference = self.identities[identifier]
        self.preferred_name = deck.deck_type()
        self.layout = Layout(self.preferred_name, *deck.key_layout(), deck.dial_count())
        session = object()

        def emit(group, index, mode, value):
            self.dispatch(self.deliver, session, group, index, mode, value)

        try:
            deck.set_key_callback(lambda _, i, down: emit("keys", i, "press", down))
            deck.set_dial_callback(lambda _, i, event, value: emit(
                "dials", i, "press" if event.name == "PUSH" else "turn", value))
            if deck.is_touch():
                deck.set_touchscreen_callback(lambda _, event, value: emit(
                    "touch", event.name, "touch", value))
            deck.open()
        except (OSError, TransportError, ValueError):
            if deck.is_open():
                deck.close()
            self.delay_reconnect()
            raise
        self.deck = deck
        self.session = session
        self.retry_after = 0.0

    def delay_reconnect(self):
        self.retry_after = self.clock() + 4

    def owns_input(self, session):
        return session is not None and session is self.session and self.deck is not None and self.deck.is_open()

    def deliver(self, session, group, index, mode, value):
        if self.owns_input(session):
            self.callback(group, index, mode, value)
        return False

    def close(self):
        deck, self.deck = self.deck, None
        self.session = None
        self.sleeping = False
        self.last.clear()
        self.last_strip = None
        self.last_brightness = None
        if deck and deck.is_open():
            deck.close()

    def sync(self, page, brightness, image_dir, *, display_dials=None):
        deck = self.deck
        if not deck:
            return
        if self.sleeping:
            brightness = 0
        if brightness != self.last_brightness:
            deck.set_brightness(brightness)
            self.last_brightness = brightness
        key_size = deck.key_image_format()["size"]
        black_key = PILHelper.to_native_key_format(deck, Image.new("RGB", key_size)) if self.sleeping else None
        for index in range(deck.key_count()):
            y, x = divmod(index, self.layout.columns)
            payload = black_key
            if payload is None:
                image = paint_key(key_size, page.keys.get(f"{x},{y}"), image_dir)
                payload = PILHelper.to_native_key_format(deck, image)
            if self.last.get(index) != payload:
                deck.set_key_image(index, payload)
                self.last[index] = payload

        if deck.is_touch() and self.layout.dials:
            width, height = deck.touchscreen_image_format()["size"]
            strip = (Image.new("RGB", (width, height)) if self.sleeping
                     else paint_strip(width, height, self.layout.dials, page, display_dials, image_dir))
            payload = PILHelper.to_native_touchscreen_format(deck, strip)
            if self.last_strip != payload:
                deck.set_touchscreen_image(payload, width=width, height=height)
                self.last_strip = payload


def paint_strip(width, height, dials, page, display_dials=None, image_dir=None):
    strip = Image.new("RGB", (width, height), "#111113")
    draw = ImageDraw.Draw(strip)
    section = width / dials
    title_font = font(min(24, height // 4))
    name_font = font(min(16, height // 5))
    display_dials = page.visible_dials() if display_dials is None else display_dials
    for i in range(dials):
        bindings = [display_dials.get(f"{i}:{mode}") for mode in DIAL_MODES]
        binding = next((b for b in bindings if b), None)
        label = (binding.title or ACTIONS[binding.kind][0]) if binding else "Unassigned"
        stack = page.dial_stacks.get(str(i))
        subtitle = (f"Layer {stack.selected + 1}/{len(stack.layers)}"
                    if stack and stack.show_indicator else f"Dial {i + 1}")
        if i:
            draw.line((i * section, 16, i * section, height - 16), fill="#323238", width=2)
        center = (i + .5) * section
        title_width = section - 12
        title_y, subtitle_y = height * .38, height * .73
        if stack and stack.wheel:
            subtitle = f"{stack.selected + 1}/{len(stack.layers)}"
            if len(stack.layers) > 1:
                rail = section * WHEEL_SIDE_FRACTION
                title_width = section - 2 * rail - 8
                for x, arrow in ((i * section + rail / 2, "‹"), ((i + 1) * section - rail / 2, "›")):
                    draw.text((x, height / 2), arrow, fill="#a1a1aa", font=title_font, anchor="mm")
            if binding and binding.image and image_dir is not None:
                size = max(1, int(min(title_width, height * .38)))
                image = paint_key((size, size), replace(binding, show_title=False), image_dir)
                strip.paste(image, (int(center - size / 2), int(height * .07)))
                title_y, subtitle_y = height * .57, height * .82
        draw.text((center, title_y), fit(draw, label, max(title_width, 1), title_font),
                  fill="#d2f65a", font=title_font, anchor="mm")
        draw.text((center, subtitle_y), subtitle, fill="#a1a1aa",
                  font=name_font, anchor="mm")
    return strip
