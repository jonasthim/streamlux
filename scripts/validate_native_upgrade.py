#!/usr/bin/env python3
"""Verify a legacy workspace remains byte-identical and can be backed up by Rust."""
import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import zipfile
from pathlib import Path


def snapshot(path):
    return {str(file.relative_to(path)): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in path.rglob("*") if file.is_file()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--binary", type=Path, required=True)
    args = parser.parse_args()
    root = Path(os.environ["XDG_CONFIG_HOME"]) / "streamlux"
    expected = json.loads(args.receipt.read_text())
    assert snapshot(root) == expected["files"], "Upgrade modified the legacy configuration or assets"
    source = json.loads((root / "workspace.json").read_text())
    profile = next(profile for profile in source["profiles"] if profile["id"] == expected["profile"])
    assert profile["page_id"] == expected["folder"]
    assert source["brightness"] == 47 and source["keep_running"] and source["follow_applications"]
    assert source["plugin_settings"]["org.example.studio"] == {"fader": 12}
    subprocess.run([args.binary, "--inspect-workspace", root / "workspace.json"], check=True)
    with tempfile.TemporaryDirectory(prefix="streamlux-native-upgrade-") as temporary:
        backup = Path(temporary) / "workspace.streamlux"
        subprocess.run([args.binary, "--config", root / "workspace.json", "--export-backup", backup], check=True)
        with zipfile.ZipFile(backup) as archive:
            manifest = json.loads(archive.read("workspace.json"))
            assert manifest["includes_history"] is True
            assert manifest["workspace"] == source, "Rust backup changed the saved legacy workspace"
            for name in (f'images/{expected["artwork"]}', f'sounds/{expected["sound"]}'):
                assert hashlib.sha256(archive.read(name)).hexdigest() == expected["files"][name]
    assert snapshot(root) == expected["files"], "Inspection modified the legacy workspace"
    print("Rust preserved the installed workspace, artwork, audio, plugin settings and undo history")


if __name__ == "__main__":
    main()
