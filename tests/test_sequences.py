import time
import unittest
from unittest.mock import patch

from gi.repository import Gio, GLib

from streamlux.model import Binding
from streamlux.sequence import Sequences, random_action_index


class SequenceTests(unittest.TestCase):
    def test_random_draw_omits_only_the_last_completed_choice_when_requested(self):
        binding = Binding("random_action", steps=[Binding("play"), Binding("pause"), Binding("mute")])
        with patch("streamlux.sequence.choice", side_effect=lambda indices: indices[0]) as draw:
            self.assertEqual(random_action_index(binding), 0)
            self.assertEqual(list(draw.call_args.args[0]), [0, 1, 2])
            binding.settings.update(avoid_repeat=True, random_last=0)
            self.assertEqual(random_action_index(binding), 1)
            self.assertEqual(list(draw.call_args.args[0]), [1, 2])
            binding.settings["random_last"] = 20
            self.assertEqual(random_action_index(binding), 0)
            binding.steps = binding.steps[:1]
            binding.settings["random_last"] = 0
            self.assertEqual(random_action_index(binding), 0)

    def test_sequence_order_delay_and_failed_step(self):
        actions, reports, completed = [], [], []

        def dispatch(binding, direction, *, wait, deck, slot):
            actions.append((binding.kind, direction, wait))
            if binding.kind == "command":
                return Gio.Subprocess.new(["/usr/bin/false"], Gio.SubprocessFlags.NONE)
            return None

        runner = Sequences(dispatch, lambda message, error=False: reports.append((message, error)),
                           lambda: None)
        runner.start("macro", Binding("sequence", "Test", steps=[
            Binding("delay", value="5"), Binding("brightness"), Binding("command"),
            Binding("volume")]), -1, on_complete=lambda: completed.append("failed"))
        self.wait_until(lambda: not runner.active)
        self.assertEqual(actions, [("brightness", -1, True), ("command", -1, True)])
        self.assertEqual(reports[-1], ("Test stopped at step 3 (1)", True))
        self.assertEqual(completed, [])
        runner.start("macro", Binding("sequence", "Success", steps=[
            Binding("delay", value="5"), Binding("brightness"),
        ]), 1, on_complete=lambda: completed.append("success"))
        self.wait_until(lambda: not runner.active)
        self.assertEqual(completed, ["success"])

    def test_stop_cancels_pending_delay(self):
        actions, reports, completed = [], [], []
        runner = Sequences(lambda *args, **kwargs: actions.append(args),
                           lambda message, error=False: reports.append(message), lambda: None)
        runner.start("macro", Binding("sequence", "Test", steps=[
            Binding("delay", value="30000"), Binding("brightness")]), 1,
            on_complete=lambda: completed.append("unexpected"))
        self.wait_until(lambda: len(reports) == 2)
        runner.stop()
        self.assertEqual(reports[-1], "Test canceled")
        self.assertFalse(runner.active)
        self.assertFalse(actions)
        self.assertFalse(completed)

    def test_plugin_connection_wait_preserves_order_and_can_be_canceled(self):
        events = []
        plugin = Binding("plugin", value="fixture.step")
        sequence = Binding("sequence", steps=[plugin, Binding("brightness")])

        def wait_for_plugin(binding, _run, retry):
            self.assertIs(binding, plugin)
            events.append("retry" if retry else "connect")
            return retry

        runner = Sequences(lambda binding, *_args, **_kwargs: events.append(binding.kind),
                           lambda *_: None, lambda: None, plugin_step=wait_for_plugin)
        runner.start("macro", sequence, 1)
        self.wait_until(lambda: not runner.active)
        self.assertEqual(events, ["connect", "retry", "brightness"])
        runner.start("macro", sequence, 1)
        self.wait_until(lambda: events[-1] == "connect")
        runner.stop()
        self.assertEqual(events, ["connect", "retry", "brightness", "connect"])
        self.assertFalse(runner.active)

    def wait_until(self, predicate):
        context = GLib.MainContext.default()
        deadline = time.monotonic() + 2
        while not predicate() and time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            time.sleep(.005)
        self.assertTrue(predicate())
