"""Track the observations made during a guided USB device check."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from . import __version__
from .layouts import PREVIEW_MODELS
from .model import Binding, Page
from .storage import atomic_file

CHECK_MODELS = {"Stream Deck +": "0084", "Stream Deck + XL": "00c6"}
REPORT_VERSION = 3
MAX_SAVED_REPORT_BYTES = 64 * 1024
INPUT_STEPS = {
    "key_press": ("Key press", "Press and release a key."),
    "counterclockwise": ("Turn counterclockwise", "Turn a dial counterclockwise."),
    "clockwise": ("Turn clockwise", "Turn a dial clockwise."),
    "dial_press": ("Dial press", "Press and release a dial."),
    "touch_tap": ("Touch strip tap", "Tap the touch strip once."),
}
INPUT_PHASES = {"input", "reconnected_input"}
RECONNECTED_PHASES = {"repaint", "verify_reconnected_display", "reconnected_input"}
RESTORE_PHASES = {"restore", "verify_restored_display"}
DISPLAY_CONFIRMATIONS = {
    "verify_first_display": "I see CHECK 1",
    "verify_reconnected_display": "I see CHECK 2",
    "verify_restored_display": "Confirm restored profile",
}
PROMPTS = {
    "verify_first_display": "Look for CHECK 1 on the deck keys and touch strip.",
    "unplug": "Unplug the deck and wait for Streamlux to detect it.",
    "reconnect": "Reconnect the same deck to the same USB port.",
    "repaint": "Waiting for the deck to redraw.",
    "verify_reconnected_display": "Look for CHECK 2 on the deck keys and touch strip.",
    "restore": "Restoring the profile display and saved brightness.",
    "complete": "Device check complete.",
    "canceled": "Device check canceled.",
}
REQUIRED_OBSERVATIONS = {
    "initial_frame_written": "initial test pattern",
    "initial_display_confirmed": "initial display confirmation",
    "device_disappeared": "USB removal",
    "same_device_reopened": "reopening the same deck",
    "reconnected_frame_written": "test pattern after reconnect",
    "reconnected_display_confirmed": "display confirmation after reconnect",
    "restored_display_confirmed": "restored profile display confirmation",
}


def release_source():
    try:
        source = Path(__file__).with_name("source-commit.txt").read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return None
    if not re.fullmatch(r"[a-f0-9]{40}", source):
        raise ValueError("The installed build has invalid source metadata")
    return source


def report_time(value):
    if isinstance(value, str):
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() is not None:
            return instant
    raise ValueError("Expected a timestamp with a time zone")


def test_pattern_brightness(starting):
    return 40 if starting >= 60 else 80


def verify_inputs(events, layout, phase):
    if not isinstance(events, dict):
        raise TypeError(f"{phase} are missing")
    for event, field, limit in (
        ("key_press", "control", layout.rows * layout.columns),
        ("dial_press", "control", layout.dials),
        ("counterclockwise", "dial", layout.dials),
        ("clockwise", "dial", layout.dials),
    ):
        entry = events.get(event)
        position = entry.get(field) if isinstance(entry, dict) else None
        if type(position) is not int or not 1 <= position <= limit:
            raise ValueError(f"{phase} have no valid {event.replace('_', ' ')}")
        if event in {"clockwise", "counterclockwise"}:
            ticks = entry.get("ticks")
            if type(ticks) is not int or ticks * (1 if event == "clockwise" else -1) <= 0:
                raise ValueError(f"{phase} have no valid {event} turn")
    if events.get("touch_tap") is not True:
        raise ValueError(f"{phase} have no touch-strip tap")


def verify_report(report, *, check_release=True):
    if (not isinstance(report, dict) or report.get("format") != "streamlux-device-check"
            or type(report.get("version")) is not int):
        raise ValueError("Expected a Streamlux USB device check report")
    if check_release and report.get("streamlux_version") != __version__:
        raise ValueError(f"Open this report with Streamlux {report.get('streamlux_version', '(version missing)')}")
    version = report.get("streamlux_version")
    if not isinstance(version, str) or not 1 <= len(version) <= 64:
        raise ValueError("The report has no valid Streamlux version")
    if report["version"] != REPORT_VERSION:
        raise ValueError("Unsupported USB device check report version")
    source = release_source() if check_release else None
    if source is not None and report.get("source") != source:
        raise ValueError("This report does not match the installed release source commit")
    if report.get("status") != "complete" or report.get("step") != "complete" or report.get("reason") is not None:
        raise ValueError("The USB device check did not complete")
    try:
        if report_time(report.get("finished")) < report_time(report.get("started")):
            raise ValueError
    except ValueError as error:
        raise ValueError("The report has invalid start or finish times") from error
    if report.get("desktop") not in ("x11", "wayland", "unknown"):
        raise ValueError("The report has an invalid desktop")
    hardware = report.get("hardware")
    model = hardware.get("model") if isinstance(hardware, dict) else None
    if (not isinstance(model, str) or model not in CHECK_MODELS or hardware.get("vendor") != "0fd9"
            or hardware.get("product") != CHECK_MODELS[model]):
        raise ValueError("The report does not identify a supported Stream Deck + or + XL")
    observed = report.get("observed")
    if not isinstance(observed, dict):
        raise TypeError("The report has no USB observations")
    for field, description in REQUIRED_OBSERVATIONS.items():
        if observed.get(field) is not True:
            raise ValueError(f"The report is missing the recorded {description}")
    layout = PREVIEW_MODELS[model]
    verify_inputs(observed, layout, "Inputs before reconnect")
    verify_inputs(observed.get("reconnected_input"), layout, "Inputs after reconnect")
    starting = report.get("starting_brightness")
    restored = observed.get("restored_brightness")
    pattern = report.get("test_brightness")
    if type(starting) is not int or not 0 <= starting <= 100 or type(restored) is not int or restored != starting:
        raise ValueError("The report does not show restoration of the starting brightness")
    if type(pattern) is not int or pattern != test_pattern_brightness(starting):
        raise ValueError("The report does not show the expected change in brightness")
    return model, source


def load_completed_report(path):
    try:
        if not path.is_file():
            return None
        with path.open("rb") as handle:
            data = handle.read(MAX_SAVED_REPORT_BYTES + 1)
        if len(data) > MAX_SAVED_REPORT_BYTES:
            return None
        report = json.loads(data)
        verify_report(report, check_release=False)
    except (OSError, RecursionError, TypeError, ValueError):
        return None
    return report


def write_report(path, report):
    with atomic_file(path, "w") as handle:
        json.dump(report, handle, indent=2)
        handle.write("\n")


def verify_report_file(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    model, source = verify_report(report)
    print(f"Verified the recorded {model} inputs, reconnect, displays, and brightness recovery.")
    print(f"Streamlux {__version__} on {report['desktop']}.")
    if source is not None:
        print(f"Release source {source} matches the report.")


def check_page(layout, title):
    return Page(title, keys={
        f"{x},{y}": Binding("paste_text", title) for y in range(layout.rows) for x in range(layout.columns)
    }, dials={f"{i}:press": Binding("paste_text", title) for i in range(layout.dials)})


def input_result(event, observation):
    if observation is None:
        return ""
    if event == "touch_tap":
        return "Tap received"
    if event == "key_press":
        return f"Key {observation['control']}"
    if event == "dial_press":
        return f"Dial {observation['control']}"
    dial = observation["dial"]
    ticks = abs(observation["ticks"])
    unit = "detent" if ticks == 1 else "detents"
    return f"Dial {dial} · {ticks} {unit}"


class DeviceCheck:
    def __init__(self, layout, identity, session, starting_brightness):
        self.started = datetime.now(UTC).isoformat()
        self.finished = None
        self.session = session
        self.identity = identity.sdk_id
        self.hardware = {"model": layout.name, "vendor": f"{identity.vendor:04x}", "product": f"{identity.product:04x}"}
        self.starting_brightness = starting_brightness
        self.test_brightness = test_pattern_brightness(starting_brightness)
        self.phase = "input"
        self.held = set()
        self.observed = {}
        self.reason = ""
        self.reconnect_detected = False
        self.reopen_error = ""
        self.initial_page = check_page(layout, "CHECK 1")
        self.reconnected_page = check_page(layout, "CHECK 2")

    @property
    def active(self):
        return self.finished is None

    @property
    def confirmable(self):
        return self.phase in DISPLAY_CONFIRMATIONS

    @property
    def confirmation(self):
        return DISPLAY_CONFIRMATIONS.get(self.phase, "")

    @property
    def retryable(self):
        return self.phase == "reconnect" and self.reconnect_detected

    @property
    def test_pattern(self):
        return self.active and self.phase not in RESTORE_PHASES

    @property
    def page(self):
        return self.reconnected_page if self.phase in RECONNECTED_PHASES else self.initial_page

    @property
    def prompt(self):
        if self.phase in INPUT_PHASES:
            observations = self.input_observations
            prompt = next((prompt for event, (_, prompt) in INPUT_STEPS.items() if event not in observations),
                          "Waiting for the deck to show the test pattern.")
            return f"After reconnect · {prompt}" if self.phase == "reconnected_input" else prompt
        if self.phase == "verify_restored_display":
            return f"Check that your profile is back on the keys and touch strip at {self.starting_brightness}% brightness."
        if self.retryable:
            if self.reopen_error:
                return f"Streamlux will retry opening the deck. {self.reopen_error}"
            return "The deck is detected. Waiting for the USB connection to open."
        return self.reason or PROMPTS[self.phase]

    @property
    def input_observations(self):
        return self.observed["reconnected_input"] if self.phase == "reconnected_input" else self.observed

    def input_results(self):
        passes = (self.observed, self.observed.get("reconnected_input", {}))
        return {event: tuple(input_result(event, observations.get(event)) for observations in passes)
                for event in INPUT_STEPS}

    def capture(self, session, group, index, mode, value):
        if self.phase not in INPUT_PHASES or session is not self.session:
            return
        observations = self.input_observations
        if mode == "press" and group in {"keys", "dials"}:
            item = (group, index)
            if value:
                self.held.add(item)
            elif item in self.held:
                self.held.remove(item)
                event = "key_press" if group == "keys" else "dial_press"
                observations.setdefault(event, {"control": index + 1})
        elif group == "dials" and mode == "turn" and value:
            event = "clockwise" if value > 0 else "counterclockwise"
            observations.setdefault(event, {"dial": index + 1, "ticks": value})
        elif group == "touch" and index == "SHORT":
            observations["touch_tap"] = True
        self.advance_input()

    def advance_input(self):
        if not all(event in self.input_observations for event in INPUT_STEPS):
            return
        if self.phase == "reconnected_input":
            self.phase = "restore"
        elif self.observed.get("initial_frame_written"):
            self.phase = "verify_first_display"

    def frame_written(self, session, brightness):
        if session is not self.session:
            return
        if self.phase == "input" and brightness == self.test_brightness:
            self.observed["initial_frame_written"] = True
            self.advance_input()
        elif self.phase == "repaint" and brightness == self.test_brightness:
            self.observed["reconnected_frame_written"] = True
            self.phase = "verify_reconnected_display"
        elif self.phase in RESTORE_PHASES:
            if brightness != self.starting_brightness:
                self.observed["final_brightness"] = brightness
                self.cancel("Saved brightness changed during the check. Run it again to verify brightness recovery.")
                return
            self.observed["restored_brightness"] = brightness
            self.phase = "verify_restored_display"

    def confirm_display(self):
        if self.phase == "verify_first_display":
            self.observed["initial_display_confirmed"] = True
            self.phase = "unplug"
        elif self.phase == "verify_reconnected_display":
            self.observed["reconnected_display_confirmed"] = True
            self.observed["reconnected_input"] = {}
            self.held.clear()
            self.phase = "reconnected_input"
        elif self.phase == "verify_restored_display":
            self.observed["restored_display_confirmed"] = True
            self.finish("complete")

    def observe_connection(self, present, session):
        if not self.active:
            return
        if self.phase == "unplug":
            if not present:
                self.observed["device_disappeared"] = True
                self.phase = "reconnect"
        elif self.phase == "reconnect":
            self.reconnect_detected = present
            if not present:
                self.reopen_error = ""
            elif session is not None and session is not self.session:
                self.session = session
                self.observed["same_device_reopened"] = True
                self.phase = "repaint"
        elif not present or session is None:
            if self.phase in RECONNECTED_PHASES or self.phase in RESTORE_PHASES:
                self.cancel("The deck disconnected again before the check finished.")
            else:
                self.cancel("The deck disconnected before the check reached the reconnect step.")
        elif session is not self.session:
            self.cancel("The USB connection changed. Start a new check to verify the deck.")

    def reopen_failed(self, error):
        if self.phase == "reconnect":
            self.reconnect_detected = True
            self.reopen_error = str(error)

    def finish(self, phase):
        self.phase = phase
        self.held.clear()
        self.finished = datetime.now(UTC).isoformat()

    def cancel(self, reason):
        if self.active:
            self.reason = reason
            self.finish("canceled")

    def report(self, desktop):
        return {"format": "streamlux-device-check", "version": REPORT_VERSION, "streamlux_version": __version__,
                "source": release_source(), "desktop": desktop, "hardware": dict(self.hardware), "started": self.started,
                "finished": self.finished, "status": "in_progress" if self.active else self.phase,
                "step": self.phase, "starting_brightness": self.starting_brightness,
                "test_brightness": self.test_brightness, "observed": dict(self.observed),
                "reason": self.reason or None}
