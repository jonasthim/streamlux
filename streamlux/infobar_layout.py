"""Render display-only Stream Deck SDK layouts on the Neo Infobar."""

import math
from copy import copy
from io import BytesIO

from PIL import Image, ImageColor, ImageDraw

from .hardware import fit, font
from .importer import normalize_image
from .infobar import INFOBAR_LAYOUT_SIZE

ITEM_TYPES = {"text", "pixmap", "bar", "gbar"}
ITEM_GEOMETRY = {"rect", "key", "type"}
BACKGROUND = "#0d0d0f"


def number(value, default):
    return value if type(value) in (int, float) and abs(value) <= 1e12 else default


def color(value, default):
    if isinstance(value, str):
        try:
            return ImageColor.getcolor(value, "RGBA")
        except ValueError:
            pass
    return ImageColor.getcolor(default, "RGBA") if default else (0, 0, 0, 0)


def paint_colors(image, value, default):
    if not isinstance(value, str) or ":" not in value:
        image.paste(color(value, default), (0, 0, *image.size))
        return
    stops = []
    for stop in value.split(",")[:16]:
        position, _, name = stop.partition(":")
        try:
            offset = float(position)
        except ValueError:
            continue
        if 0 <= offset <= 1:
            stops.append((offset, color(name, default)))
    if not stops:
        image.paste(color(None, default), (0, 0, *image.size))
        return
    stops.sort()
    left = stops[0]
    draw = ImageDraw.Draw(image)
    remaining = iter(stops)
    right = next(remaining)
    for x in range(image.width):
        position = x / max(1, image.width - 1)
        while right[0] < position:
            next_stop = next(remaining, None)
            if next_stop is None:
                left = right
                break
            left, right = right, next_stop
        fraction = (position - left[0]) / (right[0] - left[0]) if right[0] > left[0] else 0
        shade = tuple(round(a + (b - a) * fraction) for a, b in zip(left[1], right[1]))
        draw.line((x, 0, x, image.height - 1), fill=shade)


def overlaps(first, second):
    x, y, w, h = first
    left, top, width, height = second
    return x < left + width and x + w > left and y < top + height and y + h > top


class InfobarLayout:
    def __init__(self, source):
        if not isinstance(source, dict) or source.get("controller", "Neo") != "Neo":
            raise ValueError("Expected a Neo Infobar layout")
        items = source.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= 64:
            raise ValueError("Infobar layouts require 1 to 64 items")
        self.items = {}
        limit_x, limit_y = INFOBAR_LAYOUT_SIZE
        for item in items:
            if not isinstance(item, dict):
                raise TypeError("Invalid Infobar item")
            key, kind, rect = (item.get(field) for field in ("key", "type", "rect"))
            if (not isinstance(key, str) or not key or key in self.items
                    or not isinstance(kind, str) or kind not in ITEM_TYPES
                    or not isinstance(rect, list) or len(rect) != 4 or any(type(n) is not int for n in rect)):
                raise ValueError("Invalid Infobar item")
            x, y, width, height = rect
            if not (x >= 0 and y >= 0 and width > 0 and height > 0
                    and x + width <= limit_x and y + height <= limit_y):
                raise ValueError("Infobar item is outside the layout")
            order = number(item.get("zOrder"), 0)
            if any(order == number(other.get("zOrder"), 0) and overlaps(rect, other["rect"])
                   for other in self.items.values()):
                raise ValueError("Infobar items on the same layer overlap")
            self.items[key] = dict(item)

    def with_feedback(self, feedback):
        updated = self.items.copy()
        for key, update in feedback.items():
            if key not in self.items:
                continue
            item = self.items[key]
            if isinstance(update, dict):
                changes = {field: value for field, value in update.items() if field not in ITEM_GEOMETRY}
            else:
                changes = {"value": update}
            if any(item.get(field) != value for field, value in changes.items()):
                updated[key] = {**item, **changes}
        if updated == self.items:
            return self
        layout = copy(self)
        layout.items = updated
        return layout

    def render(self, load_pixmap):
        canvas = Image.new("RGBA", INFOBAR_LAYOUT_SIZE, BACKGROUND)
        for item in sorted(self.items.values(), key=lambda item: number(item.get("zOrder"), 0)):
            if item.get("enabled") is False:
                continue
            x, y, width, height = item["rect"]
            tile = Image.new("RGBA", (width, height), color(item.get("background"), None))
            kind = item["type"]
            if kind == "text":
                paint_text(tile, item)
            elif kind == "pixmap":
                if isinstance(item.get("value"), str) and item["value"]:
                    data = load_pixmap(item["value"])
                    with Image.open(BytesIO(normalize_image(data))) as pixels:
                        pixels.thumbnail(tile.size, Image.Resampling.LANCZOS)
                        tile.alpha_composite(pixels, ((width - pixels.width) // 2, (height - pixels.height) // 2))
            else:
                paint_bar(tile, item)
            opacity = min(1, max(0, number(item.get("opacity"), 1)))
            if opacity < 1:
                tile.putalpha(tile.getchannel("A").point(lambda value, opacity=opacity: round(value * opacity)))
            canvas.alpha_composite(tile, (x, y))
        return canvas.convert("RGB").tobytes()


def paint_text(tile, item):
    value = item.get("value")
    if not isinstance(value, str):
        return
    settings = item.get("font")
    settings = settings if isinstance(settings, dict) else {}
    size = int(min(64, max(1, number(settings.get("size"), 13))))
    face = font(size)
    draw = ImageDraw.Draw(tile)
    text = " ".join(value[:256].split())
    if item.get("text-overflow", "ellipsis") == "ellipsis":
        text = fit(draw, text, tile.width, face)
    alignment = item.get("alignment", "center")
    x, anchor = ((0, "lm") if alignment == "left" else (tile.width, "rm") if alignment == "right"
                 else (tile.width / 2, "mm"))
    draw.text((x, tile.height / 2), text, font=face, anchor=anchor, fill=color(item.get("color"), "white"),
              stroke_width=int(number(settings.get("weight"), 400) >= 700 and size >= 14))


def paint_bar(tile, item):
    bounds = item.get("range")
    bounds = bounds if isinstance(bounds, dict) else {}
    start, end = number(bounds.get("min"), 0), number(bounds.get("max"), 100)
    progress = (number(item.get("value"), start) - start) / max(end - start, 1e-12)
    progress = min(1, max(0, progress))
    gauge = item["type"] == "gbar" and tile.height >= 4
    height = int(min(tile.height - 3, max(1, number(item.get("bar_h"), tile.height * .6)))) if gauge else tile.height
    track = Image.new("RGBA", (tile.width, height))
    paint_colors(track, item.get("bar_bg_c"), "#404044")
    accent = item.get("bar_fill_c")
    endpoint = round(progress * (track.width - 1))
    if gauge:
        center = min(max(2, endpoint), tile.width - 3) if tile.width >= 5 else endpoint
        ImageDraw.Draw(tile).polygon([(center - 3, tile.height - 1), (center + 3, tile.height - 1),
                                      (center, height)], fill=color(accent, "white"))
    elif progress:
        fill = Image.new("RGBA", track.size)
        paint_colors(fill, accent, "white")
        track.alpha_composite(fill.crop((0, 0, math.ceil(progress * track.width), track.height)))
    border = int(min(min(track.size) / 2, max(0, number(item.get("border_w"), 0))))
    if border:
        ImageDraw.Draw(track).rectangle((0, 0, track.width - 1, track.height - 1), width=border,
                                        outline=color(item.get("bar_border_c"), "white"))
    tile.alpha_composite(track)
