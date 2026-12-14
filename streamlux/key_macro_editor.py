"""Record key presses and releases inside a focused editor."""

from gi.repository import Gdk, Gtk

from .key_macro import KEY_MACRO, MAX_MACRO_EVENTS, macro_events


class MacroField(Gtk.Box):
    def __init__(self, binding):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        try:
            self.events = macro_events(binding.settings) if binding.kind == KEY_MACRO else []
        except ValueError:
            self.events = []
        self.record = Gtk.Button(halign=Gtk.Align.START, css_classes=["quiet"])
        self.record.connect("clicked", self.open_recorder)
        self.append(self.record)
        self.update_label()

    def update_label(self):
        self.record.set_label(f"Replace keyboard macro · {len(self.events)} events"
                              if self.events else "Record keyboard macro")

    def read(self, *, validate=False):
        settings = {"macro_events": self.events}
        if validate and not macro_events(settings):
            raise ValueError("Record keys before saving this keyboard macro")
        return settings

    def open_recorder(self, _button):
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
        preview = Gtk.TextView(editable=False, cursor_visible=False, monospace=True)
        scroller = Gtk.ScrolledWindow(child=preview, min_content_height=135, vexpand=True)
        controls.append(scroller)
        events, held = [], {}

        def append(name, down):
            events.append([name, down])
            buffer = preview.get_buffer()
            buffer.insert(buffer.get_end_iter(), f"{'Press' if down else 'Release'} {name}\n")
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
                self.events = events
                self.update_label()
            dialog.destroy()

        dialog.connect("response", selected)
        dialog.present()
        capture.grab_focus()
