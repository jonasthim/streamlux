import json
import tempfile
import unittest
from pathlib import Path

from streamlux.obs import OUTPUT_EVENTS, GLib, ObsClient, ObsSettings, Soup


class ObsTests(unittest.TestCase):
    def test_password_is_saved_with_user_only_permissions(self):
        config = ObsSettings(4460, "test-password")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "obs.json"
            self.assertEqual(ObsSettings.load(path), ObsSettings())
            config.save(path)
            self.assertEqual(ObsSettings.load(path), config)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_authenticated_requests_wait_for_obs_acknowledgment(self):
        server = Soup.Server()
        client = ObsClient()
        self.addCleanup(server.disconnect)
        self.addCleanup(client.close)
        frames = []
        results = []
        sockets = []
        recorded = []
        input_states = iter([True, False, "invalid"])
        loop = GLib.MainLoop()

        def accepted(_server, _message, _path, socket):
            sockets.append(socket)
            def receive(conn, _encoding, data):
                frame = json.loads(bytes(data.get_data()))
                frames.append(frame)
                if frame["op"] == 1:
                    conn.send_text(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
                else:
                    request = frame["d"]
                    toggle = request["requestType"] == "ToggleRecord"
                    response = {"outputActive": True} if toggle else {}
                    if request["requestType"] == "ToggleInputMute":
                        response = {"inputMuted": next(input_states)}
                    conn.send_text(json.dumps({"op": 7, "d": {
                        "requestId": request["requestId"], "requestType": request["requestType"],
                        "requestStatus": {"code": 100, "result": True},
                        "responseData": response,
                    }}))
                    if toggle:
                        def confirm():
                            recorded.append("started")
                            conn.send_text(json.dumps({"op": 5, "d": {
                                "eventType": "RecordStateChanged",
                                "eventData": {"outputActive": True, "outputState": "OBS_WEBSOCKET_OUTPUT_STARTED"},
                            }}))
                            return False

                        conn.send_text(json.dumps({"op": 5, "d": {
                            "eventType": "RecordStateChanged",
                            "eventData": {"outputActive": True, "outputState": "OBS_WEBSOCKET_OUTPUT_STARTING"},
                        }}))
                        GLib.timeout_add(25, confirm)

            socket.connect("message", receive)
            socket.send_text(json.dumps({"op": 0, "d": {"rpcVersion": 1, "authentication": {
                "salt": "test-salt", "challenge": "test-challenge",
            }}}))

        def completed(data, error):
            results.append((data, error))
            loop.quit()

        server.add_websocket_handler("/", None, ["obswebsocket.json"], accepted)
        server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
        config = ObsSettings(server.get_uris()[0].get_port(), "test-password")
        client.request(config, "SetCurrentProgramScene", {"sceneName": "Test"}, completed)
        with self.assertRaisesRegex(ValueError, "already in progress"):
            client.request(config, "ToggleRecord")
        loop.run()
        self.assertEqual(results, [({}, None)], frames)
        self.assertEqual(frames[0], {"op": 1, "d": {
            "rpcVersion": 1, "eventSubscriptions": 0,
            "authentication": "zBIloly70ANx+T9nUkQVuTCqTUuHtfrqEdn8XDQ3m/s=",
        }})
        self.assertEqual(frames[1]["op"], 6)
        self.assertEqual(frames[1]["d"]["requestType"], "SetCurrentProgramScene")
        self.assertEqual(frames[1]["d"]["requestData"], {"sceneName": "Test"})
        self.assertIsNone(client.active)
        frames.clear()
        results.clear()
        client.request(config, "ToggleRecord", callback=completed)
        loop.run()
        self.assertEqual(frames[0]["d"]["eventSubscriptions"], OUTPUT_EVENTS)
        self.assertEqual(recorded, ["started"])
        self.assertEqual(results, [({"outputActive": True}, None)])
        frames.clear()
        results.clear()
        for expected in [({"inputMuted": True}, None), ({"inputMuted": False}, None),
                         (None, "Received an invalid OBS WebSocket response")]:
            client.request(config, "ToggleInputMute", {"inputName": "Mic/Aux"}, completed)
            loop.run()
            self.assertEqual(results[-1], expected)
            self.assertEqual(frames[-1]["d"]["requestData"], {"inputName": "Mic/Aux"})
            self.assertIsNone(client.active)
