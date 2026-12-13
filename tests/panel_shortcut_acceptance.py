"""Verify portal permission, activation, saved binding, and shutdown of on-screen shortcuts."""

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4


def exercise(desktop, compact, app_id):
    from streamlux.model import VirtualPanel
    from streamlux.panel_shortcut import GLOBAL, REGISTRY, SHORTCUT
    from streamlux.portal_keyboard import DESKTOP, REQUEST, SESSION
    from streamlux.ui import Application, Gio, GLib

    xml = Gio.DBusNodeInfo.new_for_xml(f"""
    <node>
      <interface name="{REGISTRY}">
        <method name="Register"><arg type="s"/><arg type="a{{sv}}"/></method>
      </interface>
      <interface name="{GLOBAL}">
        <property name="version" type="u" access="read"/>
        <method name="CreateSession"><arg type="a{{sv}}"/><arg type="o" direction="out"/></method>
        <method name="ListShortcuts">
          <arg type="o"/><arg type="a{{sv}}"/><arg type="o" direction="out"/>
        </method>
        <method name="BindShortcuts">
          <arg type="o"/><arg type="a(sa{{sv}})"/><arg type="s"/><arg type="a{{sv}}"/>
          <arg type="o" direction="out"/>
        </method>
        <method name="ConfigureShortcuts"><arg type="o"/><arg type="s"/><arg type="a{{sv}}"/></method>
      </interface>
    </node>
    """)
    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    host = Gio.DBusConnection.new_for_address_sync(os.environ["DBUS_SESSION_BUS_ADDRESS"], flags, None, None)
    calls = []
    clients = {}
    sessions = {}
    registration = []
    saved = {}
    bound = {}
    reject = True
    unassigned = False
    media_id, work_id = ("streamlux-panel-" + uuid4().hex for _ in range(2))
    available = {SHORTCUT: "Ctrl+Shift+F12", media_id: "Super+F9", work_id: "Super+F10"}
    context = GLib.MainContext.default()

    def wait_until(predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.01)
        raise AssertionError(f"Global shortcut did not settle. Portal calls: {calls}")

    def assigned(keys):
        return [(key, {"trigger_description": GLib.Variant("s", saved[key])})
                for key in keys if key in saved]

    def call(bus, sender, _path, _interface, method, parameters, invocation):
        args = parameters.unpack()
        calls.append(method)
        suffix = sender.lstrip(":").replace(".", "_")
        if method == "Register":
            clients[sender] = args[0]
            invocation.return_value(None)
            return
        assert clients[sender] == app_id
        if method == "ConfigureShortcuts":
            assert args[0] == sessions[sender]
            invocation.return_value(None)
            return

        options = args[-1]
        request = f"{DESKTOP}/request/{suffix}/{options['handle_token']}"
        status, response = 0, {}
        if method == "CreateSession":
            session = f"{DESKTOP}/session/{suffix}/{options['session_handle_token']}"
            sessions[sender] = session
            response["session_handle"] = GLib.Variant("o", session)
        elif method == "ListShortcuts":
            assert args[0] == sessions[sender]
            response["shortcuts"] = GLib.Variant("a(sa{sv})", assigned(saved))
        else:
            session = args[0]
            assert session == sessions[sender] and session not in bound
            definitions = dict(args[1])
            if SHORTCUT in definitions:
                assert definitions[SHORTCUT]["preferred_trigger"] == "CTRL+SHIFT+F12"
            for key, details in definitions.items():
                if key != SHORTCUT:
                    assert details["description"].startswith("Show or hide ")
                    assert "preferred_trigger" not in details
            bound[session] = definitions
            if reject is True or reject in definitions:
                status = 1
            else:
                for key in definitions:
                    saved.setdefault(key, "" if unassigned else available[key])
                response["shortcuts"] = GLib.Variant("a(sa{sv})", assigned(definitions))
        invocation.return_value(GLib.Variant("(o)", (request,)))
        bus.emit_signal(sender, request, REQUEST, "Response", GLib.Variant("(ua{sv})", (status, response)))

    def get_version(*_):
        return GLib.Variant("u", 2)

    def signal(name, session, shortcut=SHORTCUT):
        values = (session, shortcut, 1, {})
        host.emit_signal(None, DESKTOP, GLOBAL, name, GLib.Variant("(osta{sv})", values))

    for interface in xml.interfaces:
        registration.append(host.register_object(DESKTOP, interface, call, get_version))
    test_portal = "dev.streamlux.QaShortcutPortal"
    name = Gio.bus_own_name_on_connection(host, test_portal, Gio.BusNameOwnerFlags.NONE, None, None)
    app = Application(SimpleNamespace(config=None, preview=False, background=True))
    with patch("streamlux.hardware.Hardware.scan", return_value={}), patch(
            "streamlux.panel_shortcut.DESTINATION", test_portal):
        try:
            assert app.register(None) and not app.get_is_remote()
            app.activate()
            win = app.window
            assert desktop in type(win.get_display()).__name__.casefold()
            if compact:
                win.set_default_size(960, 660)
            shortcut = win.panel_shortcut
            win.show_view("settings")
            assert not calls and not shortcut.preference.exists()
            win.panel_shortcut_enable.emit("clicked")
            wait_until(lambda: "did not assign" in shortcut.message)
            assert shortcut.bus is None and not shortcut.preference.exists()
            reject = False
            win.panel_shortcut_enable.emit("clicked")
            wait_until(lambda: shortcut.trigger == "Ctrl+Shift+F12")
            assert shortcut.preference.read_text().strip() == app_id
            first = shortcut.session

            signal("Activated", f"{DESKTOP}/session/other/session")
            signal("Activated", first, "another-shortcut")
            signal("Activated", first)
            signal("Activated", first)
            wait_until(lambda: win.panel_visible and win.panel.get_mapped())
            assert not win.get_visible()
            signal("Deactivated", first)
            signal("Activated", first)
            wait_until(lambda: not win.panel_visible)

            win.panel_shortcut_configure.emit("clicked")
            wait_until(lambda: calls[-1] == "ConfigureShortcuts")
            saved[SHORTCUT] = "Super+F12"
            host.emit_signal(None, DESKTOP, GLOBAL, "ShortcutsChanged",
                             GLib.Variant("(oa(sa{sv}))", (first, assigned(bound[first]))))
            wait_until(lambda: shortcut.trigger == "Super+F12")
            host.emit_signal(None, first, SESSION, "Closed", GLib.Variant("(a{sv})", ({},)))
            wait_until(lambda: shortcut.bus is None)
            assert shortcut.preference.is_file()
            shortcut.restore()
            wait_until(lambda: shortcut.trigger == "Super+F12")
            assert calls[-4:] == ["Register", "CreateSession", "ListShortcuts", "BindShortcuts"]
            assert shortcut.session != first
            signal("Activated", shortcut.session)
            wait_until(lambda: win.panel_visible and win.panel.get_mapped())

            for identity, title in ((media_id, "Media"), (work_id, "Work")):
                win.workspace.virtual_panels[identity] = VirtualPanel(title, win.profile.id, win.page.id)
            win.refresh_virtual_panel_controls()
            status, media_enable, _, _ = win.saved_panel_shortcuts[media_id]
            assert status.get_text() == "Global shortcut is off."
            media_enable.emit("clicked")
            wait_until(lambda: shortcut.triggers.get(media_id) == "Super+F9")
            assert status.get_text() == "Global shortcut is Super+F9."
            assert set(bound[shortcut.session]) == {SHORTCUT, media_id}
            profile = json.loads(shortcut.preference.read_text())
            assert profile["desktop_id"] == app_id
            assert set(profile["shortcuts"]) == {SHORTCUT, media_id}
            media_session = shortcut.session

            _, work_enable, _, _ = win.saved_panel_shortcuts[work_id]
            # A rejected new binding must restore both already-approved shortcuts.
            reject = work_id
            work_enable.emit("clicked")
            wait_until(lambda: "did not assign" in shortcut.status(work_id)
                       and set(shortcut.triggers) == {SHORTCUT, media_id})
            reject = False
            assert set(bound[shortcut.session]) == {SHORTCUT, media_id}
            assert shortcut.session != media_session
            assert json.loads(shortcut.preference.read_text()) == profile

            # A portal may create a shortcut entry before the desktop assigns a key.
            unassigned = True
            work_enable.emit("clicked")
            wait_until(lambda: work_id in shortcut.bindings and not shortcut.busy)
            assert not shortcut.triggers.get(work_id)
            assert json.loads(shortcut.preference.read_text()) == profile
            current = shortcut.session
            saved[work_id] = "Super+F10"
            host.emit_signal(None, DESKTOP, GLOBAL, "ShortcutsChanged",
                             GLib.Variant("(oa(sa{sv}))", (current, assigned(bound[current]))))
            wait_until(lambda: shortcut.triggers.get(work_id) == "Super+F10")

            signal("Activated", media_session, media_id)
            signal("Activated", current, media_id)
            signal("Activated", current, media_id)
            signal("Activated", current, work_id)
            wait_until(lambda: all(identity in win.virtual_panels and win.virtual_panels[identity].get_mapped()
                                   for identity in (media_id, work_id)))
            assert win.panel_visible
            signal("Deactivated", current, media_id)
            signal("Activated", current, media_id)
            wait_until(lambda: not win.virtual_panels[media_id].get_mapped())
            assert win.virtual_panels[work_id].get_mapped()

            win.workspace.virtual_panels[media_id].name = "Studio"
            win.refresh_virtual_panel_controls()
            wait_until(lambda: not shortcut.busy and shortcut.session != current)
            assert bound[shortcut.session][media_id]["description"] == "Show or hide Studio"
            assert shortcut.triggers[media_id] == "Super+F9"

            # Simulate restoring a workspace whose saved panel is absent.
            del win.workspace.virtual_panels[work_id]
            win.refresh_virtual_panel_controls()
            wait_until(lambda: set(shortcut.triggers) == {SHORTCUT, media_id})
            assert work_id not in bound[shortcut.session]
            assert json.loads(shortcut.preference.read_text()) == profile

            win.panel_shortcut_disable.emit("clicked")
            wait_until(lambda: set(shortcut.triggers) == {media_id})
            assert json.loads(shortcut.preference.read_text())["shortcuts"] == [media_id]
            _, _, _, media_disable = win.saved_panel_shortcuts[media_id]
            media_disable.emit("clicked")
            assert shortcut.bus is None and not shortcut.preference.exists()
            assert not win.get_visible()
            print(f"{desktop}: default and named global shortcuts handled denial, consent, independent activation, "
                  "desktop changes, restored preferences, renamed and removed panels, and disablement")
        finally:
            app.close_application()
            Gio.bus_unown_name(name)
            for object_id in registration:
                host.unregister_object(object_id)
            host.close_sync(None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), required=True)
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--portable", action="store_true")
    args = parser.parse_args()
    payload = args.payload.resolve()
    sys.path.insert(0, str(payload))
    with TemporaryDirectory(prefix="streamlux-panel-shortcut-") as directory:
        work = Path(directory)
        data = work / "data"
        apps = data / "applications"
        apps.mkdir(parents=True)
        executable = payload.parent.parent / "bin/streamlux"
        native_id = "dev.streamlux.Streamlux"
        app_id = f"{native_id}.Portable" if args.portable else native_id
        desktop_file = f"{native_id}.desktop"
        entry = (payload.parent.parent / "share/applications" / desktop_file
                 if executable.is_file() else payload / "packaging" / desktop_file)
        shutil.copyfile(entry, apps / f"{app_id}.desktop")
        (work / "streamlux").symlink_to(executable if executable.is_file() else sys.executable)
        os.environ["XDG_CONFIG_HOME"] = str(work / "config")
        os.environ["XDG_DATA_HOME"] = str(data)
        os.environ["XDG_DATA_DIRS"] = str(work / "system-data")
        os.environ["PATH"] = str(work) + os.pathsep + os.environ["PATH"]
        exercise(args.desktop, args.compact, app_id)


if __name__ == "__main__":
    main()
