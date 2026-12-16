import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

from gi.repository import GLib
from PIL import Image

from streamlux.audio_devices import AudioApplication, AudioDevices, AudioRequest, PlaybackStream, playback_mutes
from streamlux.audio_monitor import AudioReading
from streamlux.claude_sessions import (
    ClaudeSession, ClaudeSessions, claude_usage_reading, decode_session, focus_claude_x11, scan_sessions, session_pids,
)
from streamlux.hardware import paint_key
from streamlux.home_assistant import HomeAssistant, Soup, dashboard_rooms
from streamlux.model import Binding
from streamlux.native_strip import ClaudeStrip, MediaStrip, mixer_segment


class MediaStripTests(unittest.TestCase):
    def test_live_legend_changes_only_the_dial_label(self):
        strip = MediaStrip()
        start = strip.segment(1, 0, "Track", "Artist", None, .5, labels=("Volume · 42%",))
        muted = strip.segment(1, 0, "Track", "Artist", None, .5, labels=("Volume · Muted",))
        legend_offset = 80 * 200 * 3
        self.assertEqual(start[:legend_offset], muted[:legend_offset])
        self.assertNotEqual(start[legend_offset:], muted[legend_offset:])

    def test_scrolling_moves_only_the_overflowing_row_and_resets_on_track_change(self):
        strip = MediaStrip()
        title = "A track with a very long title spanning multiple measures"

        def render(now, **options):
            return strip.segment(1, 0, title, "Artist", None, .5, now=now, **options)

        first = render(40, identity="first")
        moving = render(43, identity="first")
        self.assertNotEqual(first, moving)
        self.assertTrue(strip.scrolling)
        with Image.frombytes("RGB", (200, 100), first) as start, Image.frombytes("RGB", (200, 100), moving) as later:
            box = (0, 40, 200, 100)
            self.assertEqual(start.crop(box).tobytes(), later.crop(box).tobytes())
        self.assertEqual(first, render(44, identity="second"))
        static = render(46, identity="second", scrolling=False)
        self.assertFalse(strip.scrolling)
        self.assertEqual(static, render(50, identity="second", scrolling=False))


class MixerStripTests(unittest.TestCase):
    def test_volume_meter_and_page_indicator_are_independent(self):
        audible = AudioReading("50%", "mint", level=50)
        muted = AudioReading("Muted", "amber", "50%", 50)
        zero = AudioReading("0%", "mint", level=0)
        meter_offset = 70 * 200 * 3
        page_offset = 88 * 200 * 3
        first = mixer_segment(0, 4, 0, 2, "Music", audible)
        second = mixer_segment(0, 4, 1, 2, "Music", audible)
        silent = mixer_segment(0, 4, 0, 2, "Music", muted)
        no_gain = mixer_segment(0, 4, 0, 2, "Music", zero)
        self.assertEqual(first[:page_offset], second[:page_offset])
        self.assertNotEqual(first[page_offset:], second[page_offset:])
        self.assertEqual(first[page_offset:], silent[page_offset:])
        self.assertNotEqual(first[meter_offset:page_offset], silent[meter_offset:page_offset])
        self.assertNotEqual(silent[:page_offset], no_gain[:page_offset])
        blank = mixer_segment(3, 4, 1, 2, "", None)
        self.assertGreater(len(set(blank[page_offset:])), 3)


class ClaudeStripTests(unittest.TestCase):
    def test_waiting_question_scrolls_and_activity_stays_independent_per_session(self):
        long_question = "Which branch should have the release build and the changes to the deployment notes?"
        session = ClaudeSession("first", "Release work", "/tmp", "Waiting", long_question, 0, 0, ((21, "fixture"),))
        other = replace(session, identity="second")
        strip = ClaudeStrip()

        def image(item, now):
            return Image.frombytes("RGB", (200, 100), strip.segment(item, now=now))

        start = image(session, 20)
        next_session = image(other, 23)
        pulsing = image(session, 20.75)
        later = image(session, 23)
        text = (0, 58, 200, 86)
        indicator = (10, 10, 25, 25)
        self.assertEqual(start.crop(text).tobytes(), next_session.crop(text).tobytes())
        self.assertNotEqual(start.crop(text).tobytes(), later.crop(text).tobytes())
        self.assertNotEqual(start.crop(indicator).tobytes(), pulsing.crop(indicator).tobytes())
        self.assertEqual(start.crop((0, 30, 200, 58)).tobytes(), later.crop((0, 30, 200, 58)).tobytes())

        saved = replace(session, processes=())
        strip.retain_waiting((other, saved))
        self.assertEqual(image(saved, 25).tobytes(), image(saved, 28).tobytes())
        self.assertEqual(start.tobytes(), image(session, 29).tobytes())


class HomeAssistantTests(unittest.TestCase):
    def test_dashboard_sections_find_titled_rooms_and_supported_entities(self):
        layout = {"views": [{"path": "lights", "sections": [{"cards": [None, {"title": "Office", "entities": [
            "light.desk", {"entity": "switch.monitor"}, {"entity": "light.desk", "name": "Desk light"},
            "sensor.temperature",
        ]}]}]}]}
        rooms = dashboard_rooms(layout, "lights")
        self.assertEqual(list(rooms["Office"].items()), [("light.desk", "Desk light"), ("switch.monitor", "")])
        self.assertEqual(dashboard_rooms(layout), rooms)

    def test_loopback_room_registry_control_and_state_events(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ha.json"
            changes, calls, result, sockets = [], [], [], []
            loop = GLib.MainLoop()
            client = HomeAssistant(path, lambda: changes.append(client.state_text("light.desk")))
            server = Soup.Server()
            on = {"entity_id": "light.desk", "state": "on", "attributes": {"friendly_name": "Desk"}}
            replies = {
                "get_states": [{**on, "state": "off"}],
                "config/area_registry/list": [{"area_id": "office", "name": "Office"}],
                "config/device_registry/list": [{"id": "device", "area_id": "office"}],
                "config/entity_registry/list": [{"entity_id": "light.desk", "device_id": "device"}],
            }

            def accepted(_server, _message, _path, socket):
                sockets.append(socket)

                def receive(connection, _type, data):
                    request = json.loads(data.get_data())
                    kind = request["type"]
                    if kind == "auth":
                        reply = {"type": "auth_ok" if request["access_token"] == "fixture-token" else "auth_invalid"}
                    else:
                        reply = {"type": "result", "id": request["id"], "success": True, "result": replies.get(kind)}
                    if kind == "call_service":
                        calls.append(request)
                        connection.send_text(json.dumps({"type": "event", "event": {
                            "event_type": "state_changed", "data": {"entity_id": "light.desk", "new_state": on},
                        }}))
                    connection.send_text(json.dumps(reply))
                socket.connect("message", receive)
                socket.send_text(json.dumps({"type": "auth_required"}))

            def rooms_ready(rooms, error):
                if error:
                    complete(None, error)
                else:
                    result.append(rooms)
                    client.service("light", "toggle", list(rooms.get("office", {})), complete)

            def complete(_data, error):
                result.append(error)
                loop.quit()

            server.add_websocket_handler("/api/websocket", None, None, accepted)
            server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
            client.configure(f"http://127.0.0.1:{server.get_uris()[0].get_port()}", "fixture-token")
            timeout = GLib.timeout_add_seconds(5, lambda: loop.quit() or GLib.SOURCE_CONTINUE)
            try:
                client.rooms(rooms_ready)
                loop.run()
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(result, [{"office": {"light.desk": ""}, "Office": {"light.desk": ""}}, None])
                self.assertEqual(calls[0]["target"], {"entity_id": ["light.desk"]})
                self.assertEqual(changes, [("Desk", "off"), ("Desk", "on")])
            finally:
                GLib.source_remove(timeout)
                client.close()
                server.disconnect()


class HomeAssistantControlTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        server = Soup.Server()
        self.addCleanup(server.disconnect)
        self.client = HomeAssistant(Path(directory.name) / "ha.json", lambda: None)
        self.addCleanup(self.client.close)
        self.socket = None
        self.authenticated = False
        self.received_token = None
        self.services = []
        self.replies = []
        self.dashboard = None
        self.dashboard_paths = []
        self.light = {"entity_id": "light.desk", "state": "off", "attributes": {}}
        server.add_websocket_handler("/api/websocket", None, None, self.accepted)
        server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
        self.client.configure(f"http://127.0.0.1:{server.get_uris()[0].get_port()}", "fixture-token")

    def accepted(self, _server, _message, _path, socket):
        self.socket = socket

        def close_socket():
            if socket.get_state() == Soup.WebsocketState.OPEN:
                socket.close(Soup.WebsocketCloseCode.GOING_AWAY, None)

        self.addCleanup(close_socket)
        socket.connect("message", self.receive)
        socket.send_text(json.dumps({"type": "auth_required"}))

    def receive(self, _socket, _type, data):
        request = json.loads(data.get_data())
        kind = request["type"]
        if kind == "auth":
            self.received_token = request["access_token"]
            self.authenticated = self.received_token == "fixture-token"
        elif kind == "call_service":
            self.services.append(request)
        elif kind == "lovelace/config":
            self.dashboard_paths.append(request["url_path"])
            self.result(request, result=self.dashboard)
        else:
            result = [self.light] if kind == "get_states" else None
            self.result(request, result=result)

    def result(self, request, *, result=None, success=True):
        message = {"type": "result", "id": request["id"], "success": success, "result": result}
        self.socket.send_text(json.dumps(message))

    def wait_until(self, predicate):
        context = GLib.MainContext.default()
        deadline = monotonic() + 4
        while monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            sleep(.005)
        self.fail("Timed out waiting for fixture Home Assistant")

    def allow_commands(self):
        self.wait_until(lambda: self.authenticated)
        self.socket.send_text(json.dumps({"type": "auth_ok"}))

    def test_saving_connection_checks_token_and_dashboard_before_replacing_active_settings(self):
        stored = self.client.path.read_bytes()
        completed = []
        self.client.request({"type": "get_states"}, lambda value, error: completed.append(error))
        self.allow_commands()
        self.wait_until(lambda: completed == [None])
        active = self.client.socket

        finished = []
        server = self.client.url
        with self.assertRaisesRegex(ValueError, "Home Assistant server URL"):
            self.client.save_connection("http://127.0.0.1:invalid", "fixture-token", "", finished.append)
        self.assertEqual(self.client.path.read_bytes(), stored)
        self.client.save_connection(server, "wrong-token", "", finished.append)
        self.wait_until(lambda: self.received_token == "wrong-token")
        self.socket.send_text(json.dumps({"type": "auth_invalid"}))
        self.wait_until(lambda: bool(finished))
        self.assertEqual(finished.pop(), "Home Assistant rejected the access token")
        self.assertEqual(self.client.path.read_bytes(), stored)
        self.assertIs(self.client.socket, active)

        previous = self.socket
        self.authenticated = False
        self.client.save_connection(server, "fixture-token", "missing-dashboard", finished.append)
        self.wait_until(lambda: self.socket is not previous)
        self.allow_commands()
        self.wait_until(lambda: bool(finished))
        self.assertEqual(finished.pop(), "Home Assistant returned an invalid dashboard")
        self.assertEqual(self.client.path.read_bytes(), stored)
        self.assertIs(self.client.socket, active)

        previous = self.socket
        self.client.save_connection(server, "second-token", "", finished.append)
        self.wait_until(lambda: self.socket is not previous)
        self.wait_until(lambda: self.received_token == "second-token")
        self.socket.send_text(json.dumps({"type": "auth_ok"}))
        self.wait_until(lambda: finished == [None])
        self.assertEqual(json.loads(self.client.path.read_text())["token"], "second-token")
        self.assertEqual(self.client.state_text("light.desk"), ("light.desk", "off"))
        self.assertIsNot(self.client.socket, active)

        self.client.save_connection("", "", "", finished.append)
        self.assertEqual(finished, [None, None])
        self.assertEqual(json.loads(self.client.path.read_text()), {"url": "", "token": "", "dashboard": ""})

    def command(self, kind, target="light.desk"):
        action = self.client.control(kind, target, {}, 1)
        action.callback = lambda message, error: self.replies.append((message, error))
        return action

    def test_dashboard_view_selects_room_names_and_commands_only_its_entities(self):
        self.dashboard = {"views": [
            {"path": "overview", "cards": [{"title": "Office", "entity": "switch.all"}]},
            {"path": "lights", "title": "Lighting", "cards": [{"title": "Office", "entities": [
                {"entity": "light.desk", "name": "Desk"}, "light.bookshelf",
            ]}]},
        ]}
        self.client.configure(self.client.url, "fixture-token", "/dashboard-home/lights/")
        results = []
        self.client.rooms(lambda rooms, error: results.append((rooms, error)))
        self.allow_commands()
        self.wait_until(lambda: bool(results))
        self.assertEqual(results, [({"Office": {"light.desk": "Desk", "light.bookshelf": ""}}, None)])
        self.command("ha_room_toggle", "Office")
        self.wait_until(lambda: bool(self.services))
        self.assertEqual(self.dashboard_paths, ["dashboard-home", "dashboard-home"])
        self.assertEqual(self.services[0]["target"], {"entity_id": ["light.desk", "light.bookshelf"]})
        self.result(self.services[0])
        self.wait_until(lambda: self.replies == [(None, None)])

        self.client.dashboard = "dashboard-home/missing"
        self.client.rooms(lambda rooms, error: results.append((rooms, error)))
        self.wait_until(lambda: len(results) == 2)
        self.assertEqual(results[1], ({}, "Home Assistant dashboard has no view named missing"))

    def test_quick_brightness_cycles_use_each_confirmed_state(self):
        self.command("ha_cycle")
        self.command("ha_cycle")
        self.allow_commands()
        self.wait_until(lambda: len(self.services) == 1)
        self.assertEqual(self.services[0]["service_data"], {"brightness_pct": 25})
        self.light.update(state="on", attributes={"brightness": 64})
        self.result(self.services[0])
        self.wait_until(lambda: len(self.services) == 2)
        self.assertEqual(self.services[1]["service_data"], {"brightness_pct": 50})
        self.assertEqual(self.client.state_text("light.desk"), ("light.desk", "on · 25%"))
        self.result(self.services[1])
        self.wait_until(lambda: len(self.replies) == 2)
        self.assertEqual(self.replies, [(None, None), (None, None)])

    def test_cancel_before_authentication_drops_the_unsent_action(self):
        action = self.command("ha_on")
        self.wait_until(lambda: self.authenticated)
        action.cancel()
        self.command("ha_off")
        self.allow_commands()
        self.wait_until(lambda: bool(self.services))
        self.assertEqual([request["service"] for request in self.services], ["turn_off"])
        self.result(self.services[0])
        self.wait_until(lambda: self.client.active_control is None)
        self.assertEqual(self.replies, [(None, None)])

    def test_result_error_finishes_the_action_and_allows_the_next_request(self):
        self.command("ha_scene", "scene.broadcast")
        self.command("ha_sensor")
        self.allow_commands()
        self.wait_until(lambda: len(self.services) == 1)
        self.assertEqual(self.replies, [])
        self.result(self.services[0], success=False)
        self.wait_until(lambda: len(self.replies) == 2)
        self.assertEqual(self.replies, [(None, "Home Assistant rejected the request"), ("light.desk · off", None)])

    def test_disconnect_fails_current_and_queued_actions_without_replay(self):
        self.command("ha_on")
        self.command("ha_off")
        self.allow_commands()
        self.wait_until(lambda: len(self.services) == 1)
        self.socket.close(Soup.WebsocketCloseCode.GOING_AWAY, None)
        self.wait_until(lambda: len(self.replies) == 2)
        self.assertEqual(self.replies, [(None, "Home Assistant disconnected")] * 2)
        self.authenticated = False
        self.command("ha_toggle")
        self.allow_commands()
        self.wait_until(lambda: len(self.services) == 2)
        self.assertEqual([request["service"] for request in self.services], ["turn_on", "toggle"])
        self.result(self.services[-1])
        self.wait_until(lambda: len(self.replies) == 3)
        self.assertEqual(self.replies[-1], (None, None))


class ClaudeSessionTests(unittest.TestCase):
    def test_usage_reading_counts_output_and_reports_context_of_a_running_session(self):
        waiting = ClaudeSession("live", "Release work", "/tmp", "Waiting", "Which branch?", 4800, 0,
                                ((21, "fixture"),), 40_250)
        saved = replace(waiting, identity="saved", processes=(), tokens=500, input_tokens=90_000)
        self.assertEqual(claude_usage_reading(()).lines, ("—",))
        report = claude_usage_reading((saved, waiting))
        self.assertEqual(report.lines, ("5.3k out", "40k input", "1 waiting"))
        self.assertIn("5,300 recent output tokens · 1 running · 1 waiting", report.summary)
        self.assertIn("Release work used 40,250 input tokens", report.summary)
        self.assertEqual(claude_usage_reading((saved,)).lines, ("500 out", "0 running"))

    def test_usage_can_follow_a_session_or_the_newest_measured_request(self):
        waiting = ClaudeSession("waiting", "Release work", "/tmp", "Waiting", "Which branch?", 4800, 900,
                                ((21, "fixture"),), 40_250, (300.0, 40_250))
        working = replace(waiting, identity="working", title="Mixer work", state="Working", tokens=3,
                          input_tokens=900, timestamped_input=(600.0, 100))
        saved = replace(waiting, identity="saved", title="Previous work", processes=(), tokens=500)
        sessions = (waiting, working, saved)
        all_usage = claude_usage_reading(sessions)
        self.assertEqual(all_usage.lines, ("5.3k out", "100 input", "1 waiting"))
        self.assertIn("Mixer work used 100 input tokens", all_usage.summary)
        self.assertEqual(claude_usage_reading(sessions, "working").lines, ("3 out", "900 input", "Working"))
        self.assertEqual(claude_usage_reading(sessions, "WAITING").lines, ("4.8k out", "40k input", "Waiting"))
        saved_usage = claude_usage_reading(sessions, "saved")
        self.assertEqual(saved_usage.lines, ("500 out", "40k input", "Saved"))
        self.assertIn("Previous work · Saved · 500 recent output tokens", saved_usage.summary)
        self.assertEqual(claude_usage_reading(sessions, "unknown").summary, "Selected Claude Code session is unavailable")

    def test_usage_key_uses_the_short_caption_at_72_pixels(self):
        reading = claude_usage_reading(())

        def image(title):
            return paint_key((72, 72), Binding("claude_usage", title), Path("."), telemetry=reading).tobytes()

        self.assertEqual(image(""), image("Claude usage"))
        self.assertNotEqual(image(""), image("My custom label"))

    def test_running_slots_hold_session_positions_and_fill_vacancies(self):
        sessions = ClaudeSessions(lambda: None)
        first = ClaudeSession("first", "First", "/tmp", "Working", "", 0, 0, ((21, "fixture"),))
        second = replace(first, identity="second", title="Second")
        third = replace(first, identity="third", title="Third")
        sessions.sessions = (first, second, third)
        self.assertEqual(sessions.running_slots(), (first, second, third))

        waiting = replace(third, state="Waiting")
        sessions.sessions = (waiting, first, second)
        self.assertEqual(sessions.running_slots(), (first, second, waiting))
        self.assertEqual(sessions.select(slot=3, running_only=True), waiting)

        sessions.sessions = (waiting, replace(second, processes=()), first)
        self.assertEqual(sessions.running_slots(), (first, None, waiting))
        self.assertIsNone(sessions.select(slot=2, running_only=True))
        new = replace(first, identity="new", title="New")
        sessions.sessions = (waiting, first, new)
        self.assertEqual(sessions.running_slots(), (first, new, waiting))

    def test_running_session_without_transcript_and_reused_pid(self):
        identity = "30458b02-a38e-4e78-9ff2-b2b1ef349070"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proc = root / "proc"
            registry = root / "sessions"
            registry.mkdir()

            def process(pid, name, parent, start):
                path = proc / str(pid)
                path.mkdir(exist_ok=True, parents=True)
                fields = ["S", str(parent), *(["0"] * 17), str(start)]
                (path / "stat").write_text(f"{pid} ({name}) {' '.join(fields)}\n")

            process(84, "claude", 52, 420)
            process(52, "bash", 27, 105)
            process(27, "konsole", 1, 21)
            (registry / "84.json").write_text(json.dumps({
                "kind": "interactive", "pid": 84, "procStart": "420", "sessionId": identity,
                "name": "Workbench", "cwd": "/tmp/example", "status": "busy",
            }))
            session, = scan_sessions(root, proc=proc)
            self.assertEqual((session.title, session.state, session.directory), ("Workbench", "Working", "/tmp/example"))
            self.assertEqual(session_pids(session, proc=proc), (27, 84))

            process(84, "claude", 52, 100000)
            self.assertEqual(session_pids(session, proc=proc), ())
            self.assertEqual(scan_sessions(root, proc=proc), ())

    def test_x11_session_prefers_an_owned_window_and_avoids_ambiguous_titles(self):
        session = ClaudeSession("30458b02-a38e-4e78-9ff2-b2b1ef349070", "Project", "/tmp",
                                "Working", "", 0, 0)
        with patch("streamlux.claude_sessions.X11Session") as create:
            connection = create.return_value
            connection.values.side_effect = lambda window, name, **_: {
                "_NET_CLIENT_LIST": (10, 20, 30),
                "_NET_WM_PID": (81,) if window in (10, 20) else (71,),
            }[name]
            connection.property.side_effect = lambda window, *_: {
                10: b"Project", 20: b"Unrelated tab", 30: b"Claude Project",
            }[window]
            connection.active_window.return_value = 30
            display = type("Display", (), {"get_name": lambda self: ":fixture"})()
            self.assertTrue(focus_claude_x11(display, session, (81,)))
            connection.send.assert_called_once_with(10, "_NET_ACTIVE_WINDOW", 2, 0, 30, 0, 0)
            connection.send.reset_mock()
            connection.property.side_effect = None
            connection.property.return_value = b"Claude Project"
            self.assertFalse(focus_claude_x11(display, session, (81,)))
            connection.send.assert_not_called()

    def test_pending_question_clears_and_background_sessions_stay_off_the_rack(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory) / "projects" / "example"
            parent.mkdir(parents=True)
            transcript = parent / "30458b02-a38e-4e78-9ff2-b2b1ef349070.jsonl"
            question = {"type": "assistant", "cwd": "/tmp/example", "timestamp": "2026-12-16T17:00:00Z", "message": {
                "id": "reply", "usage": {"output_tokens": 12, "input_tokens": 100,
                                         "cache_read_input_tokens": 500, "cache_creation_input_tokens": 300}, "content": [
                    {"type": "tool_use", "name": "AskUserQuestion", "id": "ask",
                     "input": {"questions": [{"question": "Which branch?"}]}},
                ],
            }}
            duplicate = {**question, "timestamp": "2026-12-16T17:01:00Z", "message": {
                **question["message"], "usage": {"output_tokens": 12, "input_tokens": 10},
            }}
            transcript.write_text("\n".join(map(json.dumps, [question, duplicate, {
                "type": "custom-title", "customTitle": "Release work",
            }])) + "\n")
            subagents = transcript.with_suffix("") / "subagents"
            subagents.mkdir(parents=True)
            agent = {"type": "assistant", "isSidechain": True,
                     "message": {"id": "agent-reply", "usage": {"output_tokens": 17}}}
            (subagents / "agent-fixture.jsonl").write_text("\n".join(map(json.dumps, [question, agent, agent])))

            session, = scan_sessions(directory)
            self.assertEqual((session.title, session.state, session.question, session.tokens),
                             ("Release work", "Waiting", "Which branch?", 29))
            self.assertEqual(session.input_tokens, 900)
            self.assertEqual(session.timestamped_input, (1797440400, 900))
            with transcript.open("a") as file:
                file.write(json.dumps({"type": "user", "message": {"content": [
                    {"type": "tool_result", "tool_use_id": "ask"},
                ]}}))
            session = decode_session(transcript, session.modified, session.modified)
            self.assertEqual((session.state, session.question), ("Working", ""))
            with transcript.open("a") as file:
                file.write("\n" + json.dumps({"type": "assistant", "timestamp": "invalid", "message": {
                    "id": "undated", "usage": {"input_tokens": 400},
                }}))
            session = decode_session(transcript, session.modified, session.modified)
            self.assertEqual((session.input_tokens, session.timestamped_input), (400, (1797440400, 900)))


class MixerSoloTests(unittest.TestCase):
    def test_solo_restores_the_original_mute_and_skips_reused_nodes(self):
        mixer = AudioDevices()
        mixer.active = AudioRequest("solo", "selected", lambda _: [])
        streams = {
            "selected": AudioApplication("Selected", "", [PlaybackStream(5, True, serial="1")]),
            "other": AudioApplication("Other", "", [PlaybackStream(8, False, serial="2")]),
            "muted": AudioApplication("Muted", "", [PlaybackStream(9, True, serial="3")]),
        }
        with patch.object(mixer, "run") as run:
            mixer.resolved_solo(streams, None)
            run.assert_called_once_with([["wpctl", "set-mute", "5", "0"], ["wpctl", "set-mute", "8", "1"]])
        mixer.finished(None)
        mixer.active = AudioRequest("solo", "", lambda _: [])
        streams["selected"].streams = [PlaybackStream(5, False, serial="1")]
        streams["other"].streams = [PlaybackStream(8, True, serial="updated")]
        with patch.object(mixer, "run") as run:
            mixer.resolved_solo(streams, None)
            run.assert_called_once_with([["wpctl", "set-mute", "5", "1"]])
        mixer.finished(None)
        self.assertEqual(mixer.solo_original, {})

    def test_solo_tracks_new_streams_and_releases_when_its_app_stops(self):
        mixer = AudioDevices()
        mixer.solo_target = "selected"
        mixer.solo_original[("selected", 5, "1")] = True
        mixer.solo_original[("other", 8, "2")] = False
        applications = {
            "selected": AudioApplication("Selected", "", [PlaybackStream(5, False, serial="1")]),
            "other": AudioApplication("Other", "", [PlaybackStream(8, True, serial="2"),
                                                    PlaybackStream(12, False, serial="3")]),
        }
        with patch.object(mixer, "schedule"), patch.object(mixer, "run") as run:
            request = mixer.refresh_solo(playback_mutes(applications))
            self.assertIsNone(mixer.refresh_solo(playback_mutes(applications)))
            mixer.active = mixer.queue.popleft()
            self.assertIs(mixer.active, request)
            mixer.resolved_solo(applications, None)
            run.assert_called_once_with([["wpctl", "set-mute", "12", "1"]])
            self.assertEqual(mixer.solo_original[("other", 12, "3")], False)
            mixer.finished(None)
            self.assertIsNone(mixer.refresh_solo(playback_mutes(applications)))

            run.reset_mock()
            del applications["selected"]
            applications["other"].streams[-1] = PlaybackStream(12, True, serial="3")
            mixer.refresh_solo(playback_mutes(applications))
            mixer.active = mixer.queue.popleft()
            mixer.resolved_solo(applications, None)
            run.assert_called_once_with([["wpctl", "set-mute", "8", "0"], ["wpctl", "set-mute", "12", "0"]])
            mixer.finished(None)
            self.assertEqual(mixer.solo_target, "")

    def test_closing_one_mixer_does_not_restore_another_mixers_solo(self):
        mixer = AudioDevices()
        first, second = object(), object()
        mixer.solo_target, mixer.solo_owner = "selected", second
        with patch.object(mixer, "schedule"):
            abandoned = mixer.solo("other", owner=first)
            self.assertIsNone(mixer.end_solo(owner=first))
            self.assertNotIn(abandoned, mixer.queue)
            restore = mixer.end_solo(owner=second)
            self.assertIs(restore, mixer.queue[0])
