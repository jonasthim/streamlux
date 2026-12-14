import json
import time
import unittest
from dataclasses import asdict

from streamlux.action_status import ObsStatus
from streamlux.model import Binding, KeyAppearance
from streamlux.obs import GLib, ObsSettings, Soup
from streamlux.obs_compat import OBS_STATE_APPEARANCES, OBS_TARGET_COLLECTION
from streamlux.obs_monitor import FEEDBACK_EVENTS, ObsFeedbackTarget, ObsMonitor


class ObsMonitorTests(unittest.TestCase):
    def test_studio_mode_variants_share_feedback_without_a_scene_collection(self):
        monitor = ObsMonitor(lambda: None)
        self.addCleanup(monitor.close)
        binding = Binding("obs_studio_mode", "Studio on", settings={OBS_STATE_APPEARANCES: True},
                          plugin_alternate=KeyAppearance("Studio off"))
        target = ObsFeedbackTarget.from_binding(binding)
        for kind in ("obs_studio_enable", "obs_studio_disable"):
            self.assertEqual(ObsFeedbackTarget.from_binding(Binding(kind)), target)
        monitor.targets = {target}
        self.assertEqual(target.request, ("GetStudioModeEnabled", ""))
        self.assertFalse(target.collection_bound)
        self.assertIs(target.reading(None, {"studioModeEnabled": 1}), ObsStatus.UNAVAILABLE)
        monitor.readings[target] = target.reading(None, {"studioModeEnabled": False})
        self.assertIs(monitor.status(binding), ObsStatus.STUDIO_MODE_OFF)
        self.assertEqual(monitor.alternate_face(binding), binding.plugin_alternate)
        monitor.event({"eventType": "CurrentSceneCollectionChanging"})
        self.assertIs(monitor.status(binding), ObsStatus.STUDIO_MODE_OFF)
        monitor.event({"eventType": "StudioModeStateChanged"})
        self.assertTrue(monitor.dirty)
        monitor.readings[target] = target.reading(None, {"studioModeEnabled": True})
        self.assertIs(monitor.status(binding), ObsStatus.STUDIO_MODE_ON)
        self.assertIsNone(monitor.alternate_face(binding))

    def test_authored_obs_faces_round_trip_and_keep_the_fallback_until_status_arrives(self):
        binding = Binding("obs_mute", "Mic muted", "Mic", settings={OBS_STATE_APPEARANCES: True},
                          plugin_alternate=KeyAppearance("Mic live"), plugin_initial_state=1)
        restored = Binding.from_data(asdict(binding))
        self.assertEqual(restored, binding)
        monitor = ObsMonitor(lambda: None)
        self.addCleanup(monitor.close)
        target = ObsFeedbackTarget.from_binding(restored)
        self.assertIsNone(monitor.alternate_face(restored))
        monitor.readings[target] = ObsStatus.LIVE
        self.assertEqual(monitor.alternate_face(restored), KeyAppearance("Mic live"))
        monitor.readings[target] = ObsStatus.MUTED
        self.assertIsNone(monitor.alternate_face(restored))
        monitor.readings[target] = ObsStatus.UNAVAILABLE
        self.assertIsNone(monitor.alternate_face(restored))

    def test_legacy_obs_faces_follow_live_state_when_enabled_for_the_binding(self):
        settings = {"elgato_obs": {"action": "com.elgato.streamdeck.obs.scene", "settings": {"sceneId": "original"}}}
        binding = Binding("obs_scene", "Primary", "Studio", settings=settings,
                          plugin_alternate=KeyAppearance("Other appearance"))
        monitor = ObsMonitor(lambda: None)
        self.addCleanup(monitor.close)
        target = ObsFeedbackTarget.from_binding(binding)
        monitor.readings[target] = ObsStatus.OFF_AIR
        self.assertIsNone(monitor.alternate_face(binding))
        settings[OBS_STATE_APPEARANCES] = True
        self.assertEqual(monitor.alternate_face(binding), binding.plugin_alternate)

    def test_output_events_keep_paused_recording_and_survive_a_collection_change(self):
        monitor = ObsMonitor(lambda: None)
        self.addCleanup(monitor.close)
        record = Binding("obs_record", "Recording", settings={OBS_STATE_APPEARANCES: True},
                         plugin_alternate=KeyAppearance("Stopped"))
        scene = Binding("obs_scene", "Studio", "Studio", settings={OBS_TARGET_COLLECTION: "Live"})
        recording_target = ObsFeedbackTarget.from_binding(record)
        scene_target = ObsFeedbackTarget.from_binding(scene)
        monitor.targets = {recording_target, scene_target}
        request = recording_target.request
        monitor.pending = "older-state", [request]
        monitor.event({"eventType": "RecordStateChanged", "eventData": {
            "outputState": "OBS_WEBSOCKET_OUTPUT_PAUSED", "outputActive": False,
        }})
        monitor.snapshot_received({"requestId": "older-state", "results": [{
            "requestType": request[0], "requestStatus": {"result": True},
            "responseData": {"outputActive": True, "outputPaused": False},
        }]})
        self.assertIs(monitor.status(record), ObsStatus.RECORDING_PAUSED)
        self.assertIsNone(monitor.alternate_face(record))
        monitor.event({"eventType": "CurrentSceneCollectionChanging"})
        self.assertIs(monitor.status(scene), ObsStatus.UNAVAILABLE)
        self.assertIs(monitor.status(record), ObsStatus.RECORDING_PAUSED)
        monitor.event({"eventType": "CurrentSceneCollectionChanged"})
        self.assertIs(monitor.status(record), ObsStatus.RECORDING_PAUSED)
        monitor.event({"eventType": "RecordStateChanged", "eventData": {
            "outputState": "OBS_WEBSOCKET_OUTPUT_STOPPED", "outputActive": False,
        }})
        self.assertIs(monitor.status(record), ObsStatus.RECORDING_STOPPED)
        self.assertEqual(monitor.alternate_face(record), record.plugin_alternate)

    def test_output_actions_share_their_status_and_ignore_the_scene_collection(self):
        for kinds, request, on, off in (
            (("obs_record",), "GetRecordStatus", ObsStatus.RECORDING, ObsStatus.RECORDING_STOPPED),
            (("obs_stream", "obs_stream_start", "obs_stream_stop"), "GetStreamStatus", ObsStatus.STREAMING,
             ObsStatus.STREAM_STOPPED),
            (("obs_replay_start", "obs_replay_stop", "obs_replay_save"), "GetReplayBufferStatus", ObsStatus.REPLAY_ACTIVE,
             ObsStatus.REPLAY_STOPPED),
        ):
            targets = {ObsFeedbackTarget.from_binding(Binding(kind)) for kind in kinds}
            target, = targets
            self.assertEqual(target.request, (request, ""))
            self.assertIs(target.reading(None, {"outputActive": True}), on)
            self.assertIs(target.reading(None, {"outputActive": False}), off)
        record = ObsFeedbackTarget.from_binding(Binding("obs_record"))
        self.assertIs(record.reading(None, {"outputActive": True, "outputPaused": True}), ObsStatus.RECORDING_PAUSED)
        stream = ObsFeedbackTarget.from_binding(Binding("obs_stream"))
        self.assertIs(stream.reading(None, {"outputActive": True, "outputReconnecting": True}),
                      ObsStatus.STREAM_RECONNECTING)

    def wait_until(self, condition):
        context = GLib.MainContext.default()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if condition():
                return
            time.sleep(.002)
        self.fail("OBS feedback did not reach the expected state")

    def test_discards_stale_snapshots_and_pauses_during_collection_change(self):
        server = Soup.Server()
        self.addCleanup(server.disconnect)
        frames, snapshots, sockets = [], [], []
        monitor = ObsMonitor(lambda: snapshots.append(monitor.readings.copy()))
        self.addCleanup(monitor.close)

        def accepted(_server, _message, _path, socket):
            sockets.append(socket)

            def receive(conn, _encoding, raw):
                frame = json.loads(bytes(raw.get_data()))
                frames.append((conn, frame))
                if frame["op"] == 1:
                    conn.send_text(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))

            socket.connect("message", receive)
            socket.send_text(json.dumps({"op": 0, "d": {"rpcVersion": 1}}))

        def event(socket, kind, details=None):
            socket.send_text(json.dumps({"op": 5, "d": {"eventType": kind, "eventData": details or {}}}))

        def reply(socket, frame, collection, scene):
            data = frame["d"]
            self.assertEqual([request["requestType"] for request in data["requests"]],
                             ["GetSceneCollectionList", "GetSceneList"])
            results = [{"requestType": kind, "requestStatus": {"code": 100, "result": True}, "responseData": response}
                       for kind, response in (
                           ("GetSceneCollectionList", {"currentSceneCollectionName": collection}),
                           ("GetSceneList", {"currentProgramSceneName": scene, "scenes": [{"sceneName": "Studio"}]}),
                       )]
            socket.send_text(json.dumps({"op": 9, "d": {"requestId": data["requestId"], "results": results}}))

        server.add_websocket_handler("/", None, ["obswebsocket.json"], accepted)
        server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
        config = ObsSettings(server.get_uris()[0].get_port())
        binding = Binding("obs_scene", "Studio", "Studio", settings={OBS_TARGET_COLLECTION: "Live"})
        target = ObsFeedbackTarget.from_binding(binding)
        monitor.watch(config, {target})
        self.wait_until(lambda: len(frames) == 2)
        self.assertEqual(frames[0][1]["d"]["eventSubscriptions"], FEEDBACK_EVENTS)
        socket, initial = frames[-1]
        event(socket, "CurrentSceneCollectionChanging")
        reply(socket, initial, "Live", "Studio")
        self.wait_until(lambda: monitor.changing_collection and monitor.status(binding) is ObsStatus.UNAVAILABLE)
        event(socket, "CurrentProgramSceneChanged", {"sceneName": "Studio"})
        checked = []
        GLib.timeout_add(60, lambda: checked.append(True))
        self.wait_until(lambda: checked)
        self.assertIsNone(monitor.refresh_source)
        self.assertEqual(len(frames), 2)

        event(socket, "CurrentSceneCollectionChanged", {"sceneCollectionName": "Other"})
        self.wait_until(lambda: len(frames) == 3)
        reply(socket, frames[-1][1], "Other", "Studio")
        self.wait_until(lambda: monitor.pending is None)
        self.assertIs(monitor.status(binding), ObsStatus.UNAVAILABLE)

        event(socket, "CurrentSceneCollectionChanged", {"sceneCollectionName": "Live"})
        self.wait_until(lambda: len(frames) == 4)
        event(socket, "CurrentProgramSceneChanged", {"sceneName": "Break"})
        reply(socket, frames[-1][1], "Live", "Studio")
        self.wait_until(lambda: len(frames) == 5)
        reply(socket, frames[-1][1], "Live", "Break")
        self.wait_until(lambda: monitor.status(binding) is ObsStatus.OFF_AIR)
        self.assertEqual(snapshots, [{target: ObsStatus.UNAVAILABLE}, {target: ObsStatus.OFF_AIR}])
        self.assertEqual([frame["op"] for _, frame in frames], [1, 8, 8, 8, 8])
        monitor.watch(config, set())
        self.assertIsNone(monitor.socket)
        self.assertIsNone(monitor.status(binding))

    def test_source_feedback_requires_a_matching_item_and_collection(self):
        binding = Binding("obs_source", "Overlay", "Overlay", settings={
            "obs_collection": "Shows", "obs_container": "Group", "obs_item_id": 4, "obs_group": True,
        })
        target = ObsFeedbackTarget.from_binding(binding)
        self.assertEqual(target.request, ("GetGroupSceneItemList", "Group"))
        response = {"sceneItems": [{"sourceName": "Overlay", "sceneItemId": 4, "sceneItemEnabled": True}]}
        self.assertIs(target.reading("Shows", response), ObsStatus.SHOWN)
        self.assertIs(target.reading("Other", response), ObsStatus.UNAVAILABLE)
        response["sceneItems"][0]["sourceName"] = "Different overlay"
        self.assertIs(target.reading("Shows", response), ObsStatus.UNAVAILABLE)
