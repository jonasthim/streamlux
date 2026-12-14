"""Read layout exports from Elgato Stream Deck for Windows 1.0.0.708."""

import math
import struct
from functools import reduce
from itertools import chain
from operator import xor
from pathlib import Path

from .actions import PASTE_LIMIT, elgato_open_target
from .image_animation import MAX_IMAGE
from .key_macro import CLASSIC_MACRO, EVENT_COUNT, KEY_MACRO, classic_macro, macro_settings, saved_macro_lists
from .model import Binding, KeyAppearance, Page, Profile
from .obs_compat import (
    CLASSIC_COMMENTARY,
    CLASSIC_GAME_CAPTURE_STATES,
    CLASSIC_OBS_REPLACEMENTS,
    CLASSIC_RECORD,
    CLASSIC_STREAM,
    classic_obs_settings,
)
from .shortcuts import classic_shortcut
from .system_monitor import SYSTEM_MONITORS
from .title_style import TitleStyle
from .twitch_compat import CLASSIC_TWITCH_MODES, CLASSIC_TWITCH_SLOW, CLASSIC_TWITCH_SUBSCRIBERS
from .web_links import elgato_website

CLASSIC_LAYOUT_EXTENSION = ".iic"
CLASSIC_FLASHBACK = "KAT_GAME_CAPTURE_SAVE_FLASHBACK_RECORDING"
CLASSIC_FLASHBACK_LENGTHS = (15, 30, 45, 60, 120, 300, 600, 1200, 1800)
CLASSIC_SCREENSHOT = "KAT_GAME_CAPTURE_TAKE_SCREENSHOT"
CLASSIC_SCENE = "KAT_GAME_CAPTURE_SECLECT_SCENE"
CLASSIC_TIPEEE_ELEMENT = "KAT_TIPEEE_STREAM_TOGGLE_SCENE_ELEMENT"
CLASSIC_MONITOR = "KAT_MONITOR"
CLASSIC_MONITOR_KINDS = (*SYSTEM_MONITORS, "clock")
CLASSIC_PASTE = "KAT_PAST_STRING"
CLASSIC_X_POST = "KAT_POST_TWEET"
CLASSIC_TWITCH_VIEWERS = "KAT_TWITCH_SHOW_VIEWER"
CLASSIC_TWITCH_MESSAGE = "KAT_TWITCH_POST_CHAT_MSG"
CLASSIC_REPLACEMENTS = {
    **CLASSIC_OBS_REPLACEMENTS,
    CLASSIC_FLASHBACK: ("Flashback Recording", "obs_replay_save"),
    CLASSIC_SCREENSHOT: ("Screenshot", "obs_screenshot"),
    CLASSIC_SCENE: ("Scene", "obs_scene"),
    CLASSIC_RECORD: ("Record", "obs_record"),
    CLASSIC_STREAM: ("Stream", "obs_stream"),
    CLASSIC_COMMENTARY: ("Live Commentary", "obs_mute"),
    CLASSIC_TIPEEE_ELEMENT: ("Scene Element", "tipeee_trigger"),
    CLASSIC_MONITOR: ("System Monitor", "system_cpu"),
    CLASSIC_PASTE: ("Paste String", "paste_text"),
    CLASSIC_MACRO: ("Macro Key", KEY_MACRO),
    CLASSIC_X_POST: ("Tweet", "x_compose"),
    CLASSIC_TWITCH_VIEWERS: ("Viewers", "twitch_viewers"),
    CLASSIC_TWITCH_MESSAGE: ("Chat Message", "twitch_message"),
    CLASSIC_TWITCH_SLOW: ("Slow Chat", "twitch_slow"),
    CLASSIC_TWITCH_SUBSCRIBERS: ("Sub Chat", "twitch_subscribers"),
}
CLASSIC_SCENE_NUMBER = "classic_scene_number"
CLASSIC_SCENE_COUNT = 10
MAX_LAYOUT_BYTES = 16 * 1024 * 1024
MAX_STRING_BYTES = 65_536
# ASCII text in a Qt QString takes twice as many bytes as it does in the clipboard.
MAX_MESSAGE_BYTES = 2 * PASTE_LIMIT
MAX_VARIANTS = 65_536
MAX_NESTING = 48
KEY_COUNT = 15
KEY_COLUMNS = 5
CHECKSUM = "CHKSUM_TAG"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
OBS_ACTIONS = {
    "KAT_OBS_SECLECT_SCENE": "obs_scene",
    "KAT_OBS_TOGGLE_MIXER_AUDIO": "obs_mute",
    "KAT_OBS_TOGGLE_SOURCE": "obs_source",
}


def classic_scene_number(settings):
    number = settings.get(CLASSIC_SCENE_NUMBER)
    if type(number) is int and 1 <= number <= CLASSIC_SCENE_COUNT:
        return number


class LayoutStream:
    def __init__(self, data):
        self.data = memoryview(data)
        self.position = 0
        self.variants = 0

    def take(self, size):
        end = self.position + size
        if end > len(self.data):
            raise ValueError("The original Stream Deck layout is truncated")
        part = self.data[self.position:end]
        self.position = end
        return part

    def unpack(self, layout):
        return struct.unpack(layout, self.take(struct.calcsize(layout)))

    def uint(self):
        return self.unpack(">I")[0]

    def count(self):
        count = self.uint()
        if count > 1024:
            raise ValueError("The original Stream Deck layout has too many settings in one group")
        return count

    def string(self, limit=MAX_STRING_BYTES):
        size = self.uint()
        if size == 0xffffffff:
            return ""
        if size > limit or size % 2:
            raise ValueError("The original Stream Deck layout has an invalid text field")
        return bytes(self.take(size)).decode("utf-16-be")

    def mapping(self, depth):
        settings = {}
        for _ in range(self.count()):
            key = self.string()
            if key in settings:
                raise ValueError("The original Stream Deck layout has a duplicate setting")
            settings[key] = self.variant(depth, text_limit=MAX_MESSAGE_BYTES if key == "msg" else MAX_STRING_BYTES)
        return settings

    def variant(self, depth, *, text_limit=MAX_STRING_BYTES):
        self.variants += 1
        if depth > MAX_NESTING or self.variants > MAX_VARIANTS:
            raise ValueError("The original Stream Deck layout is too complex")
        kind, null = self.unpack(">IB")
        if null not in (0, 1):
            raise ValueError("The original Stream Deck layout has an invalid setting")
        if kind == 0:
            return None
        if kind == 1:
            return bool(self.unpack(">B")[0])
        if kind == 2:
            return self.unpack(">i")[0]
        if kind == 3:
            return self.uint()
        if kind == 4:
            return self.unpack(">q")[0]
        if kind in (8, 28):
            return self.mapping(depth + 1)
        if kind == 10:
            return self.string(text_limit)
        if kind == 64:
            return self.font()
        if kind == 65:
            return self.pixmap()
        if kind == 67:
            mode, _, red, green, blue, _ = self.unpack(">B5H")
            return f"#{red >> 8:02x}{green >> 8:02x}{blue >> 8:02x}" if mode == 1 else None
        raise ValueError(f"The original Stream Deck layout uses an unsupported Qt value type ({kind})")

    def font(self):
        family = self.string()
        self.string()
        points, pixels = self.unpack(">di")
        self.take(4)
        weight, flags = self.unpack(">BB")
        self.take(13)
        size = pixels if pixels > 0 else round(points) if math.isfinite(points) else None
        style = {(False, False): "Regular", (True, False): "Bold", (False, True): "Italic",
                 (True, True): "Bold Italic"}[weight >= 63, bool(flags & 1)]
        return {"family": family, "size": size, "font_style": style, "underline": bool(flags & 2)}

    def pixmap(self):
        marker = self.uint()
        if marker == 0:
            return b""
        start = self.position
        if marker != 1 or self.take(8) != PNG_SIGNATURE:
            raise ValueError("The original Stream Deck layout has an unsupported embedded image")
        length, tag, width, height = self.unpack(">I4sII")
        if length != 13 or tag != b"IHDR" or not 1 <= min(width, height) <= max(width, height) <= 4096:
            raise ValueError("The original Stream Deck layout has an invalid image header or size")
        self.take(9)
        while self.position - start < MAX_IMAGE:
            length, tag = self.unpack(">I4s")
            if self.position - start + length + 4 > MAX_IMAGE:
                break
            self.take(length + 4)
            if tag == b"IEND" and length == 0:
                return bytes(self.data[start:self.position])
        raise ValueError("The original Stream Deck layout has an oversized or incomplete embedded image")

    def layout(self):
        count = self.count()
        settings = {}
        checksum_span = None
        for _ in range(count):
            start = self.position
            key = self.string()
            if key in settings:
                raise ValueError("The original Stream Deck layout has a duplicate setting")
            settings[key] = self.variant(1)
            if key == CHECKSUM:
                checksum_span = start, self.position
        if self.position != len(self.data) or checksum_span is None:
            raise ValueError("The original Stream Deck layout has an invalid checksum record")
        start, end = checksum_span
        checksum = reduce(xor, struct.pack(">I", count - 1), 0xbb)
        raw = chain(self.data[4:start], self.data[end:])
        checksum = reduce(xor, (byte if byte < 128 else byte - 256 for byte in raw), checksum)
        stored = settings[CHECKSUM]
        if type(stored) is not int or stored != checksum:
            raise ValueError("The original Stream Deck layout checksum does not match")
        if settings.get("SettingsVersion") != "1.0.0.708":
            raise ValueError("Choose a layout exported by Elgato Stream Deck 1.0.0.708")
        model = settings.get("KeyItemModel")
        key_count = model.get("KeyCnt") if isinstance(model, dict) else None
        if type(key_count) is not int or not 0 <= key_count <= KEY_COUNT:
            raise ValueError("The original Stream Deck layout has an invalid key count")
        if sum(name.startswith("keyMap_") for name in model) > key_count:
            raise ValueError("The original Stream Deck layout contains more key records than declared")
        return model


def classic_appearance(face, store_image):
    title = face.get("text", "")
    font = face.get("textFont")
    align = face.get("textAlign")
    style = TitleStyle.from_data({
        **(font if isinstance(font, dict) else {}),
        "color": face.get("textColor"),
        "position": {0x20: "top", 0x80: "middle", 0x40: "bottom"}.get(align & 0x1e0) if type(align) is int else None,
    })
    image = face.get("userImg")
    image = store_image(image) if isinstance(image, bytes) and image and store_image is not None else ""
    return title if isinstance(title, str) else "", image, style


def classic_state(record, index):
    face = record.get(f"keyRenderMap_{index}", {})
    config = record.get(f"keyActionMap_{index}", {})
    if not isinstance(face, dict) or not isinstance(config, dict):
        raise ValueError("The original Stream Deck layout has invalid key settings")
    return face, config


def classic_hotkey_switch(record, state, store_image):
    steps = []
    for index in range(2):
        face, config = classic_state(record, index)
        title, image, style = classic_appearance(face, store_image)
        steps.append(Binding("hotkey", title, classic_shortcut(config), image, title_style=style))
    return Binding("hotkey_switch", settings={"shortcut_next": state}, steps=steps)


def classic_alternate(binding, record, state, store_image, default_title):
    if f"keyRenderMap_{1 - state}" in record:
        face, _ = classic_state(record, 1 - state)
        title, image, style = classic_appearance(face, store_image)
        alternate = KeyAppearance(title or default_title, image, title_style=style)
        if alternate != binding.plugin_face(state):
            binding.plugin_alternate = alternate
            binding.plugin_initial_state = state


def classic_obs_key(record, action, state, store_image):
    face, config = classic_state(record, state)
    title, image, style = classic_appearance(face, store_image)
    kind = OBS_ACTIONS.get(action)
    default_title = "" if kind is not None else CLASSIC_REPLACEMENTS[action][0]
    if kind is not None:
        binding = Binding(kind, title, image=image, settings=classic_obs_settings(config), title_style=style)
    else:
        settings = classic_obs_settings(config) if action in CLASSIC_OBS_REPLACEMENTS else {}
        binding = Binding("unavailable", title or default_title, action, image, settings, title_style=style)
    classic_alternate(binding, record, state, store_image, default_title)
    if kind is not None and binding.plugin_alternate is not None:
        binding.settings.setdefault("classic_obs", {})
    return binding


def classic_pages(layout, profile, page, store_image, media, *, prefix="keyMap_"):
    for name, record in layout.items():
        if not name.startswith(prefix):
            continue
        if not isinstance(record, dict):
            raise ValueError("The original Stream Deck layout has an invalid key record")
        index, state, action = record.get("keyIdx"), record.get("cfIdx"), record.get("actionTypeString")
        if (type(index) is not int or not 0 <= index < KEY_COUNT or type(state) is not int or state not in (0, 1)
                or not isinstance(action, str)):
            raise ValueError("The original Stream Deck layout has an invalid key position or action")
        address = f"{index % KEY_COLUMNS},{index // KEY_COLUMNS}"
        if address in page.keys:
            raise ValueError("The original Stream Deck layout contains duplicate key positions")
        if not action or action in {"KAT_NONE", "KAT_EMPTY"}:
            continue
        if action == "KAT_HOTKEY_TOGGLE":
            page.keys[address] = classic_hotkey_switch(record, state, store_image)
            continue
        if action in OBS_ACTIONS or action in CLASSIC_GAME_CAPTURE_STATES or action in CLASSIC_OBS_REPLACEMENTS:
            page.keys[address] = classic_obs_key(record, action, state, store_image)
            continue
        face, config = classic_state(record, state)
        title, image, style = classic_appearance(face, store_image)
        kind, value, settings = "unavailable", action, {}
        if action == "KAT_FOLDER":
            if len(profile.pages) >= 512:
                raise ValueError("The original Stream Deck layout contains too many folders")
            folder = Page(title or f"Folder at key {index + 1}", parent=page.id)
            profile.pages.append(folder)
            classic_pages(config, profile, folder, store_image, media, prefix="childMap_")
            kind, value = "page", folder.id
        elif action == "KAT_LINK_BUTTON" and page.parent:
            kind, value = "back", ""
        elif action == "KAT_HOTKEY":
            kind, value = "hotkey", classic_shortcut(config)
        elif action == CLASSIC_MACRO:
            title = title or CLASSIC_REPLACEMENTS[action][0]
            try:
                events = classic_macro(config)
            except ValueError:
                pass
            else:
                other = record.get(f"keyActionMap_{1 - state}")
                alternate = None
                if isinstance(other, dict) and EVENT_COUNT in other:
                    try:
                        alternate = classic_macro(other)
                    except ValueError:
                        pass
                settings = macro_settings(events, alternate, original_slot=state)
                kind, value = KEY_MACRO, ""
        elif action == CLASSIC_PASTE:
            message = config.get("msg", "")
            if isinstance(message, str) and "\x00" not in message:
                kind, value = "paste_text", message
            else:
                title = title or CLASSIC_REPLACEMENTS[action][0]
        elif action == CLASSIC_MONITOR:
            option = config.get("actionIdx", 0)
            if type(option) is int and 0 <= option < len(CLASSIC_MONITOR_KINDS):
                kind, value = CLASSIC_MONITOR_KINDS[option], ""
                if kind == "clock":
                    title = title or "Clock"
                    settings = {"clock_seconds": True}
            else:
                title = title or CLASSIC_REPLACEMENTS[action][0]
        elif action == CLASSIC_TIPEEE_ELEMENT:
            title = title or CLASSIC_REPLACEMENTS[action][0]
            for name in ("sceneId", "sourceId"):
                item_id = config.get(name)
                if type(item_id) is int and 0 <= item_id <= 0xffffffff:
                    settings[name] = item_id
        elif action in CLASSIC_REPLACEMENTS:
            option = config.get("actionIdx")
            if action == CLASSIC_FLASHBACK and type(option) is int and 0 <= option < len(CLASSIC_FLASHBACK_LENGTHS):
                settings = {"classic_flashback_seconds": CLASSIC_FLASHBACK_LENGTHS[option]}
            elif action == CLASSIC_SCENE and type(option) is int and 0 <= option < CLASSIC_SCENE_COUNT:
                settings = {CLASSIC_SCENE_NUMBER: option + 1}
                title = title or f"Scene {option + 1}"
            elif action in {CLASSIC_TWITCH_MESSAGE, CLASSIC_X_POST} and isinstance(config.get("msg"), str):
                settings = {"msg": config["msg"]}
            elif action == CLASSIC_TWITCH_SLOW:
                # The "off" face stores zero. Preserve the configured delay from the "on" face.
                _, enabled = classic_state(record, 0)
                seconds = enabled.get("slowSec")
                if type(seconds) is int and 0 <= seconds <= 0xffffffff:
                    settings = {"slowSec": seconds}
            title = title or CLASSIC_REPLACEMENTS[action][0]
        elif action == "KAT_EXE_APP_FILE":
            if target := elgato_open_target({"path": config.get("path")}):
                kind, settings = target
                value = ""
            elif not title:
                title = "Open"
        elif action == "KAT_OPEN_WEBSITE" and (website := elgato_website({"path": config.get("path")})):
            kind, value, settings = website
        elif action == "KAT_MULTIMEDIA" and type(config.get("actionIdx")) is int:
            kind, value = media.get(config["actionIdx"], (kind, value))
        if kind == "unavailable" and not title:
            title = action.removeprefix("KAT_").replace("_", " ").capitalize()
        binding = Binding(kind, title, value, image, settings, title_style=style)
        if action in CLASSIC_TWITCH_MODES:
            classic_alternate(binding, record, state, store_image, CLASSIC_REPLACEMENTS[action][0])
        page.keys[address] = binding


def read_classic_layout(path, store_image, media, *, name=None):
    with Path(path).open("rb") as source:
        data = source.read(MAX_LAYOUT_BYTES + 1)
    if len(data) > MAX_LAYOUT_BYTES:
        raise ValueError("The original Stream Deck layout exceeds 16 MB")
    layout = LayoutStream(data).layout()
    profile = Profile(name or Path(path).stem, source_model="20GAA9901")
    classic_pages(layout, profile, profile.page, store_image, media)
    return profile


def classic_macro_sources(path):
    """List usable saved macro events with their locations in an original layout."""
    profile = read_classic_layout(path, None, {})
    folders = {}
    for page in profile.pages:
        title = page.name if len(page.name) <= 32 else page.name[:31] + "…"
        folder = folders.get(page.parent, ()) + (title,)
        folders[page.id] = folder
        location = " › ".join(folder if len(folder) <= 3 else ("…", *folder[-3:]))
        macros = []
        for address, binding in page.keys.items():
            if binding.kind == KEY_MACRO:
                column, row = map(int, address.split(","))
                macros.append((row * KEY_COLUMNS + column + 1, binding))
        for number, binding in sorted(macros, key=lambda item: item[0]):
            lists, selected = saved_macro_lists(binding.settings)
            title = binding.title if len(binding.title) <= 40 else binding.title[:39] + "…"
            for slot, events in enumerate(lists):
                if events:
                    variant = f"List {slot + 1}" if len(lists) == 2 else "Saved list"
                    if len(lists) == 2 and slot == selected:
                        variant += " (selected)"
                    name = f"{location} · Key {number} · {title} · {variant}"
                    yield name, events
