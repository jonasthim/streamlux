import json
import tempfile
import unittest
from pathlib import Path

from streamlux.obs import (
    CONFIG_EVENTS,
    OUTPUT_EVENTS,
    GLib,
    ObsClient,
    ObsSettings,
    ObsSource,
    Soup,
)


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

    def test_source_visibility_targets_instance_and_stops_on_collection_change(self):
        server = Soup.Server()
        client = ObsClient()
        self.addCleanup(server.disconnect)
        self.addCleanup(client.close)
        configurations = iter(["ok", "different", "replaced", "changing"])
        requests, subscriptions, completed, sockets = [], [], [], []
        loop = GLib.MainLoop()

        def accepted(_server, _message, _path, socket):
            sockets.append(socket)
            scenario = next(configurations)

            def receive(conn, _encoding, data):
                frame = json.loads(bytes(data.get_data()))
                arguments = frame["d"]
                if frame["op"] == 1:
                    subscriptions.append(arguments["eventSubscriptions"])
                    conn.send_text(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
                    return
                operation = arguments["requestType"]
                requests.append((operation, arguments["requestData"]))
                if operation == "GetSceneCollectionList":
                    response = {"currentSceneCollectionName": "Other" if scenario == "different" else "Live"}
                elif operation == "GetGroupSceneItemList":
                    if scenario == "changing":
                        conn.send_text(json.dumps({"op": 5, "d": {"eventType": "CurrentSceneCollectionChanging"}}))
                    response = {"sceneItems": [
                        {"sourceName": "Image", "sceneItemId": 2, "sceneItemEnabled": False},
                        {"sourceName": "New image" if scenario == "replaced" else "Image", "sceneItemId": 3,
                         "sceneItemEnabled": True},
                    ]}
                else:
                    response = {}
                conn.send_text(json.dumps({"op": 7, "d": {
                    "requestType": operation, "requestId": arguments["requestId"],
                    "requestStatus": {"code": 100, "result": True}, "responseData": response,
                }}))

            socket.connect("message", receive)
            socket.send_text(json.dumps({"op": 0, "d": {"rpcVersion": 1}}))

        def done(data, error):
            completed.append((data, error))
            loop.quit()

        server.add_websocket_handler("/", None, ["obswebsocket.json"], accepted)
        server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
        config = ObsSettings(server.get_uris()[0].get_port())
        target = ObsSource("Live", "Overlays", "Image", item_id=3, group=True)
        for expected in [({"sceneItemEnabled": False}, None),
                         (None, "Open the Live scene collection in OBS"),
                         (None, "Image could not be found in Overlays. Choose the source again."),
                         (None, "OBS changed scene collections during the visibility action")]:
            client.set_source_visibility(config, target, "Toggle", done)
            loop.run()
            self.assertEqual(completed[-1], expected)
            self.assertIsNone(client.active)
        self.assertEqual(subscriptions, [CONFIG_EVENTS] * 4)
        self.assertEqual([data for operation, data in requests if operation == "SetSceneItemEnabled"], [
            {"sceneName": "Overlays", "sceneItemId": 3, "sceneItemEnabled": False},
        ])

    def test_stream_controls_wait_for_the_stream_and_skip_redundant_commands(self):
        server = Soup.Server()
        client = ObsClient()
        self.addCleanup(server.disconnect)
        self.addCleanup(client.close)
        loop = GLib.MainLoop()
        sockets, commands, subscriptions, terminal, results = [], [], [], [], []
        active = False

        def accepted(_server, _message, _path, socket):
            sockets.append(socket)

            def receive(conn, _encoding, message):
                nonlocal active
                frame = json.loads(bytes(message.get_data()))
                data = frame["d"]
                if frame["op"] == 1:
                    subscriptions.append(data["eventSubscriptions"])
                    conn.send_text(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
                    return

                def event(event_type, state):
                    conn.send_text(json.dumps({"op": 5, "d": {
                        "eventType": event_type, "eventData": {"outputState": f"OBS_WEBSOCKET_OUTPUT_{state}"},
                    }}))

                command = data["requestType"]
                commands.append(command)
                if command != "GetStreamStatus":
                    active = command == "StartStream" or (command == "ToggleStream" and not active)
                    event("StreamStateChanged", "STARTING" if active else "STOPPING")
                    event("RecordStateChanged", "STARTED" if active else "STOPPED")
                    if active:
                        terminal.append(True)
                        event("StreamStateChanged", "STARTED")
                    else:
                        def stopped():
                            terminal.append(False)
                            event("StreamStateChanged", "STOPPED")
                            return GLib.SOURCE_REMOVE

                        GLib.timeout_add(25, stopped)
                conn.send_text(json.dumps({"op": 7, "d": {
                    "requestType": command, "requestId": data["requestId"],
                    "requestStatus": {"code": 100, "result": True},
                    "responseData": {"outputActive": active} if command in {"GetStreamStatus", "ToggleStream"} else {},
                }}))

            socket.connect("message", receive)
            socket.send_text(json.dumps({"op": 0, "d": {"rpcVersion": 1}}))

        def completed(data, error):
            results.append((data, error, terminal[:]))
            loop.quit()

        server.add_websocket_handler("/", None, ["obswebsocket.json"], accepted)
        server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
        config = ObsSettings(server.get_uris()[0].get_port())
        cases = [
            ("StartStream", True, ["GetStreamStatus", "StartStream"], [True]),
            ("StartStream", True, ["GetStreamStatus"], [True]),
            ("ToggleStream", False, ["ToggleStream"], [True, False]),
            ("StopStream", False, ["GetStreamStatus"], [True, False]),
            ("ToggleStream", True, ["ToggleStream"], [True, False, True]),
            ("StopStream", False, ["GetStreamStatus", "StopStream"], [True, False, True, False]),
        ]
        for operation, active_result, expected_commands, events in cases:
            commands.clear()
            client.request(config, operation, callback=completed)
            loop.run()
            self.assertEqual(commands, expected_commands)
            self.assertEqual(results[-1], ({"outputActive": active_result}, None, events))
            self.assertIsNone(client.active)
        self.assertEqual(subscriptions, [OUTPUT_EVENTS] * len(cases))

    def test_replay_save_waits_for_acknowledgment_and_the_saved_path(self):
        server = Soup.Server()
        client = ObsClient()
        self.addCleanup(server.disconnect)
        self.addCleanup(client.close)
        loop = GLib.MainLoop()
        scenarios = iter(("reply first", "event first", "refused", "invalid path"))
        subscriptions, completed, sockets = [], [], []
        delivered = []
        path = "/tmp/OBS Replay.mkv"

        def accepted(_server, _message, _path, socket):
            sockets.append(socket)
            scenario = next(scenarios)

            def receive(conn, _encoding, message):
                frame = json.loads(bytes(message.get_data()))
                data = frame["d"]
                if frame["op"] == 1:
                    subscriptions.append(data["eventSubscriptions"])
                    conn.send_text(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
                    return

                def reply():
                    delivered.append("reply")
                    status = {"result": True, "code": 100}
                    if scenario == "refused":
                        status = {"result": False, "code": 501}
                    conn.send_text(json.dumps({"op": 7, "d": {
                        "requestType": "SaveReplayBuffer", "requestId": data["requestId"], "requestStatus": status,
                    }}))
                    return GLib.SOURCE_REMOVE

                def saved():
                    delivered.append("file")
                    conn.send_text(json.dumps({"op": 5, "d": {
                        "eventType": "ReplayBufferSaved",
                        "eventData": {"savedReplayPath": "" if scenario == "invalid path" else path},
                    }}))
                    return GLib.SOURCE_REMOVE

                conn.send_text(json.dumps({"op": 5, "d": {
                    "eventType": "RecordStateChanged",
                    "eventData": {"outputState": "OBS_WEBSOCKET_OUTPUT_STOPPED"},
                }}))
                if scenario in {"reply first", "invalid path"}:
                    reply()
                    GLib.timeout_add(25, saved)
                else:
                    saved()
                    GLib.timeout_add(25, reply)

            socket.connect("message", receive)
            socket.send_text(json.dumps({"op": 0, "d": {"rpcVersion": 1}}))

        def done(data, error):
            completed.append((data, error, delivered.copy()))
            loop.quit()

        server.add_websocket_handler("/", None, ["obswebsocket.json"], accepted)
        server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
        config = ObsSettings(server.get_uris()[0].get_port())
        expected = [
            ({"savedReplayPath": path}, None, ["reply", "file"]),
            ({"savedReplayPath": path}, None, ["file", "reply"]),
            (None, "Start the OBS replay buffer before saving a replay", ["file", "reply"]),
            (None, "Received an invalid OBS WebSocket response", ["reply", "file"]),
        ]
        for result in expected:
            delivered.clear()
            client.request(config, "SaveReplayBuffer", callback=done)
            loop.run()
            self.assertEqual(completed[-1], result)
            self.assertIsNone(client.active)
        self.assertEqual(subscriptions, [OUTPUT_EVENTS] * len(expected))
