"""Transient controls and plugin view for a single deck."""

from dataclasses import dataclass, field

from .gestures import KeyGestures
from .hardware import Hardware


@dataclass(eq=False)
class DeckRuntime:
    hardware: Hardware
    key_gestures: KeyGestures
    deck_session: object = None
    deck_context: tuple | None = None
    wake_release: tuple | None = None
    deck_idle_source: int | None = None
    countdown_presses: dict = field(default_factory=dict)
    linked_profile_id: str = ""
    suppressed_focus: object = None
    linked_pages: dict = field(default_factory=dict)
    sdk_profiles: list = field(default_factory=list)
    sdk_pages: dict = field(default_factory=dict)
    sdk_editor_origin: str | None = None
    mixer: object = None

    @property
    def sdk_id(self):
        return self.hardware.preference.sdk_id if self.hardware.deck else "streamlux-preview"
