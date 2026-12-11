"""Soundboard action fields shared by the deck and sequence editors."""

from collections import Counter
from pathlib import PureWindowsPath

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from .soundboard import FADES, MODES, SoundOptions, list_outputs, local_sound


class SoundField(Gtk.Box):
    def __init__(self, directory, value="", settings=None, *, sequence=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        settings = settings or {}
        self.directory = directory
        self.settings = settings
        options = SoundOptions.from_settings(settings)
        self.asset = settings.get("sound_asset", "")
        self.output = options.output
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
        self.output_button = Gtk.Button(label=self.output or "System default", css_classes=["quiet"])
        self.output_button.connect("clicked", self.choose_output)
        self.add_field("Audio output", self.output_button)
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

    def choose_output(self, _button):
        owner = self.get_root()
        if owner is None:
            return
        dialog = Gtk.Dialog(title="Choose audio output", modal=True, transient_for=owner, default_width=390)
        dialog.add_css_class("streamlux")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        confirm = dialog.add_button("Use output", Gtk.ResponseType.OK)
        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["dialog-body"])
        status = Gtk.Label(label="Reading PipeWire outputs…", xalign=0, wrap=True)
        controls.append(status)
        dialog.get_content_area().append(controls)
        names = [""]
        labels = ["System default"]
        picker = Gtk.DropDown.new_from_strings(labels)
        controls.append(picker)

        def received(outputs, error):
            if not dialog.get_visible():
                return
            names.extend(sorted(outputs, key=lambda node: (outputs[node].casefold(), node)))
            repeated = Counter(outputs.values())
            labels.extend(f"{outputs[node]} · {node}" if repeated[outputs[node]] > 1 else outputs[node]
                          for node in names[1:])
            if self.output and self.output not in names:
                names.append(self.output)
                labels.append(f"{self.output} (unavailable)")
            picker.set_model(Gtk.StringList.new(labels))
            picker.set_selected(names.index(self.output))
            status.set_text(error or "")
            status.set_visible(bool(error))
            confirm.set_sensitive(True)

        def selected(_, response):
            if response == Gtk.ResponseType.OK:
                index = picker.get_selected()
                self.output = names[index]
                self.output_button.set_label(labels[index])
            dialog.destroy()

        confirm.set_sensitive(False)
        dialog.connect("response", selected)
        dialog.present()
        list_outputs(received)

    def read(self, *, validate=False):
        path = self.path.get_text()
        mode = self.mode.get_selected()
        if validate:
            local_sound(path, self.asset, self.directory)
            if mode == 3 and self.wait.get_active():
                raise ValueError("Turn off wait for completion when looping a sound")
        settings = {"actionType": mode, "volume": self.volume.get_value_as_int(),
                    "fadeType": self.fade.get_selected(), "fadeLen": self.seconds.get_value_as_int(),
                    "output": self.output, "sound_asset": self.asset, "wait_sound": self.wait.get_active()}
        return path, settings
