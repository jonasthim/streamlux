"""Browse installed icon packs and copy selected artwork into the workspace."""

from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

import gi
from PIL import Image

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from .icon_packs import PACK_SUFFIX, install_icon_pack, read_icon, read_icon_pack
from .importer import normalize_image, store_image

PAGE_SIZE = 30
PACK_ERRORS = (OSError, ValueError, TypeError, KeyError, RuntimeError, BadZipFile, ZlibError)
IMAGE_ERRORS = (GLib.Error, Image.DecompressionBombError, Image.DecompressionBombWarning, *PACK_ERRORS)


class IconLibrary(Gtk.Dialog):
    def __init__(self, parent, store, pick_file, selected):
        super().__init__(transient_for=parent, title="Icon library", modal=True,
                         default_width=640, default_height=540)
        self.add_css_class("streamlux")
        self.store = store
        self.pick_file = pick_file
        self.selected = selected
        self.packs = []
        self.offset = 0

        body = self.get_content_area()
        body.add_css_class("dialog-body")
        body.set_spacing(8)
        tools = Gtk.Box(spacing=8)
        self.pack_picker = Gtk.DropDown(hexpand=True)
        self.pack_picker.update_property([Gtk.AccessibleProperty.LABEL], ["Installed icon pack"])
        tools.append(self.pack_picker)
        add = Gtk.Button(label="Add icon pack", css_classes=["quiet"])
        add.connect("clicked", self.add_pack)
        tools.append(add)
        self.remove = Gtk.Button(label="Remove pack", css_classes=["quiet"])
        self.remove.connect("clicked", self.remove_pack)
        tools.append(self.remove)
        body.append(tools)

        self.attribution = Gtk.Label(xalign=0, wrap=True, css_classes=["subtle"])
        body.append(self.attribution)
        self.search = Gtk.SearchEntry(placeholder_text="Search by name or tag")
        body.append(self.search)
        self.search.connect("search-changed", self.reset_page)
        self.grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=6, homogeneous=True,
                                row_spacing=6, column_spacing=6, valign=Gtk.Align.START)
        self.scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.scroll.set_child(self.grid)
        body.append(self.scroll)
        self.message = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["subtle"])
        body.append(self.message)

        pager = Gtk.Box(spacing=8)
        self.previous = Gtk.Button(label="Previous", css_classes=["quiet"])
        self.previous.connect("clicked", lambda _: self.move_page(-PAGE_SIZE))
        pager.append(self.previous)
        self.count = Gtk.Label(hexpand=True, css_classes=["subtle"])
        pager.append(self.count)
        self.next = Gtk.Button(label="Next", css_classes=["quiet"])
        self.next.connect("clicked", lambda _: self.move_page(PAGE_SIZE))
        pager.append(self.next)
        body.append(pager)
        self.add_button("Close", Gtk.ResponseType.CLOSE).add_css_class("quiet")
        self.connect("response", lambda *_: self.destroy())
        self.pack_handler = self.pack_picker.connect("notify::selected", self.reset_page)
        failed = 0
        for path in store.icon_packs.glob(f"*{PACK_SUFFIX}"):
            try:
                self.packs.append(read_icon_pack(path))
            except PACK_ERRORS:
                failed += 1
        self.populate_packs()
        if failed:
            self.show_message(f"Could not read {failed} installed icon {'pack' if failed == 1 else 'packs'}.")

    @property
    def current_pack(self):
        index = self.pack_picker.get_selected()
        return self.packs[index] if index < len(self.packs) else None

    def populate_packs(self, selected=None):
        self.packs.sort(key=lambda pack: (pack.name.casefold(), pack.version, pack.path.name))
        names = [f"{pack.name} · {pack.version}" if pack.version else pack.name for pack in self.packs]
        index = next((i for i, pack in enumerate(self.packs) if pack.path == selected), 0)
        self.pack_picker.handler_block(self.pack_handler)
        self.pack_picker.set_model(Gtk.StringList.new(names))
        self.pack_picker.set_selected(index if self.packs else Gtk.INVALID_LIST_POSITION)
        self.pack_picker.handler_unblock(self.pack_handler)
        self.pack_picker.set_sensitive(bool(self.packs))
        self.reset_page()

    def reset_page(self, *_):
        self.offset = 0
        self.render_page()

    def move_page(self, offset):
        self.offset += offset
        self.render_page()

    def show_message(self, message):
        self.message.set_text(message)
        self.message.set_visible(bool(message))

    def render_page(self):
        while child := self.grid.get_first_child():
            self.grid.remove(child)
        self.scroll.get_vadjustment().set_value(0)
        self.show_message("")
        pack = self.current_pack
        self.remove.set_sensitive(pack is not None)
        self.search.set_sensitive(pack is not None)
        self.attribution.set_text(pack.author if pack else "")
        self.attribution.set_visible(bool(pack and pack.author))
        words = self.search.get_text().casefold().split()
        matches = [icon for icon in pack.icons if all(word in icon.terms for word in words)] if pack else []
        end = min(self.offset + PAGE_SIZE, len(matches))
        self.previous.set_sensitive(self.offset > 0)
        self.next.set_sensitive(end < len(matches))
        self.count.set_text(f"{self.offset + 1}–{end} of {len(matches)}" if matches else "")
        if not matches:
            self.show_message("No matching icons." if pack else "Add an Elgato icon pack to browse its artwork.")
            return
        try:
            with ZipFile(pack.path) as archive:
                for icon in matches[self.offset:end]:
                    self.grid.append(self.tile(archive, pack, icon))
        except PACK_ERRORS as error:
            self.show_message(f"Could not open the icon pack. {error}")

    def tile(self, archive, pack, icon):
        button = Gtk.Button(css_classes=["quiet"])
        button.set_tooltip_text(icon.name)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        preview = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, width_request=56, height_request=56,
                              can_shrink=True, halign=Gtk.Align.CENTER, css_classes=["icon-library-preview"])
        content.append(preview)
        content.append(Gtk.Label(label=icon.name, max_width_chars=14, ellipsize=Pango.EllipsizeMode.END))
        button.set_child(content)
        try:
            png = normalize_image(read_icon(archive, icon), svg=icon.svg, size=(56, 56))
            preview.set_paintable(Gdk.Texture.new_from_bytes(GLib.Bytes.new(png)))
        except IMAGE_ERRORS:
            button.set_sensitive(False)
        button.connect("clicked", lambda _: self.choose(pack, icon))
        return button

    def add_pack(self, _button):
        def install(path):
            try:
                pack = install_icon_pack(path, self.store.icon_packs)
            except PACK_ERRORS as error:
                self.show_message(f"Could not add the icon pack. {error}")
                return
            self.packs = [item for item in self.packs if item.path != pack.path]
            self.packs.append(pack)
            self.search.set_text("")
            self.populate_packs(pack.path)

        self.pick_file("Add Elgato icon pack", [f"*{PACK_SUFFIX}", "*.streamdeckiconpack", "*.zip", "*.ZIP"],
                       install, parent=self)

    def remove_pack(self, _button):
        pack = self.current_pack
        if pack is None:
            return
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, text=f"Remove {pack.name}?",
                                   secondary_text="This removes the archive from the icon library.")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Remove pack", Gtk.ResponseType.OK).add_css_class("destructive-action")
        dialog.set_default_response(Gtk.ResponseType.CANCEL)

        def response(_, answer):
            dialog.destroy()
            if answer != Gtk.ResponseType.OK:
                return
            try:
                pack.path.unlink(missing_ok=True)
            except OSError as error:
                self.show_message(f"Could not remove the icon pack. {error}")
                return
            self.packs.remove(pack)
            self.populate_packs()

        dialog.connect("response", response)
        dialog.present()

    def choose(self, pack, icon):
        try:
            with ZipFile(pack.path) as archive:
                image = store_image(self.store.images, read_icon(archive, icon), svg=icon.svg)
        except IMAGE_ERRORS as error:
            self.show_message(f"Could not apply the icon. {error}")
            return
        self.selected(image)
        self.destroy()
