"""GTK fields for playback applications and audio devices."""

from collections import Counter

from gi.repository import Gtk

from .audio_devices import (
    MEDIA_CLASSES,
    OPERATIONS,
    audio_adjustment,
)
from .audio_mixer import CHANNEL_MODES, mixer_channels, mixer_step
from .audio_monitor import AudioMonitor, CHECKING
from .volume_controller import ELGATO_VOLUME_ACTION, manual_volume_name, original_volume_action


class MixerChannels(Gtk.Button):
    def __init__(self, settings):
        super().__init__(label="Application channels…", css_classes=["quiet"])
        self.channels = mixer_channels(settings)
        self.connect("clicked", self.choose)

    def choose(self, _button):
        owner = self.get_root()
        dialog = Gtk.Dialog(title="Application mixer channels", transient_for=owner, modal=True,
                            default_width=510, default_height=420)
        dialog.add_css_class("streamlux")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Apply", Gtk.ResponseType.OK)
        content = dialog.get_content_area()
        content.add_css_class("dialog-body")
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER, child=rows)
        content.append(scroll)
        status = Gtk.Label(label="Looking for applications playing audio…", xalign=0, wrap=True, css_classes=["subtle"])
        content.append(status)
        applications = {}
        modes = tuple(CHANNEL_MODES)

        def add_row(identity, name, mode="flow"):
            row = Gtk.Box(spacing=12)
            title = Gtk.Label(label=name, wrap=True, xalign=0, hexpand=True)
            choice = Gtk.DropDown.new_from_strings(list(CHANNEL_MODES.values()))
            choice.set_selected(modes.index(mode))
            choice.update_property([Gtk.AccessibleProperty.LABEL], [name])
            row.append(title)
            row.append(choice)
            rows.append(row)
            applications[identity] = title, choice

        for identity, settings in self.channels.items():
            add_row(identity, settings["label"], settings["mode"])

        def refresh():
            if monitor.status == CHECKING or not monitor.discover:
                return
            names = Counter(name for name, _ in monitor.applications.values())
            entries = sorted(monitor.applications.items(), key=lambda item: (item[1][0].casefold(), item[0]))
            for identity, (name, detail) in entries:
                caption = f"{name} · {detail}" if names[name] > 1 and detail else name
                if identity not in applications:
                    add_row(identity, caption)
                else:
                    title, choice = applications[identity]
                    if title.get_text() != caption:
                        title.set_text(caption)
                        choice.update_property([Gtk.AccessibleProperty.LABEL], [caption])
            status.set_text(monitor.status.text if monitor.status else
                            "Start audio in another app to add it to this list.")

        def close(_dialog, response):
            if response == Gtk.ResponseType.OK:
                self.channels = {
                    identity: {"mode": modes[choice.get_selected()], "label": title.get_text()}
                    for identity, (title, choice) in applications.items() if choice.get_selected() in (1, 2, 3)
                }
            dialog.destroy()

        monitor = AudioMonitor(refresh)
        dialog.connect("map", lambda _: monitor.watch(set(), discover=True))
        dialog.connect("unmap", lambda _: monitor.watch(set()))
        dialog.connect("response", close)
        dialog.present()


class MixerOptions(Gtk.Box):
    def __init__(self, settings, *, on_page=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        if on_page:
            self.append(Gtk.Label(label="These settings apply to the mixer dials on this page.",
                                  xalign=0, wrap=True, css_classes=["muted"]))
        self.system = Gtk.CheckButton(label="Include system volume",
                                      active=settings.get("mixer_include_system", on_page) is True)
        self.microphone = Gtk.CheckButton(label="Include microphone",
                                          active=settings.get("mixer_include_microphone", on_page) is True)
        self.active_only = Gtk.CheckButton(label="Show only apps with active playback",
                                           active=settings.get("mixer_active_only") is True)
        self.active_only.set_tooltip_text("Each app keeps its slot until you exit the mixer.")
        self.channels = MixerChannels(settings)
        self.step = Gtk.SpinButton.new_with_range(1, 25, 1)
        self.step.set_value(mixer_step(settings))
        self.step.update_property([Gtk.AccessibleProperty.LABEL], ["Volume step (%)"])
        for field in (self.system, self.microphone, self.active_only, self.channels):
            self.append(field)
        row = Gtk.Box(spacing=8)
        row.append(Gtk.Label(label="Volume step (%)"))
        row.append(self.step)
        self.append(row)

    def read(self):
        self.step.update()
        return {"mixer_include_system": self.system.get_active(),
                "mixer_include_microphone": self.microphone.get_active(),
                "mixer_active_only": self.active_only.get_active(),
                "mixer_channels": self.channels.channels,
                "mixer_step": self.step.get_value_as_int()}


class AudioTarget(Gtk.Button):
    def __init__(self, kind, name="", *, name_label="", reassign=False):
        super().__init__(css_classes=["quiet"])
        self.kind = kind
        self.name = name if isinstance(name, str) else ""
        self.name_label = name_label if isinstance(name_label, str) else ""
        self.reassign = reassign
        self.update_label()
        self.connect("clicked", self.choose)

    def update_label(self):
        if self.kind == "application":
            self.set_label(self.name_label or "Choose a playback application")
        elif self.reassign:
            self.set_label("Choose a Linux audio device")
        else:
            self.set_label((self.name_label or self.name) if self.name else "System default")

    def change_kind(self, kind):
        if self.kind != kind:
            self.kind, self.name, self.name_label = kind, "", ""
            self.update_label()

    def choose(self, _button):
        owner = self.get_root()
        if owner is None:
            return
        kind = self.kind
        application = kind == "application"
        title = "Choose playback application" if application else f"Choose audio {kind}"
        dialog = Gtk.Dialog(title=title, modal=True, transient_for=owner, destroy_with_parent=True, default_width=390)
        dialog.add_css_class("streamlux")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        confirm = dialog.add_button("Use application" if application else "Use device", Gtk.ResponseType.OK)
        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["dialog-body"])
        status = Gtk.Label(label="Reading PipeWire audio…", xalign=0, wrap=True)
        controls.append(status)
        dialog.get_content_area().append(controls)
        names, labels = [], []
        picker = Gtk.DropDown.new_from_strings([] if application else ["System default"])
        picker.set_sensitive(False)
        confirm.set_sensitive(False)
        controls.append(picker)

        def update_confirmation(*_):
            confirm.set_sensitive(picker.get_sensitive() and picker.get_selected() < len(names))

        def received(choices, error):
            if not dialog.get_visible():
                return
            index = picker.get_selected()
            selection = names[index] if index < len(names) else self.name
            names.clear()
            labels.clear()
            if not application:
                names.append("")
                labels.append("System default")
            repeated = Counter(label for label, _ in choices.values())
            for name in sorted(choices, key=lambda item: (choices[item][0].casefold(), item)):
                names.append(name)
                label, detail = choices[name]
                if repeated[label] > 1:
                    label += f" · {detail}"
                labels.append(label)
            if self.name and self.name not in names:
                names.append(self.name)
                labels.append(f"{self.name_label or self.name} (unavailable)")
            picker.set_model(Gtk.StringList.new(labels))
            picker.set_selected(names.index(selection) if selection in names else Gtk.INVALID_LIST_POSITION)
            picker.set_sensitive(bool(choices) or not application or bool(self.name))
            update_confirmation()
            guidance = "Start playing audio in an application. It will appear here."
            message = error or (guidance if application and not choices else "")
            status.set_text(message)
            status.set_visible(bool(message))

        def selected(_, response):
            if response == Gtk.ResponseType.OK:
                index = picker.get_selected()
                if index < len(names):
                    self.name = names[index]
                    self.name_label = labels[index].removesuffix(" (unavailable)")
                    self.reassign = False
                    self.set_label(labels[index])
            dialog.destroy()

        picker.connect("notify::selected", update_confirmation)
        dialog.connect("response", selected)
        owner_unmapped = owner.connect("unmap", lambda _: dialog.destroy())
        dialog.connect("unmap", lambda _: owner.disconnect(owner_unmapped))
        last_result = None

        def choices_changed():
            nonlocal last_result
            if monitor.status == CHECKING or not (monitor.discover or monitor.device_kind):
                return
            choices = monitor.applications if application else {
                name: (node.label, name) for name, node in monitor.devices.items()
            }
            result = choices, monitor.status
            if result != last_result:
                last_result = result
                received(choices, monitor.status.text if monitor.status else "")

        monitor = AudioMonitor(choices_changed)
        dialog.connect("map", lambda _: monitor.watch(set(), discover=application, device_kind=None if application else kind))
        dialog.connect("unmap", lambda _: monitor.watch(set()))
        dialog.present()


class AudioField(Gtk.Box):
    def __init__(self, value="", settings=None, *, application=False, adjust_only=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        settings = settings or {}
        self.has_saved_label = "audio_label" in settings
        self.kinds = tuple(MEDIA_CLASSES)
        self.operations = ("adjust",) if adjust_only else tuple(OPERATIONS)
        kind = settings.get("audio_kind")
        kind = kind if kind in self.kinds else "output"
        operation = settings.get("audio_operation")
        operation = operation if operation in self.operations else "adjust"
        self.kind = Gtk.DropDown.new_from_strings(("Playback output", "Recording input"))
        self.kind.set_selected(self.kinds.index(kind))
        self.device_caption = self.add_field("Device type", self.kind)
        self.target = AudioTarget("application" if application else kind, settings.get("audio_target"),
                                  name_label=settings.get("audio_label"), reassign=settings.get("audio_reassign") is True)
        self.target_caption = self.add_field("Audio device", self.target)
        self.original_action = original_volume_action(settings)
        device = settings.get("deviceId")
        name = settings.get("friendlyName")
        self.original_device = ""
        if self.original_action and device != "default":
            self.original_device = name if isinstance(name, str) and name.strip() else device
        self.original_application = manual_volume_name(settings)
        self.original_application_target = settings.get("audio_kind") == "application"
        source = (f"Imported application · {self.original_application}" if self.original_application
                  else f"Imported device · {self.original_device}")
        self.original_caption = Gtk.Label(label=source, xalign=0, wrap=True,
                                          max_width_chars=32, css_classes=["subtle"])
        self.append(self.original_caption)
        self.kind.connect("notify::selected", lambda picker, _: self.target.change_kind(self.kinds[picker.get_selected()]))
        self.operation = Gtk.DropDown.new_from_strings([OPERATIONS[key] for key in self.operations])
        self.operation.set_selected(self.operations.index(operation))
        operation_caption = self.add_field("Operation", self.operation)
        operation_caption.set_visible(not adjust_only)
        self.operation.set_visible(not adjust_only)
        self.amount = Gtk.SpinButton.new_with_range(-100, 100, 1)
        self.caption = self.add_field("Volume step (%)", self.amount)
        try:
            self.amount.set_value(int(value))
        except ValueError:
            self.amount.set_value(5)
        self.operation.connect("notify::selected", self.show_amount)
        self.show_amount()
        self.set_application(application)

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

    def set_application(self, application):
        self.device_caption.set_visible(not application)
        self.kind.set_visible(not application)
        self.target.change_kind("application" if application else self.kinds[self.kind.get_selected()])
        caption = "Playback application" if application else "Audio device"
        self.target_caption.set_label(caption)
        self.target.update_property([Gtk.AccessibleProperty.LABEL], [caption])
        self.original_caption.set_visible(bool(
            self.original_application and application == self.original_application_target
            or self.original_device and not application
        ))

    def read(self, *, validate=False):
        operation = self.operations[self.operation.get_selected()]
        amount = str(self.amount.get_value_as_int()) if operation in {"adjust", "set"} else ""
        reassign = self.target.reassign
        if validate:
            if self.target.kind == "application" and not self.target.name:
                raise ValueError("Choose a playback application")
            if reassign:
                raise ValueError("Choose a Linux audio device for this imported binding")
            audio_adjustment(operation, amount, 1)
        settings = {"audio_kind": self.target.kind, "audio_target": self.target.name,
                    "audio_operation": operation, "audio_reassign": reassign}
        if self.target.kind == "application":
            settings["audio_label"] = self.target.name_label
        else:
            label = self.target.name_label if self.target.name and not reassign else ""
            if label or self.has_saved_label:
                settings["audio_label"] = label
            if self.original_action:
                settings[ELGATO_VOLUME_ACTION] = self.original_action
        return amount, settings
