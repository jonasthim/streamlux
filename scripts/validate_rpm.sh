#!/usr/bin/env bash
set -euo pipefail
packages=("${1:?Pass the candidate directory}"/*.rpm)
[[ ${#packages[@]} == 1 && -f ${packages[0]} ]]
dnf -y --setopt=install_weak_deps=False install "${packages[0]}" xorg-x11-server-Xvfb xorg-x11-xauth dbus-daemon xdotool mesa-dri-drivers mesa-libGL mesa-libEGL
streamlux --version
streamlux --source-commit
[[ ! -e /usr/lib/streamlux/entrypoint.py ]]
scratch=$(mktemp -d)
export XDG_RUNTIME_DIR="$scratch/runtime" XDG_CONFIG_HOME="$scratch/config" XDG_DATA_HOME="$scratch/data"
mkdir -m 700 "$XDG_RUNTIME_DIR" "$XDG_CONFIG_HOME" "$XDG_DATA_HOME"
export LIBGL_ALWAYS_SOFTWARE=1 STREAMLUX_RPM_TEST_DIR="$scratch"
xvfb-run -a dbus-run-session -- bash -ceu '
    streamlux --preview > "$STREAMLUX_RPM_TEST_DIR/streamlux.log" 2>&1 & app=$!
    trap '\''kill "$app" 2>/dev/null || true; wait "$app" 2>/dev/null || true'\'' EXIT
    for _ in {1..100}; do
        if xdotool search --onlyvisible --name "^Streamlux" >/dev/null 2>&1; then
            echo "Fedora installed and displayed the Rust editor"
            exit 0
        fi
        kill -0 "$app" || { cat "$STREAMLUX_RPM_TEST_DIR/streamlux.log"; exit 1; }; sleep .1
    done
    cat "$STREAMLUX_RPM_TEST_DIR/streamlux.log"; exit 1
'
