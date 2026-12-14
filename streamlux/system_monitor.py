"""Sample Linux system counters for visible Streamlux keys."""

import re
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from gi.repository import GLib

SYSTEM_CPU = "system_cpu"
SYSTEM_MEMORY = "system_memory"
SYSTEM_NETWORK = "system_network"
SYSTEM_MONITORS = (SYSTEM_CPU, SYSTEM_MEMORY, SYSTEM_NETWORK)
PROC_ROOT = Path("/proc")


def interface_name(value):
    if value and not re.fullmatch(r"[^:/\s\x00-\x1f\x7f]{1,15}", value):
        raise ValueError("Choose a valid Linux network interface")
    return value


def monitor_target(binding):
    if binding and binding.kind in SYSTEM_MONITORS:
        return binding.kind, binding.value if binding.kind == SYSTEM_NETWORK else ""


def cpu_counters(path):
    with path.open(encoding="ascii") as source:
        label, *fields = source.readline().split()
    if label != "cpu" or len(fields) < 4:
        raise ValueError("The kernel CPU counter is unavailable")
    # Guest time is already counted in user and nice. Keep I/O wait separate.
    counters = tuple(map(int, fields[:8]))
    if any(value < 0 for value in counters):
        raise ValueError("The kernel CPU counter is invalid")
    return counters


def cpu_usage(before, after):
    if before is None or len(before) != len(after):
        return None
    deltas = [current - previous for previous, current in zip(before, after)]
    if len(deltas) > 4:
        # Linux can revise its I/O wait counter downwards.
        deltas[4] = max(0, deltas[4])
    total = sum(deltas)
    if total <= 0 or any(delta < 0 for delta in deltas):
        return None
    return round(100 * (total - sum(deltas[3:5])) / total)


def memory_usage(path):
    wanted = {"MemTotal:", "MemAvailable:"}
    values = {}
    with path.open(encoding="ascii") as source:
        for line in source:
            fields = line.split()
            if fields and fields[0] in wanted and len(fields) == 3 and fields[2] == "kB":
                values[fields[0]] = int(fields[1]) * 1024
            if wanted == values.keys():
                break
    total, available = (values.get(key, -1) for key in ("MemTotal:", "MemAvailable:"))
    if total <= 0 or not 0 <= available <= total:
        raise ValueError("The kernel memory counters are unavailable")
    return total - available, total


def network_counters(path):
    counters = {}
    with path.open(encoding="utf-8") as source:
        for line in source:
            name, sep, values = line.rpartition(":")
            if not sep or not (name := name.strip()):
                continue
            fields = values.split()
            if len(fields) < 16:
                raise ValueError("A kernel network counter is unavailable")
            received, sent = int(fields[0]), int(fields[8])
            if min(received, sent) < 0:
                raise ValueError("A kernel network counter is invalid")
            counters[name] = (received, sent)
    return counters


def network_rates(previous, current, seconds, name):
    if previous is None or seconds <= 0:
        return None
    names = {name} if name else current.keys() - {"lo"}
    deltas = []
    for interface in names & previous.keys() & current.keys():
        received, sent = (after - before for before, after in zip(previous[interface], current[interface]))
        if min(received, sent) >= 0:
            deltas.append((received, sent))
    if deltas:
        return tuple(sum(values) / seconds for values in zip(*deltas))


def size_label(value, *, suffix=""):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            number = f"{value:.0f}" if unit == "B" else f"{value:.1f}".removesuffix(".0")
            return f"{number} {unit}{suffix}"
        value /= 1024


@dataclass(frozen=True)
class Reading:
    lines: tuple[str, ...]
    summary: str
    color: str


MEASURING = Reading(("…",), "Measuring", "neutral")
UNAVAILABLE = Reading(("—",), "System counters unavailable", "amber")


class SystemMonitor:
    def __init__(self, changed, *, root=PROC_ROOT, clock=monotonic):
        self.root = root
        self.clock = clock
        self.changed = changed
        self.targets = set()
        self.readings = {}
        self.cpu_sample = None
        self.network_sample = None
        self.source = None

    def watch(self, targets):
        if targets == self.targets:
            return
        self.targets = set(targets)
        self.readings = {key: value for key, value in self.readings.items() if key in targets}
        kinds = {kind for kind, _ in targets}
        if SYSTEM_CPU not in kinds:
            self.cpu_sample = None
        if SYSTEM_NETWORK not in kinds:
            self.network_sample = None
        if targets and self.source is None:
            self.sample()
            self.source = GLib.timeout_add_seconds(1, self.sample)
        elif not targets:
            self.close()

    def sample(self):
        readings = {}
        if (SYSTEM_CPU, "") in self.targets:
            try:
                current = cpu_counters(self.root / "stat")
                percent = cpu_usage(self.cpu_sample, current)
                self.cpu_sample = current
                readings[SYSTEM_CPU, ""] = (MEASURING if percent is None else
                                             Reading((f"{percent}%",), f"CPU usage {percent}%", "mint"))
            except (OSError, ValueError):
                self.cpu_sample = None
                readings[SYSTEM_CPU, ""] = UNAVAILABLE
        if (SYSTEM_MEMORY, "") in self.targets:
            try:
                used, total = memory_usage(self.root / "meminfo")
                percent = round(100 * used / total)
                detail = f"{size_label(used)} used of {size_label(total)}"
                readings[SYSTEM_MEMORY, ""] = Reading((f"{percent}%",), detail, "iris")
            except (OSError, ValueError):
                readings[SYSTEM_MEMORY, ""] = UNAVAILABLE
        networks = [name for kind, name in self.targets if kind == SYSTEM_NETWORK]
        if networks:
            readings.update(self.sample_network(networks))
        if readings != self.readings:
            self.readings = readings
            self.changed()
        return GLib.SOURCE_CONTINUE

    def sample_network(self, networks):
        try:
            current = network_counters(self.root / "net/dev")
        except (OSError, ValueError):
            self.network_sample = None
            return {(SYSTEM_NETWORK, name): UNAVAILABLE for name in networks}
        now = self.clock()
        timestamp, previous = self.network_sample or (now, None)
        self.network_sample = now, current
        readings = {}
        for name in networks:
            if (name and name not in current) or (not name and not (current.keys() - {"lo"})):
                reading = Reading(("—",), f"{name} is unavailable" if name else "No network interfaces", "neutral")
            elif (rates := network_rates(previous, current, now - timestamp, name)) is None:
                reading = MEASURING
            else:
                down, up = (size_label(rate, suffix="/s") for rate in rates)
                caption = name or "All interfaces except loopback"
                reading = Reading((f"↓ {down}", f"↑ {up}"), f"{caption} · Receiving {down} · Sending {up}", "mint")
            readings[SYSTEM_NETWORK, name] = reading
        return readings

    def binding_reading(self, binding):
        if target := monitor_target(binding):
            return self.readings.get(target, MEASURING)

    def interfaces(self):
        try:
            return sorted(network_counters(self.root / "net/dev"))
        except (OSError, ValueError):
            return []

    def close(self):
        if self.source is not None:
            GLib.source_remove(self.source)
            self.source = None
