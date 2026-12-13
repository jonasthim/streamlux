"""Fields for multiline text actions in the deck and sequence editors."""

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from .keyboard import typing_symbols
from .text_paste import DEFAULT_PASTE, validate_text


class TextField(Gtk.Box):
    def __init__(self, value="", settings=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        settings = settings or {}
        self.text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=6, bottom_margin=6,
                                 left_margin=8, right_margin=8)
        self.text.get_buffer().set_text(value)
        self.append(Gtk.ScrolledWindow(child=self.text, min_content_height=90,
                                       hscrollbar_policy=Gtk.PolicyType.NEVER))
        shortcut = settings.get("paste_shortcut")
        self.shortcut = Gtk.Entry(text=shortcut if isinstance(shortcut, str) else DEFAULT_PASTE)
        self.shortcut.update_property([Gtk.AccessibleProperty.LABEL], ["Paste shortcut"])
        self.shortcut_label = Gtk.Label(label="Paste shortcut", xalign=0, css_classes=["field-label"])
        self.append(self.shortcut_label)
        self.append(self.shortcut)
        self.enter = Gtk.CheckButton(active=settings.get("send_enter") is True)
        self.append(self.enter)
        self.show_mode(False)

    def show_mode(self, typing):
        self.typing = typing
        self.text.update_property([Gtk.AccessibleProperty.LABEL], ["Text to type" if typing else "Text to paste"])
        self.shortcut_label.set_visible(not typing)
        self.shortcut.set_visible(not typing)
        self.enter.set_label("Press Enter after typing" if typing else "Press Enter after pasting")

    def read(self, *, validate=False):
        buffer = self.text.get_buffer()
        content = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        if self.typing:
            if validate:
                typing_symbols(content)
            return content, {"send_enter": self.enter.get_active()}
        shortcut = self.shortcut.get_text()
        if validate:
            validate_text(content, shortcut)
        return content, {"paste_shortcut": shortcut, "send_enter": self.enter.get_active()}
