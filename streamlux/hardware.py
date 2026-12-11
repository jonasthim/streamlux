from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFont, ImageOps
from StreamDeck.DeviceManager import DeviceManager
from StreamDeck.ImageHelpers import PILHelper

from .actions import ACTIONS, COLORS

IDLE = "preview"
SYMBOLS = {
    "empty": "+", "url": "↗", "command": "›_", "file": "▰", "play": "▶",
    "next_track": "≫", "prev_track": "≪", "mute": "×", "volume": "♪",
    "brightness": "☀", "page": "▣", "next": "→", "previous": "←",
    "back": "↑", "sequence": "≡", "delay": "◷", "plugin": "◆", "unavailable": "!",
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


class Hardware:
    def __init__(self, dispatch, callback):
        self.dispatch = dispatch
        self.callback = callback
        self.manager = None
        self.deck = None
        self.layout = PREVIEWS[0]
        self.options = {}
        self.last = {}
        self.last_strip = None
        self.last_brightness = None

    def scan(self):
        if self.manager is None:
            self.manager = DeviceManager()
        self.options = {d.id(): d for d in self.manager.enumerate()
                        if d.key_count() and d.is_visual()}
        if self.deck and (self.deck.id() not in self.options or not self.deck.is_open()):
            self.close()
        return {key: deck.deck_type() for key, deck in self.options.items()}

    def open(self, identifier):
        self.close()
        if identifier == IDLE:
            return
        deck = self.options[identifier]
        try:
            deck.open()
        except Exception:
            if deck.is_open():
                deck.close()
            raise
        self.deck = deck
        self.layout = Layout(deck.deck_type(), *deck.key_layout(), deck.dial_count())

        def emit(current, group, index, mode, value):
            self.dispatch(self.deliver, current, group, index, mode, value)

        deck.set_key_callback(lambda d, i, down: emit(d, "keys", i, "press", down))
        deck.set_dial_callback(lambda d, i, event, value: emit(
            d, "dials", i, "press" if event.name == "PUSH" else "turn", value))
        if deck.is_touch():
            deck.set_touchscreen_callback(lambda d, event, value: emit(
                d, "touch", event.name, "touch", value))

    def deliver(self, deck, group, index, mode, value):
        if deck is self.deck and deck.is_open():
            self.callback(group, index, mode, value)
        return False

    def close(self):
        if self.deck:
            self.deck.close()
            self.deck = None
        self.last.clear()
        self.last_strip = None
        self.last_brightness = None

    def sync(self, page, brightness, image_dir):
        deck = self.deck
        if not deck:
            return
        if brightness != self.last_brightness:
            deck.set_brightness(brightness)
            self.last_brightness = brightness
        for index in range(deck.key_count()):
            y, x = divmod(index, self.layout.columns)
            image = paint_key(deck.key_image_format()["size"], page.keys.get(f"{x},{y}"), image_dir)
            payload = PILHelper.to_native_key_format(deck, image)
            if self.last.get(index) != payload:
                deck.set_key_image(index, payload)
                self.last[index] = payload

        if deck.is_touch() and self.layout.dials:
            width, height = deck.touchscreen_image_format()["size"]
            strip = Image.new("RGB", (width, height), "#111113")
            draw = ImageDraw.Draw(strip)
            section = width / self.layout.dials
            title_font = font(min(24, height // 4))
            name_font = font(min(16, height // 5))
            for i in range(self.layout.dials):
                bindings = [page.dials.get(f"{i}:{mode}") for mode in ("press", "cw", "ccw")]
                binding = next((b for b in bindings if b), None)
                label = (binding.title or ACTIONS[binding.kind][0]) if binding else "Unassigned"
                if i:
                    draw.line((i * section, 16, i * section, height - 16), fill="#323238", width=2)
                center = (i + .5) * section
                draw.text((center, height * .38), fit(draw, label, section - 12, title_font),
                          fill="#d2f65a", font=title_font, anchor="mm")
                draw.text((center, height * .73), f"Dial {i + 1}", fill="#a1a1aa",
                          font=name_font, anchor="mm")
            payload = PILHelper.to_native_touchscreen_format(deck, strip)
            if self.last_strip != payload:
                deck.set_touchscreen_image(payload, width=width, height=height)
                self.last_strip = payload
