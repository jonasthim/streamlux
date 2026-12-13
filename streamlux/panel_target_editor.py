"""Choose where a key or sequence step opens on-screen controls."""

from gi.repository import Gtk

from .panel_target import (
    MAIN_PANEL,
    PANEL_PROFILE,
    PANEL_TARGET,
    panel_profile,
    panel_target,
)


class PanelTargetField(Gtk.Box):
    def __init__(self, owner, binding):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        settings = binding.settings if binding.kind == "toggle_panel" else {}
        self.saved_panels = owner.workspace.virtual_panels
        self.profiles = {profile.id: profile for profile in owner.workspace.profiles}
        target = panel_target(settings)
        panels = {"": "This panel", MAIN_PANEL: "Main controls"}
        panels.update({identity: panel.name for identity, panel in self.saved_panels.items()})
        if target not in panels:
            name = settings.get("panel_target_name") or "Saved panel"
            panels[target] = "Choose a local panel" if target is None else f"{name} · Unavailable"
        self.targets, self.target_picker = self.picker("Panel to toggle", panels, target)

        profile = panel_profile(settings, self.profiles.values())
        profiles = {"": "Keep current profile", **{identity: item.name for identity, item in self.profiles.items()}}
        if profile not in profiles:
            profiles[profile] = "Choose a launch profile"
        self.destinations, self.profile_picker = self.picker("Profile when opening", profiles, profile)
        original = []
        for field, caption in (("DeviceID", "Windows panel"), ("ProfileID", "Windows profile")):
            value = settings.get(field)
            if isinstance(value, str) and value and value.isprintable():
                original.append(f"{caption} · {value[:128]}")
        if original:
            self.append(Gtk.Label(label="\n".join(original), xalign=0, wrap=True,
                                  selectable=True, css_classes=["subtle"]))

    def picker(self, caption, choices, selected):
        keys = tuple(choices)
        self.append(Gtk.Label(label=caption, xalign=0, css_classes=["field-label"]))
        control = Gtk.DropDown.new_from_strings(list(choices.values()))
        control.update_property([Gtk.AccessibleProperty.LABEL], [caption])
        control.set_selected(keys.index(selected))
        self.append(control)
        return keys, control

    def read(self):
        target = self.targets[self.target_picker.get_selected()]
        profile = self.destinations[self.profile_picker.get_selected()]
        settings = {PANEL_TARGET: target, PANEL_PROFILE: profile}
        if target in self.saved_panels:
            settings["panel_target_name"] = self.saved_panels[target].name
        elif target in {"", MAIN_PANEL}:
            settings["panel_target_name"] = ""
        return settings
