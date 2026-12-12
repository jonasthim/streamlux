"""Render the SDK canvases for dial touchscreens and the Neo Infobar."""

import math
from copy import copy

from PIL import Image, ImageColor, ImageDraw

from .hardware import DIAL_LAYOUT_SIZE, fit, font
from .infobar import INFOBAR_LAYOUT_SIZE

ITEM_TYPES = {"text", "pixmap", "bar", "gbar"}
ITEM_GEOMETRY = {"rect", "key", "type"}
BACKGROUND = "#0d0d0f"
LAYOUT_SIZES = {"Encoder": DIAL_LAYOUT_SIZE, "Neo": INFOBAR_LAYOUT_SIZE}
ENCODER_PRESETS = {"$A0", "$A1", "$B1", "$B2", "$C1", "$X1"}


def encoder_preset(name):
    """Keep the SDK item keys and give the built-in layouts Streamlux faces."""
    header = {"key": "title", "type": "text", "rect": [12, 6, 176, 25], "alignment": "left",
              "font": {"size": 17, "weight": 700}, "zOrder": 1}
    if name == "$A0":
        items = [header, {"key": "full-canvas", "type": "pixmap", "rect": [0, 0, *DIAL_LAYOUT_SIZE]},
                 {"key": "canvas", "type": "pixmap", "rect": [12, 34, 176, 60], "zOrder": 1}]
    elif name == "$C1":
        items = [header]
        for index, y in enumerate((36, 67), 1):
            items.extend([
                {"key": f"icon{index}", "type": "pixmap", "rect": [13, y, 23, 23]},
                {"key": f"indicator{index}", "type": "bar", "rect": [46, y + 6, 140, 11],
                 "bar_fill_c": "#75d7b6"},
            ])
    else:
        rect = [72, 35, 56, 56] if name == "$X1" else [12, 39, 43, 43]
        items = [header, {"key": "icon", "type": "pixmap", "rect": rect}]
        if name != "$X1":
            items.append({"key": "value", "type": "text", "rect": [66, 34, 122, 34], "alignment": "right",
                          "font": {"size": 24, "weight": 700}})
        if name in {"$B1", "$B2"}:
            indicator = {"key": "indicator", "type": "bar", "rect": [65, 75, 121, 12], "bar_fill_c": "#75d7b6"}
            if name == "$B2":
                indicator.update(type="gbar", rect=[65, 72, 121, 22], bar_h=11, bar_fill_c="#f4f4f5",
                                 bar_bg_c="0:#6a65b9,0.5:#76c7ae,1:#f6cb70")
            items.append(indicator)
    return {"controller": "Encoder", "items": items}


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


class FeedbackLayout:
    def __init__(self, source, controller):
        if not isinstance(source, dict) or source.get("controller", controller) != controller:
            raise ValueError(f"Expected a {controller} feedback layout")
        items = source.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= 64:
            raise ValueError("Feedback layouts require 1 to 64 items")
        self.items = {}
        self.size = LAYOUT_SIZES[controller]
        limit_x, limit_y = self.size
        for item in items:
            if not isinstance(item, dict):
                raise TypeError("Invalid feedback item")
            key, kind, rect = (item.get(field) for field in ("key", "type", "rect"))
            if (not isinstance(key, str) or not key or key in self.items
                    or not isinstance(kind, str) or kind not in ITEM_TYPES
                    or not isinstance(rect, list) or len(rect) != 4 or any(type(n) is not int for n in rect)):
                raise ValueError("Invalid feedback item")
            x, y, width, height = rect
            if not (x >= 0 and y >= 0 and width > 0 and height > 0
                    and x + width <= limit_x and y + height <= limit_y):
                raise ValueError("Feedback item is outside the layout")
            order = number(item.get("zOrder"), 0)
            if any(order == number(other.get("zOrder"), 0) and overlaps(rect, other["rect"])
                   for other in self.items.values()):
                raise ValueError("Feedback items on the same layer overlap")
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

    def render(self, load_pixmap, *, background=None):
        canvas = Image.new("RGBA", self.size, BACKGROUND)
        if background:
            paste_pixmap(canvas, load_pixmap(background, self.size))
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
                    paste_pixmap(tile, load_pixmap(item["value"], tile.size))
            else:
                paint_bar(tile, item)
            opacity = min(1, max(0, number(item.get("opacity"), 1)))
            if opacity < 1:
                tile.putalpha(tile.getchannel("A").point(lambda value, opacity=opacity: round(value * opacity)))
            canvas.alpha_composite(tile, (x, y))
        return canvas.convert("RGB").tobytes()


def paste_pixmap(tile, pixels):
    if pixels is not None:
        tile.alpha_composite(pixels, ((tile.width - pixels.width) // 2, (tile.height - pixels.height) // 2))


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
