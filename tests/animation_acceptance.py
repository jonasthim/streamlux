"""Verify short frame playback and on-screen timer lifecycle in a package."""

import argparse
import io
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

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
    from streamlux.model import Binding, Store
    from streamlux.ui import Application, GLib

    store = Store(config)
    workspace = store.load()
    with io.BytesIO() as raw:
        red, blue = (Image.new("RGB", (72, 72), color) for color in ("red", "blue"))
        red.save(raw, "GIF", save_all=True, append_images=[blue], duration=[50, 50], loop=0)
        image = store_image(store.images, raw.getvalue())
    workspace.profile.page.icon = image
    workspace.profile.page.keys["0,0"] = Binding("paste_text", value="Animation", image=image, show_title=False)
    store.save(workspace)

    app = Application(SimpleNamespace(config=config, preview=True, background=False))
    app.register(None)
    app.activate()
    window = app.window
    context = GLib.MainContext.default()

    def observe_playback(previews, panel):
        samples = [[] for _ in range(len(previews) + 1)]
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            images = [widget.frame_index for widget in previews]
            art = panel.rendered.get(0)
            images.append(art[2] if art else None)
            for history, frame in zip(samples, images, strict=True):
                if frame is not None and (not history or frame != history[-1]):
                    history.append(frame)
            if all(len(history) >= 6 and len(set(history)) == 2 for history in samples):
                return
            time.sleep(.005)
        raise AssertionError(f"Fast animation frame changes for key, page and panel: {[len(s) for s in samples]}")

    try:
        assert desktop in type(window.get_display()).__name__.casefold()
        assert window.hardware.deck is None
        if compact:
            window.set_default_size(960, 660)
        key, = descendants(window.console, AnimatedImage)
        icon, = descendants(window.pages, AnimatedImage)
        window.open_control_panel()
        panel = window.panel
        observe_playback([key, icon], panel)
        assert panel.artwork_source is not None
        panel.hide_controls()
        assert panel.artwork_source is None
        window.open_control_panel()
        observe_playback([], panel)
        window.session_lock_changed(True)
        assert panel.artwork_source is None
        window.session_lock_changed(False)
        observe_playback([], panel)
        window.close_control_panel(panel)
        assert panel.artwork_source is None
        print(f"{desktop}: played 50 ms frames on editor keys, page icons and on-screen controls, "
              "and restarted playback after hiding and unlocking")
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
