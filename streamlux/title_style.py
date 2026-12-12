"""Portable appearance settings for a key or a switch face."""

import re
from dataclasses import dataclass

POSITIONS = ("top", "middle", "bottom")
MIN_FONT_SIZE = 4
MAX_FONT_SIZE = 72


@dataclass(frozen=True)
class TitleStyle:
    position: str | None = None
    size: int | None = None
    color: str | None = None

    @classmethod
    def from_data(cls, data):
        if not isinstance(data, dict):
            return None
        position, size, color = (data.get(key) for key in ("position", "size", "color"))
        position = position if isinstance(position, str) and position in POSITIONS else None
        size = size if type(size) is int and MIN_FONT_SIZE <= size <= MAX_FONT_SIZE else None
        color = ("#" + color[-6:].lower() if isinstance(color, str) and re.fullmatch(r"#?[0-9a-fA-F]{6}", color)
                 else None)
        return cls(position, size, color) if any((position, size, color)) else None

    @classmethod
    def from_elgato(cls, state):
        return cls.from_data({"position": state.get("TitleAlignment"), "size": state.get("FontSize"),
                              "color": state.get("TitleColor")})

    def elgato_fields(self, *, include_defaults=True):
        if not include_defaults:
            fields = {"TitleAlignment": self.position, "FontSize": self.size, "TitleColor": self.color}
            return {key: value for key, value in fields.items() if value is not None}
        return {"TitleAlignment": self.position or "middle", "FontSize": self.size or 12,
                "TitleColor": self.color or "#ffffff"}
