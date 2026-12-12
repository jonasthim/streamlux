"""Portable appearance settings for a key or a switch face."""

import re
from dataclasses import dataclass, fields, replace

POSITIONS = ("top", "middle", "bottom")
MIN_FONT_SIZE = 4
MAX_FONT_SIZE = 72
FONT_STYLES = ("Regular", "Bold", "Italic", "Bold Italic")
MAX_OUTLINE_WIDTH = 8


@dataclass(frozen=True)
class TitleStyle:
    position: str | None = None
    size: int | None = None
    color: str | None = None
    family: str | None = None
    font_style: str | None = None
    underline: bool | None = None
    outline: int | None = None

    @classmethod
    def from_data(cls, data):
        if not isinstance(data, dict):
            return None
        position, size, color = (data.get(key) for key in ("position", "size", "color"))
        position = position if isinstance(position, str) and position in POSITIONS else None
        size = size if type(size) is int and MIN_FONT_SIZE <= size <= MAX_FONT_SIZE else None
        color = ("#" + color[-6:].lower() if isinstance(color, str) and re.fullmatch(r"#?[0-9a-fA-F]{6}", color)
                 else None)
        family = data.get("family")
        family = family.strip() if isinstance(family, str) else ""
        family = family if family and len(family) <= 128 and family.isprintable() else None
        font_style = data.get("font_style")
        font_style = font_style if isinstance(font_style, str) and font_style in FONT_STYLES else None
        underline = data.get("underline")
        underline = underline if type(underline) is bool else None
        outline = data.get("outline")
        outline = outline if type(outline) is int and 0 <= outline <= MAX_OUTLINE_WIDTH else None
        values = (position, size, color, family, font_style, underline, outline)
        return cls(*values) if any(value is not None for value in values) else None

    @classmethod
    def from_elgato(cls, state):
        return cls.from_data({"position": state.get("TitleAlignment"), "size": state.get("FontSize"),
                              "color": state.get("TitleColor"), "family": state.get("FontFamily"),
                              "font_style": state.get("FontStyle"), "underline": state.get("FontUnderline"),
                              "outline": state.get("OutlineThickness")})

    def over(self, default):
        if default is None:
            return self
        overrides = {item.name: value for item in fields(self) if (value := getattr(self, item.name)) is not None}
        return replace(default, **overrides)

    def elgato_fields(self, *, include_defaults=True):
        values = {"TitleAlignment": self.position, "FontSize": self.size, "TitleColor": self.color,
                  "FontFamily": self.family, "FontStyle": self.font_style, "FontUnderline": self.underline,
                  "OutlineThickness": self.outline}
        result = {key: value for key, value in values.items() if value is not None}
        if include_defaults:
            return {"TitleAlignment": "middle", "FontSize": 12, "TitleColor": "#ffffff", **result}
        return result
