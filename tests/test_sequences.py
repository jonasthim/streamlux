import time
import unittest

from gi.repository import Gio, GLib

from streamlux.model import Binding
from streamlux.sequence import Sequences


class SequenceTests(unittest.TestCase):
    def test_sequence_order_delay_and_failed_step(self):
        actions, reports = [], []

        def dispatch(binding, direction, *, wait, deck, slot):
            actions.append((binding.kind, direction, wait))
            if binding.kind == "command":
                return Gio.Subprocess.new(["/usr/bin/false"], Gio.SubprocessFlags.NONE)
            return None

        runner = Sequences(dispatch, lambda message, error=False: reports.append((message, error)),
                           lambda: None)
        runner.start("macro", Binding("sequence", "Test", steps=[
            Binding("delay", value="5"), Binding("brightness"), Binding("command"),
            Binding("volume")]), -1)
        self.wait_until(lambda: not runner.active)
        self.assertEqual(actions, [("brightness", -1, True), ("command", -1, True)])
        self.assertEqual(reports[-1], ("Test stopped at step 3 (1)", True))

    def test_stop_cancels_pending_delay(self):
        actions, reports = [], []
        runner = Sequences(lambda *args, **kwargs: actions.append(args),
                           lambda message, error=False: reports.append(message), lambda: None)
        runner.start("macro", Binding("sequence", "Test", steps=[
            Binding("delay", value="30000"), Binding("brightness")]), 1)
        self.wait_until(lambda: len(reports) == 2)
        runner.stop()
        self.assertEqual(reports[-1], "Test canceled")
        self.assertFalse(runner.active)
        self.assertFalse(actions)

    def wait_until(self, predicate):
        context = GLib.MainContext.default()
        deadline = time.monotonic() + 2
        while not predicate() and time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            time.sleep(.005)
        self.assertTrue(predicate())
