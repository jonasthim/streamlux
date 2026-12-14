import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from time import monotonic, sleep, time
from urllib.parse import parse_qs, urlencode, urlsplit
from unittest.mock import patch

from streamlux.twitch import GLib, Soup, TwitchClient, TwitchMonitor, TwitchSession
from streamlux.twitch_login import TwitchLogin


def wait_until(predicate):
    context = GLib.MainContext.default()
    end = monotonic() + 8
    while monotonic() < end:
        while context.pending():
            context.iteration(False)
        if predicate():
            return
        sleep(.002)
    raise AssertionError("The expected Twitch fixture state did not arrive")


class TwitchService:
    client_id = "FixturePublicApp"
    access = "sample-access"
    refresh = "sample-refresh+with=punctuation"
    renewed_access = "renewed-access"
    renewed_refresh = "renewed-refresh"

    def __init__(self, certificate=None):
        self.http = Soup.Server()
        flags = Soup.ServerListenOptions.IPV4_ONLY
        if certificate is not None:
            self.http.set_tls_certificate(certificate)
            flags |= Soup.ServerListenOptions.HTTPS
        self.http.add_handler(None, self.request)
        self.http.listen_local(0, flags)
        port = self.http.get_uris()[0].get_port()
        self.origin = f"{'https' if certificate else 'http'}://127.0.0.1:{port}"
        self.calls = []
        self.tokens = []
        self.batches = []
        self.views = {"fixture_streamer": 142, "zero_streamer": 0}
        self.refuse = False
        self.reject_refresh = False
        self.renewed = False

    @staticmethod
    def reply(message, payload, status=200):
        message.set_status(status)
        message.set_response("application/json", Soup.MemoryUse.COPY, json.dumps(payload).encode())

    def request(self, _server, message, path, _query):
        self.calls.append(path)
        headers = message.get_request_headers()
        token = self.renewed_access if self.renewed else self.access
        if path == "/oauth2/token" and message.get_method() == "POST":
            form = parse_qs(message.get_request_body().flatten().get_data().decode())
            self.tokens.append(form)
            if form.get("client_id") != [self.client_id] or "client_secret" in form:
                self.reply(message, {}, 400)
                return
            if form.get("grant_type") == ["refresh_token"]:
                if self.reject_refresh or form.get("refresh_token") != [self.refresh]:
                    self.reply(message, {}, 401)
                    return
                self.renewed = True
                self.reply(message, {"access_token": self.renewed_access, "refresh_token": self.renewed_refresh})
            else:
                self.reply(message, {"access_token": self.access, "refresh_token": self.refresh})
        elif path == "/oauth2/validate" and headers.get_one("Authorization") == f"OAuth {token}":
            self.reply(message, {"client_id": self.client_id, "user_id": "77", "login": "fixture_streamer",
                                 "expires_in": 4000, "scopes": []})
        elif (path == "/helix/streams" and headers.get_one("Authorization") == f"Bearer {token}"
              and headers.get_one("Client-Id") == self.client_id and (not self.refuse or self.renewed)):
            names = parse_qs(message.get_uri().get_query()).get("user_login", [])
            self.batches.append(names)
            self.reply(message, {"data": [{"user_login": name, "viewer_count": self.views[name]}
                                           for name in names if name in self.views]})
        else:
            self.reply(message, {}, 401)

    def overrides(self):
        return (patch("streamlux.twitch.AUTH_ORIGIN", self.origin),
                patch("streamlux.twitch.API_ORIGIN", self.origin))

    def session(self):
        return TwitchSession(self.client_id, self.access, self.refresh, "77", "fixture_streamer", int(time()) + 4000)


def browser_return(login, parameters):
    browser = Soup.Session()
    outcome = []
    message = Soup.Message.new("GET", login.redirect_uri + "?" + urlencode(parameters))

    def completed(session, result):
        body = session.send_and_read_finish(result)
        outcome.append((int(message.get_status()), body.get_data()))

    browser.send_and_read_async(message, GLib.PRIORITY_DEFAULT, None, completed)
    wait_until(lambda: outcome)
    return outcome[0]


class TwitchTests(unittest.TestCase):
    def setUp(self):
        self.service = TwitchService()
        for override in self.service.overrides():
            override.start()
            self.addCleanup(override.stop)
        self.addCleanup(self.service.http.disconnect)
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.path = Path(self.work.name) / "workspace.twitch.json"

    def monitor(self, names):
        TwitchSession.save(self.path, self.service.session())
        monitor = TwitchMonitor(self.path, lambda: None)
        self.addCleanup(monitor.close)
        monitor.watch(names)
        monitor.start()
        wait_until(lambda: monitor.pending is None)
        return monitor

    def test_browser_callback_checks_pkce_and_state_before_exchange(self):
        outcome = []
        login = TwitchLogin(TwitchClient(), self.service.client_id, lambda *args: outcome.append(args))
        self.addCleanup(login.close)
        query = parse_qs(urlsplit(login.url).query, keep_blank_values=True)
        self.assertEqual(query["scope"], [""])
        self.assertEqual(query["redirect_uri"], [login.redirect_uri])
        self.assertNotIn("code_verifier", query)
        self.assertEqual(browser_return(login, {"state": "foreign", "code": "ignored"})[0], 400)
        self.assertFalse(self.service.tokens)
        self.assertEqual(browser_return(login, {"state": query["state"][0], "code": "opaque-code"})[0], 200)
        wait_until(lambda: outcome)
        account, error = outcome[0]
        self.assertIsNone(error)
        self.assertEqual((account.account_id, account.login), ("77", "fixture_streamer"))
        form, = self.service.tokens
        self.assertEqual(form["code"], ["opaque-code"])
        self.assertEqual(form["grant_type"], ["authorization_code"])
        self.assertEqual(form["redirect_uri"], [login.redirect_uri])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"][0].encode()).digest()).decode()
        self.assertEqual(query["code_challenge"], [challenge.rstrip("=")])

    def test_counts_are_batched_and_distinguish_zero_offline_and_default_channel(self):
        monitor = self.monitor({"", "fixture_streamer", "zero_streamer", "offline"})
        self.assertEqual(self.service.calls, ["/oauth2/validate", "/helix/streams"])
        self.assertEqual(self.service.batches, [["fixture_streamer", "offline", "zero_streamer"]])
        self.assertEqual([monitor.reading(name).text for name in ("", "zero_streamer", "offline")],
                         ["142", "0", "Offline"])
        monitor.watch(set())
        monitor.refresh()
        self.assertEqual(len(self.service.batches), 1)
        monitor.validated_at -= 3700
        monitor.refresh()
        wait_until(lambda: monitor.pending is None)
        self.assertEqual(self.service.calls[-1], "/oauth2/validate")

    def test_splits_more_than_one_hundred_distinct_channels(self):
        names = {f"channel_{index}" for index in range(104)} | {"zero_streamer"}
        monitor = self.monitor(names)
        self.assertEqual([len(batch) for batch in self.service.batches], [100, 5])
        self.assertEqual(set(monitor.counts), names)
        self.assertEqual(monitor.reading("zero_streamer").text, "0")

    def test_refresh_rotates_credentials_and_logout_clears_the_count(self):
        monitor = self.monitor({""})
        self.service.refuse = True
        self.service.views["fixture_streamer"] = 6
        monitor.refresh()
        wait_until(lambda: monitor.pending is None)
        self.assertEqual(monitor.reading("").text, "6")
        form, = self.service.tokens
        self.assertEqual(form["refresh_token"], [self.service.refresh])
        self.assertEqual(TwitchSession.load(self.path).refresh_token, self.service.renewed_refresh)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.service.renewed = False
        self.service.reject_refresh = True
        monitor.refresh()
        wait_until(lambda: monitor.pending is None)
        self.assertEqual(monitor.reading("").text, "Sign in")
        self.assertIsNone(TwitchSession.load(self.path))
