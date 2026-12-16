"""Browse compatible native and installed SDK actions without changing bindings."""

from collections import defaultdict
from dataclasses import dataclass

from gi.repository import Gdk, GObject, Gtk, Pango

from .actions import ACTION_CATEGORIES, ACTION_CATEGORY, ACTIONS, MEDIA_PLAYER_ACTIONS


@dataclass(frozen=True)
class ActionChoice:
    name: str
    icon: str
    category: str
    keywords: str
    plugin: str = ""


def action_choice(kind, action, name, plugins):
    _label, icon, _color, _value = ACTIONS.get(kind, ACTIONS["unavailable"])
    if kind == "plugin" and (plugin := plugins.actions.get(action)) is not None:
        return ActionChoice(name, icon, plugin.category or plugin.name, f"{plugin.name} {action} plugin", plugin.identity)
    category = ACTION_CATEGORY.get(kind, "" if kind == "empty" else "Imported actions")
    keywords = f"{kind.replace('_', ' ')} {action}"
    if kind in (*MEDIA_PLAYER_ACTIONS, "media_dial", "media_rack"):
        keywords += " Spotify MPRIS"
    if kind == "media_dial":
        keywords += " track transport seek volume repeat shuffle"
    if kind == "media_rack":
        keywords += " Deck"
    if kind == "media_cover":
        keywords += " album cover art"
    if kind == "claude_usage":
        keywords += " session output tokens input context running waiting"
    if kind == "audio_mixer":
        keywords += " Volume Deck Plus per-app volume pin hide channels"
    if kind == "audio_device":
        keywords += " microphone recording input playback output mute"
    if kind == "audio_output_cycle":
        keywords += " Volume Deck Plus switch output speaker headphones"
    return ActionChoice(name, icon, category, keywords)


def action_face(choice, *, title=None, tooltip=False):
    content = Gtk.Box(spacing=8)
    content.append(Gtk.Image(icon_name=choice.icon, pixel_size=16))
    text = Gtk.Label(label=title or choice.name, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
    if tooltip:
        text.set_tooltip_text(choice.name)
    content.append(text)
    return content


class ActionPicker(Gtk.Box):
    selected = GObject.Property(type=int, default=0)

    def __init__(self, choices, selected, title="Action", *, install=None, marketplace=None):
        super().__init__()
        self.choices = choices
        self.selected = selected
        self.groups = []
        self.open_groups = None
        self.menu = Gtk.MenuButton(hexpand=True)
        self.menu.add_css_class("quiet")
        self.menu.update_property([Gtk.AccessibleProperty.LABEL], [title])
        self.menu.set_always_show_arrow(True)
        self.append(self.menu)
        self.connect("notify::selected", self._render_selected)
        self._render_selected()

        self.popover = Gtk.Popover()
        self.popover.add_css_class("action-picker-popover")
        self.menu.set_popover(self.popover)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, width_request=330)
        content.add_css_class("action-picker")
        self.popover.set_child(content)
        self.search = Gtk.SearchEntry(placeholder_text="Search actions")
        content.append(self.search)
        self.search.connect("changed", self._filter)
        self.search.connect("activate", self._activate_search)
        navigation = Gtk.EventControllerKey()
        navigation.connect("key-pressed", self._search_key)
        self.search.add_controller(navigation)
        self.popover.connect("map", lambda *_: self.search.grab_focus())
        self.popover.connect("closed", lambda *_: self.search.set_text(""))

        groups = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                                    max_content_height=365)
        scroll.set_child(groups)
        content.append(scroll)
        self.no_results = Gtk.Label(label="No matching actions", xalign=0)
        self.no_results.add_css_class("muted")
        self.no_results.set_visible(False)
        groups.append(self.no_results)
        entries = defaultdict(list)
        for index, choice in enumerate(choices):
            entries[choice.plugin, choice.category].append((index, choice))
        priority = {name: index for index, name in enumerate(("", *ACTION_CATEGORIES, "Imported actions"))}
        for (plugin, category), items in sorted(entries.items(), key=lambda entry: (
                bool(entry[0][0]), priority.get(entry[0][1], len(priority)), entry[0][1].casefold(), entry[0][0])):
            rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            if category:
                caption = f"{category} (plugin)" if plugin else category
                heading = Gtk.Expander(label=caption, expanded=any(i == selected for i, _ in items))
                heading.add_css_class("action-picker-group")
                heading.set_child(rows)
                groups.append(heading)
            else:
                heading = None
                groups.append(rows)
            buttons = []
            for index, choice in items:
                row = Gtk.Button(child=action_face(choice, tooltip=True))
                row.add_css_class("flat")
                row.add_css_class("action-picker-row")
                row.connect("clicked", lambda _, i=index: self._choose(i))
                rows.append(row)
                haystack = f"{choice.name} {choice.category} {choice.keywords}".casefold()
                buttons.append((index, row, haystack))
            self.groups.append((heading, buttons))

        if install is not None and marketplace is not None:
            content.append(Gtk.Separator())
            footer = Gtk.Box(spacing=6, homogeneous=True)
            footer.add_css_class("action-picker-footer")
            for caption, handler in (("Install plugin…", install), ("Browse Marketplace", marketplace)):
                link = Gtk.Button(label=caption)
                link.add_css_class("flat")
                link.connect("clicked", lambda _, callback=handler: self._open_plugin_action(callback))
                footer.append(link)
            content.append(footer)

    def get_selected(self):
        return self.selected

    def set_selected(self, index):
        if self.selected != index:
            self.selected = index

    def grab_focus(self):
        return self.menu.grab_focus()

    def _render_selected(self, *_):
        choice = self.choices[self.selected]
        self.menu.set_child(action_face(choice, title="Choose action…" if not choice.category else None))
        self.menu.set_tooltip_text(choice.name)
        self.menu.update_property([Gtk.AccessibleProperty.DESCRIPTION], [choice.name])

    def _choose(self, index):
        self.popover.popdown()
        self.set_selected(index)

    def _open_plugin_action(self, callback):
        self.popover.popdown()
        callback()

    def _filter(self, entry):
        terms = entry.get_text().casefold().split()
        if terms and self.open_groups is None:
            self.open_groups = {heading for heading, _ in self.groups if heading and heading.get_expanded()}
        found = False
        for heading, buttons in self.groups:
            matched = False
            for _, row, haystack in buttons:
                visible = all(term in haystack for term in terms)
                row.set_visible(visible)
                matched |= visible
            found |= matched
            if heading is not None:
                heading.set_visible(matched)
                if terms or self.open_groups is not None:
                    heading.set_expanded(bool(terms) or heading in self.open_groups)
        if not terms:
            self.open_groups = None
        self.no_results.set_visible(not found)

    def _activate_search(self, _entry):
        if self.search.get_text().strip() and (match := self._first_visible()):
            self._choose(match[0])

    def _search_key(self, _controller, key, _hardware_code, _mods):
        if key == Gdk.KEY_Down and (match := self._first_visible()):
            return match[1].grab_focus()
        return False

    def _first_visible(self):
        query = self.search.get_text().strip().casefold()
        first = None
        for heading, buttons in self.groups:
            if heading is not None and not (heading.get_visible() and heading.get_expanded()):
                continue
            for index, row, _ in buttons:
                if row.get_visible():
                    if self.choices[index].name.casefold() == query:
                        return index, row
                    if first is None:
                        first = index, row
        return first
