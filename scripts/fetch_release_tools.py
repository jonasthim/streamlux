"""Obtain the digest-pinned USB wheel and Razinux-compatible AppImage runtime."""

import argparse
import json
import shutil
import subprocess
from pathlib import Path

from package_release import USB_SHA, USB_WHEEL, sha

TOOL_SHA = "e8c1169c4af66c3184d7ee110713d4be04befe671fa358e2c1591ee840553b03"
RAZINUX_IMAGE = "Razinux-0.1.0-alpha.24-x86_64.AppImage"
RAZINUX_RELINK = "razinux-appimage-runtime-source-relink-0.1.0-alpha.24.tar.gz"
RAZINUX_PATH = "https://github.com/jonasthim/razinux/releases/download/v0.1.0-alpha.24/"
RAZINUX_IMAGE_SHA = "637e1fec5b93c90c7815992793f8598a305359c9d09683c151d0613b8806ec5d"
RAZINUX_RELINK_SHA = "871da4553a7eb5850507faa4adb61b2927579b934f89bc970b09d98b1a40c5b9"
RUNTIME_SHA = "be85c0ce83f16093005fe2d408fc5ecbf34ac02c9f9a8d621dc5a241d223c3d4"
RUNTIME_BYTES = 813552
RUNTIME_DIGEST_OFFSET = 0xc38c0


def fetch(target, url, expected, cache=None):
    if target.is_file() and sha(target) == expected:
        return
    temp = target.with_suffix(target.suffix + ".partial")
    try:
        if cache and cache.is_file() and sha(cache) == expected:
            shutil.copyfile(cache, temp)
        else:
            subprocess.run(["curl", "--fail", "--location", "--silent", "--show-error", "--retry", "3",
                            "--max-time", "180", "--output", str(temp), url], check=True)
        if sha(temp) != expected:
            raise ValueError(f"{target.name} failed its SHA-256 check")
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--razinux-cache", type=Path)
    args = parser.parse_args()
    directory = args.directory
    directory.mkdir(parents=True, exist_ok=True)
    usb_url = ("https://files.pythonhosted.org/packages/14/9b/"
               "47794f27a0c49f79587af38799a449ede21c18524d1c6922b0161f6d775f/" + USB_WHEEL)
    fetch(directory / USB_WHEEL, usb_url, USB_SHA)
    tool = directory / "appimagetool"
    fetch(tool, "https://github.com/AppImage/appimagetool/releases/download/continuous/"
          "appimagetool-x86_64.AppImage", TOOL_SHA)
    tool.chmod(0o755)
    for name, target, digest in (
        (RAZINUX_IMAGE, directory / RAZINUX_IMAGE, RAZINUX_IMAGE_SHA),
        (RAZINUX_RELINK, directory / "runtime-relink.tar.gz", RAZINUX_RELINK_SHA),
    ):
        cache = args.razinux_cache / name if args.razinux_cache else None
        fetch(target, RAZINUX_PATH + name, digest, cache)

    with (directory / RAZINUX_IMAGE).open("rb") as image:
        prefix = bytearray(image.read(RUNTIME_BYTES))
    prefix[RUNTIME_DIGEST_OFFSET:RUNTIME_DIGEST_OFFSET + 16] = bytes(16)
    runtime = directory / "runtime"
    runtime.write_bytes(prefix)
    if sha(runtime) != RUNTIME_SHA:
        raise ValueError("Recovered AppImage runtime prefix differs from the original build")
    runtime.chmod(0o755)
    (directory / "runtime.json").write_text(json.dumps({
        "build": RAZINUX_PATH + "release.json",
        "appimage_sha256": RAZINUX_IMAGE_SHA,
        "appimagetool_sha256": TOOL_SHA,
        "runtime_sha256": RUNTIME_SHA,
        "runtime_bytes": RUNTIME_BYTES,
        "runtime_digest_offset": RUNTIME_DIGEST_OFFSET,
        "relink_sha256": RAZINUX_RELINK_SHA,
    }, indent=2) + "\n")


if __name__ == "__main__":
    main()
