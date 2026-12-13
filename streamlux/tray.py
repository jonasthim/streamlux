"""Publish the running Streamlux editor to the desktop's status notifier."""

from pathlib import Path
from time import monotonic

import gi
from PIL import Image

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib

from .launcher import DESKTOP_NAME

WATCHER = "org.kde.StatusNotifierWatcher"
ITEM = "/StatusNotifierItem"
MENU = "/StreamluxMenu"
ITEM_INTERFACE = "org.kde.StatusNotifierItem"
MENU_INTERFACE = "com.canonical.dbusmenu"

INTERFACES = Gio.DBusNodeInfo.new_for_xml(f"""
<node>
  <interface name="{ITEM_INTERFACE}">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="u" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="Activate"><arg type="i"/><arg type="i"/></method>
    <method name="SecondaryActivate"><arg type="i"/><arg type="i"/></method>
    <method name="ContextMenu"><arg type="i"/><arg type="i"/></method>
    <method name="Scroll"><arg type="i"/><arg type="s"/></method>
    <method name="ProvideXdgActivationToken"><arg type="s"/></method>
  </interface>
  <interface name="{MENU_INTERFACE}">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg type="i"/><arg type="i"/><arg type="as"/>
      <arg type="u" direction="out"/><arg type="(ia{{sv}}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg type="ai"/><arg type="as"/><arg type="a(ia{{sv}})" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg type="i"/><arg type="s"/><arg type="v" direction="out"/>
    </method>
    <method name="Event"><arg type="i"/><arg type="s"/><arg type="v"/><arg type="u"/></method>
    <method name="EventGroup"><arg type="a(isvu)"/><arg type="ai" direction="out"/></method>
    <method name="AboutToShow"><arg type="i"/><arg type="b" direction="out"/></method>
    <method name="AboutToShowGroup">
      <arg type="ai"/><arg type="ai" direction="out"/><arg type="ai" direction="out"/>
    </method>
  </interface>
</node>
""")


def icon_pixmap():
    filename = f"{DESKTOP_NAME}.svg"
    package = Path(__file__).parent
    for path in (package / filename, package.parent / "packaging" / filename):
        if not path.is_file():
            continue
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), 32, 32, True)
        except GLib.Error:
            continue
        size = pixbuf.get_width(), pixbuf.get_height()
        mode = "RGBA" if pixbuf.get_has_alpha() else "RGB"
        image = Image.frombytes(mode, size, pixbuf.get_pixels(), "raw", mode, pixbuf.get_rowstride())
        red, green, blue, alpha = image.convert("RGBA").split()
        return [(*size, Image.merge("RGBA", (alpha, red, green, blue)).tobytes())]
    return []


class Tray:
    def __init__(self, bus, open_editor, open_controls, quit_application):
        self.bus = bus
        self.pending_activation = None
        self.actions = {1: open_editor, 2: open_controls, 3: quit_application}
        self.menu = {
            0: {"children-display": GLib.Variant("s", "submenu")},
            1: {"label": GLib.Variant("s", "Open Streamlux")},
            2: {"label": GLib.Variant("s", "Open on-screen controls")},
            3: {"label": GLib.Variant("s", "Quit Streamlux")},
        }
        pixmap = icon_pixmap()
        icon = DESKTOP_NAME if pixmap else "input-gaming"
        self.item_properties = {
            "Category": GLib.Variant("s", "Hardware"),
            "Id": GLib.Variant("s", DESKTOP_NAME),
            "Title": GLib.Variant("s", "Streamlux"),
            "Status": GLib.Variant("s", "Active"),
            "WindowId": GLib.Variant("u", 0),
            "IconName": GLib.Variant("s", icon),
            "IconThemePath": GLib.Variant("s", ""),
            "IconPixmap": GLib.Variant("a(iiay)", pixmap),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", (icon, [], "Streamlux", "Stream Deck controls")),
            "ItemIsMenu": GLib.Variant("b", False),
            "Menu": GLib.Variant("o", MENU),
        }
        self.menu_properties = {
            "Version": GLib.Variant("u", 4),
            "TextDirection": GLib.Variant("s", "ltr"),
            "Status": GLib.Variant("s", "normal"),
            "IconThemePath": GLib.Variant("as", []),
        }
        self.objects = [
            bus.register_object(ITEM, INTERFACES.interfaces[0], self.item_call, self.get_property),
            bus.register_object(MENU, INTERFACES.interfaces[1], self.menu_call, self.get_property),
        ]
        self.watch = Gio.bus_watch_name_on_connection(bus, WATCHER, Gio.BusNameWatcherFlags.NONE,
                                                      self.watcher_ready, None)

    def close(self):
        Gio.bus_unwatch_name(self.watch)
        for object_id in self.objects:
            self.bus.unregister_object(object_id)

    def watcher_ready(self, bus, _name, owner):
        bus.call(owner, "/StatusNotifierWatcher", WATCHER, "RegisterStatusNotifierItem",
                 GLib.Variant("(s)", (ITEM,)), None, Gio.DBusCallFlags.NO_AUTO_START, 3000, None, None, None)

    def get_property(self, _bus, _sender, _path, interface, name):
        properties = self.item_properties if interface == ITEM_INTERFACE else self.menu_properties
        return properties.get(name)

    def activate(self, sender, item):
        token = None
        pending = self.pending_activation
        if pending and pending[0] == sender:
            self.pending_activation = None
            if monotonic() < pending[2]:
                token = pending[1]

        def invoke():
            self.actions[item](token)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(invoke)

    def item_call(self, _bus, sender, _path, _interface, method, parameters, invocation):
        if method == "ProvideXdgActivationToken":
            token, = parameters.unpack()
            self.pending_activation = (sender, token, monotonic() + 5)
        elif method in {"Activate", "ContextMenu"}:
            self.activate(sender, 1)
        elif method == "SecondaryActivate":
            self.activate(sender, 2)
        invocation.return_value(None)

    def properties_for(self, item, names):
        return {key: value for key, value in self.menu[item].items() if not names or key in names}

    def event(self, sender, event):
        item, kind, _, _ = event
        if item not in self.menu:
            return False
        if kind == "clicked" and item in self.actions:
            self.activate(sender, item)
        return True

    def menu_call(self, _bus, sender, _path, _interface, method, parameters, invocation):
        args = parameters.unpack()
        if method == "GetLayout":
            parent, depth, names = args
            if parent not in self.menu:
                invocation.return_dbus_error(f"{MENU_INTERFACE}.Error.UnknownId", "Unknown menu item")
                return
            children = [GLib.Variant("(ia{sv}av)", (item, self.properties_for(item, names), []))
                        for item in self.actions] if parent == 0 and depth != 0 else []
            value = GLib.Variant("(u(ia{sv}av))", (1, (parent, self.properties_for(parent, names), children)))
        elif method == "GetGroupProperties":
            items, names = args
            value = GLib.Variant("(a(ia{sv}))", ([(item, self.properties_for(item, names))
                                                for item in (items or self.menu) if item in self.menu],))
        elif method == "GetProperty":
            item, name = args
            property_value = self.menu.get(item, {}).get(name)
            if property_value is None:
                invocation.return_dbus_error(f"{MENU_INTERFACE}.Error.UnknownProperty", "Unknown menu property")
                return
            value = GLib.Variant("(v)", (property_value,))
        elif method == "Event":
            self.event(sender, args)
            value = None
        elif method == "EventGroup":
            value = GLib.Variant("(ai)", ([event[0] for event in args[0] if not self.event(sender, event)],))
        elif method == "AboutToShow":
            value = GLib.Variant("(b)", (False,))
        else:
            errors = [item for item in args[0] if item not in self.menu]
            value = GLib.Variant("(aiai)", ([], errors))
        invocation.return_value(value)
