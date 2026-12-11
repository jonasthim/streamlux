"""Fields for multiline paste actions in the deck and sequence editors."""

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from .text_paste import DEFAULT_PASTE, validate_text


class TextField(Gtk.Box):
    def __init__(self, value="", settings=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        settings = settings or {}
        self.text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=6, bottom_margin=6,
                                 left_margin=8, right_margin=8)
        self.text.update_property([Gtk.AccessibleProperty.LABEL], ["Text to paste"])
        self.text.get_buffer().set_text(value)
        self.append(Gtk.ScrolledWindow(child=self.text, min_content_height=90,
                                       hscrollbar_policy=Gtk.PolicyType.NEVER))
        shortcut = settings.get("paste_shortcut")
        self.shortcut = Gtk.Entry(text=shortcut if isinstance(shortcut, str) else DEFAULT_PASTE)
        self.shortcut.update_property([Gtk.AccessibleProperty.LABEL], ["Paste shortcut"])
        self.append(Gtk.Label(label="Paste shortcut", xalign=0, css_classes=["field-label"]))
        self.append(self.shortcut)
        self.enter = Gtk.CheckButton(label="Press Enter after pasting", active=settings.get("send_enter") is True)
        self.append(self.enter)

    def read(self, *, validate=False):
        buffer = self.text.get_buffer()
        content = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        shortcut = self.shortcut.get_text()
        if validate:
            validate_text(content, shortcut)
        return content, {"paste_shortcut": shortcut, "send_enter": self.enter.get_active()}
