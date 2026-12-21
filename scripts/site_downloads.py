"""Render direct download links from the published Streamlux releases."""

import json
import re
import sys
from pathlib import Path

RELEASES = "https://github.com/jonasthim/streamlux/releases"
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.(\d+))?\Z")
FORMATS = {
    "arch": ("Arch Linux / CachyOS package", ("streamlux-{arch}-1-x86_64.pkg.tar.zst", "streamlux-{arch}-1-any.pkg.tar.zst")),
    "debian": ("Debian / Ubuntu package", ("streamlux_{version}_amd64.deb", "streamlux_{version}_all.deb")),
    "rpm": ("Fedora package", ("streamlux-{version}-1.x86_64.rpm", "streamlux-{version}-1.noarch.rpm")),
    "appimage": ("AppImage", ("Streamlux-{version}-x86_64.AppImage",)),
}


def release_version(release):
    match = TAG.fullmatch(release["tag_name"])
    if match is None or release["draft"]:
        return None
    major, minor, patch, channel, sequence = match.groups()
    if release["prerelease"] != (channel is not None):
        return None
    rank = {"alpha": 0, "beta": 1, "rc": 2, None: 3}[channel]
    return int(major), int(minor), int(patch), rank, int(sequence or 0)


def render_downloads(index, stable, releases):
    version = release_version(stable)
    if version is None or stable["prerelease"]:
        raise ValueError("GitHub did not return a stable Streamlux release")

    recent = [(number, release) for release in releases
              if release["prerelease"] and (number := release_version(release))
              and number[:3] > version[:3]]
    channels = [("Stable", stable)]
    if recent:
        channels.append(("Prerelease", max(recent, key=lambda item: item[0])[1]))

    links = {kind: [] for kind in ("releases", *FORMATS)}
    for channel, release in channels:
        tag = release["tag_name"]
        version_label = tag[1:]
        label = f"{channel} {version_label}"
        links["releases"].append(f'<a href="{RELEASES}/tag/{tag}">{label} release notes</a>')
        assets = {asset["name"] for asset in release["assets"]}
        for kind, (description, filenames) in FORMATS.items():
            for filename in filenames:
                name = filename.format(version=version_label, arch=version_label.replace("-", ""))
                if name in assets:
                    links[kind].append(f'<a href="{RELEASES}/download/{tag}/{name}" '
                                       f'aria-label="Download {description} for {label.lower()}">{label}</a>')
                    break

    for kind, anchors in links.items():
        marker = f"<!-- download-links:{kind} -->"
        if index.count(marker) != 1:
            raise ValueError(f"Expected one download placeholder for {kind}")
        fragment = f'<div class="download-links">{" ".join(anchors)}</div>' if anchors else ""
        index = index.replace(marker, fragment)
    return index


if __name__ == "__main__":
    index, stable_metadata, releases_metadata = map(Path, sys.argv[1:])
    index.write_text(render_downloads(index.read_text(), json.loads(stable_metadata.read_text()),
                                      json.loads(releases_metadata.read_text())))
