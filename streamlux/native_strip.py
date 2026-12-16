"""Draw native live feedback using the Streamlux dial canvas."""

from collections import OrderedDict
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from threading import Thread
from time import monotonic
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from gi.repository import GLib
from PIL import Image, ImageDraw, ImageOps

from .action_status import ClaudeStatus
from .actions import COLORS
from .hardware import DIAL_LAYOUT_SIZE, fit, font
from .media_players import MEDIA_LEGEND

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
                scrolling=True, identity=None, labels=MEDIA_LEGEND, now=None):
        now = monotonic() if now is None else now
        track = identity, title, artist
        if self.track != track:
            self.track, self.started = track, now
            self.signature = None
        tick = int((now - self.started) * 1000 / MARQUEE_INTERVAL_MS) if scrolling else None
        elapsed = tick * MARQUEE_INTERVAL_MS / 1000 if tick is not None else None
        width, _ = DIAL_LAYOUT_SIZE
        position = None if progress is None else round((width * count - 24) * progress)
        inputs = (count, track, artwork, position, scrubbing, scrolling, labels)
        signature = (*inputs, tick) if self.scrolling else inputs
        if signature != self.signature:
            self.frames, self.scrolling = strip_frames(count, title, artist, artwork, position, scrubbing, elapsed, labels)
            self.signature = (*inputs, tick) if self.scrolling else inputs
        return self.frames[index]


class ClaudeStrip:
    def __init__(self):
        self.started = OrderedDict()

    def segment(self, session, *, now=None, pager=()):
        status = session.status
        tick = None
        if status is ClaudeStatus.WAITING:
            now = monotonic() if now is None else now
            question, start = self.started.pop(session.identity, ("", now))
            if question != session.question:
                start = now
            self.started[session.identity] = session.question, start
            while len(self.started) > 64:
                self.started.popitem(last=False)
            tick = int(max(0, now - start) * 1000 / MARQUEE_INTERVAL_MS)
        else:
            self.started.pop(session.identity, None)
        return claude_segment(session.title, session.question, status, tick, pager)

    def retain_waiting(self, sessions):
        waiting = {session.identity for session in sessions if session.status is ClaudeStatus.WAITING}
        for identity in tuple(self.started):
            if identity not in waiting:
                del self.started[identity]


@lru_cache(maxsize=128)
def claude_segment(title, question, status, tick, pager=()):
    width, height = DIAL_LAYOUT_SIZE
    frame = Image.new("RGB", (width, height), STRIP_COLOR)
    draw = ImageDraw.Draw(frame)
    if status is not None:
        color = status.color
        radius = 4 if tick is None else 3 + min(tick % 16, 16 - tick % 16) // 3
        draw.ellipse((17 - radius, 17 - radius, 17 + radius, 17 + radius), fill=color)
        draw.text((30, 17), status.name.title(), font=font(12), anchor="lm", fill=color)
    title_face = font(17)
    draw.text((12, 42), fit(draw, title, width - 24, title_face), font=title_face, anchor="lm", fill="#f4f4f5")
    elapsed = tick * MARQUEE_INTERVAL_MS / 1000 if tick is not None else None
    detail, _ = track_row(question, width - 24, 14, "#d4d4d8", elapsed)
    frame.paste(detail, (12, 58))
    if pager:
        draw_strip_pager(draw, width, *pager)
    return frame.tobytes()


def strip_frames(count, title, artist, artwork, position, scrubbing, elapsed, labels):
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
    face = font(12)
    for offset, role in enumerate(labels[:count]):
        draw.text((width * offset + width / 2, 90), fit(draw, role, width - 12, face),
                  font=face, anchor="mm", fill="#a1a1aa")
    return tuple(canvas.crop((index * width, 0, (index + 1) * width, height)).tobytes()
                 for index in range(count)), scrolling


def status_segment(title, detail):
    width, height = DIAL_LAYOUT_SIZE
    frame = Image.new("RGB", (width, height), "#18191d")
    draw = ImageDraw.Draw(frame)
    rows = ((title, 31, 16, "#f4f4f5"), (detail, 66, 14, "#a1a1aa"))
    for text, y, size, color in rows:
        face = font(size)
        draw.text((width / 2, y), fit(draw, text, width - 18, face), font=face, anchor="mm", fill=color)
    return frame.tobytes()


@lru_cache(maxsize=128)
def mixer_segment(index, count, position, pages, title, reading):
    width, height = DIAL_LAYOUT_SIZE
    frame = Image.new("RGB", (width, height), STRIP_COLOR)
    draw = ImageDraw.Draw(frame)
    if reading is not None:
        face = font(15)
        draw.text((width / 2, 22), fit(draw, title, width - 24, face), font=face,
                  anchor="mm", fill="#e4e4e7")
        face = font(20)
        color = COLORS[reading.color][1]
        draw.text((width / 2, 51), fit(draw, reading.summary, width - 24, face), font=face,
                  anchor="mm", fill=color)
        if reading.level is not None:
            draw.rounded_rectangle((14, 72, width - 15, 77), radius=2, fill="#393c44")
            level = round((width - 28) * max(0, min(100, reading.level)) / 100)
            if level:
                draw.rounded_rectangle((14, 72, 13 + level, 77), radius=2, fill=color)
    draw_strip_pager(draw, width, index, count, position, pages)
    return frame.tobytes()


@lru_cache(maxsize=128)
def room_segment(index, count, position, pages, room, title, detail):
    width, height = DIAL_LAYOUT_SIZE
    frame = Image.new("RGB", (width, height), STRIP_COLOR)
    draw = ImageDraw.Draw(frame)
    active = detail == "on" or detail.startswith("on ·")
    for text, y, size, color in ((room, 17, 12, "#a1a1aa"), (title, 43, 16, "#f4f4f5"),
                                 (detail, 67, 14, "#d2f65a" if active else "#a1a1aa")):
        face = font(size)
        draw.text((width / 2, y), fit(draw, text, width - 18, face), font=face, anchor="mm", fill=color)
    draw_strip_pager(draw, width, index, count, position, pages)
    return frame.tobytes()


def draw_strip_pager(draw, width, index, count, position, pages):
    if pages <= 1:
        return
    left, right = 12, width * count - 12
    length = right - left
    offset = index * width
    thumb = min(length, max(10, round(length / pages)))
    start = left + round((length - thumb) * position / (pages - 1))
    draw.rectangle((left - offset, 90, right - 1 - offset, 93), fill="#393c44")
    draw.rectangle((start - offset, 90, start + thumb - 1 - offset, 93), fill="#d2f65a")
