"""Choose an installed HTTP or HTTPS handler for a website action."""

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk


class BrowserField(Gtk.Box):
    def __init__(self, settings):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.settings = settings
        self.choices = ()
        self.available = set()
        self.append(Gtk.Label(label="Browser", xalign=0, css_classes=["field-label"]))
        self.picker = Gtk.DropDown()
        self.picker.update_property([Gtk.AccessibleProperty.LABEL], ["Browser"])
        self.append(self.picker)

    def show_for_website(self, visible):
        if visible and not self.choices:
            browsers = {app.get_id(): app.get_display_name()
                        for scheme in ("http", "https")
                        for app in Gio.AppInfo.get_all_for_type(f"x-scheme-handler/{scheme}")
                        if app.get_id() and app.supports_uris()}
            entries = [("", "System default"), *sorted(browsers.items(), key=lambda item: (item[1].casefold(), item[0]))]
            self.available = {value for value, _ in entries}
            target = self.settings.get("browser_id", "")
            original = self.settings.get("browser")
            if "browser_id" not in self.settings and original:
                target = None
                entries.insert(0, (None, "Choose a Linux browser"))
                if isinstance(original, str):
                    self.picker.set_tooltip_text(original)
            elif not isinstance(target, str) or target not in self.available:
                entries.insert(0, (target, "Saved browser unavailable"))
            self.choices = tuple(value for value, _ in entries)
            self.picker.set_model(Gtk.StringList.new([label for _, label in entries]))
            self.picker.set_selected(self.choices.index(target))
        self.set_visible(visible)

    def read(self, *, validate=False):
        index = self.picker.get_selected()
        selected = self.choices[index] if index < len(self.choices) else None
        if not isinstance(selected, str) or selected not in self.available:
            if validate:
                raise ValueError("Choose a Linux browser or System default for this website")
            return {}
        if selected or self.settings.get("browser") or "browser_id" in self.settings:
            return {"browser_id": selected}
        return {}
