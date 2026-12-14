"""Authorize a public Twitch client in the user's browser."""

import base64
import hashlib
import secrets
from urllib.parse import urlencode

from .twitch import AUTH_ORIGIN, Gio, GLib, Soup, valid_client_id, valid_token, validated_session

CALLBACK_PORT = 17563
CALLBACK_PATH = "/twitch/callback"


class TwitchLogin:
    def __init__(self, client, client_id, done, *, scopes=()):
        if not valid_client_id(client_id):
            raise ValueError("Enter your Twitch public client ID")
        self.client = client
        self.client_id = client_id
        self.done = done
        self.cancellable = Gio.Cancellable.new()
        self.redirect_uri = f"http://localhost:{CALLBACK_PORT}{CALLBACK_PATH}"
        self.state = secrets.token_urlsafe(32)
        self.verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).decode().rstrip("=")
        self.url = f"{AUTH_ORIGIN}/oauth2/authorize?" + urlencode({
            "response_type": "code", "client_id": client_id, "redirect_uri": self.redirect_uri, "scope": " ".join(scopes),
            "state": self.state, "code_challenge": challenge, "code_challenge_method": "S256",
        })
        self.server = Soup.Server()
        self.server.add_handler(CALLBACK_PATH, self.redirect)
        try:
            self.server.listen_local(CALLBACK_PORT, Soup.ServerListenOptions(0))
        except GLib.Error as error:
            self.server.disconnect()
            raise ValueError(f"Twitch sign-in could not open localhost port {CALLBACK_PORT}") from error
        self.timer = GLib.timeout_add_seconds(300, self.timed_out)
        self.accepted = False

    @staticmethod
    def reply(message, status, text):
        message.set_status(status)
        headers = message.get_response_headers()
        headers.append("Cache-Control", "no-store")
        headers.append("Referrer-Policy", "no-referrer")
        message.set_response("text/plain; charset=utf-8", Soup.MemoryUse.COPY, text.encode())

    def redirect(self, _server, message, path, query):
        if path != CALLBACK_PATH or message.get_method() != "GET":
            self.reply(message, Soup.Status.NOT_FOUND, "Return to Streamlux to continue.")
            return
        state = (query or {}).get("state")
        if self.accepted or not isinstance(state, str) or not state.isascii() or not secrets.compare_digest(state, self.state):
            self.reply(message, Soup.Status.BAD_REQUEST, "This Twitch sign-in callback is invalid or expired.")
            return
        self.accepted = True
        code = query.get("code")
        if query.get("error") or not valid_token(code):
            self.reply(message, Soup.Status.BAD_REQUEST, "Twitch sign-in was canceled. Return to Streamlux.")
            GLib.idle_add(self.finish, None, "Twitch sign-in was canceled")
            return
        self.reply(message, Soup.Status.OK, "Return to Streamlux to finish connecting your Twitch account.")
        GLib.idle_add(self.exchange, code)

    def exchange(self, code):
        if self.done is not None:
            self.client.token(self.client_id, {
                "grant_type": "authorization_code", "code": code, "code_verifier": self.verifier,
                "redirect_uri": self.redirect_uri,
            }, self.cancellable, self.token_received)
        return GLib.SOURCE_REMOVE

    def token_received(self, data, status, error):
        if error:
            self.finish(None, error)
            return
        access, refresh = data.get("access_token"), data.get("refresh_token")
        if not all(valid_token(value) for value in (access, refresh)):
            self.finish(None, "Twitch returned invalid account credentials")
            return

        def verify(data, status, error):
            session = None
            if not error:
                try:
                    session = validated_session(self.client_id, access, refresh, data)
                except (TypeError, ValueError):
                    error = "Twitch could not validate the current account"
            self.finish(session, error)

        self.client.validate(access, self.cancellable, verify)

    def timed_out(self):
        self.timer = None
        return self.finish(None, "Twitch sign-in timed out")

    def finish(self, session, error):
        done, self.done = self.done, None
        self.close()
        if done is not None:
            done(session, error)
        return GLib.SOURCE_REMOVE

    def close(self):
        self.done = None
        self.cancellable.cancel()
        self.server.disconnect()
        if self.timer is not None:
            GLib.source_remove(self.timer)
            self.timer = None
