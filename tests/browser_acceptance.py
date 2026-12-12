"""Verify that saved website actions pass a URI to the selected or default browser."""

import argparse
import os
import shlex
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

BROWSER = "dev.streamlux.QaBrowser.desktop"
ADDRESS = "site.example/page?return=https://example.org&mode=read"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["x11", "wayland"], required=True)
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))

    with tempfile.TemporaryDirectory(prefix="streamlux-browser-") as directory:
        work = Path(directory)
        os.environ["XDG_DATA_HOME"] = str(work / "data")
        apps = work / "data" / "applications"
        apps.mkdir(parents=True)
        bin_path = work / "bin"
        bin_path.mkdir()
        os.environ["PATH"] = str(bin_path) + os.pathsep + os.environ["PATH"]
        log = work / "opened"
        for filename, tag in (("chosen-browser", "selected"), ("xdg-open", "default")):
            script = bin_path / filename
            script.write_text("#!/bin/sh\n"
                              f"printf '%s\\t%s\\n' {tag} \"$1\" >> {shlex.quote(str(log))}\n")
            script.chmod(0o755)
        (apps / BROWSER).write_text(
            "[Desktop Entry]\nType=Application\nName=Streamlux Test Browser\n"
            f"Exec={bin_path / 'chosen-browser'} %u\nMimeType=x-scheme-handler/http;x-scheme-handler/https;\n")
        (apps / "mimeinfo.cache").write_text(f"[MIME Cache]\nx-scheme-handler/http={BROWSER};\n"
                                             f"x-scheme-handler/https={BROWSER};\n")

        from streamlux.browser_editor import BrowserField
        from streamlux.model import Binding, Store
        from streamlux.ui import Application, GLib, Gtk

        store = Store(work / "workspace.json")
        workspace = store.load()
        original_browser = r"C:\Program Files\Browser\browser.exe"
        workspace.profile.page.keys["0,0"] = Binding(
            "url", value=f"http://{ADDRESS}", settings={"path": ADDRESS, "browser": original_browser})
        store.save(workspace)
        app = Application(SimpleNamespace(config=store.path, preview=True, background=False))
        app.register(None)
        app.activate()
        win = app.window
        context = GLib.MainContext.default()

        def wait_until(predicate):
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                while context.pending():
                    context.iteration(False)
                if predicate():
                    return
                time.sleep(.015)
            raise AssertionError(f"Browser fixture did not settle. {win.activity[-6:]}")

        def field():
            return next(child for child in win.editor if isinstance(child, BrowserField))

        def save():
            next(child for child in win.editor if isinstance(child, Gtk.Button)
                 and child.get_label() == "Save binding").emit("clicked")

        def opened():
            return log.read_text().splitlines() if log.exists() else []

        try:
            wait_until(win.get_mapped)
            assert args.desktop in type(win.get_display()).__name__.casefold()
            win.pick("keys", "0,0")
            assert field().get_visible()
            assert field().picker.get_selected_item().get_string() == "Choose a Linux browser"
            win.on_hardware("keys", 0, "press", True)
            assert not opened() and win.activity[-1] == ("Choose a Linux browser or System default for this website", True)
            field().picker.set_selected(field().choices.index(BROWSER))
            save()
            binding = store.load().profile.page.keys["0,0"]
            assert binding.settings["browser_id"] == BROWSER and binding.settings["browser"] == original_browser
            win.on_hardware("keys", 0, "press", True)
            expected = [f"selected\thttp://{ADDRESS}"]
            wait_until(lambda: opened() == expected)

            win.trigger(Binding("sequence", "Open then dim", steps=[binding, Binding("brightness", value="-10")]), 1)
            wait_until(lambda: opened() == expected * 2 and ("Open then dim completed", False) in win.activity)
            assert win.workspace.brightness == 60

            win.pick("keys", "0,0")
            field().picker.set_selected(field().choices.index(""))
            save()
            binding = store.load().profile.page.keys["0,0"]
            assert binding.settings["browser_id"] == "" and binding.settings["browser"] == original_browser
            win.on_hardware("keys", 0, "press", True)
            wait_until(lambda: opened() == [*expected, *expected, f"default\thttp://{ADDRESS}"])
        finally:
            app.close_application()
    print(f"{args.desktop}: opened the exact URI in a selected browser, in a sequence, and with System default")


if __name__ == "__main__":
    main()
