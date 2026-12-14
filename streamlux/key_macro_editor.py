"""Review, edit, and record the events played by a keyboard macro."""

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk

from .classic_layout import CLASSIC_LAYOUT_EXTENSION, classic_macro_sources
from .key_macro import KEY_MACRO, MAX_MACRO_EVENTS, macro_events, macro_settings, saved_macro_lists
from .keyboard import macro_keysyms


def event_line(name, down):
    return f"{'Press' if down else 'Release'} {name}\n"


def read_event_lines(text):
    events = []
    for number, line in enumerate(text.splitlines(), start=1):
        parts = line.split()
        if not parts:
            continue
        if len(parts) != 2 or parts[0].lower() not in {"press", "release"}:
            raise ValueError(f"Line {number} needs Press or Release followed by a key name")
        events.append([parts[1], parts[0].lower() == "press"])
    macro_keysyms(macro_events(macro_settings(events)))
    return events


class MacroField(Gtk.Box):
    def __init__(self, owner, binding):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.owner = owner
        settings = binding.settings if binding.kind == KEY_MACRO else {}
        self.lists, selected = saved_macro_lists(settings)
        choices = Gtk.StringList.new([f"List {index + 1}" for index in range(len(self.lists))])
        self.play = Gtk.DropDown(model=choices)
        self.play.set_selected(selected)
        self.caption = Gtk.Label(label="List to play", xalign=0, css_classes=["field-label"])
        self.play.update_property([Gtk.AccessibleProperty.LABEL], [self.caption.get_text()])
        self.append(self.caption)
        self.append(self.play)
        self.play.connect("notify::selected", self.update_label)
        self.edit = Gtk.Button(halign=Gtk.Align.START, css_classes=["quiet"])
        self.edit.connect("clicked", self.open_editor)
        self.append(self.edit)
        self.record = Gtk.Button(halign=Gtk.Align.START, css_classes=["quiet"])
        self.record.connect("clicked", self.open_recorder)
        self.append(self.record)
        self.recover = Gtk.Button(label="Add list from Elgato layout…", halign=Gtk.Align.START, css_classes=["quiet"])
        self.recover.connect("clicked", self.choose_original)
        self.append(self.recover)
        self.recovery_error = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["macro-event-error"])
        self.append(self.recovery_error)
        self.update_label()

    def update_label(self, *_):
        events = self.lists[self.play.get_selected()]
        multiple = len(self.lists) == 2
        self.caption.set_visible(multiple)
        self.play.set_visible(multiple)
        self.recover.set_visible(not multiple and bool(events))
        self.edit.set_label(f"Edit key events · {len(events)}" if events else "Enter key events")
        self.record.set_label("Record replacement" if events else "Record keyboard macro")

    def read(self, *, validate=False):
        slot = self.play.get_selected()
        alternate = self.lists[1 - slot] if len(self.lists) == 2 else None
        settings = macro_settings(self.lists[slot], alternate, original_slot=slot)
        if validate and not macro_events(settings):
            raise ValueError("Record or enter key events before saving this keyboard macro")
        return settings

    def choose_original(self, _button):
        self.recovery_error.set_visible(False)
        extension = CLASSIC_LAYOUT_EXTENSION
        self.owner.pick_file("Open original Elgato layout", (f"*{extension}", f"*{extension.upper()}"),
                             self.review_original, parent=self.get_root())

    def review_original(self, path):
        parent = self.get_root()
        if parent is None or len(self.lists) != 1:
            return
        self.recovery_error.set_visible(False)
        try:
            sources = list(classic_macro_sources(path))
            if not sources:
                raise ValueError("This layout has no supported macro event lists")
        except (OSError, TypeError, ValueError) as error:
            self.recovery_error.set_text(str(error))
            self.recovery_error.set_visible(True)
            return
        dialog = Gtk.Dialog(title="Choose an original macro list", transient_for=parent, modal=True, default_width=460)
        dialog.add_css_class("streamlux")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        add = dialog.add_button("Add as List 2", Gtk.ResponseType.OK)
        add.add_css_class("accent")
        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["dialog-body"])
        dialog.get_content_area().append(controls)
        choices = Gtk.DropDown.new_from_strings([name for name, _ in sources])
        choices.set_enable_search(len(sources) > 4)
        choices.update_property([Gtk.AccessibleProperty.LABEL], ["Original macro event list"])
        controls.append(choices)
        preview = Gtk.TextView(editable=False, cursor_visible=False, monospace=True, top_margin=6, bottom_margin=6,
                               left_margin=8, right_margin=8, css_classes=["macro-events"])
        preview.update_property([Gtk.AccessibleProperty.LABEL], ["Original key events"])
        controls.append(Gtk.ScrolledWindow(child=preview, min_content_height=180, vexpand=True,
                                           css_classes=["macro-event-list"]))

        def update(*_):
            _, events = sources[choices.get_selected()]
            preview.get_buffer().set_text("".join(event_line(name, down) for name, down in events))

        def selected(_, response):
            if response == Gtk.ResponseType.OK and self.get_root() is parent and len(self.lists) == 1:
                _, events = sources[choices.get_selected()]
                self.lists.append(events)
                self.play.get_model().append("List 2")
                self.update_label()
            dialog.destroy()

        choices.connect("notify::selected", update)
        update()
        dialog.connect("response", selected)
        dialog.present()

    def open_editor(self, _button):
        slot = self.play.get_selected()
        dialog = Gtk.Dialog(title="Edit keyboard macro", transient_for=self.get_root(), modal=True, default_width=390)
        dialog.add_css_class("streamlux")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        use = dialog.add_button("Use key events", Gtk.ResponseType.OK)
        use.add_css_class("accent")
        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["dialog-body"])
        dialog.get_content_area().append(controls)
        instructions = Gtk.Label(label="Enter one event per line, such as Press a or Release a.",
                                 xalign=0, wrap=True, css_classes=["muted"])
        controls.append(instructions)
        editor = Gtk.TextView(monospace=True, accepts_tab=False, top_margin=6, bottom_margin=6,
                              left_margin=8, right_margin=8, css_classes=["macro-events"])
        editor.update_property([Gtk.AccessibleProperty.LABEL], ["Macro key events"])
        controls.append(Gtk.ScrolledWindow(child=editor, min_content_height=180, vexpand=True,
                                           css_classes=["macro-event-list"]))
        error = Gtk.Label(xalign=0, wrap=True, css_classes=["macro-event-error"])
        controls.append(error)
        buffer = editor.get_buffer()
        events = []

        def validate(_buffer):
            try:
                updated = read_event_lines(buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False))
            except ValueError as problem:
                events.clear()
                error.set_text(str(problem))
            else:
                events[:] = updated
                error.set_text("")
            error.set_visible(bool(error.get_text()))
            use.set_sensitive(bool(events))

        def selected(_, response):
            if response == Gtk.ResponseType.OK and events:
                self.lists[slot] = events
                self.update_label()
            dialog.destroy()

        buffer.set_text("".join(event_line(name, down) for name, down in self.lists[slot]))
        validate(buffer)
        buffer.connect("changed", validate)
        dialog.connect("response", selected)
        dialog.present()
        editor.grab_focus()

    def open_recorder(self, _button):
        slot = self.play.get_selected()
        dialog = Gtk.Dialog(title="Record keyboard macro", transient_for=self.get_root(), modal=True, default_width=390)
        dialog.add_css_class("streamlux")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        use = dialog.add_button("Use recording", Gtk.ResponseType.OK)
        use.add_css_class("accent")
        use.set_sensitive(False)
        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["dialog-body"])
        dialog.get_content_area().append(controls)
        capture = Gtk.Entry(editable=False, placeholder_text="Press and release keys here")
        capture.update_property([Gtk.AccessibleProperty.LABEL], ["Macro recording"])
        controls.append(capture)
        preview = Gtk.TextView(editable=False, cursor_visible=False, monospace=True, top_margin=6, bottom_margin=6,
                               left_margin=8, right_margin=8, css_classes=["macro-events"])
        preview.update_property([Gtk.AccessibleProperty.LABEL], ["Recorded key events"])
        scroller = Gtk.ScrolledWindow(child=preview, min_content_height=135, vexpand=True,
                                      css_classes=["macro-event-list"])
        controls.append(scroller)
        events, held = [], {}

        def append(name, down):
            events.append([name, down])
            buffer = preview.get_buffer()
            buffer.insert(buffer.get_end_iter(), event_line(name, down))
            use.set_sensitive(True)

        def press(controller, key, keycode, _state):
            if keycode in held or len(events) + len(held) + 2 > MAX_MACRO_EVENTS:
                return True
            current = controller.get_current_event()
            if current is not None and not (Gdk.keyval_name(key) or "").startswith("KP_"):
                translated, base, *_ = capture.get_display().translate_key(keycode, Gdk.ModifierType(0),
                                                                            current.get_layout())
                if translated:
                    key = base
            name = Gdk.keyval_name(Gdk.keyval_to_lower(key))
            if name and key != Gdk.KEY_VoidSymbol:
                held[keycode] = name
                append(name, True)
            return True

        def release(_controller, _key, keycode, _state):
            if name := held.pop(keycode, None):
                append(name, False)

        def lost_focus(_controller):
            for name in reversed(held.values()):
                append(name, False)
            held.clear()

        keyboard = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keyboard.connect("key-pressed", press)
        keyboard.connect("key-released", release)
        capture.add_controller(keyboard)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lost_focus)
        capture.add_controller(focus)

        def selected(_, response):
            if response == Gtk.ResponseType.OK:
                lost_focus(None)
                self.lists[slot] = events
                self.update_label()
            dialog.destroy()

        dialog.connect("response", selected)
        dialog.present()
        capture.grab_focus()
