"""Verify automatic deck profiles with private X11 and Wayland windows."""

import argparse
import ctypes
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ID = "dev.streamlux.QaLinked"


def set_x11_properties(window, desktop_id="", *, active=False):
    import gi

    gi.require_version("GdkX11", "4.0")
    from gi.repository import GdkX11

    x11 = ctypes.CDLL("libX11.so.6")
    pointer, atom = ctypes.c_void_p, ctypes.c_ulong
    for name, result, arguments in (
        ("XOpenDisplay", pointer, (ctypes.c_char_p,)),
        ("XCloseDisplay", ctypes.c_int, (pointer,)),
        ("XDefaultRootWindow", atom, (pointer,)),
        ("XInternAtom", atom, (pointer, ctypes.c_char_p, ctypes.c_int)),
        ("XChangeProperty", ctypes.c_int, (pointer, atom, atom, atom, ctypes.c_int, ctypes.c_int, pointer, ctypes.c_int)),
    ):
        function = getattr(x11, name)
        function.restype, function.argtypes = result, arguments
    display = x11.XOpenDisplay(None)
    if not display:
        raise RuntimeError("The X11 fixture could not open its display")
    try:
        xid = atom(GdkX11.X11Surface.get_xid(window.get_surface()))
        if active:
            prop = x11.XInternAtom(display, b"_NET_ACTIVE_WINDOW", False)
            root = x11.XDefaultRootWindow(display)
            x11.XChangeProperty(display, root, prop, 33, 32, 0, ctypes.byref(xid), 1)
        if desktop_id:
            prop = x11.XInternAtom(display, b"_GTK_APPLICATION_ID", False)
            utf8 = x11.XInternAtom(display, b"UTF8_STRING", False)
            data = desktop_id.encode()
            x11.XChangeProperty(display, xid, prop, utf8, 8, 0, data, len(data))
    finally:
        x11.XCloseDisplay(display)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=["x11", "wayland"], required=True)
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--x11-wm", action="store_true", help="Let the X11 window manager publish actual focus")
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))

    with tempfile.TemporaryDirectory(prefix="streamlux-focus-") as directory:
        work = Path(directory)
        os.environ["XDG_DATA_HOME"] = str(work / "data")
        applications = work / "data/applications"
        applications.mkdir(parents=True)
        (applications / f"{APP_ID}.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Streamlux Linked Fixture\n"
            "Exec=/usr/bin/true\nStartupWMClass=StreamluxLinkedFixture\n")

        from streamlux.applications import ApplicationChooser
        from streamlux.foreground import KWIN, OBSERVER, SCRIPTING, is_gnome_wayland
        from streamlux.gnome_extension import EXTENSION_FILES, EXTENSION_UUID
        from streamlux.model import Binding, Page, Profile, Store
        from streamlux.ui import Application, Gio, GLib, Gtk

        context = GLib.MainContext.default()

        def wait_until(predicate):
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                while context.pending():
                    context.iteration(False)
                if predicate():
                    return
                time.sleep(.015)
            raise RuntimeError(f"Focus acceptance timed out. {win.profile_follow_status.get_text()} "
                               f"{win.focus_identity} {win.activity[-4:]}")

        path = work / "workspace.json"
        config = Store(path)
        workspace = config.load()
        controls = Page("Linked controls")
        controls.keys["1,0"] = Binding("sequence", "Linked sequence", steps=[
            Binding("delay", value="5000"), Binding("brightness", value="-10")])
        first = Page("Linked home")
        first.keys["0,0"] = Binding("page", "Controls", controls.id)
        linked = Profile("Linked profile", pages=[first, controls])
        workspace.profiles.append(linked)
        fallback = workspace.profile
        config.save(workspace)
        app = Application(SimpleNamespace(config=path, preview=True, background=False))
        app.register(None)
        app.activate()
        win = app.window
        if args.compact:
            win.set_default_size(940, 640)
        wait_until(lambda: win.get_mapped())
        assert args.desktop in type(win.get_display()).__name__.casefold()

        win.choose_profile(win.workspace.profiles[-1])
        win.show_view("settings")
        win.link_button.emit("clicked")
        chooser = next(item for item in Gtk.Window.list_toplevels() if isinstance(item, ApplicationChooser))
        chooser.search.set_text("streamlux linked fixture")
        chooser.search.emit("activate")
        assert win.profile.application_id == APP_ID + ".desktop"
        win.choose_profile(win.workspace.profiles[0])
        win.profile_follow.set_active(True)
        win.background_switch.set_active(True)
        baseline = path.read_bytes()
        win.show_view("deck")
        child = win.editor.get_first_child()
        while not isinstance(child, Gtk.Entry):
            child = child.get_next_sibling()
        child.set_text("Unsaved title")

        bus = Gio.bus_get_sync(Gio.BusType.SESSION)

        def query(name, object_path, interface, method, parameters):
            return bus.call_sync(name, object_path, interface, method, parameters, None,
                                 Gio.DBusCallFlags.NONE, 1500).unpack()[0]

        gnome = is_gnome_wayland(win.get_display())
        kde = args.desktop == "wayland" and not gnome and query(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
            GLib.Variant("(s)", (KWIN,)))
        if args.desktop == "wayland" and not kde:
            wait_until(lambda: bool(win.focus_error))
            assert win.deck_profile.id == fallback.id and path.read_bytes() == baseline
            if gnome:
                win.show_view("settings")

                def buttons(widget):
                    child = widget.get_first_child()
                    while child:
                        if isinstance(child, Gtk.Button):
                            yield child
                        yield from buttons(child)
                        child = child.get_next_sibling()

                setup = next(button for button in buttons(win.views.get_child_by_name("settings"))
                             if button.get_label() == "Install GNOME integration")
                setup.emit("clicked")
                target = work / "data/gnome-shell/extensions" / EXTENSION_UUID
                assert {file.name for file in target.iterdir()} == set(EXTENSION_FILES)
                setup.emit("clicked")
                assert "enable Streamlux App Profiles" in win.activity[-1][0]
                assert not win.activity[-1][1] and path.read_bytes() == baseline
                print("GNOME integration installs idempotently from the GTK editor")
            app.close_application()
            print("Wayland without a focus observer uses the selected profile")
            return

        fixture_app = Gtk.Application(application_id=APP_ID)
        fixture_app.register(None)
        fixture = Gtk.ApplicationWindow(application=fixture_app, title="Streamlux Linked Fixture")
        fixture.present()
        wait_until(lambda: fixture.get_mapped())
        if args.desktop == "x11":
            set_x11_properties(fixture, APP_ID, active=not args.x11_wm)
        else:
            import gi

            gi.require_version("GdkWayland", "4.0")
            from gi.repository import GdkWayland

            GdkWayland.WaylandToplevel.set_application_id(fixture.get_surface(), APP_ID)
        wait_until(lambda: win.deck_profile.id == linked.id)
        assert win.profile.id == fallback.id and win.page is win.profile.page
        assert child.get_root() is win and child.get_text() == "Unsaved title"
        assert win.active_profile.get_text() == "Deck · Linked profile"
        win.close()
        assert not win.get_visible() and win.focus_watcher is not None
        win.on_hardware("keys", 0, "press", True)
        assert win.deck_page.id == controls.id
        assert win.page.id == fallback.page.id
        with patch.object(win.hardware, "sync") as sync:
            win.sync_deck()
            assert sync.call_args.args[0].id == controls.id
        win.on_hardware("keys", 1, "press", True)
        wait_until(lambda: ("Linked sequence · 1/2 · Wait", False) in win.activity)
        fixture.destroy()
        if args.desktop == "x11" and not args.x11_wm:
            set_x11_properties(win, active=True)
        wait_until(lambda: win.deck_profile.id == fallback.id)
        assert not win.sequences.active and ("Linked sequence canceled", False) in win.activity
        assert win.workspace.brightness == 70 and path.read_bytes() == baseline
        if kde:
            name = win.focus_watcher.name

            def loaded():
                return query(KWIN, "/Scripting", SCRIPTING, "isScriptLoaded", GLib.Variant("(s)", (name,)))

            assert loaded()
            responses = []

            def reported(connection, result):
                try:
                    connection.call_finish(result)
                except GLib.Error as error:
                    responses.append(Gio.DBusError.get_remote_error(error))
                else:
                    responses.append("accepted")

            sample = json.dumps([10000, APP_ID, ""])
            bus.call(bus.get_unique_name(), win.focus_watcher.path, OBSERVER, "Changed",
                     GLib.Variant("(s)", (sample,)), None, Gio.DBusCallFlags.NONE, 1500, None, reported)
            wait_until(lambda: bool(responses))
            assert responses == ["org.freedesktop.DBus.Error.AccessDenied"]
            assert win.deck_profile.id == fallback.id
            win.profile_follow.set_active(False)
            wait_until(lambda: not loaded())
        app.close_application()
        print(f"{args.desktop}: select linked profile, route deck actions and images, preserve edit, restore fallback")


if __name__ == "__main__":
    main()
