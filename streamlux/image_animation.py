"""Bounded animated artwork for key and dial images."""

import io
import warnings
from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass
from math import isqrt
from time import monotonic_ns

from PIL import Image, ImageSequence

MAX_IMAGE = 8 * 1024 * 1024
MAX_ANIMATION_FRAMES = 240
MAX_DECODE_PIXELS = 96_000_000
MAX_ANIMATION_PIXELS = 1_048_576
MAX_CACHE_PIXELS = 32 * MAX_ANIMATION_PIXELS
MAX_CACHE_ENTRIES = 1024
MIN_FRAME_MS = 20
ARTWORK_TICK_MS = 100
ORIGIN = monotonic_ns()


@dataclass(frozen=True)
class Animation:
    frames: tuple
    ends: tuple

    def sample(self, elapsed_ms):
        offset = elapsed_ms % self.ends[-1]
        index = bisect_right(self.ends, offset)
        return index, self.frames[index], self.ends[index] - offset

    @property
    def pixels(self):
        return sum(frame.width * frame.height for frame in self.frames)


def decode_animation(image):
    """Read composited frames at a size bounded by the animation's length."""
    first = int(bool(image.info.get("default_image"))) if image.format == "PNG" else 0
    count = image.n_frames - first
    if count <= 1:
        return None
    width, height = image.size
    if count > MAX_ANIMATION_FRAMES or max(width, height) > 4096 or width * height * count > MAX_DECODE_PIXELS:
        raise ValueError("The animation exceeds the image or frame limit")
    edge = min(256, isqrt(MAX_ANIMATION_PIXELS // count))
    frames, ends = [], []
    elapsed = 0
    try:
        for index, source in enumerate(ImageSequence.Iterator(image)):
            if index < first:
                continue
            frame = source.convert("RGBA")
            frame.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            frames.append(frame)
            duration = source.info.get("duration") or 100
            elapsed += round(min(60_000, max(MIN_FRAME_MS, duration)))
            ends.append(elapsed)
    except (EOFError, SyntaxError) as error:
        raise ValueError("The animation contains an unreadable frame") from error
    if len(frames) != count:
        raise ValueError("The animation frame count differs from its metadata")
    return Animation(tuple(frames), tuple(ends))


def encode_animation(animation, image_format="PNG"):
    durations = [end - start for start, end in zip((0, *animation.ends[:-1]), animation.ends, strict=True)]
    with io.BytesIO() as output:
        # Full WebP keyframes keep alpha even when a transparent border never changes.
        options = ({"lossless": True, "method": 0, "kmin": 1, "kmax": 1}
                   if image_format == "WEBP" else {"blend": 0, "disposal": 0})
        animation.frames[0].save(output, format=image_format, save_all=True, append_images=animation.frames[1:],
                                 duration=durations, loop=0, **options)
        data = output.getvalue()
    if len(data) > MAX_IMAGE:
        raise ValueError("The encoded animation exceeds 8 MB")
    return data


def elapsed_ms():
    return (monotonic_ns() - ORIGIN) // 1_000_000


_cache = OrderedDict()
_cache_pixels = 0


def stored_animation(path):
    """Cache decoded frames for content-addressed PNGs and remember static files."""
    global _cache_pixels
    # Feedback images own their temporary files through a string subclass.
    # Keeping a Path built from one can prevent the plugin host from releasing it.
    path = str(path)
    if path in _cache:
        _cache.move_to_end(path)
        return _cache[path][0]
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path, formats=["PNG"]) as image:
                animation = decode_animation(image) if getattr(image, "is_animated", False) else None
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError,
            Image.DecompressionBombWarning):
        return None
    pixels = animation.pixels if animation else 0
    _cache[path] = animation, pixels
    _cache_pixels += pixels
    while len(_cache) > MAX_CACHE_ENTRIES or _cache_pixels > MAX_CACHE_PIXELS:
        _, (_, evicted) = _cache.popitem(last=False)
        _cache_pixels -= evicted
    return animation


class AnimationSample:
    """Use one frame time across a display update and track rendered animations."""

    def __init__(self):
        self.elapsed = elapsed_ms()
        self.count = 0

    def frame(self, path):
        if animation := stored_animation(path):
            self.count += 1
            return animation.sample(self.elapsed)[1]
        return None
