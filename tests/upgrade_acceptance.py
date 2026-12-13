"""Write an older installed workspace and verify it after a package upgrade."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import wave
from io import BytesIO
from pathlib import Path


def snapshot(directory):
    return {str(path.relative_to(directory)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in directory.rglob("*") if path.is_file()}


def check_native_startup(data_home):
    from gi.repository import Gio

    name = "dev.streamlux.Streamlux.desktop"
    previous = data_home / "applications" / name
    if not previous.is_file():
        return
    contents = previous.read_bytes()
    backups = data_home / "streamlux/launcher-backups"
    before = set(backups.glob(f"previous-*/{name}"))
    command = r"""
set -eu
/usr/bin/streamlux --background &
application=$!
trap 'kill "$application" 2>/dev/null || true; wait "$application" 2>/dev/null || true' EXIT
for attempt in {1..120}; do
    if [[ ! -e "$1" ]]; then
        exit 0
    fi
    kill -0 "$application" 2>/dev/null || break
    sleep .1
done
exit 1
"""
    environment = dict(os.environ, GDK_BACKEND="x11", GTK_A11Y="none", GSK_RENDERER="cairo", GSETTINGS_BACKEND="memory")
    subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1360x880x24 -extension GLX",
                    "dbus-run-session", "--", "bash", "-c", command, "bash", previous],
                   env=environment, timeout=30, check=True)
    backup, = set(backups.glob(f"previous-*/{name}")) - before
    assert backup.read_bytes() == contents
    entry = Gio.DesktopAppInfo.new(name)
    assert entry is not None and entry.should_show()
    assert entry.get_filename() == f"/usr/share/applications/{name}"
    assert {"Controls", "Mixer"} <= set(entry.list_actions())
    assert "application/x-elgato-streamdeck-profile" in entry.get_supported_types()
    print("Native startup backed up the previous menu entry and exposed the installed desktop actions.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("before", "after"))
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--payload", type=Path, default=Path("/usr/lib/streamlux"))
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))
    assert os.environ.get("XDG_CONFIG_HOME"), "Use a separate configuration directory for the upgrade fixture"

    from PIL import Image

    from streamlux.importer import store_image
    from streamlux.model import Binding, Page, Store, Workspace
    from streamlux.sound_assets import store_sound

    store = Store()
    if args.stage == "before":
        assert not store.path.exists()
        workspace = Workspace(brightness=47, keep_running=True, follow_applications=True)
        profile = workspace.profile
        profile.name = "Mixing"
        profile.application_id = "org.example.Studio.desktop"
        workspace.profile_id = profile.id
        home, folder = profile.page, Page("Audio", parent=profile.page.id)
        profile.pages.append(folder)
        profile.page_id = folder.id
        home.keys["0,0"] = Binding("page", folder.name, folder.id)
        folder.keys["0,0"] = Binding("back")
        picture = BytesIO()
        Image.new("RGB", (72, 72), "darkcyan").save(picture, "PNG")
        artwork = store_image(store.images, picture.getvalue())
        sound = BytesIO()
        with wave.open(sound, "wb") as track:
            track.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            track.writeframes(b"\x00\x01" * 800)
        media = store_sound(store.sounds, sound.getvalue(), ".wav")
        folder.keys["1,0"] = Binding("sound", "Cue", image=artwork, settings={"sound_asset": media, "actionType": 2})
        workspace.plugin_settings["org.example.studio"] = {"fader": 12}
        before = workspace.snapshot()
        folder.keys["1,0"].title = "Ready cue"
        assert workspace.record("Rename cue", before)
        store.save(workspace)
        args.receipt.write_text(json.dumps({"files": snapshot(store.path.parent), "profile": profile.id,
                                            "folder": folder.id, "artwork": artwork, "sound": media}))
    else:
        expected = json.loads(args.receipt.read_text())
        assert snapshot(store.path.parent) == expected["files"]
        workspace = store.load()
        profile = workspace.profile
        assert profile.id == expected["profile"] and profile.name == "Mixing"
        assert profile.page.id == expected["folder"] and profile.pages[0].keys["0,0"].value == profile.page.id
        assert profile.application_id == "org.example.Studio.desktop"
        assert workspace.brightness == 47 and workspace.keep_running and workspace.follow_applications
        assert workspace.plugin_settings["org.example.studio"] == {"fader": 12}
        cue = profile.page.keys["1,0"]
        assert (cue.title, cue.image, cue.settings["sound_asset"]) == ("Ready cue", expected["artwork"], expected["sound"])
        assert workspace.move_history(revert=True) == "Rename cue"
        assert workspace.profile.page.keys["1,0"].title == "Cue"
        assert workspace.move_history(revert=False) == "Rename cue"
        store.save(workspace)
        assert store.load().profile.page.keys["1,0"].title == "Ready cue"
        print("Installed upgrade preserved the workspace, images, sound, settings, and undo/redo")
        if args.payload.resolve() == Path("/usr/lib/streamlux") and (data_home := os.environ.get("XDG_DATA_HOME")):
            check_native_startup(Path(data_home))


if __name__ == "__main__":
    main()
