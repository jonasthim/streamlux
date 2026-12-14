"""Classify keypad presses without blocking the GTK event loop."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from gi.repository import GLib

from .actions import hold_to_close
from .model import Binding
from .obs_compat import OBS_OUTPUT_HOLD, OBS_OUTPUT_HOLD_MS, obs_output_hold

DOUBLE_PRESS_MS = 250
HOLD_MS = 550


def _key_actions(binding):
    if binding and binding.kind == "key_gestures":
        return binding.steps
    if binding and binding.kind == "app" and hold_to_close(binding.settings):
        return [binding, Binding(), Binding("close_app", value=binding.value)]
    if binding and obs_output_hold(binding.kind, binding.settings):
        return [Binding(), Binding(), replace(binding, settings={**binding.settings, OBS_OUTPUT_HOLD: False})]
    return None


@dataclass
class Press:
    actions: list
    available: Callable[[], bool] | None = None
    phase: str = "first"
    timer: int | None = None
    folder_exit_ms: int | None = None
    hold_ms: int = HOLD_MS

    def action(self, index):
        action = self.actions[index]
        return action if self.folder_exit_ms is None else replace(action, folder_exit_ms=self.folder_exit_ms)


class KeyGestures:
    def __init__(self, dispatch, *, plugin_event=None, schedule=GLib.timeout_add, remove=GLib.source_remove):
        self.dispatch = dispatch
        self.plugin_event = plugin_event
        self.schedule = schedule
        self.remove = remove
        self.pending = {}

    def event(self, address, binding, down, *, available=None):
        press = self.pending.get(address)
        if down:
            if press is None:
                actions = _key_actions(binding)
                if actions is None:
                    return False
                hold_ms = OBS_OUTPUT_HOLD_MS if obs_output_hold(binding.kind, binding.settings) else HOLD_MS
                press = self.pending[address] = Press(actions, available, folder_exit_ms=binding.folder_exit_ms,
                                                      hold_ms=hold_ms)
            elif press.phase == "between":
                self._clear_timer(press)
                press.phase = "second"
            else:
                return True
            if press.actions[2].kind != "empty":
                press.timer = self.schedule(press.hold_ms, self._timed, address, press, 2)
        elif press and press.phase != "between":
            self._clear_timer(press)
            if press.phase == "held":
                del self.pending[address]
                self.plugin_event(address, 2, press.action(2), "keyUp")
            elif press.phase == "second":
                self._finish(address, press, 1)
            elif press.actions[1].kind != "empty":
                press.phase = "between"
                press.timer = self.schedule(DOUBLE_PRESS_MS, self._timed, address, press, 0)
            else:
                self._finish(address, press, 0)
        return press is not None

    def _timed(self, address, press, index):
        if self.pending.get(address) is press:
            press.timer = None
            if (index == 2 and self.plugin_event and press.actions[index].kind == "plugin"
                    and (press.available is None or press.available())):
                press.phase = "held"
                self.plugin_event(address, index, press.action(index), "keyDown")
            else:
                self._finish(address, press, index)
        return False

    def _finish(self, address, press, index):
        del self.pending[address]
        action = press.action(index)
        if action.kind != "empty" and (press.available is None or press.available()):
            if action.kind == "plugin" and self.plugin_event:
                self.plugin_event(address, index, action, "tap")
            else:
                self.dispatch(action, 1, ("keys", address))

    def _clear_timer(self, press):
        if press.timer is not None:
            self.remove(press.timer)
            press.timer = None

    def cancel(self):
        for address, press in self.pending.items():
            self._clear_timer(press)
            if press.phase == "held":
                self.plugin_event(address, 2, press.action(2), "keyUp", notify=False)
        self.pending.clear()
