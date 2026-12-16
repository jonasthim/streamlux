"""Key badges for action results and live service state."""

from enum import Enum
from functools import lru_cache

from PIL import Image, ImageDraw


class ActionStatus(Enum):
    OK = "Completed"
    ALERT = "Action failed"


class ObsStatus(Enum):
    ON_AIR = "OBS scene on air"
    OFF_AIR = "OBS scene off air"
    IN_PREVIEW = "OBS scene in Preview"
    OUTSIDE_PREVIEW = "OBS scene outside Preview"
    MUTED = "OBS input muted"
    LIVE = "OBS input unmuted"
    SHOWN = "OBS source visible"
    HIDDEN = "OBS source hidden"
    RECORDING = "OBS recording"
    RECORDING_STOPPED = "OBS recording stopped"
    RECORDING_PAUSED = "OBS recording paused"
    STREAMING = "OBS streaming"
    STREAM_STOPPED = "OBS stream stopped"
    STREAM_RECONNECTING = "OBS stream reconnecting"
    REPLAY_ACTIVE = "OBS replay buffer active"
    REPLAY_STOPPED = "OBS replay buffer stopped"
    STUDIO_MODE_ON = "OBS Studio Mode on"
    STUDIO_MODE_OFF = "OBS Studio Mode off"
    OUTPUT_STARTING = "OBS output starting"
    OUTPUT_STOPPING = "OBS output stopping"
    UNAVAILABLE = "OBS status unavailable"

    @property
    def active(self):
        if self is not ObsStatus.UNAVAILABLE:
            return self in (ObsStatus.ON_AIR, ObsStatus.IN_PREVIEW, ObsStatus.LIVE, ObsStatus.SHOWN,
                            ObsStatus.RECORDING, ObsStatus.RECORDING_PAUSED,
                            ObsStatus.STREAMING, ObsStatus.STREAM_RECONNECTING,
                            ObsStatus.REPLAY_ACTIVE, ObsStatus.STUDIO_MODE_ON, ObsStatus.OUTPUT_STOPPING)


class TwitchStatus(Enum):
    SLOW_ON = "Twitch slow mode on"
    SLOW_OFF = "Twitch slow mode off"
    SUBSCRIBERS_ON = "Twitch subscriber-only mode on"
    SUBSCRIBERS_OFF = "Twitch subscriber-only mode off"
    UNAVAILABLE = "Twitch chat status unavailable"

    @property
    def active(self):
        if self is not TwitchStatus.UNAVAILABLE:
            return self in (TwitchStatus.SLOW_ON, TwitchStatus.SUBSCRIBERS_ON)


class PlaybackStatus(Enum):
    PLAYING = "Media playing"
    PAUSED = "Media paused"
    STOPPED = "Media stopped"
    UNAVAILABLE = "Media action unavailable"

    @property
    def active(self):
        if self is not PlaybackStatus.UNAVAILABLE:
            return self is PlaybackStatus.PLAYING


class LauncherStatus(Enum):
    RUNNING = "Application running"

    @property
    def active(self):
        return True


class RoomStatus(Enum):
    SELECTED = "Room selected"

    @property
    def active(self):
        return True


class MediaControlStatus(Enum):
    MUTED = "Player muted"
    AUDIBLE = "Player volume on"
    SHUFFLE_ON = "Shuffle on"
    SHUFFLE_OFF = "Shuffle off"
    REPEAT_OFF = "Repeat off"
    REPEAT_PLAYLIST = "Repeat playlist"
    REPEAT_TRACK = "Repeat track"

    @property
    def active(self):
        return self in (self.MUTED, self.SHUFFLE_ON, self.REPEAT_PLAYLIST, self.REPEAT_TRACK)


class ClaudeStatus(Enum):
    WAITING = "Claude Code waiting for input"
    WORKING = "Claude Code working"
    IDLE = "Claude Code idle"
    SAVED = "Saved Claude Code session"

    @property
    def active(self):
        return self in (ClaudeStatus.WAITING, ClaudeStatus.WORKING)

    @property
    def color(self):
        return {ClaudeStatus.WAITING: "#efa3d7", ClaudeStatus.WORKING: "#ffc465"}.get(self, "#b2b7c3")


LIVE_STATUSES = (ObsStatus, TwitchStatus, PlaybackStatus, LauncherStatus, RoomStatus, MediaControlStatus, ClaudeStatus)


@lru_cache(maxsize=32)
def status_badge(status, size):
    image = Image.new("RGBA", (64, 64))
    draw = ImageDraw.Draw(image)
    active = status.active if isinstance(status, LIVE_STATUSES) else None
    transitional = status in (ObsStatus.OUTPUT_STARTING, ObsStatus.OUTPUT_STOPPING, ObsStatus.STREAM_RECONNECTING)
    paused = status in (ObsStatus.RECORDING_PAUSED, PlaybackStatus.PAUSED)
    if isinstance(status, ClaudeStatus):
        color = status.color
    elif transitional or paused:
        color = "#ffc465"
    else:
        color = "#82e1be" if active or status is ActionStatus.OK else "#c2c6cd" if active is False else "#ffc465"
    draw.rounded_rectangle((1, 1, 62, 62), radius=16, fill="#131619", outline=color, width=4)
    if paused:
        for x in (21, 35):
            draw.rounded_rectangle((x, 18, x + 7, 45), radius=2, fill=color)
    elif transitional:
        for x in (15, 27, 39):
            draw.ellipse((x, 28, x + 8, 36), fill=color)
    elif active is not None:
        draw.ellipse((18, 18, 45, 45), fill=color if active else None, outline=color, width=5)
    elif status is ActionStatus.OK:
        draw.line(((17, 33), (27, 43), (46, 22)), fill=color, width=7, joint="curve")
    else:
        draw.rounded_rectangle((28, 14, 35, 36), radius=3, fill=color)
        draw.ellipse((28, 42, 35, 49), fill=color)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def paint_status(image, status, *, left=0, right=None):
    if status is None:
        return
    right = image.width if right is None else right
    edge = min(right - left, image.height)
    size = max(1, round(edge * .32))
    margin = max(0, round(edge * .06))
    badge = status_badge(status, size)
    image.paste(badge, (right - margin - size, margin), badge)
