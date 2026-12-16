"""Temporary native control pages assembled for the selected deck layout."""

from gi.repository import GLib

from .model import Binding, Page, Profile
from .native_strip import MediaStrip


class NativeRack:
    def __init__(self, title, pages, *, media=None, kind=""):
        self.profile = Profile(title)
        self.pages = pages
        self.media = media
        self.kind = kind
        self.strip = MediaStrip() if media is not None else None
        self.scrub = None
        self.scrub_timer = None

    def cancel_scrub(self):
        if self.scrub_timer is not None:
            GLib.source_remove(self.scrub_timer)
        self.scrub_timer = self.scrub = None

    def update(self, layout, _applications, _status, *, playing=()):
        pages = self.pages(layout)
        previous = self.profile.pages
        active = previous.index(self.profile.page)
        for index, page in enumerate(pages):
            if index < len(previous) and (page.keys, page.dials, page.name) == (
                    previous[index].keys, previous[index].dials, previous[index].name):
                pages[index] = previous[index]
        if pages == previous:
            return False
        self.profile.pages = pages
        self.profile.page_id = pages[min(active, len(pages) - 1)].id
        return True


def build_rack(layout, title, entries, *, dial_controls=False):
    size = layout.rows * layout.columns
    usable = max(1, size - 3)
    capacity = max(1, min(usable, layout.dials) if dial_controls and layout.dials else usable)
    entries = list(entries)
    pages = []
    for offset in range(0, max(1, len(entries)), capacity):
        page = Page(title)
        cluster = entries[offset:offset + capacity]
        for index, (binding, dials) in enumerate(cluster):
            assign_key(page, layout, index, binding)
            if index < layout.dials:
                page.dials.update({f"{index}:{mode}": entry for mode, entry in dials.items()})
        if size >= 4:
            if offset:
                assign_key(page, layout, size - 3, Binding("previous", "Previous"))
            if offset + capacity < len(entries):
                assign_key(page, layout, size - 2, Binding("next", "Next"))
        elif size == 3:
            previous = Binding("previous", "Previous") if offset else Binding()
            following = Binding("next", "Next") if offset + capacity < len(entries) else Binding()
            assign_key(page, layout, 1, Binding("key_gestures", "Browse", steps=[following, Binding(), previous]))
        if size:
            assign_key(page, layout, size - 1, Binding("back", "Exit controls"))
        pages.append(page)
    return pages


def assign_key(page, layout, index, binding):
    page.keys[layout.key_address_at(index)] = binding


def media_rack(layout, settings):
    def action(kind, title, value=""):
        return Binding(kind, title, value, settings=dict(settings))

    controls = [("media_now_playing", "Now playing"), ("prev_track", "Previous track"),
                ("next_track", "Next track"), ("media_shuffle", "Shuffle"), ("media_repeat", "Repeat"),
                ("media_mute", "Toggle player mute"), ("media_seek", "Seek forward", "10"),
                ("media_seek", "Seek back", "-10")]
    cover = ("media_cover", "Album artwork")
    size = layout.rows * layout.columns
    if size < 4:
        controls.insert(1, cover)
    pages = build_rack(layout, "Media controls", ((action(*entry), {}) for entry in controls))
    if size >= 4:
        assign_key(pages[0], layout, size - 3, action(*cover))
    roles = [
        {"ccw": action("prev_track", "Track"), "cw": action("next_track", "Track"),
         "press": action("media_now_playing", "Track")},
        {"ccw": action("media_seek", "Seek", "10"), "cw": action("media_seek", "Seek", "10"),
         "press": action("play", "Seek")},
        {"ccw": action("media_volume", "Volume", "5"), "cw": action("media_volume", "Volume", "5"),
         "press": action("media_mute", "Player mute")},
        {"ccw": action("media_repeat", "Repeat"), "cw": action("media_repeat", "Repeat"),
         "press": action("media_shuffle", "Shuffle")},
    ]
    for page in pages:
        for index, role in enumerate(roles[:layout.dials]):
            page.dials.update({f"{index}:{mode}": binding for mode, binding in role.items()})
    return pages


def room_entries(entities, label):
    for entity, alias in entities.items():
        name = alias or label(entity)[0]
        light = entity.startswith("light.")
        switch = Binding("ha_toggle", name, entity, settings={"ha_hold_full": True} if light else {})
        dials = {"press": switch}
        if light:
            adjust = Binding("ha_brightness", name, entity)
            dials.update(cw=adjust, ccw=adjust)
        yield switch, dials


def session_entries(sessions):
    for session in sessions:
        key = Binding("claude_session", session.title, session.identity)
        yield key, {"press": key}
