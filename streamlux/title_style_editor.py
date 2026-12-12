"""GTK controls and preview typography for key titles."""

from functools import cache

from gi.repository import Gdk, GObject, Gtk, Pango

from .title_style import (
    FONT_STYLES,
    MAX_FONT_SIZE,
    MAX_OUTLINE_WIDTH,
    MIN_FONT_SIZE,
    POSITIONS,
    TitleStyle,
)

UNDERLINES = (None, False, True)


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
        self.family = Gtk.Entry(text=style.family or "", placeholder_text="Default font", max_length=128, width_chars=10)
        self.font_style = Gtk.DropDown.new_from_strings(["Default", *FONT_STYLES])
        self.font_style.set_selected(FONT_STYLES.index(style.font_style) + 1 if style.font_style is not None else 0)
        self.underline = Gtk.DropDown.new_from_strings(["Default", "Off", "On"])
        self.underline.set_selected(UNDERLINES.index(style.underline))
        self.custom_outline = Gtk.CheckButton(label="Custom outline", active=style.outline is not None)
        self.outline = Gtk.SpinButton.new_with_range(0, MAX_OUTLINE_WIDTH, 1)
        self.outline.set_value(style.outline or 0)
        self.custom_outline.bind_property("active", self.outline, "sensitive", GObject.BindingFlags.SYNC_CREATE)
        self.add_row(content, 3, "Font family", self.family)
        self.add_row(content, 4, "Font style", self.font_style)
        self.add_row(content, 5, "Underline", self.underline)
        self.add_row(content, 6, "Outline", self.outline, self.custom_outline)
        reset = Gtk.Button(label="Reset title appearance", css_classes=["quiet"], halign=Gtk.Align.START)
        reset.connect("clicked", self.reset)
        content.attach(reset, 0, 7, 2, 1)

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
        self.family.set_text("")
        self.font_style.set_selected(0)
        self.underline.set_selected(0)
        self.custom_outline.set_active(False)
        self.outline.set_value(0)

    def read(self):
        index = self.position.get_selected()
        font_index = self.font_style.get_selected()
        rgba = self.color.get_rgba()
        color = "#{:02x}{:02x}{:02x}".format(*(round(channel * 255) for channel in (rgba.red, rgba.green, rgba.blue)))
        return TitleStyle.from_data({
            "position": POSITIONS[index - 1] if 1 <= index <= len(POSITIONS) else None,
            "size": self.size.get_value_as_int() if self.custom_size.get_active() else None,
            "color": color if self.color_set or color != "#ffffff" else None,
            "family": self.family.get_text(),
            "font_style": FONT_STYLES[font_index - 1] if 1 <= font_index <= len(FONT_STYLES) else None,
            "underline": UNDERLINES[self.underline.get_selected()],
            "outline": self.outline.get_value_as_int() if self.custom_outline.get_active() else None,
        })


@cache
def _outline_styles(display):
    rules = []
    for width in range(1, 4):
        offsets = ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1))
        shadows = ", ".join(f"{width * x}px {width * y}px 0 black" for x, y in offsets)
        rules.append(f".title-outline-{width} {{ text-shadow: {shadows}; }}")
    provider = Gtk.CssProvider()
    provider.load_from_data("\n".join(rules).encode())
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def style_preview_title(label, style):
    if style is None:
        return
    attrs = Pango.AttrList()
    if style.color:
        channels = (int(style.color[offset:offset + 2], 16) * 257 for offset in (1, 3, 5))
        attrs.insert(Pango.attr_foreground_new(*channels))
    if style.size:
        attrs.insert(Pango.attr_size_new_absolute(min(style.size, 32) * Pango.SCALE))
    if style.family:
        attrs.insert(Pango.attr_family_new(style.family))
    if style.font_style:
        attrs.insert(Pango.attr_weight_new(Pango.Weight.BOLD if "Bold" in style.font_style else Pango.Weight.NORMAL))
        attrs.insert(Pango.attr_style_new(Pango.Style.ITALIC if "Italic" in style.font_style else Pango.Style.NORMAL))
    if style.underline is not None:
        attrs.insert(Pango.attr_underline_new(Pango.Underline.SINGLE if style.underline else Pango.Underline.NONE))
    if style.outline:
        _outline_styles(label.get_display())
        label.add_css_class(f"title-outline-{min(style.outline, 3)}")
    label.set_attributes(attrs)
