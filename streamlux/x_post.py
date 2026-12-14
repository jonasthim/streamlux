"""Compose an X post in a browser or publish with a connected X account."""

import json
import re
from dataclasses import dataclass, field, replace
from time import time
from urllib.parse import quote, urlencode

from .model import atomic_file
from .oauth_loopback import Gio, GLib, LoopbackLogin, Soup, valid_token

X_COMPOSE = "x_compose"
X_PUBLISH = "x_publish"
X_POST_ACTIONS = (X_COMPOSE, X_PUBLISH)
X_ACCOUNT = "x_account_id"
API_ORIGIN = "https://api.x.com"
AUTHORIZE_URL = "https://x.com/i/oauth2/authorize"
COMPOSE_URL = "https://x.com/intent/tweet"
CALLBACK_PORT = 17564
CALLBACK_PATH = "/x/callback"
REDIRECT_URI = f"http://localhost:{CALLBACK_PORT}{CALLBACK_PATH}"
SCOPES = ("tweet.read", "tweet.write", "users.read", "offline.access")


def valid_client_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_=-]{1,256}", value) is not None


def valid_account_id(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9]{1,32}", value) is not None


def post_text(value):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("Enter text for the X post")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError as error:
        raise ValueError("The X post contains invalid text") from error
    if size > 100_000:
        raise ValueError("The post is too long for X")
    return value


def compose_url(value):
    url = f"{COMPOSE_URL}?{urlencode({'text': post_text(value)}, quote_via=quote)}"
    if len(url) > 8192:
        raise ValueError("This draft is too long to pass to the browser. Shorten it or edit it directly in X.")
    return url


@dataclass(frozen=True)
class XSession:
    client_id: str
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    account_id: str
    username: str
    expires_at: int

    def __post_init__(self):
        if (not valid_client_id(self.client_id) or not valid_token(self.access_token)
                or not valid_token(self.refresh_token) or not valid_account_id(self.account_id)
                or not isinstance(self.username, str) or re.fullmatch(r"[a-zA-Z0-9_]{1,50}", self.username) is None
                or type(self.expires_at) is not int):
            raise ValueError("X returned invalid account credentials")


def grant(data, previous=None):
    scope = data.get("scope", " ".join(SCOPES))
    if not isinstance(scope, str) or not set(SCOPES).issubset(scope.split()):
        raise ValueError("X did not grant the permissions required to publish posts")
    access = data.get("access_token")
    refresh = data.get("refresh_token", previous)
    expires = data.get("expires_in")
    if (str(data.get("token_type", "")).lower() != "bearer" or not valid_token(access)
            or not valid_token(refresh) or type(expires) is not int or expires <= 0):
        raise ValueError("X returned invalid account credentials")
    return {"access_token": access, "refresh_token": refresh, "expires_at": int(time()) + expires}


class XClient:
    def __init__(self):
        self.http = Soup.Session(timeout=12)

    def token(self, client_id, params, cancellable, done):
        body = urlencode({"client_id": client_id, **params}).encode()
        self.request("POST", "oauth2/token", cancellable, done, body=body,
                     media="application/x-www-form-urlencoded")

    def identity(self, access, cancellable, done):
        self.request("GET", "users/me", cancellable, done, access=access)

    def post(self, access, text, cancellable, done):
        self.request("POST", "tweets", cancellable, done, access=access, expected=201,
                     body=json.dumps({"text": text}, ensure_ascii=False).encode(), media="application/json")

    def request(self, method, path, cancellable, done, *, body=None, media=None, access=None, expected=200):
        message = Soup.Message.new(method, f"{API_ORIGIN}/2/{path}")
        message.add_flags(Soup.MessageFlags.NO_REDIRECT)
        headers = message.get_request_headers()
        headers.append("Accept", "application/json")
        if access is not None:
            headers.append("Authorization", f"Bearer {access}")
        if body is not None:
            message.set_request_body_from_bytes(media, GLib.Bytes.new(body))

        def received(http, result):
            try:
                body = http.send_and_read_finish(result)
            except GLib.Error:
                if not cancellable.is_cancelled():
                    done(None, 0, "Could not connect to X")
                return
            if cancellable.is_cancelled():
                return
            status = int(message.get_status())
            if status != expected:
                done(None, status, f"X returned HTTP {status}")
                return
            try:
                data = json.loads(body.get_data()) if body.get_size() <= 2 * 1024 * 1024 else None
            except (ValueError, UnicodeError):
                data = None
            done(data, status, None if isinstance(data, dict) else "X returned an invalid response")

        self.http.send_and_read_async(message, GLib.PRIORITY_DEFAULT, cancellable, received)


class XLogin(LoopbackLogin):
    def __init__(self, client, client_id, done):
        if not valid_client_id(client_id):
            raise ValueError("Enter your X OAuth 2.0 client ID")
        super().__init__(client, client_id, done, service="X", authorize_url=AUTHORIZE_URL,
                         port=CALLBACK_PORT, path=CALLBACK_PATH, scopes=SCOPES)

    def token_received(self, data, status, error):
        if error:
            self.finish(None, error)
            return
        try:
            tokens = grant(data)
        except ValueError as invalid:
            self.finish(None, str(invalid))
            return

        def identified(data, _status, error):
            session = None
            if not error:
                user = data.get("data")
                try:
                    session = XSession(self.client_id, account_id=user.get("id"), username=user.get("username"), **tokens)
                except (AttributeError, ValueError):
                    error = "X could not identify the connected account"
            self.finish(session, error)

        self.client.identity(tokens["access_token"], self.cancellable, identified)


class XPostRequest:
    def __init__(self, owner, text, callback):
        self.owner = owner
        self.text = text
        self.callback = callback
        self.cancellable = Gio.Cancellable.new()

    def send(self):
        session = self.owner.session

        def posted(document, status, error):
            if status == 401:
                self.owner.session = replace(session, expires_at=0)
                error = "X authorization expired. Press again to renew your connection."
            elif status == 402:
                error = "X requires API credits for this post"
            elif status == 429:
                error = "X rate limited the post. Try again later."
            elif status in {0, 201} or status >= 500:
                item = document.get("data") if isinstance(document, dict) else None
                if error or not isinstance(item, dict) or not valid_account_id(item.get("id")):
                    error = "X did not confirm publication. Check your account before retrying."
            self.finish(None if error else f"Published to X as @{session.username}", error)

        self.owner.client.post(session.access_token, self.text, self.cancellable, posted)

    def finish(self, message, error):
        callback = self.callback
        self.cancel()
        if callback is not None:
            callback(message, error)

    def cancel(self):
        self.callback = None
        self.cancellable.cancel()
        if self.owner.active is self:
            self.owner.active = None


class XAccount:
    def __init__(self, path):
        self.path = path
        self.client = XClient()
        self.session = None
        self.active = None
        self.renewing = None
        self.error = ""
        try:
            if data := json.loads(path.read_text(encoding="utf-8")):
                self.session = XSession(**data)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            self.error = "X account settings could not be opened"

    def save(self, session):
        with atomic_file(self.path, "w") as file:
            json.dump(vars(session) if session else None, file)
        self.session = session
        self.error = ""

    def connect(self, session):
        self.save(session)
        if self.renewing is not None:
            self.renewing.cancel()
            self.renewing = None
        if self.active is not None:
            self.active.finish(None, "The connected X account changed")

    def publish(self, binding, callback):
        text = post_text(binding.value)
        if self.session is None:
            raise ValueError(self.error or "Connect your X account in Settings")
        if self.session.account_id != binding.settings.get(X_ACCOUNT):
            raise ValueError("Edit the binding to confirm the connected X account")
        if self.active is not None or self.renewing is not None:
            raise ValueError("Wait for the current X request to finish")
        request = self.active = XPostRequest(self, text, callback)
        if self.session.expires_at <= time() + 30:
            self.refresh(request)
        else:
            request.send()
        return request

    def refresh(self, request):
        original = self.session
        self.renewing = Gio.Cancellable.new()

        def renewed(data, status, error):
            self.renewing = None
            try:
                if status in {400, 401, 403}:
                    raise ValueError("Reconnect your X account in Settings")
                if error:
                    raise ValueError(error)
                session = replace(original, **grant(data, original.refresh_token))
                try:
                    self.save(session)
                except OSError:
                    self.session = session
                    raise ValueError("Could not save your renewed X credentials")
            except ValueError as invalid:
                request.finish(None, str(invalid))
                return
            if self.active is request:
                request.send()

        self.client.token(original.client_id, {"grant_type": "refresh_token", "refresh_token": original.refresh_token},
                          self.renewing, renewed)

    def close(self):
        if self.active is not None:
            self.active.cancel()
        if self.renewing is not None:
            self.renewing.cancel()
            self.renewing = None
