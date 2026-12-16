"""Classify keypad presses without blocking the GTK event loop."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from gi.repository import GLib

from .actions import SYSTEM_HOLD_ACTIONS, hold_to_close
from .model import Binding
from .obs_compat import OBS_OUTPUT_HOLD, OBS_OUTPUT_HOLD_MS, obs_output_hold

DOUBLE_PRESS_MS = 250
HOLD_MS = 550
SYSTEM_HOLD_MS = 1600
SYSTEM_HOLD_CONFIRMED = object()
DIAL_HOLD_SETTING = {"audio_app": "mixer_hold_solo", "ha_toggle": "ha_hold_full"}


def has_native_dial_hold(binding):
    return bool(binding and binding.kind in DIAL_HOLD_SETTING
                and binding.settings.get(DIAL_HOLD_SETTING[binding.kind]) is True)


def _key_actions(binding):
    if binding and binding.kind == "ha_room":
        return [binding, Binding(), replace(binding, kind="ha_room_toggle")]
    if binding and binding.kind in SYSTEM_HOLD_ACTIONS:
        return [Binding(), Binding(), replace(binding, settings={"system_hold": SYSTEM_HOLD_CONFIRMED})]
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
    power_started: int | None = None

    def action(self, index):
        action = self.actions[index]
        return action if self.folder_exit_ms is None else replace(action, folder_exit_ms=self.folder_exit_ms)


@dataclass(frozen=True)
class PowerHold:
    percent: int
    armed: bool

    @property
    def label(self):
        return "Release to confirm" if self.armed else "Keep holding"


class KeyGestures:
    def __init__(self, dispatch, *, plugin_event=None, schedule=GLib.timeout_add, remove=GLib.source_remove,
                 clock=GLib.get_monotonic_time, power_changed=None):
        self.dispatch = dispatch
        self.plugin_event = plugin_event
        self.schedule = schedule
        self.remove = remove
        self.clock = clock
        self.power_changed = power_changed
        self.pending = {}

    def power_holds(self):
        readings = {}
        now = self.clock()
        for address, press in self.pending.items():
            if press.power_started is None or (press.available is not None and not press.available()):
                continue
            armed = press.phase == "held"
            elapsed = max(0, now - press.power_started)
            percent = 100 if armed else min(99, elapsed // (press.hold_ms * 10))
            readings[address] = PowerHold(percent, armed)
        return readings

    def notify_power(self, press):
        if press.power_started is not None and self.power_changed is not None:
            self.power_changed()

    def event(self, address, binding, down, *, available=None):
        press = self.pending.get(address)
        if down:
            if press is None:
                actions = _key_actions(binding)
                if actions is None:
                    return False
                hold_ms = SYSTEM_HOLD_MS if binding.kind in SYSTEM_HOLD_ACTIONS else HOLD_MS
                if obs_output_hold(binding.kind, binding.settings):
                    hold_ms = OBS_OUTPUT_HOLD_MS
                press = self.pending[address] = Press(actions, available, folder_exit_ms=binding.folder_exit_ms,
                                                      hold_ms=hold_ms, power_started=(
                                                          self.clock() if binding.kind in SYSTEM_HOLD_ACTIONS else None))
            elif press.phase == "between":
                self._clear_timer(press)
                press.phase = "second"
            else:
                return True
            if press.actions[2].kind != "empty":
                press.timer = self.schedule(press.hold_ms, self._timed, address, press, 2)
            self.notify_power(press)
        elif press and press.phase != "between":
            self._clear_timer(press)
            if press.phase == "held":
                if press.actions[2].kind == "plugin":
                    del self.pending[address]
                    self.plugin_event(address, 2, press.action(2), "keyUp")
                else:
                    self._finish(address, press, 2)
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
            elif index == 2 and press.actions[index].kind in SYSTEM_HOLD_ACTIONS:
                if press.available is None or press.available():
                    press.phase = "held"
                    self.notify_power(press)
                else:
                    self.cancel_key(address)
            else:
                self._finish(address, press, index)
        return False

    def _finish(self, address, press, index):
        del self.pending[address]
        self.notify_power(press)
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

    def cancel_key(self, address):
        if press := self.pending.pop(address, None):
            self._clear_timer(press)
            if press.phase == "held" and press.actions[2].kind == "plugin":
                self.plugin_event(address, 2, press.action(2), "keyUp", notify=False)
            self.notify_power(press)

    def cancel(self):
        for address in tuple(self.pending):
            self.cancel_key(address)
