"""Window placement control shared by the action editors."""

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from .window_layout import LAYOUTS


class WindowLayoutPicker(Gtk.DropDown):
    def __init__(self, value):
        labels = Gtk.StringList.new(tuple(LAYOUTS.values()))
        super().__init__(model=labels)
        self.choices = tuple(LAYOUTS)
        self.set_selected(self.choices.index(value) if value in LAYOUTS else Gtk.INVALID_LIST_POSITION)
        self.update_property([Gtk.AccessibleProperty.LABEL], ["Window placement"])

    def read(self, *, validate=False):
        selected = self.get_selected()
        if selected < len(self.choices):
            return self.choices[selected]
        if validate:
            raise ValueError("Choose a placement for the focused window")
        return ""
