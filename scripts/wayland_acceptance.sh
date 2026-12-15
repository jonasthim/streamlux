#!/usr/bin/env bash
set -euo pipefail
export XDG_RUNTIME_DIR=$(mktemp -d)
chmod 700 "$XDG_RUNTIME_DIR"
export WAYLAND_DISPLAY=wayland-streamlux
export GTK_A11Y=none GDK_BACKEND=wayland GSK_RENDERER=cairo
export QT_QPA_PLATFORM=offscreen
log="$XDG_RUNTIME_DIR/compositor.log"
if [[ ${STREAMLUX_TEST_NESTED_X11:-} == 1 ]]; then
    weston --backend=x11-backend.so --renderer=pixman --shell=kiosk-shell.so --socket="$WAYLAND_DISPLAY" \
        --idle-time=0 --width=1360 --height=880 --log="$log" &
elif command -v weston >/dev/null; then
    weston --backend=headless-backend.so --socket="$WAYLAND_DISPLAY" --idle-time=0 \
        --width=1360 --height=880 --log="$log" &
else
    kwin_wayland --virtual --socket "$WAYLAND_DISPLAY" --no-lockscreen --no-kactivities \
        --width 1360 --height 880 >"$log" 2>&1 &
fi
server=$!
cleanup() {
    kill "$server" 2>/dev/null || true
    wait "$server" 2>/dev/null || true
    if mountpoint -q "$XDG_RUNTIME_DIR/doc"; then
        fusermount3 -uz "$XDG_RUNTIME_DIR/doc"
    fi
    python3 -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$XDG_RUNTIME_DIR"
}
trap cleanup EXIT
for _ in {1..100}; do
    [[ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]] && break
    kill -0 "$server" 2>/dev/null || break
    sleep .05
done
if [[ ! -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]]; then
    cat "$log"
    exit 1
fi
dbus-update-activation-environment WAYLAND_DISPLAY XDG_RUNTIME_DIR GDK_BACKEND
"$1" -I "$2" --payload "$3" --desktop wayland --compact "${@:4}"
