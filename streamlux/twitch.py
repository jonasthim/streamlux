"""Connect to Twitch Helix and monitor live viewer counts."""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic, time
from urllib.parse import urlencode

import gi

gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup

from .model import atomic_file

TWITCH_VIEWERS = "twitch_viewers"
AUTH_ORIGIN = "https://id.twitch.tv"
API_ORIGIN = "https://api.twitch.tv"
POLL_SECONDS = 30
VALIDATE_SECONDS = 59 * 60
BATCH_SIZE = 100


def channel_login(value):
    login = value.strip().lower()
    if login and not re.fullmatch(r"[a-z0-9_]{1,25}", login):
        raise ValueError("Enter a Twitch channel login")
    return login


def viewer_channel(binding):
    if binding and binding.kind == TWITCH_VIEWERS:
        try:
            return channel_login(binding.value)
        except ValueError:
            pass


def valid_client_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9]{1,128}", value) is not None


def valid_token(value):
    return isinstance(value, str) and 1 <= len(value) <= 4096 and all(33 <= ord(char) <= 126 for char in value)


@dataclass(frozen=True)
class TwitchSession:
    client_id: str
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    account_id: str
    login: str
    expires_at: int
    scopes: tuple[str, ...] = ()

    def __post_init__(self):
        if (not valid_client_id(self.client_id) or not valid_token(self.access_token)
                or not valid_token(self.refresh_token) or not isinstance(self.account_id, str)
                or not re.fullmatch(r"[0-9]{1,32}", self.account_id) or not isinstance(self.login, str) or not self.login
                or self.login != channel_login(self.login) or type(self.expires_at) is not int
                or not isinstance(self.scopes, (tuple, list))
                or any(not isinstance(scope, str) or not re.fullmatch(r"[a-z0-9_:]+", scope)
                       for scope in self.scopes)):
            raise ValueError("Invalid Twitch account settings")
        object.__setattr__(self, "scopes", tuple(self.scopes))

    @classmethod
    def load(cls, path):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        return None if data is None else cls(**data)

    @staticmethod
    def save(path, session):
        with atomic_file(path, "w") as file:
            json.dump(vars(session) if session else None, file)


def viewer_counts(data, requested):
    streams = data.get("data")
    if not isinstance(streams, list):
        raise ValueError("Twitch returned an invalid stream list")
    counts = dict.fromkeys(requested)
    for stream in streams:
        if not isinstance(stream, dict):
            raise ValueError("Twitch returned an invalid stream")
        name, count = stream.get("user_login"), stream.get("viewer_count")
        if not isinstance(name, str) or name.lower() not in counts or type(count) is not int or count < 0:
            raise ValueError("Twitch returned an invalid viewer count")
        counts[name.lower()] = count
    return counts


class TwitchClient:
    def __init__(self):
        self.http = Soup.Session(timeout=12)

    def token(self, client_id, params, cancellable, done):
        body = urlencode({"client_id": client_id, **params}).encode()
        msg = Soup.Message.new("POST", f"{AUTH_ORIGIN}/oauth2/token")
        msg.set_request_body_from_bytes("application/x-www-form-urlencoded", GLib.Bytes.new(body))
        self.request(msg, cancellable, done)

    def validate(self, access_token, cancellable, done):
        msg = Soup.Message.new("GET", f"{AUTH_ORIGIN}/oauth2/validate")
        msg.get_request_headers().append("Authorization", f"OAuth {access_token}")
        self.request(msg, cancellable, done)

    def streams(self, session, logins, cancellable, done):
        self.helix(session, "streams", cancellable, done, params=[("user_login", login) for login in logins])

    def helix(self, session, path, cancellable, done, *, params=(), method="GET", body=None):
        query = f"?{urlencode(params)}" if params else ""
        msg = Soup.Message.new(method, f"{API_ORIGIN}/helix/{path}{query}")
        headers = msg.get_request_headers()
        headers.append("Client-Id", session.client_id)
        headers.append("Authorization", f"Bearer {session.access_token}")
        if body is not None:
            msg.set_request_body_from_bytes("application/json", GLib.Bytes.new(json.dumps(body).encode()))
        self.request(msg, cancellable, done)

    def request(self, msg, cancellable, done):
        msg.add_flags(Soup.MessageFlags.NO_REDIRECT)
        msg.get_request_headers().append("Accept", "application/json")
        self.http.send_and_read_async(msg, GLib.PRIORITY_DEFAULT, cancellable, self.receive, (msg, cancellable, done))

    def receive(self, http, result, context):
        msg, cancellable, done = context
        try:
            body = http.send_and_read_finish(result)
        except GLib.Error:
            if not cancellable.is_cancelled():
                done(None, 0, "Could not connect to Twitch")
            return
        if cancellable.is_cancelled():
            return
        status = int(msg.get_status())
        if status != 200:
            done(None, status, f"Twitch returned HTTP {status}")
            return
        try:
            data = json.loads(body.get_data()) if body.get_size() <= 2 * 1024 * 1024 else None
        except (ValueError, UnicodeError):
            data = None
        done(data, status, None if isinstance(data, dict) else "Twitch returned an invalid response")


def validated_session(client_id, access_token, refresh_token, data):
    expires = data.get("expires_in")
    if data.get("client_id") != client_id or type(expires) is not int or expires <= 0:
        raise ValueError("Twitch could not validate the current account")
    return TwitchSession(client_id, access_token, refresh_token, data.get("user_id"), data.get("login"),
                         int(time()) + expires, data.get("scopes") or ())


@dataclass(frozen=True)
class ViewerReading:
    text: str
    detail: str = ""
    color: str = "iris"


class TwitchMonitor:
    def __init__(self, path, changed):
        self.path = path
        self.changed = changed
        self.client = TwitchClient()
        self.settings_error = ""
        try:
            self.session = TwitchSession.load(path)
        except (OSError, ValueError, TypeError):
            self.session = None
            self.settings_error = "Twitch account settings could not be opened"
        self.channels = set()
        self.counts = {}
        self.error = ""
        self.pending = None
        self.source = None
        self.validated_at = None
        self.account_revision = 0
        self.requested = set()
        self.last_request = 0

    def start(self):
        self.source = GLib.timeout_add_seconds(POLL_SECONDS, self.tick)
        self.refresh()

    def tick(self):
        self.refresh()
        return GLib.SOURCE_CONTINUE

    def watch(self, channels):
        if channels != self.channels:
            self.channels = set(channels)
            if self.source is not None:
                self.refresh()

    def install(self, session):
        TwitchSession.save(self.path, session)
        self.cancel()
        self.session = session
        self.account_revision += 1
        self.settings_error = ""
        self.validated_at = monotonic() if session else None
        self.error = ""
        self.counts = {}
        self.changed()
        self.refresh()

    def reading(self, login):
        if not self.session:
            return ViewerReading("Sign in", "Twitch", "neutral")
        if self.error:
            return ViewerReading("Unavailable", "Twitch", "amber")
        name = login or self.session.login
        if name not in self.counts:
            return ViewerReading("…", name, "neutral")
        count = self.counts[name]
        if count is None:
            return ViewerReading("Offline", name, "neutral")
        return ViewerReading(f"{count:,}", name)

    def binding_reading(self, binding):
        if binding and binding.kind == TWITCH_VIEWERS:
            login = viewer_channel(binding)
            return self.reading(login) if login is not None else ViewerReading("Choose channel", "Twitch", "neutral")

    def refresh(self):
        if self.pending is not None or not self.session:
            return
        due = self.validated_at is None or monotonic() - self.validated_at >= VALIDATE_SECONDS
        if not self.channels and not due:
            return
        self.pending = Gio.Cancellable.new()
        if int(time()) >= self.session.expires_at:
            self.refresh_token()
        elif due:
            self.validate(self.session.access_token, self.session.refresh_token, may_refresh=True)
        else:
            self.fetch_counts(may_refresh=True)

    def manual_refresh(self):
        if not self.session:
            raise ValueError("Connect your Twitch account in Settings")
        if monotonic() - self.last_request >= 2:
            self.refresh()

    def recheck(self):
        self.validated_at = None
        self.refresh()

    def refresh_token(self):
        params = {"grant_type": "refresh_token", "refresh_token": self.session.refresh_token}

        def renewed(data, status, error):
            if status in {400, 401, 403}:
                self.sign_out()
            elif error:
                self.complete(error)
            elif valid_token(data.get("access_token")) and valid_token(data.get("refresh_token")):
                self.validate(data["access_token"], data["refresh_token"], may_refresh=False)
            else:
                self.complete("Twitch returned invalid account credentials")

        self.client.token(self.session.client_id, params, self.pending, renewed)

    def validate(self, access_token, refresh_token, *, may_refresh):
        def verified(data, status, error):
            if status == 401 and may_refresh:
                self.refresh_token()
            elif status in {401, 403}:
                self.sign_out()
            elif error:
                self.complete(error)
            else:
                try:
                    session = validated_session(self.session.client_id, access_token, refresh_token, data)
                    if session.account_id != self.session.account_id:
                        self.sign_out()
                        return
                    TwitchSession.save(self.path, session)
                except (OSError, ValueError, TypeError):
                    self.complete("Could not save the validated Twitch account")
                    return
                self.session = session
                self.validated_at = monotonic()
                self.fetch_counts(may_refresh=may_refresh)

        self.client.validate(access_token, self.pending, verified)

    def fetch_counts(self, *, may_refresh):
        names = sorted({name or self.session.login for name in self.channels})
        self.requested = set(names)
        self.last_request = monotonic()
        counts = {}

        def fetch(start):
            if start == len(names):
                self.counts = counts
                self.complete()
                if {name or self.session.login for name in self.channels} - self.requested:
                    self.refresh()
                return
            batch = names[start:start + BATCH_SIZE]

            def received(data, status, error):
                if status == 401 and may_refresh:
                    self.refresh_token()
                elif status == 401:
                    self.sign_out()
                elif error:
                    self.complete(error)
                else:
                    try:
                        counts.update(viewer_counts(data, batch))
                    except ValueError as invalid:
                        self.complete(str(invalid))
                        return
                    fetch(start + len(batch))

            self.client.streams(self.session, batch, self.pending, received)

        fetch(0)

    def sign_out(self):
        try:
            self.install(None)
        except OSError:
            self.cancel()
            self.session = None
            self.account_revision += 1
            self.counts = {}
            self.settings_error = "Could not clear the local Twitch account settings"
            self.changed()

    def complete(self, error=""):
        self.pending = None
        self.error = error or ""
        if error:
            self.counts = {}
        self.changed()

    def cancel(self):
        if self.pending is not None:
            self.pending.cancel()
            self.pending = None

    def close(self):
        self.cancel()
        if self.source is not None:
            GLib.source_remove(self.source)
            self.source = None
