"""Keyboard macro settings and translation of original Windows key records."""

import re

from .shortcuts import PUNCTUATION, QT_NAMES, WINDOWS_LEGACY_KEY_FLAGS, WINDOWS_SPECIAL_KEYS

KEY_MACRO = "key_macro"
CLASSIC_MACRO = "KAT_MACROKEY"
# An original action map can contain up to 1024 fields, including its event count.
MAX_MACRO_EVENTS = 1023
EVENT_COUNT = "MarcoKeyItemCnt"
ALTERNATE_EVENTS = "macro_alternate_events"
ORIGINAL_SLOT = "macro_original_slot"
WINDOWS_KEYS = {virtual: name for name, (_, virtual, _) in WINDOWS_SPECIAL_KEYS.items()} | {
    virtual: PUNCTUATION[chr(code)] for (code, _), virtual in WINDOWS_LEGACY_KEY_FLAGS.items()
    if code < 128 and chr(code) in PUNCTUATION
} | {
    0x10: "Shift_L", 0x11: "Control_L", 0x12: "Alt_L", 0x14: "Caps_Lock",
    0x5B: "Super_L", 0x5C: "Super_R",
    0x6A: "KP_Multiply", 0x6B: "KP_Add", 0x6C: "KP_Separator", 0x6D: "KP_Subtract",
    0x6E: "KP_Decimal", 0x6F: "KP_Divide",
    0x90: "Num_Lock", 0x91: "Scroll_Lock",
    0xA0: "Shift_L", 0xA1: "Shift_R", 0xA2: "Control_L", 0xA3: "Control_R", 0xA4: "Alt_L", 0xA5: "Alt_R",
} | {0x60 + digit: f"KP_{digit}" for digit in range(10)} | {
    0x70 + index: f"F{index + 1}" for index in range(24)
} | {key: chr(key).lower() for key in (*range(0x30, 0x3A), *range(0x41, 0x5B))}


def macro_events(settings, field="macro_events"):
    events = settings.get(field, [])
    if not isinstance(events, list) or len(events) > MAX_MACRO_EVENTS:
        raise ValueError(f"A keyboard macro can contain up to {MAX_MACRO_EVENTS} key events")
    pressed = set()
    for event in events:
        if not isinstance(event, list) or len(event) != 2:
            raise ValueError("A keyboard macro has an invalid event")
        name, down = event
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_]{1,48}", name) or type(down) is not bool:
            raise ValueError("A keyboard macro has an invalid key or event type")
        if down:
            pressed.add(name)
        elif name not in pressed:
            raise ValueError(f"The keyboard macro releases {name} before pressing it")
        else:
            pressed.remove(name)
    if pressed:
        raise ValueError("Every pressed macro key needs a release")
    return events


def macro_settings(events, alternate=None, *, original_slot=0):
    settings = {"macro_events": events}
    if alternate is not None:
        settings.update({ALTERNATE_EVENTS: alternate, ORIGINAL_SLOT: original_slot})
    return settings


def saved_macro_lists(settings):
    try:
        events = macro_events(settings)
    except ValueError:
        events = []
    slot = settings.get(ORIGINAL_SLOT)
    if type(slot) is int and slot in (0, 1) and ALTERNATE_EVENTS in settings:
        try:
            alternate = macro_events(settings, ALTERNATE_EVENTS)
        except ValueError:
            pass
        else:
            return ([events, alternate] if slot == 0 else [alternate, events]), slot
    return [events], 0


def classic_macro(settings):
    count = settings.get(EVENT_COUNT, 0)
    if type(count) is not int or not 0 <= count <= MAX_MACRO_EVENTS:
        raise ValueError("The original macro has an invalid event count")
    events = []
    for index in range(count):
        item = settings.get(f"MarcoKeyItem_{index}")
        if not isinstance(item, dict):
            raise ValueError("The original macro has a missing key event")
        virtual = item.get("nativeKeyCode")
        if type(virtual) is not int or not 1 <= virtual <= 255:
            raise ValueError("The original macro has an invalid Windows key code")
        name = WINDOWS_KEYS.get(virtual)
        qt_key = item.get("qtKeyCode")
        if name is None and type(qt_key) is int:
            name = QT_NAMES.get(qt_key)
            if name is None and 32 <= qt_key < 127:
                name = PUNCTUATION.get(chr(qt_key), chr(qt_key).lower())
        events.append([name, item.get("isPress")])
    return macro_events(macro_settings(events))
