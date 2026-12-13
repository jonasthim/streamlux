"""Deck picker shared by Sleep actions and sequence steps."""

from gi.repository import Gtk

from .sleep_target import ALL_DECKS, SLEEP_TARGET, sleep_target


class SleepTargetField(Gtk.Box):
    def __init__(self, owner, binding):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        settings = binding.settings if binding.kind == "sleep_deck" else {}
        preferred = sleep_target(settings)
        targets = {"": "This deck", ALL_DECKS: "All connected decks", **owner.deck_target_choices(displays_only=True)}
        if preferred not in targets:
            targets = {**targets, preferred: "Choose a local deck" if preferred is None else "Saved deck unavailable"}
        self.targets = tuple(targets)
        self.append(Gtk.Label(label="Deck to sleep", xalign=0, css_classes=["field-label"]))
        self.picker = Gtk.DropDown.new_from_strings(list(targets.values()))
        self.picker.update_property([Gtk.AccessibleProperty.LABEL], ["Deck to sleep"])
        self.picker.set_selected(self.targets.index(preferred))
        self.append(self.picker)

    def read(self):
        return {SLEEP_TARGET: self.targets[self.picker.get_selected()]}
