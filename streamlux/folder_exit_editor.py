"""GTK editor for folder return options."""

from gi.repository import Gtk

from .folder_exit import MAX_EXIT_MS, STAY_IN_FOLDER


class FolderExitField(Gtk.Box):
    def __init__(self, value, *, action=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        names = ["Stay in folder", "Return to parent after action"]
        if action:
            names.insert(0, "Follow folder setting")
        self.off = STAY_IN_FOLDER if action else None
        self.return_index = len(names) - 1
        self.mode = Gtk.DropDown.new_from_strings(names)
        self.mode.update_property([Gtk.AccessibleProperty.LABEL], ["Folder exit"])
        if value is not None and value >= 0:
            self.mode.set_selected(self.return_index)
        else:
            self.mode.set_selected(self.return_index - 1 if value == self.off else 0)
        self.append(self.mode)
        self.delay_fields = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        delay_label = Gtk.Label(label="Delay in seconds", xalign=0)
        delay_label.add_css_class("field-label")
        self.delay_fields.append(delay_label)
        self.delay = Gtk.SpinButton.new_with_range(0, MAX_EXIT_MS / 1000, .1)
        self.delay.set_digits(3)
        self.delay.set_value(max(0, value or 0) / 1000)
        self.delay.update_property([Gtk.AccessibleProperty.LABEL], ["Folder exit delay in seconds"])
        self.delay_fields.append(self.delay)
        self.append(self.delay_fields)
        self.mode.connect("notify::selected", self.update_delay)
        self.update_delay()

    def update_delay(self, *_):
        self.delay_fields.set_visible(self.mode.get_selected() == self.return_index)

    def read(self):
        selected = self.mode.get_selected()
        if selected == self.return_index:
            self.delay.update()
            return round(self.delay.get_value() * 1000)
        return self.off if selected == self.return_index - 1 else None
