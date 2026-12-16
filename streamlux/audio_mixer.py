"""Build transient deck pages for the current playback applications."""

from collections import Counter
from dataclasses import replace

from .model import DIAL_MODES, Binding, Page, Profile

MIXER_TITLE = "Application mixer"
DEFAULT_MIXER_STEP = 5
SYSTEM_VOLUME = "System volume"
MICROPHONE = "Microphone"
CHANNEL_MODES = {
    "flow": "Automatic",
    "first": "Pin at start",
    "last": "Pin at end",
    "hidden": "Hide from mixer",
}


def mixer_channels(settings):
    channels = settings.get("mixer_channels")
    if not isinstance(channels, dict):
        return {}
    return {identity: {"mode": choice["mode"], "label": choice["label"]}
            for identity, choice in channels.items()
            if isinstance(identity, str) and identity and isinstance(choice, dict)
            and isinstance(choice.get("mode"), str) and choice["mode"] in {"first", "last", "hidden"}
            and isinstance(choice.get("label"), str) and choice["label"].strip()}


def mixer_step(settings):
    step = settings.get("mixer_step")
    return step if type(step) is int and 1 <= step <= 25 else DEFAULT_MIXER_STEP


def mixer_binding(target, title, operation, amount=""):
    if target in (None, "input"):
        return Binding("audio_device", title, amount, settings={"audio_kind": target or "output", "audio_target": "",
                                                                "audio_operation": operation})
    return Binding("audio_app", title, amount, settings={"audio_target": target, "audio_label": title,
                                                         "audio_operation": operation})


def mixer_step_key(binding):
    if binding and binding.kind in {"audio_app", "audio_device"} and binding.settings.get("mixer_step_key") is True:
        return "−" if binding.value.startswith("-") else "+"
    return ""


def key_groups(layout):
    count = layout.rows * layout.columns
    usable = count if layout.infobar else max(0, count - 3)
    if layout.dials:
        return [(index,) for index in range(min(layout.dials, usable))]
    return [(index, index + 1, index + 2)
            for row in range(layout.rows)
            for index in range(row * layout.columns, min((row + 1) * layout.columns, usable) - 2, 3)]


def mixer_dial_slots(page, layout):
    return tuple(index for index in range(layout.dials)
                 if str(index) not in page.dial_stacks
                 and (binding := page.dial_binding(index, "press")) is not None
                 and binding.kind == "audio_mixer_channel")


class MixerDialGroup:
    """Keep the mixer on selected dials while the original page's keys stay active."""

    def __init__(self, context, slots, settings=None):
        self.context, self.slots = context, slots
        self.settings = settings if settings is not None else {}
        self.mixer = ApplicationMixer.from_settings(self.settings, include_devices=True)

    def update(self, layout, applications, status, *, playing=(), solo=""):
        count = len(self.slots)
        layout = replace(layout, dials=count, columns=max(layout.columns, count + 3))
        return self.mixer.update(layout, applications, status, playing=playing, solo=solo)

    @property
    def position(self):
        return self.mixer.profile.pages.index(self.mixer.profile.page)

    @property
    def pages(self):
        return len(self.mixer.profile.pages)

    def choose_page(self, position):
        if self.position == position or not 0 <= position < self.pages:
            return False
        self.mixer.profile.page_id = self.mixer.profile.pages[position].id
        return True

    def controls(self, page):
        dials = page.dials.copy()
        current = self.mixer.profile.page
        for source, target in enumerate(self.slots):
            dials.pop(f"{target}:press", None)
            for mode in DIAL_MODES:
                address = f"{target}:{mode}"
                existing = dials.get(address)
                if (existing is None or existing.kind == "empty") and (binding := current.dial_binding(source, mode)):
                    dials[address] = binding
        return replace(page, dials=dials)


class ApplicationMixer:
    @classmethod
    def from_settings(cls, settings, *, include_devices=False):
        return cls(include_system=settings.get("mixer_include_system", include_devices) is True,
                   include_microphone=settings.get("mixer_include_microphone", include_devices) is True,
                   step=mixer_step(settings), active_only=settings.get("mixer_active_only") is True,
                   channels=mixer_channels(settings))

    def __init__(self, *, include_system=False, include_microphone=False, step=DEFAULT_MIXER_STEP, active_only=False,
                 channels=None):
        self.profile = Profile(MIXER_TITLE)
        self.layout = None
        self.roster = {}
        self.status = None
        self.include_system = include_system
        self.include_microphone = include_microphone
        self.step = str(step)
        self.active_only = active_only
        self.channels = channels or {}
        self.playing = frozenset() if active_only else None
        self.solo = ""

    def update(self, layout, applications, status, *, playing=(), solo=""):
        # A slot keeps its app throughout the mixer session, including playback interruptions.
        hidden = {identity for identity, choice in self.channels.items() if choice["mode"] == "hidden"}
        playing = frozenset(playing) - hidden if self.active_only else None
        if hidden or playing is not None:
            applications = {key: info for key, info in applications.items()
                            if key not in hidden and (playing is None or key in playing)}
        entries = sorted(applications.items(), key=lambda item: (item[1][0].casefold(), item[0]))
        changed = (layout != self.layout or playing != self.playing or self.solo != solo
                   or any(self.roster.get(key) != info for key, info in entries))
        if not changed and (status == self.status or self.roster and not self.active_only):
            return False
        old_pages = self.profile.pages
        position = old_pages.index(self.profile.page)
        if self.layout is not None and layout != self.layout:
            anchor = position * self.page_capacity(self.layout, len(key_groups(self.layout)) or 1)
            position = anchor // self.page_capacity(layout, len(key_groups(layout)) or 1)
        self.layout, self.status = layout, status
        self.playing = playing
        self.solo = solo
        self.roster.update(entries)
        pages = self.build_pages()
        for index, page in enumerate(pages):
            if index < len(old_pages):
                previous = old_pages[index]
                if (previous.name, previous.keys, previous.dials) == (page.name, page.keys, page.dials):
                    pages[index] = previous
        self.profile.pages = pages
        self.profile.page_id = pages[min(position, len(pages) - 1)].id
        return True

    def build_pages(self):
        layout = self.layout
        groups = key_groups(layout)
        capacity = len(groups) or 1
        count = layout.rows * layout.columns
        compact = not groups and count >= 3
        labels = Counter(label for label, _ in self.roster.values())
        applications = [
            (identity, self.channel_title(identity, label, detail if labels[label] > 1 else ""))
            if self.playing is None or identity in self.playing else None
            for identity, (label, detail) in self.roster.items() if identity not in self.channels
        ]
        leading, trailing, overflow_first, overflow_last = self.channel_positions(layout, capacity)
        per_page = capacity - len(leading) - len(trailing)
        applications = [*overflow_first, *applications, *overflow_last]
        total = max(1, (len(applications) + per_page - 1) // per_page)
        empty_page = self.status or ("No apps playing on this page" if any(applications) else "No apps playing audio")
        pages = []
        for position in range(total):
            apps = applications[position * per_page:(position + 1) * per_page]
            if leading or trailing:
                apps += [None] * (per_page - len(apps))
                apps = [*leading, *apps, *trailing]
            has_apps = any(apps)
            page = Page(f"{position + 1} of {total}" if has_apps else empty_page)
            previous = Binding("previous", "Previous apps") if position else Binding()
            following = Binding("next", "Next apps") if position + 1 < total else Binding()
            back = Binding("back", "Exit mixer")
            if compact and has_apps:
                identity, name = apps[0]
                self.set_key(page, 0, Binding("key_gestures", "Lower · hold to exit", steps=[
                    mixer_binding(identity, name, "adjust", f"-{self.step}"), previous, back]))
                self.set_key(page, 1, mixer_binding(identity, name, "toggle"))
                self.set_key(page, 2, Binding("key_gestures", "Raise · hold to exit", steps=[
                    mixer_binding(identity, name, "adjust", self.step), following, back]))
            else:
                for index, (keys, app) in enumerate(zip(groups, apps)):
                    if app is None:
                        continue
                    identity, name = app
                    mute = mixer_binding(identity, name, "toggle")
                    if layout.dials:
                        if mute.kind == "audio_app":
                            mute.settings["mixer_hold_solo"] = True
                        self.set_key(page, keys[0], mute)
                        page.dials[f"{index}:press"] = mute
                        for mode in ("cw", "ccw"):
                            page.dials[f"{index}:{mode}"] = mixer_binding(identity, name, "adjust", self.step)
                    else:
                        for key, amount in ((keys[0], f"-{self.step}"), (keys[2], self.step)):
                            binding = mixer_binding(identity, name, "adjust", amount)
                            binding.settings["mixer_step_key"] = True
                            self.set_key(page, key, binding)
                        self.set_key(page, keys[1], mute)
                if not has_apps and count >= 3:
                    message = self.status or "Play audio"
                    key = 0 if count > 3 else 2
                    self.set_key(page, key, Binding("empty", message, show_title=False,
                                                    settings={"mixer_message": True}))
                if not layout.infobar:
                    for key, binding in zip(range(max(0, count - 3), count), (previous, back, following)):
                        if binding.kind != "empty":
                            self.set_key(page, key, binding)
            pages.append(page)
        return pages

    def page_capacity(self, layout, slots):
        leading, trailing, _, _ = self.channel_positions(layout, slots)
        return slots - len(leading) - len(trailing)

    def channel_positions(self, layout, slots):
        labels = Counter(label for label, _ in self.roster.values())
        first, last = [], []
        for identity, choice in self.channels.items():
            mode = choice["mode"]
            if mode == "hidden":
                continue
            label, detail = self.roster.get(identity, (choice["label"], ""))
            channel = ((identity, self.channel_title(identity, label, detail if labels[label] > 1 else ""))
                       if self.playing is None or identity in self.playing else None)
            (first if mode == "first" else last).append(channel)

        output = [(None, SYSTEM_VOLUME)] if self.include_system else []
        microphone = [("input", MICROPHONE)] if self.include_microphone else []
        devices = len(output) + len(microphone)
        if not layout.dials or devices >= slots:
            return [], [], [*output, *first], [*last, *microphone]

        # Always keep a flowing slot. Extra pinned apps remain in the page rotation.
        room = slots - devices - 1
        first_count = min(room, len(first))
        last_count = min(room - first_count, len(last))
        leading = [*(microphone or output), *first[:first_count]]
        trailing = [*last[:last_count], *(output if microphone else [])]
        return leading, trailing, first[first_count:], last[last_count:]

    def channel_title(self, identity, label, detail):
        title = f"{label} · {detail}" if detail else label
        return f"Solo · {title}" if identity == self.solo else title

    def set_key(self, page, index, binding):
        page.keys[self.layout.key_address_at(index)] = binding
