"""Topic picker shared by tutorial bindings and sequence steps."""

from gi.repository import Gtk

from .tutorials import TUTORIALS


class TutorialField(Gtk.Box):
    def __init__(self, value):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self.topics = tuple(TUTORIALS)
        caption = "Help topic"
        self.append(Gtk.Label(label=caption, xalign=0, css_classes=["field-label"]))
        self.picker = Gtk.DropDown.new_from_strings([title for title, _ in TUTORIALS.values()])
        self.picker.update_property([Gtk.AccessibleProperty.LABEL], [caption])
        self.picker.set_selected(self.topics.index(value) if value in TUTORIALS else 0)
        self.append(self.picker)

    def read(self):
        return self.topics[self.picker.get_selected()]
