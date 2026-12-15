"""Verify short frame playback and on-screen timer lifecycle in a package."""

import argparse
import io
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image


def descendants(parent, kind):
    child = parent.get_first_child()
    while child is not None:
        if isinstance(child, kind):
            yield child
        yield from descendants(child, kind)
        child = child.get_next_sibling()


def exercise(config, desktop, compact):
    from streamlux.animated_image import AnimatedImage
    from streamlux.importer import store_image
    from streamlux.model import Binding, DialStack, Store
    from streamlux.ui import Application, GLib, Gtk

    store = Store(config)
    workspace = store.load()
    fixture = config.with_name("artwork.gif")
    with io.BytesIO() as raw:
        red, blue = (Image.new("RGB", (72, 72), color) for color in ("red", "blue"))
        red.save(raw, "GIF", save_all=True, append_images=[blue], duration=[50, 50], loop=0)
        fixture.write_bytes(raw.getvalue())
        image = store_image(store.images, fixture.read_bytes())
    with io.BytesIO() as raw:
        Image.new("RGB", (72, 72), "green").save(raw, "PNG")
        alternate = store_image(store.images, raw.getvalue())
    workspace.profile.preview_model = "Stream Deck +"
    workspace.profile.page.icon = image
    workspace.profile.page.keys["0,0"] = Binding("paste_text", value="Animation", image=image, show_title=False)
    workspace.profile.page.dial_stacks["0"] = DialStack([
        {"press": Binding("paste_text", "Animated", "First", show_title=False)},
        {"press": Binding("paste_text", "Static", "Second", image=alternate)},
    ], wheel=True)
    store.save(workspace)

    app = Application(SimpleNamespace(config=config, preview=True, background=False))
    app.register(None)
    app.activate()
    window = app.window
    context = GLib.MainContext.default()

    def wait_until(predicate):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return True
            time.sleep(.005)
        return False

    def observe_playback(previews, panel):
        samples = [[] for _ in range(len(previews) + 1)]

        def capture():
            images = [widget.frame_index for widget in previews]
            art = panel.rendered.get(0)
            images.append(art[2] if art else None)
            for history, frame in zip(samples, images, strict=True):
                if frame is not None and (not history or frame != history[-1]):
                    history.append(frame)
            return all(len(history) >= 6 and len(set(history)) == 2 for history in samples)

        assert wait_until(capture), f"Fast animation frame counts: {[len(s) for s in samples]}"

    try:
        assert desktop in type(window.get_display()).__name__.casefold()
        assert window.hardware.deck is None
        if compact:
            window.set_default_size(960, 660)
        window.choose_dial(0)
        choose_image = next(button for button in descendants(window.editor, Gtk.Button)
                            if button.get_tooltip_text() == "Choose image" and button.get_visible())
        assert wait_until(choose_image.get_mapped), "The action wheel image picker is hidden"

        def choose_fixture(title, patterns, apply):
            assert "*.gif" in patterns
            apply(fixture)

        with patch.object(window, "pick_file", side_effect=choose_fixture):
            choose_image.emit("clicked")
        next(button for button in descendants(window.editor, Gtk.Button)
             if button.get_label() == "Save binding").emit("clicked")
        assert store.load().profile.page.dial_binding(0, "press").image == image
        editor_dial = window.editor_dial_status[0][0]
        dial, = descendants(editor_dial, AnimatedImage)
        key, = (widget for widget in descendants(window.console, AnimatedImage) if widget is not dial)
        icon, = descendants(window.pages, AnimatedImage)
        window.open_control_panel()
        panel = window.panel
        dial_button = panel.buttons["dials", 0]
        content = dial_button.get_child()
        dial_artwork = content.artwork
        assert isinstance(dial_artwork, AnimatedImage)
        assert content.path.name == image and not content.caption.get_visible()
        assert "Action 1 of 2" in dial_button.get_tooltip_text()
        observe_playback([key, icon, dial, dial_artwork], panel)
        assert dial.get_width() >= 26 and dial_artwork.get_width() >= 26
        assert panel.artwork_source is not None
        panel.hide_controls()
        assert panel.artwork_source is None and dial_artwork.source is None
        window.open_control_panel()
        observe_playback([dial_artwork], panel)
        window.session_lock_changed(True)
        assert panel.artwork_source is None and dial_artwork.source is None
        window.session_lock_changed(False)
        observe_playback([dial_artwork], panel)
        panel.buttons["cw", 0].emit("clicked")
        assert wait_until(lambda: content.path and content.path.name == alternate)
        assert content.caption.get_visible() and content.caption.get_label() == "Static\nAction 2 of 2"
        assert dial_artwork.source is None
        assert content.artwork.get_paintable() is not None and not isinstance(content.artwork, AnimatedImage)
        assert wait_until(lambda: any(widget.get_paintable() is not None
                                      for widget in descendants(window.editor_dial_status[0][0], Gtk.Image)))
        panel.buttons["ccw", 0].emit("clicked")
        assert wait_until(lambda: isinstance(content.artwork, AnimatedImage))
        observe_playback([content.artwork], panel)
        window.close_control_panel(panel)
        assert panel.artwork_source is None and content.artwork.source is None
        print(f"{desktop}: assigned dial art, played 50 ms frames on keys, page icons and dials, switched artwork, "
              "and resumed after hiding and unlocking")
    finally:
        app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), required=True)
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))
    with TemporaryDirectory(prefix="streamlux-animation-") as work:
        exercise(Path(work) / "workspace.json", args.desktop, args.compact)


if __name__ == "__main__":
    main()
