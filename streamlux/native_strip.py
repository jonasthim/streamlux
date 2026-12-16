"""Draw native live feedback using the Streamlux dial canvas."""

from collections import OrderedDict
from io import BytesIO
from pathlib import Path
from threading import Thread
from time import monotonic
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from gi.repository import GLib
from PIL import Image, ImageDraw, ImageOps

from .hardware import DIAL_LAYOUT_SIZE, fit, font

ART_LIMIT = 4 * 1024 * 1024
ART_PIXELS = 4096 * 4096
ART_SIDE = 192
MARQUEE_INTERVAL_MS = 125
STRIP_COLOR = "#18191d"


class DirectArtFetch(HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def load_cover(url):
    parts = urlsplit(url)
    if parts.scheme == "file" and not parts.netloc:
        path = Path(unquote(parts.path))
        if not path.is_absolute() or not path.is_file():
            return None
        with path.open("rb") as file:
            payload = file.read(ART_LIMIT + 1)
    elif parts.scheme == "https" and parts.netloc.casefold() == "i.scdn.co":
        with build_opener(DirectArtFetch()).open(url, timeout=4) as response:
            payload = response.read(ART_LIMIT + 1)
    else:
        return None
    if len(payload) > ART_LIMIT:
        return None
    with Image.open(BytesIO(payload)) as picture:
        if picture.width * picture.height > ART_PIXELS:
            return None
        return ImageOps.fit(picture.convert("RGB"), (ART_SIDE, ART_SIDE), Image.Resampling.LANCZOS)


class MediaArtwork:
    def __init__(self, changed):
        self.changed = changed
        self.cache = OrderedDict()
        self.running = False
        self.closed = False

    def cover(self, source):
        if not source or len(source) > 2048 or self.closed:
            return None
        if source in self.cache:
            self.cache.move_to_end(source)
            return self.cache[source]
        if not self.running:
            self.running = True

            def work():
                try:
                    pixels = load_cover(source)
                except (OSError, ValueError, Image.DecompressionBombError):
                    pixels = None
                GLib.idle_add(self.accept, source, pixels)

            Thread(target=work, daemon=True).start()
        return None

    def accept(self, source, pixels):
        self.running = False
        if not self.closed:
            self.cache[source] = pixels
            while len(self.cache) > 12:
                self.cache.popitem(last=False)
            self.changed()

    def close(self):
        self.closed = True
        self.cache.clear()


def track_row(text, width, size, color, elapsed):
    row = Image.new("RGB", (max(1, width), 28), STRIP_COLOR)
    if not text:
        return row, False
    draw = ImageDraw.Draw(row)
    face = font(size)
    metrics = draw.textlength(text, font=face)
    scroll = elapsed is not None and metrics > width
    if scroll:
        span = int(metrics) + 32
        offset = int(max(0, elapsed - 1.5) * 32) % span
        draw.text((-offset + span, 14), text, font=face, anchor="lm", fill=color)
    else:
        offset = 0
        text = fit(draw, text, width, face)
    draw.text((-offset, 14), text, font=face, anchor="lm", fill=color)
    return row, scroll


class MediaStrip:
    def __init__(self):
        self.track = None
        self.started = 0
        self.signature = None
        self.frames = ()
        self.scrolling = False

    def segment(self, count, index, title, artist, artwork, progress, *, scrubbing=False,
                scrolling=True, identity=None, now=None):
        now = monotonic() if now is None else now
        track = identity, title, artist
        if self.track != track:
            self.track, self.started = track, now
            self.signature = None
        tick = int((now - self.started) * 1000 / MARQUEE_INTERVAL_MS) if scrolling else None
        elapsed = tick * MARQUEE_INTERVAL_MS / 1000 if tick is not None else None
        width, _ = DIAL_LAYOUT_SIZE
        position = None if progress is None else round((width * count - 24) * progress)
        signature = (count, track, artwork, position, scrubbing, scrolling)
        if self.scrolling or not self.frames:
            signature += (tick,)
        if signature != self.signature:
            self.frames, self.scrolling = strip_frames(count, title, artist, artwork, position, scrubbing, elapsed)
            self.signature = signature[:6] + (tick,) if self.scrolling else signature[:6]
        return self.frames[index]


def strip_frames(count, title, artist, artwork, position, scrubbing, elapsed):
    width, height = DIAL_LAYOUT_SIZE
    canvas = Image.new("RGB", (width * count, height), STRIP_COLOR)
    draw = ImageDraw.Draw(canvas)
    x = 14
    if artwork is not None:
        canvas.paste(artwork.resize((58, 58), Image.Resampling.LANCZOS), (12, 9))
        x = 82
    available = canvas.width - x - 12
    scrolling = False
    for text, y, size, color in ((title, 24 if artist else 36, 22, "#f4f4f5"), (artist, 50, 14, "#a1a1aa")):
        if text:
            row, scroll = track_row(text, available, size, color, elapsed)
            canvas.paste(row, (x, y - 14))
            scrolling |= scroll
    if position is not None:
        draw.rounded_rectangle((12, 72, canvas.width - 12, 77), radius=2, fill="#393c44")
        end = 12 + position
        if end > 12:
            draw.rounded_rectangle((12, 72, end, 77), radius=2, fill="#d2f65a")
        if scrubbing:
            draw.ellipse((end - 3, 70, end + 3, 79), fill="#f4f4f5")
    for offset, role in enumerate(("Track", "Seek", "Volume", "Mode")[:count]):
        draw.text((width * offset + width / 2, 90), role, font=font(12), anchor="mm", fill="#a1a1aa")
    return tuple(canvas.crop((index * width, 0, (index + 1) * width, height)).tobytes()
                 for index in range(count)), scrolling


def status_segment(title, detail, *, state=None, accent="#a1a1aa"):
    width, height = DIAL_LAYOUT_SIZE
    frame = Image.new("RGB", (width, height), "#18191d")
    draw = ImageDraw.Draw(frame)
    rows = ((title, 31, 16, "#f4f4f5"), (detail, 66, 14, "#a1a1aa"))
    if state:
        rows = ((state, 17, 12, accent), (title, 42, 16, "#f4f4f5"), (detail, 72, 14, "#d4d4d8"))
    for text, y, size, color in rows:
        face = font(size)
        draw.text((width / 2, y), fit(draw, text, width - 18, face), font=face, anchor="mm", fill=color)
    return frame.tobytes()
