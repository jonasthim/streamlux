from array import array
from dataclasses import dataclass
from math import ceil, sin, tau
from time import CLOCK_BOOTTIME, clock_gettime
from wave import open as open_wave

ELGATO_TIMER = "com.elgato.streamdeck.system.timer"
MAX_SECONDS = 2**31 - 1
ALARM_MODES = ("chime", "none", "custom")


def duration_seconds(value):
    value = value.strip()
    if value.isascii() and value.isdecimal() and len(value) <= 10:
        seconds = int(value)
        if 0 < seconds <= MAX_SECONDS:
            return seconds
    raise ValueError(f"Enter a whole number of seconds from 1 to {MAX_SECONDS}")


def elgato_timer(settings):
    seconds = settings.get("duration")
    if type(seconds) is not int or not 0 < seconds <= MAX_SECONDS:
        return None
    sound = settings.get("sound", "find")
    if sound not in ("connect", "connection_lost", "disconnect", "find", "custom", "none"):
        return None
    alarm = sound if sound in ("custom", "none") else "chime"
    return str(seconds), {**settings, "timer_alarm": alarm}


def alarm_mode(settings):
    mode = settings.get("timer_alarm")
    return mode if mode in ALARM_MODES else "chime"


def elapsed_clock():
    return clock_gettime(CLOCK_BOOTTIME)


@dataclass(frozen=True)
class Reading:
    seconds: int | None
    status: str

    @property
    def text(self):
        if self.seconds is None:
            return "—"
        minutes, seconds = divmod(self.seconds, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"

    def caption(self, binding):
        return {"paused": "Paused", "finished": "Time's up"}.get(self.status, binding.title or "Timer")


def idle_reading(binding):
    try:
        return Reading(duration_seconds(binding.value), "ready")
    except ValueError:
        return Reading(None, "ready")


@dataclass
class Countdown:
    binding: object
    remaining: float
    deadline: float | None = None

    def seconds_left(self, now):
        return self.remaining if self.deadline is None else max(0, self.deadline - now)


class Countdowns:
    def __init__(self, *, clock=elapsed_clock):
        self.clock = clock
        self.items = {}

    def toggle(self, binding):
        now = self.clock()
        identity = id(binding)
        timer = self.items.get(identity)
        if timer is None or timer.seconds_left(now) == 0:
            seconds = duration_seconds(binding.value)
            self.items[identity] = Countdown(binding, seconds, now + seconds)
        elif timer.deadline is None:
            timer.deadline = now + timer.remaining
        else:
            timer.remaining = timer.seconds_left(now)
            timer.deadline = None

    def reset(self, binding):
        self.items.pop(id(binding), None)

    def retain(self, bindings):
        live = {id(binding) for binding in bindings}
        self.items = {identity: timer for identity, timer in self.items.items() if identity in live}

    @property
    def running(self):
        return any(timer.deadline is not None for timer in self.items.values())

    def expire(self):
        now = self.clock()
        result = []
        for timer in self.items.values():
            if timer.deadline is not None and now >= timer.deadline:
                timer.remaining = 0
                timer.deadline = None
                result.append(timer.binding)
        return result

    def frames(self):
        now = self.clock()
        result = {}
        for identity, timer in self.items.items():
            seconds = ceil(timer.seconds_left(now))
            status = "paused" if timer.deadline is None else "running"
            if not seconds:
                status = "finished"
            result[identity] = Reading(seconds, status)
        return result


def write_chime(path):
    rate = 22050
    note_length = rate // 6
    silence = array("h", [0]) * (rate // 30)
    samples = array("h")
    for pitch in (523, 659, 784):
        for sample in range(note_length):
            envelope = min(1.0, sample / 220, (note_length - sample) / 600)
            samples.append(int(11000 * envelope * sin(tau * pitch * sample / rate)))
        samples.extend(silence)
    with open_wave(str(path), "wb") as file:
        file.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        file.writeframes(samples.tobytes())
