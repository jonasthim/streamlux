"""GTK controls and preview typography for key titles."""

from gi.repository import Gdk, GObject, Gtk, Pango

from .title_style import MAX_FONT_SIZE, MIN_FONT_SIZE, POSITIONS, TitleStyle


class TitleStyleField(Gtk.Expander):
    def __init__(self, style):
        super().__init__(label="Title appearance")
        self.add_css_class("title-appearance")
        style = style or TitleStyle()
        content = Gtk.Grid(column_spacing=12, row_spacing=6, margin_top=6)
        self.set_child(content)
        self.position = Gtk.DropDown.new_from_strings(["Default", "Top", "Center", "Bottom"])
        self.position.set_selected(POSITIONS.index(style.position) + 1 if style.position else 0)
        self.custom_size = Gtk.CheckButton(label="Custom size", active=style.size is not None)
        self.size = Gtk.SpinButton.new_with_range(MIN_FONT_SIZE, MAX_FONT_SIZE, 1)
        self.size.set_value(style.size or 12)
        self.custom_size.bind_property("active", self.size, "sensitive", GObject.BindingFlags.SYNC_CREATE)
        self.color = Gtk.ColorButton()
        self.color.set_title("Choose title color")
        self.color_set = style.color is not None
        self.set_color(style.color or "#ffffff")
        self.color.connect("color-set", self.set_color_explicit)
        self.add_row(content, 0, "Position", self.position)
        self.add_row(content, 1, "Size", self.size, self.custom_size)
        self.add_row(content, 2, "Color", self.color)
        reset = Gtk.Button(label="Reset title appearance", css_classes=["quiet"], halign=Gtk.Align.START)
        reset.connect("clicked", self.reset)
        content.attach(reset, 0, 3, 2, 1)

    @staticmethod
    def add_row(grid, row, name, control, label=None):
        label = label or Gtk.Label(label=name, xalign=0, css_classes=["field-label"])
        grid.attach(label, 0, row, 1, 1)
        grid.attach(control, 1, row, 1, 1)
        control.set_halign(Gtk.Align.FILL)
        control.update_property([Gtk.AccessibleProperty.LABEL], [f"Title {name.lower()}"])

    def set_color(self, value):
        rgba = Gdk.RGBA()
        rgba.parse(value)
        self.color.set_rgba(rgba)

    def set_color_explicit(self, _):
        self.color_set = True

    def reset(self, _):
        self.position.set_selected(0)
        self.custom_size.set_active(False)
        self.size.set_value(12)
        self.set_color("#ffffff")
        self.color_set = False

    def read(self):
        index = self.position.get_selected()
        rgba = self.color.get_rgba()
        color = "#{:02x}{:02x}{:02x}".format(*(round(channel * 255) for channel in (rgba.red, rgba.green, rgba.blue)))
        return TitleStyle.from_data({
            "position": POSITIONS[index - 1] if 1 <= index <= len(POSITIONS) else None,
            "size": self.size.get_value_as_int() if self.custom_size.get_active() else None,
            "color": color if self.color_set or color != "#ffffff" else None,
        })


def style_preview_title(label, style):
    if style is None:
        return
    attrs = Pango.AttrList()
    if style.color:
        channels = (int(style.color[offset:offset + 2], 16) * 257 for offset in (1, 3, 5))
        attrs.insert(Pango.attr_foreground_new(*channels))
    if style.size:
        attrs.insert(Pango.attr_size_new_absolute(min(style.size, 32) * Pango.SCALE))
    label.set_attributes(attrs)
