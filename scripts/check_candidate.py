"""Seal and verify a release candidate, including its package acceptance receipt."""

import argparse
import hashlib
import json
import re
from pathlib import Path

from package_release import ARCH_PACKAGE, DEB_PACKAGE, RPM_PACKAGE, RELEASE, TAG, WINDOWS_DIAL_CHECK, sha

FILES = {
    ARCH_PACKAGE,
    DEB_PACKAGE,
    RPM_PACKAGE,
    f"streamlux-{RELEASE}-linux.tar.gz",
    f"Streamlux-{RELEASE}-x86_64.AppImage",
    f"streamlux-bin-{RELEASE}-aur.tar.gz",
    f"streamlux-appimage-runtime-source-relink-{RELEASE}.tar.gz",
    WINDOWS_DIAL_CHECK,
    "RELEASE_NOTES.md",
}
PAYLOADS = {"portable", "deb", "arch", "rpm", "appimage"}
VERSION_TAG = r"v[0-9]+\.[0-9]+\.[0-9]+"
CHANNEL_TAGS = {"prerelease": VERSION_TAG + r"-(?:alpha|beta|rc)\.[0-9]+", "stable": VERSION_TAG}


def write_checksums(directory, manifest):
    expected = manifest["assets"] | {"release.json": sha(directory / "release.json")}
    path = directory / "SHA256SUMS"
    path.write_text("".join(f"{digest}  {name}\n" for name, digest in sorted(expected.items())))
    return sha(path)


def verify(directory, source, accepted=None, *, seal=False, channel=None, expected_tag=None):
    manifest_path = directory / "release.json"
    manifest = json.loads(manifest_path.read_text())
    if manifest["source"] != source or manifest["tag"] != TAG or manifest.get("runtime") != "rust" or manifest.get("architecture") != "x86_64":
        raise ValueError(f"Candidate must be {TAG} from {source}")
    glibc = manifest.get("glibc_max", "")
    if not re.fullmatch(r"\d+(?:\.\d+)+", glibc) or tuple(map(int, glibc.split("."))) > (2, 39):
        raise ValueError("Candidate exceeds the supported glibc baseline")
    if expected_tag is not None and expected_tag != TAG:
        raise ValueError(f"Requested tag {expected_tag} differs from the candidate tag {TAG}.")
    if channel is not None:
        pattern = CHANNEL_TAGS.get(channel)
        if pattern is None or not re.fullmatch(pattern, TAG):
            raise ValueError(f"Candidate tag {TAG} does not match the {channel} release channel.")
    document = directory / "ACCEPTANCE.json"
    receipt = json.loads(document.read_text())
    if (receipt["source"] != source or receipt["tag"] != TAG
            or set(receipt["packages"]) != PAYLOADS
            or set(receipt["desktops"]) != {"x11", "wayland"}
            or receipt.get("native_payload") is not True
            or receipt.get("arch_upgrade") != "1.1.0"
            or receipt.get("appimage_registration_upgrade") != "1.1.0"):
        raise ValueError("Candidate is missing its exact source, package, or desktop acceptance")
    expected = FILES if seal else FILES | {document.name}
    if set(manifest["assets"]) != expected:
        raise ValueError("Candidate asset set differs from the release definition")
    if {p.name for p in directory.iterdir()} != FILES | {"release.json", "SHA256SUMS", document.name}:
        raise ValueError("Candidate includes an unexpected or missing file")
    for name in manifest["assets"]:
        file = directory / name
        if not file.is_file() or file.is_symlink() or sha(file) != manifest["assets"][name]:
            raise ValueError(f"Candidate digest mismatch: {name}")
    if seal:
        manifest["assets"][document.name] = sha(document)
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        write_checksums(directory, manifest)
    checksums = (directory / "SHA256SUMS").read_text()
    expected_hashes = manifest["assets"] | {"release.json": sha(manifest_path)}
    expected_text = "".join(f"{digest}  {name}\n" for name, digest in sorted(expected_hashes.items()))
    if checksums != expected_text:
        raise ValueError("The SHA256SUMS file does not describe the accepted candidate")
    digest = hashlib.sha256(checksums.encode()).hexdigest()
    if accepted and accepted != digest:
        raise ValueError("Candidate checksums differ from the accepted digest")
    return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("source")
    parser.add_argument("--accepted-sha256")
    parser.add_argument("--channel", choices=CHANNEL_TAGS)
    parser.add_argument("--seal", action="store_true")
    args = parser.parse_args()
    print(verify(args.directory, args.source, args.accepted_sha256, seal=args.seal, channel=args.channel))


if __name__ == "__main__":
    main()
