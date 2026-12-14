"""Authorize a public client using a browser and a loopback callback."""

import base64
import hashlib
import secrets
from urllib.parse import quote, urlencode

import gi

gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup


def valid_token(value):
    return isinstance(value, str) and 1 <= len(value) <= 4096 and all(33 <= ord(char) <= 126 for char in value)


class LoopbackLogin:
    def __init__(self, client, client_id, done, *, service, authorize_url, port, path, scopes):
        self.service = service
        self.path = path
        self.client = client
        self.client_id = client_id
        self.done = done
        self.cancellable = Gio.Cancellable.new()
        self.redirect_uri = f"http://localhost:{port}{path}"
        self.state = secrets.token_urlsafe(32)
        self.verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).decode().rstrip("=")
        self.url = f"{authorize_url}?" + urlencode({
            "response_type": "code", "client_id": client_id, "redirect_uri": self.redirect_uri, "scope": " ".join(scopes),
            "state": self.state, "code_challenge": challenge, "code_challenge_method": "S256",
        }, quote_via=quote)
        self.server = Soup.Server()
        self.server.add_handler(self.path, self.redirect)
        try:
            self.server.listen_local(port, Soup.ServerListenOptions(0))
        except GLib.Error as error:
            self.server.disconnect()
            raise ValueError(f"{service} sign-in could not open localhost port {port}") from error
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
        if path != self.path or message.get_method() != "GET":
            self.reply(message, Soup.Status.NOT_FOUND, "Return to Streamlux to continue.")
            return
        state = (query or {}).get("state")
        if self.accepted or not isinstance(state, str) or not state.isascii() or not secrets.compare_digest(state, self.state):
            self.reply(message, Soup.Status.BAD_REQUEST, f"This {self.service} sign-in callback is invalid or expired.")
            return
        self.accepted = True
        code = query.get("code")
        if query.get("error") or not valid_token(code):
            self.reply(message, Soup.Status.BAD_REQUEST, f"{self.service} sign-in was canceled. Return to Streamlux.")
            GLib.idle_add(self.finish, None, f"{self.service} sign-in was canceled")
            return
        self.reply(message, Soup.Status.OK, f"Return to Streamlux to finish connecting your {self.service} account.")
        GLib.idle_add(self.exchange, code)

    def exchange(self, code):
        if self.done is not None:
            self.client.token(self.client_id, {
                "grant_type": "authorization_code", "code": code, "code_verifier": self.verifier,
                "redirect_uri": self.redirect_uri,
            }, self.cancellable, self.token_received)
        return GLib.SOURCE_REMOVE

    def timed_out(self):
        self.timer = None
        return self.finish(None, f"{self.service} sign-in timed out")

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
