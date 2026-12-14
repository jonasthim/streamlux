import json
import unittest

from streamlux.actions import command
from streamlux.audio_devices import PlaybackStream, pipewire_graph, playback_applications, volume_dial_bindings
from streamlux.audio_monitor import AudioReading, audio_title, summarize_application
from streamlux.model import Binding


class PlaybackApplicationsTest(unittest.TestCase):
    def test_pipewire_snapshot_applies_changes_and_removals_from_consecutive_batches(self):
        clients = [{"id": 20, "type": "PipeWire:Interface:Client", "info": {"props": {"application.id": "player"}}}]
        streams = [
            {"id": node, "type": "PipeWire:Interface:Node",
             "info": {"props": {"media.class": "Stream/Output/Audio", "client.id": 20}}}
            for node in (40, 41)
        ]
        changed = {**streams[1], "info": {**streams[1]["info"], "params": {"Props": [{"mute": True}]}}}
        output = json.dumps(clients + streams) + "\n" + json.dumps([{"id": 40, "info": None}, changed])
        target = playback_applications(pipewire_graph(output))["id:player"]
        self.assertEqual(target.streams, [PlaybackStream(41, True)])

    def test_volume_dial_assigns_both_turns_and_mutes_the_same_target(self):
        controls = volume_dial_bindings(Binding("volume", "System sound", "5"))
        self.assertEqual(command(controls["cw"], 2)[-1], "10%+")
        self.assertEqual(command(controls["ccw"], -1)[-1], "5%-")
        self.assertEqual(command(controls["press"], 1), ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"])
        for kind, target in (("audio_device", "sink"), ("audio_app", "id:test.player")):
            controls = volume_dial_bindings(Binding(kind, "Sound", "3", settings={
                "audio_operation": "adjust", "audio_target": target,
            }))
            self.assertEqual(controls["cw"], controls["ccw"])
            self.assertEqual(controls["press"].settings, {"audio_operation": "toggle", "audio_target": target})
            controls["cw"].settings["audio_target"] = "new target"
            self.assertEqual(controls["ccw"].settings["audio_target"], target)
            self.assertEqual(controls["press"].settings["audio_target"], target)

    def test_grouping_uses_app_id_or_client_identity_and_excludes_capture(self):
        def client(object_id, **props):
            return {"id": object_id, "type": "PipeWire:Interface:Client", "info": {"props": props}}

        def stream(object_id, client_id, *, app_id="", capture=False, muted=None):
            props = {"client.id": client_id, "media.class": "Stream/Input/Audio" if capture else "Stream/Output/Audio"}
            if app_id:
                props["application.id"] = app_id
            info = {"props": props, "params": {"Props": [{"mute": muted}]}}
            return {"id": object_id, "type": "PipeWire:Interface:Node", "info": info}

        graph = [
            client(1, **{"application.id": "org.streamlux.Player", "application.name": "Player"}),
            client(2, **{"application.process.binary": "bin", "application.name": "Player"}),
            client(3, **{"application.process.binary": "bin", "application.name": "Recorder"}),
            stream(10, 1, muted=False),
            stream(11, 2, app_id="org.streamlux.Player", muted=True),
            stream(12, 1, capture=True, muted=True),
            stream(13, 2, muted=False),
            stream(14, 3, muted=True),
            stream(15, 999),
        ]
        apps = playback_applications(graph)
        self.assertEqual(len(apps), 3)
        self.assertEqual(apps["id:org.streamlux.Player"].streams,
                         [PlaybackStream(10, False), PlaybackStream(11, True)])
        fallback = next(item for item in apps.values() if item.detail == "bin" and item.label == "Player")
        self.assertEqual(fallback.streams, [PlaybackStream(13, False)])

    def test_application_readout_matches_wireplumber_and_keeps_mixed_levels(self):
        graph = []
        for node, muted, channels in ((1, False, [.125, .512]), (2, True, [.343, .343])):
            props = {"media.class": "Stream/Output/Audio", "application.id": "org.streamlux.Player"}
            mixer = {"mute": muted, "volume": 1.0, "channelVolumes": channels}
            graph.append({"id": node, "type": "PipeWire:Interface:Node",
                          "info": {"props": props, "params": {"Props": [mixer]}}})
        reading = summarize_application(playback_applications(graph)["id:org.streamlux.Player"])
        self.assertEqual(reading, AudioReading("Some muted", "amber", "50–70%", 70))

    def test_audio_title_flattens_multiline_binding_labels(self):
        self.assertEqual(audio_title(Binding("audio_app", "Music\nplayer")), "Music player")
