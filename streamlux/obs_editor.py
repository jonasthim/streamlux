"""Edit OBS scenes and scene item visibility."""

from collections import Counter

from gi.repository import Gtk

from .actions import OBS_RETURN_SCENE, return_scene_target
from .obs import OBS_TARGETS, VISIBILITY_MODES, ObsSource, scene_items
from .obs_compat import OBS_TARGET_COLLECTION, ClassicObsTarget


class ClassicObsTargetField(Gtk.Box):
    def __init__(self, owner, binding, entry, source):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.owner = owner
        self.kind = binding.kind
        self.entry = entry
        self.source = source
        self.target = ClassicObsTarget.from_binding(binding)
        self.binding_kind = self.target.kind if self.target else binding.kind
        self.original = binding.settings.get("classic_obs") if self.target else None
        collection = binding.settings.get(OBS_TARGET_COLLECTION)
        self.collection = collection if isinstance(collection, str) else ""
        self.caption = Gtk.Label(xalign=0, wrap=True, css_classes=["muted"])
        self.match = Gtk.Button(label="Match saved OBS target", css_classes=["quiet"])
        self.match.connect("clicked", self.start)
        self.entry.connect("changed", lambda _: self.clear_collection())
        self.append(self.caption)
        self.append(self.match)
        self.show_kind(binding.kind)

    def update_caption(self):
        if self.collection:
            self.caption.set_text(f"OBS collection · {self.collection}")
        elif self.target:
            self.caption.set_text(f"Original OBS target · {self.target.description}")
        self.caption.set_visible(bool(self.collection or self.target))

    def clear_collection(self):
        self.collection = ""
        self.update_caption()

    def show_kind(self, kind):
        self.kind = kind
        self.set_visible(kind == self.binding_kind and bool(self.target or self.collection))
        self.match.set_visible(bool(self.target and self.target.can_match))
        self.update_caption()

    def start(self, _button):
        target = self.target
        if target is None or not target.can_match:
            return
        original = self.entry.get_text(), self.source.source

        def matched(result, error):
            self.match.set_sensitive(True)
            if self.get_root() is None or self.kind != target.kind:
                return
            if error:
                self.owner.flash(error, True)
                return
            if original != (self.entry.get_text(), self.source.source):
                return
            if isinstance(result, ObsSource):
                self.source.set_source(result)
            else:
                self.entry.set_text(result)
                self.collection = target.collection
                self.update_caption()
            self.owner.flash("Matched the saved OBS target. Save the binding to use it.")

        try:
            self.owner.obs.match_classic_target(self.owner.checked_obs_settings(), target, matched)
        except ValueError as error:
            self.owner.flash(str(error), True)
        else:
            self.match.set_sensitive(False)

    def read(self, kind, settings):
        if kind == self.binding_kind and self.original is not None:
            settings = {**settings, "classic_obs": self.original}
        if kind in OBS_TARGETS:
            settings = settings.copy()
            settings.pop(OBS_TARGET_COLLECTION, None)
            if kind == self.binding_kind and self.collection:
                settings[OBS_TARGET_COLLECTION] = self.collection
        return settings


class ObsSceneReturnField(Gtk.Box):
    def __init__(self, owner, binding):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        stored = binding.settings.get(OBS_RETURN_SCENE) if binding.kind == "obs_scene" else ""
        self.entry = Gtk.Entry(text=stored if isinstance(stored, str) else "", placeholder_text="Optional")
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], ["OBS return scene"])
        self.append(Gtk.Label(label="Return scene when already active", xalign=0, css_classes=["field-label"]))
        self.append(self.entry)
        choose = Gtk.Button(label="Choose return scene", css_classes=["quiet"])
        choose.connect("clicked", lambda _: owner.choose_obs_target(self.entry, "scene"))
        self.append(choose)

    def read(self, scene, settings, *, validate=False):
        target = self.entry.get_text()
        updated = settings.copy()
        if target.strip():
            updated[OBS_RETURN_SCENE] = target
        else:
            updated.pop(OBS_RETURN_SCENE, None)
        if validate:
            return_scene_target(scene, updated)
        return updated


class ObsSourceField(Gtk.Box):
    def __init__(self, owner, binding):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.owner = owner
        try:
            self.source = ObsSource.from_binding(binding) if binding.kind == "obs_source" else None
        except ValueError:
            self.source = None
        self.caption = Gtk.Label(xalign=0, wrap=True, css_classes=["muted"])
        self.choose = Gtk.Button(label="Choose OBS scene source", css_classes=["quiet"])
        self.choose.connect("clicked", self.open_picker)
        self.mode = Gtk.DropDown.new_from_strings(VISIBILITY_MODES)
        self.mode.update_property([Gtk.AccessibleProperty.LABEL], ["OBS source visibility"])
        saved = binding.settings.get("obs_visibility") if binding.kind == "obs_source" else None
        self.mode.set_selected(VISIBILITY_MODES.index(saved) if saved in VISIBILITY_MODES else 0)
        for control in (self.caption, self.choose, self.mode):
            self.append(control)
        self.show_target()

    def show_target(self):
        source = self.source
        self.caption.set_text(f"{source.collection} · {source.container} · {source.name}" if source
                              else "No OBS scene source selected")

    def set_source(self, source):
        self.source = source
        self.show_target()

    def open_picker(self, _button):
        picker = ObsSourceChooser(self.get_root(), self.owner.request_obs, self.source, self.set_source)
        picker.present()
        picker.fetch("GetSceneCollectionList", picker.collection_received)

    def read(self, *, validate=False):
        if self.source is None:
            if validate:
                raise ValueError("Choose an OBS scene source")
            return "", {}
        return self.source.name, {**self.source.settings, "obs_visibility": VISIBILITY_MODES[self.mode.get_selected()]}


class ObsSourceChooser(Gtk.Dialog):
    def __init__(self, parent, request, previous, selected):
        super().__init__(title="Choose OBS scene source", transient_for=parent, modal=True, default_width=420)
        self.add_css_class("streamlux")
        self.request = request
        self.previous = previous
        self.selected = selected
        self.pending = None
        self.collection = ""
        self.containers = []
        self.items = []
        self.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        self.use_source = self.add_button("Use source", Gtk.ResponseType.OK)
        self.use_source.add_css_class("accent")
        self.use_source.set_sensitive(False)
        self.container_picker = Gtk.DropDown(enable_search=True, sensitive=False)
        self.item_picker = Gtk.DropDown(enable_search=True, sensitive=False)
        self.status = Gtk.Label(label="Reading the current OBS scene collection…", xalign=0, wrap=True)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["dialog-body"])
        for label, picker in (("Scene or group", self.container_picker), ("Source", self.item_picker)):
            content.append(Gtk.Label(label=label, xalign=0))
            picker.update_property([Gtk.AccessibleProperty.LABEL], [label])
            content.append(picker)
        content.append(self.status)
        self.get_content_area().append(content)
        self.container_picker.connect("notify::selected", self.container_changed)
        self.connect("response", self.respond)

    def fetch(self, operation, next_step, parameters=None):
        def received(data, error):
            self.pending = None
            if not self.get_visible():
                return
            if error:
                self.failed(error)
                return
            try:
                next_step(data)
            except (TypeError, ValueError) as exc:
                self.failed(str(exc))

        try:
            self.pending = self.request(operation, parameters, received)
        except ValueError as exc:
            self.failed(str(exc))

    def failed(self, message):
        self.container_picker.set_sensitive(self.container_picker.get_model() is not None)
        self.status.set_text(message)

    def collection_received(self, data):
        collection = data.get("currentSceneCollectionName")
        if not isinstance(collection, str) or not collection:
            raise ValueError("OBS returned an invalid scene collection")
        self.collection = collection
        self.fetch("GetSceneList", self.scenes_received)

    def scenes_received(self, data):
        scenes = data.get("scenes")
        if not isinstance(scenes, list):
            raise TypeError("OBS returned an invalid scene list")
        self.containers = [(scene["sceneName"], False) for scene in reversed(scenes)
                           if isinstance(scene, dict) and isinstance(scene.get("sceneName"), str)]
        self.fetch("GetGroupList", self.groups_received)

    def groups_received(self, data):
        groups = data.get("groups")
        if not isinstance(groups, list):
            raise TypeError("OBS returned an invalid group list")
        self.containers.extend((group, True) for group in groups if isinstance(group, str))
        if not self.containers:
            raise ValueError("The current OBS collection has no scenes or groups")
        previous = self.previous
        match = (previous.container, previous.group) if previous and previous.collection == self.collection else None
        self.container_picker.handler_block_by_func(self.container_changed)
        self.container_picker.set_model(Gtk.StringList.new(
            [f"{name} (group)" if group else name for name, group in self.containers]))
        self.container_picker.set_selected(self.containers.index(match) if match in self.containers else 0)
        self.container_picker.handler_unblock_by_func(self.container_changed)
        self.container_changed()

    def container_changed(self, *_):
        self.items = []
        self.container_picker.set_sensitive(False)
        self.item_picker.set_model(None)
        self.item_picker.set_sensitive(False)
        self.use_source.set_sensitive(False)
        self.status.set_text("Reading OBS sources…")
        self.fetch("GetSceneCollectionList", self.load_items)

    def require_collection(self, data):
        if data.get("currentSceneCollectionName") != self.collection:
            raise ValueError("The OBS scene collection changed. Reopen the source chooser.")

    def load_items(self, data):
        self.require_collection(data)
        name, group = self.containers[self.container_picker.get_selected()]
        self.fetch("GetGroupSceneItemList" if group else "GetSceneItemList",
                   self.verify_items, {"sceneName": name})

    def verify_items(self, data):
        items = scene_items(data)

        def display(verified):
            self.require_collection(verified)
            self.items_received(items)

        self.fetch("GetSceneCollectionList", display)

    def items_received(self, items):
        self.items = items
        names = Counter(item["sourceName"] for item in self.items)
        self.item_picker.set_model(Gtk.StringList.new(
            [f"{item['sourceName']} (item {item['sceneItemId']})" if names[item["sourceName"]] > 1
             else item["sourceName"] for item in self.items]))
        if self.previous:
            for index in range(len(self.items)):
                if self.source_at(index) == self.previous:
                    self.item_picker.set_selected(index)
                    break
        self.status.set_text(self.collection if self.items else "This scene or group has no sources")
        self.container_picker.set_sensitive(True)
        self.item_picker.set_sensitive(bool(self.items))
        self.use_source.set_sensitive(bool(self.items))

    def source_at(self, index):
        name, group = self.containers[self.container_picker.get_selected()]
        item = self.items[index]
        return ObsSource(self.collection, name, item["sourceName"], item["sceneItemId"], group)

    def respond(self, _dialog, response):
        if self.pending is not None:
            self.pending.cancel()
        elif response == Gtk.ResponseType.OK and self.items:
            self.selected(self.source_at(self.item_picker.get_selected()))
        self.destroy()
