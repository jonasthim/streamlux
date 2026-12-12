"""Classify keypad presses without blocking the GTK event loop."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from gi.repository import GLib

DOUBLE_PRESS_MS = 250
HOLD_MS = 550


@dataclass
class Press:
    actions: list
    available: Callable[[], bool] | None = None
    phase: str = "first"
    timer: int | None = None
    folder_exit_ms: int | None = None


class KeyGestures:
    def __init__(self, dispatch, *, schedule=GLib.timeout_add, remove=GLib.source_remove):
        self.dispatch = dispatch
        self.schedule = schedule
        self.remove = remove
        self.pending = {}

    def event(self, address, binding, down, *, available=None):
        press = self.pending.get(address)
        if down:
            if press is None:
                press = self.pending[address] = Press(binding.steps, available, folder_exit_ms=binding.folder_exit_ms)
            elif press.phase == "between":
                self._clear_timer(press)
                press.phase = "second"
            else:
                return
            if press.actions[2].kind != "empty":
                press.timer = self.schedule(HOLD_MS, self._timed, address, press, 2)
        elif press and press.phase != "between":
            self._clear_timer(press)
            if press.phase == "second":
                self._finish(address, press, 1)
            elif press.actions[1].kind != "empty":
                press.phase = "between"
                press.timer = self.schedule(DOUBLE_PRESS_MS, self._timed, address, press, 0)
            else:
                self._finish(address, press, 0)

    def _timed(self, address, press, index):
        if self.pending.get(address) is press:
            press.timer = None
            self._finish(address, press, index)
        return False

    def _finish(self, address, press, index):
        del self.pending[address]
        action = press.actions[index]
        if action.kind != "empty" and (press.available is None or press.available()):
            if press.folder_exit_ms is not None:
                action = replace(action, folder_exit_ms=press.folder_exit_ms)
            self.dispatch(action, 1, ("keys", address))

    def _clear_timer(self, press):
        if press.timer is not None:
            self.remove(press.timer)
            press.timer = None

    def cancel(self):
        for press in self.pending.values():
            self._clear_timer(press)
        self.pending.clear()
