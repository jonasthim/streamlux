"""Process tracking for launcher keys and SDK application lifecycle events."""

import os
import re
import shutil
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from gi.repository import Gio, GLib

from .action_status import LauncherStatus
from .launcher import desktop_application

# These are different executable names for the same application.
LINUX_ALIASES = {"obs64.exe": "obs"}
WINE_LOADERS = {"wine", "wine64", "wine-preloader", "wine64-preloader"}
APP_UNIT = re.compile(r"(?:^|/)app-(?:flatpak-|gnome-|KDE-)?([^/@-]+)(?:@[^/]+\.service|-\w+\.scope|\.service)(?=/|$)")
SHARED_EXECUTABLE = re.compile(
    r"(?:env|sh|bash|dash|fish|zsh|flatpak|snap|gtk-launch|xdg-open|steam|wine.*"
    r"|python[\d.]*|perl|ruby|node|electron[\d.]*|java|dotnet|gio)"
)


@dataclass(frozen=True)
class MonitoredApplications:
    linux: tuple[str, ...] = ()
    windows: tuple[str, ...] = ()

    @classmethod
    def read(cls, data):
        if not isinstance(data, dict):
            return cls()

        def names(platform):
            entries = data.get(platform)
            if not isinstance(entries, list):
                return ()
            return tuple(dict.fromkeys(
                name for name in entries if isinstance(name, str) and name.strip()
                and len(name) <= 255 and not any(ch in name for ch in "/\\\0")
            ))

        return cls(names("linux"), names("windows"))

    def running(self, native, wine):
        active = set(self.linux).intersection(native)
        if self.windows:
            folded = {name.casefold() for name in native}
            for name in self.windows:
                executable = name.casefold()
                if (executable in wine or executable in folded or executable.removesuffix(".exe") in folded
                        or LINUX_ALIASES.get(executable) in folded):
                    active.add(name)
        return active


@dataclass
class RunningApplications:
    native: set[str] = field(default_factory=set)
    wine: set[str] = field(default_factory=set)
    executables: set[str] = field(default_factory=set)
    desktop_ids: set[str] = field(default_factory=set)


def process_snapshot(directory="/proc", *, launchers=False):
    running = RunningApplications()
    uid = os.geteuid()
    try:
        with os.scandir(directory) as processes:
            for process in processes:
                if not process.name.isdecimal():
                    continue
                try:
                    if process.stat(follow_symlinks=False).st_uid != uid:
                        continue
                except OSError:
                    continue
                if launchers:
                    try:
                        with open(f"{process.path}/cgroup", encoding="utf-8", errors="replace") as entry:
                            cgroups = entry.read(16384)
                        for line in cgroups.splitlines():
                            if match := APP_UNIT.search(line.partition(":/")[2]):
                                # systemd escapes hyphens within the application ID.
                                desktop_id = match[1].replace(r"\x2d", "-")
                                running.desktop_ids.add(f"{desktop_id}.desktop")
                    except OSError:
                        pass
                try:
                    path = os.readlink(f"{process.path}/exe").removesuffix(" (deleted)")
                    executable = os.path.basename(path)
                    if executable in WINE_LOADERS:
                        with open(f"{process.path}/cmdline", "rb") as command:
                            argv0 = os.fsdecode(command.read(4096).partition(b"\0")[0])
                        basename = os.path.basename(argv0.replace("\\", "/")).casefold()
                        if basename.endswith(".exe"):
                            running.wine.add(basename)
                    else:
                        running.native.add(executable)
                        if launchers:
                            running.executables.add(path)
                except OSError:
                    # The process can exit between enumeration and lookup.
                    continue
    except OSError:
        return None
    return running


def launcher_executable(app):
    command = app.get_commandline()
    if not command:
        return ""
    try:
        _, arguments = GLib.shell_parse_argv(command)
    except GLib.Error:
        return ""
    executable = arguments[0]
    if SHARED_EXECUTABLE.fullmatch(os.path.basename(executable)):
        return ""
    path = shutil.which(executable)
    if path:
        resolved = os.path.realpath(path)
        if not SHARED_EXECUTABLE.fullmatch(os.path.basename(resolved)):
            return resolved
    return ""


@dataclass
class Subscription:
    applications: MonitoredApplications
    send: Callable[[dict], None]
    running: set[str] = field(default_factory=set)


class ApplicationMonitor:
    def __init__(self):
        self.subscriptions = {}
        self.launchers = {}
        self.active_launchers = set()
        self.launchers_changed = None
        self.timer = 0

    def subscribe(self, identity, applications, send):
        if applications.linux or applications.windows:
            self.subscriptions[identity] = Subscription(applications, send)
            self.update_timer()

    def unsubscribe(self, identity):
        self.subscriptions.pop(identity, None)
        self.update_timer()

    def watch_launchers(self, identities, changed):
        if identities == self.launchers.keys():
            return
        self.launchers_changed = changed if identities else None
        entries = [app for identity in identities if (app := desktop_application(identity)) is not None]
        executables = {app.get_id(): launcher_executable(app) for app in entries}
        if any(executables.values()):
            owners = Counter(launcher_executable(other) for other in Gio.AppInfo.get_all()
                             if other.get_id() not in executables)
            owners.update(executables.values())
            executables = {identity: path if owners[path] == 1 else "" for identity, path in executables.items()}
        self.launchers = {identity: executables.get(identity, "") for identity in identities}
        self.active_launchers.intersection_update(self.launchers)
        self.update_timer()

    def status(self, application_id):
        if application_id in self.active_launchers:
            return LauncherStatus.RUNNING

    def update_timer(self):
        if self.subscriptions or self.launchers:
            if not self.timer:
                self.timer = GLib.timeout_add(1000, self.poll, priority=GLib.PRIORITY_LOW)
        elif self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0

    def poll(self):
        snapshot = process_snapshot(launchers=bool(self.launchers))
        if snapshot is not None:
            for subscription in tuple(self.subscriptions.values()):
                active = subscription.applications.running(snapshot.native, snapshot.wine)
                for names, event in ((subscription.running - active, "applicationDidTerminate"),
                                     (active - subscription.running, "applicationDidLaunch")):
                    for name in sorted(names):
                        subscription.send({"event": event, "payload": {"application": name}})
                subscription.running = active
            active = {identity for identity, executable in self.launchers.items()
                      if identity in snapshot.desktop_ids or executable in snapshot.executables}
            if self.active_launchers != active:
                self.active_launchers = active
                if self.launchers_changed:
                    self.launchers_changed()
        return GLib.SOURCE_CONTINUE

    def close(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        self.subscriptions.clear()
        self.launchers.clear()
        self.active_launchers.clear()
        self.launchers_changed = None
