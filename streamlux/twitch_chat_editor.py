"""Edit a Twitch chat action in an assignment or sequence."""

import re

from gi.repository import Gtk

from .classic_layout import CLASSIC_TWITCH_MESSAGE
from .twitch import channel_login
from .twitch_chat import (
    MESSAGE_SETTING,
    SLOW_SETTING,
    TWITCH_CHAT_ACTIONS,
    TWITCH_MESSAGE,
    TWITCH_SLOW,
    chat_settings,
)


class TwitchChatField(Gtk.Box):
    def __init__(self, binding):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        settings = binding.settings
        self.channel = self.add_entry("Twitch channel", "My Twitch channel",
                                      binding.value if binding.kind in TWITCH_CHAT_ACTIONS else "")
        message = settings.get(MESSAGE_SETTING, "")
        if binding.kind == "unavailable" and binding.value == CLASSIC_TWITCH_MESSAGE:
            message = settings.get("msg", "")
        self.message = self.add_entry("Twitch chat message", "Message to send",
                                      message if isinstance(message, str) else "")
        original = settings.get("slowSec")
        original = original if binding.kind == "unavailable" and type(original) is int else None
        seconds = settings.get(SLOW_SETTING, original if original is not None else 30)
        if original is not None and not 3 <= original <= 120:
            seconds = ""
        value = str(seconds) if type(seconds) in {str, int} else ""
        self.seconds = self.add_entry("Slow chat delay (seconds)", "3–120 seconds", value)
        self.seconds.set_input_purpose(Gtk.InputPurpose.DIGITS)
        hint = ""
        if original is not None and seconds == "":
            unit = "second" if original == 1 else "seconds"
            hint = f"Original delay was {original} {unit}. Choose 3–120 seconds."
        self.original = Gtk.Label(label=hint, xalign=0, wrap=True, css_classes=["muted"])
        self.append(self.original)

    def add_entry(self, title, placeholder, text):
        group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        group.append(Gtk.Label(label=title, xalign=0, css_classes=["field-label"]))
        entry = Gtk.Entry(text=text, placeholder_text=placeholder)
        entry.update_property([Gtk.AccessibleProperty.LABEL], [title])
        group.append(entry)
        self.append(group)
        return entry

    def show_kind(self, kind):
        self.set_visible(kind in TWITCH_CHAT_ACTIONS)
        self.message.get_parent().set_visible(kind == TWITCH_MESSAGE)
        self.seconds.get_parent().set_visible(kind == TWITCH_SLOW)
        self.original.set_visible(kind == TWITCH_SLOW and bool(self.original.get_text()))

    def read(self, kind, *, validate=False):
        channel = self.channel.get_text()
        settings = {}
        if kind == TWITCH_MESSAGE:
            settings[MESSAGE_SETTING] = self.message.get_text()
        elif kind == TWITCH_SLOW:
            seconds = self.seconds.get_text().strip()
            settings[SLOW_SETTING] = int(seconds) if re.fullmatch(r"[0-9]{1,3}", seconds) else seconds
        if validate:
            return channel_login(channel), chat_settings(kind, settings)
        return channel, settings
