import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlux.obs import (
    CONFIG_EVENTS,
    OUTPUT_EVENTS,
    GLib,
    ObsClient,
    ObsRequest,
    ObsSettings,
    ObsSource,
    Soup,
)
from streamlux.obs_compat import ClassicObsTarget


class ObsTests(unittest.TestCase):
    def test_studio_take_waits_for_the_cursor_after_program_changes(self):
        server = Soup.Server()
        client = ObsClient()
        self.addCleanup(server.disconnect)
        self.addCleanup(client.close)
        loop = GLib.MainLoop()
        sockets, operations, results = [], [], []
        cursor_values = iter((1, 0.1, 0.9, 1, 0.5))

        def accepted(_server, _message, _path, socket):
            sockets.append(socket)

            def receive(conn, _encoding, message):
                frame = json.loads(bytes(message.get_data()))
                request = frame["d"]
                if frame["op"] == 1:
                    conn.send_text(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
                    return
                name = request["requestType"]
                operations.append(name)
                response = {
                    "GetStudioModeEnabled": {"studioModeEnabled": True},
                    "GetCurrentPreviewScene": {"currentPreviewSceneName": "Interview"},
                    "GetCurrentProgramScene": {"currentProgramSceneName": "Interview"},
                }.get(name, {})
                if name == "GetCurrentSceneTransitionCursor":
                    response["transitionCursor"] = next(cursor_values)
                conn.send_text(json.dumps({"op": 7, "d": {
                    "requestType": name, "requestId": request["requestId"],
                    "requestStatus": {"code": 100, "result": True}, "responseData": response,
                }}))

            socket.connect("message", receive)
            socket.send_text(json.dumps({"op": 0, "d": {"rpcVersion": 1}}))

        def done(data, error):
            results.append((data, error))
            loop.quit()

        server.add_websocket_handler("/", None, ["obswebsocket.json"], accepted)
        server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
        config = ObsSettings(server.get_uris()[0].get_port())
        cursor_request = "GetCurrentSceneTransitionCursor"
        for _ in range(2):
            client.take_preview_live(config, done)
            loop.run()
            self.assertIsNone(client.active)
        preflight = ["GetStudioModeEnabled", "GetCurrentPreviewScene", cursor_request]
        self.assertEqual(operations, [
            *preflight, "TriggerStudioModeTransition", *([cursor_request] * 3), "GetCurrentProgramScene", *preflight,
        ])
        self.assertEqual(results, [
            ({"currentProgramSceneName": "Interview"}, None), (None, "Wait for the current OBS transition to finish"),
        ])

    def test_password_is_saved_with_user_only_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "obs.json"
            self.assertEqual(ObsSettings.load(path), ObsSettings())
            path.write_text('{"port": 4460, "password": "test-password"}')
            self.assertEqual(ObsSettings.load(path), ObsSettings(4460, "test-password"))
            config = ObsSettings(4460, "test-password", directory)
            config.save(path)
            self.assertEqual(ObsSettings.load(path), config)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_scene_return_uses_current_program_scene_and_refuses_invalid_targets(self):
        server = Soup.Server()
        client = ObsClient()
        self.addCleanup(server.disconnect)
        self.addCleanup(client.close)
        loop = GLib.MainLoop()
        scenes = iter(("Show", "Other scene", None, "Show"))
        results, applied, sockets = [], [], []

        def accepted(_server, _message, _path, socket):
            sockets.append(socket)
            current = next(scenes)

            def receive(conn, _encoding, message):
                frame = json.loads(bytes(message.get_data()))
                data = frame["d"]
                if frame["op"] == 1:
                    conn.send_text(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
                    return
                name = data["requestType"]
                status = {"code": 100, "result": True}
                if name == "GetCurrentProgramScene":
                    reply = {"currentProgramSceneName": current}
                else:
                    reply = {}
                    target = data["requestData"]["sceneName"]
                    if target == "Deleted scene":
                        status = {"code": 600, "result": False, "comment": "No scene named Deleted scene"}
                    else:
                        applied.append(target)
                conn.send_text(json.dumps({"op": 7, "d": {
                    "requestType": name, "requestId": data["requestId"],
                    "requestStatus": status, "responseData": reply,
                }}))

            socket.connect("message", receive)
            socket.send_text(json.dumps({"op": 0, "d": {"rpcVersion": 1}}))

        def done(data, error):
            results.append((data, error, applied.copy()))
            loop.quit()

        server.add_websocket_handler("/", None, ["obswebsocket.json"], accepted)
        server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
        config = ObsSettings(server.get_uris()[0].get_port())
        for return_scene in ("Capture", "Capture", "Capture", "Deleted scene"):
            client.switch_program_scene(config, "Show", return_scene, done)
            loop.run()
            self.assertIsNone(client.active)
        self.assertEqual(results, [
            ({"sceneName": "Capture"}, None, ["Capture"]),
            ({"sceneName": "Show"}, None, ["Capture", "Show"]),
            (None, "Received an invalid OBS WebSocket response", ["Capture", "Show"]),
            (None, "OBS refused SetCurrentProgramScene. No scene named Deleted scene", ["Capture", "Show"]),
        ])

    def test_screenshot_uses_program_scene_and_returns_only_a_written_file(self):
        server = Soup.Server()
        client = ObsClient()
        self.addCleanup(server.disconnect)
        self.addCleanup(client.close)
        loop = GLib.MainLoop()
        requests, results, sockets = [], [], []
        scenarios = iter(("saved", "saved", "missing", "no scene", "no folder"))

        def accepted(_server, _message, _path, socket):
            sockets.append(socket)
            scenario = next(scenarios)

            def receive(conn, _encoding, message):
                frame = json.loads(bytes(message.get_data()))
                data = frame["d"]
                if frame["op"] == 1:
                    conn.send_text(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
                    return
                name, arguments = data["requestType"], data["requestData"]
                requests.append((name, arguments))
                response = {}
                if name == "GetCurrentProgramScene":
                    response["currentProgramSceneName"] = None if scenario == "no scene" else "On air"
                elif scenario == "saved":
                    Path(arguments["imageFilePath"]).write_bytes(b"fixture")
                conn.send_text(json.dumps({"op": 7, "d": {
                    "requestType": name, "requestId": data["requestId"],
                    "requestStatus": {"code": 100, "result": True}, "responseData": response,
                }}))

            socket.connect("message", receive)
            socket.send_text(json.dumps({"op": 0, "d": {"rpcVersion": 1}}))

        def done(data, error):
            results.append((data, error))
            loop.quit()

        server.add_websocket_handler("/", None, ["obswebsocket.json"], accepted)
        server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
        port = server.get_uris()[0].get_port()
        with tempfile.TemporaryDirectory() as directory:
            config = ObsSettings(port, screenshot_folder=directory)
            absent = ObsSettings(port, screenshot_folder=str(Path(directory) / "missing"))
            for settings in (config, config, config, config, absent):
                client.save_program_screenshot(settings, done)
                loop.run()
                self.assertIsNone(client.active)
            self.assertEqual([name for name, _ in requests], [
                "GetCurrentProgramScene", "SaveSourceScreenshot",
                "GetCurrentProgramScene", "SaveSourceScreenshot",
                "GetCurrentProgramScene", "SaveSourceScreenshot",
                "GetCurrentProgramScene", "GetCurrentProgramScene",
            ])
            targets = [args for name, args in requests if name == "SaveSourceScreenshot"]
            paths = [Path(target["imageFilePath"]) for target in targets]
            self.assertEqual(len(set(paths)), 3)
            for target, path in zip(targets, paths):
                self.assertEqual((target["sourceName"], target["imageFormat"]), ("On air", "png"))
                self.assertEqual((path.parent, path.suffix), (Path(directory), ".png"))
            for result, path in zip(results[:2], paths[:2]):
                self.assertTrue(path.is_file())
                self.assertEqual(result, ({"savedScreenshotPath": str(path)}, None))
            self.assertEqual(results[2], (None, f"Could not verify the OBS screenshot at {paths[2]}"))
            self.assertEqual(results[3], (None, "Received an invalid OBS WebSocket response"))
            self.assertEqual(results[4], (None, f"Choose an existing OBS screenshot folder. {absent.screenshot_folder} is unavailable."))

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

    def test_original_obs_match_and_activation_check_the_collection(self):
        server = Soup.Server()
        client = ObsClient()
        self.addCleanup(server.disconnect)
        self.addCleanup(client.close)
        loop = GLib.MainLoop()
        requests, subscriptions, completed, sockets = [], [], [], []
        scenarios = iter(("normal", "normal", "normal", "ambiguous", "missing", "wrong", "changing",
                          "wrong", "normal", "changing", "normal"))

        def accepted(_server, _message, _path, socket):
            sockets.append(socket)
            scenario = next(scenarios)

            def receive(conn, _encoding, raw):
                frame = json.loads(bytes(raw.get_data()))
                data = frame["d"]
                if frame["op"] == 1:
                    subscriptions.append(data["eventSubscriptions"])
                    conn.send_text(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
                    return
                operation = data["requestType"]
                requests.append((operation, data["requestData"]))
                response = {
                    "GetSceneCollectionList": {"currentSceneCollectionName": "Other" if scenario == "wrong" else "Live"},
                    "GetSceneList": {"scenes": [{"sceneName": "Studio"}]},
                    "GetInputList": {"inputs": [{"inputName": "mic" if scenario == "missing" else "Mic"}]},
                    "GetSceneItemList": {"sceneItems": [
                        {"sourceName": "Overlay", "sceneItemId": 21, "sceneItemEnabled": True},
                        {"sourceName": "Overlay" if scenario == "ambiguous" else "Other", "sceneItemId": 22,
                         "sceneItemEnabled": False},
                    ]},
                    "GetCurrentProgramScene": {"currentProgramSceneName": "Studio"},
                    "ToggleInputMute": {"inputMuted": True},
                }.get(operation, {})
                if scenario == "changing" and operation in {"GetSceneList", "GetCurrentProgramScene"}:
                    conn.send_text(json.dumps({"op": 5, "d": {"eventType": "CurrentSceneCollectionChanging"}}))
                conn.send_text(json.dumps({"op": 7, "d": {
                    "requestType": operation, "requestId": data["requestId"],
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
        scene = ClassicObsTarget("obs_scene", "Live", "Studio", "")
        mic = ClassicObsTarget("obs_mute", "Live", "Studio", "Mic")
        overlay = ClassicObsTarget("obs_source", "Live", "Studio", "Overlay")
        for target, expected, operations in (
            (scene, ("Studio", None), ["GetSceneList"]),
            (mic, ("Mic", None), ["GetInputList"]),
            (overlay, (ObsSource("Live", "Studio", "Overlay", item_id=21), None), ["GetSceneItemList"]),
            (overlay, (None, "Overlay has multiple matches in Studio. Choose the target manually."), ["GetSceneItemList"]),
            (mic, (None, "Mic was not found in Live. Choose the target manually."), ["GetInputList"]),
            (scene, (None, "Open the Live scene collection in OBS"), []),
            (scene, (None, "OBS changed scene collections during the request"), ["GetSceneList"]),
        ):
            requests.clear()
            client.match_classic_target(config, target, done)
            loop.run()
            self.assertEqual(completed[-1], expected)
            self.assertEqual([name for name, _ in requests], ["GetSceneCollectionList", *operations])
        for expected, operations in (
            ((None, "Open the Live scene collection in OBS"), []),
            (({"inputMuted": True}, None), [("ToggleInputMute", {"inputName": "Mic"})]),
        ):
            requests.clear()
            client.request(config, "ToggleInputMute", {"inputName": "Mic"}, done, collection="Live")
            loop.run()
            self.assertEqual(completed[-1], expected)
            self.assertEqual(requests, [("GetSceneCollectionList", {}), *operations])
        for expected, operations in (
            ((None, "OBS changed scene collections during the request"), []),
            (({"sceneName": "Break"}, None), [("SetCurrentProgramScene", {"sceneName": "Break"})]),
        ):
            requests.clear()
            client.switch_program_scene(config, "Studio", "Break", done, collection="Live")
            loop.run()
            self.assertEqual(completed[-1], expected)
            self.assertEqual(requests, [("GetSceneCollectionList", {}), ("GetCurrentProgramScene", {}), *operations])
        self.assertEqual(subscriptions, [CONFIG_EVENTS] * 11)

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

    def test_replay_toggle_uses_the_confirmed_start_and_stop_commands(self):
        client = ObsClient()
        self.addCleanup(client.close)
        for active, command, terminal in ((False, "StartReplayBuffer", "STARTED"), (True, "StopReplayBuffer", "STOPPED")):
            with self.subTest(command=command), patch.object(client, "send_request") as send, patch.object(client, "finish") as finish:
                request = ObsRequest(client, ObsSettings(), "GetReplayBufferStatus", {},
                                     output_command="ToggleReplayBuffer")
                client.output_reply(request, {"outputActive": active})
                self.assertEqual(request.name, command)
                send.assert_called_once_with(request)
                client.output_reply(request, {})
                finish.assert_not_called()
                client.output_changed(request, {
                    "eventType": "ReplayBufferStateChanged",
                    "eventData": {"outputState": f"OBS_WEBSOCKET_OUTPUT_{terminal}"},
                })
                finish.assert_called_once_with(request, data={"outputActive": not active})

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
