"""Live appearance settings shared by the controls window and its workspace."""

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk

from .model import PANEL_MIN_OPACITY


class PanelAppearance(Gtk.Box):
    def __init__(self, panel):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.panel = panel
        self.save_source = None
        self.frame_color = None
        self.provider = Gtk.CssProvider()
        panel.get_style_context().add_provider(self.provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        opacity_row = Gtk.Box(spacing=8)
        self.append(opacity_row)
        opacity_row.append(Gtk.Label(label="Opacity"))
        self.opacity = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, PANEL_MIN_OPACITY, 100, 1)
        self.opacity.add_css_class("panel-opacity")
        self.opacity.set_value(panel.owner.workspace.panel_opacity)
        self.opacity.set_hexpand(True)
        self.opacity.set_draw_value(True)
        self.opacity.set_value_pos(Gtk.PositionType.RIGHT)
        self.opacity.set_format_value_func(lambda _, value: f"{value:.0f}%")
        self.opacity.update_property([Gtk.AccessibleProperty.LABEL], ["Opacity"])
        self.opacity_handler = self.opacity.connect("value-changed", self.change_opacity)
        opacity_row.append(self.opacity)

        frame_row = Gtk.Box(spacing=8)
        self.append(frame_row)
        self.chooser = Gtk.ColorChooserWidget(use_alpha=False, margin_start=6, margin_end=6,
                                              margin_top=6, margin_bottom=6)
        self.color_handler = self.chooser.connect("notify::rgba", self.change_color)
        self.color_button = Gtk.MenuButton(tooltip_text="Choose frame color", always_show_arrow=True,
                                           css_classes=["quiet"])
        self.color_button.update_property([Gtk.AccessibleProperty.LABEL], ["Choose frame color"])
        color_label = Gtk.Box(spacing=6)
        color_label.append(Gtk.Label(label="Frame color"))
        self.swatch = Gtk.Picture(width_request=15, height_request=15, valign=Gtk.Align.CENTER)
        color_label.append(self.swatch)
        self.color_button.set_child(color_label)
        # A non-grabbing popover also works on the unfocused Layer Shell window.
        self.color_button.set_popover(Gtk.Popover(child=self.chooser, autohide=False,
                                                 css_classes=["panel-color-chooser"]))
        frame_row.append(self.color_button)
        self.connect("unmap", lambda _: self.color_button.popdown())
        self.reset = panel.button("Reset frame color", lambda: self.set_color(""), "edit-undo-symbolic")
        frame_row.append(self.reset)

    def sync(self, workspace):
        self.panel.set_opacity(workspace.panel_opacity / 100)
        if self.opacity.get_value() != workspace.panel_opacity:
            with self.opacity.handler_block(self.opacity_handler):
                self.opacity.set_value(workspace.panel_opacity)
        self.render_color(workspace.panel_frame_color)

    def change_opacity(self, scale):
        workspace = self.panel.owner.workspace
        workspace.panel_opacity = round(scale.get_value())
        self.panel.set_opacity(workspace.panel_opacity / 100)
        self.queue_save()

    def change_color(self, chooser, _property):
        color = chooser.get_rgba()
        value = "#{:02x}{:02x}{:02x}".format(*(round(channel * 255) for channel in (color.red, color.green, color.blue)))
        self.set_color(value, sync_chooser=False)

    def set_color(self, value, *, sync_chooser=True):
        workspace = self.panel.owner.workspace
        if workspace.panel_frame_color == value:
            return
        workspace.panel_frame_color = value
        self.render_color(value, sync_chooser=sync_chooser)
        self.queue_save()

    def render_color(self, value, *, sync_chooser=True):
        if self.frame_color == value:
            return
        self.frame_color = value
        self.reset.set_sensitive(bool(value))
        css = f"window.control-panel {{ border: 2px solid {value}; }}" if value else ""
        self.provider.load_from_data(css.encode())
        swatch = value or "#323238"
        if sync_chooser:
            color = Gdk.RGBA()
            color.parse(swatch)
            with self.chooser.handler_block(self.color_handler):
                self.chooser.set_rgba(color)
        pixel = GLib.Bytes.new(bytes.fromhex(swatch[1:]))
        self.swatch.set_paintable(Gdk.MemoryTexture.new(1, 1, Gdk.MemoryFormat.R8G8B8, pixel, 3))

    def queue_save(self):
        if self.save_source is not None:
            GLib.source_remove(self.save_source)
        self.save_source = GLib.timeout_add(250, self.save)

    def save(self):
        self.save_source = None
        self.panel.owner.save()
        return GLib.SOURCE_REMOVE

    def flush(self):
        if self.save_source is not None:
            GLib.source_remove(self.save_source)
            self.save()
