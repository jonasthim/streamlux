"""Exercise profile opening through the desktop association and a running editor."""

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

DESKTOP_NAME = "dev.streamlux.Streamlux"
PROFILE_MIME = "application/x-elgato-streamdeck-profile"
BACKUP_MIME = "application/x-elgato-streamdeck-profile-backup"
BUNDLE_MIME = "application/x-streamlux-profiles"
PLUGIN_MIME = "application/x-elgato-streamdeck-plugin"


def register(work, payload, portable):
    share = payload.parent.parent / "share"
    launcher = payload.parent.parent / "bin/streamlux"
    data = work / "data"
    os.environ["XDG_DATA_HOME"] = str(data)
    os.environ["XDG_CONFIG_HOME"] = str(work / "config")
    if portable:
        subprocess.run([launcher, "--install-desktop"], check=True)
        return [launcher], f"{DESKTOP_NAME}.Portable.desktop"

    entry = f"{DESKTOP_NAME}.desktop"
    apps = data / "applications"
    apps.mkdir(parents=True)
    mime = data / "mime/packages"
    mime.mkdir(parents=True)
    if launcher.is_file():
        os.environ["PATH"] = str(launcher.parent) + os.pathsep + os.environ["PATH"]
        invoke = [launcher]
        definition = share / "mime/packages" / f"{DESKTOP_NAME}.mime.xml"
        desktop = share / "applications" / entry
    else:
        packaging = payload / "packaging"
        desktop = packaging / entry
        definition = packaging / f"{DESKTOP_NAME}.mime.xml"
        binaries = work / "bin"
        binaries.mkdir()
        launcher = binaries / "streamlux"
        launcher.write_text(f"#!/bin/sh\nexport PYTHONPATH={shlex.quote(str(payload))}\n"
                            f"exec {shlex.quote(sys.executable)} -m streamlux \"$@\"\n")
        launcher.chmod(0o755)
        os.environ["PATH"] = str(binaries) + os.pathsep + os.environ["PATH"]
        invoke = [launcher]
    shutil.copyfile(desktop, apps / entry)
    shutil.copyfile(definition, mime / definition.name)
    subprocess.run(["update-mime-database", str(mime.parent)], check=True)
    subprocess.run(["update-desktop-database", str(apps)], check=True)
    return invoke, entry


def write_elgato(path, *profiles):
    with ZipFile(path, "w") as archive:
        for index, name in enumerate(profiles):
            manifest = {
                "Name": name,
                "Device": {"Model": "20GAA9901"},
                "Actions": {"0,0": {"UUID": "com.elgato.streamdeck.system.text",
                                   "Settings": {"pastedText": name}}},
            }
            archive.writestr(f"Profiles/{index}.sdProfile/manifest.json", json.dumps(manifest))


def exercise(work, launcher, desktop_entry, desktop, compact):
    from streamlux.backup import PROFILE_FORMAT, export_backup
    from streamlux.model import Profile, Workspace
    from streamlux.ui import Application

    incoming = work / "Downloads"
    incoming.mkdir()
    profile = incoming / "-Profile #1 % Ω.STREAMDECKPROFILE"
    backup = incoming / "Profile backup.streamDeckProfilesBackup"
    bundle = incoming / "Shared profile.streamlux-profiles"
    write_elgato(profile, "First profile")
    write_elgato(backup, "Selected from backup", "Skipped from backup")

    app = Application(SimpleNamespace(config=None, preview=False, background=True))
    with patch("streamlux.hardware.Hardware.scan", return_value={}):
        assert app.register(None) and not app.get_is_remote()
        assert app.window is None
        workspace = app.store.load()
        app.store.save(workspace)
        export_backup(bundle, Workspace(profiles=[Profile("Shared profile")]), app.store.images,
                      format_name=PROFILE_FORMAT)
        test_editor(app, desktop_entry, launcher, profile, backup, bundle, workspace.profiles, desktop, compact)


def test_editor(app, entry, launcher, profile, backup, bundle, original_profiles, desktop, compact):
    from streamlux.action_picker import ActionPicker
    from streamlux.ui import Gio, GLib, Gtk

    context = GLib.MainContext.default()

    def wait_until(predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if result := predicate():
                return result
            time.sleep(.01)
        titles = [window.get_title() for window in Gtk.Window.list_toplevels() if window.get_visible()]
        raise AssertionError(f"Profile open did not settle. Visible windows: {titles}")

    def dialogs():
        return {window.get_title(): window for window in Gtk.Window.list_toplevels()
                if isinstance(window, Gtk.Dialog) and window.get_visible()}

    def dialog(title):
        return wait_until(lambda: dialogs().get(title))

    def command(*args, expected=0):
        with subprocess.Popen([*launcher, *args], cwd=profile.parent,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            try:
                wait_until(lambda: process.poll() is not None)
            finally:
                if process.poll() is None:
                    process.kill()
            out, errors = process.communicate()
        assert process.returncode == expected, (out, errors)
        return errors

    info = Gio.DesktopAppInfo.new(entry)
    assert info is not None
    try:
        plugin = profile.with_name("Fixture.streamDeckPlugin")
        identity = "test.streamlux.picker"
        action = f"{identity}.key"
        with ZipFile(plugin, "w") as archive:
            archive.writestr(f"{identity}.sdPlugin/manifest.json", json.dumps({
                "UUID": identity, "Name": "Picker fixture", "Category": "Test utilities", "CodePath": "main.js",
                "Actions": [{"UUID": action, "Name": "Fixture key"},
                            {"UUID": f"{identity}.dial", "Name": "Fixture dial", "Controllers": ["Encoder"]},
                            {"UUID": f"{identity}.hidden", "Name": "Hidden fixture", "VisibleInActionsList": False}],
            }))
            archive.writestr(f"{identity}.sdPlugin/main.js", "// Installed package fixture")
        for path, mime in ((profile, PROFILE_MIME), (backup, BACKUP_MIME), (bundle, BUNDLE_MIME), (plugin, PLUGIN_MIME)):
            file = Gio.File.new_for_path(str(path))
            found = file.query_info("standard::content-type", Gio.FileQueryInfoFlags.NONE, None)
            assert found.get_content_type() == mime, (file.get_basename(), found.get_content_type())
            assert mime in info.get_supported_types()
            assert entry in {app.get_id() for app in Gio.AppInfo.get_all_for_type(mime)}

        assert info.launch_uris([profile.as_uri()], None)
        first_review = dialog("Review Elgato import")
        win = app.window
        if compact:
            win.set_default_size(960, 660)
        assert desktop in type(win.get_display()).__name__.casefold()
        assert win.get_mapped() and win.workspace.profiles == original_profiles
        assert info.launch_uris([backup.as_uri()], None)
        wait_until(lambda: list(win.profile_files) == [backup])
        assert list(dialogs()) == ["Review Elgato import"]
        first_review.response(Gtk.ResponseType.CANCEL)
        chooser = dialog("Choose profiles from Elgato backup")
        assert win.workspace.profiles == original_profiles

        def find_skipped(parent):
            child = parent.get_first_child()
            while child is not None:
                if isinstance(child, Gtk.CheckButton) and child.get_label().startswith("Skipped from backup"):
                    return child
                if skipped := find_skipped(child):
                    return skipped
                child = child.get_next_sibling()
            return None

        find_skipped(chooser).set_active(False)
        chooser.response(Gtk.ResponseType.OK)
        dialog("Review Elgato import").response(Gtk.ResponseType.OK)
        assert win.profile.name == "Selected from backup"
        assert win.page.keys["0,0"].value == "Selected from backup"

        win.set_visible(False)
        assert info.launch([Gio.File.new_for_path(str(bundle))], None)
        dialog("Review Streamlux import").response(Gtk.ResponseType.OK)
        assert win.get_mapped()
        assert [p.name for p in win.workspace.profiles[len(original_profiles):]] == [
            "Selected from backup", "Shared profile",
        ]
        win.change_history(True)
        assert all(p.name != "Shared profile" for p in win.workspace.profiles)

        command("--", profile.name)
        dialog("Review Elgato import").response(Gtk.ResponseType.OK)
        assert app.window is win and win.profile.name == "First profile"
        assert app.store.load().profile.page.keys["0,0"].value == "First profile"
        remote_uri = profile.as_uri().replace("file://", "file://elsewhere", 1)
        assert "local profile or plugin package" in command(remote_uri, expected=1)
        assert "local profile or plugin package" in command("https://example.test/a.streamDeckProfile", expected=1)
        assert not dialogs() and not win.profile_files

        def plugin_prompt():
            return next((window for window in Gtk.Window.list_toplevels()
                         if isinstance(window, Gtk.MessageDialog) and window.get_visible()
                         and window.get_property("text") == "Install Picker fixture?"), None)

        assert info.launch_uris([plugin.as_uri()], None)
        wait_until(plugin_prompt).response(Gtk.ResponseType.CANCEL)
        assert identity not in win.plugins.installed
        command("--", plugin.name)
        wait_until(plugin_prompt).response(Gtk.ResponseType.OK)
        win.pick("keys", "1,0")
        picker = next(widget for widget in win.editor if isinstance(widget, ActionPicker))
        categories = {heading.get_label() for heading, _ in picker.groups if heading is not None}
        assert {"Audio and media", "Keyboard and mouse", "OBS Studio", "Test utilities (plugin)"} <= categories
        names = {choice.name for choice in picker.choices}
        assert "Fixture key" in names and "Fixture dial" not in names and "Hidden fixture" not in names
        picker.search.set_text("adjust volume")
        picker.search.emit("activate")
        assert picker.choices[picker.get_selected()].name == "Adjust volume"
        picker.search.set_text("spotify album cover")
        picker.search.emit("activate")
        assert picker.choices[picker.get_selected()].name == "Album artwork"
        picker.search.set_text("spotify deck")
        picker.search.emit("activate")
        assert picker.choices[picker.get_selected()].name == "Open media controls"
        picker.search.set_text("picker fixture key")
        picker.search.emit("activate")
        selected = picker.choices[picker.get_selected()]
        assert (selected.name, selected.category, selected.plugin) == ("Fixture key", "Test utilities", identity)
        picker.search.set_text("no-action-with-this-name")
        assert picker.no_results.get_visible()
        picker.search.emit("activate")
        assert picker.choices[picker.get_selected()] is selected
        print(f"{desktop}: opened registered profiles and a plugin package, then searched compatible grouped actions")

        def link(destination):
            return {"states": {"0": {"actions": [{"id": "com_jonasthim_DeckNavigation::GoToPage",
                                                   "settings": {"page": f"/pages/{destination}.json"}}]}}}

        first = profile.with_name("Start.json")
        rest = profile.with_name("Lights.json")
        first.write_text(json.dumps({"keys": {"0x0": link("Lights")}}))
        rest.write_text(json.dumps({"keys": {"0x0": link("Start")}}))
        win.import_file(first)
        review = dialog("Review StreamController import")
        review.response(Gtk.ResponseType.OK)
        assert win.profile.name == "Start" and not win.page.keys["0,0"].value
        start = win.profile.id
        profile_count = len(win.workspace.profiles)
        win.import_file(rest)
        review = dialog("Review StreamController import")
        picker = next(widget for widget in review.get_content_area() if isinstance(widget, Gtk.DropDown))
        choices = picker.get_model()
        picker.set_selected(next(i for i in range(choices.get_n_items()) if choices.get_string(i) == "Start"))
        assert review.get_widget_for_response(Gtk.ResponseType.OK).get_label() == "Add pages"
        scroll = next(widget for widget in review.get_content_area() if isinstance(widget, Gtk.ScrolledWindow))
        buffer = scroll.get_child().get_buffer()
        preview = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
        assert "Restores 2 page links" in preview
        review.response(Gtk.ResponseType.OK)
        assert len(win.workspace.profiles) == profile_count and win.profile.id == start
        win.trigger(win.page.keys["0,0"], 1)
        assert win.page.name == "Lights"
        win.trigger(win.page.keys["0,0"], 1)
        assert win.page.name == "Start"
        win.change_history(True)
        assert len(win.profile.pages) == 1 and not win.page.keys["0,0"].value
        print(f"{desktop}: appended a StreamController page, restored both links and undid the import")
    finally:
        app.close_application()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), required=True)
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--portable", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="streamlux-profile-open-") as directory:
        work = Path(directory)
        payload = args.payload.resolve()
        launcher, entry = register(work, payload, args.portable)
        sys.path.insert(0, str(payload))
        exercise(work, launcher, entry, args.desktop, args.compact)


if __name__ == "__main__":
    main()
