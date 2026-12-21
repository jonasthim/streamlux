#!/usr/bin/env bash
set -euo pipefail

assets=$(realpath "${1:?Pass the candidate directory}")
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
mode=${2:-full}
[[ $mode == full || $mode == --package-only ]]
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
source_commit=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["source"])' "$assets/release.json")
tag=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["tag"])' "$assets/release.json")
version=${tag#v}
expect="Streamlux $version (Rust)"
arch_version=${version//-/}
image="$assets/Streamlux-$version-x86_64.AppImage"
chmod +x "$image"
(cd "$assets" && sha256sum --check SHA256SUMS)
mkdir -p "$scratch"/{portable,deb,arch,rpm,image}
tar -xzf "$assets/streamlux-$version-linux.tar.gz" -C "$scratch/portable"
ar p "$assets/streamlux_${version}_amd64.deb" data.tar.gz | tar -xzf - -C "$scratch/deb"
bsdtar -xf "$assets/streamlux-$arch_version-1-x86_64.pkg.tar.zst" -C "$scratch/arch"
bsdtar -xf "$assets/streamlux-$version-1.x86_64.rpm" -C "$scratch/rpm"
(cd "$scratch/image" && "$image" --appimage-extract >/dev/null)
base="$scratch/portable/usr/bin/streamlux"
for tree in "$scratch/portable" "$scratch/deb" "$scratch/arch" "$scratch/rpm" "$scratch/image/squashfs-root"; do
    binary="$tree/usr/bin/streamlux"
    cmp "$base" "$binary"
    [[ $("$binary" --version) == "$expect" && $("$binary" --source-commit) == "$source_commit" ]]
    test "$(head -c 4 "$binary")" = $'\x7fELF'
    test ! -e "$tree/usr/lib/streamlux/StreamDeck"
    test ! -e "$tree/usr/lib/streamlux/entrypoint.py"
    [[ -z $(find "$tree/usr" -type f \( -name '*.py' -o -name '*.pyc' \) -not -path '*/share/licenses/*' -print -quit) ]]
    cmp "$assets/RELEASE_NOTES.md" "$tree/usr/share/doc/streamlux/RELEASE_NOTES.md"
    [[ $(cat "$tree/usr/share/doc/streamlux/source-commit.txt") == "$source_commit" ]]
    cmp "$repo/packaging/70-streamlux.rules" "$tree/usr/lib/udev/rules.d/70-streamlux.rules"
    cmp "$repo/packaging/dev.streamlux.Streamlux.mime.xml" "$tree/usr/share/mime/packages/dev.streamlux.Streamlux.mime.xml"
    desktop-file-validate "$tree/usr/share/applications/dev.streamlux.Streamlux.desktop"
    test -s "$tree/usr/share/licenses/streamlux/third-party/index.json"
    test -s "$tree/usr/share/licenses/streamlux/third-party/rust-standard-library/COPYRIGHT-library.html"
    diff -r "$scratch/portable/usr/share/licenses/streamlux" "$tree/usr/share/licenses/streamlux"
    ! ldd "$binary" | grep -q 'not found'
done
[[ $("$image" --appimage-extract-and-run --version) == "$expect" ]]
[[ $("$image" --appimage-extract-and-run --source-commit) == "$source_commit" ]]
python3 - "$image" "$assets/streamlux-appimage-runtime-source-relink-$version.tar.gz" "$scratch/image/squashfs-root/usr/share/doc/streamlux/APPIMAGE_RUNTIME.json" <<'PY'
import hashlib,json,sys
from pathlib import Path
image,relink,metadata=map(Path,sys.argv[1:]);data=json.loads(metadata.read_text())
with image.open('rb') as f: prefix=bytearray(f.read(data['runtime_bytes']))
offset=data['runtime_digest_offset'];prefix[offset:offset+16]=bytes(16)
assert hashlib.sha256(prefix).hexdigest()==data['runtime_sha256']
assert hashlib.sha256(relink.read_bytes()).hexdigest()==data['relink_sha256']
PY
ar p "$assets/streamlux_${version}_amd64.deb" control.tar.gz | tar -xOzf - control | grep -Fx 'Architecture: amd64'
grep -Fx 'arch = x86_64' "$scratch/arch/.PKGINFO"

build_arch_recipe() {
    local directory=$1 archive=$2 binary=$3
    mkdir -p "$directory"/{source,build,packages}
    tar -xzf "$archive" -C "$directory"
    cp -- "$binary" "$directory/source/"
    (
        cd "$directory"
        export SRCDEST="$directory/source" BUILDDIR="$directory/build" PKGDEST="$directory/packages"
        makepkg --noconfirm --verifysource
        makepkg --noconfirm --nodeps
    )
}
recipe="$scratch/recipe"
build_arch_recipe "$recipe" "$assets/streamlux-bin-$version-aur.tar.gz" "$assets/streamlux-$arch_version-1-x86_64.pkg.tar.zst"
mkdir "$recipe/unpacked"
bsdtar -xf "$recipe/packages/"streamlux-bin-*.pkg.tar.* -C "$recipe/unpacked"
diff -r "$scratch/arch/usr" "$recipe/unpacked/usr"
"$recipe/unpacked/usr/bin/streamlux" --version

mkdir "$scratch/windows"
unzip -q "$assets/streamlux-windows-dial-check-$version.zip" -d "$scratch/windows"
for model in plus plus-xl; do
    "$base" --verify-windows-dial-check "$model" "$scratch/windows/$model.streamDeckProfile" "$scratch/windows/$model-fitted.streamDeckProfile"
    "$base" --verify-windows-volume-check "$model" "$scratch/windows/$model-volume-preset.streamDeckProfile"
done

# Upgrade the real prior package and its AppImage registration in private roots.
previous="$scratch/previous"
mkdir "$previous"
prior_url=https://github.com/jonasthim/streamlux/releases/download/v1.1.0
fetch_previous() {
    local name=$1 digest=$2
    if [[ -n ${STREAMLUX_PREVIOUS_RELEASE_DIR:-} ]]; then
        cp "$STREAMLUX_PREVIOUS_RELEASE_DIR/$name" "$previous/$name"
    else
        curl --fail --location --silent --show-error --retry 2 -o "$previous/$name" "$prior_url/$name"
    fi
    printf '%s  %s\n' "$digest" "$previous/$name" | sha256sum --check
}
fetch_previous streamlux-1.1.0-1-any.pkg.tar.zst d16b1ee3ce9b2c40b08752c66c32bf8b2f4d1ff328e946e244ad2cc8c5b3cfde
fetch_previous streamlux-bin-1.1.0-aur.tar.gz 6c6f4346cb6b63fc6222f8d1d44df6538f8d9a9488e3319ccded9cb664e7db87
fetch_previous Streamlux-1.1.0-x86_64.AppImage 6b02d034c19338c5d6316ed9f49eea92640e9b571e5ceb40a934fe475b1ea629
prior_recipe="$scratch/prior-recipe"
build_arch_recipe "$prior_recipe" "$previous/streamlux-bin-1.1.0-aur.tar.gz" "$previous/streamlux-1.1.0-1-any.pkg.tar.zst"
(
    root="$scratch/pacman-root"
    mkdir -p "$root"/{var/lib/pacman,var/cache/pacman/pkg,var/log,etc/pacman.d/hooks,etc/pacman.d/gnupg}
    printf '[options]\nSigLevel = Never\n' > "$scratch/pacman.conf"
    pacman=(fakeroot -- pacman --root "$root" --config "$scratch/pacman.conf" --dbpath "$root/var/lib/pacman" --cachedir "$root/var/cache/pacman/pkg" --logfile "$root/var/log/pacman.log" --hookdir "$root/etc/pacman.d/hooks" --gpgdir "$root/etc/pacman.d/gnupg")
    export XDG_CONFIG_HOME="$scratch/upgrade-config" XDG_DATA_HOME="$scratch/upgrade-data"
    installed="$root/usr/bin/streamlux"
    "${pacman[@]}" -Udd --noconfirm --noscriptlet "$prior_recipe/packages/"streamlux-bin-*.pkg.tar.*
    [[ $("$installed" --version) == 'Streamlux 1.1.0' ]]
    "${STREAMLUX_LEGACY_PYTHON:-python3}" -I "$repo/tests/upgrade_acceptance.py" before "$scratch/upgrade.json" --payload "$root/usr/lib/streamlux"
    "${pacman[@]}" -Udd --noconfirm --noscriptlet "$recipe/packages/"streamlux-bin-*.pkg.tar.*
    [[ $("${pacman[@]}" -Q streamlux-bin) == "streamlux-bin $arch_version-1" ]]
    [[ $("$installed" --version) == "$expect" && ! -e "$root/usr/lib/streamlux/entrypoint.py" ]]
    python3 "$repo/scripts/validate_native_upgrade.py" "$scratch/upgrade.json" --binary "$installed"
)
(
    export XDG_CONFIG_HOME="$scratch/appimage-config" XDG_DATA_HOME="$scratch/appimage-data"
    mkdir -p "$XDG_DATA_HOME" "$XDG_CONFIG_HOME"
    old="$previous/Streamlux-1.1.0-x86_64.AppImage"
    chmod +x "$old"
    "$old" --appimage-extract-and-run --install-desktop
    entry="$XDG_DATA_HOME/applications/dev.streamlux.Streamlux.Portable.desktop"
    grep -F "$old" "$entry"
    "$image" --appimage-extract-and-run --install-desktop
    desktop-file-validate "$entry"
    grep -F "$image" "$entry"
    ! grep -F "$old" "$entry"
    grep -F 'application/x-elgato-streamdeck-profile' "$XDG_DATA_HOME/mime/globs2"
)

if [[ $mode == --package-only ]]; then
    printf '%s\n' 'Package, CLI, legacy workspace upgrade and AppImage registration checks passed. Desktop acceptance receipt not sealed in package-only mode.'
    exit 0
fi

export LIBGL_ALWAYS_SOFTWARE=1
export XDG_CONFIG_HOME="$scratch/gui-config" XDG_DATA_HOME="$scratch/gui-data"
mkdir -p "$XDG_CONFIG_HOME" "$XDG_DATA_HOME"
# An actual mapped window after a background launch proves IPC and the packaged GUI.
export STREAMLUX_NATIVE_TEST_BINARY="$base" STREAMLUX_NATIVE_TEST_DIR="$scratch"
dbus-run-session -- xvfb-run -a bash -ceu '
    binary="$STREAMLUX_NATIVE_TEST_BINARY"
    dir="$STREAMLUX_NATIVE_TEST_DIR"
    "$binary" --preview --background > "$dir/x11.log" 2>&1 & app=$!
    trap '\''kill "$app" 2>/dev/null || true; wait "$app" 2>/dev/null || true'\'' EXIT
    sleep .5
    kill -0 "$app"
    "$binary" --preview --panel
    for _ in {1..100}; do
        if xwininfo -root -tree | grep -q "Streamlux"; then break; fi
        kill -0 "$app"; sleep .1
    done
    xwininfo -root -tree | grep -F "Streamlux"
    "$binary" --preview --mixer
    kill -0 "$app"
'

# Wayland is exercised with a nested headless compositor and actual EGL buffers.
export XDG_RUNTIME_DIR="$scratch/wayland-runtime"
mkdir -m 700 "$XDG_RUNTIME_DIR"
unset DISPLAY
export WAYLAND_DISPLAY=wayland-streamlux-test
renderer=()
if weston --help 2>&1 | grep -q -- '--renderer'; then renderer=(--renderer=gl); else renderer=(--use-gl); fi
weston --backend=headless-backend.so "${renderer[@]}" --socket="$WAYLAND_DISPLAY" --idle-time=0 --width=1280 --height=800 > "$scratch/weston.log" 2>&1 &
weston_pid=$!
trap 'kill "$weston_pid" 2>/dev/null || true; rm -rf -- "$scratch"' EXIT
for _ in {1..100}; do
    [[ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]] && break
    kill -0 "$weston_pid" || { cat "$scratch/weston.log"; exit 1; }; sleep .1
done
[[ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]]
export STREAMLUX_NATIVE_TEST_IMAGE="$image"
dbus-run-session -- bash -ceu '
    dir="$STREAMLUX_NATIVE_TEST_DIR"
    WAYLAND_DEBUG=1 "$STREAMLUX_NATIVE_TEST_IMAGE" --appimage-extract-and-run --preview > "$dir/wayland.log" 2>&1 & app=$!
    trap '\''kill "$app" 2>/dev/null || true; wait "$app" 2>/dev/null || true'\'' EXIT
    for _ in {1..150}; do
        if grep -q "xdg_toplevel.*set_title.*Streamlux" "$dir/wayland.log" && grep -q "xdg_surface.*ack_configure" "$dir/wayland.log" && grep -q "wl_surface.*attach" "$dir/wayland.log"; then exit 0; fi
        kill -0 "$app" || { tail -100 "$dir/wayland.log"; exit 1; }; sleep .1
    done
    tail -100 "$dir/wayland.log"; exit 1
'
kill "$weston_pid" 2>/dev/null || true
wait "$weston_pid" 2>/dev/null || true
python3 - "$assets" "$source_commit" "$tag" <<'PY'
import json,sys
from pathlib import Path
folder,source,tag=sys.argv[1:]
receipt={"source":source,"tag":tag,"packages":["portable","deb","arch","rpm","appimage"],"desktops":["x11","wayland"],"native_payload":True,"arch_upgrade":"1.1.0","appimage_registration_upgrade":"1.1.0","windows_profiles":"native round-trip","physical_hardware":"pending"}
(Path(folder)/"ACCEPTANCE.json").write_text(json.dumps(receipt,indent=2)+"\n")
PY
python3 "$repo/scripts/check_candidate.py" "$assets" "$source_commit" --seal
