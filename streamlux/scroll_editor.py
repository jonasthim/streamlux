from gi.repository import Gtk

from .scroll import MAX_WHEEL_STEPS, WHEEL_DIRECTIONS, wheel_steps


class ScrollField(Gtk.Box):
    def __init__(self, value, settings):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.append(Gtk.Label(label="Scroll direction", xalign=0, css_classes=["field-label"]))
        self.directions = tuple(WHEEL_DIRECTIONS)
        self.direction = Gtk.DropDown.new_from_strings([name.title() for name in self.directions])
        self.direction.set_selected(self.directions.index(value) if value in self.directions else 1)
        self.direction.update_property([Gtk.AccessibleProperty.LABEL], ["Scroll direction"])
        self.append(self.direction)
        self.append(Gtk.Label(label="Wheel steps per press or detent", xalign=0, wrap=True,
                              css_classes=["field-label"]))
        self.steps = Gtk.SpinButton.new_with_range(1, MAX_WHEEL_STEPS, 1)
        try:
            self.steps.set_value(wheel_steps(settings))
        except ValueError:
            self.steps.set_value(1)
        self.steps.update_property([Gtk.AccessibleProperty.LABEL], ["Wheel steps per press or detent"])
        self.append(self.steps)

    def read(self):
        self.steps.update()
        return self.directions[self.direction.get_selected()], {"wheel_steps": self.steps.get_value_as_int()}
