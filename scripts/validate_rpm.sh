#!/usr/bin/env bash
set -euo pipefail

packages=("${1:?Pass the candidate directory}"/*.rpm)
[[ ${#packages[@]} == 1 && -f ${packages[0]} ]]
dnf -y --setopt=install_weak_deps=False install "${packages[0]}" xorg-x11-server-Xvfb dbus-daemon xdotool
streamlux --version

scratch=$(mktemp -d)
export XDG_RUNTIME_DIR="$scratch/runtime" XDG_CONFIG_HOME="$scratch/config" XDG_DATA_HOME="$scratch/data"
mkdir -m 700 "$XDG_RUNTIME_DIR" "$XDG_CONFIG_HOME" "$XDG_DATA_HOME"
export DISPLAY=:77 GDK_BACKEND=x11 GTK_A11Y=none GSK_RENDERER=cairo LIBGL_ALWAYS_SOFTWARE=1
export STREAMLUX_RPM_TEST_DIR="$scratch"

Xvfb "$DISPLAY" -screen 0 1280x800x24 -extension GLX -nolisten tcp > "$scratch/xvfb.log" 2>&1 &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
for _ in {1..100}; do
    [[ -S /tmp/.X11-unix/X77 ]] && break
    kill -0 "$server"
    sleep .05
done
[[ -S /tmp/.X11-unix/X77 ]] || { cat "$scratch/xvfb.log"; exit 1; }

dbus-run-session -- bash -ceu '
    scratch="$STREAMLUX_RPM_TEST_DIR"
    streamlux --preview --config "$scratch/workspace.json" > "$scratch/editor.log" 2>&1 &
    editor=$!
    trap "kill $editor 2>/dev/null || true" EXIT
    for _ in {1..150}; do
        if xdotool search --all --onlyvisible --pid "$editor" --name "^Streamlux$" >/dev/null 2>&1; then
            printf "The installed Fedora RPM opened the Streamlux editor.\n"
            exit 0
        fi
        kill -0 "$editor" 2>/dev/null || break
        sleep .1
    done
    cat "$scratch/editor.log"
    exit 1
'
