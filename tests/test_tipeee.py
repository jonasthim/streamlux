import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlux.tipeee import GLib, Soup, TipeeeClient, TipeeeSettings, TipeeeTarget, socket_endpoint


class TipeeeService:
    key = "test+key&with=punctuation"
    account_id = 87
    scene_id = 31
    element_id = 4294967294

    def __init__(self, certificate=None):
        self.http = Soup.Server()
        self.events = []
        self.upgrades = []
        self.requests = []
        self.sockets = []
        self.allow_trigger = True
        self.socket_version = 4
        self.redirect = False
        self.redirect_socket = False
        self.http.add_handler(None, self.request)
        self.http.add_early_handler("/socket.io/", self.check_socket)
        self.http.add_websocket_handler("/socket.io/", None, None, self.socket)
        options = Soup.ServerListenOptions.IPV4_ONLY
        if certificate is not None:
            self.http.set_tls_certificate(certificate)
            options |= Soup.ServerListenOptions.HTTPS
        self.http.listen_local(0, options)
        self.secure = certificate is not None
        self.port = self.http.get_uris()[0].get_port()
        self.address = f"127.0.0.1:{self.http.get_uris()[0].get_port()}"
        self.origin = f"{'https' if self.secure else 'http'}://{self.address}"

    @staticmethod
    def reply(message, payload):
        message.set_status(Soup.Status.OK)
        message.set_response("application/json", Soup.MemoryUse.COPY, json.dumps(payload).encode())

    def request(self, _server, message, path, query):
        self.requests.append(path)
        if path == "/v2.0/site/socket":
            host, port = ("https://127.0.0.1", self.port) if self.secure else ("https://sso-cf.tipeeestream.com", 443)
            self.reply(message, {"datas": {"host": host, "port": str(port)}})
        elif path == "/v1.0/scenes/remote" and self.redirect:
            message.set_redirect(Soup.Status.FOUND, f"{self.origin}/redirect-target")
        elif not query or query.get("apiKey") != self.key:
            message.set_status(Soup.Status.UNAUTHORIZED)
        elif path == "/v1.0/scenes/remote":
            self.reply(message, {"data": {"user": {"id": self.account_id, "username": "Fixture streamer"},
                                         "scenes": [{"id": self.scene_id, "name": "On air", "token": "private-token"}]}})
        elif path == "/v1.0/scenes/private-token":
            actions = [{"code": "trigger"}] if self.allow_trigger else []
            self.reply(message, {"data": {"id": self.scene_id, "items": [
                {"id": self.element_id, "name": "On-screen game overlay", "remote_actions": actions},
                {"id": 38, "name": "Counter", "remote_actions": [{"code": "reset"}]},
            ]}})
        else:
            message.set_status(Soup.Status.NOT_FOUND)

    def check_socket(self, _server, message, _path, query):
        version = int(query.get("EIO", 0))
        self.upgrades.append(version)
        if query.get("access_token") != self.key:
            message.set_status(Soup.Status.FORBIDDEN)
        elif self.redirect_socket:
            message.set_redirect(Soup.Status.FOUND, f"{self.origin}/redirect-target")
        elif version != self.socket_version:
            message.set_status(Soup.Status.BAD_REQUEST)

    def socket(self, _server, _message, _path, conn):
        self.sockets.append(conn)

        def receive(connection, _encoding, data):
            packet = data.get_data().decode()
            if packet == "40":
                connection.send_text('40{"sid":"fixture-namespace"}')
            elif packet.startswith("42"):
                self.events.append(json.loads(packet[2:]))

        conn.connect("message", receive)
        conn.send_text('0{"sid":"fixture-engine","upgrades":[],"pingInterval":25000,"pingTimeout":20000}')
        if self.socket_version == 3:
            conn.send_text("40")

    def install(self):
        if self.secure:
            return (patch("streamlux.tipeee.API_ROOT", self.origin), patch("streamlux.tipeee.SOCKET_DOMAIN", "127.0.0.1"))
        return (
            patch("streamlux.tipeee.API_ROOT", self.origin),
            patch("streamlux.tipeee.socket_endpoint", return_value=f"ws://{self.address}/socket.io/"),
        )


class TipeeeTests(unittest.TestCase):
    def setUp(self):
        self.service = TipeeeService()
        for override in self.service.install():
            override.start()
            self.addCleanup(override.stop)
        self.client = TipeeeClient()
        self.addCleanup(self.service.http.disconnect)
        self.addCleanup(self.client.close)
        self.config = TipeeeSettings(self.service.key)
        self.target = TipeeeTarget(self.service.account_id, self.service.scene_id,
                                    self.service.element_id, "Imported title")

    def call(self, operation, *args, config=None):
        outcome = []
        loop = GLib.MainLoop()

        def done(result, error):
            outcome.append((result, error))
            loop.quit()

        operation(config or self.config, *args, done)
        loop.run()
        self.assertIsNone(self.client.active)
        return outcome[0]

    def test_selects_current_account_element_and_sends_a_single_trigger(self):
        catalog, error = self.call(self.client.catalog)
        self.assertIsNone(error)
        self.assertEqual((catalog.account_id, catalog.username), (87, "Fixture streamer"))
        elements, error = self.call(self.client.elements, catalog, catalog.scenes[0])
        self.assertIsNone(error)
        self.assertEqual([element.item_id for element in elements], [self.service.element_id])
        self.assertEqual(self.call(self.client.trigger, self.target), (elements[0], None))
        self.assertEqual(self.service.upgrades, [4])
        self.assertEqual(self.service.events, [
            ["join-room", {"room": self.service.key, "username": "Fixture streamer"}],
            ["scene-remote-event", {"event": {"action": "trigger", "target_id": self.service.element_id},
                                    "appKey": self.service.key}],
        ])

    def test_lets_legacy_socket_connect_before_emitting_the_trigger(self):
        self.service.socket_version = 3
        result, error = self.call(self.client.trigger, self.target)
        self.assertIsNone(error)
        self.assertEqual(result.item_id, self.service.element_id)
        self.assertEqual(self.service.upgrades, [4, 3])
        self.assertEqual([event[0] for event in self.service.events], ["join-room", "scene-remote-event"])

    def test_rejects_a_foreign_account_removed_trigger_and_redirect_without_sending(self):
        other = TipeeeTarget(self.target.account_id + 1, self.target.scene_id, self.target.item_id, "Other account")
        self.assertEqual(self.call(self.client.trigger, other),
                         (None, "Choose this element again with the current TipeeeStream account"))
        self.service.allow_trigger = False
        self.assertEqual(self.call(self.client.trigger, self.target),
                         (None, "Choose an element with a TipeeeStream trigger"))
        result, error = self.call(self.client.catalog, config=TipeeeSettings("invalid"))
        self.assertIsNone(result)
        self.assertIn("refused access", error)
        self.assertNotIn("invalid", error)
        self.service.redirect = True
        self.assertEqual(self.call(self.client.catalog), (None, "TipeeeStream returned HTTP 302"))
        self.assertNotIn("/redirect-target", self.service.requests)
        self.assertFalse(self.service.upgrades)
        self.assertFalse(self.service.events)

    def test_socket_redirect_does_not_forward_the_connection(self):
        self.service.redirect_socket = True
        result, error = self.call(self.client.trigger, self.target)
        self.assertIsNone(result)
        self.assertEqual(error, "TipeeeStream returned HTTP 302")
        self.assertNotIn("/redirect-target", self.service.requests)
        self.assertEqual(self.service.upgrades, [4])
        self.assertFalse(self.service.events)


class TipeeeSettingsTests(unittest.TestCase):
    def test_api_key_is_saved_as_a_private_local_setting(self):
        config = TipeeeSettings("fixture-key")
        self.assertNotIn(config.api_key, repr(config))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workspace.tipeee.json"
            self.assertEqual(TipeeeSettings.load(path), TipeeeSettings())
            config.save(path)
            self.assertEqual(TipeeeSettings.load(path), config)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_discovery_only_trusts_the_provider_https_origin(self):
        address = "https://sso-cf.tipeeestream.com"
        self.assertEqual(socket_endpoint({"host": address, "port": "443"}),
                         "wss://sso-cf.tipeeestream.com:443/socket.io/")
        for host in ("http://sso-cf.tipeeestream.com", address + ".example.org", address + "@example.org",
                     address + "/login", address + "?redirect=example.org"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                socket_endpoint({"host": host, "port": "443"})
