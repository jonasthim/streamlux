"""GTK fields for audio devices shared by controls and the Soundboard."""

from collections import Counter

from gi.repository import Gtk

from .audio_devices import MEDIA_CLASSES, OPERATIONS, audio_adjustment, list_devices


class AudioTarget(Gtk.Button):
    def __init__(self, kind, name="", *, reassign=False):
        super().__init__(css_classes=["quiet"])
        self.kind = kind
        self.name = name if isinstance(name, str) else ""
        self.reassign = reassign
        self.update_label()
        self.connect("clicked", self.choose)

    def update_label(self):
        self.set_label("Choose a Linux audio device" if self.reassign else self.name or "System default")

    def change_kind(self, kind):
        if self.kind != kind:
            self.kind, self.name = kind, ""
            self.update_label()

    def choose(self, _button):
        owner = self.get_root()
        if owner is None:
            return
        dialog = Gtk.Dialog(title=f"Choose audio {self.kind}", modal=True, transient_for=owner, default_width=390)
        dialog.add_css_class("streamlux")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        confirm = dialog.add_button("Use device", Gtk.ResponseType.OK)
        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["dialog-body"])
        status = Gtk.Label(label="Reading PipeWire devices…", xalign=0, wrap=True)
        controls.append(status)
        dialog.get_content_area().append(controls)
        names = [""]
        labels = ["System default"]
        picker = Gtk.DropDown.new_from_strings(labels)
        controls.append(picker)

        def received(devices, error):
            if not dialog.get_visible():
                return
            names.extend(sorted(devices, key=lambda node: (devices[node].label.casefold(), node)))
            repeated = Counter(node.label for node in devices.values())
            for name in names[1:]:
                label = devices[name].label
                labels.append(f"{label} · {name}" if repeated[label] > 1 else label)
            if self.name and self.name not in names:
                names.append(self.name)
                labels.append(f"{self.name} (unavailable)")
            picker.set_model(Gtk.StringList.new(labels))
            picker.set_selected(names.index(self.name))
            status.set_text(error or "")
            status.set_visible(bool(error))
            confirm.set_sensitive(True)

        def selected(_, response):
            if response == Gtk.ResponseType.OK:
                index = picker.get_selected()
                self.name = names[index]
                self.reassign = False
                self.set_label(labels[index])
            dialog.destroy()

        confirm.set_sensitive(False)
        dialog.connect("response", selected)
        dialog.present()
        list_devices(self.kind, received)


class AudioField(Gtk.Box):
    def __init__(self, value="", settings=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        settings = settings or {}
        self.kinds = tuple(MEDIA_CLASSES)
        self.operations = tuple(OPERATIONS)
        kind = settings.get("audio_kind")
        kind = kind if kind in self.kinds else "output"
        operation = settings.get("audio_operation")
        operation = operation if operation in self.operations else "adjust"
        self.kind = Gtk.DropDown.new_from_strings(("Playback output", "Recording input"))
        self.kind.set_selected(self.kinds.index(kind))
        self.add_field("Device type", self.kind)
        self.target = AudioTarget(kind, settings.get("audio_target"), reassign=settings.get("audio_reassign") is True)
        self.add_field("Audio device", self.target)
        self.kind.connect("notify::selected", lambda picker, _: self.target.change_kind(self.kinds[picker.get_selected()]))
        self.operation = Gtk.DropDown.new_from_strings(tuple(OPERATIONS.values()))
        self.operation.set_selected(self.operations.index(operation))
        self.add_field("Operation", self.operation)
        self.amount = Gtk.SpinButton.new_with_range(-100, 100, 1)
        self.caption = self.add_field("Volume step (%)", self.amount)
        try:
            self.amount.set_value(int(value))
        except ValueError:
            self.amount.set_value(5)
        self.operation.connect("notify::selected", self.show_amount)
        self.show_amount()

    def add_field(self, caption, field):
        label = Gtk.Label(label=caption, xalign=0, css_classes=["field-label"])
        self.append(label)
        field.update_property([Gtk.AccessibleProperty.LABEL], [caption])
        self.append(field)
        return label

    def show_amount(self, *_):
        operation = self.operations[self.operation.get_selected()]
        caption = "Volume (%)" if operation == "set" else "Volume step (%)"
        self.caption.set_text(caption)
        self.amount.update_property([Gtk.AccessibleProperty.LABEL], [caption])
        self.amount.set_range(0 if operation == "set" else -100, 100)
        self.caption.set_visible(operation in {"adjust", "set"})
        self.amount.set_visible(self.caption.get_visible())

    def read(self, *, validate=False):
        operation = self.operations[self.operation.get_selected()]
        amount = str(self.amount.get_value_as_int()) if operation in {"adjust", "set"} else ""
        reassign = self.target.reassign
        if validate:
            if reassign:
                raise ValueError("Choose a Linux audio device for this imported binding")
            audio_adjustment(operation, amount, 1)
        return amount, {"audio_kind": self.target.kind, "audio_target": self.target.name,
                        "audio_operation": operation, "audio_reassign": reassign}
