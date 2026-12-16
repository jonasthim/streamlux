import hashlib
from dataclasses import dataclass, replace
from math import cos, sin, tau
from time import monotonic

from PIL import Image, ImageDraw, ImageFont, ImageOps
from StreamDeck.Devices.StreamDeckStudio import StreamDeckStudio
from StreamDeck.ImageHelpers import PILHelper
from StreamDeck.Transport.Transport import TransportError

from . import clocks, countdowns
from .action_status import paint_status
from .actions import (
    ACTIONS,
    CLAUDE_USAGE_CAPTION,
    COLORS,
    SWITCH_FACE_KINDS,
    dial_artwork_face,
    switch_face_title,
    switch_next,
)
from .audio_devices import OUTPUT_CYCLE, SYSTEM_VOLUME_ACTIONS
from .audio_mixer import mixer_step_key
from .audio_monitor import AudioReading, audio_key_title, audio_reading, audio_target, audio_title, dial_audio_binding
from .dial_presentation import DIAL_TRIGGER_MARKS, dial_trigger_label, independent_dial_actions
from .image_animation import AnimationSample
from .infobar import INFOBAR_LAYOUT_SIZE
from .key_macro import KEY_MACRO
from .layouts import (
    CLASSIC_USB_MODELS,
    PREVIEWS,
    fit_profile,  # noqa: F401
)
from .model import DIAL_MODES, Layout
from .screensaver import compose_artwork
from .title_font import match_title_font
from .usb import (
    USB_SYSFS,
    Galleon100SD,
    USBDeviceManager,
    usb_device_permissions,
    usb_port,
)

WHEEL_SIDE_FRACTION = .22
DIAL_LAYOUT_SIZE = (200, 100)
DIAL_AUDIO_COLORS = {"mint": (83, 164, 135), "amber": (255, 166, 68), "neutral": (150, 150, 160)}

IDLE = "preview"
AUTO = "auto"
SYMBOLS = {
    "empty": "+", "url": "↗", "app": "↗", "window_layout": "◧", "command": "›_", "obs_scene": "▦", "obs_record": "●",
    "obs_mute": "♪", "obs_source": "◈",
    "obs_stream": "↔", "obs_stream_start": "▶", "obs_stream_stop": "■",
    "obs_record_start": "●", "obs_record_stop": "■", "obs_replay_toggle": "↔",
    "obs_replay_start": "▶", "obs_replay_stop": "■", "obs_replay_save": "↶",
    "obs_screenshot": "▣",
    "obs_studio_mode": "◫", "obs_studio_enable": "◫", "obs_studio_disable": "◫",
    "obs_preview_scene": "▦", "obs_studio_take": "→",
    "tipeee_trigger": "▣",
    "twitch_viewers": "●",
    "twitch_message": "▤",
    "twitch_slow": "◷",
    "twitch_subscribers": "★",
    "x_compose": "✎",
    "x_publish": "↗",
    "system_cpu": "▦",
    "system_memory": "▰",
    "system_network": "↕",
    "close_app": "×", "tutorial": "?",
    "file": "▰", "play": "▶", "hotkey": "⌨", KEY_MACRO: "⌨", "paste_text": "T", "type_text": "T",
    "sound": "♪", "stop_sound": "■",
    "next_track": "≫", "prev_track": "≪", "media_stop": "■", "mute": "×", "volume": "♪", "audio_device": "♪",
    "media_seek": "⇆", "media_restart": "↶", "media_volume": "♪", "media_mute": "×", "media_shuffle": "⇄", "media_repeat": "↻",
    "media_now_playing": "♫", "media_cover": "◉", "media_dial": "♫", "media_rack": "♫",
    "audio_app": "♪", "audio_mixer": "≋", "audio_mixer_channel": "≋", OUTPUT_CYCLE: "⇄", "toggle_panel": "▦",
    "brightness": "☀", "set_brightness": "☀", "sleep_deck": "☾", "page": "▣", "switch_profile": "▣",
    "next": "→", "previous": "←", "page_history": "↶", "page_home": "⌂",
    "session_lock": "◆", "screen_off": "□", "keep_awake": "☀", "session_sleep": "☾",
    "session_logout": "↗", "session_restart": "↻", "session_shutdown": "⏻",
    "ha_toggle": "◉", "ha_brightness": "☀", "ha_cycle": "↻", "ha_scene": "▦",
    "ha_on": "●", "ha_off": "○",
    "ha_sensor": "◷", "ha_room": "⌂", "ha_room_toggle": "⌂", "ha_room_channel": "⌂",
    "claude_session": "›_", "claude_continue": "→", "claude_usage": "▤", "claude_rack": "≡",
    "claude_session_channel": "›_",
    "back": "↑", "sequence": "≡", "random_action": "⚄", "key_gestures": "◇", "delay": "◷", "clock": "◷",
    "plugin": "◆", "unavailable": "!",
}


def font(size, style=None):
    if style and (style.family or style.font_style not in (None, "Regular")):
        match = match_title_font(style.family, style.font_style)
        if match is not None:
            path, index = match
            try:
                return ImageFont.truetype(path, size, index=index)
            except OSError:
                pass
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


def key_caption_box(height, binding):
    style = binding.title_style
    position = style.position if style and binding.show_title else None
    if position is None:
        return None
    band = max(1, round(height * .31))
    top = {"top": 0, "middle": (height - band) // 2, "bottom": height - band}[position]
    return top, top + band


def key_body(height, caption_box):
    if caption_box is None:
        return 0, height
    top, bottom = caption_box
    if top >= height - bottom:
        return 0, top
    return bottom, height - bottom


def paint_caption(draw, size, binding, text, default_y, default_font, *, caption_box=None, backdrop=False):
    width, height = size
    style = binding.title_style if binding.show_title else None
    y = default_y
    if caption_box is not None:
        top, bottom = caption_box
        y = (top + bottom) / 2
    else:
        top, bottom = height * .69, height
    if backdrop:
        draw.rectangle((0, top, width, bottom), fill="#111113")
    face_size = default_font
    if style and style.size:
        face_size = max(4, min(round(height * .28), round(style.size * min(size) / 72)))
    face = font(face_size, style)
    color = style.color if style and style.color else "white"
    outline = 0
    if style and style.outline:
        outline = max(1, min(face_size // 3, round(style.outline * min(size) / 72)))
    text = fit(draw, text, max(1, width - 7 - 2 * outline), face)
    anchor = (width / 2, y)
    draw.text(anchor, text, fill=color, font=face, anchor="mm", stroke_width=outline, stroke_fill="black")
    if style and style.underline and text.strip():
        left, _, right, text_bottom = draw.textbbox(anchor, text, font=face, anchor="mm")
        line_y = min(height - 1, max(round(y + face_size * .25), text_bottom + outline + 1))
        thickness = max(1, face_size // 12)
        if outline:
            draw.line((left - outline, line_y, right + outline, line_y), fill="black", width=thickness + 2 * outline)
        draw.line((left, line_y, right, line_y), fill=color, width=thickness)


def paint_clock(size, binding, reading):
    width, height = size
    background, foreground = COLORS["mint"]
    image = Image.new("RGB", size, background)
    draw = ImageDraw.Draw(image)
    caption_box = key_caption_box(height, binding)
    body_top, body_height = key_body(height, caption_box)
    face_height = height * .74 if binding.show_title and caption_box is None else body_height
    center = width / 2, body_top + face_height / 2
    if reading.mode == "analog" and reading.instant is not None:
        radius = min(width, face_height) * .42
        x, y = center
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), outline="#6b9885", width=1)
        for quarter in range(4):
            angle = quarter / 4 * tau
            px, py = x + sin(angle) * radius * .83, y - cos(angle) * radius * .83
            draw.ellipse((px - 1, py - 1, px + 1, py + 1), fill=foreground)
        hour = reading.instant.hour % 12 + reading.instant.minute / 60
        for fraction, length, weight in ((hour / 12, .55, 3), (reading.instant.minute / 60, .76, 2)):
            angle = fraction * tau
            end = x + sin(angle) * radius * length, y - cos(angle) * radius * length
            draw.line((center, end), fill=foreground, width=weight)
    else:
        maximum = face_height if caption_box else height
        face = font(max(9, int(min(maximum, (width - 7) / max(3, len(reading.text) * .57)))))
        draw.text(center, fit(draw, reading.text, width - 6, face), font=face, fill=foreground, anchor="mm")
    if binding.show_title:
        paint_caption(draw, size, binding, reading.caption, height * .87, max(9, width // 8),
                      caption_box=caption_box)
    return image


def paint_countdown(size, binding, reading):
    width, height = size
    color = "mint" if reading.status == "finished" else "amber"
    background, foreground = COLORS[color]
    image = Image.new("RGB", size, background)
    draw = ImageDraw.Draw(image)
    caption = reading.caption(binding) if binding.show_title or reading.status in {"paused", "finished"} else ""
    caption_box = key_caption_box(height, binding)
    body_top, body_height = key_body(height, caption_box)
    face = font(max(9, int(min(body_height, (width - 7) / max(3, len(reading.text) * .57)))))
    center = body_top + body_height / 2 if caption_box else height * (.38 if caption else .5)
    draw.text((width / 2, center), fit(draw, reading.text, width - 6, face), font=face,
              fill=foreground, anchor="mm")
    if caption:
        paint_caption(draw, size, binding, caption, height * .77, max(9, width // 8), caption_box=caption_box)
    return image


def paint_power_hold(size, binding, hold):
    width, height = size
    face = Image.new("RGB", size, "#191819")
    draw = ImageDraw.Draw(face)
    background = "#463726"
    color = "#82e1be" if hold.armed else "#ffc465"
    for text, y, font_size, ink in (
        (ACTIONS[binding.kind][0], .25, max(9, width // 7), "#f4f4f5"),
        ("Release" if hold.armed else "Hold", .54, max(12, width // 4), color),
    ):
        font_face = font(font_size)
        draw.text((width / 2, height * y), fit(draw, text, width - 8, font_face),
                  font=font_face, fill=ink, anchor="mm")
    inset = max(2, round(width * .1))
    available = max(1, width - 2 * inset)
    top = round(height * .77)
    bottom = min(height - 1, top + max(2, height // 12))
    draw.rounded_rectangle((inset, top, inset + available, bottom), radius=2, fill=background)
    if filled := round(available * hold.percent / 100):
        draw.rounded_rectangle((inset, top, inset + filled, bottom), radius=2, fill=color)
    return face


def paint_key(size, binding, image_dir, now=None, *, timer=None, audio=None, viewers=None,
              telemetry=None, animation=None, live_artwork=None, power_hold=None):
    if not binding:
        return Image.new("RGB", size, "#0d0d0f")
    if power_hold is not None:
        return paint_power_hold(size, binding, power_hold)
    if live_artwork is not None:
        return ImageOps.fit(live_artwork, size, Image.Resampling.LANCZOS)
    if binding.kind == "clock":
        return paint_clock(size, binding, clocks.clock_reading(binding, now))
    if binding.kind == "countdown":
        return paint_countdown(size, binding, timer or countdowns.idle_reading(binding))
    width, height = size
    label, _, color, _ = ACTIONS[binding.kind]
    step = mixer_step_key(binding)
    if step:
        audio = None
    elif binding.kind == "empty" and binding.settings.get("mixer_message") is True:
        audio = AudioReading(binding.title)
    if binding.kind in SWITCH_FACE_KINDS:
        state = switch_next(binding)
        face = binding.steps[state]
        symbol = str(state + 1)
        label = switch_face_title(face)
        binding = face
    elif binding.kind == "scroll":
        symbol = {"up": "↑", "down": "↓", "left": "←", "right": "→"}.get(binding.value, "↕")
    else:
        symbol = step or SYMBOLS[binding.kind]
    reading = telemetry or viewers or audio
    background, foreground = COLORS[reading.color if reading else color]
    image = Image.new("RGB", size, background)
    has_artwork = False
    if binding.image:
        try:
            path = image_dir / binding.image
            frame = animation.frame(path) if animation else None
            if frame is None:
                with Image.open(path) as source:
                    frame = source.convert("RGBA")
            icon = ImageOps.contain(frame, size, Image.Resampling.LANCZOS)
            image.paste(icon, ((width - icon.width) // 2, (height - icon.height) // 2), icon)
            has_artwork = True
        except OSError:
            pass
    draw = ImageDraw.Draw(image)
    caption_box = key_caption_box(height, binding)
    body_top, body_height = key_body(height, caption_box)
    audio_caption = audio_key_title(binding) if audio else ""
    if audio and not binding.title.strip():
        if binding.kind == "volume":
            audio_caption = "Volume −" if binding.value.lstrip().startswith("-") else "Volume +"
        elif binding.kind == "mute":
            audio_caption = "Unmute" if audio.text == "Muted" else "Mute"
    if audio and has_artwork and binding.kind in SYSTEM_VOLUME_ACTIONS | {OUTPUT_CYCLE}:
        face = font(max(8, min(width // 7, height // 7)))
        caption = " ".join(audio.lines.split())
        room = max(1, width - 12)
        if (length := draw.textlength(caption, font=face)) > room:
            face = font(max(7, int(face.size * room / length)))
        caption = fit(draw, caption, room, face)
        position = (width / 2, body_top + 5)
        left, top, right, bottom = draw.textbbox(position, caption, font=face, anchor="mt")
        draw.rounded_rectangle((left - 3, top - 2, right + 3, bottom + 2), radius=3, fill="#111113")
        draw.text(position, caption, font=face, fill=foreground, anchor="mt")
        if binding.show_title:
            paint_caption(draw, size, binding, audio_caption, height * .86, max(9, width // 8),
                          caption_box=caption_box, backdrop=True)
        return image
    if telemetry:
        if not caption_box and binding.show_title:
            body_height *= .73
        if binding.image:
            draw.rectangle((0, body_top, width, body_top + body_height), fill="#111113")
        lines = telemetry.lines
        text_size = max(9, round(min(body_height, width) * (.42 if len(lines) == 1 else .27)))
        face = font(text_size)
        longest = max(draw.textlength(line, font=face) for line in lines)
        if longest > width - 7:
            face = font(max(9, int(text_size * (width - 7) / longest)))
        for index, line in enumerate(lines):
            y = body_top + (index + .5) * body_height / len(lines)
            draw.text((width / 2, y), fit(draw, line, width - 6, face), font=face, fill=foreground, anchor="mm")
        if binding.show_title:
            caption = binding.title or (CLAUDE_USAGE_CAPTION if binding.kind == "claude_usage" else label)
            paint_caption(draw, size, binding, caption, height * .86, max(9, width // 8),
                          caption_box=caption_box, backdrop=binding.image and caption_box is not None)
        return image
    if reading:
        if binding.image:
            backdrop = (0, body_top, width, body_top + body_height) if caption_box else (
                0, height * .2, width, height if binding.show_title else height * .8)
            draw.rectangle(backdrop, fill="#111113")
        percent_size = max(9, round(min(body_height, width) * .29)) if caption_box else max(9, round(width * .29))
        face = font(percent_size)
        length = draw.textlength(reading.text, font=face)
        if length > width - 7:
            face = font(max(9, int(percent_size * (width - 7) / length)))
        center = height * (.38 if reading.detail else .45 if binding.show_title else .5)
        if caption_box:
            center = body_top + body_height * (.34 if reading.detail else .5)
        draw.text((width / 2, center), fit(draw, reading.text, width - 6, face),
                  fill=foreground, font=face, anchor="mm")
        caption_size = max(9, width // 8)
        if reading.detail:
            caption = font(caption_size)
            detail_y = body_top + body_height * .73 if caption_box else height * .64
            draw.text((width / 2, detail_y), fit(draw, reading.detail, width - 6, caption),
                      fill=foreground, font=caption, anchor="mm")
        if binding.show_title:
            caption = (binding.title or label) if viewers else audio_caption
            paint_caption(draw, size, binding, caption, height * .86, caption_size,
                          caption_box=caption_box, backdrop=binding.image and caption_box is not None)
        return image
    if not binding.image:
        center = body_top + body_height / 2 if caption_box else height * .37
        draw.text((width / 2, center), symbol, fill=foreground,
                  font=font(max(12, width // 3)), anchor="mm")
    if binding.show_title:
        paint_caption(draw, size, binding, " ".join((binding.title or label).split()), height * .85,
                      max(9, width // 7), caption_box=caption_box, backdrop=True)
    return image


def generated_key_state(binding, audio, status, viewers=None, telemetry=None, power_hold=None):
    """Snapshot the visible inputs to a text or symbol key."""
    if binding is None:
        return (None, status)
    if binding.image or binding.kind in {"clock", "countdown", "media_cover"} or binding.kind in SWITCH_FACE_KINDS:
        return None
    return (binding.kind, binding.title, binding.value, binding.show_title, binding.title_style,
            mixer_step_key(binding), binding.settings.get("mixer_message") is True,
            audio, audio_key_title(binding) if audio else "", status, viewers,
            (telemetry.lines, telemetry.color) if telemetry else None, power_hold)


def paint_infobar(size, reading):
    image = Image.new("RGB", size, "#0d0d0f")
    if reading is None:
        return image
    width, height = size
    if reading.frame is not None:
        frame = Image.frombytes("RGB", INFOBAR_LAYOUT_SIZE, reading.frame)
        frame.thumbnail(size, Image.Resampling.LANCZOS)
        image.paste(frame, ((width - frame.width) // 2, (height - frame.height) // 2))
        return image
    draw = ImageDraw.Draw(image)
    title_font, caption_font = font(min(23, height // 2)), font(min(13, height // 4))
    position = f"{reading.position}/{reading.count}"
    badge_width = draw.textlength(position, font=caption_font) + 10
    content_width = width - (0 if reading.position_only else badge_width) - 64
    draw.text((30, height * .32), fit(draw, reading.title, content_width, title_font),
              fill="#f4f4f5", font=title_font, anchor="lm")
    draw.text((31, height * .76), fit(draw, reading.caption, content_width, caption_font),
              fill="#a1a1aa", font=caption_font, anchor="lm")
    if not reading.position_only:
        draw.rounded_rectangle((width - 30 - badge_width, height * .29, width - 27, height * .71),
                               radius=6, fill="#23332c")
        draw.text((width - 29 - badge_width / 2, height / 2), position, fill="#8fe0be",
                  font=caption_font, anchor="mm")
    for x, symbol, action in ((13, "↑" if reading.left == "back" else "‹", reading.left),
                               (width - 13, "›", reading.right)):
        draw.text((x, height / 2), symbol, fill="#d5ee85" if action else "#36363b", font=title_font, anchor="mm")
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


def physical_identity(deck, sysfs=USB_SYSFS):
    path = deck.id()
    vendor, product = deck.vendor_id(), deck.product_id()
    serial = ""
    if port := usb_port(path, vendor, product, sysfs):
        try:
            serial = (port / "serial").read_text().strip()
        except (OSError, ValueError):
            pass
    return DeviceIdentity(path, vendor, product, serial)


class Hardware:
    def __init__(self, dispatch, callback, *, identity=physical_identity, clock=monotonic):
        self.dispatch = dispatch
        self.callback = callback
        self.output_ready = None
        self.locked_input = None
        self.input_locked = False
        self.input_epoch = object()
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
        self.open_error = ""
        self.retry_after = 0.0
        self.sleeping = False
        self.held_buttons = set()
        self.last = {}
        self.generated_keys = {}
        self.last_strip = None
        self.last_screen = None
        self.last_touch_colors = {}
        self.last_dial_lights = {}
        self.last_brightness = None
        self.last_idle = None
        self.animated_keys = set()
        self.animated_strip = False
        self.animated_screen = False

    @property
    def animated_artwork(self):
        return bool(self.animated_keys or self.animated_strip or self.animated_screen)

    def scan(self):
        if self.manager is None:
            self.manager = USBDeviceManager()
        self.options = {deck.id(): deck for deck in self.manager.enumerate() if deck.key_count()}
        self.identities = {path: self.identify(deck) for path, deck in self.options.items()}
        self.check_connection()
        return {key: deck.deck_type() for key, deck in self.options.items()}

    def use_inventory(self, scanned):
        self.manager = scanned.manager
        self.identify = scanned.identify
        self.options = scanned.options
        self.identities = scanned.identities
        self.check_connection()

    def check_connection(self):
        if self.deck:
            current = self.identities.get(self.deck.id())
            if not current or not self.preference or not self.preference.matches(current) or not self.deck.is_open():
                self.close()
        if self.open_error and self.reconnect_candidate(now=True) is None:
            self.open_error = ""

    def allow_any_device(self):
        self.preference = None
        self.preferred_name = ""
        self.open_error = ""
        self.retry_after = 0.0

    def reconnect_candidate(self, *, now=False, remembered=None):
        if self.deck or not self.options or (not now and self.clock() < self.retry_after):
            return None
        if self.preference:
            matches = [path for path, identity in self.identities.items() if self.preference.matches(identity)]
            if self.preference.path in matches:
                return self.preference.path
        elif remembered:
            matches = [path for path, identity in self.identities.items() if identity.sdk_id == remembered]
        else:
            return next(iter(self.options))
        return matches[0] if len(matches) == 1 else None

    def open(self, identifier):
        self.close()
        self.open_error = ""
        if identifier == IDLE:
            self.allow_any_device()
            return
        deck = self.options[identifier]
        self.preference = self.identities[identifier]
        self.preferred_name = deck.deck_type()
        infobar = getattr(deck, "TOUCH_KEY_COUNT", 0) == 2 and getattr(deck, "SCREEN_PIXEL_WIDTH", 0) > 0
        model = CLASSIC_USB_MODELS.get(self.preference.product, "") if self.preference.vendor == 0x0FD9 else ""
        self.layout = Layout(self.preferred_name, *deck.key_layout(), deck.dial_count(), infobar, model_name=model)
        key_count = deck.key_count()
        session = object()

        def emit(group, index, mode, value):
            self.dispatch(self.deliver, session, group, index, mode, value, self.input_epoch)

        def key_event(_, index, down):
            if 0 <= index < key_count:
                emit("keys", index, "press", down)
            elif infobar and key_count <= index < key_count + 2:
                emit("touch_point", index - key_count, "press", down)

        try:
            deck.set_key_callback(key_event)
            deck.set_dial_callback(lambda _, i, event, value: emit(
                "dials", i, "press" if event.name == "PUSH" else "turn", value))
            if deck.is_touch():
                deck.set_touchscreen_callback(lambda _, event, value: emit(
                    "touch", event.name, "touch", value))
            if isinstance(deck, Galleon100SD):
                deck.output_ready = lambda: self.dispatch(self.redraw_after_settling, session)
            deck.open()
        except (OSError, TransportError, ValueError) as error:
            if deck.is_open():
                deck.close()
            self.delay_reconnect()
            if (isinstance(error, PermissionError)
                    or usb_device_permissions(identifier, self.preference.vendor, self.preference.product)[0] is False):
                self.open_error = "USB access denied. Reconnect the deck from your desktop session and retry."
            else:
                self.open_error = str(error) or "The USB backend could not open this deck."
            raise
        self.deck = deck
        self.session = session
        self.retry_after = 0.0

    def delay_reconnect(self):
        self.retry_after = self.clock() + 4

    def owns_input(self, session):
        return session is not None and session is self.session and self.deck is not None and self.deck.is_open()

    @property
    def has_display(self):
        return self.deck is not None and self.deck.is_visual()

    @property
    def held_dials(self):
        return {index for group, index in self.held_buttons if group == "dials"}

    def set_input_locked(self, locked):
        if self.input_locked != locked:
            self.input_locked = locked
            self.discard_queued_input()

    def discard_queued_input(self):
        self.input_epoch = object()

    def deliver(self, session, group, index, mode, value, epoch=None):
        if self.owns_input(session):
            if mode == "press":
                address = group, index
                if value:
                    self.held_buttons.add(address)
                else:
                    self.held_buttons.discard(address)
            if self.input_locked or epoch is not None and epoch is not self.input_epoch:
                if self.locked_input is not None:
                    self.locked_input(group, index, mode, value)
            else:
                self.callback(group, index, mode, value)
        return False

    def close(self):
        deck, self.deck = self.deck, None
        self.session = None
        self.sleeping = False
        self.held_buttons.clear()
        self.invalidate_outputs()
        if deck and deck.is_open():
            deck.close()

    def invalidate_outputs(self):
        self.last.clear()
        self.generated_keys.clear()
        self.last_strip = None
        self.last_screen = None
        self.last_touch_colors.clear()
        self.last_dial_lights.clear()
        self.last_brightness = None
        self.last_idle = None
        self.animated_keys.clear()
        self.animated_strip = False
        self.animated_screen = False

    def redraw_after_settling(self, session):
        if self.owns_input(session) and self.output_ready is not None:
            self.output_ready()
        return False

    def prepare_display(self):
        if not self.has_display:
            return False
        if isinstance(self.deck, Galleon100SD):
            reset = self.deck.prepare_display()
            if reset is None:
                return False
            if reset:
                self.invalidate_outputs()
        return True

    def sync(self, page, brightness, image_dir, *, display_dials=None, timer_frames=None, audio_frames=None,
             infobar=None, dial_frames=None, key_statuses=None, dial_statuses=None, animated_only=False,
             viewer_reading=None, system_reading=None, key_artwork=None, power_holds=None):
        if self.sleeping:
            self.sync_idle()
            return
        if not self.prepare_display():
            return
        deck = self.deck
        self.last_idle = None
        animated_only = animated_only and self.last_brightness is not None
        self.sync_brightness(deck, brightness)
        key_size = deck.key_image_format()["size"]
        now = clocks.clock_now()
        timer_frames = timer_frames or {}
        audio_frames = audio_frames or {}
        key_statuses = key_statuses or {}
        power_holds = power_holds or {}
        animation = AnimationSample(usb=True)
        animated_keys = set()
        for index in range(deck.key_count()):
            if animated_only and index not in self.animated_keys:
                continue
            address = self.layout.key_address_at(index)
            binding = page.keys.get(address)
            audio = audio_reading(binding, audio_frames)
            viewers = viewer_reading(binding) if viewer_reading else None
            telemetry = system_reading(binding) if system_reading else None
            status = key_statuses.get(address)
            power_hold = power_holds.get(address)
            generated_state = generated_key_state(binding, audio, status, viewers, telemetry, power_hold)
            if generated_state is not None and self.generated_keys.get(index) == generated_state:
                continue
            self.generated_keys.pop(index, None)
            animation.deadline = None
            image = paint_key(key_size, binding, image_dir, now, timer=timer_frames.get(id(binding)),
                              audio=audio, viewers=viewers, telemetry=telemetry, animation=animation,
                              live_artwork=key_artwork(binding) if key_artwork else None, power_hold=power_hold)
            if animation.deadline is not None:
                animated_keys.add(index)
            paint_status(image, status)
            self.sync_key(deck, index, PILHelper.to_native_key_format(deck, image))
            if generated_state is not None:
                self.generated_keys[index] = generated_state
        self.animated_keys = animated_keys

        if deck.is_touch() and self.layout.dials and (not animated_only or self.animated_strip):
            width, height = deck.touchscreen_image_format()["size"]
            animation.deadline = None
            strip = paint_strip(width, height, self.layout.dials, page, display_dials, image_dir, now,
                                timer_frames=timer_frames, audio_frames=audio_frames, dial_frames=dial_frames,
                                dial_statuses=dial_statuses, animation=animation)
            self.animated_strip = animation.deadline is not None
            self.sync_strip(deck, strip)
        if isinstance(deck, (StreamDeckStudio, Galleon100SD)):
            dials = page.visible_dials() if display_dials is None else display_dials
            if isinstance(deck, Galleon100SD) and (not animated_only or self.animated_screen):
                animation.deadline = None
                screen = paint_galleon_display(deck.screen_image_format()["size"], page, dials, image_dir, now,
                                               timer_frames=timer_frames, audio_frames=audio_frames,
                                               dial_frames=dial_frames or {}, dial_statuses=dial_statuses or {},
                                               animation=animation)
                self.animated_screen = animation.deadline is not None
                self.sync_screen(deck, screen)
            if not animated_only:
                self.sync_dial_lights(deck, brightness, dials, audio_frames)
        if self.layout.infobar and not animated_only:
            self.sync_infobar(deck, brightness, infobar)

    def sync_brightness(self, deck, brightness):
        if brightness != self.last_brightness:
            deck.set_brightness(brightness)
            self.last_brightness = brightness

    def sync_key(self, deck, index, payload):
        if self.last.get(index) != payload:
            deck.set_key_image(index, payload)
            self.last[index] = payload

    def sync_strip(self, deck, strip):
        payload = PILHelper.to_native_touchscreen_format(deck, strip)
        if self.last_strip != payload:
            deck.set_touchscreen_image(payload, width=strip.width, height=strip.height)
            self.last_strip = payload

    def sync_screen(self, deck, image):
        payload = PILHelper.to_native_screen_format(deck, image)
        if self.last_screen != payload:
            deck.set_screen_image(payload)
            self.last_screen = payload

    def sync_idle(self, frame=None, brightness=0, fit="fill"):
        if not self.prepare_display():
            return
        deck = self.deck
        brightness = brightness if frame is not None else 0
        self.sync_brightness(deck, brightness)
        if isinstance(deck, (StreamDeckStudio, Galleon100SD)):
            self.sync_dial_lights(deck, 0, {}, {})
        frame = frame if brightness else None
        if self.last_idle is not None and self.last_idle[0] is frame and self.last_idle[1] == fit:
            return
        self.generated_keys.clear()
        key_size = deck.key_image_format()["size"]
        key_width, key_height = key_size
        strip = deck.is_touch() and self.layout.dials
        screen_above = isinstance(deck, Galleon100SD)
        accessory = (deck.touchscreen_image_format()["size"] if strip
                     else deck.screen_image_format()["size"] if self.layout.infobar or screen_above else None)
        canvas, keys_height = compose_artwork(frame, self.layout, key_size, fit, accessory)
        key_top = canvas.height - keys_height if screen_above else 0
        black_key = PILHelper.to_native_key_format(deck, Image.new("RGB", key_size)) if frame is None else None
        for index in range(deck.key_count()):
            row, column = divmod(index, self.layout.columns)
            payload = black_key
            if payload is None:
                left, top = column * key_width, key_top + row * key_height
                key = canvas.crop((left, top, left + key_width, top + key_height))
                payload = PILHelper.to_native_key_format(deck, key)
            self.sync_key(deck, index, payload)
        if accessory:
            top, bottom = (0, key_top) if screen_above else (keys_height, canvas.height)
            image = canvas.crop((0, top, canvas.width, bottom)).resize(accessory, Image.Resampling.LANCZOS)
            if strip:
                self.sync_strip(deck, image)
            else:
                self.sync_screen(deck, image)
                if self.layout.infobar:
                    self.sync_touch_colors(deck, 0, None)
        self.last_idle = frame, fit

    def sync_dial_lights(self, deck, brightness, dials, readings):
        for index in range(self.layout.dials):
            targets = {target for mode in ("cw", "ccw")
                       if (target := audio_target(dials.get(f"{index}:{mode}")))}
            if not targets and (target := audio_target(dials.get(f"{index}:press"))):
                targets.add(target)
            reading = readings.get(next(iter(targets))) if len(targets) == 1 else None
            rgb, level = (0, 0, 0), 0
            if brightness and reading and (reading.level is not None or reading.color == "amber"):
                rgb = tuple(round(component * brightness / 100) for component in DIAL_AUDIO_COLORS[reading.color])
                level = max(0, min(100, reading.level or 0))
            if isinstance(deck, Galleon100SD):
                segments = len(deck.RING_LEDS[index])
                lit = (level * segments + 99) // 100
                if brightness and reading and reading.color == "amber":
                    lit = max(1, lit)
                colors = (rgb,) * lit + ((0, 0, 0),) * (segments - lit)
                if self.last_dial_lights.get(index) != colors:
                    deck.set_encoder_ring_colors(index, colors)
                    self.last_dial_lights[index] = colors
            elif self.last_dial_lights.get(index) != (rgb, level):
                deck.set_encoder_ring_percentage(index, rgb, level)
                deck.set_encoder_knob_color(index, rgb)
                self.last_dial_lights[index] = rgb, level

    def sync_infobar(self, deck, brightness, reading):
        size = deck.screen_image_format()["size"]
        image = (paint_infobar(size, reading) if brightness else Image.new("RGB", size))
        self.sync_screen(deck, image)
        self.sync_touch_colors(deck, brightness, reading)

    def sync_touch_colors(self, deck, brightness, reading):
        actions = (reading.left, reading.right) if reading else ("", "")
        for index, action in enumerate(actions, deck.key_count()):
            base = (160, 96, 46) if action == "back" else (83, 164, 135) if action else (0, 0, 0)
            color = tuple(round(component * brightness / 100) for component in base)
            if self.last_touch_colors.get(index) != color:
                deck.set_key_color(index, *color)
                self.last_touch_colors[index] = color


def paint_galleon_display(size, page, display_dials, image_dir, now, *, timer_frames, audio_frames,
                          dial_frames, dial_statuses, animation=None):
    screen = Image.new("RGB", size, "#111113")
    draw = ImageDraw.Draw(screen)
    width, height = (dimension // 2 for dimension in size)
    margin = 8
    card_size = width - 2 * margin, height - 2 * margin
    for dial in range(2):
        stack = page.dial_stacks.get(str(dial))
        dial_set = stack if stack and stack.routed else None
        active_layer = dial_set.selected if dial_set else 0
        for layer in range(2):
            active = layer == active_layer
            if active:
                bindings = [display_dials.get(f"{dial}:{mode}") for mode in DIAL_MODES]
            elif dial_set and layer < len(dial_set.layers):
                bindings = [dial_set.layers[layer].get(mode) for mode in DIAL_MODES]
            else:
                continue
            binding = next((item for item in bindings if item and item.kind != "empty"), None)
            if active and (frame := dial_frames.get(dial)):
                tile = Image.frombytes("RGB", DIAL_LAYOUT_SIZE, frame).resize(card_size, Image.Resampling.LANCZOS)
            else:
                audio = audio_reading(dial_audio_binding(bindings), audio_frames) if active else None
                tile = paint_key(card_size, binding, image_dir, now, timer=timer_frames.get(id(binding)),
                                 audio=audio, animation=animation)
            if active:
                paint_status(tile, dial_statuses.get(dial))
            left, top = dial * width + margin, layer * height + margin
            screen.paste(tile, (left, top))
            if active:
                draw.rectangle((left - 2, top - 2, left + tile.width + 1, top + tile.height + 1),
                               outline="#d2f65a", width=2)
    return screen


def paint_strip(width, height, dials, page, display_dials=None, image_dir=None, now=None, *, timer_frames=None,
                audio_frames=None, dial_frames=None, dial_statuses=None, animation=None):
    strip = Image.new("RGB", (width, height), "#111113")
    draw = ImageDraw.Draw(strip)
    section = width / dials
    title_font = font(min(24, height // 4))
    name_font = font(min(16, height // 5))
    display_dials = page.visible_dials() if display_dials is None else display_dials
    timer_frames = timer_frames or {}
    audio_frames = audio_frames or {}
    dial_frames = dial_frames or {}
    for i in range(dials):
        if frame := dial_frames.get(i):
            tile = Image.frombytes("RGB", DIAL_LAYOUT_SIZE, frame)
            left, right = round(i * section), round((i + 1) * section)
            if tile.size != (right - left, height):
                tile = tile.resize((right - left, height), Image.Resampling.LANCZOS)
            strip.paste(tile, (left, 0))
            continue
        bindings = {mode: display_dials.get(f"{i}:{mode}") for mode in DIAL_MODES}
        binding = next((b for b in bindings.values() if b and b.kind != "empty"), None)
        label = (binding.title or ACTIONS[binding.kind][0]) if binding else "Unassigned"
        stack = page.dial_stacks.get(str(i))
        subtitle = "" if stack and stack.layer_position else f"Dial {i + 1}"
        if i:
            draw.line((i * section, 16, i * section, height - 16), fill="#323238", width=2)
        if slots := independent_dial_actions(bindings, stack):
            audio = audio_reading(dial_audio_binding(bindings.values()), audio_frames)
            paint_trigger_slots(strip, draw, i * section, section, slots, stack, image_dir, now,
                                timer_frames, audio, audio_frames, animation)
            continue
        if any(action and action.dial_keypad for action in bindings.values()) and not (stack and stack.wheel):
            turns = []
            for mode, arrow in (("ccw", "‹"), ("cw", "›")):
                action = display_dials.get(f"{i}:{mode}")
                if action and action.kind != "empty":
                    turns.append(f"{arrow} {action.title or ACTIONS[action.kind][0]}")
            subtitle = "  ".join(turns) or subtitle
            if binding.dial_keypad and not binding.show_title:
                label = ""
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
        if audio := audio_reading(dial_audio_binding(bindings.values()), audio_frames):
            caption = audio_title(binding)
            words = (audio.text, *(value for value in (audio.detail, caption if binding.show_title else "") if value))
            first = (height - (len(words) - 1) * height * .25) / 2
            for line, word in enumerate(words):
                face = name_font if line else title_font
                color = "#d4d4d8" if line else COLORS[audio.color][1]
                draw.text((center, first + line * height * .25), fit(draw, word, max(title_width, 1), face),
                          fill=color, font=face, anchor="mm")
            continue
        reading = clocks.clock_reading(binding, now) if binding and binding.kind == "clock" else None
        foreground = "#d2f65a"
        if reading:
            label = reading.text
            subtitle = f"{reading.caption} · {subtitle}" if stack and stack.wheel else reading.caption
        if binding and binding.kind == "countdown":
            timer = timer_frames.get(id(binding)) or countdowns.idle_reading(binding)
            label, subtitle = timer.text, timer.caption(binding)
            foreground = COLORS["mint" if timer.status == "finished" else "amber"][1]
        face = dial_artwork_face(binding, wheel=bool(stack and stack.wheel))
        switch = binding and binding.kind in SWITCH_FACE_KINDS
        if switch:
            state = switch_next(binding)
            action = "Sequence" if binding.kind == "sequence_switch" else "Shortcut"
            status = f"{action} {state + 1}/2"
            subtitle = f"{status} · {subtitle}" if stack and stack.wheel else status
            label = switch_face_title(face) if face.show_title else ""
            binding = face
        show_image = bool(face and face.kind != "countdown" and face.image and image_dir is not None)
        if show_image and not reading and not face.show_title:
            label = ""
        if (reading and reading.mode == "analog") or show_image:
            size = max(1, int(min(title_width, height * .38)))
            icon_binding = replace(binding, show_title=False)
            image = (paint_clock((size, size), icon_binding, reading) if reading
                     else paint_key((size, size), icon_binding, image_dir, now, animation=animation))
            strip.paste(image, (int(center - size / 2), int(height * .07)))
            title_y, subtitle_y = height * .57, height * .82
        draw.text((center, title_y), fit(draw, label, max(title_width, 1), title_font),
                  fill=foreground, font=title_font, anchor="mm")
        draw.text((center, subtitle_y), fit(draw, subtitle, max(title_width, 1), name_font), fill="#a1a1aa",
                  font=name_font, anchor="mm")
    for index, status in (dial_statuses or {}).items():
        paint_status(strip, status, left=round(index * section), right=round((index + 1) * section))
    for index in range(dials):
        stack = page.dial_stacks.get(str(index))
        if stack and (position := stack.layer_position):
            position_font = font(min(14, max(1, height // 8)))
            anchor = round((index + 1) * section) - 8, height - 6
            left, top, right, bottom = draw.textbbox(anchor, position, font=position_font, anchor="rd")
            draw.rounded_rectangle((left - 4, top - 2, right + 4, bottom + 2), radius=3, fill="#242429")
            draw.text(anchor, position, font=position_font, fill="#d4d4d8", anchor="rd")
    return strip


def paint_trigger_slots(strip, draw, left, width, slots, stack, image_dir, now, timers, audio, audio_frames, animation):
    footer = audio is not None or bool(stack and stack.layer_position)
    row_height = strip.height / (len(slots) + (1 if footer else .25))
    name_font = font(min(16, max(1, int(row_height * .64))))
    reading_font = font(min(13, name_font.size))
    for row, (mode, binding) in enumerate(slots.items()):
        center = (row + .6) * row_height
        mark = DIAL_TRIGGER_MARKS[mode]
        if mode == "press" and stack and not stack.routed:
            mark = "Tap"
        draw.text((left + 9, center), mark, font=name_font, fill="#d2f65a", anchor="lm")
        x = left + 37
        face = dial_artwork_face(binding) or binding
        if face.image and image_dir is not None:
            pixels = max(1, min(22, round(row_height - 4)))
            icon = paint_key((pixels, pixels), replace(face, show_title=False), image_dir, now,
                             animation=animation)
            strip.paste(icon, (round(x), round(center - pixels / 2)))
            x += pixels + 5
        if binding.kind == "countdown":
            caption = (timers.get(id(binding)) or countdowns.idle_reading(binding)).text
        elif binding.kind == "clock":
            caption = clocks.clock_reading(binding, now).text
        elif face.show_title:
            caption = dial_trigger_label(binding, mode)
        else:
            caption = "" if face.image else SYMBOLS.get(face.kind, "●")
        right = left + width - 9
        if audio is None and (reading := audio_reading(binding, audio_frames)):
            room = width * .32
            draw.text((right, center), fit(draw, reading.text, max(1, room), reading_font),
                      font=reading_font, fill=COLORS[reading.color][1], anchor="rm")
            right -= room + 5
        draw.text((x, center), fit(draw, caption, max(1, right - x), name_font),
                  font=name_font, fill="#e4e4e7", anchor="lm")
    if audio:
        room = width - (58 if stack and stack.layer_position else 18)
        draw.text((left + 9, strip.height - 8), fit(draw, audio.summary, max(1, room), reading_font),
                  font=reading_font, fill=COLORS[audio.color][1], anchor="ld")
