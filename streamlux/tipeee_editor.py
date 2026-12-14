"""Choose an element from the signed-in TipeeeStream account."""

from gi.repository import Gtk

from .classic_layout import CLASSIC_TIPEEE_ELEMENT
from .tipeee import TIPEEE_TRIGGER, TipeeeTarget


class TipeeeElementField(Gtk.Box):
    def __init__(self, owner, binding):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.owner = owner
        self.target = None
        if binding.kind == TIPEEE_TRIGGER:
            try:
                self.target = TipeeeTarget.from_binding(binding)
            except ValueError:
                pass
        self.original = (binding.settings.get("sceneId"), binding.settings.get("sourceId")) if (
            binding.kind == "unavailable" and binding.value == CLASSIC_TIPEEE_ELEMENT
        ) else (None, None)
        self.caption = Gtk.Label(xalign=0, wrap=True, css_classes=["muted"])
        self.append(self.caption)
        choose = Gtk.Button(label="Choose TipeeeStream element", css_classes=["quiet"])
        choose.connect("clicked", self.open_picker)
        self.append(choose)
        self.show_target()

    def show_target(self):
        self.caption.set_text(self.target.name if self.target else "No TipeeeStream element selected")

    def open_picker(self, _button):
        try:
            config = self.owner.checked_tipeee_settings()
        except ValueError as error:
            self.owner.flash(str(error), True)
            return

        def selected(target):
            self.target = target
            self.show_target()

        chooser = TipeeeChooser(self.get_root(), self.owner.tipeee, config, self.target, self.original, selected)
        chooser.present()
        chooser.load_catalog()

    def read(self, *, validate=False):
        if self.target:
            return self.target.name, self.target.settings
        if validate:
            raise ValueError("Choose a TipeeeStream scene element")
        return "", {}


class TipeeeChooser(Gtk.Dialog):
    def __init__(self, parent, client, config, previous, original, selected):
        super().__init__(title="Choose TipeeeStream element", transient_for=parent, modal=True, default_width=420)
        self.add_css_class("streamlux")
        self.client = client
        self.config = config
        self.previous = previous
        self.original = original
        self.selected = selected
        self.pending = None
        self.catalog = None
        self.items = ()
        self.add_button("Cancel", Gtk.ResponseType.CANCEL).add_css_class("quiet")
        self.use_element = self.add_button("Use element", Gtk.ResponseType.OK)
        self.use_element.add_css_class("accent")
        self.use_element.set_sensitive(False)
        self.scene_picker = Gtk.DropDown(enable_search=True, sensitive=False)
        self.item_picker = Gtk.DropDown(enable_search=True, sensitive=False)
        self.status = Gtk.Label(label="Reading TipeeeStream scenes…", xalign=0, wrap=True)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["dialog-body"])
        for title, picker in (("TipeeeStream scene", self.scene_picker), ("Scene element", self.item_picker)):
            content.append(Gtk.Label(label=title, xalign=0))
            picker.update_property([Gtk.AccessibleProperty.LABEL], [title])
            content.append(picker)
        content.append(self.status)
        self.get_content_area().append(content)
        self.scene_picker.connect("notify::selected", self.load_elements)
        self.item_picker.connect("notify::selected", self.selection_changed)
        self.connect("response", self.respond)
        self.connect("close-request", self.cancel)

    def fetch(self, operation, ready, *arguments):
        def received(result, error):
            self.pending = None
            if self.get_visible():
                if error:
                    self.failed(error)
                else:
                    ready(result)

        try:
            self.pending = operation(self.config, *arguments, received)
        except ValueError as error:
            self.failed(str(error))

    def failed(self, message):
        self.scene_picker.set_sensitive(self.catalog is not None and bool(self.catalog.scenes))
        self.status.set_text(message)

    def load_catalog(self):
        self.fetch(self.client.catalog, self.show_scenes)

    def preferred_ids(self):
        if self.previous and self.previous.account_id == self.catalog.account_id:
            return self.previous.scene_id, self.previous.item_id
        return self.original

    def show_scenes(self, catalog):
        self.catalog = catalog
        if not catalog.scenes:
            self.failed("This TipeeeStream account has no remote scenes")
            return
        preferred, _ = self.preferred_ids()
        self.scene_picker.handler_block_by_func(self.load_elements)
        self.scene_picker.set_model(Gtk.StringList.new([scene.name for scene in catalog.scenes]))
        self.scene_picker.set_selected(next((index for index, scene in enumerate(catalog.scenes)
                                             if scene.id == preferred), 0))
        self.scene_picker.handler_unblock_by_func(self.load_elements)
        self.load_elements()

    def load_elements(self, *_):
        index = self.scene_picker.get_selected()
        if not self.catalog or index >= len(self.catalog.scenes):
            return
        self.items = ()
        self.scene_picker.set_sensitive(False)
        self.item_picker.set_model(None)
        self.item_picker.set_sensitive(False)
        self.use_element.set_sensitive(False)
        self.status.set_text("Reading TipeeeStream elements…")
        scene = self.catalog.scenes[index]
        self.fetch(self.client.elements, self.show_elements, self.catalog, scene)

    def show_elements(self, items):
        self.items = items
        self.scene_picker.set_sensitive(True)
        if not items:
            self.status.set_text("This scene has no elements with a trigger")
            return
        preferred_scene, preferred_item = self.preferred_ids()
        self.item_picker.set_model(Gtk.StringList.new([item.name for item in items]))
        self.item_picker.set_selected(next((index for index, item in enumerate(items)
                                            if (item.scene_id, item.item_id) == (preferred_scene, preferred_item)),
                                           Gtk.INVALID_LIST_POSITION))
        self.item_picker.set_sensitive(True)
        self.selection_changed()
        self.status.set_text("")

    def selection_changed(self, *_):
        self.use_element.set_sensitive(self.item_picker.get_selected() < len(self.items))

    def cancel(self, *_):
        if self.pending is not None:
            self.pending.cancel()
            self.pending = None

    def respond(self, _, response):
        index = self.item_picker.get_selected()
        if response == Gtk.ResponseType.OK and index < len(self.items):
            self.selected(self.items[index])
        self.cancel()
        self.destroy()
