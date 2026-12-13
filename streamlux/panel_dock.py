"""Position the on-screen controls on X11 and Layer Shell desktops."""

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from .model import PANEL_DOCKS

MARGIN = 24


def dock_origin(position, bounds, size, inset):
    vertical, horizontal = position.split("-")
    x, y, width, height = bounds
    spare_x, spare_y = (max(0, available - used) for available, used in zip((width, height), size, strict=True))
    if horizontal == "center":
        x += spare_x // 2
    elif horizontal == "right":
        x += max(0, spare_x - inset)
    else:
        x += min(spare_x, inset)
    y += min(spare_y, inset) if vertical == "top" else max(0, spare_y - inset)
    return x, y


class PanelDock:
    def __init__(self, panel, layer):
        self.panel = panel
        self.layer = layer
        self.display = panel.get_display()
        self.monitors = self.display.get_monitors()
        self.monitor_handler = self.monitors.connect("items-changed", self.refresh_monitors)
        self.connector_handlers = {}
        self.bindings = []
        self.source = None
        self.last_origin = None
        self.observed_monitor = None
        self.geometry_handler = None
        self.position = ""
        self.target = None
        self.choices = ()
        self.updating = False

        options = self.options = Gtk.Grid(row_spacing=6, column_spacing=10)
        self.position_picker = Gtk.DropDown.new_from_strings(
            [value.replace("-", " ").capitalize() if value else "Desktop default" for value in PANEL_DOCKS])
        self.monitor_picker = Gtk.DropDown()
        for row, (title, picker) in enumerate((("Panel position", self.position_picker), ("Display", self.monitor_picker))):
            options.attach(Gtk.Label(label=title, xalign=0), 0, row, 1, 1)
            picker.update_property([Gtk.AccessibleProperty.LABEL], [title])
            options.attach(picker, 1, row, 1, 1)
        self.position_picker.connect("notify::selected", self.select_position)
        self.monitor_picker.connect("notify::selected", self.select_monitor)

        if self.layer is None:
            surface = panel.get_surface()
            self.bindings.append((surface, surface.connect("layout", lambda *_: self.queue_x11_move())))
            self.bindings.append((panel, panel.connect_after("map", self.mapped)))
        self.refresh_monitors()

    def refresh_monitors(self, *_):
        monitors = set(self.monitors)
        for monitor in self.connector_handlers.keys() - monitors:
            monitor.disconnect(self.connector_handlers.pop(monitor))
        for monitor in monitors - self.connector_handlers.keys():
            self.connector_handlers[monitor] = monitor.connect("notify::connector", lambda *_: self.sync())
        self.sync()

    def refresh_choices(self):
        saved = self.panel.owner.workspace.panel_display
        choices = [("", "Automatic", None)]
        for monitor in self.monitors:
            if connector := monitor.get_connector():
                model = monitor.get_model()
                title = f"{model} ({connector})" if model and model != connector else connector
                choices.append((connector, title, monitor))
        if saved and not any(connector == saved for connector, _, _ in choices):
            choices.append((saved, f"{saved} (disconnected)", None))
        if choices != self.choices:
            self.choices = choices
            self.updating = True
            self.monitor_picker.set_model(Gtk.StringList.new([title for _, title, _ in choices]))
            self.updating = False

    def select_position(self, picker, _property):
        if not self.updating and picker.get_selected() < len(PANEL_DOCKS):
            self.panel.change_display("panel_dock", PANEL_DOCKS[picker.get_selected()])

    def select_monitor(self, picker, _property):
        if not self.updating and picker.get_selected() < len(self.choices):
            self.panel.change_display("panel_display", self.choices[picker.get_selected()][0])

    def sync(self):
        workspace = self.panel.owner.workspace
        self.refresh_choices()
        selected = next(index for index, (connector, _, _) in enumerate(self.choices)
                        if connector == workspace.panel_display)
        self.updating = True
        self.position_picker.set_selected(PANEL_DOCKS.index(workspace.panel_dock))
        self.monitor_picker.set_selected(selected)
        self.monitor_picker.set_sensitive(bool(workspace.panel_dock))
        self.updating = False

        monitor = self.choices[selected][2] if workspace.panel_dock else None
        if self.layer is None:
            if (self.position, self.target) != (workspace.panel_dock, monitor):
                self.last_origin = None
                self.position, self.target = workspace.panel_dock, monitor
                self.queue_x11_move()
        else:
            self.apply_layer_dock(workspace.panel_dock or "bottom-center", monitor)

    def apply_layer_dock(self, position, monitor):
        shell = self.layer
        if position != self.position:
            anchored = set(position.upper().split("-"))
            for name in ("TOP", "BOTTOM", "LEFT", "RIGHT"):
                edge = getattr(shell.Edge, name)
                shell.set_anchor(self.panel, edge, name in anchored)
                shell.set_margin(self.panel, edge, MARGIN if name in anchored else 0)
            self.position = position
        if self.target != monitor:
            shell.set_monitor(self.panel, monitor)
            self.target = monitor

    def mapped(self, _window):
        self.last_origin = None
        self.queue_x11_move()

    def queue_x11_move(self):
        if self.position and self.panel.get_mapped() and self.source is None:
            self.source = GLib.idle_add(self.apply_x11_dock)

    def apply_x11_dock(self):
        self.source = None
        panel, position = self.panel, self.position
        if not panel.get_mapped() or panel.x11 is None or not position or panel.is_maximized():
            self.last_origin = None
            return GLib.SOURCE_REMOVE
        surface = panel.get_surface()
        monitor = self.target or self.display.get_monitor_at_surface(surface) or self.monitors.get_item(0)
        if monitor is None:
            return GLib.SOURCE_REMOVE
        if self.observed_monitor != monitor:
            self.observe_geometry(monitor)
        scale = monitor.get_scale_factor()
        area = monitor.get_workarea()
        bounds = tuple(value * scale for value in (area.x, area.y, area.width, area.height))
        try:
            extents = panel.x11.values(panel.xid, "_NET_FRAME_EXTENTS")
            left, right, top, bottom = extents if len(extents) == 4 else (0, 0, 0, 0)
            surface_scale = surface.get_scale_factor()
            size = (surface.get_width() * surface_scale + left + right,
                    surface.get_height() * surface_scale + top + bottom)
            origin = dock_origin(position, bounds, size, MARGIN * scale)
            if origin != self.last_origin:
                panel.x11.move_window(panel.xid, *origin)
                self.last_origin = origin
        except OSError:
            self.last_origin = None
        return GLib.SOURCE_REMOVE

    def observe_geometry(self, monitor):
        if self.observed_monitor is not None:
            self.observed_monitor.disconnect(self.geometry_handler)
        self.observed_monitor = monitor
        self.geometry_handler = (monitor.connect("notify::geometry", lambda *_: self.queue_x11_move()) if monitor
                                 else None)

    def close(self):
        if self.source is not None:
            GLib.source_remove(self.source)
            self.source = None
        self.monitors.disconnect(self.monitor_handler)
        for monitor, handler in self.connector_handlers.items():
            monitor.disconnect(handler)
        self.connector_handlers.clear()
        self.observe_geometry(None)
        for obj, handler in self.bindings:
            obj.disconnect(handler)
