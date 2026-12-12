"""Translate Elgato web targets and validate links before passing them to a browser."""

import re
from urllib.parse import urlsplit

ELGATO_WEBSITE = "com.elgato.streamdeck.system.website"
EDGE_LAUNCHER = "microsoft-edge:"
URI_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")


def website_url(text, *, scheme="https"):
    value = text.strip()
    message = "Enter a website hostname or an HTTP or HTTPS address"
    if not value or "\\" in value or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(message)
    if not URI_SCHEME.match(value):
        try:
            target = urlsplit("//" + value)
        except ValueError as error:
            raise ValueError(message) from error
        hostname = (target.hostname or "").rstrip(".")
        if target.username is not None or not ("." in hostname or ":" in hostname or hostname == "localhost"):
            raise ValueError(message)
        value = f"{scheme}://{value}"
    try:
        target = urlsplit(value)
        # Access the port to validate its range.
        _ = target.port
    except ValueError as error:
        raise ValueError(message) from error
    if target.scheme not in {"http", "https"} or not target.hostname:
        raise ValueError(message)
    return value


def elgato_website(settings):
    if settings.get("openInBrowser", True) is not True:
        return None
    value = settings.get("path", "")
    if not isinstance(value, str):
        return None
    if value.strip().casefold() == EDGE_LAUNCHER and not settings.get("browser"):
        return "app", "", {**settings, "elgato_open": True, "app_name": "Microsoft Edge"}
    try:
        value = website_url(value, scheme="http")
    except ValueError:
        pass
    return "url", value, settings


def browser_target(settings):
    default = None if settings.get("browser") else ""
    target = settings.get("browser_id", default)
    if isinstance(target, str):
        return target
    raise ValueError("Choose a Linux browser or System default for this website")
