"""Write an older installed workspace and verify it after a package upgrade."""

import argparse
import hashlib
import json
import os
import sys
import wave
from io import BytesIO
from pathlib import Path


def snapshot(directory):
    return {str(path.relative_to(directory)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in directory.rglob("*") if path.is_file()}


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


if __name__ == "__main__":
    main()
