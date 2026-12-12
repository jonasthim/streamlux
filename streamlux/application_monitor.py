"""Lifecycle events for SDK plugins watching applications in the Linux session."""

import os
from collections.abc import Callable
from dataclasses import dataclass, field

from gi.repository import GLib

# These are different executable names for the same application.
LINUX_ALIASES = {"obs64.exe": "obs"}
WINE_LOADERS = {"wine", "wine64", "wine-preloader", "wine64-preloader"}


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


def process_names(directory="/proc"):
    native, wine = set(), set()
    uid = os.geteuid()
    try:
        with os.scandir(directory) as processes:
            for process in processes:
                if not process.name.isdecimal():
                    continue
                try:
                    if process.stat(follow_symlinks=False).st_uid != uid:
                        continue
                    executable = os.path.basename(os.readlink(f"{process.path}/exe")).removesuffix(" (deleted)")
                    if executable in WINE_LOADERS:
                        with open(f"{process.path}/cmdline", "rb") as command:
                            argv0 = os.fsdecode(command.read(4096).partition(b"\0")[0])
                        basename = os.path.basename(argv0.replace("\\", "/")).casefold()
                        if basename.endswith(".exe"):
                            wine.add(basename)
                    else:
                        native.add(executable)
                except OSError:
                    # The process can exit between enumeration and lookup.
                    continue
    except OSError:
        return None
    return native, wine


@dataclass
class Subscription:
    applications: MonitoredApplications
    send: Callable[[dict], None]
    running: set[str] = field(default_factory=set)


class ApplicationMonitor:
    def __init__(self):
        self.subscriptions = {}
        self.timer = 0

    def subscribe(self, identity, applications, send):
        if applications.linux or applications.windows:
            self.subscriptions[identity] = Subscription(applications, send)
            if not self.timer:
                self.timer = GLib.timeout_add(1000, self.poll, priority=GLib.PRIORITY_LOW)

    def unsubscribe(self, identity):
        self.subscriptions.pop(identity, None)
        if not self.subscriptions:
            self.close()

    def poll(self):
        snapshot = process_names()
        if snapshot is not None:
            for subscription in self.subscriptions.values():
                active = subscription.applications.running(*snapshot)
                for names, event in ((subscription.running - active, "applicationDidTerminate"),
                                     (active - subscription.running, "applicationDidLaunch")):
                    for name in sorted(names):
                        subscription.send({"event": event, "payload": {"application": name}})
                subscription.running = active
        return GLib.SOURCE_CONTINUE

    def close(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        self.subscriptions.clear()
