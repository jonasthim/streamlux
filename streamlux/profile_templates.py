"""Editable starting layouts for the built-in deck controls."""

from .media_players import MEDIA_DIAL_ROLES
from .model import Binding, Page, Profile


def stream_deck_plus_starter(name):
    profile = Profile(name, preview_model="Stream Deck +")
    home = profile.page
    profile.page_id = home.id
    mixer = Page("Mixer", keys={
        "1,0": Binding("mute", "System mute"),
        "2,0": Binding("audio_output_cycle", "Next output"),
    }, dials={f"{index}:press": Binding("audio_mixer_channel") for index in range(4)})
    media_keys = (
        ("1,0", "media_cover", "Album art"),
        ("2,0", "prev_track", "Previous"),
        ("3,0", "next_track", "Next"),
        ("1,1", "play", "Play / pause"),
        ("2,1", "media_shuffle", "Shuffle"),
        ("3,1", "media_repeat", "Repeat"),
    )
    media = Page(
        "Media",
        keys={address: Binding(kind, title, settings={"media_direct": True}) for address, kind, title in media_keys},
        dials={f"{index}:press": Binding("media_dial", settings={"media_dial_role": role})
               for index, role in enumerate(MEDIA_DIAL_ROLES)},
    )
    rooms = Page("Home Assistant", keys={
        "1,0": Binding("ha_room", "Room controls"),
    }, dials={f"{index}:press": Binding("ha_room_channel") for index in range(4)})
    claude = Page("Claude Code", keys={
        "1,0": Binding("claude_continue", "Continue"),
        "2,0": Binding("claude_usage"),
        "3,0": Binding("claude_rack", "All sessions"),
    }, dials={f"{index}:press": Binding("claude_session_channel") for index in range(4)})
    desktop = Page("Desktop", keys={
        "1,0": Binding("session_lock", "Lock screen"),
        "2,0": Binding("keep_awake", "Keep awake"),
        "3,0": Binding("toggle_panel", "Controls"),
    })
    for address, page in zip(("0,0", "1,0", "2,0", "3,0", "0,1"), (mixer, media, rooms, claude, desktop), strict=True):
        home.keys[address] = Binding("page", "Rooms" if page is rooms else page.name, page.id)
        page.keys["0,0"] = Binding("page", "Home", home.id)
        profile.pages.append(page)
    return profile
