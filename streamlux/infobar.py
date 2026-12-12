"""Page navigation and the Stream Deck Neo Infobar display."""

from dataclasses import dataclass

from . import clocks
from .model import Binding

NEO_CLOCK = "com.elgato.streamdeck.system.digitaltime"
INFOBAR_SIZE = (248, 58)


def sibling_pages(profile, page):
    return [candidate for candidate in profile.pages if candidate.parent == page.parent]


@dataclass(frozen=True)
class Infobar:
    title: str
    caption: str
    position: int
    count: int
    left: str
    right: str

    @property
    def description(self):
        return f"{self.title} · {self.caption} · {self.position} of {self.count}"


def read_infobar(profile, page, *, mixer=False, now=None):
    siblings = sibling_pages(profile, page)
    index = siblings.index(page)
    left = "previous" if index else "back" if page.parent or mixer else ""
    right = "next" if index + 1 < len(siblings) else ""
    title, caption = page.name, profile.name
    if page.infobar is not None:
        clock = clocks.clock_reading(page.infobar, now)
        title, caption = clock.text, clock.caption
    return Infobar(" ".join(title.split()), " ".join(caption.split()), index + 1, len(siblings), left, right)


def import_infobar_clock(actions):
    for action in actions.values():
        if not isinstance(action, dict) or action.get("UUID") != NEO_CLOCK:
            continue
        settings = action.get("Settings") or {}
        if not isinstance(settings, dict):
            continue
        # The bundled schema reserves location and names 24HourFormat as the display preference.
        mode = "12h" if settings.get("24HourFormat") is False else "24h"
        return Binding("clock", value=clocks.LOCAL, settings={**settings, "clock_format": mode})
    return None
