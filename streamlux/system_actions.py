"""Desktop session actions invoked by native deck controls."""

import os
import shutil

from gi.repository import Gio, Gtk


COMMANDS = {
    "session_lock": ("loginctl", "lock-session"),
    "session_sleep": ("systemctl", "suspend"),
    "session_logout": ("loginctl", "terminate-session", ""),
    "session_restart": ("systemctl", "reboot"),
    "session_shutdown": ("systemctl", "poweroff"),
}


def session_command(kind, desktop, backend):
    if kind != "screen_off":
        return COMMANDS[kind]
    if backend == "x11":
        return "xset", "dpms", "force", "off"
    if "kde" in desktop.casefold().split(":"):
        return "kscreen-doctor", "--dpms", "off"
    raise ValueError("Blank screen is available on X11 and KDE Wayland")


class SessionActions:
    def __init__(self, app, window):
        self.app = app
        self.window = window
        self.inhibitor = 0

    def toggle_awake(self):
        if self.inhibitor:
            self.close()
            return False
        flags = Gtk.ApplicationInhibitFlags.IDLE | Gtk.ApplicationInhibitFlags.SUSPEND
        self.inhibitor = self.app.inhibit(self.window, flags, "Streamlux Keep computer awake action")
        if not self.inhibitor:
            raise ValueError("The desktop did not accept the keep-awake request")
        return True

    def run(self, kind):
        backend = type(self.window.get_display()).__name__.casefold()
        program, *arguments = session_command(kind, os.environ.get("XDG_CURRENT_DESKTOP", ""),
                                             "x11" if "x11" in backend else "wayland")
        if not shutil.which(program):
            raise ValueError(f"Install {program} to use this session action")
        return Gio.Subprocess.new([program, *arguments],
                                  Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE)

    def close(self):
        if self.inhibitor:
            self.app.uninhibit(self.inhibitor)
            self.inhibitor = 0
