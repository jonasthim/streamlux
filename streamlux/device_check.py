"""Track the observations made during a guided USB device check."""

from datetime import UTC, datetime

from . import __version__
from .model import Binding, Page

CHECK_MODELS = {"Stream Deck +", "Stream Deck + XL"}
TEST_BRIGHTNESS = 40
INPUT_PROMPTS = {
    "key_press": "Press and release a key.",
    "counterclockwise": "Turn a dial counterclockwise.",
    "clockwise": "Turn a dial clockwise.",
    "dial_press": "Press and release a dial.",
    "touch_tap": "Tap the touch strip once.",
}
PROMPTS = {
    "verify_first_display": "Look for CHECK on the deck keys and touch strip.",
    "unplug": "Unplug the deck and wait for Streamlux to detect it.",
    "reconnect": "Reconnect the same deck to the same USB port.",
    "repaint": "Waiting for the deck to redraw.",
    "verify_reconnected_display": "Look for CHECK on the keys and touch strip again.",
    "restore": "Restoring the profile display and saved brightness.",
    "complete": "Device check complete.",
    "canceled": "Device check canceled.",
}


class DeviceCheck:
    def __init__(self, layout, identity, session):
        self.started = datetime.now(UTC).isoformat()
        self.finished = None
        self.session = session
        self.identity = identity.sdk_id
        self.hardware = {"model": layout.name, "vendor": f"{identity.vendor:04x}", "product": f"{identity.product:04x}"}
        self.phase = "input"
        self.held = set()
        self.observed = {}
        self.reason = ""
        self.page = Page("Device check", keys={
            f"{x},{y}": Binding("paste_text", "CHECK") for y in range(layout.rows) for x in range(layout.columns)
        }, dials={f"{i}:press": Binding("paste_text", "CHECK") for i in range(layout.dials)})

    @property
    def active(self):
        return self.finished is None

    @property
    def confirmable(self):
        return self.phase in {"verify_first_display", "verify_reconnected_display"}

    @property
    def test_pattern(self):
        return self.active and self.phase != "restore"

    @property
    def prompt(self):
        if self.phase == "input":
            return next((prompt for event, prompt in INPUT_PROMPTS.items() if event not in self.observed),
                        "Waiting for the deck to show the test pattern.")
        return self.reason or PROMPTS[self.phase]

    def capture(self, session, group, index, mode, value):
        if self.phase != "input" or session is not self.session:
            return
        if mode == "press" and group in {"keys", "dials"}:
            item = (group, index)
            if value:
                self.held.add(item)
            elif item in self.held:
                self.held.remove(item)
                event = "key_press" if group == "keys" else "dial_press"
                self.observed.setdefault(event, {"control": index + 1})
        elif group == "dials" and mode == "turn" and value:
            event = "clockwise" if value > 0 else "counterclockwise"
            self.observed.setdefault(event, {"dial": index + 1, "ticks": value})
        elif group == "touch" and index == "SHORT":
            self.observed["touch_tap"] = True
        self.check_initial_display()

    def check_initial_display(self):
        if self.observed.get("initial_frame_written") and all(event in self.observed for event in INPUT_PROMPTS):
            self.phase = "verify_first_display"

    def frame_written(self, session, brightness):
        if session is not self.session:
            return
        if self.phase == "input":
            self.observed["initial_frame_written"] = True
            self.check_initial_display()
        elif self.phase == "repaint":
            self.observed["reconnected_frame_written"] = True
            self.phase = "verify_reconnected_display"
        elif self.phase == "restore":
            self.observed["restored_brightness"] = brightness
            self.finish("complete")

    def confirm_display(self):
        if self.phase == "verify_first_display":
            self.observed["initial_display_confirmed"] = True
            self.phase = "unplug"
        elif self.phase == "verify_reconnected_display":
            self.observed["reconnected_display_confirmed"] = True
            self.phase = "restore"

    def observe_connection(self, present, session):
        if not self.active:
            return
        if not present:
            if self.phase == "unplug":
                self.observed["device_disappeared"] = True
                self.phase = "reconnect"
            elif self.phase != "reconnect":
                self.cancel("The deck disconnected before the check reached the reconnect step.")
        elif self.phase == "reconnect" and session is not None and session is not self.session:
            self.session = session
            self.observed["same_device_reopened"] = True
            self.phase = "repaint"
        elif self.phase != "unplug" and session is not None and session is not self.session:
            self.cancel("The USB connection changed. Start a new check to verify the deck.")

    def finish(self, phase):
        self.phase = phase
        self.held.clear()
        self.finished = datetime.now(UTC).isoformat()

    def cancel(self, reason):
        if self.active:
            self.reason = reason
            self.finish("canceled")

    def report(self, desktop):
        return {"format": "streamlux-device-check", "version": 1, "streamlux_version": __version__,
                "desktop": desktop, "hardware": dict(self.hardware), "started": self.started,
                "finished": self.finished, "status": "in_progress" if self.active else self.phase,
                "step": self.phase, "test_brightness": TEST_BRIGHTNESS, "observed": dict(self.observed),
                "reason": self.reason or None}
