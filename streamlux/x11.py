"""Read window properties and send requests to an X11 window manager."""

import ctypes
import sys


class XcbScreenIterator(ctypes.Structure):
    _fields_ = [("screen", ctypes.POINTER(ctypes.c_uint32)), ("remaining", ctypes.c_int), ("index", ctypes.c_int)]


class XcbCookie(ctypes.Structure):
    _fields_ = [("sequence", ctypes.c_uint)]


class XcbAtomReply(ctypes.Structure):
    _fields_ = [("header", ctypes.c_uint32 * 2), ("atom", ctypes.c_uint32)]


class XcbPropertyReply(ctypes.Structure):
    _fields_ = [("response", ctypes.c_uint8), ("format", ctypes.c_uint8), ("sequence", ctypes.c_uint16),
                ("length", ctypes.c_uint32), ("type", ctypes.c_uint32)]


class XcbGeometryReply(ctypes.Structure):
    _fields_ = [("header", ctypes.c_uint32 * 2), ("root", ctypes.c_uint32),
                ("x", ctypes.c_int16), ("y", ctypes.c_int16),
                ("width", ctypes.c_uint16), ("height", ctypes.c_uint16)]


class XcbTranslateReply(ctypes.Structure):
    _fields_ = [("header", ctypes.c_uint32 * 2), ("child", ctypes.c_uint32),
                ("x", ctypes.c_int16), ("y", ctypes.c_int16)]


class XcbClientMessage(ctypes.Structure):
    _fields_ = [("event", ctypes.c_uint8), ("format", ctypes.c_uint8), ("sequence", ctypes.c_uint16),
                ("window", ctypes.c_uint32), ("type", ctypes.c_uint32), ("data", ctypes.c_uint32 * 5)]


class XcbFocusReply(ctypes.Structure):
    _fields_ = [("response", ctypes.c_uint8), ("revert_to", ctypes.c_uint8), ("sequence", ctypes.c_uint16),
                ("length", ctypes.c_uint32), ("focus", ctypes.c_uint32)]


class XcbPointerReply(ctypes.Structure):
    _fields_ = [("response", ctypes.c_uint8), ("same_screen", ctypes.c_uint8), ("sequence", ctypes.c_uint16),
                ("length", ctypes.c_uint32), ("root", ctypes.c_uint32), ("child", ctypes.c_uint32),
                ("root_x", ctypes.c_int16), ("root_y", ctypes.c_int16)]


class X11Session:
    def __init__(self, display):
        xcb = self.xcb = ctypes.CDLL("libxcb.so.1")
        self.free = ctypes.CDLL(None).free
        self.free.argtypes = [ctypes.c_void_p]
        self.free.restype = None
        pointer, integer = ctypes.c_void_p, ctypes.c_uint32
        for name, result, arguments in (
            ("connect", pointer, (ctypes.c_char_p, ctypes.POINTER(ctypes.c_int))),
            ("disconnect", None, (pointer,)),
            ("connection_has_error", ctypes.c_int, (pointer,)),
            ("get_setup", pointer, (pointer,)),
            ("setup_roots_iterator", XcbScreenIterator, (pointer,)),
            ("screen_next", None, (ctypes.POINTER(XcbScreenIterator),)),
            ("intern_atom", XcbCookie, (pointer, ctypes.c_uint8, ctypes.c_uint16, ctypes.c_char_p)),
            ("intern_atom_reply", ctypes.POINTER(XcbAtomReply), (pointer, XcbCookie, pointer)),
            ("get_property", XcbCookie, (pointer, ctypes.c_uint8, integer, integer, integer, integer, integer)),
            ("get_property_reply", ctypes.POINTER(XcbPropertyReply), (pointer, XcbCookie, pointer)),
            ("get_property_value", pointer, (ctypes.POINTER(XcbPropertyReply),)),
            ("get_property_value_length", ctypes.c_int, (ctypes.POINTER(XcbPropertyReply),)),
            ("get_geometry", XcbCookie, (pointer, integer)),
            ("get_geometry_reply", ctypes.POINTER(XcbGeometryReply), (pointer, XcbCookie, pointer)),
            ("translate_coordinates", XcbCookie, (pointer, integer, integer, ctypes.c_int16, ctypes.c_int16)),
            ("translate_coordinates_reply", ctypes.POINTER(XcbTranslateReply), (pointer, XcbCookie, pointer)),
            ("configure_window", XcbCookie, (pointer, integer, ctypes.c_uint16, pointer)),
            ("send_event", XcbCookie, (pointer, ctypes.c_uint8, integer, integer, pointer)),
            ("change_property", XcbCookie, (pointer, ctypes.c_uint8, integer, integer, integer,
                                            ctypes.c_uint8, integer, pointer)),
            ("get_input_focus", XcbCookie, (pointer,)),
            ("get_input_focus_reply", ctypes.POINTER(XcbFocusReply), (pointer, XcbCookie, pointer)),
            ("query_pointer", XcbCookie, (pointer, integer)),
            ("query_pointer_reply", ctypes.POINTER(XcbPointerReply), (pointer, XcbCookie, pointer)),
        ):
            function = getattr(xcb, "xcb_" + name)
            function.restype = result
            function.argtypes = arguments
        screen = ctypes.c_int()
        self.connection = xcb.xcb_connect(display.encode(), ctypes.byref(screen))
        if xcb.xcb_connection_has_error(self.connection):
            xcb.xcb_disconnect(self.connection)
            raise OSError("Could not observe the X11 display")
        roots = xcb.xcb_setup_roots_iterator(xcb.xcb_get_setup(self.connection))
        for _ in range(screen.value):
            xcb.xcb_screen_next(ctypes.byref(roots))
        self.root = roots.screen[0]
        self.atoms = {}

    def atom(self, name):
        if name in self.atoms:
            return self.atoms[name]
        code = name.encode()
        cookie = self.xcb.xcb_intern_atom(self.connection, False, len(code), code)
        reply = self.xcb.xcb_intern_atom_reply(self.connection, cookie, None)
        try:
            atom = reply.contents.atom if reply else 0
            self.atoms[name] = atom
            return atom
        finally:
            self.free(reply)

    def property(self, window, name, size, *, length=256):
        atom = self.atom(name)
        if not atom:
            return b""
        xcb = self.xcb
        cookie = xcb.xcb_get_property(self.connection, False, window, atom, 0, 0, length)
        reply = xcb.xcb_get_property_reply(self.connection, cookie, None)
        try:
            if not reply or reply.contents.format != size:
                return b""
            return ctypes.string_at(xcb.xcb_get_property_value(reply), xcb.xcb_get_property_value_length(reply))
        finally:
            self.free(reply)

    def active_window(self):
        data = self.property(self.root, "_NET_ACTIVE_WINDOW", 32)
        return int.from_bytes(data[:4], byteorder=sys.byteorder)

    def values(self, window, name, *, length=256):
        return tuple(memoryview(self.property(window, name, 32, length=length)).cast("I"))

    def window_identity(self, window):
        desktop = (self.property(window, "_GTK_APPLICATION_ID", 8)
                   or self.property(window, "_KDE_NET_WM_DESKTOP_FILE", 8))
        classes = self.property(window, "WM_CLASS", 8).split(b"\0")
        window_class = classes[1] if len(classes) > 1 else classes[0]
        return desktop.rstrip(b"\0").decode(errors="replace"), window_class.decode(errors="replace")

    def set_values(self, window, name, kind, values):
        data = (ctypes.c_uint32 * len(values))(*values)
        self.xcb.xcb_change_property(self.connection, 0, window, self.atom(name), self.atom(kind), 32,
                                     len(values), data)

    def input_focus(self):
        cookie = self.xcb.xcb_get_input_focus(self.connection)
        reply = self.xcb.xcb_get_input_focus_reply(self.connection, cookie, None)
        try:
            return reply.contents.focus if reply else 0
        finally:
            self.free(reply)

    def pointer_position(self):
        cookie = self.xcb.xcb_query_pointer(self.connection, self.root)
        reply = self.xcb.xcb_query_pointer_reply(self.connection, cookie, None)
        try:
            if reply and reply.contents.same_screen:
                return reply.contents.root_x, reply.contents.root_y
            return None
        finally:
            self.free(reply)

    def prevent_input_focus(self, window):
        # ICCCM No Input. Keep the existing group and other window hints.
        hints = list(self.values(window, "WM_HINTS"))
        hints.extend([0] * max(0, 9 - len(hints)))
        hints[0] |= 1  # InputHint
        hints[1] = 0
        self.set_values(window, "WM_HINTS", "WM_HINTS", hints)
        take_focus = self.atom("WM_TAKE_FOCUS")
        others = [atom for atom in self.values(window, "WM_PROTOCOLS") if atom != take_focus]
        self.set_values(window, "WM_PROTOCOLS", "ATOM", others)
        self.flush()
    def window_center(self, window):
        xcb, connection = self.xcb, self.connection
        cookie = xcb.xcb_get_geometry(connection, window)
        geometry = xcb.xcb_get_geometry_reply(connection, cookie, None)
        try:
            if not geometry:
                raise ValueError("The focused X11 window has closed")
            size = geometry.contents
            cookie = xcb.xcb_translate_coordinates(connection, window, self.root, size.width // 2, size.height // 2)
        finally:
            self.free(geometry)
        coordinates = xcb.xcb_translate_coordinates_reply(connection, cookie, None)
        try:
            if not coordinates:
                raise ValueError("Could not locate the focused X11 window")
            return coordinates.contents.x, coordinates.contents.y
        finally:
            self.free(coordinates)

    def send(self, window, name, *data):
        atom = self.atom(name)
        event = XcbClientMessage(33, 32, 0, window, atom, (ctypes.c_uint32 * 5)(*data))
        # EWMH requests go to the root window's redirect and notification listeners.
        self.xcb.xcb_send_event(self.connection, False, self.root, (1 << 19) | (1 << 20), ctypes.byref(event))

    def move_window(self, window, x, y):
        if self.atom("_NET_MOVERESIZE_WINDOW") in self.values(self.root, "_NET_SUPPORTED"):
            # Move the northwest frame corner and leave the size to the client.
            self.send(window, "_NET_MOVERESIZE_WINDOW", 0x1301, x, y, 0, 0)
        else:
            coords = (ctypes.c_int32 * 2)(x, y)
            self.xcb.xcb_configure_window(self.connection, window, 3, coords)
        self.flush()

    def flush(self):
        # A reply ensures the server consumed queued messages before the short-lived connection closes.
        self.property(self.root, "_NET_SUPPORTED", 32)
        if self.xcb.xcb_connection_has_error(self.connection):
            raise OSError("Could not send the placement request to the X11 window manager")

    def close(self):
        self.xcb.xcb_disconnect(self.connection)
