"""Paste text into a separate GTK window within a private desktop."""

import argparse
import ctypes
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ORIGINAL = "Clipboard sentinel · åäö"
HTML = b"<strong>Existing rich text</strong>"
CONTENT = "Line one · åäö\nLine two · 漢"
LEGACY_CONTENT = "  Original · åäö\nSecond line · 漢字 🎛️  "


def x11_focus(window):
    import gi

    gi.require_version("GdkX11", "4.0")
    from gi.repository import GdkX11

    x11 = ctypes.CDLL("libX11.so.6")
    pointer = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = pointer
    x11.XSetInputFocus.argtypes = [pointer, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    x11.XCloseDisplay.argtypes = [pointer]
    display = x11.XOpenDisplay(None)
    if not display:
        raise RuntimeError("The X11 fixture could not open the display")
    try:
        x11.XSetInputFocus(display, GdkX11.X11Surface.get_xid(window.get_surface()), 1, 0)
    finally:
        x11.XCloseDisplay(display)


def own_selection(ready, Gtk, Gdk, GLib):
    Gtk.init()
    clipboard = Gdk.Display.get_default().get_clipboard()
    providers = [Gdk.ContentProvider.new_for_bytes(mime, GLib.Bytes.new(data)) for mime, data in
                 (("text/plain;charset=utf-8", ORIGINAL.encode()), ("text/html", HTML))]
    assert clipboard.set_content(Gdk.ContentProvider.new_union(providers))
    ready.write_text("ready")
    GLib.MainLoop().run()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["x11", "wayland"], required=True)
    parser.add_argument("--clipboard-owner", type=Path)
    parser.add_argument("--x11-altgr", action="store_true", help="Exercise shortcuts on the fixture's Swedish X11 layout")
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))

    from streamlux.foreground import KWinFocus
    from streamlux.model import Binding
    from streamlux.text_editor import TextField
    from streamlux.ui import Application, Gdk, GLib, Gtk

    if args.clipboard_owner is not None:
        own_selection(args.clipboard_owner, Gtk, Gdk, GLib)
        return

    sys.path.append(str(Path(__file__).resolve().parent))
    from test_classic_layout import key, layout_file

    context = GLib.MainContext.default()
    win = None

    def wait_until(predicate):
        deadline = time.monotonic() + 14
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.015)
        raise RuntimeError(f"Paste workflow timed out. {win.activity[-5:] if win else ''}"
                           f" {win.shortcut_access.get_text() if win and args.desktop == 'wayland' else ''}")

    with tempfile.TemporaryDirectory(prefix="streamlux-paste-") as directory:
        workspace = Path(directory) / "workspace.json"
        ready = Path(directory) / "owner-ready"
        args_owner = ([sys.executable, "-I", __file__, "--payload", str(args.payload), "--desktop", args.desktop,
                       "--clipboard-owner", str(ready)] if args.desktop == "x11"
                      else ["wl-copy", "--foreground", "--type", "text/plain;charset=utf-8", ORIGINAL])
        with subprocess.Popen(args_owner) as owner:
            try:
                if args.desktop == "x11":
                    wait_until(ready.exists)
                else:
                    wait_until(lambda: subprocess.run(["wl-paste", "-n"], check=False, capture_output=True, timeout=1,
                                                      text=True).stdout == ORIGINAL)
                app = Application(SimpleNamespace(config=workspace, preview=True, background=False))
                app.register(None)
                app.activate()
                win = app.window
                wait_until(win.get_mapped)
                assert args.desktop in type(win.get_display()).__name__.casefold()
                original_layout = Path(directory) / "Original Paste String.iic"
                original_layout.write_bytes(layout_file({
                    "keyMap_0": key(2, "KAT_PAST_STRING", {"msg": LEGACY_CONTENT}, face={"text": "Greeting"}),
                }, key_count=1))
                win.import_file(original_layout)
                review = next(dialog for dialog in Gtk.Window.list_toplevels()
                              if dialog.get_title() == "Review Elgato import")
                review.get_widget_for_response(Gtk.ResponseType.OK).emit("clicked")
                imported = win.page.keys["2,0"]
                assert (imported.kind, imported.value, imported.title) == ("paste_text", LEGACY_CONTENT, "Greeting")
                assert not imported.settings.get("send_enter")

                win.pick("keys", "0,0")
                child = win.editor.get_first_child()
                while not isinstance(child, Gtk.DropDown):
                    child = child.get_next_sibling()
                strings = child.get_model()
                labels = [strings.get_string(index) for index in range(strings.get_n_items())]
                child.set_selected(labels.index("Paste text"))
                child = win.editor.get_first_child()
                text_field = save = None
                while child:
                    if isinstance(child, TextField):
                        text_field = child
                    if isinstance(child, Gtk.Button) and child.get_label() == "Save binding":
                        save = child
                    child = child.get_next_sibling()
                assert text_field and text_field.get_visible() and save
                text_field.text.get_buffer().set_text(CONTENT)
                text_field.enter.set_active(True)
                save.emit("clicked")
                assert win.page.keys["0,0"].value == CONTENT

                win.pick("keys", "1,0")
                child = win.editor.get_first_child()
                while not isinstance(child, Gtk.DropDown):
                    child = child.get_next_sibling()
                assert "Type text" in labels, "The action picker did not offer Type text"
                child.set_selected(labels.index("Type text"))
                child = win.editor.get_first_child()
                typed_field = typed_save = None
                while child:
                    if isinstance(child, TextField):
                        typed_field = child
                    if isinstance(child, Gtk.Button) and child.get_label() == "Save binding":
                        typed_save = child
                    child = child.get_next_sibling()
                letters = "Å{‰?x" if args.x11_altgr else "Ab@?x"
                typed = letters + "\nTyped"
                assert typed_field and typed_field.get_visible() and typed_save
                assert not typed_field.shortcut.get_visible()
                typed_field.text.get_buffer().set_text(typed)
                typed_field.enter.set_active(True)
                typed_save.emit("clicked")
                assert win.page.keys["1,0"].kind == "type_text" and win.page.keys["1,0"].value == typed

                if args.desktop == "wayland":
                    win.show_view("settings")
                    win.allow_shortcuts(None, clipboard=True)
                    wait_until(lambda: win.keyboard.portal.enabled)
                    assert win.keyboard.portal.clipboard is not None, win.shortcut_access.get_text()
                    # The Clipboard portal reports selection changes after permission has been granted.
                    subprocess.run(["wl-copy", "--type", "text/plain;charset=utf-8", ORIGINAL], check=True)
                    wait_until(lambda: win.keyboard.portal.clipboard.formats is not None)

                target = Gtk.Window(application=app, title="Paste acceptance recipient")
                view = Gtk.TextView()
                target.set_child(view)
                target.present()
                view.grab_focus()
                wait_until(target.get_mapped)
                if args.desktop == "x11":
                    x11_focus(target)
                wait_until(target.is_active)
                buffer = view.get_buffer()
                if args.x11_altgr:
                    for symbol in ("@", "{", "permille", "?", "x"):
                        win.trigger(Binding("hotkey", value=symbol), 1)
                    wait_until(lambda: buffer.get_char_count() == 5)
                    assert buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True) == "@{‰?x"
                    buffer.set_text("")
                    print("X11 delivered plain keys, Shift, AltGr, and Shift+AltGr using the active Swedish layout")
                clipboard = win.get_display().get_clipboard()
                win.trigger(win.page.keys["2,0"], 1)
                wait_until(lambda: buffer.get_char_count() == len(LEGACY_CONTENT) and win.text_paste.active is None)
                assert buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True) == LEGACY_CONTENT
                restored = []
                clipboard.read_text_async(None, lambda selection, result: restored.append(
                    selection.read_text_finish(result)))
                wait_until(lambda: bool(restored))
                assert restored == [ORIGINAL], restored
                print(f"{args.desktop}: imported the original Paste String key, delivered exact text and restored the clipboard")
                buffer.set_text("")

                sequence = Binding("sequence", "Paste acceptance", steps=[win.page.keys["0,0"],
                                                                          Binding("brightness", value="-5")])
                win.trigger(sequence, 1)
                wait_until(lambda: not win.sequences.active)
                assert ("Paste acceptance completed", False) in win.activity, win.activity
                assert buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True) == CONTENT + "\n"
                assert win.workspace.brightness == 65

                restored.clear()
                clipboard.read_text_async(None, lambda selection, result: restored.append(
                    selection.read_text_finish(result)))
                wait_until(lambda: bool(restored))
                assert restored == [ORIGINAL], restored
                if args.desktop == "x11":
                    html = []

                    def read_html(selection, result):
                        stream, _ = selection.read_finish(result)
                        stream.read_bytes_async(4096, GLib.PRIORITY_DEFAULT, None, lambda stream, result:
                                                html.append(stream.read_bytes_finish(result).get_data()))

                    clipboard.read_async(["text/html"], GLib.PRIORITY_DEFAULT, None, read_html)
                    wait_until(lambda: bool(html))
                    assert html == [HTML], html

                # Copying during a paste must keep the new selection.
                win.trigger(win.page.keys["0,0"], 1)
                wait_until(lambda: buffer.get_char_count() >= len(CONTENT) * 2)
                new = "Copied after the paste began"
                if args.desktop == "x11":
                    clipboard.set_content(Gdk.ContentProvider.new_for_value(new))
                else:
                    subprocess.run(["wl-copy", "--type", "text/plain;charset=utf-8", new], check=True)
                wait_until(lambda: win.text_paste.active is None)
                current = []
                clipboard.read_text_async(None, lambda selection, result: current.append(
                    selection.read_text_finish(result)))
                wait_until(lambda: bool(current))
                assert current == [new], current

                buffer.set_text("")
                connected = True
                stopped = []
                delivery = win.text_paste.start(CONTENT, send_enter=True, available=lambda: connected)
                delivery.callback = stopped.append
                wait_until(lambda: buffer.get_char_count() == len(CONTENT))
                connected = False
                wait_until(lambda: bool(stopped))
                assert stopped == ["Text delivery canceled because the deck disconnected"]
                assert buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True) == CONTENT
                current.clear()
                clipboard.read_text_async(None, lambda selection, result: current.append(
                    selection.read_text_finish(result)))
                wait_until(lambda: bool(current))
                assert current == [new], current
                print(f"{args.desktop}: saved, pasted multiline Unicode, sent Enter, restored clipboard, advanced sequence")
                print(f"{args.desktop}: restored clipboard and skipped Enter when the deck disconnected")

                buffer.set_text("")
                if args.desktop == "x11":
                    win.trigger(Binding("type_text", value="valid first 漢"), 1)
                    assert not buffer.get_char_count()
                    assert "unavailable in the active X11 keyboard layout" in win.activity[-1][0]
                typing_sequence = Binding("sequence", "Typing acceptance", steps=[win.page.keys["1,0"],
                                                                                 Binding("brightness", value="-5")])
                win.trigger(typing_sequence, 1)
                wait_until(lambda: not win.sequences.active and buffer.get_char_count() == len(typed) + 1)
                assert ("Typing acceptance completed", False) in win.activity, win.activity
                assert buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True) == typed + "\n"
                assert win.workspace.brightness == 60
                current.clear()
                clipboard.read_text_async(None, lambda selection, result: current.append(
                    selection.read_text_finish(result)))
                wait_until(lambda: bool(current))
                assert current == [new], current
                print(f"{args.desktop}: typed with Shift and symbols, sent Enter, advanced the sequence, and kept the clipboard")

                buffer.set_text("")
                controller = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
                delayed = []
                read_paste = True

                def defer_paste(_controller, key, _code, state):
                    if key == Gdk.KEY_v and state & Gdk.ModifierType.CONTROL_MASK:
                        if read_paste and not delayed:
                            def read_clipboard():
                                view.emit("paste-clipboard")
                                return GLib.SOURCE_REMOVE

                            delayed.append(GLib.timeout_add(850, read_clipboard))
                        return True
                    return False

                controller.connect("key-pressed", defer_paste)
                view.add_controller(controller)
                completion = []
                win.text_paste.start(CONTENT, send_enter=True).callback = completion.append
                wait_until(lambda: bool(delayed and completion) and buffer.get_char_count() >= len(new))
                typed_paste = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
                assert typed_paste == CONTENT + "\n", (
                    f"The delayed recipient did not get the requested text before Enter: {typed_paste!r}, {completion!r}")
                assert completion == [None]
                print(f"{args.desktop}: kept the paste available for a delayed recipient and sent Enter after transfer")

                buffer.set_text("")
                read_paste = False
                completion.clear()
                win.text_paste.start(CONTENT, send_enter=True).callback = completion.append
                wait_until(lambda: bool(completion))
                assert completion == ["Timed out waiting for the destination to read the paste"]
                assert not buffer.get_char_count(), "Enter was delivered when the recipient ignored the paste"
                current.clear()
                clipboard.read_text_async(None, lambda selection, result: current.append(
                    selection.read_text_finish(result)))
                wait_until(lambda: bool(current))
                assert current == [new], current
                view.remove_controller(controller)
                print(f"{args.desktop}: restored the clipboard and skipped Enter when the recipient ignored Paste")

                kde = args.desktop == "wayland" and isinstance(win.keyboard.wayland_focus, KWinFocus)
                if args.desktop == "x11" or kde:
                    def focus(window, widget):
                        previous = win.keyboard.focused_window if kde else None
                        window.present()
                        widget.grab_focus()
                        wait_until(window.get_mapped)
                        if args.desktop == "x11":
                            x11_focus(window)
                        wait_until(window.is_active)
                        if kde:
                            wait_until(lambda: win.keyboard.focused_window not in {None, "", previous})

                    other = Gtk.Window(application=app, title="Other paste window")
                    other_view = Gtk.TextView()
                    other.set_child(other_view)
                    focus(other, other_view)
                    other_buffer = other_view.get_buffer()
                    buffer.set_text("")
                    focus(target, view)
                    early = []
                    if kde:
                        backend = win.keyboard.portal.clipboard
                        snapshot = backend.snapshot
                        saved = []

                        def hold_snapshot(cancel, done):
                            snapshot(cancel, lambda value, error: saved.append((done, value, error)))

                        with patch.object(backend, "snapshot", side_effect=hold_snapshot):
                            win.text_paste.start(CONTENT, send_enter=True).callback = early.append
                            wait_until(lambda: bool(saved))
                        focus(other, other_view)
                        done, value, error = saved[0]
                        assert error is None
                        done(value, error)
                    else:
                        win.text_paste.start(CONTENT, send_enter=True).callback = early.append
                        x11_focus(other)
                    wait_until(lambda: bool(early))
                    assert not other_buffer.get_char_count(), "Paste reached the new window after focus moved"
                    assert not buffer.get_char_count()
                    assert early == ["Text delivery canceled because the focused window changed"]

                    focus(target, view)
                    late = []
                    win.text_paste.start(CONTENT, send_enter=True).callback = late.append
                    wait_until(lambda: buffer.get_char_count() == len(CONTENT))
                    focus(other, other_view)
                    wait_until(lambda: bool(late))
                    assert not other_buffer.get_char_count(), "Enter reached the new window after focus moved"
                    assert buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True) == CONTENT
                    assert late == early
                    current.clear()
                    clipboard.read_text_async(None, lambda selection, result: current.append(
                        selection.read_text_finish(result)))
                    wait_until(lambda: bool(current))
                    assert current == [new], current
                    other.destroy()
                    print(f"{args.desktop}: skipped paste and Enter after focus moved, and preserved the clipboard")
                target.destroy()
                app.close_application()
            finally:
                if owner.poll() is None:
                    owner.terminate()


if __name__ == "__main__":
    main()
