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
SAVED_PANELS = 4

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
    <signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal>
    <signal name="ItemsPropertiesUpdated"><arg type="a(ia{{sv}})"/><arg type="a(ias)"/></signal>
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
    def __init__(self, bus, open_editor, open_controls, quit_application, toggle_panel):
        self.bus = bus
        self.pending_activation = None
        self.toggle_panel = toggle_panel
        self.panel_items = {}
        self.next_item = SAVED_PANELS + 1
        self.menu_revision = 1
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
        self.actions.clear()

    def set_panels(self, panels):
        items = {}
        updated = []
        for identity, (name, available, visible) in panels.items():
            item = self.panel_items.get(identity)
            if item is None:
                item = self.next_item
                self.next_item += 1
                self.actions[item] = lambda token, panel=identity: self.toggle_panel(panel, token)
            items[identity] = item
            properties = {
                "label": GLib.Variant("s", name.replace("_", "__")),
                "enabled": GLib.Variant("b", available),
                "toggle-type": GLib.Variant("s", "checkmark"),
                "toggle-state": GLib.Variant("i", int(visible)),
            }
            previous = self.menu.get(item, {})
            changes = {key: value for key, value in properties.items() if value != previous.get(key)}
            if changes:
                self.menu[item] = properties
                updated.append((item, changes))

        for identity in self.panel_items.keys() - items.keys():
            item = self.panel_items[identity]
            del self.menu[item]
            del self.actions[item]

        layout_changed = tuple(items) != tuple(self.panel_items)
        parent = SAVED_PANELS if self.panel_items and items else 0
        self.panel_items = items
        if layout_changed:
            if items:
                self.menu[SAVED_PANELS] = {
                    "label": GLib.Variant("s", "Saved on-screen panels"),
                    "children-display": GLib.Variant("s", "submenu"),
                }
            else:
                self.menu.pop(SAVED_PANELS, None)
            self.menu_revision += 1
            self.publish_layout(parent)
        if updated:
            self.bus.emit_signal(None, MENU, MENU_INTERFACE, "ItemsPropertiesUpdated",
                                 GLib.Variant("(a(ia{sv})a(ias))", (updated, [])))

    def publish_layout(self, parent, recipient=None):
        self.bus.emit_signal(recipient, MENU, MENU_INTERFACE, "LayoutUpdated",
                             GLib.Variant("(ui)", (self.menu_revision, parent)))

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
            action = self.actions.get(item)
            enabled = self.menu.get(item, {}).get("enabled")
            if action is not None and (enabled is None or enabled.get_boolean()):
                action(token)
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

    def menu_layout(self, item, depth, names):
        children = ()
        if depth:
            if item == 0:
                children = (1, 2, SAVED_PANELS, 3) if self.panel_items else (1, 2, 3)
            elif item == SAVED_PANELS:
                children = self.panel_items.values()
        return (item, self.properties_for(item, names),
                [GLib.Variant("(ia{sv}av)", self.menu_layout(child, depth if depth < 0 else depth - 1, names))
                 for child in children])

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
            value = GLib.Variant("(u(ia{sv}av))", (self.menu_revision, self.menu_layout(parent, depth, names)))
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
            item, = args
            if item == 0 and self.panel_items:
                # Plasma may only fetch the first level before trying to open a submenu.
                self.publish_layout(SAVED_PANELS, sender)
            value = GLib.Variant("(b)", (item == SAVED_PANELS and bool(self.panel_items),))
        else:
            errors = [item for item in args[0] if item not in self.menu]
            updated = [SAVED_PANELS] if self.panel_items and SAVED_PANELS in args[0] else []
            if self.panel_items and 0 in args[0]:
                self.publish_layout(SAVED_PANELS, sender)
            value = GLib.Variant("(aiai)", (updated, errors))
        invocation.return_value(value)
