"""Send shortcuts and mouse wheel events through the desktop input session."""

import ctypes
from collections import Counter
from contextlib import contextmanager

import gi

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib

from .foreground import watch_text_focus
from .key_macro import macro_events
from .portal_keyboard import PortalKeyboard
from .shortcuts import KEY_NAMES, MODIFIERS, PUNCTUATION
from .x11 import X11Session

MODIFIER_NAMES = {name.casefold(): name for name in MODIFIERS}
CAPTURE_MODIFIERS = {Gdk.keyval_from_name(symbol): name for name, symbol in MODIFIERS.items()
                     if name.startswith(("Left", "Right"))}
MODIFIER_KEYS = CAPTURE_MODIFIERS.keys() | {
    Gdk.KEY_Caps_Lock, Gdk.KEY_Num_Lock, Gdk.KEY_Scroll_Lock, Gdk.KEY_ISO_Level3_Shift, Gdk.KEY_Meta_L, Gdk.KEY_Meta_R,
}
CAPTURE_MASKS = (
    (Gdk.ModifierType.CONTROL_MASK, "Ctrl"), (Gdk.ModifierType.SHIFT_MASK, "Shift"),
    (Gdk.ModifierType.ALT_MASK, "Alt"), (Gdk.ModifierType.SUPER_MASK, "Super"),
)
TYPED_TEXT_LIMIT = 4096


def typing_symbols(content, send_enter=False):
    text = content.replace("\r\n", "\n").replace("\r", "\n")
    if not text:
        raise ValueError("Enter text to type")
    if len(text) > TYPED_TEXT_LIMIT:
        raise ValueError(f"Type text supports up to {TYPED_TEXT_LIMIT} characters per action")
    controls = {"\n": Gdk.KEY_Return, "\t": Gdk.KEY_Tab}
    if any(not char.isprintable() and char not in controls for char in text):
        raise ValueError("Type text supports printable characters, line breaks, and tabs")
    symbols = tuple(controls[char] if char in controls else Gdk.unicode_to_keyval(ord(char)) for char in text)
    return (*symbols, Gdk.KEY_Return) if send_enter else symbols


def parse(text):
    parts = [part.strip() for part in text.split("+")]
    if not parts or not all(parts):
        raise ValueError("Enter a shortcut such as Ctrl+Shift+S. Use plus for the + key.")
    # A final modifier alias means this shortcut is a chord of modifiers only.
    modifier_only = parts[-1].casefold() in MODIFIER_NAMES
    modifiers = []
    for modifier in parts if modifier_only else parts[:-1]:
        if modifier.casefold() not in MODIFIER_NAMES:
            raise ValueError(f"Unknown shortcut modifier {modifier}")
        modifiers.append(Gdk.keyval_from_name(MODIFIERS[MODIFIER_NAMES[modifier.casefold()]]))
    if len(set(modifiers)) != len(modifiers):
        raise ValueError("Enter each shortcut modifier once")
    if modifier_only:
        return tuple(modifiers)
    key = parts[-1]
    if len(key) == 1:
        key = PUNCTUATION.get(key, key.lower())
    else:
        key = KEY_NAMES.get(key.casefold(), key)
    symbol = Gdk.keyval_from_name(key)
    if symbol in {0, Gdk.KEY_VoidSymbol}:
        symbol = Gdk.keyval_from_name(key.capitalize())
    if symbol in {0, Gdk.KEY_VoidSymbol}:
        raise ValueError(f"Unknown shortcut key {key}")
    if symbol in MODIFIER_KEYS:
        raise ValueError("Use a modifier name such as LeftShift or RightCtrl")
    return (*modifiers, symbol)


def captured_shortcut(key, state):
    if key in MODIFIER_KEYS:
        return ""
    if key == Gdk.KEY_ISO_Left_Tab:
        key = Gdk.KEY_Tab
    name = Gdk.keyval_name(Gdk.keyval_to_lower(key))
    if not name or key == Gdk.KEY_VoidSymbol:
        return ""
    return "+".join((*(modifier for mask, modifier in CAPTURE_MASKS if state & mask), name))


def macro_keysyms(events):
    symbols = {}
    for name in dict.fromkeys(name for name, _ in events):
        symbol = Gdk.keyval_from_name(name)
        if symbol in {0, Gdk.KEY_VoidSymbol}:
            raise ValueError(f"Unknown macro key {name}")
        symbols[name] = symbol
    if len(set(symbols.values())) != len(symbols):
        raise ValueError("Two macro key names refer to the same key")
    return [(symbols[name], down) for name, down in events]


class XkbState(ctypes.Structure):
    # XkbStateRec from XKBstr.h.
    _fields_ = [
        ("group", ctypes.c_ubyte), ("locked_group", ctypes.c_ubyte),
        ("base_group", ctypes.c_ushort), ("latched_group", ctypes.c_ushort),
        ("modifiers", ctypes.c_ubyte), ("base_modifiers", ctypes.c_ubyte), ("latched_modifiers", ctypes.c_ubyte),
        ("locked_modifiers", ctypes.c_ubyte),
        ("lookup_state", ctypes.c_ubyte * 5), ("pointer_buttons", ctypes.c_ushort),
    ]


@contextmanager
def x11_input(display):
    try:
        x11 = ctypes.CDLL("libX11.so.6")
        xtest = ctypes.CDLL("libXtst.so.6")
    except OSError as error:
        raise ValueError("X11 input control requires the XTest library") from error
    pointer = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = pointer
    x11.XCloseDisplay.argtypes = [pointer]
    x11.XSync.argtypes = [pointer, ctypes.c_int]
    xtest.XTestQueryExtension.argtypes = [pointer, *([ctypes.POINTER(ctypes.c_int)] * 4)]
    connection = x11.XOpenDisplay(display.get_name().encode())
    if not connection:
        raise ValueError("Could not open the X11 display")
    try:
        version = [ctypes.c_int() for _ in range(4)]
        if not xtest.XTestQueryExtension(connection, *(ctypes.byref(value) for value in version)):
            raise ValueError("This X11 display does not provide XTest")
        yield x11, xtest, connection
    finally:
        x11.XSync(connection, 0)
        x11.XCloseDisplay(connection)


def x11_current_keys(x11, connection):
    pointer = ctypes.c_void_p
    x11.XQueryKeymap.argtypes = [pointer, ctypes.POINTER(ctypes.c_char)]
    x11.XkbGetState.argtypes = [pointer, ctypes.c_uint, ctypes.POINTER(XkbState)]
    x11.XkbKeysymToModifiers.argtypes = [pointer, ctypes.c_ulong]
    x11.XkbKeysymToModifiers.restype = ctypes.c_uint
    state = XkbState()
    if x11.XkbGetState(connection, 0x0100, ctypes.byref(state)):
        raise ValueError("Could not read the active X11 keyboard layout")
    level_three = x11.XkbKeysymToModifiers(connection, Gdk.KEY_ISO_Level3_Shift)
    held = ctypes.create_string_buffer(32)
    x11.XQueryKeymap(connection, held)
    return state, level_three, held.raw


def tap_x11_keys(xtest, connection, keys):
    xtest.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
    pressed = []
    try:
        for code in keys:
            if not xtest.XTestFakeKeyEvent(connection, code, 1, 0):
                raise ValueError("X11 could not send the key")
            pressed.append(code)
    finally:
        for code in reversed(pressed):
            xtest.XTestFakeKeyEvent(connection, code, 0, 0)


def send_x11(display, symbols, repeat):
    with x11_input(display) as (x11, xtest, connection):
        state, level_three, held = x11_current_keys(x11, connection)
        codes = x11_keycodes(display, symbols, state.group, state.locked_modifiers, level_three)
        if held[codes[-1] // 8] & (1 << (codes[-1] % 8)):
            raise ValueError("Release the shortcut key before triggering it again")
        keys = [code for code in codes if not held[code // 8] & (1 << (code % 8))]
        for _ in range(repeat):
            tap_x11_keys(xtest, connection, keys)


def type_x11(display, symbols):
    with x11_input(display) as (x11, xtest, connection):
        state, level_three, held = x11_current_keys(x11, connection)
        if any(held) or state.base_modifiers or state.latched_modifiers:
            raise ValueError("Release the keyboard keys before typing text")
        # Resolve the full text before sending any portion of it.
        keys = {symbol: x11_keycodes(display, (symbol,), state.group, state.locked_modifiers, level_three,
                                    typing=True) for symbol in dict.fromkeys(symbols)}
        for symbol in symbols:
            tap_x11_keys(xtest, connection, keys[symbol])


def x11_macro_key_events(events, codes, held):
    def held_before_macro(code):
        return held[code // 8] & (1 << (code % 8))

    if any(held_before_macro(keys[-1]) for keys in codes.values()):
        raise ValueError("Release the keys used by this macro before running it")
    # A modifier can be held by the macro itself or needed to produce one or more symbols.
    owners = Counter()
    active = {}
    planned = []
    for symbol, down in events:
        keys = codes[symbol]
        main = keys[-1]
        if down:
            if main in active:
                if active[main] != symbol:
                    raise ValueError("Two simultaneous macro keys share a keycode in the active X11 keyboard layout")
                planned.append((main, True))
                continue
            active[main] = symbol
            for code in keys:
                if owners[code] == 0 and not held_before_macro(code):
                    planned.append((code, True))
                owners[code] += 1
        else:
            del active[main]
            for code in reversed(keys):
                owners[code] -= 1
                if owners[code] == 0 and not held_before_macro(code):
                    planned.append((code, False))
    return planned


def send_macro_x11(display, events):
    with x11_input(display) as (x11, xtest, connection):
        state, level_three, held = x11_current_keys(x11, connection)
        codes = {symbol: x11_keycodes(display, (symbol,), state.group, state.locked_modifiers, level_three)
                 for symbol in dict.fromkeys(symbol for symbol, _ in events)}
        planned = x11_macro_key_events(events, codes, held)
        pressed = {}
        send_key = xtest.XTestFakeKeyEvent
        send_key.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        try:
            for code, down in planned:
                if not send_key(connection, code, down, 0):
                    raise ValueError("X11 could not send the keyboard macro")
                if down:
                    pressed[code] = None
                else:
                    pressed.pop(code)
        finally:
            for code in reversed(pressed):
                send_key(connection, code, 0, 0)


def scroll_x11(display, axis, steps):
    with x11_input(display) as (_x11, xtest, connection):
        send_button = xtest.XTestFakeButtonEvent
        send_button.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        button = 4 + 2 * axis + (steps > 0)
        for _ in range(abs(steps)):
            if not send_button(connection, button, 1, 0) or not send_button(connection, button, 0, 0):
                raise ValueError("X11 could not send the mouse wheel event")


def x11_keycodes(display, symbols, group, locked, level_three, *, typing=False):
    shift = int(Gdk.ModifierType.SHIFT_MASK)
    ordinary = [(0, ()), (shift, (Gdk.KEY_Shift_L,))]
    levels = ordinary
    if level_three:
        altgr = Gdk.KEY_ISO_Level3_Shift
        levels = ordinary + [(level_three, (altgr,)), (shift | level_three, (Gdk.KEY_Shift_L, altgr))]
    # Keep Num Lock in layout lookups without changing the shortcut's physical key under Caps Lock.
    if not typing:
        locked &= ~int(Gdk.ModifierType.LOCK_MASK)

    def resolve(symbol, options):
        found, keys = display.map_keyval(symbol)
        for mask, implicit in options:
            state = Gdk.ModifierType(locked | mask)
            for key in keys if found else ():
                success, translated, *_ = display.translate_key(key.keycode, state, group)
                if success and translated == symbol:
                    return key.keycode, implicit
        raise ValueError(f"{Gdk.keyval_name(symbol)} is unavailable in the active X11 keyboard layout")

    modifiers = symbols[:-1]
    codes = [resolve(symbol, ordinary)[0] for symbol in modifiers]
    main, implicit = resolve(symbols[-1], levels)
    for symbol in implicit:
        if symbol != Gdk.KEY_Shift_L or not {Gdk.KEY_Shift_L, Gdk.KEY_Shift_R}.intersection(modifiers):
            codes.append(resolve(symbol, ordinary)[0])
    return [*dict.fromkeys(codes), main]


class Keyboard:
    def __init__(self, display, status):
        self.display = display
        self.wayland = "wayland" in type(display).__name__.casefold()
        self.status = status
        self.portal = PortalKeyboard(self.portal_status) if self.wayland else None
        self.focus_session = None
        self.wayland_focus = None
        self.focused_window = None
        self.focus_revision = 0

    def portal_status(self, message):
        self.status(message)
        if self.portal.enabled and self.wayland_focus is None:
            try:
                self.wayland_focus = watch_text_focus(self.display, self.text_focus_changed)
            except (OSError, GLib.Error):
                self.text_focus_changed(None)
        elif not self.portal.enabled and self.wayland_focus is not None:
            self.wayland_focus.close()
            self.wayland_focus = None
            self.text_focus_changed(None)

    def text_focus_changed(self, window_id):
        if self.focused_window != window_id:
            self.focused_window = window_id
            self.focus_revision += 1

    def send(self, value, direction):
        symbols = parse(value)
        repeat = max(1, abs(direction))
        if self.portal is not None:
            return self.portal.send(symbols, repeat)
        if "x11" not in type(self.display).__name__.casefold():
            raise ValueError("Keyboard shortcuts require an X11 or Wayland display")
        send_x11(self.display, symbols, repeat)
        return None

    def send_macro(self, settings, *, available=None):
        stored = macro_events(settings)
        if not stored:
            raise ValueError("Record keys before running this keyboard macro")
        events = macro_keysyms(stored)
        if available is not None and not available():
            raise ValueError("The source control is no longer available for the keyboard macro")
        if self.portal is not None:
            return self.portal.send_macro(events, available=available)
        if "x11" not in type(self.display).__name__.casefold():
            raise ValueError("Keyboard macros require an X11 or Wayland display")
        send_macro_x11(self.display, events)
        return None

    def close(self):
        if self.portal is not None:
            self.portal.disable()
        if self.focus_session is not None:
            self.focus_session.close()
            self.focus_session = None

    def text_target(self):
        if self.portal is not None:
            window = self.focused_window
            if window == "":
                raise ValueError("Focus the destination window before sending text")
            revision = self.focus_revision
            return (lambda: self.focus_revision == revision) if window is not None else None
        if self.focus_session is None:
            self.focus_session = X11Session(self.display.get_name())
        session = self.focus_session
        window = session.input_focus()
        if window in {0, 1, session.root}:
            raise ValueError("Focus the destination window before pasting text")
        return lambda: self.focus_session is session and session.input_focus() == window

    def type_text(self, text, send_enter=False, *, available=None):
        symbols = typing_symbols(text, send_enter)
        if available is not None and not available():
            raise ValueError("The source control is no longer available for typing")
        if self.portal is not None:
            return self.portal.type_text(symbols, available=available, target_focused=self.text_target())
        if "x11" not in type(self.display).__name__.casefold():
            raise ValueError("Typing requires an X11 or Wayland display")
        type_x11(self.display, symbols)
        return None

    def release_keys(self):
        if self.portal is not None:
            self.portal.release_keys()

    def scroll(self, axis, steps):
        if self.portal is not None:
            return self.portal.scroll(axis, steps)
        if "x11" not in type(self.display).__name__.casefold():
            raise ValueError("Mouse wheel control requires an X11 or Wayland display")
        scroll_x11(self.display, axis, steps)
        return None
