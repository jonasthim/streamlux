"""Temporary native controls assembled for the selected deck layout."""

from dataclasses import replace

from gi.repository import GLib

from .actions import MEDIA_PLAYER_ACTIONS
from .media_players import MEDIA_DIAL_ACTIONS, MEDIA_DIAL_ROLES, media_dial_role, media_step, player_preference
from .model import Binding, Page, Profile
from .native_strip import MediaStrip


def media_dial_controls(page):
    dials = None
    for address, binding in page.dials.items():
        slot, _, trigger = address.partition(":")
        if binding.kind != "media_dial" or trigger != "press" or slot in page.dial_stacks:
            continue
        role = media_dial_role(binding.settings)
        settings = {"media_direct": True}
        if "media_player" in binding.settings:
            settings["media_player"] = binding.settings["media_player"]
        ccw, press, cw = MEDIA_DIAL_ACTIONS[role]
        if dials is None:
            dials = page.dials.copy()
        dials[address] = replace(binding, kind=press, value="", settings={**settings, "media_dial_role": role})
        step = ""
        if ccw in {"media_seek", "media_volume"}:
            try:
                step = str(abs(media_step(ccw, binding.value)))
            except ValueError:
                step = "5"
        for mode, kind in (("ccw", ccw), ("cw", cw)):
            turn = f"{slot}:{mode}"
            if turn not in dials or dials[turn].kind == "empty":
                dials[turn] = Binding(kind, value=step, settings=settings.copy())
    return replace(page, dials=dials) if dials is not None else page


def page_media_dials(page, count):
    groups = {}
    for dial in range(count):
        binding = page.dial_binding(dial, "press")
        if (binding is None or binding.kind not in MEDIA_PLAYER_ACTIONS
                or (role := binding.settings.get("media_dial_role")) not in MEDIA_DIAL_ROLES):
            continue
        if (preference := player_preference(binding.settings)) is not None:
            groups.setdefault(preference, []).append((dial, role))
    return {player: tuple(roles) for player, roles in groups.items()}


class MediaStripState:
    def __init__(self, binding, *, roles=()):
        self.binding = binding
        self.roles = roles
        self.slots = tuple(index for index, _ in roles)
        self.strip = MediaStrip()
        self.scrub = None
        self.scrub_timer = None

    def cancel_scrub(self):
        if self.scrub_timer is not None:
            GLib.source_remove(self.scrub_timer)
        self.scrub_timer = self.scrub = None

    def labels(self, players):
        labels = players.strip_labels(self.binding)
        return tuple(labels[MEDIA_DIAL_ROLES.index(role)] for _, role in self.roles) if self.roles else labels


class NativeRack:
    def __init__(self, title, pages, *, media=None, kind=""):
        self.profile = Profile(title)
        self.pages = pages
        self.media_strip = MediaStripState(media) if media is not None else None
        self.kind = kind

    def cancel_scrub(self):
        if self.media_strip is not None:
            self.media_strip.cancel_scrub()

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


def simple_dial_presses(page, count):
    for index in range(count):
        if str(index) not in page.dial_stacks and (binding := page.dial_binding(index, "press")) is not None:
            yield index, binding


def room_dial_config(page, count):
    room_keys = {item.value for binding in page.keys.values() for item in binding.walk() if item.kind == "ha_room"}
    slots, default = [], ""
    for index, binding in simple_dial_presses(page, count):
        # Older imports used an ordinary room action with this fixed caption on their dials.
        old_import = (binding.kind == "ha_room" and binding.title == "Open Home Assistant room"
                      and binding.value in room_keys and not binding.image and not binding.settings
                      and all(page.dial_binding(index, mode) is None for mode in ("ccw", "cw")))
        if binding.kind == "ha_room_channel" or old_import:
            slots.append(index)
            default = default or binding.value
    return tuple(slots), default


def claude_dial_slots(page, count):
    has_claude_key = any(item.kind in {"claude_session", "claude_continue", "claude_usage"}
                         for binding in page.keys.values() for item in binding.walk())
    return tuple(index for index, binding in simple_dial_presses(page, count)
                 if binding.kind == "claude_session_channel"
                 or (has_claude_key and binding.kind == "claude_rack" and binding.title == "Open Claude Code sessions"
                     and not binding.value and not binding.image and not binding.settings
                     and all(page.dial_binding(index, mode) is None for mode in ("ccw", "cw"))))


class InlineDialGroup:
    def __init__(self, context, slots):
        self.context, self.slots = context, slots
        self.position = 0
        self.entries = ()

    def update_entries(self, entries):
        current = tuple(dials for _, dials in entries)
        if current != self.entries:
            self.entries = current
            self.position = min(self.position, self.pages - 1)

    @property
    def pages(self):
        return max(1, (len(self.entries) + len(self.slots) - 1) // len(self.slots))

    def choose_page(self, position):
        if self.position == position or not 0 <= position < self.pages:
            return False
        self.position = position
        return True

    def controls(self, page):
        dials = page.dials.copy()
        offset = self.position * len(self.slots)
        current = self.entries[offset:offset + len(self.slots)]
        for index in self.slots:
            dials.pop(f"{index}:press", None)
        for index, actions in zip(self.slots, current):
            for mode, binding in actions.items():
                address = f"{index}:{mode}"
                explicit = dials.get(address)
                if explicit is None or explicit.kind == "empty":
                    dials[address] = binding
        return replace(page, dials=dials)


class RoomDialGroup(InlineDialGroup):
    def __init__(self, context, slots, default, connection):
        super().__init__(context, slots)
        self.default, self.connection = default, connection
        self.target = self.room = ""
        self.status = "Choose a room" if all(connection[:2]) else "Connect in Settings"
        self.request = None

    def begin(self, target):
        self.target = self.room = target
        self.status = "Loading…"
        self.entries = ()
        self.position = 0
        self.request = object()
        return self.request

    def show(self, room, entities, label, error):
        self.request = None
        self.room = room or self.target
        self.update_entries(room_entries(entities, label))
        self.status = error or ("No lights or switches" if not self.entries else "")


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


def session_entries(sessions, *, running_only=False):
    for session in sessions:
        if session is None:
            yield Binding(), {}
            continue
        if running_only and not session.processes:
            continue
        key = Binding("claude_session", session.title, session.identity,
                      settings={"claude_running_only": True} if running_only else {})
        yield key, {"press": key}
