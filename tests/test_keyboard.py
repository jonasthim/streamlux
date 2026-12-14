import unittest

from streamlux.keyboard import Gdk, captured_shortcut, parse, typing_symbols, x11_macro_key_events
from streamlux.model import Binding
from streamlux.portal_keyboard import (
    DESKTOP,
    DESTINATION,
    REMOTE,
    REQUEST,
    SESSION,
    Gio,
    GLib,
    PortalKeyboard,
)
from streamlux.scroll import wheel_event

INTERFACES = Gio.DBusNodeInfo.new_for_xml(f"""<node>
  <interface name="{REMOTE}">
    <method name="CreateSession"><arg type="a{{sv}}" direction="in"/><arg type="o" direction="out"/></method>
    <method name="SelectDevices">
      <arg type="o" direction="in"/><arg type="a{{sv}}" direction="in"/><arg type="o" direction="out"/>
    </method>
    <method name="Start">
      <arg type="o" direction="in"/><arg type="s" direction="in"/>
      <arg type="a{{sv}}" direction="in"/><arg type="o" direction="out"/>
    </method>
    <method name="NotifyKeyboardKeysym">
      <arg type="o" direction="in"/><arg type="a{{sv}}" direction="in"/>
      <arg type="i" direction="in"/><arg type="u" direction="in"/>
    </method>
    <method name="NotifyPointerAxisDiscrete">
      <arg type="o" direction="in"/><arg type="a{{sv}}" direction="in"/>
      <arg type="u" direction="in"/><arg type="i" direction="in"/>
    </method>
  </interface>
</node>""")


class KeyboardTest(unittest.TestCase):
    def test_typing_translates_printable_symbols_and_line_breaks(self):
        self.assertEqual(typing_symbols("Ab@å\r\n\t", True),
                         (Gdk.KEY_A, Gdk.KEY_b, Gdk.KEY_at, Gdk.KEY_aring, Gdk.KEY_Return, Gdk.KEY_Tab, Gdk.KEY_Return))
        with self.assertRaisesRegex(ValueError, "printable characters"):
            typing_symbols("ab\x1b")

    def test_mouse_wheel_counts_detents_and_validates_settings(self):
        self.assertEqual(wheel_event(Binding("scroll", value="up"), -3), (0, -3))
        self.assertEqual(wheel_event(Binding("scroll", value="right", settings={"wheel_steps": 2}), 3), (1, 6))
        for value in (0, 21, True, "2"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "wheel steps"):
                wheel_event(Binding("scroll", value="right", settings={"wheel_steps": value}), 1)

    def test_validate_and_capture_shortcut(self):
        state = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
        self.assertEqual(captured_shortcut(Gdk.KEY_S, state), "Ctrl+Shift+s")
        self.assertEqual(captured_shortcut(Gdk.KEY_Shift_L, state), "")
        self.assertEqual(parse("Ctrl+Shift+S"), (Gdk.KEY_Control_L, Gdk.KEY_Shift_L, Gdk.KEY_s))
        self.assertEqual(parse("RightAlt+plus"), (Gdk.KEY_Alt_R, Gdk.KEY_plus))
        self.assertEqual(parse("PageDown"), (Gdk.KEY_Page_Down,))
        self.assertEqual(parse("RightCtrl"), (Gdk.KEY_Control_R,))
        self.assertEqual(parse("Ctrl+RightShift"), (Gdk.KEY_Control_L, Gdk.KEY_Shift_R))
        for value in ("", "Ctrl++", "Caps+S", "Ctrl+LeftCtrl+S", "Ctrl+LeftCtrl", "Ctrl+Shift_L", "Ctrl+unknown"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse(value)

    def test_x11_macro_adds_and_releases_only_required_layout_modifiers(self):
        shift, digit = 50, 10
        codes = {Gdk.KEY_1: [digit], Gdk.KEY_exclam: [shift, digit]}
        events = [(Gdk.KEY_1, True), (Gdk.KEY_1, False), (Gdk.KEY_exclam, True), (Gdk.KEY_exclam, False)]
        self.assertEqual(x11_macro_key_events(events, codes, bytes(32)), [
            (digit, True), (digit, False), (shift, True), (digit, True), (digit, False), (shift, False),
        ])
        explicit = {**codes, Gdk.KEY_Shift_L: [shift], Gdk.KEY_quotedbl: [shift, 11]}
        chord = [(Gdk.KEY_Shift_L, True), (Gdk.KEY_exclam, True), (Gdk.KEY_quotedbl, True),
                 (Gdk.KEY_Shift_L, False), (Gdk.KEY_exclam, False), (Gdk.KEY_quotedbl, False)]
        self.assertEqual(x11_macro_key_events(chord, explicit, bytes(32)), [
            (shift, True), (digit, True), (11, True), (digit, False), (11, False), (shift, False),
        ])
        held = bytearray(32)
        held[shift // 8] = 1 << (shift % 8)
        self.assertEqual(x11_macro_key_events(events[-2:], {Gdk.KEY_exclam: codes[Gdk.KEY_exclam]}, held),
                         [(digit, True), (digit, False)])
        held[digit // 8] |= 1 << (digit % 8)
        with self.assertRaisesRegex(ValueError, "Release the keys"):
            x11_macro_key_events(events, codes, held)
        with self.assertRaisesRegex(ValueError, "simultaneous macro keys"):
            x11_macro_key_events([events[0], events[2], events[3], events[1]], codes, bytes(32))

    def test_portal_requests_permission_and_releases_keys_in_order(self):
        test_bus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
        test_bus.up()
        self.addCleanup(test_bus.down)
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        service = Gio.DBusConnection.new_for_address_sync(test_bus.get_bus_address(), flags)
        client = Gio.DBusConnection.new_for_address_sync(test_bus.get_bus_address(), flags)
        self.addCleanup(service.close_sync)
        self.addCleanup(client.close_sync)
        service.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                          "RequestName", GLib.Variant("(su)", (DESTINATION, 0)), None,
                          Gio.DBusCallFlags.NONE, 1000)
        session = DESKTOP + "/session/test/test"
        statuses, received, errors = [], [], []
        loop = GLib.MainLoop()
        portal = PortalKeyboard(statuses.append, connection=client)
        grant = 0
        cancel_on_key = []

        def call(bus, sender, _path, _interface, name, parameters, invocation):
            arguments = parameters.unpack()
            received.append((name, arguments))
            if name in {"NotifyKeyboardKeysym", "NotifyPointerAxisDiscrete"}:
                if name == "NotifyKeyboardKeysym" and cancel_on_key:
                    cancel_on_key.pop()()
                invocation.return_value(GLib.Variant("()", ()))
                return
            token = arguments[-1]["handle_token"]
            path = f"{DESKTOP}/request/{sender[1:].replace('.', '_')}/{token}"
            data = {}
            if name == "CreateSession":
                data["session_handle"] = GLib.Variant("s", session)
            if name == "Start" and grant:
                data["devices"] = GLib.Variant("u", grant)
            response = 1 if name == "Start" and not grant else 0
            invocation.return_value(GLib.Variant("(o)", (path,)))
            bus.emit_signal(sender, path, REQUEST, "Response", GLib.Variant("(ua{sv})", (response, data)))

        registration = service.register_object(DESKTOP, INTERFACES.interfaces[0], call)
        self.addCleanup(service.unregister_object, registration)

        def wait_until(condition):
            deadline = GLib.get_monotonic_time() + 2_000_000

            def poll():
                if condition() or GLib.get_monotonic_time() >= deadline:
                    loop.quit()
                    return False
                return True

            GLib.timeout_add(10, poll)
            loop.run()
            self.assertTrue(condition(), (statuses, received))

        with self.assertRaisesRegex(ValueError, "Allow keyboard control"):
            portal.send(parse("Ctrl+s"), 1)
        portal.enable()
        wait_until(lambda: statuses[-1] == "The desktop did not grant keyboard control")
        self.assertFalse(portal.enabled)
        grant = 1
        portal.enable()
        wait_until(lambda: portal.enabled)
        self.assertEqual([name for name, _ in received], ["CreateSession", "SelectDevices", "Start"] * 2)
        self.assertEqual(received[1][1][-1]["types"], 1)
        keys = parse("Ctrl+s")
        portal.send(keys, 2).callback = errors.append
        portal.send(parse("x"), 1).cancel()
        portal.send(parse("RightCtrl+RightShift"), 1).callback = errors.append
        wait_until(lambda: len(errors) == 2)
        self.assertEqual(errors, [None, None])
        events = [args for name, args in received if name == "NotifyKeyboardKeysym"]
        shortcut = [(session, {}, keys[0], 1), (session, {}, keys[1], 1),
                    (session, {}, keys[1], 0), (session, {}, keys[0], 0)]
        modifiers = [(session, {}, Gdk.KEY_Control_R, 1), (session, {}, Gdk.KEY_Shift_R, 1),
                     (session, {}, Gdk.KEY_Shift_R, 0), (session, {}, Gdk.KEY_Control_R, 0)]
        self.assertEqual(events, shortcut * 2 + modifiers)
        with self.assertRaisesRegex(ValueError, "Include mouse wheel"):
            portal.scroll(0, -1)
        portal.enable(pointer=True)
        wait_until(lambda: portal.enabled and "Mouse wheel control is unavailable" in statuses[-1])
        self.assertEqual(received[-2][1][-1]["types"], 3)
        with self.assertRaisesRegex(ValueError, "Include mouse wheel"):
            portal.scroll(0, -1)
        grant = 3
        portal.enable(pointer=True)
        wait_until(lambda: portal.pointer_enabled)
        offset = len(received)
        portal.send(keys, 1)
        portal.scroll(1, -3).callback = errors.append
        wait_until(lambda: len(errors) == 3)
        self.assertEqual(received[offset:], [("NotifyKeyboardKeysym", event) for event in shortcut]
                         + [("NotifyPointerAxisDiscrete", (session, {}, 1, -3))])
        offset = len(received)
        portal.send(keys, 2)
        portal.send(parse("x"), 1)
        portal.release_keys()
        wait_until(lambda: not portal.deliveries)
        events = [args for name, args in received[offset:] if name == "NotifyKeyboardKeysym"]
        self.assertEqual(events, [(session, {}, keys[0], 1), (session, {}, keys[0], 0)])
        offset = len(received)
        symbols = typing_symbols("Ab", True)
        portal.type_text(symbols).callback = errors.append
        wait_until(lambda: len(errors) == 4)
        self.assertIsNone(errors[-1])
        events = [args for name, args in received[offset:] if name == "NotifyKeyboardKeysym"]
        self.assertEqual(events, [(session, {}, symbol, state) for symbol in symbols for state in (1, 0)])

        offset = len(received)
        delivery = portal.type_text(typing_symbols("abc"), available=lambda: len(received) == offset)
        delivery.callback = errors.append
        wait_until(lambda: len(errors) == 5)
        self.assertIn("no longer available for typing", errors[-1])
        events = [args for name, args in received[offset:] if name == "NotifyKeyboardKeysym"]
        self.assertEqual(events, [(session, {}, Gdk.KEY_a, 1), (session, {}, Gdk.KEY_a, 0)])

        offset = len(received)
        portal.type_text(typing_symbols("abc"), target_focused=lambda: len(received) == offset).callback = errors.append
        wait_until(lambda: len(errors) == 6)
        self.assertIn("focused window changed", errors[-1])
        events = [args for name, args in received[offset:] if name == "NotifyKeyboardKeysym"]
        self.assertEqual(events, [(session, {}, Gdk.KEY_a, 1), (session, {}, Gdk.KEY_a, 0)])

        offset = len(received)
        delivery = portal.type_text(typing_symbols("abc"))
        cancel_on_key.append(delivery.cancel)
        wait_until(lambda: not portal.deliveries)
        events = [args for name, args in received[offset:] if name == "NotifyKeyboardKeysym"]
        self.assertEqual(events, [(session, {}, Gdk.KEY_a, 1), (session, {}, Gdk.KEY_a, 0)])

        offset = len(received)
        macro = [(Gdk.KEY_Control_L, 1), (Gdk.KEY_F13, 1), (Gdk.KEY_F13, 0),
                 (Gdk.KEY_F14, 1), (Gdk.KEY_F14, 0), (Gdk.KEY_Control_L, 0)]
        portal.send_macro(macro).callback = errors.append
        wait_until(lambda: len(errors) == 7)
        self.assertIsNone(errors[-1])
        self.assertEqual([args for name, args in received[offset:] if name == "NotifyKeyboardKeysym"],
                         [(session, {}, key, state) for key, state in macro])

        offset = len(received)
        portal.send_macro(macro, available=lambda: len(received) == offset).callback = errors.append
        wait_until(lambda: len(errors) == 8)
        self.assertIn("no longer available for the keyboard macro", errors[-1])
        self.assertEqual([args for name, args in received[offset:] if name == "NotifyKeyboardKeysym"],
                         [(session, {}, Gdk.KEY_Control_L, 1), (session, {}, Gdk.KEY_Control_L, 0)])

        service.emit_signal(client.get_unique_name(), session, SESSION, "Closed", GLib.Variant("(a{sv})", ({},)))
        wait_until(lambda: statuses[-1] == "Desktop keyboard control ended")
        self.assertFalse(portal.enabled)
        self.assertFalse(portal.pointer_enabled)
