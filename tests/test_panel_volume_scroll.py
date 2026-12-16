import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call

from streamlux.control_panel import ControlPanel
from streamlux.model import Binding, DialStack, Profile


class PanelDialScrollTest(unittest.TestCase):
    def setUp(self):
        self.owner = Mock()
        self.owner.on_panel_input.return_value = True
        self.owner.plugins.is_active_encoder.return_value = False
        self.profile = Profile("Test")
        self.page = self.profile.page
        self.owner.deck_position.return_value = (self.profile, self.page)
        self.owner.deck_controls.side_effect = lambda _view, profile, page: profile.visible_page(page)
        self.panel = SimpleNamespace(view=SimpleNamespace(sdk_id="test-deck"), owner=self.owner)

    def scroll(self, dy, index=1, *, dx=0):
        return ControlPanel.scroll_dial(self.panel, None, dx, dy, index)

    def test_wheel_passes_signed_detents_to_the_regular_dial_input(self):
        self.page.dials["1:cw"] = Binding("volume", value="5")
        self.page.dials["1:ccw"] = Binding(
            "audio_app", value="3", settings={"audio_target": "id:music", "audio_operation": "adjust"})

        self.assertTrue(self.scroll(-2))
        self.assertTrue(self.scroll(3))

        self.assertEqual(self.owner.on_panel_input.call_args_list,
                         [call(self.panel, "dials", 1, "turn", 2), call(self.panel, "dials", 1, "turn", -3)])

    def test_wheel_leaves_other_actions_for_the_panel_scroller(self):
        bindings = [None, Binding("scroll", value="up"), Binding("empty"), Binding("mute"), Binding(
            "audio_device", value="30", settings={"audio_kind": "output", "audio_target": "", "audio_operation": "set"}),
            Binding("audio_app", value="3", settings={"audio_target": "", "audio_operation": "adjust"})]
        for binding in bindings:
            with self.subTest(binding=binding):
                if binding is None:
                    self.page.dials.pop("1:cw", None)
                else:
                    self.page.dials["1:cw"] = binding
                self.assertFalse(self.scroll(-1))
        self.assertFalse(self.scroll(0, dx=1))
        self.owner.on_panel_input.assert_not_called()

    def test_wheel_routes_only_the_unassigned_direction_to_a_pinned_sdk_encoder(self):
        encoder = Binding("plugin", value="test.dial")
        self.profile.pinned.dials["1:press"] = encoder
        self.profile.pinned.dials["1:ccw"] = Binding("empty")
        self.profile.pinned.dials["1:cw"] = Binding("scroll", value="up")
        self.owner.plugins.is_active_encoder.return_value = True

        self.assertTrue(self.scroll(2))
        self.assertFalse(self.scroll(-1))
        self.owner.plugins.is_active_encoder.assert_called_with("1:press", encoder, view="test-deck")
        self.owner.on_panel_input.assert_called_once_with(self.panel, "dials", 1, "turn", -2)

    def test_wheel_is_unhandled_if_the_panel_is_stale_or_locked(self):
        self.page.dials["1:cw"] = Binding("volume", value="5")
        self.owner.on_panel_input.return_value = False
        self.assertFalse(self.scroll(-1))

    def test_single_action_wheel_leaves_scrolling_to_the_panel(self):
        self.page.dial_stacks["1"] = DialStack([{"press": Binding("clock", value="UTC")}], wheel=True)

        self.assertFalse(self.scroll(-1))
        self.assertFalse(self.scroll(1))
        self.owner.on_panel_input.assert_not_called()
