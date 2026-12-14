"""Binding identifiers and key states shared with the original layout reader."""

TWITCH_SLOW = "twitch_slow"
TWITCH_SUBSCRIBERS = "twitch_subscribers"
CLASSIC_TWITCH_SLOW = "KAT_TWITCH_SLOW_CHAT"
CLASSIC_TWITCH_SUBSCRIBERS = "KAT_TWITCH_CTRL_SUBSCRIBER_MODE"
CLASSIC_TWITCH_MODES = {
    CLASSIC_TWITCH_SLOW: TWITCH_SLOW,
    CLASSIC_TWITCH_SUBSCRIBERS: TWITCH_SUBSCRIBERS,
}
TWITCH_MODE_STATES = {
    TWITCH_SLOW: ("Slow mode on", "Slow mode off"),
    TWITCH_SUBSCRIBERS: ("Subscriber-only mode on", "Subscriber-only mode off"),
}
