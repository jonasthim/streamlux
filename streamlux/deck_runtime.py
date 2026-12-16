"""Transient controls and plugin view for a single deck."""

from dataclasses import dataclass, field

from gi.repository import GLib

from .gestures import KeyGestures
from .hardware import Hardware


class FolderReturn:
    def __init__(self):
        self.position = None
        self.generation = object()
        self.source = None

    def cancel(self):
        self.generation = object()
        if self.source is not None:
            GLib.source_remove(self.source)
            self.source = None

    def visit(self, position):
        if self.position != position:
            self.cancel()
            self.position = position

    def after_action(self, delay, available, leave):
        self.cancel()
        if delay is None or delay < 0:
            return None
        generation = self.generation

        def finish():
            self.source = None
            if self.generation is generation and available():
                self.cancel()
                leave()
            return GLib.SOURCE_REMOVE

        def complete():
            if self.generation is generation and self.source is None and available():
                self.source = GLib.timeout_add(delay, finish)

        return complete


@dataclass(eq=False)
class DeckRuntime:
    hardware: Hardware
    key_gestures: KeyGestures
    deck_session: object = None
    deck_context: tuple | None = None
    wake_release: tuple | None = None
    deck_idle_source: int | None = None
    screensaver_source: int | None = None
    screensaver_since: int | None = None
    lock_sleep_session: object = None
    locked_presses: set = field(default_factory=set)
    countdown_presses: dict = field(default_factory=dict)
    dial_route_presses: dict = field(default_factory=dict)
    linked_profile_id: str = ""
    suppressed_focus: object = None
    linked_pages: dict = field(default_factory=dict)
    sdk_profiles: list = field(default_factory=list)
    sdk_pages: dict = field(default_factory=dict)
    sdk_editor_origin: str | None = None
    mixer: object = None
    mixer_dials: object = None
    room_dials: object = None
    room_selections: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)
    claude_dials: object = None
    media_dials: dict = field(default_factory=dict)
    folder_return: FolderReturn = field(default_factory=FolderReturn)
    pinned_folder_origins: dict[tuple[str, str], str] = field(default_factory=dict)
    page_history: dict[str, list[str]] = field(default_factory=dict)
    panel_id: str = ""

    @property
    def sdk_id(self):
        return self.panel_id or (self.hardware.preference.sdk_id if self.hardware.deck else "streamlux-preview")

    def clear_presses(self):
        self.countdown_presses.clear()
        self.dial_route_presses.clear()
