"""GTK previews for workspace artwork."""

import gi
from PIL import Image, ImageOps

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

from .image_animation import elapsed_ms, stored_animation


class AnimatedImage(Gtk.Image):
    def __init__(self, path, size):
        super().__init__(pixel_size=size)
        self.path = path
        self.size = size
        self.frame_index = None
        self.source = None
        self.playing = True
        self.connect("map", lambda _: self.refresh())
        self.connect("unmap", lambda _: self.stop())

    def refresh(self):
        self.source = None
        if self.playing and (animation := stored_animation(self.path)):
            now = elapsed_ms()
            index, frame, remaining = animation.sample(now)
            if self.frame_index != index:
                preview = ImageOps.contain(frame, (self.size, self.size), Image.Resampling.LANCZOS)
                texture = Gdk.MemoryTexture.new(preview.width, preview.height, Gdk.MemoryFormat.R8G8B8A8,
                                                GLib.Bytes.new(preview.tobytes()), preview.width * 4)
                self.set_from_paintable(texture)
                self.frame_index = index
            self.source = GLib.timeout_add(max(1, now + remaining - elapsed_ms()), self.refresh)
        return GLib.SOURCE_REMOVE

    def set_playing(self, playing):
        if playing == self.playing:
            return
        self.playing = playing
        if playing and self.get_mapped():
            self.refresh()
        else:
            self.stop()

    def stop(self):
        if self.source is not None:
            GLib.source_remove(self.source)
            self.source = None


def artwork_image(path, size, *, scale_static=False):
    if stored_animation(path):
        return AnimatedImage(path, size)
    if scale_static:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), size, size, True)
        return Gtk.Image.new_from_pixbuf(pixbuf)
    image = Gtk.Image.new_from_file(str(path))
    image.set_pixel_size(size)
    return image
