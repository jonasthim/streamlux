#!/usr/bin/env bash
set -euo pipefail

assets=$(realpath "$1")
source_commit=$(git rev-parse HEAD)
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
scratch=$(mktemp -d)
trap 'python3 -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$scratch"' EXIT
tag=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["tag"])' "$assets/release.json")
version=$(python3 -c 'import sys,tomllib; print(tomllib.load(open(sys.argv[1],"rb"))["project"]["version"])' "$repo/pyproject.toml")
expect="Streamlux $version"
mkdir -p "$scratch"/{portable,deb,arch,rpm,image}
tar -xzf "$assets/streamlux-${tag#v}-linux.tar.gz" -C "$scratch/portable"
ar p "$assets/streamlux_${tag#v}_all.deb" data.tar.gz | tar -xzf - -C "$scratch/deb"
bsdtar -xf "$assets"/*.pkg.tar.zst -C "$scratch/arch"
bsdtar -xf "$assets"/*.rpm -C "$scratch/rpm"
appimage="$assets/Streamlux-${tag#v}-x86_64.AppImage"
(cd "$scratch/image" && "$appimage" --appimage-extract >/dev/null)
[[ $("$appimage" --appimage-extract-and-run --version) == "$expect" ]]
for name in portable deb arch rpm; do
    verify_root="$scratch/$name"
    [[ $("$verify_root/usr/bin/streamlux" --version) == "$expect" ]]
    desktop-file-validate "$verify_root/usr/share/applications/dev.streamlux.Streamlux.desktop"
    test -f "$verify_root/usr/lib/udev/rules.d/70-streamlux.rules"
    diff -r --exclude=__pycache__ "$scratch/portable/usr/lib/streamlux" "$verify_root/usr/lib/streamlux"
done
test -f "$scratch/image/squashfs-root/usr/share/doc/streamlux/APPIMAGE_RUNTIME.json"
diff -r --exclude=__pycache__ "$scratch/portable/usr/lib/streamlux"     "$scratch/image/squashfs-root/usr/lib/streamlux"
python_for_desktop=${STREAMLUX_TEST_PYTHON:-/usr/bin/python3}
acceptance="$repo/tests/desktop_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"

python3 - "$assets" "$source_commit" "$tag" <<'PY'
import json
import platform
import sys
from pathlib import Path

output, source, tag = sys.argv[1:]
receipt = {"source": source, "tag": tag, "packages": ["portable", "deb", "arch", "rpm", "appimage"],
           "desktops": ["x11", "wayland"], "platform": platform.platform(),
           "desktop_workflows": ["editing and history", "key and dial routing", "backup and recovery",
                                 "hide and reopen", "ordered sequences"],
           "package_checks": ["extract", "compare payload", "verify installed CLI version"],
           "physical_events": "outside of hosted desktop tests"}
(Path(output) / "ACCEPTANCE.json").write_text(json.dumps(receipt, indent=2) + "\n")
PY
python3 "$repo/scripts/check_candidate.py" "$assets" "$source_commit" --seal
