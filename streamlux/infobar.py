"""Page navigation and the Stream Deck Neo Infobar display."""

from dataclasses import dataclass

from . import clocks
from .model import Binding

NEO_CLOCK = "com.elgato.streamdeck.system.digitaltime"
NEO_PAGINATION = "com.elgato.streamdeck.system.pagination"
INFOBAR_SIZE = (248, 58)
INFOBAR_LAYOUT_SIZE = (232, 50)
INFOBAR_ADDRESS = "1,0"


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
    position_only: bool = False
    frame: bytes | None = None

    @property
    def description(self):
        if self.position_only:
            return f"{self.position} of {self.count} · {self.caption}"
        return f"{self.title} · {self.caption} · {self.position} of {self.count}"


def read_infobar(profile, page, *, back_at_root=False, now=None, frame=None):
    siblings = sibling_pages(profile, page)
    index = siblings.index(page)
    left = "previous" if index else "back" if page.parent or back_at_root else ""
    right = "next" if index + 1 < len(siblings) else ""
    title, caption = page.name, profile.name
    position_only = False
    if binding := profile.infobar_source(page).infobar:
        if binding.kind == "clock":
            clock = clocks.clock_reading(binding, now)
            title, caption = clock.text, clock.caption
        elif binding.kind == "page_indicator":
            title, caption = f"{index + 1} / {len(siblings)}", page.name
            position_only = True
        elif binding.kind == "plugin":
            title = binding.title or binding.value
            caption = page.name if frame is not None else "Waiting for plugin display"
    return Infobar(" ".join(title.split()), " ".join(caption.split()), index + 1, len(siblings), left, right,
                   position_only, frame)


def import_infobar(actions, *, legacy=False, resources=None):
    for action in actions.values():
        if not isinstance(action, dict):
            continue
        identity = action.get("UUID")
        settings = action.get("Settings") or {}
        if not isinstance(identity, str) or not identity or not isinstance(settings, dict):
            continue
        if identity == NEO_CLOCK:
            # The bundled schema reserves location and names 24HourFormat as the display preference.
            mode = "12h" if settings.get("24HourFormat") is False else "24h"
            return Binding("clock", value=clocks.LOCAL, settings={**settings, "clock_format": mode})
        if identity == NEO_PAGINATION:
            return Binding("page_indicator", settings=settings)
        if not legacy:
            name = action.get("Name")
            files = resources(action.get("Resources")) if resources else {}
            return Binding("plugin", name if isinstance(name, str) else "", identity, settings=settings,
                           resources=files, plugin_source=Binding.plugin_owner(action.get("Plugin")))
    return None
