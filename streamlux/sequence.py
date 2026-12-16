"""Execute deck actions in order without blocking the GTK main loop."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from random import choice
from time import monotonic

from gi.repository import Gio, GLib

from .actions import ACTIONS, MEDIA_PLAYER_ACTIONS, TEXT_ACTIONS, focus_existing_window
from .audio_devices import MIXER_ACTIONS, AudioRequest
from .home_assistant import HA_CONTROL_ACTIONS, HomeAssistantAction
from .key_macro import KEY_MACRO
from .media_players import MediaRequest
from .obs import OBS_ACTIONS, ObsRequest
from .portal_keyboard import InputDelivery
from .soundboard import SoundDelivery
from .text_paste import PasteDelivery
from .tipeee import TIPEEE_TRIGGER, TipeeeRequest
from .twitch_chat import TWITCH_CHAT_ACTIONS, TwitchChatRequest
from .window_layout import WindowRequest
from .x_post import X_POST_ACTIONS, X_PUBLISH, XPostRequest

STEP_LIMIT_MS = 30_000
PLUGIN_CONNECT_TIMEOUT = 5
MULTI_ACTION_KINDS = {"sequence", "sequence_switch", "random_action"}
SEQUENCE_KINDS = ("app", "close_app", "window_layout", "command", "hotkey", KEY_MACRO, "paste_text", "type_text", "scroll",
                  "sound", "stop_sound",
                  "url", "file", "tutorial", "delay",
                  *MEDIA_PLAYER_ACTIONS, "mute", "volume", "audio_device", "audio_app", "brightness", "set_brightness",
                  "sleep_deck", "toggle_panel",
                  "page", "next", "previous", "back", "page_history", "page_home", "switch_profile",
                  *OBS_ACTIONS, TIPEEE_TRIGGER, *TWITCH_CHAT_ACTIONS, *X_POST_ACTIONS, *HA_CONTROL_ACTIONS)


def delay_ms(value):
    millis = int(value)
    if not 0 <= millis <= 60_000:
        raise ValueError("A delay must be between 0 and 60000 milliseconds")
    return millis


def random_action_index(binding):
    indices = range(len(binding.steps))
    last = binding.settings.get("random_last")
    if binding.settings.get("avoid_repeat") is True and len(indices) > 1 and type(last) is int:
        return choice([index for index in indices if index != last])
    return choice(indices)


@dataclass
class Run:
    name: str
    steps: list
    direction: int
    deck: bool
    available: Callable[[], bool] | None = None
    on_complete: Callable[[], None] | None = None
    panel: object | None = None
    device: object = None
    position: int = 0
    source: int | None = None
    process: Gio.Subprocess | None = None
    pending: (ObsRequest | TipeeeRequest | TwitchChatRequest | XPostRequest | HomeAssistantAction
              | InputDelivery | PasteDelivery | SoundDelivery | AudioRequest | MediaRequest | WindowRequest | None) = None


class Sequences:
    def __init__(self, dispatch, report, changed, *, plugin_step=None):
        self.dispatch = dispatch
        self.report = report
        self.changed = changed
        self.plugin_step = plugin_step
        self.active = {}

    def start(self, key, binding, direction, *, deck=False, available=None, on_complete=None, panel=None, device=None):
        if key in self.active:
            self.report(f"{self.active[key].name} is already running", True)
            return
        if not binding.steps:
            message = "Add at least one choice" if binding.kind == "random_action" else "Add at least one step"
            self.report(message, True)
            return
        name = binding.title or "Sequence"
        steps = [step if step.kind == "plugin" else deepcopy(step) for step in binding.steps]
        run = Run(name, steps, direction, deck, available, on_complete, panel, device)
        self.active[key] = run
        self.changed()
        self.report(f"{name} started", False)
        run.source = GLib.idle_add(self.advance, key, run)

    def advance(self, key, run):
        if self.active.get(key) is not run:
            return False
        run.source = None
        if run.position == len(run.steps):
            self.finish(key, run, f"{run.name} completed")
            if run.on_complete is not None:
                run.on_complete()
            return False
        if run.available is not None and not run.available():
            source = "the control window closed" if run.panel is not None else "the deck disconnected"
            self.finish(key, run, f"{run.name} canceled because {source}", True)
            return False
        binding = run.steps[run.position]
        run.position += 1
        label = binding.title or ACTIONS.get(binding.kind, (binding.kind,))[0]
        self.report(f"{run.name} · {run.position}/{len(run.steps)} · {label}", False)
        try:
            if binding.kind == "delay":
                run.source = GLib.timeout_add(delay_ms(binding.value), self.advance, key, run)
            elif binding.kind == "plugin" and self.plugin_step is not None:
                self.deliver_plugin(key, run, binding, monotonic() + PLUGIN_CONNECT_TIMEOUT)
            elif binding.kind in SEQUENCE_KINDS:
                wait = (binding.kind in MIXER_ACTIONS
                        or binding.kind in (*OBS_ACTIONS, *TEXT_ACTIONS, TIPEEE_TRIGGER, *TWITCH_CHAT_ACTIONS,
                                            X_PUBLISH, *HA_CONTROL_ACTIONS, "hotkey", KEY_MACRO,
                                            "sound", "window_layout", "close_app")
                        or binding.kind == "app" and focus_existing_window(binding.settings)
                        or binding.settings.get("wait", binding.kind not in {"app", "url", "file"}))
                options = {"wait": wait, "deck": run.deck, "slot": (key, run.position)}
                if run.panel is not None:
                    options["panel"] = run.panel
                if run.device is not None:
                    options["device"] = run.device
                if binding.kind == "switch_profile":
                    options["sequence_key"] = key
                result = self.dispatch(binding, run.direction, **options)
                if isinstance(result, ObsRequest):
                    run.pending = result
                    result.callback = lambda data, error: self.obs_done(key, run, data, error)
                elif isinstance(result, TipeeeRequest):
                    run.pending = result
                    result.callback = lambda target, error: self.tipeee_done(key, run, target, error)
                elif isinstance(result, (TwitchChatRequest, XPostRequest, HomeAssistantAction)):
                    run.pending = result
                    result.callback = lambda message, error: self.service_done(key, run, message, error)
                elif isinstance(result, (InputDelivery, PasteDelivery, SoundDelivery, AudioRequest,
                                         MediaRequest, WindowRequest)):
                    run.pending = result
                    result.callback = lambda error: self.action_done(key, run, error)
                elif result:
                    run.process = result
                    run.process.wait_async(None, self.process_done, (key, run))
                    run.source = GLib.timeout_add(STEP_LIMIT_MS, self.timed_out, key, run)
                else:
                    run.source = GLib.idle_add(self.advance, key, run)
            else:
                raise ValueError(f"{label} is unavailable in this sequence")
        except (OSError, ValueError, GLib.Error) as error:
            self.finish(key, run, f"{run.name} stopped at step {run.position}. {error}", True)
        return False

    def deliver_plugin(self, key, run, binding, deadline, retry=False):
        if self.active.get(key) is not run:
            return False
        run.source = None
        if run.available is not None and not run.available():
            self.finish(key, run, f"{run.name} canceled because its input is no longer available", True)
            return False
        try:
            if self.plugin_step(binding, run, retry):
                run.source = GLib.idle_add(self.advance, key, run)
            elif monotonic() < deadline:
                run.source = GLib.timeout_add(50, self.deliver_plugin, key, run, binding, deadline, True)
            else:
                raise ValueError("The plugin did not connect")
        except (OSError, ValueError, GLib.Error) as error:
            self.finish(key, run, f"{run.name} stopped at step {run.position}. {error}", True)
        return False

    def obs_done(self, key, run, data, error):
        if self.active.get(key) is run and not error and data:
            if path := data.get("savedReplayPath"):
                self.report(f"OBS saved replay to {path}", False)
            elif path := data.get("savedScreenshotPath"):
                self.report(f"OBS saved screenshot to {path}", False)
            elif scene := data.get("sceneName"):
                self.report(f"OBS switched to {scene}", False)
        self.action_done(key, run, error)

    def tipeee_done(self, key, run, target, error):
        if self.active.get(key) is run and not error:
            self.report(f"TipeeeStream trigger sent for {target.name}", False)
        self.action_done(key, run, error)

    def service_done(self, key, run, message, error):
        if self.active.get(key) is run and not error and message:
            self.report(message, False)
        self.action_done(key, run, error)

    def action_done(self, key, run, error):
        if self.active.get(key) is not run:
            return
        run.pending = None
        if error:
            self.finish(key, run, f"{run.name} stopped at step {run.position}. {error}", True)
        else:
            self.advance(key, run)

    def process_done(self, process, result, state):
        process.wait_finish(result)
        key, run = state
        if self.active.get(key) is not run:
            return
        GLib.source_remove(run.source)
        run.source = None
        run.process = None
        if process.get_successful():
            self.advance(key, run)
        else:
            status = process.get_exit_status() if process.get_if_exited() else "terminated"
            self.finish(key, run, f"{run.name} stopped at step {run.position} ({status})", True)

    def timed_out(self, key, run):
        run.source = None
        self.finish(key, run, f"{run.name} timed out at step {run.position}", True)
        return False

    def finish(self, key, run, message, error=False):
        del self.active[key]
        if run.source:
            GLib.source_remove(run.source)
        if run.process:
            run.process.force_exit()
        if run.pending:
            run.pending.cancel()
        self.changed()
        self.report(message, error)

    def stop(self, *, deck_only=False, panel=None, device=None, except_key=None):
        for key, run in list(self.active.items()):
            if (key != except_key and (panel is None or run.panel is panel) and (device is None or run.device is device)
                    and (not deck_only or (run.deck and run.panel is None))):
                self.finish(key, run, f"{run.name} canceled")
