"""Soundboard action fields shared by the deck and sequence editors."""

from pathlib import PureWindowsPath

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from .audio_editor import AudioTarget
from .sound_options import CHOOSE_SOUND_OUTPUT, FADES, MODES, SoundOptions
from .soundboard import local_sound


class SoundField(Gtk.Box):
    def __init__(self, directory, value="", settings=None, *, sequence=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        settings = settings or {}
        self.directory = directory
        self.settings = settings
        options = SoundOptions.from_settings(settings)
        self.asset = settings.get("sound_asset", "")
        original = settings.get("path")
        self.path = Gtk.Entry(text=value, placeholder_text="Local audio file or folder")
        self.path.update_property([Gtk.AccessibleProperty.LABEL], ["Audio file or folder"])
        self.append(self.path)
        clip = Gtk.Box(spacing=8)
        self.append(clip)
        for caption, mode in (("Choose file", Gtk.FileChooserAction.OPEN),
                              ("Choose folder", Gtk.FileChooserAction.SELECT_FOLDER)):
            control = Gtk.Button(label=caption, css_classes=["quiet"])
            control.connect("clicked", lambda _, m=mode: self.choose(m))
            clip.append(control)
        if self.asset:
            name = PureWindowsPath(original).name if isinstance(original, str) else "Embedded clip"
            self.path.set_placeholder_text(name)
        self.path.connect("changed", self.path_changed)
        self.mode = Gtk.DropDown.new_from_strings(MODES)
        self.mode.set_selected(options.mode)
        self.add_field("Playback", self.mode)
        self.volume = Gtk.SpinButton.new_with_range(0, 100, 1)
        self.volume.set_value(round(options.volume * 100))
        self.add_field("Volume (%)", self.volume)
        self.fade = Gtk.DropDown.new_from_strings(FADES)
        self.fade.set_selected(options.fade)
        self.add_field("Fade", self.fade)
        self.seconds = Gtk.SpinButton.new_with_range(1, 5, 1)
        self.seconds.set_value(options.seconds)
        self.add_field("Fade duration (seconds)", self.seconds)
        self.fade.connect("notify::selected", lambda *_: self.seconds.set_sensitive(bool(self.fade.get_selected())))
        self.seconds.set_sensitive(bool(options.fade))
        self.output_button = AudioTarget("output", options.output, name_label=settings.get("output_label"),
                                         reassign=options.output is None)
        self.add_field("Audio output", self.output_button)
        if options.imported_output:
            self.append(Gtk.Label(label=f"Imported output · {options.imported_output}", xalign=0, wrap=True,
                                  max_width_chars=32, css_classes=["subtle"]))
        self.wait = Gtk.CheckButton(label="Wait for the sound to finish", active=settings.get("wait_sound") is True)
        if sequence:
            self.append(self.wait)

    def add_field(self, caption, field):
        self.append(Gtk.Label(label=caption, xalign=0, css_classes=["field-label"]))
        field.update_property([Gtk.AccessibleProperty.LABEL], [caption])
        self.append(field)

    def path_changed(self, _entry):
        self.asset = ""

    def choose(self, mode):
        title = "Choose audio file" if mode == Gtk.FileChooserAction.OPEN else "Choose audio folder"
        dialog = Gtk.FileChooserNative(title=title, transient_for=self.get_root(), action=mode)
        if mode == Gtk.FileChooserAction.OPEN:
            filters = Gtk.FileFilter(name="Audio files")
            filters.add_mime_type("audio/*")
            dialog.add_filter(filters)

        def chosen(chooser, response):
            if response == Gtk.ResponseType.ACCEPT and (path := chooser.get_file().get_path()):
                self.path.set_text(path)
            chooser.destroy()

        dialog.connect("response", chosen)
        dialog.show()

    def read(self, *, validate=False):
        path = self.path.get_text()
        mode = self.mode.get_selected()
        if validate:
            if self.output_button.reassign:
                raise ValueError(CHOOSE_SOUND_OUTPUT)
            local_sound(path, self.asset, self.directory)
            if mode == 3 and self.wait.get_active():
                raise ValueError("Turn off wait for completion when looping a sound")
        settings = {"actionType": mode, "volume": self.volume.get_value_as_int(),
                    "fadeType": self.fade.get_selected(), "fadeLen": self.seconds.get_value_as_int(),
                    "sound_asset": self.asset, "wait_sound": self.wait.get_active()}
        if not self.output_button.reassign:
            settings["output"] = self.output_button.name
            if self.output_button.name_label or "output_label" in self.settings:
                settings["output_label"] = self.output_button.name_label if self.output_button.name else ""
        return path, settings
