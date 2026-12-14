import tempfile
import unittest
from pathlib import Path

from streamlux.model import Binding
from streamlux.system_monitor import (
    MEASURING,
    SYSTEM_CPU,
    SYSTEM_MEMORY,
    SYSTEM_NETWORK,
    UNAVAILABLE,
    SystemMonitor,
    cpu_counters,
    cpu_usage,
    interface_name,
    monitor_target,
)


class ProcFixture:
    def __init__(self, path):
        self.path = path
        self.time = 10
        (path / "net").mkdir()

    def sample(self, cpu, memory, interfaces, *, elapsed=1):
        self.time += elapsed
        if cpu is not None:
            (self.path / "stat").write_text(f"cpu  {cpu}\ncpu0 {cpu}\n", encoding="ascii")
        if memory is not None:
            (self.path / "meminfo").write_text(
                f"MemTotal: 1048576 kB\nMemFree: 1 kB\nMemAvailable: {memory} kB\n", encoding="ascii")
        if interfaces is not None:
            with (self.path / "net/dev").open("w", encoding="utf-8") as file:
                file.write("Inter-| Receive | Transmit\n face | bytes | bytes\n")
                for name, receive, send in interfaces:
                    file.write(f" {name}: {receive} 0 0 0 0 0 0 0 {send} 0 0 0 0 0 0 0\n")


class SystemMonitorTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.proc = ProcFixture(Path(work.name))
        self.events = []
        self.monitor = SystemMonitor(lambda: self.events.append(dict(self.monitor.readings)),
                                     root=self.proc.path, clock=lambda: self.proc.time)
        self.addCleanup(self.monitor.close)

    def test_cpu_averages_deltas_without_counting_guest_time_twice_and_memory_uses_available(self):
        self.proc.sample("100 10 40 400 30 5 5 10 450 250", 786432, [])
        cpu, ram = Binding(SYSTEM_CPU), Binding(SYSTEM_MEMORY)
        self.monitor.watch({monitor_target(cpu), monitor_target(ram)})
        self.assertEqual(self.monitor.binding_reading(cpu), MEASURING)
        self.assertEqual(self.monitor.binding_reading(ram).lines, ("25%",))
        self.assertEqual(self.monitor.binding_reading(ram).summary, "256 MiB used of 1 GiB")
        self.proc.sample("120 10 50 460 25 5 5 10 950 750", 524288, [])
        self.monitor.sample()
        self.assertEqual(self.monitor.binding_reading(cpu).lines, ("33%",))
        self.assertEqual(self.monitor.binding_reading(ram).lines, ("50%",))
        # A sample after a counter reset starts a new baseline.
        self.proc.sample("1 0 1 5 0 0 0 0 0 0", None, None)
        self.monitor.sample()
        self.assertEqual(self.monitor.binding_reading(cpu), MEASURING)
        self.assertEqual(cpu_usage(cpu_counters(self.proc.path / "stat"), (6, 0, 1, 10, 0, 0, 0, 0)), 50)

    def test_network_handles_independent_receive_send_loopback_new_and_reset_interfaces(self):
        all_links = Binding(SYSTEM_NETWORK)
        ethernet = Binding(SYSTEM_NETWORK, value="eth0")
        wifi = Binding(SYSTEM_NETWORK, value="wlan0")
        self.proc.sample(None, None, [("lo", 0, 0), ("eth0", 10_000, 20_000)])
        self.monitor.watch({monitor_target(binding) for binding in (all_links, ethernet, wifi)})
        self.assertEqual(self.monitor.binding_reading(ethernet), MEASURING)
        self.assertIn("wlan0 is unavailable", self.monitor.binding_reading(wifi).summary)
        self.proc.sample(None, None, [("lo", 3_000_000, 4_000_000), ("eth0", 12_048, 20_512),
                                      ("wlan0", 9_000_000, 8_000_000)], elapsed=2)
        self.monitor.sample()
        self.assertEqual(self.monitor.binding_reading(all_links).lines, ("↓ 1 KiB/s", "↑ 256 B/s"))
        self.assertEqual(self.monitor.binding_reading(ethernet).lines, ("↓ 1 KiB/s", "↑ 256 B/s"))
        self.assertEqual(self.monitor.binding_reading(wifi), MEASURING)
        self.proc.sample(None, None, [("eth0", 2, 1), ("wlan0", 9_000_000, 8_000_000)])
        self.monitor.sample()
        self.assertEqual(self.monitor.binding_reading(all_links).lines, ("↓ 0 B/s", "↑ 0 B/s"))
        self.assertEqual(self.monitor.binding_reading(ethernet), MEASURING)
        self.proc.sample(None, None, [("wlan0", 9_001_024, 8_002_048)])
        self.monitor.sample()
        self.assertEqual(self.monitor.binding_reading(wifi).lines, ("↓ 1 KiB/s", "↑ 2 KiB/s"))
        self.assertEqual(self.monitor.binding_reading(ethernet).lines, ("—",))

    def test_missing_counters_and_hidden_targets_discard_their_previous_values(self):
        cpu = Binding(SYSTEM_CPU)
        self.monitor.watch({monitor_target(cpu)})
        self.assertEqual(self.monitor.binding_reading(cpu), UNAVAILABLE)
        self.proc.sample("1 0 0 1", None, None)
        self.monitor.sample()
        self.proc.sample("3 0 0 5", None, None)
        self.monitor.sample()
        self.assertEqual(self.monitor.binding_reading(cpu).lines, ("33%",))
        self.monitor.watch(set())
        self.assertIsNone(self.monitor.source)
        self.assertIsNone(self.monitor.cpu_sample)
        self.assertFalse(self.monitor.readings)
        self.monitor.watch({monitor_target(cpu)})
        self.assertEqual(self.monitor.binding_reading(cpu), MEASURING)
        for invalid in ("eth:0", "ether net", "../eth0"):
            with self.assertRaises(ValueError):
                interface_name(invalid)
