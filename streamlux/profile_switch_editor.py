"""GTK fields shared by direct, gesture, and sequence profile switches."""

from collections import Counter

from gi.repository import Gtk

from .model import Binding
from .profile_switch import switch_deck_id, switch_page_id, switch_profile_target


class ProfileSwitchField(Gtk.Box):
    def __init__(self, owner, binding):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self.binding = binding if binding.kind == "switch_profile" else Binding("switch_profile")
        self.profiles = tuple(owner.workspace.profiles)
        preferred = switch_deck_id(self.binding.settings)
        decks = owner.profile_switch_decks()
        if preferred and preferred not in decks:
            decks[preferred] = "Saved deck unavailable"
        self.device_ids = [None, "", *decks]
        self.device = self.picker("Destination deck", ["Choose a deck", "Deck that runs this action", *decks.values()])
        self.device.set_selected(self.device_ids.index(preferred))
        if preferred is None:
            self.original_destination("Original deck", self.binding.settings.get("shared_deck_name"))
        titles = Counter(profile.name for profile in self.profiles)
        self.profile = self.picker("Destination profile", ["Choose a profile", *(
            profile.name if titles[profile.name] == 1 else f"{profile.name} · {profile.id[:6]}"
            for profile in self.profiles
        )])
        target = switch_profile_target(self.binding, self.profiles)
        self.profile.set_selected(self.profiles.index(target) + 1 if target else 0)
        if target is None:
            self.original_destination("Original profile", self.binding.settings.get("shared_profile_name"))
        self.page = self.picker("Destination page", [])
        self.page_ids = []
        self.load_pages(switch_page_id(self.binding, target) if target else "")
        self.initial_selection = self.selection()
        self.profile.connect("notify::selected", lambda *_: self.load_pages(""))

    def picker(self, title, labels):
        caption = Gtk.Label(label=title, xalign=0)
        caption.add_css_class("field-label")
        self.append(caption)
        picker = Gtk.DropDown.new_from_strings(labels)
        picker.update_property([Gtk.AccessibleProperty.LABEL], [title])
        self.append(picker)
        return picker

    def original_destination(self, title, value):
        if isinstance(value, str) and value:
            label = Gtk.Label(label=f"{title} · {value}", xalign=0, wrap=True)
            label.add_css_class("subtle")
            self.append(label)

    def chosen_profile(self):
        index = self.profile.get_selected()
        return self.profiles[index - 1] if 1 <= index <= len(self.profiles) else None

    def selection(self):
        return self.device.get_selected(), self.profile.get_selected(), self.page.get_selected()

    def load_pages(self, initial):
        profile = self.chosen_profile()
        pages = profile.pages if profile else ()
        names = Counter(page.name for page in pages)
        self.page_ids = ["", *(page.id for page in pages)]
        labels = ["Saved page", *(
            page.name if names[page.name] == 1 else f"{page.name} · {index + 1}"
            for index, page in enumerate(pages)
        )]
        self.page.set_model(Gtk.StringList.new(labels))
        self.page.set_sensitive(profile is not None)
        self.page.set_selected(self.page_ids.index(initial) if initial in self.page_ids else Gtk.INVALID_LIST_POSITION)

    def read(self, *, validate=False):
        profile = self.chosen_profile()
        device = self.device_ids[self.device.get_selected()]
        index = self.page.get_selected()
        has_destination = self.binding.value or self.binding.settings.keys() & {
            "ProfileUUID", "DeviceUUID", "PageIndex", "shared_profile_name", "shared_deck_name",
        }
        if (has_destination and self.selection() == self.initial_selection
                and (device is None or profile is None or index >= len(self.page_ids))):
            return self.binding.value, self.binding.settings.copy()
        if validate:
            if device is None:
                raise ValueError("Choose a destination deck")
            if profile is None:
                raise ValueError("Choose a destination profile")
            if index >= len(self.page_ids):
                raise ValueError("Choose a destination page or use the saved page")
        settings = self.binding.settings.copy()
        if device is not None:
            settings["target_deck"] = device
            settings.pop("shared_deck_name", None)
        if profile and index < len(self.page_ids):
            settings["target_page"] = self.page_ids[index]
            settings.pop("shared_profile_name", None)
        return (profile.id if profile else self.binding.value), settings
