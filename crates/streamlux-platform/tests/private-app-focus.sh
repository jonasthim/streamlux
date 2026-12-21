#!/usr/bin/env bash
set -euo pipefail
# Run this fixture through dbus-run-session to keep the compositor and window activation private.
fixture_dir=$(mktemp -d /tmp/streamlux-app-focus.XXXXXX)
export XDG_RUNTIME_DIR="$fixture_dir/runtime"
export XDG_DATA_HOME="$fixture_dir/data"
export XDG_CONFIG_HOME="$fixture_dir/config"
export XDG_STATE_HOME="$fixture_dir/state"
export WAYLAND_DISPLAY=wayland-streamlux-app-test
export XDG_CURRENT_DESKTOP=KDE XDG_SESSION_TYPE=wayland GDK_BACKEND=wayland GTK_A11Y=none GSK_RENDERER=cairo
mkdir -m 700 -p "$XDG_RUNTIME_DIR" "$XDG_CONFIG_HOME" "$XDG_STATE_HOME" "$XDG_DATA_HOME/applications"
for app in Fixture Other; do
  cat >"$XDG_DATA_HOME/applications/dev.streamlux.$app.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=$app
Exec=/usr/bin/true
DESKTOP
done
QT_QPA_PLATFORM=offscreen kwin_wayland --virtual --socket "$WAYLAND_DISPLAY" --no-lockscreen --no-kactivities --width 1360 --height 880 >"$fixture_dir/kwin.log" 2>&1 &
compositor=$!
window_pid=
cleanup() {
  if [[ -n "$window_pid" ]]; then kill "$window_pid" 2>/dev/null || :; wait "$window_pid" 2>/dev/null || :; fi
  kill "$compositor" 2>/dev/null || :; wait "$compositor" 2>/dev/null || :
  if mountpoint -q "$XDG_RUNTIME_DIR/doc"; then fusermount3 -uz "$XDG_RUNTIME_DIR/doc"; fi
  rm -rf -- "$fixture_dir"
}
trap cleanup EXIT
for _ in {1..100}; do [[ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]] && break; kill -0 "$compositor" 2>/dev/null || { cat "$fixture_dir/kwin.log"; exit 1; }; sleep .05; done
timeout 12 gdbus wait --session org.kde.KWin
dbus-update-activation-environment WAYLAND_DISPLAY XDG_RUNTIME_DIR GDK_BACKEND XDG_CURRENT_DESKTOP
python - "$fixture_dir/windows-ready" >"$fixture_dir/windows.log" 2>&1 <<'PY' &
import gi,sys,pathlib
gi.require_version('Gtk','4.0')
from gi.repository import Gtk,GLib,Gio
apps=[]
windows=[]
for name in ['Fixture','Other']:
    app=Gtk.Application(application_id='dev.streamlux.'+name,flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None); app.hold(); apps.append(app)
    w=Gtk.ApplicationWindow(application=app,title=name,default_width=320,default_height=220)
    w.present(); windows.append(w)
def ready():
    windows[-1].present();pathlib.Path(sys.argv[1]).touch();return False
GLib.timeout_add(700,ready)
GLib.MainLoop().run()
PY
window_pid=$!
for _ in {1..100}; do [[ -f "$fixture_dir/windows-ready" ]] && break; kill -0 "$window_pid" 2>/dev/null || { cat "$fixture_dir/windows.log"; exit 1; }; sleep .05; done
[[ -f "$fixture_dir/windows-ready" ]] || { cat "$fixture_dir/windows.log"; exit 1; }
export STREAMLUX_PRIVATE_APP_FIXTURE=1
if ! cargo test -p streamlux-platform --locked private_kwin_application_windows -- --ignored; then cat "$fixture_dir/kwin.log"; exit 1; fi
