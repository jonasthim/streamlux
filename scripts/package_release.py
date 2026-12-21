#!/usr/bin/env python3
"""Build a versioned candidate from one source tree and one staged payload."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASE = tomllib.loads((ROOT / "Cargo.toml").read_text())["workspace"]["package"]["version"]
TAG = "v" + RELEASE
DOWNLOADS = f"https://github.com/jonasthim/streamlux/releases/download/{TAG}"
ARCH_VERSION = RELEASE.replace("-", "")
ARCH_PACKAGE = f"streamlux-{ARCH_VERSION}-1-x86_64.pkg.tar.zst"
DEB_PACKAGE = f"streamlux_{RELEASE}_amd64.deb"
RPM_PACKAGE = f"streamlux-{RELEASE}-1.x86_64.rpm"
AUR_RECIPE = f"streamlux-bin-{RELEASE}-aur.tar.gz"
WINDOWS_DIAL_CHECK = f"streamlux-windows-dial-check-{RELEASE}.zip"
DESKTOP = "dev.streamlux.Streamlux"
ARCH_DEPS = ("glibc>=2.39", "gcc-libs", "libusb", "systemd-libs", "systemd", "libx11", "libxcursor",
             "libxi", "libxrandr", "libxfixes", "libxkbcommon", "libxkbcommon-x11", "wayland", "libglvnd",
             "xdg-utils", "desktop-file-utils", "shared-mime-info", "pipewire", "wireplumber", "tzdata")
ARCH_OPTIONAL = ("nodejs: JavaScript SDK plugins", "xdg-desktop-portal: Wayland remote input and clipboard")
DEB_DEPS = ("libc6 (>= 2.39)", "libgcc-s1", "libusb-1.0-0", "libudev1", "udev", "libx11-6", "libxcursor1",
            "libxi6", "libxrandr2", "libxfixes3", "libxkbcommon0", "libxkbcommon-x11-0", "libwayland-client0",
            "libgl1", "libegl1", "xdg-utils", "desktop-file-utils", "shared-mime-info", "pipewire-bin", "wireplumber", "tzdata")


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


def stage(destination, binary, source):
    notes = destination / "usr/share/doc/streamlux"
    licenses = destination / "usr/share/licenses/streamlux"
    install(binary, destination / "usr/bin/streamlux", 0o755)
    for app_file, target in (
        ("70-streamlux.rules", destination / "usr/lib/udev/rules.d/70-streamlux.rules"),
        (DESKTOP + ".desktop", destination / f"usr/share/applications/{DESKTOP}.desktop"),
        (DESKTOP + ".mime.xml", destination / f"usr/share/mime/packages/{DESKTOP}.mime.xml"),
        (DESKTOP + ".metainfo.xml", destination / f"usr/share/metainfo/{DESKTOP}.metainfo.xml"),
        (DESKTOP + ".svg", destination / f"usr/share/icons/hicolor/scalable/apps/{DESKTOP}.svg"),
    ):
        install(ROOT / "packaging" / app_file, target)
    install(ROOT / "LICENSE", licenses / "LICENSE")
    install(ROOT / "crates/streamlux/assets/fonts/inter-OFL.txt", licenses / "inter-OFL.txt")
    collect_notices(licenses / "third-party")
    write_release_notes(notes / "RELEASE_NOTES.md")
    install(ROOT / "README.md", notes / "README.md")
    (notes / "source-commit.txt").write_text(source + "\n", encoding="ascii")


def collect_notices(destination):
    """Retain resolved Cargo crate notices and Rust standard-library notices."""
    metadata = json.loads(run("cargo", "metadata", "--locked", "--format-version", "1",
                              "--filter-platform", "x86_64-unknown-linux-gnu", cwd=ROOT,
                              capture_output=True, text=True).stdout)
    packages = []
    pin_root=ROOT / "packaging/licenses"
    pins={(item["name"],item["version"]):item for item in json.loads((pin_root / "upstream-sources.json").read_text())}
    for package in sorted(metadata["packages"], key=lambda item: (item["name"], item["version"])):
        if package["source"] is None:
            continue
        root = Path(package["manifest_path"]).parent
        target = destination / f'{package["name"]}-{package["version"]}'
        notices = []
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.is_symlink() or path.suffix == ".rs":
                continue
            relative = path.relative_to(root)
            named = any(part.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE", "COPYRIGHT", "UNLICENSE", "AUTHORS", "OFL")) for part in relative.parts)
            font_notice = path.suffix.lower()==".txt" and any(part.lower()=="fonts" for part in relative.parts[:-1])
            if not named and not font_notice:
                continue
            install(path, target / relative)
            notices.append(str(relative))
        if package.get("license_file"):
            declared = root / package["license_file"]
            if declared.is_file() and not declared.is_symlink():
                relative = declared.resolve().relative_to(root.resolve())
                if str(relative) not in notices:
                    install(declared, target / relative)
                    notices.append(str(relative))
        upstream = pins.get((package["name"],package["version"]))
        if upstream:
            revision=json.loads((root / ".cargo_vcs_info.json").read_text())["git"]["sha1"]
            if upstream["commit"]!=revision or upstream["declared_license"]!=package["license"]:
                raise ValueError(f"Pinned upstream notice identity changed: {package['name']}")
            for index,file in enumerate(upstream["files"]):
                source=pin_root / file["path"]
                if sha(source)!=file["sha256"]:
                    raise ValueError(f"Pinned upstream notice hash changed: {source}")
                relative=Path("upstream")/f"{index}-{source.name}"
                install(source,target/relative)
                notices.append(str(relative))
        if not notices:
            raise ValueError(f"No license notice available for {package['name']} {package['version']}")
        packages.append({"name": package["name"], "version": package["version"],
                         "license": package.get("license"), "source": package["source"],
                         "authors":package["authors"], "repository": package.get("repository"),
                         "notices": [{"path":path,"sha256":sha(target/path)} for path in notices],
                         "upstream": upstream})
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "index.json").write_text(json.dumps(packages, indent=2) + "\n")
    sysroot = Path(run("rustc", "--print", "sysroot", capture_output=True, text=True).stdout.strip())
    copyright = next((path for path in (sysroot / "share/doc/rust/COPYRIGHT-library.html", sysroot / "share/doc/rust/html/COPYRIGHT-library.html") if path.is_file()), None)
    if copyright is None:
        raise ValueError("Rust standard-library copyright notice is unavailable")
    install(copyright, destination / "rust-standard-library/COPYRIGHT-library.html")
    for path in sorted((sysroot / "share/doc/rust/licenses").glob("*")):
        if path.is_file() and not path.is_symlink():
            install(path,destination / "rust-standard-library/licenses" / path.name)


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
        f"Package: streamlux\nVersion: {RELEASE.replace('-', '~', 1)}\nArchitecture: amd64\n"
        "Maintainer: Jonas Thim <jonasthim@users.noreply.github.com>\n"
        f"Depends: {', '.join(DEB_DEPS)}\nSuggests: nodejs, xdg-desktop-portal\nSection: utils\nPriority: optional\n"
        "Homepage: https://github.com/jonasthim/streamlux\n"
        "Description: Native Linux workspace for Elgato Stream Deck\n")
    (control / "debian-binary").write_text("2.0\n")
    archive(control / "control.tar.gz", control, ["control"], epoch, "gzip")
    archive(control / "data.tar.gz", payload, ["usr"], epoch, "gzip")
    run("ar", "rcsD", str(out / DEB_PACKAGE), "debian-binary",
        "control.tar.gz", "data.tar.gz", cwd=control)


def arch(out, payload, epoch):
    info = payload / ".PKGINFO"
    info.write_text(
        "pkgname = streamlux\npkgbase = streamlux\n"
        f"pkgver = {ARCH_VERSION}-1\narch = x86_64\nbuilddate = {epoch}\n"
        "pkgdesc = Native Linux workspace for Elgato Stream Deck\n"
        "url = https://github.com/jonasthim/streamlux\n"
        "packager = Streamlux maintainers\nlicense = MIT\nlicense = OFL-1.1\nconflict = streamlux-bin\n"
        + "".join(f"depend = {item}\n" for item in ARCH_DEPS)
        + "".join(f"optdepend = {item}\n" for item in ARCH_OPTIONAL))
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
        "pkgdesc='Native Linux workspace for Elgato Stream Deck'\narch=('x86_64')\n"
        "url='https://github.com/jonasthim/streamlux'\nlicense=('MIT' 'OFL-1.1')\n"
        f"depends=({' '.join(repr(item) for item in ARCH_DEPS)})\n"
        f"optdepends=({' '.join(repr(item) for item in ARCH_OPTIONAL)})\n"
        "provides=('streamlux')\nconflicts=('streamlux')\noptions=('!strip' '!debug')\n"
        f"source=('{source}')\nsha256sums=('{digest}')\n\n"
        'package() {\n  cp -a "$srcdir/usr" "$pkgdir/"\n}\n')
    (contents / ".SRCINFO").write_text(
        "pkgbase = streamlux-bin\n\tpkgdesc = Native Linux workspace for Elgato Stream Deck\n"
        f"\tpkgver = {ARCH_VERSION}\n\tpkgrel = 1\n"
        "\turl = https://github.com/jonasthim/streamlux\n\tarch = x86_64\n"
        "\tlicense = MIT\n\tlicense = OFL-1.1\n"
        + "".join(f"\tdepends = {item}\n" for item in ARCH_DEPS)
        + "".join(f"\toptdepends = {item}\n" for item in ARCH_OPTIONAL)
        + "\tprovides = streamlux\n\tconflicts = streamlux\n"
        + f"\tsource = {source}\n\tsha256sums = {digest}\n\npkgname = streamlux-bin\n")
    archive(out / AUR_RECIPE, contents, ["PKGBUILD", ".SRCINFO"], epoch, "gzip")


def rpm(out, payload, build):
    version = RELEASE.replace("-", "~", 1)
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
    install(package, out / RPM_PACKAGE)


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
    binary = payload / "usr/bin/streamlux"
    for model in ("plus", "plus-xl"):
        for suffix, variant in (("", "standard"), ("-fitted", "fitted"), ("-volume-preset", "volume")):
            profile = directory / f"{model}{suffix}.streamDeckProfile"
            run(str(binary), "--create-windows-dial-check", model, variant, str(profile))
    with zipfile.ZipFile(out / WINDOWS_DIAL_CHECK, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for file in sorted(directory.iterdir()):
            bundle.write(file, file.name)


def glibc_baseline(binary):
    info = run("readelf", "--version-info", str(binary), capture_output=True, text=True).stdout
    versions = [tuple(map(int, version.split("."))) for version in re.findall(r"GLIBC_(\d+(?:\.\d+)+)", info)]
    if not versions or max(versions) > (2, 39):
        raise ValueError(f"Build the x86-64 native release on Ubuntu 24.04 or an older glibc baseline. Found {max(versions, default=())}.")
    return ".".join(map(str, max(versions)))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tools", type=Path, required=True)
    parser.add_argument("--binary", type=Path, help="Use an already-built release binary with the exact source stamp")
    args = parser.parse_args()
    out, tools = args.out.resolve(), args.tools.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("Choose an empty candidate output directory")
    source = run("git", "rev-parse", "HEAD", cwd=ROOT, capture_output=True, text=True).stdout.strip()
    epoch = int(run("git", "show", "-s", "--format=%ct", source, cwd=ROOT,
                    capture_output=True, text=True).stdout)
    binary = args.binary.resolve() if args.binary else ROOT / "target/release/streamlux"
    if not args.binary:
        run("cargo", "build", "--release", "--locked", "-p", "streamlux", cwd=ROOT,
            env=dict(os.environ, STREAMLUX_SOURCE_COMMIT=source))
    if (run(str(binary), "--version", capture_output=True, text=True).stdout.strip() != f"Streamlux {RELEASE} (Rust)"
            or run(str(binary), "--source-commit", capture_output=True, text=True).stdout.strip() != source):
        raise ValueError("Native binary does not match the candidate version and source")
    glibc = glibc_baseline(binary)
    with tempfile.TemporaryDirectory(prefix="streamlux-dist-") as work:
        build = Path(work)
        payload = build / "Streamlux.AppDir"
        stage(payload, binary, source)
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
    (out / "release.json").write_text(json.dumps({"tag": TAG, "source": source, "runtime":"rust", "architecture":"x86_64", "glibc_max":glibc, "assets": assets},
                                                indent=2) + "\n")
    assets["release.json"] = sha(out / "release.json")
    (out / "SHA256SUMS").write_text("".join(f"{digest}  {name}\n" for name, digest in sorted(assets.items())))


if __name__ == "__main__":
    main()
