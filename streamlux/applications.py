"""Choose and launch applications registered with the Linux desktop."""

from collections import Counter

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk

from .actions import focus_existing_window

try:
    gi.require_version("GioUnix", "2.0")
    from gi.repository import GioUnix
except (ImportError, ValueError):
    GioUnix = Gio


def desktop_application(application_id):
    if not application_id.endswith(".desktop") or "/" in application_id or "\x00" in application_id:
        return None
    try:
        return GioUnix.DesktopAppInfo.new(application_id)
    except TypeError:
        # Some PyGObject versions raise when the GIO constructor returns NULL.
        return None


class ApplicationFocusField(Gtk.CheckButton):
    def __init__(self, binding):
        active = binding.kind == "app" and focus_existing_window(binding.settings)
        super().__init__(label="Bring an existing window to the front", active=active)
        self.initial = active

    def changes(self):
        active = self.get_active()
        return {"focus_existing": active} if active != self.initial else {}


class ApplicationChooser(Gtk.Dialog):
    def __init__(self, owner, selected, query=""):
        super().__init__(transient_for=owner, title="Choose application", modal=True,
                         default_width=460, default_height=420)
        self.add_css_class("streamlux")
        self.selected = selected
        self.search = Gtk.SearchEntry(placeholder_text="Search installed applications")
        self.search.set_text(query)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content.add_css_class("dialog-body")
        content.append(self.search)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        content.append(scroll)
        self.get_content_area().append(content)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        self.connect("response", lambda *_: self.destroy())

        results = Gtk.ListBox()
        results.add_css_class("application-results")
        results.set_placeholder(Gtk.Label(label="No matching applications", xalign=0))
        scroll.set_child(results)
        apps = sorted((app for app in Gio.AppInfo.get_all() if app.get_id() and app.should_show()),
                      key=lambda app: (app.get_display_name().casefold(), app.get_id()))
        names = Counter(app.get_display_name() for app in apps)
        self.rows = []
        for app in apps:
            row = Gtk.ListBoxRow()
            row.application = app
            row.terms = " ".join((app.get_display_name(), app.get_id(), app.get_executable() or "",
                                  app.get_description() or "", *(app.get_keywords() or []))).casefold()
            item = Gtk.Box(spacing=10, margin_top=5, margin_bottom=5, margin_start=6, margin_end=6)
            icon = Gtk.Image(pixel_size=24)
            if app_icon := app.get_icon():
                icon.set_from_gicon(app_icon)
            else:
                icon.set_from_icon_name("application-x-executable-symbolic")
            item.append(icon)
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            labels.append(Gtk.Label(label=app.get_display_name(), xalign=0))
            if names[app.get_display_name()] > 1:
                caption = Gtk.Label(label=app.get_id(), xalign=0)
                caption.add_css_class("subtle")
                labels.append(caption)
            item.append(labels)
            row.set_child(item)
            results.append(row)
            self.rows.append(row)

        results.set_filter_func(self.matches)
        results.connect("row-activated", lambda _, row: self.choose(row))
        self.search.connect("changed", lambda _: results.invalidate_filter())
        self.search.connect("activate", self.choose_first)
        self.set_focus(self.search)

    def matches(self, row):
        return all(word in row.terms for word in self.search.get_text().casefold().split())

    def choose_first(self, _entry):
        if row := next((row for row in self.rows if self.matches(row)), None):
            self.choose(row)

    def choose(self, row):
        self.selected(row.application)
        self.destroy()


class ApplicationField(Gtk.Button):
    def __init__(self, owner, application_id="", *, suggested_name=""):
        super().__init__()
        self.owner = owner
        self.application_id = application_id
        self.suggested_name = suggested_name if isinstance(suggested_name, str) else ""
        self.application_name = ""
        self.add_css_class("quiet")
        self.connect("clicked", self.open)
        if app := desktop_application(application_id):
            self.set_application(app)
        elif application_id:
            self.set_label(f"{application_id} (unavailable)")
        else:
            self.set_label("Choose application")

    def open(self, _button):
        ApplicationChooser(self.owner, self.set_application,
                           self.suggested_name if not self.application_id else "").present()

    def set_application(self, app):
        self.application_id = app.get_id()
        self.application_name = app.get_display_name()
        self.set_label(self.application_name)
        self.set_tooltip_text(self.application_id)
