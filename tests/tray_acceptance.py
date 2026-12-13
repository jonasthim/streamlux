"""Verify the runtime's tray registration and menu through a private session bus."""

import argparse
import os
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4


def exercise(desktop, compact):
    from streamlux.model import VirtualPanel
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

    def layout(bus, item=0, depth=-1, names=()):
        args = GLib.Variant("(iias)", (item, depth, names))
        return call(bus, MENU, MENU_INTERFACE, "GetLayout", args)

    def get_item_property(bus, item, name):
        value, = call(bus, MENU, MENU_INTERFACE, "GetProperty", GLib.Variant("(is)", (item, name)))
        return value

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
            empty_revision, root = layout(bus, names=["label"])
            assert [child[1]["label"] for child in root[2]] == [
                "Open Streamlux", "Open on-screen controls", "Quit Streamlux",
            ]
            _, leafless = layout(bus, depth=0)
            assert leafless[2] == []
            group, = call(bus, MENU, MENU_INTERFACE, "GetGroupProperties", GLib.Variant("(aias)", ([], ["label"])))
            assert [item for item, _ in group] == [0, 1, 2, 3]

            updates = []
            bus.signal_subscribe(app.get_dbus_connection().get_unique_name(), MENU_INTERFACE, None, MENU, None,
                                 Gio.DBusSignalFlags.NONE,
                                 lambda *args: updates.append((args[-2], args[-1].unpack())))
            prefix = "streamlux-panel-"
            work, media, missing = (prefix + uuid4().hex for _ in range(3))
            win.workspace.virtual_panels.update({
                work: VirtualPanel("Work_cues", win.profile.id, win.page.id),
                media: VirtualPanel("Media", win.profile.id, win.page.id),
                missing: VirtualPanel("Unassigned", "missing-profile", ""),
            })
            win.refresh_virtual_panel_controls()
            revision, root = layout(bus)
            assert revision > empty_revision
            assert ("LayoutUpdated", (revision, 0)) in updates
            submenu, properties, children = root[2][2]
            assert properties == {"label": "Saved on-screen panels", "children-display": "submenu"}
            assert [child[1]["label"] for child in children] == ["Work__cues", "Media", "Unassigned"]
            work_item, media_item, missing_item = (child[0] for child in children)
            assert children[0][1]["toggle-type"] == "checkmark" and children[0][1]["toggle-state"] == 0
            assert children[1][1]["enabled"] and not children[2][1]["enabled"]
            assert not layout(bus, depth=1)[1][2][2][2]
            updates.clear()
            assert call(bus, MENU, MENU_INTERFACE, "AboutToShow", GLib.Variant("(i)", (0,))) == (False,)
            assert ("LayoutUpdated", (revision, submenu)) in updates
            assert call(bus, MENU, MENU_INTERFACE, "AboutToShow", GLib.Variant("(i)", (submenu,))) == (False,)
            assert layout(bus, submenu, 1)[1][2] == children
            activate_menu(bus, missing_item)
            assert missing not in win.virtual_panels

            updates.clear()
            activate_menu(bus, work_item)
            wait_until(lambda: work in win.virtual_panels and win.virtual_panels[work].get_mapped())
            assert not win.get_visible()
            assert get_item_property(bus, work_item, "toggle-state") == 1
            assert ("ItemsPropertiesUpdated", ([(work_item, {"toggle-state": 1})], [])) in updates
            activate_menu(bus, media_item)
            wait_until(lambda: media in win.virtual_panels and win.virtual_panels[media].get_mapped())
            assert win.virtual_panels[work].get_mapped()
            assert get_item_property(bus, media_item, "toggle-state") == 1
            activate_menu(bus, work_item)
            wait_until(lambda: not win.virtual_panels[work].get_mapped())
            assert win.virtual_panels[media].get_mapped()
            assert get_item_property(bus, work_item, "toggle-state") == 0
            with patch.object(win.virtual_panels[work], "set_startup_id") as startup_id:
                call(bus, ITEM, ITEM_INTERFACE, "ProvideXdgActivationToken", GLib.Variant("(s)", ("tray-panel",)))
                activate_menu(bus, work_item)
                wait_until(win.virtual_panels[work].get_mapped)
                startup_id.assert_called_once_with("tray-panel")

            win.workspace.virtual_panels[work].name = "Studio"
            win.refresh_virtual_panel_controls()
            assert get_item_property(bus, work_item, "label") == "Studio"
            assert layout(bus)[0] == revision
            win.close_control_panel(win.virtual_panels[work])
            assert get_item_property(bus, work_item, "toggle-state") == 0
            win.close_control_panel(win.virtual_panels[media])
            del win.workspace.virtual_panels[media]
            win.refresh_virtual_panel_controls()
            current, (_, _, children) = layout(bus, submenu)
            assert current > revision and [item for item, _, _ in children] == [work_item, missing_item]
            assert ("LayoutUpdated", (current, submenu)) in updates
            stale = GLib.Variant("(a(isvu))", ([(media_item, "clicked", GLib.Variant("s", ""), 0)],))
            assert call(bus, MENU, MENU_INTERFACE, "EventGroup", stale) == ([media_item],)
            win.workspace.virtual_panels.clear()
            win.refresh_virtual_panel_controls()
            assert [child[0] for child in layout(bus)[1][2]] == [1, 2, 3]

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
                  "toggled saved panels independently, tracked their open state, and quit from the menu")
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
