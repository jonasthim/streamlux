import json
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlux.actions import command
from streamlux.audio_devices import (
    OUTPUT_CYCLE,
    AudioDevices,
    AudioNode,
    PlaybackStream,
    missing_volume_turn,
    pipewire_graph,
    playback_applications,
    read_device_volume,
    volume_dial_bindings,
)
from streamlux.audio_monitor import (
    CHECKING,
    CHOOSE_DEVICE,
    UNAVAILABLE,
    AudioMonitor,
    AudioReading,
    audio_key_title,
    audio_reading,
    audio_target,
    audio_title,
    dial_audio_binding,
    summarize_application,
)
from streamlux.dial_presentation import dial_trigger_label
from streamlux.hardware import paint_key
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

    def test_fill_volume_dial_only_with_an_unused_turn(self):
        volume = Binding("volume", "System sound", "5")
        self.assertEqual(missing_volume_turn({"cw": volume, "press": Binding("mute", "Keep mute")}), ("ccw", volume))
        for kind in ("audio_device", "audio_app"):
            adjustment = Binding(kind, "Sound", "-3", settings={"audio_operation": "adjust", "audio_target": "audio"})
            self.assertEqual(missing_volume_turn({"cw": Binding(), "ccw": adjustment}), ("cw", adjustment))
            adjustment.settings["audio_reassign"] = True
            self.assertIsNone(missing_volume_turn({"ccw": adjustment}))
        for press in (Binding("clock"), Binding("plugin")):
            self.assertIsNone(missing_volume_turn({"cw": volume, "press": press}))
        self.assertIsNone(missing_volume_turn({"cw": volume, "ccw": Binding("brightness", value="10")}))
        self.assertIsNone(missing_volume_turn({"ccw": Binding("volume", value="invalid")}))
        self.assertIsNone(missing_volume_turn({"cw": Binding("audio_device", value="20", settings={"audio_operation": "set"})}))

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

    def test_monitor_reports_running_playback_even_when_muted(self):
        changes = []
        monitor = AudioMonitor(lambda: changes.append(monitor.playing))
        monitor.discover = True
        props = {"media.class": "Stream/Output/Audio", "application.id": "org.streamlux.Player"}
        node = {"id": 10, "type": "PipeWire:Interface:Node",
                "info": {"props": props, "state": "running", "params": {"Props": [{"mute": True}]}}}
        monitor.apply_batch([node])
        monitor.publish_graph()
        self.assertEqual(monitor.playing, {"id:org.streamlux.Player"})
        monitor.apply_batch([{**node, "info": {**node["info"], "state": "idle"}}])
        monitor.publish_graph()
        self.assertEqual(changes, [{"id:org.streamlux.Player"}, set()])
        self.assertIn("id:org.streamlux.Player", monitor.applications)

    def test_audio_title_flattens_multiline_binding_labels(self):
        self.assertEqual(audio_title(Binding("audio_app", "Music\nplayer")), "Music player")

    def test_device_titles_identify_saved_and_older_named_targets(self):
        binding = Binding("audio_device", value="5", settings={"audio_kind": "output",
                          "audio_target": "desk-sink", "audio_operation": "adjust"})
        self.assertEqual(audio_title(binding), "desk-sink")
        binding.settings["audio_label"] = "Desk\n speakers"
        self.assertEqual(audio_title(binding), "Desk speakers")
        self.assertEqual(audio_key_title(binding), "Raise Desk speakers")
        self.assertEqual(dial_trigger_label(binding, "ccw"), "−5% · Desk speakers")
        binding.title = "Near field"
        self.assertEqual(audio_title(binding), "Near field")
        binding.title = ""
        binding.settings["audio_target"] = ""
        self.assertEqual(audio_title(binding), "Output volume")
        self.assertEqual(audio_key_title(binding), "Raise output")

    def test_device_keys_and_dials_read_only_the_assigned_target(self):
        system = Binding("volume")
        mute = Binding("mute")
        microphone = Binding("audio_device", settings={"audio_kind": "input", "audio_target": "microphone"})
        self.assertEqual(audio_target(system), ("output", ""))
        self.assertEqual(audio_target(mute), ("output", ""))
        self.assertEqual(audio_target(microphone), ("input", "microphone"))
        self.assertEqual(audio_reading(system, {}), CHECKING)
        self.assertEqual(audio_reading(microphone, {}), CHECKING)
        levels = {("input", "microphone"): AudioReading("Muted", "amber", "35%", 35),
                  ("output", ""): AudioReading("84%", "mint", level=84)}
        self.assertEqual(audio_reading(microphone, levels), levels[("input", "microphone")])
        self.assertEqual(audio_reading(system, levels), levels[("output", "")])
        self.assertEqual(audio_reading(mute, levels), levels[("output", "")])
        self.assertIs(dial_audio_binding([microphone, microphone, microphone]), microphone)
        self.assertIsNone(dial_audio_binding([microphone, system, system]))
        microphone.settings["audio_reassign"] = True
        self.assertEqual(audio_reading(microphone, levels), CHOOSE_DEVICE)

    def test_device_key_uses_operation_caption_when_a_title_is_absent(self):
        key = Binding("audio_device", value="-5", settings={"audio_kind": "output", "audio_operation": "adjust"})
        self.assertEqual(audio_key_title(key), "Lower output")
        key.settings.update(audio_kind="input", audio_operation="toggle")
        self.assertEqual(audio_key_title(key), "Mute input")
        key.title = "Desk microphone"
        self.assertEqual(audio_key_title(key), "Desk microphone")
        self.assertEqual(audio_key_title(Binding("volume", value="5")), "Volume up")
        self.assertEqual(audio_key_title(Binding("volume", value="-5")), "Volume down")
        self.assertEqual(audio_key_title(Binding("mute")), "Toggle mute")
        self.assertEqual(audio_key_title(Binding("volume", "Quiet", "-5")), "Quiet")

    def test_output_cycle_uses_default_sink_and_live_device_names(self):
        outputs = [
            {"id": identity, "type": "PipeWire:Interface:Node", "info": {"props": {
                "media.class": media_class, "node.name": name, "node.description": label,
            }}}
            for identity, media_class, name, label in (
                (40, "Audio/Sink", "hdmi", "Display"), (41, "Audio/Sink", "usb", "Speakers"),
                (42, "Audio/Source", "capture", "Microphone"), (43, "Audio/Sink", "jack", "Headphones"),
            )
        ]
        metadata = {"id": 44, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"},
                    "metadata": [{"subject": 0, "key": "default.audio.sink", "value": {"name": "hdmi"}}]}
        binding = Binding(OUTPUT_CYCLE)
        monitor = AudioMonitor(lambda: None)
        monitor.targets = {audio_target(binding)}
        monitor.apply_batch([*outputs, metadata])
        monitor.publish_graph()
        display = audio_reading(binding, monitor.readings)
        self.assertEqual(display, AudioReading("Display", "mint"))
        metadata = {**metadata, "metadata": [{"subject": 0, "key": "default.audio.sink", "value": '{"name":"usb"}'}]}
        self.assertTrue(monitor.apply_batch([metadata]))
        monitor.publish_graph()
        speakers = audio_reading(binding, monitor.readings)
        self.assertEqual(speakers, AudioReading("Speakers", "mint"))
        self.assertNotEqual(paint_key((72, 72), binding, Path(), audio=display).tobytes(),
                            paint_key((72, 72), binding, Path(), audio=speakers).tobytes())

        devices = AudioDevices()
        graph = json.dumps([*outputs, metadata])
        commands, replies = [], []

        def process(args, received):
            commands.append(args)
            replies.append(received)

        with patch("streamlux.audio_devices._process", side_effect=process), patch.object(devices, "schedule"):
            for ticks, expected in ((1, 40), (-1, 43), (2, 43)):
                devices.control(binding, ticks)
                devices.advance()
                self.assertEqual(commands[-1], ["pw-dump"])
                replies.pop(0)(graph, None)
                self.assertEqual(commands[-1], ["wpctl", "set-default", str(expected)])
                replies.pop(0)("", None)
            errors = []
            devices.control(binding, 1).callback = errors.append
            devices.advance()
            replies.pop(0)(json.dumps([outputs[0], metadata]), None)
            self.assertEqual(errors, ["Connect another audio output to switch"])
            self.assertEqual(commands[-1], ["pw-dump"])

    def test_monitor_uses_current_device_nodes_and_ignores_stopped_reads(self):
        monitor = AudioMonitor(lambda: None)
        default, speakers = ("output", ""), ("output", "speakers")
        monitor.ready = True
        monitor.targets = monitor.device_targets = {default, speakers}
        node = {"id": 41, "type": "PipeWire:Interface:Node",
                "info": {"props": {"media.class": "Audio/Sink", "node.name": "speakers"}}}
        metadata = {"id": 42, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"}}
        requests = {}
        with patch("streamlux.audio_monitor.GLib.timeout_add", return_value=7) as schedule, patch(
                "streamlux.audio_monitor.read_device_volume", side_effect=requests.__setitem__):
            monitor.apply_batch([node, metadata])
            self.assertEqual(schedule.call_count, 1)
            monitor.publish_graph()
            self.assertEqual(monitor.readings, {default: CHECKING, speakers: CHECKING})
            monitor.read_devices()
            requests.pop("@DEFAULT_AUDIO_SINK@")(45, False)
            requests.pop("41")(62, True)
            self.assertEqual(monitor.readings[default], AudioReading("45%", "mint", level=45))
            self.assertEqual(monitor.readings[speakers], AudioReading("Muted", "amber", "62%", 62))
            monitor.poll_defaults()
            self.assertEqual(set(requests), {"@DEFAULT_AUDIO_SINK@"})
            requests.pop("@DEFAULT_AUDIO_SINK@")(46, False)
            self.assertEqual(monitor.readings[default].level, 46)
            self.assertEqual(monitor.readings[speakers].level, 62)
            monitor.apply_batch([{"id": 41, "info": None},
                                 {**metadata, "metadata": [{"key": "default.audio.sink", "value": {"name": "other"}}]}])
            self.assertEqual(schedule.call_count, 2)
            monitor.read_devices()
            self.assertEqual(set(requests), {"@DEFAULT_AUDIO_SINK@"})
            requests.pop("@DEFAULT_AUDIO_SINK@")(10, False)
            self.assertEqual(monitor.readings[speakers], UNAVAILABLE)
            monitor.read_devices()
            monitor.watch(set())
            requests["@DEFAULT_AUDIO_SINK@"](55, True)
            self.assertEqual(monitor.readings, {})

    def test_device_volume_uses_wireplumber_percent_and_mute(self):
        for output, error, expected in (
            ("Volume: 0.63", None, (63, False)),
            ("Volume: 0.00 [MUTED]\n", None, (0, True)),
            ("Volume: nan", None, (None, False)),
            ("", "No target", (None, False)),
        ):
            with self.subTest(output=output), patch("streamlux.audio_devices._process",
                                                    side_effect=lambda _, done: done(output, error)) as call:
                results = []
                read_device_volume("14", lambda *result: results.append(result))
                self.assertEqual(call.call_args[0][0], ["wpctl", "get-volume", "14"])
                self.assertEqual(results, [expected])

    @patch("streamlux.audio_devices.GLib.idle_add", return_value=7)
    def test_adjacent_turns_keep_reversals_in_order_without_crossing_other_actions(self, schedule):
        controls = AudioDevices()
        dial = ("deck", "profile", "0")
        volume = Binding("volume", value="1")
        first = controls.control(volume, 1, turn_group=dial)
        for _ in range(63):
            self.assertIs(controls.control(volume, 1, turn_group=dial), first)
        mute = controls.control(Binding("mute"), 1)
        increase = controls.control(volume, 1, turn_group=dial)
        decrease = controls.control(volume, -1, turn_group=dial)
        other_dial = controls.control(volume, -1, turn_group=("deck", "profile", "1"))
        sequence_step = controls.control(volume, -1)
        named = Binding("audio_device", value="1", settings={"audio_kind": "output", "audio_target": "speaker",
                                                             "audio_operation": "adjust"})
        first_target = controls.control(named, 1, turn_group=dial)
        named.settings["audio_target"] = "headphones"
        second_target = controls.control(named, 1, turn_group=dial)
        self.assertIs(increase, decrease)
        self.assertEqual(list(controls.queue),
                         [first, mute, increase, other_dial, sequence_step, first_target, second_target])
        self.assertEqual((first_target.target, second_target.target), ("speaker", "headphones"))
        self.assertEqual(first.commands_for("output")[0][-1], "64%+")
        self.assertEqual(mute.commands_for("output")[0][1], "set-mute")
        self.assertEqual([command[-1] for command in increase.commands_for("output")], ["1%+", "1%-"])
        schedule.assert_called_once()

    @patch("streamlux.audio_devices.GLib.idle_add", return_value=7)
    def test_rapid_reversals_keep_order_and_allow_an_absolute_press(self, _schedule):
        controls = AudioDevices()
        dial = ("deck", "profile", "0")
        clockwise = Binding("volume", value="7")
        counterclockwise = Binding("volume", value="3")
        for _ in range(40):
            controls.control(clockwise, 1, turn_group=dial)
            controls.control(counterclockwise, -3, turn_group=dial)
        absolute = Binding("audio_device", value="45", settings={"audio_kind": "output", "audio_target": "",
                                                                  "audio_operation": "set"})
        controls.control(absolute, 1)
        controls.control(counterclockwise, -1, turn_group=dial)
        self.assertEqual(len(controls.queue), 4)
        amounts = [command[-1] for request in controls.queue for command in request.commands_for("output")]
        self.assertEqual(amounts, ["7%+", "9%-"] * 40 + ["45%", "3%-"])

    @patch("streamlux.audio_devices.GLib.idle_add", return_value=7)
    def test_named_target_is_resolved_again_on_reversal(self, _schedule):
        controls = AudioDevices()
        volume = Binding("audio_device", value="5", settings={"audio_kind": "output", "audio_target": "speaker",
                                                             "audio_operation": "adjust"})
        for ticks in (2, -1):
            controls.control(volume, ticks, turn_group=("deck", "profile", "0"))
        with patch("streamlux.audio_devices.list_devices") as discover, patch.object(controls, "run") as run:
            for identity, amount in ((14, "10%+"), (27, "5%-")):
                controls.advance()
                discover.call_args.args[1]({"speaker": AudioNode(identity, "Speaker")}, None)
                self.assertEqual(run.call_args.args[0][0][-2:], [str(identity), amount])
                controls.finished(None)
        self.assertEqual(discover.call_count, 2)
        self.assertFalse(controls.queue)

    @patch("streamlux.audio_devices.GLib.idle_add", return_value=7)
    def test_batched_device_and_application_decreases_preserve_the_first_limit(self, _schedule):
        for kind, target in (("audio_device", "sink"), ("audio_app", "id:desktop.player")):
            with self.subTest(kind=kind):
                controls = AudioDevices()
                volume = Binding(kind, value="2", settings={"audio_kind": "output", "audio_target": target,
                                                            "audio_operation": "adjust"})
                group = ("deck", "profile", "0:ccw")
                request = controls.control(volume, -1, turn_group=group)
                for _ in range(59):
                    controls.control(volume, -1, turn_group=group)
                self.assertEqual(list(controls.queue), [request])
                self.assertEqual(request.commands_for("14"),
                                 [["wpctl", "set-volume", "--limit", "1.0", "14", "2%-"],
                                  ["wpctl", "set-volume", "--limit", "1.0", "14", "100%-"]])
                self.assertEqual(request.commands_for("15")[1][4], "15")
