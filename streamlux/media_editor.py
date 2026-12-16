"""Choose an automatic or specific MPRIS player for a playback action."""

from gi.repository import Gtk

from .media_players import player_preference


class MediaPlayerField(Gtk.Button):
    def __init__(self, players, settings):
        super().__init__(css_classes=["quiet"], halign=Gtk.Align.START)
        self.players = players
        self.initial = self.name = player_preference(settings) or ""
        self.update_label()
        self.connect("clicked", self.choose)

    def update_label(self):
        name = "Spotify" if self.name == "spotify" else self.name or "Automatic"
        self.set_label(f"Media player · {name}")

    def choose(self, _button):
        owner = self.get_root()
        dialog = Gtk.Dialog(title="Choose media player", transient_for=owner, modal=True, default_width=360)
        dialog.add_css_class("streamlux")
        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["dialog-body"])
        dialog.get_content_area().append(controls)
        active = set(self.players.options())
        names = ["", *sorted((active | {"spotify", self.name}) - {""}, key=str.casefold)]
        labels = ["Automatic"]
        for name in names[1:]:
            label = "Spotify" if name == "spotify" else name
            labels.append(label if name in active else f"{label} (unavailable)")
        picker = Gtk.DropDown.new_from_strings(labels)
        picker.set_selected(names.index(self.name))
        picker.update_property([Gtk.AccessibleProperty.LABEL], ["Media player"])
        controls.append(picker)
        if not active:
            controls.append(Gtk.Label(label="Start a media player to make it available for playback.",
                                      wrap=True, xalign=0))
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        dialog.add_button("Use player", Gtk.ResponseType.OK).add_css_class("accent")

        def selected(_, response):
            if response == Gtk.ResponseType.OK:
                self.name = names[picker.get_selected()]
                self.update_label()
            dialog.destroy()

        dialog.connect("response", selected)
        dialog.present()

    def read(self):
        return {"media_player": self.name} if self.name or self.initial else {}
