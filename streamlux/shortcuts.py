"""Names and Elgato profile mappings for keyboard shortcuts."""

ELGATO_HOTKEY = "com.elgato.streamdeck.system.hotkey"
ELGATO_HOTKEY_SWITCH = "com.elgato.streamdeck.system.hotkeyswitch"
ELGATO_UNASSIGNED_HOTKEY = {
    "KeyCmd": False, "KeyCtrl": False, "KeyModifiers": 0, "KeyOption": False,
    "KeyShift": False, "NativeCode": 146, "QTKeyCode": 0x1FFFFFF, "VKeyCode": -1,
}
ELGATO_SIDED_MODIFIERS = 0x10000
ELGATO_LEGACY_MODIFIERS = (
    (1, "KeyShift", "Shift"), (2, "KeyCtrl", "Ctrl"), (4, "KeyOption", "Alt"), (8, "KeyCmd", "Super"),
)
MODIFIERS = {
    "Ctrl": "Control_L", "Shift": "Shift_L", "Alt": "Alt_L", "Super": "Super_L",
    "LeftCtrl": "Control_L", "LeftShift": "Shift_L", "LeftAlt": "Alt_L", "LeftSuper": "Super_L",
    "RightCtrl": "Control_R", "RightShift": "Shift_R", "RightAlt": "Alt_R", "RightSuper": "Super_R",
}
KEY_NAMES = {
    "enter": "Return", "esc": "Escape", "backspace": "BackSpace", "space": "space",
    "pageup": "Page_Up", "pagedown": "Page_Down",
    "printscreen": "Print", "quoteleft": "grave", "bracketleft": "bracketleft", "bracketright": "bracketright",
    "minus": "minus", "equal": "equal", "comma": "comma", "period": "period", "slash": "slash",
    "semicolon": "semicolon", "apostrophe": "apostrophe", "backslash": "backslash", "section": "section",
    "sleep": "Sleep",
}
PUNCTUATION = {
    " ": "space", "!": "exclam", '"': "quotedbl", "#": "numbersign", "$": "dollar", "%": "percent",
    "&": "ampersand", "'": "apostrophe", "(": "parenleft", ")": "parenright", "*": "asterisk", "+": "plus",
    ",": "comma", "-": "minus", ".": "period", "/": "slash", ":": "colon", ";": "semicolon", "<": "less",
    "=": "equal", ">": "greater", "?": "question", "@": "at", "[": "bracketleft", "\\": "backslash",
    "]": "bracketright", "^": "asciicircum", "_": "underscore", "`": "grave", "{": "braceleft",
    "|": "bar", "}": "braceright", "~": "asciitilde",
}
QT_NAMES = {
    0x01000000: "Escape", 0x01000001: "Tab", 0x01000003: "BackSpace", 0x01000004: "Return",
    0x01000005: "KP_Enter", 0x01000006: "Insert", 0x01000007: "Delete", 0x01000008: "Pause",
    0x01000009: "Print", 0x01000010: "Home", 0x01000011: "End",
    0x01000012: "Left", 0x01000013: "Up", 0x01000014: "Right", 0x01000015: "Down",
    0x01000016: "Page_Up", 0x01000017: "Page_Down", 0x01000055: "Menu",
}
KEYPAD_NAMES = {"+": "KP_Add", "-": "KP_Subtract", "*": "KP_Multiply", "/": "KP_Divide",
                ".": "KP_Decimal", ",": "KP_Separator", "=": "KP_Equal"}
# Qt key, Windows virtual-key code, and legacy flags without the four modifier bits.
# These combinations occur in Elgato's Windows default profiles.
LEGACY_WINDOWS_PUNCTUATION = {
    (ord("="), 0xBB, 0x80000000),
    (ord(","), 0xBC, 0x80000000),
    (ord("."), 0xBE, 0x80000000),
    (ord("/"), 0x6F, 0x24000),
}
ELGATO_MODIFIERS = {
    "Ctrl": "Ctrl", "Shift": "Shift", "Opt": "Alt", "Alt": "Alt", "Win": "Super", "Cmd": "Super",
}
ELGATO_MODIFIERS |= {
    prefix + source: side + target
    for prefix, side in (("L", "Left"), ("R", "Right"))
    for source, target in ELGATO_MODIFIERS.items()
}


def elgato_unassigned_hotkey(slot):
    return (isinstance(slot, dict)
            and {"QTKeyCode", "VKeyCode"} <= slot.keys() <= ELGATO_UNASSIGNED_HOTKEY.keys()
            and all(type(value) is type(ELGATO_UNASSIGNED_HOTKEY[key]) and value == ELGATO_UNASSIGNED_HOTKEY[key]
                    for key, value in slot.items()))


def elgato_shortcut(settings, mode, *, dial=False):
    """Translate a named slot or a slot from an older profile manifest."""
    if mode in settings:
        named = settings[mode]
        if not isinstance(named, dict):
            return ""
        labels = named.get("modifiers", [])
        if not isinstance(labels, list) or not all(isinstance(item, str) and item in ELGATO_MODIFIERS
                                                   for item in labels):
            return ""
        modifiers = [ELGATO_MODIFIERS[item] for item in labels]
        if "key" not in named:
            return "+".join(modifiers)
        key = named["key"]
        if not isinstance(key, str):
            return ""
        if key == "Enter":
            key = "KP_Enter"
        elif key.startswith("Numpad"):
            part = key.removeprefix("Numpad")
            named_pad = {"Minus": "KP_Subtract", "Plus": "KP_Add", "Equal": "KP_Equal", "Period": "KP_Decimal",
                         "Slash": "KP_Divide", "Asterisk": "KP_Multiply", "Clear": "KP_Begin"}
            key = f"KP_{part}" if len(part) == 1 and part.isdigit() else named_pad.get(part, "")
        elif len(key) == 1:
            key = PUNCTUATION.get(key, key.lower())
        else:
            key = KEY_NAMES.get(key.casefold(), key)
        return "+".join((*modifiers, key)) if key else ""

    slots = settings.get("Hotkeys")
    if not isinstance(slots, list):
        return ""
    # Encoder presses follow the two rotation slots in the legacy array.
    index = {"press": 2 if dial else 0, "rotate_left": 0, "rotate_right": 1, "state1": 0, "state2": 1}[mode]
    if index >= len(slots) or not isinstance(slots[index], dict):
        return ""
    slot = slots[index]
    code = slot.get("QTKeyCode")
    flags = slot.get("KeyModifiers", 0)
    if type(code) is not int or type(flags) is not int:
        return ""
    sided = bool(flags & ELGATO_SIDED_MODIFIERS)
    modifier_mask = 0xfff | ELGATO_SIDED_MODIFIERS if sided else 0xf
    key_flags = flags & ~modifier_mask
    if key_flags not in {0, 0x4000}:
        native = slot.get("NativeCode")
        if (type(native) is not int or slot.get("VKeyCode") != -1
                or (code, native, key_flags) not in LEGACY_WINDOWS_PUNCTUATION):
            return ""
    if sided:
        modifiers = [side + label for side, shift in (("Left", 4), ("Right", 8))
                     for bit, _, label in ELGATO_LEGACY_MODIFIERS if flags & (bit << shift)]
    else:
        modifiers = [label for bit, field, label in ELGATO_LEGACY_MODIFIERS
                     if flags & bit or slot.get(field) is True]
    if code == ELGATO_UNASSIGNED_HOTKEY["QTKeyCode"] and slot.get("VKeyCode", -1) == -1:
        return "+".join(modifiers)
    key = QT_NAMES.get(code)
    if 0x01000030 <= code <= 0x01000047:
        key = f"F{code - 0x0100002f}"
    if 32 <= code < 127:
        character = chr(code)
        if flags & 0x4000:
            key = f"KP_{character}" if character.isdigit() else KEYPAD_NAMES.get(character)
        else:
            key = PUNCTUATION.get(character, character.lower())
    return "+".join((*modifiers, key)) if key else ""


def elgato_switch_shortcuts(settings):
    return elgato_shortcut(settings, "state1"), elgato_shortcut(settings, "state2")
