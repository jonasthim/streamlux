"""Live appearance settings shared by the controls window and its workspace."""

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk

from .model import PANEL_MIN_OPACITY

FRAME_COLORS = (
    ("Slate", "#697381"),
    ("Coral", "#ee796a"),
    ("Amber", "#f0ac48"),
    ("Lime", "#d2f65a"),
    ("Mint", "#70dbb1"),
    ("Blue", "#76aeff"),
    ("Violet", "#ac99f9"),
    ("Rose", "#e64895"),
)


def swatch_texture(rgb):
    return Gdk.MemoryTexture.new(1, 1, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(rgb), 3)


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
        self.opacity.add_css_class("panel-appearance-scale")
        self.opacity.set_value(panel.settings.panel_opacity)
        self.opacity.set_hexpand(True)
        self.opacity.set_draw_value(True)
        self.opacity.set_value_pos(Gtk.PositionType.RIGHT)
        self.opacity.set_format_value_func(lambda _, value: f"{value:.0f}%")
        self.opacity.update_property([Gtk.AccessibleProperty.LABEL], ["Opacity"])
        self.opacity_handler = self.opacity.connect("value-changed", self.change_opacity)
        opacity_row.append(self.opacity)

        frame_row = Gtk.Box(spacing=8)
        self.append(frame_row)
        self.chooser = self.build_color_chooser()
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

    def build_color_chooser(self):
        palette = Gtk.Grid(column_spacing=8, row_spacing=6, margin_start=8, margin_end=8, margin_top=8, margin_bottom=8)
        presets = Gtk.Box(spacing=4)
        palette.attach(presets, 0, 0, 2, 1)
        for label, color in FRAME_COLORS:
            button = self.panel.button(label, lambda color=color: self.set_color(color))
            button.add_css_class("panel-color-preset")
            button.set_child(Gtk.Picture(paintable=swatch_texture(bytes.fromhex(color[1:])),
                                         width_request=15, height_request=15))
            presets.append(button)
        self.channels = []
        for row, name in enumerate(("Red", "Green", "Blue"), start=1):
            palette.attach(Gtk.Label(label=name, xalign=0), 0, row, 1, 1)
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 255, 1)
            scale.add_css_class("panel-appearance-scale")
            scale.set_hexpand(True)
            scale.set_draw_value(True)
            scale.set_value_pos(Gtk.PositionType.RIGHT)
            scale.update_property([Gtk.AccessibleProperty.LABEL], [name])
            self.channels.append((scale, scale.connect("value-changed", self.change_color)))
            palette.attach(scale, 1, row, 1, 1)
        return palette

    def sync(self, workspace):
        self.panel.set_opacity(workspace.panel_opacity / 100)
        if self.opacity.get_value() != workspace.panel_opacity:
            with self.opacity.handler_block(self.opacity_handler):
                self.opacity.set_value(workspace.panel_opacity)
        self.render_color(workspace.panel_frame_color)

    def change_opacity(self, scale):
        workspace = self.panel.settings
        workspace.panel_opacity = round(scale.get_value())
        self.panel.set_opacity(workspace.panel_opacity / 100)
        self.queue_save()

    def change_color(self, _scale):
        rgb = bytes(round(channel.get_value()) for channel, _ in self.channels)
        self.set_color("#" + rgb.hex())

    def set_color(self, value):
        workspace = self.panel.settings
        if workspace.panel_frame_color == value:
            return
        workspace.panel_frame_color = value
        self.render_color(value)
        self.queue_save()

    def render_color(self, value):
        if self.frame_color == value:
            return
        self.frame_color = value
        self.reset.set_sensitive(bool(value))
        css = f"window.control-panel {{ border: 2px solid {value}; }}" if value else ""
        self.provider.load_from_data(css.encode())
        rgb = bytes.fromhex(value[1:] if value else "323238")
        for (channel, handler), component in zip(self.channels, rgb):
            if channel.get_value() != component:
                with channel.handler_block(handler):
                    channel.set_value(component)
        self.swatch.set_paintable(swatch_texture(rgb))

    def queue_save(self):
        if self.save_source is not None:
            GLib.source_remove(self.save_source)
        self.save_source = GLib.timeout_add(250, self.save)

    def save(self):
        self.save_source = None
        self.panel.owner.save()
        return GLib.SOURCE_REMOVE

    def flush(self, *, save=True):
        if self.save_source is not None:
            GLib.source_remove(self.save_source)
            self.save_source = None
            if save:
                self.panel.owner.save()
