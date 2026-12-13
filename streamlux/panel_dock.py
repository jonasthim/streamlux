"""Position the on-screen controls on X11 and Layer Shell desktops."""

import os

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from .model import PANEL_DOCKS
from .panel_pointer import near_pointer, read_pointer

MARGIN = 24
POINTER_GAP = 12
OUTPUT_PROPERTIES = frozenset({"connector", "geometry", "scale", "scale-factor", "workarea"})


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


def output_position(monitor):
    area = monitor.get_geometry()
    return monitor.get_connector(), area.x, area.y, area.width, area.height, monitor.get_scale_factor()


class PanelDock:
    def __init__(self, panel, layer):
        self.panel = panel
        self.layer = layer
        self.display = panel.get_display()
        self.monitors = self.display.get_monitors()
        self.monitor_handler = self.monitors.connect("items-changed", self.refresh_monitors)
        self.output_handlers = {}
        self.output_revision = 0
        self.bindings = []
        self.source = None
        self.last_origin = None
        self.position = ""
        self.target = None
        self.layer_state = None
        self.layer_size = (0, 0)
        self.layer_surface = None
        self.layer_handler = None
        self.pointer = None
        self.pointer_output = None
        self.pointer_request = None
        self.pending_show = None
        self.choices = ()
        self.updating = False
        self.pointer_supported = layer is None or "kde" in os.environ.get("XDG_CURRENT_DESKTOP", "").casefold().split(":")

        options = self.options = Gtk.Grid(row_spacing=6, column_spacing=10)
        self.position_picker = Gtk.DropDown.new_from_strings(
            [value.replace("-", " ").capitalize() if value else "Desktop default" for value in PANEL_DOCKS[:-1]]
            + ["Near pointer" if self.pointer_supported else "Near pointer (unavailable)"])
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
        else:
            self.bindings.append((panel, panel.connect("realize", self.watch_layer_surface)))
            self.watch_layer_surface(panel)
        self.refresh_monitors()

    def refresh_monitors(self, *_):
        monitors = set(self.monitors)
        for monitor in self.output_handlers.keys() - monitors:
            monitor.disconnect(self.output_handlers.pop(monitor))
        for monitor in monitors - self.output_handlers.keys():
            self.output_handlers[monitor] = monitor.connect("notify", self.output_changed)
        self.refresh_output_placement()

    def output_changed(self, _monitor, prop):
        if prop.name in OUTPUT_PROPERTIES:
            self.refresh_output_placement()

    def refresh_output_placement(self):
        self.output_revision += 1
        self.sync()
        if self.position == "pointer" and self.panel.get_visible() and self.pointer_request is None:
            monitor, geometry = self.pointer_output or (None, None)
            if monitor is None or monitor not in self.monitors or output_position(monitor) != geometry:
                self.panel.reset_pointer_leave()
                self.sample_pointer()
        if self.layer is None:
            self.last_origin = None
            self.queue_x11_move()

    def refresh_choices(self):
        saved = self.panel.settings.panel_display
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
            position = PANEL_DOCKS[picker.get_selected()]
            if position == "pointer" and not self.pointer_supported:
                self.sync()
            else:
                self.panel.change_display("panel_dock", position)

    def select_monitor(self, picker, _property):
        if not self.updating and picker.get_selected() < len(self.choices):
            self.panel.change_display("panel_display", self.choices[picker.get_selected()][0])

    def sync(self):
        workspace = self.panel.settings
        self.refresh_choices()
        selected = next(index for index, (connector, _, _) in enumerate(self.choices)
                        if connector == workspace.panel_display)
        self.updating = True
        self.position_picker.set_selected(PANEL_DOCKS.index(workspace.panel_dock))
        self.monitor_picker.set_selected(selected)
        position = workspace.panel_dock
        fixed = position not in {"", "pointer"}
        self.monitor_picker.set_sensitive(fixed)
        self.updating = False

        monitor = self.choices[selected][2] if fixed else None
        if position == "pointer" and not self.pointer_supported:
            position = ""
        pending = None
        changed = self.position != position or (self.layer is None and self.target != monitor)
        if self.position != position:
            pending = self.reset_pointer()
            self.position = position
            self.last_origin = None
            if position == "pointer" and self.panel.get_visible():
                self.sample_pointer()
        if self.layer is None:
            if self.target != monitor:
                self.last_origin = None
                self.target = monitor
            self.fit_monitor(monitor or self.monitor_at_panel())
            if changed:
                self.queue_x11_move()
        else:
            self.place_layer(monitor)
        if pending is not None:
            pending()

    def watch_layer_surface(self, panel):
        if self.layer_surface is not None:
            self.layer_surface.disconnect(self.layer_handler)
        self.layer_surface = panel.get_surface()
        self.layer_handler = (self.layer_surface.connect("layout", self.layer_layout) if self.layer_surface else None)

    def layer_layout(self, _surface, width, height):
        self.layer_size = (width, height)
        if self.position == "pointer":
            self.place_layer(None)
        else:
            self.fit_monitor(self.target or self.monitor_at_panel())

    def prepare_show(self, show):
        if self.position != "pointer":
            return False
        if self.pending_show is not None:
            return True
        return self.sample_pointer(show)

    def sample_pointer(self, show=None):
        if self.layer is None:
            self.pointer = self.panel.x11.pointer_position() if self.panel.x11 is not None else None
            self.remember_pointer_output(self.monitor_at_pointer(self.pointer) if self.pointer is not None else None)
            return False
        if self.pointer_request is not None:
            self.pointer_request.cancel()
        self.pending_show = show
        revision = self.output_revision
        self.pointer_request = read_pointer(self.display, lambda point: self.pointer_received(point, revision))
        if self.pointer_request is None:
            self.reset_pointer()
            self.place_layer(None)
            return False
        return True

    def reset_pointer(self):
        if self.pointer_request is not None:
            self.pointer_request.cancel()
            self.pointer_request = None
        pending, self.pending_show = self.pending_show, None
        self.pointer = None
        self.pointer_output = None
        return pending

    def pointer_received(self, pointer, revision):
        self.pointer_request = None
        pending, self.pending_show = self.pending_show, None
        if revision != self.output_revision:
            if self.sample_pointer(pending):
                return
            pointer = None
        self.pointer = pointer
        monitor = self.monitor_by_connector(pointer[0]) if pointer is not None else None
        self.remember_pointer_output(monitor)
        self.place_layer(None)
        if pending is not None:
            pending()

    def remember_pointer_output(self, monitor):
        self.pointer_output = (monitor, output_position(monitor)) if monitor is not None else None

    def monitor_by_connector(self, connector):
        return next((monitor for monitor in self.monitors if monitor.get_connector() == connector), None)

    def place_layer(self, monitor):
        if self.position == "pointer" and self.pointer is not None:
            output, point, bounds = self.pointer
            cursor_monitor = self.monitor_by_connector(output)
            if cursor_monitor is not None:
                size = self.layer_size
                if size == (0, 0):
                    body, title = self.panel.get_child(), self.panel.get_titlebar()
                    horizontal, vertical = Gtk.Orientation.HORIZONTAL, Gtk.Orientation.VERTICAL
                    width = body.measure(horizontal, -1)[1]
                    if title is not None:
                        width = max(width, title.measure(horizontal, -1)[1])
                    title_height = title.measure(vertical, width)[1] if title is not None else 0
                    size = width, body.measure(vertical, width)[1] + title_height
                x, y = near_pointer(point, bounds, size, POINTER_GAP)
                self.apply_layer_dock("top-left", cursor_monitor, {"LEFT": x - bounds[0], "TOP": y - bounds[1]})
                return
        self.apply_layer_dock("bottom-center" if self.position in {"", "pointer"} else self.position, monitor)

    def apply_layer_dock(self, position, monitor, offsets=None):
        shell = self.layer
        self.fit_monitor(monitor or self.monitor_at_panel())
        state = (position, offsets)
        if state != self.layer_state:
            anchored = position.upper().split("-")
            for name in ("TOP", "BOTTOM", "LEFT", "RIGHT"):
                edge = getattr(shell.Edge, name)
                shell.set_anchor(self.panel, edge, name in anchored)
                margin = (offsets or {}).get(name, MARGIN) if name in anchored else 0
                shell.set_margin(self.panel, edge, margin)
            self.layer_state = state
        if self.target != monitor:
            self.panel.reset_pointer_leave()
            shell.set_monitor(self.panel, monitor)
            self.target = monitor

    def mapped(self, _window):
        self.last_origin = None
        self.queue_x11_move()

    def queue_x11_move(self):
        if self.panel.get_mapped() and self.source is None:
            self.source = GLib.idle_add(self.apply_x11_dock)

    def apply_x11_dock(self):
        self.source = None
        panel, position = self.panel, self.position
        if not panel.get_mapped() or panel.x11 is None:
            self.last_origin = None
            return GLib.SOURCE_REMOVE
        surface = panel.get_surface()
        pointer = self.pointer if position == "pointer" else None
        monitor = (self.monitor_at_pointer(pointer) if pointer is not None else self.target)
        if monitor is None or monitor not in self.monitors:
            monitor = self.monitor_at_panel()
        self.fit_monitor(monitor)
        if monitor is None:
            return GLib.SOURCE_REMOVE
        if not position or panel.is_maximized():
            self.last_origin = None
            return GLib.SOURCE_REMOVE
        scale = monitor.get_scale_factor()
        area = monitor.get_workarea()
        bounds = tuple(value * scale for value in (area.x, area.y, area.width, area.height))
        try:
            extents = panel.x11.values(panel.xid, "_NET_FRAME_EXTENTS")
            left, right, top, bottom = extents if len(extents) == 4 else (0, 0, 0, 0)
            surface_scale = surface.get_scale_factor()
            size = (surface.get_width() * surface_scale + left + right,
                    surface.get_height() * surface_scale + top + bottom)
            if pointer is not None:
                origin = near_pointer(pointer, bounds, size, POINTER_GAP * scale)
            else:
                origin = dock_origin("bottom-center" if position == "pointer" else position, bounds, size, MARGIN * scale)
            if origin != self.last_origin:
                panel.reset_pointer_leave()
                panel.x11.move_window(panel.xid, *origin)
                self.last_origin = origin
        except OSError:
            self.last_origin = None
        return GLib.SOURCE_REMOVE

    def monitor_at_panel(self):
        surface = self.panel.get_surface()
        current = self.display.get_monitor_at_surface(surface) if surface is not None else None
        return current if current is not None and current in self.monitors else self.monitors.get_item(0)

    def fit_monitor(self, monitor):
        if monitor is not None:
            area = monitor.get_workarea() if self.layer is None else monitor.get_geometry()
            self.panel.fit_output(area.width - MARGIN * 2, area.height - MARGIN * 2)

    def monitor_at_pointer(self, pointer):
        x, y = pointer
        for monitor in self.monitors:
            area, scale = monitor.get_geometry(), monitor.get_scale_factor()
            if area.x * scale <= x < (area.x + area.width) * scale and area.y * scale <= y < (area.y + area.height) * scale:
                return monitor
        return None

    def close(self):
        self.reset_pointer()
        if self.layer_surface is not None:
            self.layer_surface.disconnect(self.layer_handler)
        if self.source is not None:
            GLib.source_remove(self.source)
            self.source = None
        self.monitors.disconnect(self.monitor_handler)
        for monitor, handler in self.output_handlers.items():
            monitor.disconnect(handler)
        self.output_handlers.clear()
        for obj, handler in self.bindings:
            obj.disconnect(handler)
