import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call

from streamlux.control_panel import ControlPanel
from streamlux.model import Binding


class PanelVolumeScrollTest(unittest.TestCase):
    def setUp(self):
        self.owner = Mock()
        self.owner.on_panel_input.return_value = True
        self.panel = SimpleNamespace(view=object(), owner=self.owner)

    def test_wheel_passes_signed_detents_to_the_regular_dial_input(self):
        self.owner.deck_dial_binding.side_effect = [Binding("volume", value="5"), Binding(
            "audio_app", value="3", settings={"audio_target": "id:music", "audio_operation": "adjust"})]

        self.assertTrue(ControlPanel.scroll_volume(self.panel, None, 0, -2, 1))
        self.assertTrue(ControlPanel.scroll_volume(self.panel, None, 0, 3, 1))

        self.assertEqual(self.owner.deck_dial_binding.call_args_list,
                         [call(1, "cw", device=self.panel.view), call(1, "ccw", device=self.panel.view)])
        self.assertEqual(self.owner.on_panel_input.call_args_list,
                         [call(self.panel, "dials", 1, "turn", 2), call(self.panel, "dials", 1, "turn", -3)])

    def test_wheel_leaves_non_volume_or_unassigned_turns_for_the_panel_scroller(self):
        bindings = [None, Binding("scroll", value="up"), Binding("empty"), Binding("mute"), Binding(
            "audio_device", value="30", settings={"audio_kind": "output", "audio_target": "", "audio_operation": "set"}),
            Binding("audio_app", value="3", settings={"audio_target": "", "audio_operation": "adjust"})]
        for binding in bindings:
            with self.subTest(binding=binding):
                self.owner.deck_dial_binding.return_value = binding
                self.assertFalse(ControlPanel.scroll_volume(self.panel, None, 0, -1, 0))
        self.assertFalse(ControlPanel.scroll_volume(self.panel, None, 1, 0, 0))
        self.owner.on_panel_input.assert_not_called()

    def test_wheel_is_unhandled_if_the_panel_is_stale_or_locked(self):
        self.owner.deck_dial_binding.return_value = Binding("volume", value="5")
        self.owner.on_panel_input.return_value = False
        self.assertFalse(ControlPanel.scroll_volume(self.panel, None, 0, -1, 1))
