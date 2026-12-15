#!/usr/bin/env python3
"""Build a versioned candidate from one source tree and one staged payload."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
META = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
PY_VERSION = META["version"]
RELEASE = re.sub(r"rc(\d+)$", r"-rc.\1", PY_VERSION)
TAG = "v" + RELEASE
DOWNLOADS = f"https://github.com/jonasthim/streamlux/releases/download/{TAG}"
ARCH_VERSION = RELEASE.replace("-", "")
ARCH_PACKAGE = f"streamlux-{ARCH_VERSION}-1-any.pkg.tar.zst"
AUR_RECIPE = f"streamlux-bin-{RELEASE}-aur.tar.gz"
WINDOWS_DIAL_CHECK = f"streamlux-windows-dial-check-{RELEASE}.zip"
USB_WHEEL = "streamdeck-0.10.0-py3-none-any.whl"
USB_SHA = "c1b9acee34c186eeb3a954cf873bbaac4b1ffda26dac12d9f7c475d89f70ef0c"
DESKTOP = "dev.streamlux.Streamlux"
ARCH_DEPS = ("python", "python-gobject", "python-pillow", "gtk4", "libsoup3", "hidapi", "libxtst", "xdg-utils",
             "desktop-file-utils", "shared-mime-info", "gst-plugins-good", "gst-libav", "gst-plugin-pipewire",
             "wireplumber", "tzdata")
ARCH_LAYER_SHELL = "gtk4-layer-shell: keep keyboard focus on supported Wayland desktops"
DEB_DEPS = ("python3 (>= 3.11)", "python3-gi", "python3-pil", "gir1.2-gtk-4.0", "gir1.2-soup-3.0",
            "libhidapi-libusb0", "libxtst6", "xdg-utils", "desktop-file-utils", "shared-mime-info", "librsvg2-common",
            "gir1.2-gstreamer-1.0", "gstreamer1.0-plugins-base",
            "gstreamer1.0-plugins-good", "gstreamer1.0-libav", "gstreamer1.0-pipewire", "pipewire-bin", "wireplumber",
            "tzdata")


def run(*command, **kwargs):
    return subprocess.run(command, check=True, **kwargs)


def sha(path):
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def install(source, destination, mode=0o644):
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    destination.chmod(mode)


def write_release_notes(destination):
    notes = (ROOT / f"docs/releases/{TAG}.md").read_text().rstrip()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(notes + f"""

## Install on Arch with makepkg

Run this command from Fish, Bash, or Zsh. It downloads this release's recipe into a fresh directory.

```sh
bash -c '
  set -e
  build_dir=$(mktemp -d)
  cd "$build_dir"
  curl -fsSLo recipe.tar.gz \\
    {DOWNLOADS}/{AUR_RECIPE}
  tar -xzf recipe.tar.gz
  makepkg -si
'
```

After installation, search your app menu for **Streamlux**.

## Windows dial profile check

The [Windows dial check]({DOWNLOADS}/{WINDOWS_DIAL_CHECK}) contains standard, fitted, and optional volume
preset test profiles for the Stream Deck Plus and Plus XL, with instructions for Elgato Stream Deck for Windows.
""")
    destination.chmod(0o644)


def stage(destination, tools, source):
    usb = tools / USB_WHEEL
    if sha(usb) != USB_SHA:
        raise ValueError("Unexpected Stream Deck library checksum")
    lib = destination / "usr/lib/streamlux"
    notes = destination / "usr/share/doc/streamlux"
    for file in sorted((ROOT / "streamlux").rglob("*")):
        if (file.is_file() and "__pycache__" not in file.parts
                and file.suffix in {".py", ".css", ".ttf", ".txt", ".js", ".json"}):
            install(file, lib / file.relative_to(ROOT))
    source_stamp = lib / "streamlux/source-commit.txt"
    source_stamp.write_text(source + "\n", encoding="ascii")
    source_stamp.chmod(0o644)
    with zipfile.ZipFile(usb) as wheel:
        for path in wheel.namelist():
            if path.startswith("StreamDeck/") and path.endswith(".py"):
                wheel.extract(path, lib)
            elif ".dist-info/licenses/" in path:
                (lib / "StreamDeck-LICENSE").write_bytes(wheel.read(path))
    for app_file, target, mode in (
        ("entrypoint.py", lib / "entrypoint.py", 0o644),
        ("streamlux", destination / "usr/bin/streamlux", 0o755),
        ("70-streamlux.rules", destination / "usr/lib/udev/rules.d/70-streamlux.rules", 0o644),
        (DESKTOP + ".desktop", destination / f"usr/share/applications/{DESKTOP}.desktop", 0o644),
        (DESKTOP + ".mime.xml", destination / f"usr/share/mime/packages/{DESKTOP}.mime.xml", 0o644),
        (DESKTOP + ".metainfo.xml", destination / f"usr/share/metainfo/{DESKTOP}.metainfo.xml", 0o644),
        (DESKTOP + ".svg", destination / f"usr/share/icons/hicolor/scalable/apps/{DESKTOP}.svg", 0o644),
    ):
        install(ROOT / "packaging" / app_file, target, mode)
    install(ROOT / "LICENSE", destination / "usr/share/licenses/streamlux/LICENSE")
    install(ROOT / f"packaging/{DESKTOP}.svg", lib / f"streamlux/{DESKTOP}.svg")
    install(lib / "StreamDeck-LICENSE", destination / "usr/share/licenses/streamlux/StreamDeck-LICENSE")
    write_release_notes(notes / "RELEASE_NOTES.md")
    install(ROOT / "README.md", notes / "README.md")


def archive(destination, source, paths, epoch, compression):
    tar = ["tar", "--sort=name", "--numeric-owner", "--owner=0", "--group=0",
           f"--mtime=@{epoch}", "-C", str(source), "-cf", "-", *paths]
    compressor = ["gzip", "-n", "-9"] if compression == "gzip" else ["zstd", "-q", "-19", "-T1"]
    with destination.open("wb") as target, subprocess.Popen(tar, stdout=subprocess.PIPE) as producer:
        run(*compressor, stdin=producer.stdout, stdout=target)
        if producer.wait():
            raise RuntimeError("tar could not create the package")


def debian(out, payload, build, epoch):
    control = build / "deb-control"
    control.mkdir()
    (control / "control").write_text(
        f"Package: streamlux\nVersion: {RELEASE.replace('-rc.', '~rc.')}\nArchitecture: all\n"
        "Maintainer: Jonas Thim <jonasthim@users.noreply.github.com>\n"
        f"Depends: {', '.join(DEB_DEPS)}\nSection: utils\nPriority: optional\n"
        "Homepage: https://github.com/jonasthim/streamlux\n"
        "Description: Native Linux workspace for Elgato Stream Deck\n")
    (control / "debian-binary").write_text("2.0\n")
    archive(control / "control.tar.gz", control, ["control"], epoch, "gzip")
    archive(control / "data.tar.gz", payload, ["usr"], epoch, "gzip")
    run("ar", "rcsD", str(out / f"streamlux_{RELEASE}_all.deb"), "debian-binary",
        "control.tar.gz", "data.tar.gz", cwd=control)


def arch(out, payload, epoch):
    info = payload / ".PKGINFO"
    info.write_text(
        "pkgname = streamlux\npkgbase = streamlux\n"
        f"pkgver = {ARCH_VERSION}-1\narch = any\nbuilddate = {epoch}\n"
        "pkgdesc = Native Linux workspace for Elgato Stream Deck\n"
        "url = https://github.com/jonasthim/streamlux\n"
        "packager = Streamlux maintainers\nlicense = MIT\nlicense = OFL-1.1\n"
        + "".join(f"depend = {item}\n" for item in ARCH_DEPS)
        + f"optdepend = {ARCH_LAYER_SHELL}\n")
    archive(out / ARCH_PACKAGE, payload, [".PKGINFO", "usr"], epoch, "zstd")
    info.unlink()


def aur(out, build, epoch):
    contents = build / "aur"
    contents.mkdir()
    source = f"{DOWNLOADS}/{ARCH_PACKAGE}"
    digest = sha(out / ARCH_PACKAGE)
    (contents / "PKGBUILD").write_text(
        "# Maintainer: Jonas Thim\n"
        f"pkgname=streamlux-bin\npkgver={ARCH_VERSION}\npkgrel=1\n"
        "pkgdesc='Native Linux workspace for Elgato Stream Deck'\narch=('any')\n"
        "url='https://github.com/jonasthim/streamlux'\nlicense=('MIT' 'OFL-1.1')\n"
        f"depends=({' '.join(ARCH_DEPS)})\n"
        f"optdepends=('{ARCH_LAYER_SHELL}')\n"
        "provides=('streamlux')\nconflicts=('streamlux')\n"
        f"source=('{source}')\nsha256sums=('{digest}')\n\n"
        'package() {\n  cp -a "$srcdir/usr" "$pkgdir/"\n}\n')
    (contents / ".SRCINFO").write_text(
        "pkgbase = streamlux-bin\n\tpkgdesc = Native Linux workspace for Elgato Stream Deck\n"
        f"\tpkgver = {ARCH_VERSION}\n\tpkgrel = 1\n"
        "\turl = https://github.com/jonasthim/streamlux\n\tarch = any\n"
        "\tlicense = MIT\n\tlicense = OFL-1.1\n"
        + "".join(f"\tdepends = {item}\n" for item in ARCH_DEPS)
        + f"\toptdepends = {ARCH_LAYER_SHELL}\n"
        + "\tprovides = streamlux\n\tconflicts = streamlux\n"
        + f"\tsource = {source}\n\tsha256sums = {digest}\n\npkgname = streamlux-bin\n")
    archive(out / AUR_RECIPE, contents, ["PKGBUILD", ".SRCINFO"], epoch, "gzip")


def rpm(out, payload, build):
    version = RELEASE.replace("-rc.", "~rc.")
    spec = ROOT / "packaging/streamlux.spec"
    definitions = {"_topdir": str(build / "rpm"), "app_version": version, "payload": str(payload)}
    args = [token for name, value in definitions.items() for token in ("--define", f"{name} {value}")]
    command = ["rpmbuild", "-bb", *args, str(spec)]
    if not shutil.which("rpmbuild"):
        image = os.environ.get("STREAMLUX_RPM_BUILDER")
        if not image:
            raise OSError("Install rpmbuild or specify a STREAMLUX_RPM_BUILDER image")
        command = ["podman", "run", "--rm", "--network=none", "--userns=keep-id",
                   "-v", f"{build}:{build}", "-v", f"{ROOT}:{ROOT}:ro", image, *command]
    run(*command)
    package, = (build / "rpm/RPMS").rglob("*.rpm")
    install(package, out / f"streamlux-{RELEASE}-1.noarch.rpm")


def appimage(out, payload, tools, epoch):
    runtime = tools / "runtime"
    archive_path = tools / "runtime-relink.tar.gz"
    metadata = json.loads((tools / "runtime.json").read_text())
    if (sha(runtime) != metadata["runtime_sha256"] or sha(archive_path) != metadata["relink_sha256"]
            or sha(tools / "appimagetool") != metadata["appimagetool_sha256"]):
        raise ValueError("AppImage runtime, tool, and relink material must match the pinned build")
    lib_docs = payload / "usr/share/doc/streamlux"
    install(tools / "runtime.json", lib_docs / "APPIMAGE_RUNTIME.json")
    relink_name = f"streamlux-appimage-runtime-source-relink-{RELEASE}.tar.gz"
    install(archive_path, out / relink_name)
    install(archive_path, lib_docs / relink_name)
    install(ROOT / "packaging/AppRun", payload / "AppRun", 0o755)
    install(ROOT / f"packaging/{DESKTOP}.desktop", payload / f"{DESKTOP}.desktop")
    legacy_metadata = payload / f"usr/share/metainfo/{DESKTOP}.appdata.xml"
    legacy_metadata.symlink_to(f"{DESKTOP}.metainfo.xml")
    run("rsvg-convert", "-w", "256", "-h", "256", str(ROOT / f"packaging/{DESKTOP}.svg"),
        "-o", str(payload / f"{DESKTOP}.png"))
    (payload / ".DirIcon").symlink_to(DESKTOP + ".png")
    image = out / f"Streamlux-{RELEASE}-x86_64.AppImage"
    env = dict(os.environ, ARCH="x86_64", APPIMAGE_EXTRACT_AND_RUN="1", SOURCE_DATE_EPOCH=str(epoch))
    run(str(tools / "appimagetool"), "--runtime-file", str(runtime), str(payload), str(image), env=env)
    with image.open("rb") as data:
        prefix = data.read(runtime.stat().st_size)
    # appimagetool can populate its reserved 16-byte digest section.
    offset = metadata["runtime_digest_offset"]
    checked = prefix[:offset] + bytes(16) + prefix[offset + 16:]
    if checked != runtime.read_bytes():
        raise ValueError("AppImage prefix differs from the accepted runtime")
    return image


def windows_dial_check(out, payload, build, source):
    directory = build / "windows-dial-check"
    directory.mkdir()
    guide = (ROOT / "docs/windows-dial-check.md").read_text(encoding="utf-8")
    (directory / "README.md").write_text(f"Streamlux {TAG}\nSource commit {source}\n\n{guide}", encoding="utf-8")
    script = ROOT / "scripts/windows_dial_check.py"
    lib = payload / "usr/lib/streamlux"
    for model in ("plus", "plus-xl"):
        for suffix, options in (("", ()), ("-fitted", ("--fitted",)), ("-volume-preset", ("--volume-preset",))):
            profile = directory / f"{model}{suffix}.streamDeckProfile"
            run(sys.executable, "-IB", str(script), "--payload", str(lib), *options, "create", model, str(profile))
    with zipfile.ZipFile(out / WINDOWS_DIAL_CHECK, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for file in sorted(directory.iterdir()):
            bundle.write(file, file.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tools", type=Path, required=True)
    args = parser.parse_args()
    out, tools = args.out.resolve(), args.tools.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("Choose an empty candidate output directory")
    source = run("git", "rev-parse", "HEAD", cwd=ROOT, capture_output=True, text=True).stdout.strip()
    epoch = int(run("git", "show", "-s", "--format=%ct", source, cwd=ROOT,
                    capture_output=True, text=True).stdout)
    with tempfile.TemporaryDirectory(prefix="streamlux-dist-") as work:
        build = Path(work)
        payload = build / "Streamlux.AppDir"
        stage(payload, tools, source)
        install(payload / "usr/share/doc/streamlux/RELEASE_NOTES.md", out / "RELEASE_NOTES.md")
        run(str(payload / "usr/bin/streamlux"), "--version")
        windows_dial_check(out, payload, build, source)
        archive(out / f"streamlux-{RELEASE}-linux.tar.gz", payload, ["usr"], epoch, "gzip")
        debian(out, payload, build, epoch)
        arch(out, payload, epoch)
        aur(out, build, epoch)
        rpm(out, payload, build)
        image = appimage(out, payload, tools, epoch)
        run(str(image), "--appimage-extract-and-run", "--version")
    assets = {asset.name: sha(asset) for asset in sorted(out.iterdir())}
    (out / "release.json").write_text(json.dumps({"tag": TAG, "source": source, "assets": assets},
                                                indent=2) + "\n")
    assets["release.json"] = sha(out / "release.json")
    (out / "SHA256SUMS").write_text("".join(f"{digest}  {name}\n" for name, digest in sorted(assets.items())))


if __name__ == "__main__":
    main()
