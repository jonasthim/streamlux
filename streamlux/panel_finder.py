"""Find assigned controls in the profile a panel is displaying."""

from dataclasses import dataclass

from gi.repository import Gdk, Gtk

from .actions import ACTIONS
from .model import DIAL_MODES

DIAL_BUTTONS = {"press": "dials", "cw": "cw", "ccw": "ccw"}
DIAL_LABELS = {"press": "Press", "cw": "Turn right", "ccw": "Turn left"}


@dataclass(frozen=True)
class ControlLocation:
    page_id: str
    button: tuple[str, int]
    title: str
    description: str
    terms: str


def assigned_controls(profile, current, layout, plugins, device):
    seen_pins = set()
    pages = (current, *(page for page in profile.pages if page is not current))

    def location(page, group, address, button, caption, binding, pinned):
        if binding is None or binding.kind == "empty":
            return None
        slot = group, address
        if pinned:
            if slot in seen_pins:
                return None
            seen_pins.add(slot)
        display = plugins.display(group, address, binding, view=device)
        plugin_name = plugins.action_name(binding.value) if binding.kind == "plugin" else ""
        names = [" ".join(display.title.split()) or plugin_name or ACTIONS[display.kind][0]]
        for action in binding.walk():
            if action.kind == "empty":
                continue
            action_name = plugins.action_name(action.value) if action.kind == "plugin" else ""
            names.extend((action.title, action_name or ACTIONS[action.kind][0]))
        page_name = f"Pinned · {page.name}" if pinned else page.name
        description = f"{page_name} · {caption}"
        terms = " ".join((*names, description)).casefold()
        return ControlLocation(page.id, button, names[0], description, terms)

    for page in pages:
        for index in range(layout.rows * layout.columns):
            address = layout.key_address_at(index)
            binding = profile.key_binding(page, address)
            row, col = divmod(index, layout.columns)
            caption = layout.pedal_label(col, row) or f"Key {index + 1}"
            if result := location(page, "keys", address, ("keys", index), caption, binding, address not in page.keys):
                yield result
        for index in range(layout.dials):
            source = profile.dial_source(page, index)
            for mode in DIAL_MODES:
                binding = source.dial_binding(index, mode)
                if result := location(page, "dials", f"{index}:{mode}", (DIAL_BUTTONS[mode], index),
                                      f"Dial {index + 1} · {DIAL_LABELS[mode]}", binding, source is profile.pinned):
                    yield result


class PanelFinder(Gtk.Window):
    def __init__(self, panel, controls, layer_shell):
        width, height = panel.output_limit or (460, 360)
        super().__init__(application=panel.owner.app, title="Find a key or dial", modal=True,
                         transient_for=None if layer_shell else panel,
                         default_width=min(width, 460), default_height=min(height, 360),
                         css_classes=["streamlux", "panel-finder"])
        self.controls = tuple(controls)
        self.matches = []
        self.search = Gtk.SearchEntry(placeholder_text="Search this profile", hexpand=True)
        self.search.update_property([Gtk.AccessibleProperty.LABEL], ["Search this profile"])
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["dialog-body"])
        self.set_child(content)
        keyboard = Gtk.EventControllerKey()
        keyboard.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keyboard.connect("key-pressed", self.cancel_search)
        self.add_controller(keyboard)
        if layer_shell:
            self.configure_layer(panel, layer_shell)
            header = Gtk.Box(spacing=8)
            header.append(self.search)
            close = Gtk.Button(icon_name="window-close-symbolic", tooltip_text="Close finder", css_classes=["quiet"])
            close.update_property([Gtk.AccessibleProperty.LABEL], ["Close finder"])
            close.connect("clicked", lambda *_: self.close())
            header.append(close)
            content.append(header)
        else:
            content.append(self.search)
        self.model = Gtk.StringList.new([])
        self.selection = Gtk.SingleSelection.new(self.model)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self.setup_row)
        factory.connect("bind", self.bind_row)
        self.results = Gtk.ListView(
            model=self.selection, factory=factory, single_click_activate=True, css_classes=["finder-results"]
        )
        self.empty = Gtk.Label(xalign=0, wrap=True, css_classes=["subtle"])
        content.append(self.empty)
        self.scroller = Gtk.ScrolledWindow(child=self.results, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        content.append(self.scroller)
        self.search.connect("changed", self.filter_results)
        if hasattr(self.results, "scroll_to"):
            shortcuts = Gtk.ShortcutController(propagation_phase=Gtk.PropagationPhase.CAPTURE)
            for key, signal, direction in ((Gdk.KEY_Up, "previous-match", -1), (Gdk.KEY_Down, "next-match", 1)):
                self.search.connect(signal, self.move_selection, direction)
                shortcuts.add_shortcut(Gtk.Shortcut.new(
                    Gtk.KeyvalTrigger.new(key, 0), Gtk.SignalAction.new(signal)
                ))
            self.search.add_controller(shortcuts)
        self.filter_results()

    def configure_layer(self, panel, layer_shell):
        # A regular window can appear beneath a docked panel. Only the finder needs keyboard focus.
        self.set_decorated(False)
        self.add_css_class("finder-overlay")
        layer_shell.init_for_window(self)
        layer_shell.set_layer(self, layer_shell.Layer.OVERLAY)
        layer_shell.set_keyboard_mode(self, layer_shell.KeyboardMode.EXCLUSIVE)
        monitor = panel.get_display().get_monitor_at_surface(panel.get_surface())
        layer_shell.set_monitor(self, monitor)
        if hasattr(layer_shell, "set_respect_close"):
            layer_shell.set_respect_close(self, True)

    def cancel_search(self, _controller, keyval, _keycode, _state):
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    @staticmethod
    def setup_row(_factory, item):
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, css_classes=["finder-row"])
        row.append(Gtk.Label(xalign=0, ellipsize=3))
        row.append(Gtk.Label(xalign=0, ellipsize=3, css_classes=["subtle"]))
        item.set_child(row)

    def bind_row(self, _factory, item):
        location = self.matches[item.get_position()]
        row = item.get_child()
        row.get_first_child().set_text(location.title)
        row.get_last_child().set_text(location.description)

    def filter_results(self, *_):
        query = self.search.get_text().casefold().split()
        self.matches = [control for control in self.controls if all(word in control.terms for word in query)]
        self.model.splice(0, self.model.get_n_items(), [control.title for control in self.matches])
        self.selection.set_selected(0 if self.matches else Gtk.INVALID_LIST_POSITION)
        self.scroller.set_visible(bool(self.matches))
        self.empty.set_visible(not self.matches)
        self.empty.set_text("No matching controls" if self.controls else "This profile has no assigned keys or dials")

    def move_selection(self, _entry, direction):
        if self.matches:
            index = min(max(self.selection.get_selected() + direction, 0), len(self.matches) - 1)
            self.selection.set_selected(index)
            self.results.scroll_to(index, Gtk.ListScrollFlags(0), None)
