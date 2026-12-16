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
desktop_id=dev.streamlux.Streamlux
mkdir -p "$scratch"/{portable,deb,arch,rpm,image}
tar -xzf "$assets/streamlux-${tag#v}-linux.tar.gz" -C "$scratch/portable"
ar p "$assets/streamlux_${tag#v}_all.deb" data.tar.gz | tar -xzf - -C "$scratch/deb"
bsdtar -xf "$assets"/*.pkg.tar.zst -C "$scratch/arch"
bsdtar -xf "$assets"/*.rpm -C "$scratch/rpm"
appimage="$assets/Streamlux-${tag#v}-x86_64.AppImage"
(cd "$scratch/image" && "$appimage" --appimage-extract >/dev/null)
[[ $("$appimage" --appimage-extract-and-run --version) == "$expect" ]]
[[ $(<"$scratch/portable/usr/lib/streamlux/streamlux/source-commit.txt") == "$source_commit" ]]
check_no_bytecode() {
    local cache
    cache=$(find "$1/usr/lib/streamlux" \( -name __pycache__ -o -name '*.pyc' -o -name '*.pyo' \) -print -quit)
    if [[ -n $cache ]]; then
        printf 'Unexpected Python bytecode in the application payload: %s\n' "$cache" >&2
        return 1
    fi
}
for name in portable deb arch rpm; do
    verify_root="$scratch/$name"
    [[ $("$verify_root/usr/bin/streamlux" --version) == "$expect" ]]
    check_no_bytecode "$verify_root"
    cmp "$assets/RELEASE_NOTES.md" "$verify_root/usr/share/doc/streamlux/RELEASE_NOTES.md"
    desktop-file-validate "$verify_root/usr/share/applications/dev.streamlux.Streamlux.desktop"
    cmp "$repo/packaging/dev.streamlux.Streamlux.mime.xml" \
        "$verify_root/usr/share/mime/packages/dev.streamlux.Streamlux.mime.xml"
    grep -Eq 'ATTR\{idVendor\}=="0fd9".*\|0086\|.*TAG\+="uaccess"' \
        "$verify_root/usr/lib/udev/rules.d/70-streamlux.rules"
    grep -Eq 'ATTR\{idVendor\}=="1b1c".*ATTR\{idProduct\}=="2b18".*TAG\+="uaccess"' \
        "$verify_root/usr/lib/udev/rules.d/70-streamlux.rules"
    diff -r "$scratch/portable/usr/lib/streamlux" "$verify_root/usr/lib/streamlux"
done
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

recipe="$scratch/aur-recipe"
aur_archive="streamlux-bin-${tag#v}-aur.tar.gz"
grep -Fq "https://github.com/jonasthim/streamlux/releases/download/$tag/$aur_archive" "$assets/RELEASE_NOTES.md"
build_arch_recipe "$recipe" "$assets/$aur_archive" "$assets/"*.pkg.tar.zst
mkdir "$recipe/unpacked"
bsdtar -xf "$recipe/packages/"streamlux-bin-*.pkg.tar.* -C "$recipe/unpacked"
[[ $("$recipe/unpacked/usr/bin/streamlux" --version) == "$expect" ]]
check_no_bytecode "$recipe/unpacked"
diff -r "$scratch/arch/usr" "$recipe/unpacked/usr"

prior_archive=streamlux-bin-1.0.0-rc.12-aur.tar.gz
prior_binary=streamlux-1.0.0rc.12-1-any.pkg.tar.zst
prior_url=https://github.com/jonasthim/streamlux/releases/download/v1.0.0-rc.12
curl -fsSL --retry 2 -o "$scratch/$prior_archive" "$prior_url/$prior_archive"
curl -fsSL --retry 2 -o "$scratch/$prior_binary" "$prior_url/$prior_binary"
printf '%s  %s\n' \
    012161ccb0a4c61c7734dddcfd376aeb2f68b8ccece9a31f122b891c851602bf "$scratch/$prior_archive" \
    67ce634fc301afa8a95d667ff2f4c29b743579883a2862aa3193c212f5471cd2 "$scratch/$prior_binary" | sha256sum --check
prior_recipe="$scratch/aur-rc12"
build_arch_recipe "$prior_recipe" "$scratch/$prior_archive" "$scratch/$prior_binary"

(
    root="$scratch/arch-installed"
    mkdir -p "$root"/{var/lib/pacman,var/cache/pacman/pkg,var/log,etc/pacman.d/hooks,etc/pacman.d/gnupg}
    printf '[options]\nSigLevel = Never\n' > "$scratch/arch-pacman.conf"
    pacman=(fakeroot -- pacman --root "$root" --config "$scratch/arch-pacman.conf"
        --dbpath "$root/var/lib/pacman" --cachedir "$root/var/cache/pacman/pkg"
        --logfile "$root/var/log/pacman.log" --hookdir "$root/etc/pacman.d/hooks"
        --gpgdir "$root/etc/pacman.d/gnupg")
    export XDG_CONFIG_HOME="$scratch/arch-upgrade-config" XDG_DATA_HOME="$scratch/arch-upgrade-data"
    installed="$root/usr/bin/streamlux"
    fixture="$repo/tests/upgrade_acceptance.py"
    receipt="$scratch/arch-upgrade.json"

    "${pacman[@]}" -Udd --noconfirm --noscriptlet "$prior_recipe/packages/"streamlux-bin-*.pkg.tar.*
    [[ $("${pacman[@]}" -Q streamlux-bin) == "streamlux-bin 1.0.0rc.12-1" ]]
    [[ $("$installed" --version) == "Streamlux 1.0.0rc12" ]]
    /usr/bin/python3 -I "$fixture" before "$receipt" --payload "$root/usr/lib/streamlux"

    "${pacman[@]}" -Udd --noconfirm --noscriptlet "$recipe/packages/"streamlux-bin-*.pkg.tar.*
    arch_version=${tag#v}
    [[ $("${pacman[@]}" -Q streamlux-bin) == "streamlux-bin ${arch_version//-/}-1" ]]
    [[ $("${pacman[@]}" -Qoq "$installed") == "streamlux-bin" ]]
    [[ $("$installed" --version) == "$expect" ]]
    desktop-file-validate "$root/usr/share/applications/$desktop_id.desktop"
    cmp "$repo/packaging/$desktop_id.mime.xml" "$root/usr/share/mime/packages/$desktop_id.mime.xml"
    cmp "$repo/packaging/70-streamlux.rules" "$root/usr/lib/udev/rules.d/70-streamlux.rules"
    /usr/bin/python3 -I "$fixture" after "$receipt" --payload "$root/usr/lib/streamlux"
    XDG_DATA_DIRS="$root/usr/share" PATH="$root/usr/bin:$PATH" /usr/bin/python3 - "$root" <<'PY'
import sys
from pathlib import Path

from gi.repository import Gio

root = Path(sys.argv[1])
entry = Gio.DesktopAppInfo.new("dev.streamlux.Streamlux.desktop")
assert entry is not None and entry.get_name() == "Streamlux" and entry.should_show()
assert Path(entry.get_filename()) == root / "usr/share/applications/dev.streamlux.Streamlux.desktop"
assert entry.get_executable() == "streamlux"
assert "application/x-elgato-streamdeck-profile" in entry.get_supported_types()
print("The upgraded Arch package exposes the Streamlux launcher and profile file association.")
PY
)
test -f "$scratch/image/squashfs-root/usr/share/doc/streamlux/APPIMAGE_RUNTIME.json"
cmp "$assets/RELEASE_NOTES.md" "$scratch/image/squashfs-root/usr/share/doc/streamlux/RELEASE_NOTES.md"
[[ $("$scratch/image/squashfs-root/AppRun" --version) == "$expect" ]]
check_no_bytecode "$scratch/image/squashfs-root"
diff -r "$scratch/portable/usr/lib/streamlux" "$scratch/image/squashfs-root/usr/lib/streamlux"
image_copy="$scratch/image/Streamlux QA 50%.AppImage"
cp -- "$appimage" "$image_copy"
for format in portable appimage; do
    data_home="$scratch/$format-desktop"
    if [[ $format == portable ]]; then
        launcher="$scratch/portable/usr/bin/streamlux"
        invoke=("$launcher")
    else
        launcher="$image_copy"
        invoke=("$launcher" --appimage-extract-and-run)
    fi
    XDG_DATA_HOME="$data_home" "${invoke[@]}" --install-desktop
    XDG_DATA_HOME="$data_home" "${invoke[@]}" --install-desktop
    desktop-file-validate "$data_home/applications/dev.streamlux.Streamlux.Portable.desktop"
    diagnostics=$(env -u DISPLAY -u WAYLAND_DISPLAY XDG_DATA_HOME="$data_home" XDG_DATA_DIRS="$scratch/deb/usr/share" \
        PATH="$scratch/deb/usr/bin:$PATH" "${invoke[@]}" --doctor)
    printf '%s\n' "$diagnostics"
    grep -Fqx "$expect" <<< "$diagnostics"
    grep -Fqx "Shell command · $scratch/deb/usr/bin/streamlux" <<< "$diagnostics"
    grep -Fqx "Streamlux menu entry · launches $scratch/deb/usr/bin/streamlux · $scratch/deb/usr/share/applications/$desktop_id.desktop" \
        <<< "$diagnostics"
    grep -Fqx "Streamlux (Portable) menu entry · launches $launcher · $data_home/applications/$desktop_id.Portable.desktop" \
        <<< "$diagnostics"
    XDG_DATA_HOME="$data_home" XDG_DATA_DIRS="$scratch/deb/usr/share" PATH="$scratch/deb/usr/bin:$PATH" \
        /usr/bin/python3 - "$launcher" <<'PY'
import shlex
import sys
from pathlib import Path

from gi.repository import Gio, GLib

info = Gio.DesktopAppInfo.new("dev.streamlux.Streamlux.Portable.desktop")
assert info is not None and info.should_show()
assert info.get_name() == "Streamlux (Portable)"
launcher = sys.argv[1]
command = ["env", "--", launcher.replace("%", "%%")] if "%" in launcher else [launcher]
assert shlex.split(info.get_commandline()) == [*command, "%u"]
assert "x-scheme-handler/streamdeck" in info.get_supported_types()
assert info.get_id() in {app.get_id() for app in Gio.AppInfo.get_all_for_type("x-scheme-handler/streamdeck")}
assert info.get_string("TryExec") == launcher
assert (Path(GLib.get_user_data_dir()) / "icons/hicolor/scalable/apps/dev.streamlux.Streamlux.Portable.svg").is_file()
keyfile = GLib.KeyFile.new()
entry = Path(GLib.get_user_data_dir()) / "applications/dev.streamlux.Streamlux.Portable.desktop"
keyfile.load_from_file(str(entry), GLib.KeyFileFlags.NONE)
assert "Controls" in info.list_actions()
assert shlex.split(keyfile.get_string("Desktop Action Controls", "Exec")) == [*command, "--panel"]
assert shlex.split(keyfile.get_string("Desktop Action Mixer", "Exec")) == [*command, "--mixer"]
native = Gio.DesktopAppInfo.new("dev.streamlux.Streamlux.desktop")
assert native is not None and native.get_commandline() == "streamlux %u"
assert "x-scheme-handler/streamdeck" in native.get_supported_types()
for extension, mime in (
    (".iic", "application/x-elgato-streamdeck-layout"),
    (".streamDeckProfile", "application/x-elgato-streamdeck-profile"),
    (".streamDeckProfilesBackup", "application/x-elgato-streamdeck-profile-backup"),
    (".streamDeckPlugin", "application/x-elgato-streamdeck-plugin"),
    (".streamlux-profiles", "application/x-streamlux-profiles"),
):
    assert mime in native.get_supported_types()
    assert mime in info.get_supported_types()
    assert Gio.content_type_guess("Fixture" + extension, None)[0] == mime
PY
done
python_for_desktop=${STREAMLUX_TEST_PYTHON:-/usr/bin/python3}
acceptance="$repo/tests/desktop_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
device_acceptance="$repo/tests/device_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$device_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$device_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
multideck_acceptance="$repo/tests/multideck_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$multideck_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$multideck_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
pedal_acceptance="$repo/tests/pedal_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$pedal_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$pedal_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
studio_acceptance="$repo/tests/studio_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$studio_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$studio_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
galleon_acceptance="$repo/tests/galleon_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$galleon_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$galleon_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
profile_switch_acceptance="$repo/tests/profile_switch_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$profile_switch_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$profile_switch_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
folder_exit_acceptance="$repo/tests/folder_exit_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$folder_exit_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$folder_exit_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
neo_acceptance="$repo/tests/neo_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$neo_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$neo_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
dial_feedback="$repo/tests/dial_feedback_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$dial_feedback" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$dial_feedback" "$scratch/image/squashfs-root/usr/lib/streamlux" --xl
resources_acceptance="$repo/tests/resources_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$resources_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$resources_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
profiles_acceptance="$repo/tests/bundled_profiles_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$profiles_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$profiles_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
application_monitor="$repo/tests/application_monitor_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$application_monitor" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$application_monitor" "$scratch/image/squashfs-root/usr/lib/streamlux"
focus_acceptance="$repo/tests/focus_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    bash -c '
        openbox --sm-disable >"$1/openbox.log" 2>&1 &
        manager=$!
        trap "kill $manager 2>/dev/null || true" EXIT
        "$2" -I "$3" --payload "$1/deb/usr/lib/streamlux" --desktop x11 --x11-wm
    ' bash "$scratch" "$python_for_desktop" "$focus_acceptance"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    bash -c '
        openbox --sm-disable >"$1/openbox.log" 2>&1 &
        manager=$!
        trap "kill $manager 2>/dev/null || true" EXIT
        "$2" -I "$3" --payload "$1/deb/usr/lib/streamlux" --desktop x11 &&
        "$2" -I "$4" --payload "$1/deb/usr/lib/streamlux" --desktop x11 &&
        "$2" -I "$5" --payload "$1/deb/usr/lib/streamlux" --desktop x11
    ' bash "$scratch" "$python_for_desktop" "$repo/tests/window_layout_acceptance.py" \
        "$repo/tests/panel_acceptance.py" "$repo/tests/close_windows_acceptance.py"
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$repo/tests/panel_acceptance.py" "$scratch/image/squashfs-root/usr/lib/streamlux" --separate-workspace
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$focus_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
dbus-run-session -- env XDG_CURRENT_DESKTOP=GNOME bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$focus_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
xvfb-run -a -s '-screen 0 1360x880x24 -noreset' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    bash -c 'set -e; setxkbmap -layout se; exec "$@"' bash \
    "$python_for_desktop" -I "$repo/tests/paste_acceptance.py" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11 --x11-altgr
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$repo/tests/scroll_acceptance.py" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- xvfb-run -a -s '-screen 0 1360x880x24 -extension GLX -extension DRI3' \
    env STREAMLUX_TEST_NESTED_X11=1 bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
        "$repo/tests/panel_volume_wheel_acceptance.py" "$scratch/image/squashfs-root/usr/lib/streamlux"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$repo/tests/browser_acceptance.py" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$repo/tests/browser_acceptance.py" "$scratch/image/squashfs-root/usr/lib/streamlux"
sdk_links_acceptance="$repo/tests/plugin_links_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$sdk_links_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$sdk_links_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
profile_open_acceptance="$repo/tests/profile_open_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$profile_open_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$profile_open_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux" --portable
workspace_history="$repo/tests/workspace_history_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$workspace_history" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$workspace_history" "$scratch/image/squashfs-root/usr/lib/streamlux"
login_startup="$repo/tests/login_startup_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$login_startup" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$login_startup" "$scratch/image/squashfs-root/usr/lib/streamlux" --appimage "$appimage"
tray_acceptance="$repo/tests/tray_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$tray_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$tray_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
panel_shortcut_acceptance="$repo/tests/panel_shortcut_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$panel_shortcut_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$panel_shortcut_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux" --portable
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$repo/tests/sound_acceptance.py" --payload "$scratch/deb/usr/lib/streamlux"
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$repo/tests/sound_acceptance.py" "$scratch/image/squashfs-root/usr/lib/streamlux"
animation_acceptance="$repo/tests/animation_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$animation_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$animation_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
backup_acceptance="$repo/tests/elgato_backup_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$backup_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$backup_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"
classic_acceptance="$repo/tests/classic_profile_acceptance.py"
xvfb-run -a -s '-screen 0 1360x880x24' dbus-run-session -- env GTK_A11Y=none GSK_RENDERER=cairo \
    "$python_for_desktop" -I "$classic_acceptance" --payload "$scratch/deb/usr/lib/streamlux" --desktop x11
dbus-run-session -- bash "$repo/scripts/wayland_acceptance.sh" "$python_for_desktop" \
    "$classic_acceptance" "$scratch/image/squashfs-root/usr/lib/streamlux"

windows_bundle="streamlux-windows-dial-check-${tag#v}.zip"
grep -Fq "https://github.com/jonasthim/streamlux/releases/download/$tag/$windows_bundle" "$assets/RELEASE_NOTES.md"
windows_profiles="$scratch/windows-dial-check"
mkdir "$windows_profiles"
diff -u <(printf '%s\n' README.md plus-fitted.streamDeckProfile plus-xl-fitted.streamDeckProfile \
    plus-volume-preset.streamDeckProfile plus-xl-volume-preset.streamDeckProfile \
    plus-xl.streamDeckProfile plus.streamDeckProfile | LC_ALL=C sort) \
    <(bsdtar -tf "$assets/$windows_bundle" | LC_ALL=C sort)
bsdtar -xf "$assets/$windows_bundle" -C "$windows_profiles"
diff -u <(printf 'Streamlux %s\nSource commit %s\n\n' "$tag" "$source_commit"; cat "$repo/docs/windows-dial-check.md") \
    "$windows_profiles/README.md"
for model in plus plus-xl; do
    verify=(--verify-windows-dial-check "$model" "$windows_profiles/$model.streamDeckProfile"
        "$windows_profiles/$model-fitted.streamDeckProfile")
    verify_preset=(--verify-windows-volume-check "$model" "$windows_profiles/$model-volume-preset.streamDeckProfile")
    "$scratch/deb/usr/bin/streamlux" "${verify[@]}"
    "$appimage" --appimage-extract-and-run "${verify[@]}"
    "$scratch/deb/usr/bin/streamlux" "${verify_preset[@]}"
    "$appimage" --appimage-extract-and-run "${verify_preset[@]}"
done

python3 - "$assets" "$source_commit" "$tag" <<'PY'
import json
import platform
import sys
from pathlib import Path

output, source, tag = sys.argv[1:]
receipt = {"source": source, "tag": tag, "packages": ["portable", "deb", "arch", "rpm", "appimage"],
           "desktops": ["x11", "wayland"], "platform": platform.platform(),
           "desktop_workflows": ["editing and history", "key and dial routing", "backup and recovery",
                                 "fit profile keys and dials in a Linux copy and route simulated deck input",
                                 "save, use, shrink and reset a custom virtual grid",
                                 "import, edit, undo and export page icons",
                                 "play short animation frames on editor keys, page icons and on-screen controls",
                                 "assign action wheel artwork and render it as the selected dial action changes",
                                 "review Elgato import setup and cancel without adding profiles or staged media",
                                 "jump from profile setup to pins, inactive dial layers, sequence steps and Infobar actions",
                                 "share Streamlux and Elgato actions with export, import, drop and undo",
                                 "review, export and reimport a complete Elgato profile with pages, folders and pins",
                                 "display an imported Elgato World Clock in the native editor",
                                 "report an invalid Elgato page and leave the workspace and saved media untouched",
                                 "recover a Galleon dial with a missing encoder route and verify its re-export",
                                 "review and save an Elgato backup containing selected profiles on different deck models",
                                 "import selected Elgato backup profiles and include linked destinations in one undoable edit",
                                 "preview all 15 positions and retain the first-generation model when exporting an edited profile",
                                 "preserve an unassigned Windows key and recover a missing plugin owner from matching actions in the same archive",
                                 "preserve Windows Close targets, Force quit settings and unassigned Close keys during profile export",
                                 "preserve a modifier-only right Control shortcut through Windows profile export and reimport",
                                 "preserve keypad Enter through Windows profile export and reimport",
                                 "preview, activate, and export the single Nightsword action at its source address",
                                 "review fitted Windows export keys and dials and open the preserved folders",
                                 "review fitted keys and dials moving into an existing folder",
                                 "preserve a relocated pin and a nested folder when Windows Back replaces its opener",
                                 "preview Windows folder Back key placement and preserve the displaced action",
                                 "preview imported Mini and Neo models, restore per-profile preview overrides, and show a virtual Infobar alongside USB controls",
                                 "export linked Streamlux profiles, add them to an existing workspace, run a remapped switch, and undo the import",
                                 "operate an on-screen deck without USB and keep X11 shortcut focus in the target app",
                                 "turn on-screen volume dials with Wayland wheel events and scroll the panel outside those dials",
                                 "toggle the same on-screen controls from a local action, CLI command and simulated USB key",
                                 "run saved on-screen panels with independent profiles, pages, actions, appearance and shortcut commands",
                                 "find a key in a folder and a dial by name and reveal each on its own saved panel",
                                 "search across profiles and open an assigned pin, nested dial step and Infobar in the editor",
                                 "distinguish same-named folders in workspace search and open a hotkey switch state by its shortcut",
                                 "recover a saved panel after deleting its profile through undo, explicit reassignment, or a launch action",
                                 "toggle a named panel from another panel and switch its profile only when opening",
                                 "operate and edit larger profiles while preserving simulated USB mappings",
                                 "open each profile archive type through the desktop launcher, cancel a review, and forward a relative path to the running editor",
                                 "export a workspace with or without history and recover undo and redo with artwork from an earlier edit",
                                 "start from a per-user desktop login entry, keep the editor hidden, reopen the same editor manually, and remove the entry from Settings",
                                 "register the tray icon after host restart, toggle saved panels independently, track open state, and quit from the tray",
                                 "assign independent desktop shortcuts to the default and saved panels, restore them, and remove one without affecting the others",
                                 "resize rendered on-screen keys and hide unassigned slots while keeping pinned keys and action coordinates",
                                 "dismiss on-screen controls after completed sequences, held actions and SDK releases, preserve folder return, and ignore stale completion after reopening",
                                 "dock on-screen controls in the X11 monitor work area, keep their position on reopening, and fall back when a saved display is unavailable",
                                 "summon on-screen controls near opposite X11 corners without taking keyboard focus",
                                 "dismiss on-screen controls after pointer departure, allow quick return, and keep settings and running sequences open",
                                 "hide and reopen", "ordered sequences", "imported page jumps and controls",
                                 "edit and trigger key gestures", "search, save and launch desktop applications",
                                 "record and save modifier-only chords and import legacy keypad Divide",
                                 "alternate keyboard shortcuts on X11 and persist the next state",
                                 "queue keyboard shortcut switches and retry the same state after a failed delivery",
                                 "redraw both shortcut faces on simulated hardware",
                                 "edit and alternate two sequence branches, with state preserved on cancellation",
                                 "edit random choices, run exactly one, and preserve the last successful choice",
                                 "deliver and release shortcut keys on X11", "enforce shortcut permission on Wayland",
                                 "switch linked profiles on X11 and preserve unlinked fallback on Wayland",
                                 "place focused windows on both halves and maximize from X11",
                                 "close the selected application's X11 windows, respect its close veto, and keep another application open",
                                 "tap a reassigned Elgato application key to launch and hold the panel key to close on X11",
                                 "launch an absent app, restore its minimized window before advancing a sequence, and respect the focus override on X11",
                                 "install GNOME integration from the GTK editor",
                                 "paste multiline Unicode and preserve clipboard formats on X11",
                                 "type multiline text and Enter on X11 without changing the clipboard, then continue the sequence",
                                 "skip paste and Enter when X11 focus changes and restore the clipboard",
                                 "wait for a delayed X11 clipboard transfer and skip Enter when the recipient ignores Paste",
                                 "reassign an imported browser, deliver the exact URL in a sequence, and switch to System default",
                                 "render a mouse wheel key, scroll in four directions with a simulated Plus, and clear the held dial state on reconnect",
                                 "cancel delayed deck input and clipboard submission after losing a USB session",
                                 "switch and reconnect simulated USB devices on X11 and Wayland",
                                 "render still images and animated GIFs across the simulated Plus keys and strip, render Neo Info Bar artwork, and consume the wake input",
                                 "edit individual shortcut switch titles and check their size, color, and position in the editor, on-screen panel, and simulated USB images",
                                 "observe isolated logind lock state, cancel queued deck actions, preserve manual sleep, and retain the screensaver after reconnect during lock",
                                 "recall each USB deck's profile, page and brightness after restart, port change and backup restore",
                                 "operate two USB decks concurrently, target SDK profiles per deck and reconnect independently",
                                 "route three Pedal HID inputs beside a visual deck, keep Pedal input active during deck sleep, round-trip a Pedal profile and reconnect independently",
                                 "preserve the Studio profile geometry and route its last key, dials and live volume LEDs over simulated USB reports",
                                 "preserve both Galleon dial slots and their selected route in native shares and Windows profiles, and distinguish tap from hold on X11 and Wayland",
                                 "discover only the Galleon Stream Deck interface, send its USB keepalive, render keys and the upper screen, route signed dial reports, redraw after a keepalive gap, and recover after reconnect",
                                 "render both Galleon dial rings from playback volume and mute, pace feature reports, and restore the rings after host mode recovery and sleep",
                                 "keep the editor responsive while the Galleon settles, defer output until ready, and discard readiness notifications after disconnect",
                                 "restore the default Windows brightness key, round-trip a dedicated brightness dial, and apply normal and held dial adjustments",
                                 "deliver the first SDK tap after registration and cancel queued input on page change, panel hide and deck sleep",
                                 "restart an SDK plugin from Settings while both USB decks retain their sessions and saved action settings",
                                 "confirm or cancel a local SDK plugin update, retain saved bindings, and restore the prior package after failed registration",
                                 "confirm or cancel SDK plugin removal, preserve the saved bindings through reinstall, and keep another plugin connected",
                                 "read SDK messages, startup diagnostics and rotated log files in the plugin Settings log view",
                                 "send SDK title edits to the selected deck while preserving its existing context and held key release",
                                 "edit an SDK key's family, style, underline and outline and report the effective title settings on its existing context",
                                 "switch SDK action states and render separate targeted titles and images on the USB key and software panel",
                                 "release replaced SDK animation frames and restore the last image by deck, state and display target unless the action disables caching",
                                 "toggle two-state SDK keys on USB and software presses and restore their state on page return",
                                 "restore the starting face of an imported two-state SDK action and edit its other face on the existing context",
                                 "create both faces of an SDK key in the editor, share them, and change its starting state",
                                 "edit Sleep targets, wake two simulated decks independently and retain a specific destination across a USB port change",
                                 "edit native profile switches, reassign imported destinations and continue a sequence across a profile switch",
                                 "apply folder exit defaults and overrides per deck after native actions, successful sequences and SDK key release",
                                 "exercise Neo Touch Points, USB Infobar reports, clock, sleep and reconnect with a simulated transport",
                                 "save the Neo Page Indicator and render SDK text, image, progress and gauge feedback on X11 and Wayland",
                                 "retire the Neo SDK context on page changes and reject its late display updates",
                                 "render Plus and Plus XL SDK dial feedback with SVG assets and route live turn, press, touch and sleep reports",
                                 "report the physical dial hold across stack changes and track on-screen turns independently",
                                 "deliver on-screen taps and holds to an SDK encoder with no feedback layout",
                                 "turn a pinned SDK encoder in both directions using mouse wheel input in a native Wayland compositor",
                                 "press and turn an SDK dial on-screen, preserve the hold across a stack layer change, and release a hidden panel without clearing a physical press",
                                 "turn an imported Brightness dial with the mouse wheel, use its one-point held steps, and synchronize the displayed value and USB brightness",
                                 "turn an inverted Action Wheel in both directions with the mouse wheel, preview neighboring actions and click to run the selection",
                                 "show manifest and live SDK dial descriptions in the editor and on-screen controls, then restore defaults and retire stale contexts",
                                 "show temporary SDK results on USB and desktop keys and dial strips, then restore their artwork and retire stale results",
                                 "refresh SDK actions once on system resume, recover USB displays and preserve deck sleep and screen lock",
                                 "open SDK plugin and settings links in the default browser and route active and passive desktop callbacks to their plugin",
                                 "guide a USB device check through simulated input before and after reconnect, display confirmation, and brightness restoration",
                                 "discard queued input across USB check boundaries and restore the profile after cancel or early disconnect",
                                 "report a failed USB check reopen and retry the same deck",
                                 "require fresh USB discovery before each device check display confirmation",
                                 "keep the second deck active and following the foreground app while the checked deck restores its original page",
                                 "write a distinct brightness before and after USB reconnect and restore the saved level",
                                 "wait for confirmation of the restored USB profile display before resuming deck actions",
                                 "keep the last completed USB report through a later cancellation and application restart",
                                 "assign and import keypad plugins on dials, route rotary detents and short taps, and release a held action on page change",
                                 "edit and round-trip Key Logic plugins, route their three input patterns, and balance holds on release, page change and panel close",
                                 "edit and round-trip Multi Action plugin states, dispatch steps across a page change, and run sequence switch and random plugin choices",
                                 "attach plugin files in the editor and exercise SDK set and get, feedback, and restore into a fresh workspace",
                                 "run a profile-only action, preserve its stored title on save, and display the plugin-owned title",
                                 "install bundled SDK profiles, switch to a page, return to the previous deck view, and preserve the editor selection",
                                 "open help from an imported tutorial key while the editor is hidden, then change its topic and run it again",
                                 "notify SDK plugins when declared applications start or their last instance stops",
                                 "blank deck displays and restore brightness on wake without triggering a binding",
                                 "keep USB permission and discovery failures visible through other activity and retry the saved deck",
                                 "persist the deck idle interval and verify sleep while the editor is hidden",
                                 "save and validate fixed brightness and exercise it on simulated keys and dials",
                                 "edit dial stacks, cycle layers, use touch-strip actions and restore a stack from backup",
                                 "open an independent dial trigger directly, preserve keyboard focus, and edit its displayed layer",
                                 "duplicate and swap whole dials and stacks, undo and redo, and preserve pinned positions",
                                 "copy complete dials across pages and profiles, rebase copied folders, and undo the entire paste",
                                 "edit action wheels, select with dials or side taps and run with press or center tap",
                                 "configure world clocks and refresh digital, analog and wheel displays at a minute boundary",
                                 "reassign imported application, folder and sequence file targets",
                                 "pause, resume and reset a countdown and expire in the background",
                                 "record the countdown chime in the isolated PipeWire graph",
                                 "play and record WAV, FLAC, MP3 and M4A on a selected private PipeWire output",
                                 "require a Linux output for an imported named soundboard route and record both explicit choices",
                                 "adjust named outputs and the default microphone in an isolated PipeWire graph",
                                 "preserve a named audio device label through save, reopen, default selection, and temporary unavailability",
                                 "refresh the open audio device picker as devices connect and disconnect while preserving its selection",
                                 "refresh the application picker as playback starts and stops and retain the selected stream group",
                                 "control an application's playback streams together and resolve them after restart",
                                 "mute and unmute a regular application dial from the on-screen strip",
                                 "show external volume and mute changes in the editor, controls, USB key faces and touch strip",
                                 "discover and page through app mixer controls and return to the saved deck profile"],
           "package_checks": ["extract", "compare payload", "verify installed CLI version", "include the Pedal and Galleon USB access rules",
                              "diagnose native and portable menu routes from a terminal without a display",
                              "build the Arch recipe from its pinned binary",
                              "upgrade the installed RC 12 streamlux-bin package and preserve its launcher, file association, and workspace",
                              "restore the installed menu entry on the first native launch after an RC 12 upgrade",
                              "repair an enabled login entry after moving a portable launcher and start the same hidden editor",
                              "deliver AltGr symbols and standard keyboard shortcuts on a Swedish X11 layout",
                              "register portable and AppImage launchers alongside the native desktop entry",
                              "verify the Windows dial check profiles and optional volume presets for Plus and Plus XL through the packaged CLI",
                              "verify saved Plus and Plus XL USB check reports against the exact release source"],
           "physical_events": "outside of hosted desktop tests"}
(Path(output) / "ACCEPTANCE.json").write_text(json.dumps(receipt, indent=2) + "\n")
PY
python3 "$repo/scripts/check_candidate.py" "$assets" "$source_commit" --seal
