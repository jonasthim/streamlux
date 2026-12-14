import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from time import time
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from streamlux.model import Binding
from streamlux.x_post import (
    SCOPES,
    X_ACCOUNT,
    X_PUBLISH,
    Soup,
    XAccount,
    XLogin,
    XSession,
    compose_url,
)

from test_twitch import browser_return, wait_until


class XService:
    client_id = "Fixture_Public-X"
    access = "sample-x-access.token"
    refresh = "sample-x-refresh.token"
    next_access = "renewed-x-access.token"
    next_refresh = "renewed-x-refresh.token"
    account_id = "104921"
    username = "fixture_streamer"

    def __init__(self, certificate=None):
        self.server = Soup.Server()
        flags = Soup.ServerListenOptions.IPV4_ONLY
        if certificate is not None:
            self.server.set_tls_certificate(certificate)
            flags |= Soup.ServerListenOptions.HTTPS
        self.server.add_handler(None, self.request)
        self.server.listen_local(0, flags)
        self.origin = self.server.get_uris()[0].to_string().rstrip("/")
        self.calls = []
        self.tokens = []
        self.posts = []
        self.scopes = SCOPES
        self.renewed = False
        self.post_status = 201
        self.post_response = {"data": {"id": "918273645"}}

    @staticmethod
    def reply(message, payload, status=200):
        message.set_status(status)
        message.set_response("application/json", Soup.MemoryUse.COPY, json.dumps(payload).encode())

    def request(self, _server, message, path, _query):
        method = message.get_method()
        self.calls.append((method, path))
        token = self.next_access if self.renewed else self.access
        headers = message.get_request_headers()
        raw_body = message.get_request_body().flatten().get_data()
        if (method, path) == ("POST", "/2/oauth2/token"):
            form = parse_qs(raw_body.decode())
            self.tokens.append(form)
            if (form.get("client_id") != [self.client_id] or "client_secret" in form
                    or headers.get_one("Authorization")):
                self.reply(message, {}, 400)
                return
            if form.get("grant_type") == ["refresh_token"]:
                if form.get("refresh_token") != [self.refresh]:
                    self.reply(message, {}, 400)
                    return
                self.renewed = True
            elif form.get("grant_type") != ["authorization_code"]:
                self.reply(message, {}, 400)
                return
            self.reply(message, {"access_token": self.next_access if self.renewed else token,
                                 "refresh_token": self.next_refresh if self.renewed else self.refresh,
                                 "expires_in": 7200, "scope": " ".join(self.scopes), "token_type": "bearer"})
        elif headers.get_one("Authorization") != f"Bearer {token}":
            self.reply(message, {}, 401)
        elif (method, path) == ("GET", "/2/users/me"):
            self.reply(message, {"data": {"id": self.account_id, "username": self.username}})
        elif (method, path) == ("POST", "/2/tweets"):
            self.posts.append(json.loads(raw_body))
            self.reply(message, self.post_response, self.post_status)
        else:
            self.reply(message, {}, 404)

    def override(self):
        return patch("streamlux.x_post.API_ORIGIN", self.origin)

    def session(self, *, expired=False):
        return XSession(self.client_id, self.access, self.refresh, self.account_id, self.username,
                        int(time()) + (0 if expired else 7200))


class XPostTests(unittest.TestCase):
    def setUp(self):
        self.service = XService()
        context = self.service.override()
        context.start()
        self.addCleanup(context.stop)
        self.addCleanup(self.service.server.disconnect)
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.account = XAccount(Path(work.name) / "workspace.x.json")
        self.addCleanup(self.account.close)

    def binding(self, text="  First line å & ?\nSecond line #deck 🎛️  ", account_id=None):
        return Binding(X_PUBLISH, value=text, settings={X_ACCOUNT: account_id or self.service.account_id})

    def test_composer_preserves_text_as_one_query_parameter(self):
        draft = "  First line å &text=Other\nSecond line #deck  "
        url = urlsplit(compose_url(draft))
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "x.com", "/intent/tweet"))
        self.assertEqual(parse_qs(url.query), {"text": [draft]})
        self.assertFalse(url.fragment)
        for invalid in ("  ", "null\x00byte", "⚡" * 1000):
            with self.assertRaises(ValueError):
                compose_url(invalid)

    def test_public_pkce_validates_the_connected_account_without_publishing(self):
        outcome = []
        login = XLogin(self.account.client, self.service.client_id, lambda *args: outcome.append(args))
        self.addCleanup(login.close)
        url = urlsplit(login.url)
        query = parse_qs(url.query)
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "x.com", "/i/oauth2/authorize"))
        self.assertEqual(query["scope"][0].split(), list(SCOPES))
        self.assertEqual(query["redirect_uri"], [login.redirect_uri])
        self.assertEqual(browser_return(login, {"state": "foreign", "code": "ignored"})[0], 400)
        self.assertFalse(self.service.calls)
        self.assertEqual(browser_return(login, {"state": login.state, "code": "fixture-grant"})[0], 200)
        wait_until(lambda: outcome)
        session, error = outcome.pop()
        self.assertIsNone(error)
        form, = self.service.tokens
        challenge = hashlib.sha256(form["code_verifier"][0].encode()).digest()
        self.assertEqual(query["code_challenge"], [base64.urlsafe_b64encode(challenge).decode().rstrip("=")])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(form["redirect_uri"], [login.redirect_uri])
        self.assertEqual(form["code"], ["fixture-grant"])
        self.assertEqual(self.service.calls, [("POST", "/2/oauth2/token"), ("GET", "/2/users/me")])
        self.account.connect(session)
        self.assertEqual(XAccount(self.account.path).session, session)
        self.assertEqual(self.account.path.stat().st_mode & 0o777, 0o600)

    def test_declined_write_permission_prevents_sign_in(self):
        outcome = []
        self.service.scopes = ("tweet.read", "users.read", "offline.access")
        login = XLogin(self.account.client, self.service.client_id, lambda *args: outcome.append(args))
        self.addCleanup(login.close)
        self.assertEqual(browser_return(login, {"state": login.state, "code": "fixture-grant"})[0], 200)
        wait_until(lambda: outcome)
        self.assertEqual(outcome, [(None, "X did not grant the permissions required to publish posts")])
        self.assertEqual(self.service.calls, [("POST", "/2/oauth2/token")])

    def test_publish_requires_a_matching_account_and_a_confirmed_id(self):
        with self.assertRaisesRegex(ValueError, "Connect your X account"):
            self.account.publish(self.binding(), None)
        self.account.connect(self.service.session())
        with self.assertRaisesRegex(ValueError, "confirm the connected X account"):
            self.account.publish(self.binding(account_id="77"), None)
        self.assertFalse(self.service.calls)
        outcome = []
        binding = self.binding()
        self.account.publish(binding, lambda *args: outcome.append(args))
        with self.assertRaisesRegex(ValueError, "current X request"):
            self.account.publish(binding, None)
        wait_until(lambda: outcome)
        self.assertEqual(outcome.pop(), ("Published to X as @fixture_streamer", None))
        self.assertEqual(self.service.posts, [{"text": binding.value}])
        self.service.post_response = {"data": {"id": "invalid"}}
        self.account.publish(binding, lambda *args: outcome.append(args))
        wait_until(lambda: outcome)
        self.assertEqual(outcome.pop(), (None, "X did not confirm publication. Check your account before retrying."))
        self.assertEqual(len(self.service.posts), 2)

    def test_refresh_rotates_credentials_even_if_the_waiting_post_is_canceled(self):
        self.account.connect(self.service.session(expired=True))
        outcome = []
        request = self.account.publish(self.binding(), lambda *args: outcome.append(args))
        request.cancel()
        wait_until(lambda: self.account.renewing is None)
        self.assertFalse(self.service.posts)
        self.assertFalse(outcome)
        self.assertEqual(XAccount(self.account.path).session.refresh_token, self.service.next_refresh)
        self.account.publish(self.binding(), lambda *args: outcome.append(args))
        wait_until(lambda: outcome)
        self.assertEqual(outcome, [("Published to X as @fixture_streamer", None)])
        self.assertEqual(len(self.service.posts), 1)

    def test_a_rejected_or_ambiguous_post_is_never_replayed(self):
        self.account.connect(self.service.session())
        outcome = []
        for status, feedback in (
            (402, "X requires API credits for this post"),
            (429, "X rate limited the post. Try again later."),
            (502, "X did not confirm publication. Check your account before retrying."),
            (401, "X authorization expired. Press again to renew your connection."),
        ):
            self.service.post_status = status
            self.account.publish(self.binding(), lambda *args: outcome.append(args))
            wait_until(lambda: outcome)
            self.assertEqual(outcome.pop(), (None, feedback))
        self.assertEqual(self.service.calls, [("POST", "/2/tweets")] * 4)
        self.assertEqual(self.account.session.expires_at, 0)
