"""Find pages and saved assignments without running their actions."""

from dataclasses import dataclass

from gi.repository import Gdk, Gtk

from .actions import ACTIONS, APPLICATION_ACTIONS
from .model import Page, Profile
from .profile_controls import ControlLocation, profile_controls


@dataclass(frozen=True)
class SearchResult:
    profile: Profile
    page: Page
    title: str
    description: str
    terms: str
    control: ControlLocation | None = None


def parent_names(page, pages):
    names = []
    seen = {page.id}
    while page.parent and page.parent not in seen and (parent := pages.get(page.parent)) is not None:
        names.append(parent.name)
        seen.add(parent.id)
        page = parent
    return tuple(reversed(names))


def workspace_results(profiles, plugins):
    for profile in profiles:
        pages = {page.id: page for page in (*profile.pages, profile.pinned)}
        paths = {page.id: " / ".join((profile.name, *parent_names(page, pages))) for page in pages.values()}
        for page in profile.pages:
            description = paths[page.id]
            yield SearchResult(profile, page, page.name, description, f"{description} {page.name}".casefold())
        for control, _, binding in profile_controls(profile):
            plugin_name = plugins.action_name(binding.value) if binding.kind == "plugin" else None
            kind = plugin_name or ACTIONS.get(binding.kind, ("Page indicator",))[0]
            app = binding.settings.get("app_name") if binding.kind in APPLICATION_ACTIONS else None
            title = binding.title.strip() or (app if isinstance(app, str) else "") or kind
            description = f"{paths[control.page.id]} / {control.location}"
            if binding.kind == "hotkey" and binding.value:
                description += f" · {binding.value}"
            terms = f"{title} {kind} {description}".casefold()
            yield SearchResult(profile, control.page, title, description, terms, control)


class WorkspaceSearch(Gtk.Window):
    def __init__(self, owner, results, open_result):
        super().__init__(transient_for=owner, modal=True, destroy_with_parent=True, title="Search workspace",
                         default_width=540, default_height=400, css_classes=["streamlux"])
        self.set_titlebar(Gtk.HeaderBar(css_classes=["topbar"]))
        self.entries = tuple(results)
        self.open_result = open_result
        self.matches = []
        self.search = Gtk.SearchEntry(placeholder_text="Search profiles, pages and actions")
        self.search.update_property([Gtk.AccessibleProperty.LABEL], ["Search profiles, pages and actions"])
        self.model = Gtk.StringList.new([])
        self.selection = Gtk.SingleSelection.new(self.model)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self.setup_row)
        factory.connect("bind", self.bind_row)
        self.results = Gtk.ListView(model=self.selection, factory=factory, single_click_activate=True,
                                    css_classes=["finder-results"])
        self.scroller = Gtk.ScrolledWindow(child=self.results, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.empty = Gtk.Label(label="No matching profiles, pages or actions", xalign=0, css_classes=["subtle"])
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["dialog-body"])
        content.append(self.search)
        content.append(self.empty)
        content.append(self.scroller)
        self.set_child(content)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.navigate_results)
        self.add_controller(keys)
        self.search.connect("changed", self.filter_results)
        self.search.connect("activate", lambda _: self.activate_result(self.results, self.selection.get_selected()))
        self.results.connect("activate", self.activate_result)
        self.filter_results()
        self.set_focus(self.search)

    @staticmethod
    def setup_row(_factory, item):
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, css_classes=["finder-row"])
        row.append(Gtk.Label(xalign=0, ellipsize=3))
        location = Gtk.Label(xalign=0, ellipsize=3, css_classes=["subtle"], has_tooltip=True)
        location.connect("query-tooltip", WorkspaceSearch.location_tooltip)
        row.append(location)
        item.set_child(row)

    @staticmethod
    def location_tooltip(label, _x, _y, _keyboard_mode, tooltip):
        if label.get_layout().is_ellipsized():
            tooltip.set_text(label.get_text())
            return True
        return False

    def bind_row(self, _factory, item):
        result = self.matches[item.get_position()]
        row = item.get_child()
        row.get_first_child().set_text(result.title)
        row.get_last_child().set_text(result.description)

    def filter_results(self, *_):
        text = self.search.get_text().casefold().strip()
        words = text.split()
        self.matches = [entry for entry in self.entries
                        if all(word in entry.terms for word in words) and (words or entry.control is None)]
        if words:
            self.matches.sort(key=lambda result: (text != result.title.casefold(), text not in result.title.casefold()))
        self.model.splice(0, self.model.get_n_items(), [entry.title for entry in self.matches])
        self.selection.set_selected(0 if self.matches else Gtk.INVALID_LIST_POSITION)
        self.empty.set_visible(not self.matches)
        self.scroller.set_visible(bool(self.matches))

    def navigate_results(self, _controller, key, _keycode, _state):
        if key == Gdk.KEY_Escape:
            self.close()
            return True
        focus = self.get_focus()
        if (key in {Gdk.KEY_Up, Gdk.KEY_Down} and self.matches
                and (focus is self.search or focus is not None and focus.is_ancestor(self.search))):
            direction = 1 if key == Gdk.KEY_Down else -1
            index = min(max(self.selection.get_selected() + direction, 0), len(self.matches) - 1)
            self.selection.set_selected(index)
            if hasattr(self.results, "scroll_to"):
                self.results.scroll_to(index, Gtk.ListScrollFlags(0), None)
            return True
        return False

    def activate_result(self, _list, position):
        if 0 <= position < len(self.matches):
            result = self.matches[position]
            self.close()
            self.open_result(result)
