"""Store bounded artwork and compose it for the deck's idle display."""

import hashlib
import io
import re
import warnings
from bisect import bisect_right
from dataclasses import dataclass

from PIL import Image, ImageOps, ImageSequence

from .resource_assets import read_resource
from .storage import atomic_file

SCREENSAVER_DIRECTORY = "screensavers"
SCREENSAVER_ID = re.compile(r"[0-9a-f]{64}\.saver\Z")
SCREENSAVER_LIMIT = 16 * 1024 * 1024
SCREENSAVER_FITS = ("fill", "fit")
IMAGE_PATTERNS = tuple(pattern for suffix in ("png", "jpg", "jpeg", "webp", "gif")
                       for pattern in (f"*.{suffix}", f"*.{suffix.upper()}"))
MAX_FRAMES = 240
MAX_DECODE_PIXELS = 96_000_000
MAX_CACHED_PIXELS = 16_000_000
MIN_FRAME_MS = 125


@dataclass(frozen=True)
class Screensaver:
    asset: str = ""
    fit: str = "fill"
    brightness: int = 30
    on_lock: bool = False

    @classmethod
    def from_data(cls, data):
        if not isinstance(data, dict):
            raise TypeError("Invalid deck screensaver settings")
        asset, fit, brightness = data.get("asset", ""), data.get("fit", "fill"), data.get("brightness", 30)
        on_lock = data.get("on_lock", False)
        if (not isinstance(asset, str) or asset and not SCREENSAVER_ID.fullmatch(asset)
                or fit not in SCREENSAVER_FITS or type(brightness) is not int or not 0 <= brightness <= 100
                or not isinstance(on_lock, bool)):
            raise ValueError("Invalid deck screensaver settings")
        return cls(asset, fit, brightness, on_lock)


@dataclass(frozen=True)
class Artwork:
    frames: tuple
    ends: tuple

    def sample(self, elapsed_ms):
        if len(self.frames) == 1:
            return self.frames[0], None
        offset = elapsed_ms % self.ends[-1]
        index = bisect_right(self.ends, offset)
        return self.frames[index], self.ends[index] - offset


def decode_artwork(data):
    if len(data) > SCREENSAVER_LIMIT:
        raise ValueError("Screensaver images must be at most 16 MB")
    frames, ends = [], []
    decoded = cached = elapsed = 0
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP", "GIF"]) as image:
                # The GIF iterator composes a complete frame before converting its palette.
                sequence = ImageSequence.Iterator(image) if image.format == "GIF" else (image,)
                for source in sequence:
                    width, height = source.size
                    pixels = width * height
                    decoded += pixels
                    if (len(frames) >= MAX_FRAMES or max(width, height) > 4096
                            or pixels > 8_000_000 or decoded > MAX_DECODE_PIXELS):
                        raise ValueError("Screensaver image or animation is too large")
                    frame = ImageOps.exif_transpose(source).convert("RGBA")
                    limit = (512, 512) if image.format == "GIF" else (1600, 1000)
                    frame.thumbnail(limit, Image.Resampling.LANCZOS)
                    cached += frame.width * frame.height
                    if cached > MAX_CACHED_PIXELS:
                        raise ValueError("Screensaver animation contains too many large frames")
                    rgb = Image.new("RGB", frame.size)
                    rgb.paste(frame, mask=frame.getchannel("A"))
                    frames.append(rgb)
                    duration = source.info.get("duration") or MIN_FRAME_MS
                    elapsed += min(60_000, max(MIN_FRAME_MS, duration))
                    ends.append(elapsed)
    except (OSError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise ValueError("Choose a valid PNG, JPEG, WebP or GIF screensaver") from error
    return Artwork(tuple(frames), tuple(ends))


def artwork_name(data):
    return hashlib.sha256(data).hexdigest() + ".saver"


def verify_artwork(name, data):
    if not SCREENSAVER_ID.fullmatch(name) or artwork_name(data) != name:
        raise ValueError("Screensaver image is invalid or damaged")
    return decode_artwork(data)


def read_artwork(path):
    try:
        return read_resource(path, SCREENSAVER_LIMIT)
    except ValueError as error:
        raise ValueError("Choose a regular image file no larger than 16 MB") from error


def store_artwork(directory, data):
    artwork = decode_artwork(data)
    name = artwork_name(data)
    with atomic_file(directory / name, "wb") as handle:
        handle.write(data)
    return name, artwork


def compose_artwork(frame, layout, key_size, fit, accessory=None):
    """Build one image across the key grid and the optional display beneath it."""
    key_width, key_height = key_size
    width, keys_height = layout.columns * key_width, layout.rows * key_height
    extra_height = max(1, round(accessory[1] * width / accessory[0])) if accessory else 0
    size = (width, keys_height + extra_height)
    if frame is None:
        canvas = Image.new("RGB", size)
    elif fit == "fit":
        canvas = ImageOps.pad(frame, size, method=Image.Resampling.LANCZOS, color="black")
    else:
        canvas = ImageOps.fit(frame, size, method=Image.Resampling.LANCZOS)
    return canvas, keys_height
