"""Verify the runtime's tray registration and menu through a private session bus."""

import argparse
import os
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch


def exercise(desktop, compact):
    from streamlux.tray import ITEM, ITEM_INTERFACE, MENU, MENU_INTERFACE, WATCHER
    from streamlux.ui import Application, Gio, GLib

    watcher_xml = Gio.DBusNodeInfo.new_for_xml(f"""
    <node><interface name="{WATCHER}">
      <method name="RegisterStatusNotifierItem"><arg type="s"/></method>
    </interface></node>
    """)
    context = GLib.MainContext.default()
    app = Application(SimpleNamespace(config=None, preview=False, background=True))

    def wait_until(predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.01)
        raise AssertionError("The tray did not reach the expected desktop state")

    def new_connection():
        return Gio.DBusConnection.new_for_address_sync(
            os.environ["DBUS_SESSION_BUS_ADDRESS"],
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None,
        )

    def watcher():
        bus = new_connection()
        registered = []

        def register(_bus, sender, _path, _interface, _method, parameters, invocation):
            registered.append((sender, parameters.unpack()[0]))
            invocation.return_value(None)

        registration = bus.register_object("/StatusNotifierWatcher", watcher_xml.interfaces[0], register)
        name = Gio.bus_own_name_on_connection(bus, WATCHER, Gio.BusNameOwnerFlags.NONE, None, None)
        return bus, registration, name, registered

    def call(bus, path, interface, method, parameters):
        results = []

        def finished(connection, result):
            try:
                results.append(connection.call_finish(result).unpack())
            except GLib.Error as error:
                results.append(error)

        bus.call(app.get_dbus_connection().get_unique_name(), path, interface, method, parameters, None,
                 Gio.DBusCallFlags.NONE, 3000, None, finished)
        wait_until(lambda: results)
        if isinstance(results[0], GLib.Error):
            raise results[0]
        return results[0]

    def activate_menu(bus, item):
        event = GLib.Variant("(isvu)", (item, "clicked", GLib.Variant("s", ""), 0))
        return call(bus, MENU, MENU_INTERFACE, "Event", event)

    hosts = []
    with patch("streamlux.hardware.Hardware.scan", return_value={}):
        assert app.register(None) and not app.get_is_remote()
        try:
            app.activate()
            win = app.window
            assert desktop in type(win.get_display()).__name__.casefold()
            if compact:
                win.set_default_size(960, 660)
            assert not win.get_visible()
            assert app.tray is not None

            first = watcher()
            hosts.append(first)
            wait_until(lambda: first[3])
            expected = (app.get_dbus_connection().get_unique_name(), ITEM)
            assert first[3] == [expected]
            Gio.bus_unown_name(first[2])
            first[0].close_sync(None)
            hosts.remove(first)
            second = watcher()
            hosts.append(second)
            wait_until(lambda: second[3])
            assert second[3] == [expected]
            bus = second[0]

            properties, = call(bus, ITEM, "org.freedesktop.DBus.Properties", "GetAll",
                               GLib.Variant("(s)", (ITEM_INTERFACE,)))
            assert properties["Title"] == "Streamlux" and properties["Status"] == "Active"
            assert properties["Menu"] == MENU and not properties["ItemIsMenu"]
            width, height, pixels = properties["IconPixmap"][0]
            assert width == height == 32 and len(pixels) == width * height * 4 and any(pixels[::4])
            _, root = call(bus, MENU, MENU_INTERFACE, "GetLayout", GLib.Variant("(iias)", (0, -1, ["label"])))
            assert [child[1]["label"] for child in root[2]] == [
                "Open Streamlux", "Open on-screen controls", "Quit Streamlux",
            ]
            _, leafless = call(bus, MENU, MENU_INTERFACE, "GetLayout", GLib.Variant("(iias)", (0, 0, [])))
            assert leafless[2] == []
            group, = call(bus, MENU, MENU_INTERFACE, "GetGroupProperties", GLib.Variant("(aias)", ([], ["label"])))
            assert [item for item, _ in group] == [0, 1, 2, 3]

            with patch.object(win, "set_startup_id") as startup_id:
                call(bus, ITEM, ITEM_INTERFACE, "ProvideXdgActivationToken", GLib.Variant("(s)", ("tray-fixture",)))
                call(bus, ITEM, ITEM_INTERFACE, "Activate", GLib.Variant("(ii)", (0, 0)))
                wait_until(win.get_mapped)
                startup_id.assert_called_once_with("tray-fixture")
                win.set_visible(False)
                call(bus, ITEM, ITEM_INTERFACE, "Activate", GLib.Variant("(ii)", (0, 0)))
                wait_until(win.get_mapped)
                startup_id.assert_called_once()

            win.set_visible(False)
            activate_menu(bus, 2)
            wait_until(lambda: win.panel_visible and win.panel.get_mapped())
            assert not win.get_visible()
            activate_menu(bus, 1)
            wait_until(win.get_mapped)
            assert app.window is win
            activate_menu(bus, 3)
            wait_until(lambda: app.exiting and app.tray is None)
            print(f"{desktop}: tray registered after watcher startup and restart, reopened the editor, "
                  "opened controls, and quit from the menu")
        finally:
            if not app.exiting:
                app.close_application()
            for bus, registration, name, _ in hosts:
                Gio.bus_unown_name(name)
                bus.unregister_object(registration)
                bus.close_sync(None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), required=True)
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))
    with TemporaryDirectory(prefix="streamlux-tray-") as work:
        os.environ["XDG_CONFIG_HOME"] = str(Path(work) / "config")
        os.environ["XDG_DATA_HOME"] = str(Path(work) / "data")
        exercise(args.desktop, args.compact)


if __name__ == "__main__":
    main()
