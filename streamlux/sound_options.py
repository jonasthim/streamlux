"""Soundboard settings shared by playback, editing, and profile export."""

from dataclasses import dataclass

MODES = ("Overlap", "Play / stop", "Restart", "Loop / stop")
FADES = ("No fade", "Fade in", "Fade out", "Fade in and out")
CHOOSE_SOUND_OUTPUT = "Choose a Linux audio output for this imported sound"


def bounded(settings, key, upper, default):
    value = settings.get(key)
    return value if type(value) is int and 0 <= value <= upper else default


@dataclass(frozen=True)
class SoundOptions:
    mode: int
    volume: float
    fade: int
    seconds: int
    output: str | None
    imported_output: str

    @classmethod
    def from_settings(cls, settings):
        original = settings.get("outputType")
        imported_output = original if isinstance(original, str) and original.strip() else ""
        output = settings.get("output")
        # An empty saved Linux output explicitly selects the system default.
        if not isinstance(output, str):
            output = None if imported_output else ""
        return cls(bounded(settings, "actionType", 3, 1),
                   bounded(settings, "volume", 100, 50) / 100,
                   bounded(settings, "fadeType", 3, 0),
                   max(1, bounded(settings, "fadeLen", 5, 2)),
                   output, imported_output)
