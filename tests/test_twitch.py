import base64
import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from time import monotonic, sleep, time
from urllib.parse import parse_qs, urlencode, urlsplit
from unittest.mock import patch

from streamlux.action_status import TwitchStatus
from streamlux.model import Binding
from streamlux.twitch import GLib, Soup, TwitchClient, TwitchMonitor, TwitchSession
from streamlux.twitch_chat import (
    MESSAGE_SETTING,
    MODERATE_SCOPE,
    SEND_SCOPE,
    SLOW_SETTING,
    TWITCH_MESSAGE,
    TWITCH_SLOW,
    TWITCH_SUBSCRIBERS,
    TwitchChat,
)
from streamlux.twitch_login import TwitchLogin
from streamlux.twitch_moderation import TwitchModeration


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
        self.scopes = ()
        self.chat_calls = []
        self.settings = {"slow_mode": False, "slow_mode_wait_time": None, "subscriber_mode": False}
        self.message_sent = True
        self.chat_status = 200
        self.settings_id = None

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
                                 "expires_in": 4000, "scopes": self.scopes})
        elif (path == "/helix/streams" and headers.get_one("Authorization") == f"Bearer {token}"
              and headers.get_one("Client-Id") == self.client_id and (not self.refuse or self.renewed)):
            names = parse_qs(message.get_uri().get_query()).get("user_login", [])
            self.batches.append(names)
            self.reply(message, {"data": [{"user_login": name, "viewer_count": self.views[name]}
                                           for name in names if name in self.views]})
        elif (path in {"/helix/users", "/helix/chat/messages", "/helix/chat/settings"}
              and headers.get_one("Authorization") == f"Bearer {token}"
              and headers.get_one("Client-Id") == self.client_id):
            self.chat_reply(message, path)
        else:
            self.reply(message, {}, 401)

    def overrides(self):
        return (patch("streamlux.twitch.AUTH_ORIGIN", self.origin),
                patch("streamlux.twitch.API_ORIGIN", self.origin))

    def session(self):
        return TwitchSession(self.client_id, self.access, self.refresh, "77", "fixture_streamer",
                             int(time()) + 4000, self.scopes)

    def chat_reply(self, message, path):
        method = message.get_method()
        query = {key: values[0] for key, values in parse_qs(message.get_uri().get_query()).items()}
        raw_body = message.get_request_body().flatten().get_data()
        body = json.loads(raw_body) if raw_body else None
        self.chat_calls.append((method, path, query, body))
        if self.chat_status != 200:
            self.reply(message, {}, self.chat_status)
            return
        if path == "/helix/users":
            items = [{"login": "fixture_guest", "id": "88"}] if query == {"login": "fixture_guest"} else []
        elif path == "/helix/chat/messages":
            items = [{"message_id": "fixture-message" if self.message_sent else "", "is_sent": self.message_sent}]
        else:
            if method == "PATCH":
                self.settings.update(body)
            items = [{"broadcaster_id": self.settings_id or query.get("broadcaster_id"), **self.settings}]
        self.reply(message, {"data": items})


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

    def test_scoped_login_records_actual_grants(self):
        outcome = []
        self.service.scopes = (SEND_SCOPE,)
        login = TwitchLogin(TwitchClient(), self.service.client_id, lambda *args: outcome.append(args),
                            scopes=(SEND_SCOPE, MODERATE_SCOPE))
        self.addCleanup(login.close)
        query = parse_qs(urlsplit(login.url).query)
        self.assertEqual(query["scope"], [f"{SEND_SCOPE} {MODERATE_SCOPE}"])
        self.assertEqual(browser_return(login, {"state": query["state"][0], "code": "opaque-code"})[0], 200)
        wait_until(lambda: outcome)
        account, error = outcome[0]
        self.assertIsNone(error)
        self.assertEqual(account.scopes, (SEND_SCOPE,))
        self.assertFalse(self.service.chat_calls)

    def test_chat_permissions_and_invalid_input_prevent_requests(self):
        chat = TwitchChat(self.monitor(set()))
        message = Binding(TWITCH_MESSAGE, settings={MESSAGE_SETTING: "Fixture message"})
        with self.assertRaisesRegex(ValueError, "Send chat messages"):
            chat.run(message, None)
        with self.assertRaisesRegex(ValueError, "1–500"):
            chat.run(Binding(TWITCH_MESSAGE, settings={MESSAGE_SETTING: "Line 1\nLine 2"}), None)
        with self.assertRaisesRegex(ValueError, "3–120"):
            chat.run(Binding(TWITCH_SLOW, settings={SLOW_SETTING: 1}), None)
        self.assertFalse(self.service.chat_calls)

    def test_chat_message_preserves_text_and_reports_drop_without_replaying(self):
        self.service.scopes = (SEND_SCOPE,)
        chat = TwitchChat(self.monitor(set()))
        self.addCleanup(chat.close)
        outcome = []
        body = "  Fixture <chat> å 🎛️  "
        message = Binding(TWITCH_MESSAGE, value=" Fixture_Guest ", settings={MESSAGE_SETTING: body})
        chat.run(message, lambda *args: outcome.append(args))
        wait_until(lambda: outcome)
        self.assertEqual(outcome.pop(), ("Twitch chat message sent to fixture_guest", None))
        self.assertEqual(self.service.chat_calls, [
            ("GET", "/helix/users", {"login": "fixture_guest"}, None),
            ("POST", "/helix/chat/messages", {}, {"broadcaster_id": "88", "sender_id": "77", "message": body}),
        ])
        self.service.message_sent = False
        message.value = ""
        chat.run(message, lambda *args: outcome.append(args))
        wait_until(lambda: outcome)
        self.assertEqual(outcome.pop(), (None, "Twitch did not deliver the chat message"))
        self.assertEqual(self.service.chat_calls[-1][3]["broadcaster_id"], "77")
        self.assertEqual(len(self.service.chat_calls), 3)

    def test_chat_toggles_read_live_settings_and_update_only_the_requested_field(self):
        self.service.scopes = (MODERATE_SCOPE,)
        chat = TwitchChat(self.monitor(set()))
        self.addCleanup(chat.close)
        outcome = []
        slow = Binding(TWITCH_SLOW, value="fixture_guest", settings={SLOW_SETTING: 120})
        subscribers = Binding(TWITCH_SUBSCRIBERS, value="fixture_guest")
        update = "/helix/chat/settings"
        for binding, change, label in (
            (slow, {"slow_mode": True, "slow_mode_wait_time": 120}, "Slow chat is on"),
            (subscribers, {"subscriber_mode": True}, "Subscriber-only chat is on"),
            (slow, {"slow_mode": False}, "Slow chat is off"),
            (subscribers, {"subscriber_mode": False}, "Subscriber-only chat is off"),
        ):
            chat.run(binding, lambda *args: outcome.append(args))
            wait_until(lambda: outcome)
            self.assertEqual(outcome.pop(), (f"{label} in fixture_guest", None))
            self.assertEqual(self.service.chat_calls[-3:], [
                ("GET", "/helix/users", {"login": "fixture_guest"}, None),
                ("GET", update, {"broadcaster_id": "88"}, None),
                ("PATCH", update, {"broadcaster_id": "88", "moderator_id": "77"}, change),
            ])
        self.service.settings_id = "99"
        chat.run(slow, lambda *args: outcome.append(args))
        wait_until(lambda: outcome)
        self.assertEqual(outcome.pop(), (None, "Twitch returned unexpected chat settings"))
        self.assertEqual(self.service.chat_calls[-1][0], "GET")

    def test_reads_visible_modes_once_per_broadcaster_without_moderation_permissions(self):
        monitor = self.monitor(set())
        modes = TwitchModeration(monitor, lambda: None)
        self.addCleanup(modes.close)
        own = Binding(TWITCH_SLOW, settings={SLOW_SETTING: 15})
        guest = Binding(TWITCH_SUBSCRIBERS, value="fixture_guest")
        modes.watch({"", "fixture_streamer", "fixture_guest"})
        wait_until(lambda: modes.pending is None)
        self.assertEqual(self.service.chat_calls, [
            ("GET", "/helix/users", {"login": "fixture_guest"}, None),
            ("GET", "/helix/chat/settings", {"broadcaster_id": "88"}, None),
            ("GET", "/helix/chat/settings", {"broadcaster_id": "77"}, None),
        ])
        self.assertIs(modes.status(own), TwitchStatus.SLOW_OFF)
        self.assertIs(modes.status(guest), TwitchStatus.SUBSCRIBERS_OFF)
        self.service.settings["subscriber_mode"] = True
        modes.tick()
        wait_until(lambda: modes.pending is None)
        self.assertIs(modes.status(guest), TwitchStatus.SUBSCRIBERS_ON)
        self.service.settings_id = "99"
        modes.tick()
        wait_until(lambda: modes.pending is None)
        self.assertIs(modes.status(guest), TwitchStatus.UNAVAILABLE)
        modes.watch(set())
        self.assertIsNone(modes.source)

    def test_late_reads_after_confirmation_or_an_account_change_cannot_restore_old_modes(self):
        monitor = self.monitor(set())
        modes = TwitchModeration(monitor, lambda: None)
        self.addCleanup(modes.close)
        own = Binding(TWITCH_SUBSCRIBERS)
        stale = {"data": [{"broadcaster_id": "77", "subscriber_mode": False}]}
        with patch.object(monitor.client, "helix") as get:
            modes.watch({""})
            query = get.call_args.args
            modes.confirmed("fixture_streamer", TWITCH_SUBSCRIBERS, True)
            self.assertTrue(query[2].is_cancelled())
            query[3](stale, 200, None)
            self.assertIs(modes.status(own), TwitchStatus.SUBSCRIBERS_ON)

            modes.tick()
            query = get.call_args.args
            monitor.install(replace(monitor.session, login="changed_streamer", account_id="99"))
            modes.account_changed()
            self.assertTrue(query[2].is_cancelled())
            query[3](stale, 200, None)
            self.assertEqual(get.call_args.kwargs["params"], {"broadcaster_id": "99"})
            self.assertIs(modes.status(own), TwitchStatus.UNAVAILABLE)

    def test_chat_stops_after_cancel_or_unauthorized_request(self):
        self.service.scopes = (MODERATE_SCOPE, SEND_SCOPE)
        monitor = self.monitor(set())
        chat = TwitchChat(monitor)
        self.addCleanup(chat.close)
        outcome = []
        subscriber = Binding(TWITCH_SUBSCRIBERS)
        request = chat.run(subscriber, lambda *args: outcome.append(args))
        with self.assertRaisesRegex(ValueError, "current Twitch chat action"):
            chat.run(subscriber, None)
        request.cancel()
        self.service.chat_status = 401
        message = Binding(TWITCH_MESSAGE, settings={MESSAGE_SETTING: "Fixture message"})
        chat.run(message, lambda *args: outcome.append(args))
        wait_until(lambda: outcome and monitor.pending is None)
        self.assertEqual(outcome, [(None, "Twitch returned HTTP 401")])
        self.assertEqual([method for method, *_ in self.service.chat_calls if method != "GET"], ["POST"])
        self.assertEqual(self.service.calls.count("/oauth2/validate"), 2)
