from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ELGATO_CLOCK = "com.elgato.clocks.action"
ELGATO_WORLD_CLOCK = "com.elgato.worldclock.action"
FORMATS = ("24h", "12h", "analog")
LOCAL = "Local"


def parse_zones(value):
    if not value.strip():
        return (LOCAL,)
    zones = []
    for zone in value.split(","):
        zone = zone.strip()
        if zone.casefold() == "local":
            zone = LOCAL
        if zone != LOCAL:
            try:
                ZoneInfo(zone)
            except (ZoneInfoNotFoundError, ValueError, OSError) as error:
                message = f"Unknown time zone: {zone or '(empty)'}. Use Local or a name like Europe/Stockholm."
                raise ValueError(message) from error
        if zone not in zones:
            zones.append(zone)
    if len(zones) > 64:
        raise ValueError("A clock can use up to 64 time zones")
    return tuple(zones)


def elgato_clock(action, settings):
    if action not in {ELGATO_CLOCK, ELGATO_WORLD_CLOCK}:
        return None
    locations = settings.get("locations")
    if (not isinstance(locations, list)
            or not all(isinstance(zone, str) and "," not in zone for zone in locations)):
        return None
    try:
        zones = parse_zones(", ".join(locations))
    except ValueError:
        return None
    if action == ELGATO_WORLD_CLOCK:
        current = settings.get("$timezone")
        mode = "12h" if settings.get("hour12") is True else "24h"
        return ", ".join(zones), {**settings, "clock_format": mode, "elgato_world_clock": True,
                                 "clock_selected": zones.index(current) if current in zones else 0}
    style = settings.get("clock_style")
    time = settings.get("time", {})
    if not isinstance(style, dict) or not isinstance(time, dict):
        return None
    analog = style.get("id") == "clock" and style.get("template") == "clock_flex"
    mode = "analog" if analog else "12h" if time.get("hour12") is True else "24h"
    return ", ".join(zones), {**settings, "clock_format": mode}


def export_elgato_clock(value, settings):
    zones = parse_zones(value)
    if LOCAL in zones and len(zones) > 1:
        raise ValueError("Share Local by itself or choose named time zones for the Elgato clock")
    mode = clock_format(settings)
    index = selected_zone(settings, zones)
    names = settings.get("customNames")
    aliases = ({zone: names[zone] for zone in zones if isinstance(names.get(zone), str)}
               if isinstance(names, dict) else {})
    if settings.get("elgato_world_clock") is True and mode != "analog":
        source = {key: value for key, value in settings.items()
                  if key not in {"clock_format", "clock_selected", "elgato_world_clock"}}
        return ELGATO_WORLD_CLOCK, {**source, "locations": [] if zones == (LOCAL,) else list(zones),
                                    "$timezone": "" if zones == (LOCAL,) else zones[index],
                                    "hour12": mode == "12h", "customNames": aliases}
    style = ({"id": "clock", "template": "clock_flex", "type": "presets"} if mode == "analog"
             else {"id": "firamono", "template": "clock_font", "type": "fontStyles"})
    return ELGATO_CLOCK, {"clock_style": style, "locations": [] if zones == (LOCAL,) else list(zones[index:] + zones[:index]),
                          "time": {"hour12": mode == "12h"}, "$timezone": "", "customNames": aliases}


def clock_now():
    return datetime.now(UTC)


def clock_format(settings):
    mode = settings.get("clock_format")
    return mode if mode in FORMATS else FORMATS[0]


def show_seconds(binding):
    return binding.kind == "clock" and clock_format(binding.settings) != "analog" and (
        binding.settings.get("clock_seconds") is True
    )


def selected_zone(settings, zones):
    index = settings.get("clock_selected")
    return index if type(index) is int and 0 <= index < len(zones) else 0


@dataclass(frozen=True)
class Reading:
    instant: datetime | None
    text: str
    caption: str
    mode: str


def clock_reading(binding, now=None):
    mode = clock_format(binding.settings)
    try:
        zones = parse_zones(binding.value)
        zone = zones[selected_zone(binding.settings, zones)]
        local = (now or clock_now()).astimezone(None if zone == LOCAL else ZoneInfo(zone))
    except (ValueError, ZoneInfoNotFoundError, OSError):
        return Reading(None, "—", binding.title or "Unknown time zone", mode)
    seconds = f":{local.second:02d}" if show_seconds(binding) else ""
    if mode == "12h":
        hour = local.hour % 12 or 12
        text = f"{hour}:{local.minute:02d}{seconds} {'AM' if local.hour < 12 else 'PM'}"
    else:
        text = f"{local.hour:02d}:{local.minute:02d}{seconds}"
    names = binding.settings.get("customNames")
    alias = names.get(zone) if isinstance(names, dict) else None
    city = alias.strip() if isinstance(alias, str) and alias.strip() else zone.rsplit("/", 1)[-1].replace("_", " ")
    title = binding.title
    caption = f"{title} · {city}" if title and title != city and len(zones) > 1 else title or city
    return Reading(local, text, caption, mode)
