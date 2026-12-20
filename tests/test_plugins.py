import json
import os
import shutil
import sys
import tempfile
import textwrap
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from streamlux.action_status import ActionStatus
from streamlux.feedback_layout import FeedbackLayout, encoder_preset
from streamlux.hardware import PREVIEWS, fit_profile
from streamlux.model import Binding, DialStack, KeyAppearance, Page, Workspace
from streamlux.plugin_logs import (
    MAX_ENTRIES,
    MAX_LINE,
    MAX_LOG_TAIL,
    PluginLog,
    sdk_log_text,
)
from streamlux.plugins import (
    DEEP_LINK_LIMIT,
    STARTUP_INPUT_LIMIT,
    GLib,
    Plugin,
    PluginHost,
    PluginPackage,
    Soup,
    install,
    plugin_node,
)
from streamlux.resource_assets import store_resource
from streamlux.title_style import TitleStyle


class PluginTest(unittest.TestCase):
    def test_declared_node_requirement_can_use_nvm_outside_desktop_path(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {"XDG_DATA_HOME": work, "NVM_DIR": ""}):
            old = Path(work) / "node"
            new = Path(work) / "nvm/versions/node/v24.15.0/bin/node"
            new.parent.mkdir(parents=True)
            for path, version in ((old, "20.20.2"), (new, "24.15.0")):
                path.write_text(f"#!/bin/sh\nprintf 'v{version}\\n'\n")
                path.chmod(0o755)
            with patch("streamlux.plugins.shutil.which", return_value=str(old)), patch.object(Path, "home", return_value=Path(work)):
                self.assertEqual(plugin_node(20), str(old))
                self.assertEqual(plugin_node(24), str(new))
                with self.assertRaisesRegex(OSError, "Node.js 26"):
                    plugin_node(26)

    def test_uninstall_archives_the_package_and_preserves_saved_actions(self):
        with tempfile.TemporaryDirectory() as work:
            plugins = Path(work) / "plugins"
            root = plugins / "fixture.uninstall.sdPlugin"
            root.mkdir(parents=True)
            identity, action = "fixture.uninstall", "fixture.uninstall.action"
            (root / "plugin.mjs").write_text("// Fixture source")
            (root / "manifest.json").write_text(json.dumps({
                "UUID": identity, "CodePath": "plugin.mjs", "Actions": [{"UUID": action}],
            }))
            workspace = Workspace()
            workspace.plugin_settings[identity] = {"account": "fixture"}
            host = PluginHost(plugins, workspace, Mock(), Mock(), Mock())
            self.addCleanup(host.close)
            plugin = host.installed[identity]
            process = plugin.process = Mock()
            socket = plugin.socket = Mock()
            socket.get_state.return_value = Soup.WebsocketState.OPEN
            reference = store_resource(host.resources, "preset.txt", b"saved preset")
            binding = Binding("plugin", "Mapped action", action, settings={"value": 4}, resources={"preset": reference})
            page = workspace.profile.page
            page.keys["0,0"] = binding
            host.sync(page, "deck", PREVIEWS[0])
            assert host.event("keys", "0,0", "keyDown")
            slot = host.slots["keys", "0,0"]

            with patch.object(Path, "rename", side_effect=PermissionError("fixture")), self.assertRaises(PermissionError):
                host.uninstall(plugin)
            self.assertTrue(root.exists())
            self.assertIs(host.slots["keys", "0,0"], slot)
            self.assertTrue(slot.pressed_by)
            process.force_exit.assert_not_called()

            archive = host.uninstall(plugin)
            self.assertEqual((archive / "plugin.mjs").read_text(), "// Fixture source")
            self.assertFalse(root.exists())
            self.assertEqual(list(plugins.glob("*.sdPlugin")), [])
            process.force_exit.assert_called_once_with()
            self.assertFalse(host.slots)
            self.assertEqual([json.loads(call.args[0])["event"] for call in socket.send_text.call_args_list][-2:],
                             ["keyUp", "willDisappear"])
            self.assertEqual(host.display("keys", "0,0", binding).kind, "unavailable")
            self.assertEqual(binding.kind, "plugin")
            self.assertEqual(binding.settings, {"value": 4})
            self.assertEqual(binding.resources, {"preset": reference})
            self.assertEqual((host.resources / reference).read_bytes(), b"saved preset")
            self.assertEqual(workspace.plugin_settings[identity], {"account": "fixture"})
            with patch.object(host, "_start") as start:
                host.restart(plugin)
            start.assert_not_called()

            root.symlink_to(archive, target_is_directory=True)
            linked = Plugin.load(root)
            host.add(linked)
            linked.process = Mock()
            linked.token = "connecting-fixture-token"
            host.sync(page, "deck", PREVIEWS[0])
            assert host.event("keys", "0,0", "keyDown")
            host.receive_deep_link(f"streamdeck://plugins/message/{identity}/return")
            self.assertTrue(linked.pending_inputs and linked.pending_links)
            archived_link = host.uninstall(linked)
            self.assertTrue(archived_link.is_symlink())
            self.assertEqual(archived_link.resolve(), archive)
            self.assertTrue((archive / "manifest.json").is_file())
            self.assertFalse(linked.pending_inputs or linked.pending_links)
            self.assertIsNone(linked.input_timeout)
            self.assertIsNone(linked.link_timeout)
            late = Mock()
            packet = GLib.Bytes.new(b'{"event":"registerPlugin","uuid":"connecting-fixture-token"}')
            host._message(late, Soup.WebsocketDataType.TEXT, packet)
            late.close.assert_called_once_with(Soup.WebsocketCloseCode.POLICY_VIOLATION, "Unknown plugin")

    def test_queued_browser_callbacks_expire_before_late_registration(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            report = Mock()
            host = PluginHost(root, Workspace(), Mock(), Mock(), report)
            self.addCleanup(host.close)
            plugin = Plugin(root, root / "plugin.mjs", {}, "fixture.links", "1.0", process=Mock(), name="Fixture")
            host.add(plugin)
            prefix = "streamdeck://plugins/message/"
            with self.assertRaisesRegex(ValueError, "No installed plugin"):
                host.receive_deep_link(prefix + "unknown/callback?code=example")
            with patch.object(GLib, "timeout_add", return_value=42) as schedule:
                for index in range(DEEP_LINK_LIMIT):
                    self.assertFalse(host.receive_deep_link(prefix + f"{plugin.identity}/return?code={index}"))
                with self.assertRaisesRegex(ValueError, "too many browser callbacks"):
                    host.receive_deep_link(prefix + f"{plugin.identity}/return?code=extra")
                schedule.assert_called_once()
                timeout, callback, target = schedule.call_args.args
                self.assertGreater(timeout, 0)
                self.assertEqual(callback(target), GLib.SOURCE_REMOVE)

            socket = plugin.socket = Mock()
            socket.get_state.return_value = Soup.WebsocketState.OPEN
            host._deliver_pending_links(plugin)
            socket.send_text.assert_not_called()
            report.assert_called_once_with("Fixture did not connect in time to receive its browser callbacks", True)

    def test_action_status_replaces_its_timer_and_is_scoped_to_the_live_device_context(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            directory = root / "fixture.status.sdPlugin"
            directory.mkdir()
            action = "fixture.status.action"
            (directory / "plugin.mjs").touch()
            (directory / "manifest.json").write_text(json.dumps({
                "CodePath": "plugin.mjs", "Actions": [{"UUID": action, "Controllers": ["Keypad", "Encoder"]}],
            }))
            redraw, report = Mock(), Mock()
            host = PluginHost(root, Workspace(), Mock(), redraw, report)
            self.addCleanup(host.close)
            plugin = host.actions[action]
            plugin.process = Mock()
            socket = plugin.socket = Mock()
            socket.get_state.return_value = Soup.WebsocketState.OPEN
            layout = next(layout for layout in PREVIEWS if layout.dials)
            binding = Binding("plugin", "Confirm", action)
            page = Page("Studio", keys={"0,0": binding}, dials={"0:press": binding})
            additional = (("second", page, layout),)
            host.sync(page, "first", layout, additional=additional)
            key = host._slot("keys", "0,0", "first")
            dial = host._slot("dials", "0:press", "second")

            def receive(slot, event):
                message = json.dumps({"event": event, "context": slot.context}).encode()
                host._message(socket, Soup.WebsocketDataType.TEXT, GLib.Bytes.new(message))

            with patch.object(GLib, "timeout_add", side_effect=[11, 12, 13]) as timer, patch.object(
                    GLib, "source_remove") as remove:
                receive(key, "showOk")
                self.assertEqual(host.key_status("0,0", binding), ActionStatus.OK)
                self.assertIsNone(host.key_status("0,0", binding, view="second"))
                receive(key, "showAlert")
                remove.assert_called_once_with(11)
                self.assertEqual(host.key_status("0,0", binding), ActionStatus.ALERT)
                self.assertIsNone(host.key_status("0,0", Binding("plugin", value=action)))
                report.assert_called_with("Confirm reported an error", True)

                receive(dial, "showAlert")
                self.assertEqual(host.dial_status(page, 0, view="second"), ActionStatus.ALERT)
                self.assertIsNone(host.dial_status(page, 0))
                host.sync(Page("Other"), "first", layout, additional=additional)
                remove.assert_called_with(12)
                receive(key, "showOk")
                host.sync(page, "first", layout, additional=additional)
                self.assertIsNone(host.key_status("0,0", binding))
                self.assertEqual(timer.call_count, 3)
                host._closed(socket)
                remove.assert_called_with(13)
                self.assertIsNone(host.dial_status(page, 0, view="second"))

    def test_dial_trigger_descriptions_follow_each_encoder_context_and_reset_to_manifest(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            directory = root / "fixture.triggers.sdPlugin"
            directory.mkdir()
            action = "fixture.triggers.action"
            (directory / "plugin.mjs").touch()
            (directory / "manifest.json").write_text(json.dumps({
                "CodePath": "plugin.mjs", "Actions": [{"UUID": action, "Controllers": ["Encoder", "Keypad"],
                    "Encoder": {"TriggerDescription": {"Rotate": "Adjust volume", "Push": "Mute",
                                                       "LongTouch": "Reset volume"}}}],
            }))
            redraw = Mock()
            host = PluginHost(root, Workspace(), lambda: None, redraw, lambda *_: None)
            self.addCleanup(host.close)
            plugin = host.actions[action]
            plugin.process = Mock()
            plugin.socket = Mock()
            plugin.socket.get_state.return_value = Soup.WebsocketState.OPEN
            socket = plugin.socket
            layout = next(layout for layout in PREVIEWS if layout.dials)
            binding = Binding("plugin", value=action)
            keypad = Binding("plugin", value=action, dial_keypad=True)
            page = Page("Studio", dials={"0:press": binding, "1:press": keypad})
            other = (("second", page, layout),)
            host.sync(page, "first", layout, additional=other)
            first = host._slot("dials", "0:press", "first")
            second = host._slot("dials", "0:press", "second")
            defaults = {"rotate": "Adjust volume", "push": "Mute", "longTouch": "Reset volume"}

            def receive(slot, payload):
                message = {"event": "setTriggerDescription", "context": slot.context, "payload": payload}
                host._message(socket, Soup.WebsocketDataType.TEXT, GLib.Bytes.new(json.dumps(message).encode()))

            def shown(view):
                return host.dial_trigger_descriptions("0:press", binding, view=view)

            self.assertEqual(shown("first"), defaults)
            receive(first, {"rotate": " Fine  adjustment ", "longTouch": None})
            receive(second, {"push": "Toggle scene"})
            self.assertEqual(shown("first"), {"rotate": "Fine adjustment"})
            self.assertEqual(shown("second"), {"push": "Toggle scene"})
            calls = redraw.call_count
            receive(second, {"push": "Toggle scene"})
            self.assertEqual(redraw.call_count, calls)
            receive(host.slots["dials", "1:press"], {"push": "Invalid keypad description"})
            self.assertEqual(host.dial_trigger_descriptions("1:press", keypad), {})
            receive(first, {})
            self.assertEqual(shown("first"), defaults)
            receive(first, {"touch": "Show stats"})
            host.sync(Page("Other"), "first", layout, additional=other)
            receive(first, {"touch": "Retired action"})
            host.sync(page, "first", layout, additional=other)
            self.assertEqual(shown("first"), defaults)
            self.assertEqual(shown("second"), {"push": "Toggle scene"})
            host._closed(socket)
            self.assertEqual(shown("second"), defaults)

    def test_plugin_logs_limit_session_entries_and_read_only_bounded_sdk_file_tails(self):
        log = PluginLog()
        for index in range(MAX_ENTRIES + 1):
            log.add("SDK", f"message {index:03d}")
        self.assertNotIn("message 000", log.text())
        self.assertEqual(len(log.entries), MAX_ENTRIES)
        log.add("stderr", "\x1b[31m" + "x" * (MAX_LINE + 80) + "\x00ignored")
        self.assertNotIn("\x1b", log.text())
        self.assertNotIn("ignored", log.text())
        self.assertTrue(log.entries[-1].endswith("…"))
        log.add("SDK", "Invalid Unicode \ud800")
        self.assertIn("Invalid Unicode ?", log.text())

        with tempfile.TemporaryDirectory() as work:
            plugin = Path(work) / "fixture.sdPlugin"
            directory = plugin / "logs"
            directory.mkdir(parents=True)
            for index in range(6):
                path = directory / f"fixture.{index}.log"
                path.write_text(f"old line in file {index}\n" + "x\n" * MAX_LOG_TAIL + f"last line in file {index}\n")
                os.utime(path, (1, index + 1))
            outside = Path(work) / "outside.log"
            outside.write_text("unrelated content")
            (directory / "link.log").symlink_to(outside)
            os.mkfifo(directory / "pipe.log")
            logs = sdk_log_text(plugin)
            self.assertNotIn("old line", logs)
            self.assertNotIn("last line in file 1", logs)
            self.assertNotIn("unrelated content", logs)
            for index in range(2, 6):
                self.assertIn(f"last line in file {index}", logs)
            directory.rename(plugin / "rotated")
            directory.symlink_to(plugin / "rotated", target_is_directory=True)
            self.assertEqual(sdk_log_text(plugin), "")

    @unittest.skipUnless(shutil.which("node"), "Node.js is required")
    def test_log_captures_output_before_a_plugin_registers_or_after_it_exits(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            path = root / "fixture.output.sdPlugin"
            path.mkdir()
            action = "fixture.output.key"
            name = "fixture.output"
            (path / "manifest.json").write_text(json.dumps({
                "UUID": name, "CodePath": "plugin.mjs", "Actions": [{"UUID": action}],
            }))
            (path / "plugin.mjs").write_text(r"""
                process.stdout.write('a'.repeat(16000) + '\n');
                process.stdout.write(Buffer.from([0xe2]));
                await new Promise(resolve => setTimeout(resolve, 25));
                process.stdout.write(Buffer.from([0x82, 0xac, 0x0a]));
                process.stderr.write('\x1b[31mStartup problem\x1b[0m');
                process.exitCode = 7;
            """)
            reports = []
            host = PluginHost(root, Workspace(), lambda: None, lambda: None, lambda *args: reports.append(args))
            self.addCleanup(host.close)
            page = Page("Studio", keys={"0,0": Binding("plugin", value=action)})
            host.sync(page, "preview", PREVIEWS[0])
            self.wait_for(lambda: not host._process_outputs and host.installed[name].process is None)
            log = host.installed[name].log.text()
            self.assertIn("stdout  [1.0.0] a", log)
            self.assertNotIn("a" * (MAX_LINE + 1), log)
            self.assertIn("stdout  [1.0.0] €", log)
            self.assertIn("stderr  [1.0.0] Startup problem", log)
            self.assertIn("Process exited with status 7", log)
            self.assertEqual(reports, [(f"{name} stopped", True)])

    def test_plugin_update_stages_a_valid_archive_before_replacing_its_existing_directory(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            destination = root / "plugins"

            def archive(name, manifest, marker):
                path = root / (name + ".streamDeckPlugin")
                with zipfile.ZipFile(path, "w") as package:
                    package.writestr(f"{name}.sdPlugin/manifest.json", json.dumps(manifest))
                    package.writestr(f"{name}.sdPlugin/plugin.mjs", f"// {marker}\n")
                return path

            manifest = {"UUID": "sample.update", "Version": "1.0.0", "CodePath": "plugin.mjs",
                        "Actions": [{"UUID": "sample.update.key"}]}
            previous = install(archive("sample.update", manifest, "previous"), destination)
            invalid = archive("invalid", ["not a manifest"], "invalid")
            with self.assertRaisesRegex(TypeError, "manifest must be an object"):
                PluginPackage(invalid, destination)
            unrelated = archive("unrelated", dict(manifest, UUID="sample.unrelated"), "unrelated")
            with (PluginPackage(unrelated, destination) as package,
                  self.assertRaisesRegex(ValueError, "installed plugin changed")):
                package.install(previous=previous)
            valid = archive("alternative-folder", dict(manifest, Version="2.0.0"), "replacement")
            with PluginPackage(valid, destination) as package:
                self.assertEqual(previous.script.read_text(), "// previous\n")
                with (patch("streamlux.plugins.exchange_plugin_directories", side_effect=OSError("exchange failed")),
                      self.assertRaisesRegex(OSError, "exchange failed")):
                    package.install(previous=previous)
                self.assertEqual(previous.script.read_text(), "// previous\n")
                current = package.install(previous=previous)
                self.assertEqual(package.plugin.script.read_text(), "// previous\n")
                self.assertEqual(current.script.read_text(), "// replacement\n")
                self.assertEqual((current.identity, current.version, current.root),
                                 (previous.identity, "2.0.0", previous.root))
            self.assertEqual(list(destination.iterdir()), [previous.root])

    def test_restart_replaces_only_the_requested_plugin_and_preserves_input_for_its_new_context(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            identities = ("sample.restart", "sample.unrelated")
            for identity in identities:
                plugin_dir = root / (identity + ".sdPlugin")
                plugin_dir.mkdir()
                (plugin_dir / "manifest.json").write_text(json.dumps({
                    "UUID": identity, "CodePath": "plugin.mjs",
                    "Actions": [{"UUID": identity + ".key", "States": [{}, {}]}],
                }))
                (plugin_dir / "plugin.mjs").touch()
            workspace = Workspace()
            changed, reports = [], []
            host = PluginHost(root, workspace, lambda: None, lambda: None, lambda *args: reports.append(args),
                              plugin_changed=lambda plugin: changed.append((plugin.identity, plugin.runtime_status)))
            self.addCleanup(host.close)
            plugin, other = (host.installed[identity] for identity in identities)
            for each in (plugin, other):
                each.process = Mock()
                each.socket = Mock()
                each.socket.get_state.return_value = Soup.WebsocketState.OPEN
            old_process, old_socket = plugin.process, plugin.socket
            other_process, other_socket = other.process, other.socket
            plugin.token = "expired-token"
            workspace.plugin_settings[plugin.identity] = {"stored": "global"}
            binding = Binding("plugin", value=plugin.identity + ".key", settings={"stored": "action"})
            page = Page("Studio", keys={"0,0": binding, "1,0": Binding("plugin", value=other.identity + ".key")})
            host.sync(page, "preview", PREVIEWS[0])
            slot, unrelated = host.slots["keys", "0,0"], host.slots["keys", "1,0"]
            retired, unrelated_context = slot.context, unrelated.context

            def receive(socket, event, **options):
                body = {"event": event, **options}
                host._message(socket, Soup.WebsocketDataType.TEXT, GLib.Bytes.new(json.dumps(body).encode()))

            def action_packets(socket):
                return [p for call in socket.send_text.call_args_list if "context" in (p := json.loads(call.args[0]))]

            receive(old_socket, "setTitle", context=retired, payload={"title": "Old runtime title"})
            host.event("keys", "0,0", "keyDown", source="usb")
            host.restart(plugin)
            host.restart(plugin)
            old_process.force_exit.assert_called_once()
            self.assertIn((plugin.identity, "Restarting"), changed)
            self.assertEqual([p["event"] for p in action_packets(old_socket)],
                             ["willAppear", "keyDown", "keyUp", "willDisappear"])
            self.assertFalse(slot.pressed_by)
            self.assertIsNone(slot.title)
            self.assertNotEqual(slot.context, retired)
            self.assertIs(other.process, other_process)
            self.assertIs(other.socket, other_socket)
            self.assertEqual(unrelated.context, unrelated_context)
            other_process.force_exit.assert_not_called()
            receive(old_socket, "setSettings", context=retired, payload={"stored": "stale"})
            host.tap("keys", "0,0", source="panel")

            def start(restarted):
                restarted.process = Mock()
                restarted.token = "fresh-token"

            with patch.object(host, "_start", side_effect=start) as launch:
                host._exited(old_process, Mock(), plugin)
                host._exited(old_process, Mock(), plugin)
                launch.assert_called_once_with(plugin)
            self.assertIsNot(plugin.process, old_process)
            socket = Mock()
            socket.get_state.return_value = Soup.WebsocketState.OPEN
            receive(socket, "registerPlugin", uuid=plugin.token)
            packets = action_packets(socket)
            self.assertEqual([(p["event"], p["context"]) for p in packets],
                             [(event, slot.context) for event in ("willAppear", "keyDown", "keyUp")])
            self.assertEqual([p["payload"]["state"] for p in packets], [1, 0, 0])
            self.assertEqual(packets[0]["payload"]["settings"], {"stored": "action"})
            self.assertEqual(workspace.plugin_settings[plugin.identity], {"stored": "global"})
            self.assertEqual(changed[-1], (plugin.identity, "Connected"))
            self.assertEqual(reports, [])

    def test_expired_or_interrupted_startup_cannot_deliver_old_actions(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            directory = root / "sample.startup.sdPlugin"
            directory.mkdir()
            action = "sample.startup.key"
            (directory / "manifest.json").write_text(json.dumps({
                "CodePath": "plugin.mjs", "Actions": [{"UUID": action, "States": [{}, {}]}],
            }))
            (directory / "plugin.mjs").touch()
            reports = []
            host = PluginHost(root, Workspace(), lambda: None, lambda: None, lambda *args: reports.append(args))
            self.addCleanup(host.close)
            plugin = host.actions[action]
            page = Page("Studio", keys={"0,0": Binding("plugin", value=action)})

            def register():
                socket = Mock()
                socket.get_state.return_value = Soup.WebsocketState.OPEN
                data = GLib.Bytes.new(json.dumps({"event": "registerPlugin", "uuid": plugin.token}).encode())
                host._message(socket, Soup.WebsocketDataType.TEXT, data)
                return [json.loads(call.args[0])["event"] for call in socket.send_text.call_args_list]

            plugin.process = Mock()
            plugin.token = "first-process"
            host.sync(page, "preview", PREVIEWS[0])
            host.event("keys", "0,0", "keyDown", source="usb")
            host.tap("keys", "0,0", source="panel")
            host.release_buttons()
            self.assertFalse(plugin.pending_inputs)
            self.assertIsNone(plugin.input_timeout)

            for _ in range(STARTUP_INPUT_LIMIT + 1):
                host.tap("keys", "0,0")
            self.assertFalse(plugin.pending_inputs)
            self.assertIn("too much input", reports[-1][0])

            host.tap("keys", "0,0")
            host._exited(plugin.process, Mock(), plugin)
            self.assertIsNone(plugin.process)
            self.assertFalse(plugin.pending_inputs)
            self.assertIsNone(plugin.input_timeout)

            plugin.process = Mock()
            plugin.token = "second-process"
            host.tap("keys", "0,0")
            with patch("streamlux.plugins.GLib.get_monotonic_time", return_value=plugin.input_deadline + 1):
                self.assertEqual(register(), ["deviceDidConnect", "willAppear"])
            self.assertIn("did not connect in time", reports[-1][0])
            self.assertFalse(host.has_pressed_actions("preview"))

            host.tap("keys", "0,0")
            self.assertEqual(host.slots["keys", "0,0"].state, 1)
            self.assertEqual([json.loads(call.args[0])["event"] for call in plugin.socket.send_text.call_args_list],
                             ["deviceDidConnect", "willAppear", "keyDown", "keyUp"])

    def test_feedback_images_follow_binding_state_target_and_view_across_pages(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            plugin_dir = root / "sample.cache.sdPlugin"
            plugin_dir.mkdir()
            action, opt_out = "sample.cache.key", "sample.cache.direct"
            (plugin_dir / "manifest.json").write_text(json.dumps({
                "CodePath": "plugin.mjs",
                "Actions": [{"UUID": action, "States": [{}, {}]},
                            {"UUID": opt_out, "DisableCaching": True, "States": [{"Image": "default.png"}]}],
            }))
            (plugin_dir / "plugin.mjs").touch()
            Image.new("RGB", (6, 6), "red").save(plugin_dir / "default.png")
            host = PluginHost(root, Workspace(), lambda: None, lambda: None, lambda *_: None)
            self.addCleanup(host.close)
            plugin = host.actions[action]
            plugin.process = Mock()
            plugin.socket = Mock()
            plugin.socket.get_state.return_value = Soup.WebsocketState.OPEN
            binding, direct = Binding("plugin", value=action), Binding("plugin", value=opt_out)
            page = Page("Studio", keys={"0,0": binding, "1,0": direct})
            away = Page("Away")
            other = (("second", page, PREVIEWS[0]),)
            host.sync(page, "first", PREVIEWS[0], additional=other)
            first = host.slots["keys", "0,0"]
            temporary = host.slots["keys", "1,0"]
            second = host._slot("keys", "0,0", "second")

            def receive(slot, event, **payload):
                message = {"event": event, "context": slot.context, "payload": payload}
                host._message(plugin.socket, Soup.WebsocketDataType.TEXT, GLib.Bytes.new(json.dumps(message).encode()))

            def image(slot, color, **payload):
                receive(slot, "setImage", image='<svg xmlns="http://www.w3.org/2000/svg" width="6" height="6">'
                                                f'<rect width="6" height="6" fill="{color}"/></svg>', **payload)

            def pixel(value):
                with Image.open(value) as frame:
                    return frame.convert("RGB").getpixel((0, 0))

            image(first, "#0000ff", state=0, target=2)
            in_render = host.display("keys", "0,0", binding)
            old_path = Path(str(in_render.image))
            for red in range(1, 25):
                image(first, f"#{red:02x}e000", state=0, target=2)
            self.assertTrue(old_path.is_file())
            self.assertEqual(len(list(Path(host.images.name).glob("*.png"))), 3)
            del in_render
            self.assertFalse(old_path.exists())
            image(first, "#ff6400", state=0, target=1)
            image(first, "#123456", state=1)
            image(second, "#654321", state=0)
            image(temporary, "#abc123")
            transient_path = Path(str(temporary.face().image))
            receive(first, "setTitle", title="Transient title")
            host.sync(away, "first", PREVIEWS[0], additional=other)
            self.assertFalse(transient_path.exists())
            Image.new("RGB", (6, 6), "blue").save(plugin_dir / "default.png")
            host.sync(page, "first", PREVIEWS[0], additional=other)
            returned = host.slots["keys", "0,0"]
            self.assertNotEqual(returned.context, first.context)
            image(first, "#fedcba", state=0, target=2)
            self.assertEqual(pixel(host.display("keys", "0,0", binding).image), (24, 224, 0))
            self.assertEqual(pixel(host.display("keys", "0,0", binding, hardware=True).image), (255, 100, 0))
            self.assertEqual(pixel(host.display("keys", "0,0", binding, view="second").image), (101, 67, 33))
            self.assertEqual(pixel(host.display("keys", "1,0", direct).image), (0, 0, 255))
            self.assertIsNone(returned.title)
            receive(returned, "setState", state=1)
            self.assertEqual(pixel(host.display("keys", "0,0", binding).image), (18, 52, 86))
            cleared = Path(str(returned.face().image))
            receive(returned, "setImage", state=1)
            self.assertFalse(cleared.exists())
            host.sync(away, "first", PREVIEWS[0], additional=other)
            host.sync(page, "first", PREVIEWS[0], additional=other)
            self.assertFalse(host.display("keys", "0,0", binding).image)

            current = host.slots["keys", "0,0"]
            image(current, "#010203", state=1)
            budget = current.face().image.size
            with patch("streamlux.plugins.INACTIVE_IMAGE_CACHE_BYTES", budget):
                host.sync(away, "first", PREVIEWS[0], additional=other)
            self.assertFalse(host._inactive_images)

    def test_profile_only_actions_keep_runtime_support_and_plugin_controlled_titles(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            plugin_dir = root / "sample.hidden.sdPlugin"
            plugin_dir.mkdir()
            action, public = "sample.hidden.profile", "sample.hidden.public"
            (plugin_dir / "manifest.json").write_text(json.dumps({
                "CodePath": "plugin.mjs",
                "Actions": [{"UUID": public, "Name": "Public"}, {
                    "UUID": action, "Name": "Profile action", "VisibleInActionsList": False,
                    "UserTitleEnabled": False, "Controllers": ["Keypad", "Encoder"], "States": [
                        {"Title": "Manifest idle", "FontFamily": "Verdana"},
                        {"Title": "Manifest live", "ShowTitle": False},
                    ],
                }],
            }))
            (plugin_dir / "plugin.mjs").touch()
            host = PluginHost(root, Workspace(), lambda: None, lambda: None, lambda *_: None)
            self.addCleanup(host.close)
            plugin = host.actions[action]
            plugin.process = Mock()
            plugin.socket = Mock()
            plugin.socket.get_state.return_value = Soup.WebsocketState.OPEN
            binding = Binding("plugin", "Saved idle", action, "saved-image.png", show_title=False,
                              title_style=TitleStyle(family="Arial"), plugin_alternate=KeyAppearance("Saved live"))
            dial, step, gesture = (Binding("plugin", value=action) for _ in range(3))
            page = Page("Studio", keys={"0,0": binding, "1,0": Binding("sequence", steps=[step]),
                                        "2,0": Binding("key_gestures", steps=[gesture, Binding(), Binding()])},
                        dials={"0:press": dial})
            self.assertEqual(host.choices("keys"), [(public, "Public")])
            self.assertEqual(host.choices("dials"), [])
            self.assertEqual(host.choices("multi"), [(public, "Public")])
            self.assertEqual(host.display("keys", "0,0", binding).title, "Manifest idle")
            host.sync(page, "preview", PREVIEWS[0])
            self.assertEqual({key[0] for key in host.slots}, {"keys", "dials", "multi", "gestures"})
            self.assertTrue(host.tap("dials", "0:press"))
            self.assertTrue(host.multi_step(step, "preview", False))
            self.assertTrue(host.tap("gestures", "2,0:0"))
            slot = host.slots["keys", "0,0"]
            face = host.display("keys", "0,0", binding)
            self.assertEqual((face.title, face.show_title, face.title_style.family, face.image),
                             ("Manifest idle", True, "Verdana", "saved-image.png"))

            def receive(event, **payload):
                message = {"event": event, "context": slot.context, "payload": payload}
                host._message(plugin.socket, Soup.WebsocketDataType.TEXT, GLib.Bytes.new(json.dumps(message).encode()))

            receive("setTitle", title="Plugin idle", state=0)
            calls = plugin.socket.send_text.call_count
            host.notify_title_changed(binding, text_changed=True)
            self.assertEqual(plugin.socket.send_text.call_count, calls)
            self.assertEqual(host.display("keys", "0,0", binding).title, "Plugin idle")
            self.assertTrue(host.tap("keys", "0,0"))
            face = host.display("keys", "0,0", binding)
            self.assertEqual((face.title, face.show_title), ("Manifest live", False))
            self.assertEqual((binding.title, binding.title_style.family, binding.plugin_alternate.title),
                             ("Saved idle", "Arial", "Saved live"))

    def test_keypad_state_switches_once_on_press_and_survives_page_changes_per_deck(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            plugin_dir = root / "sample.toggle.sdPlugin"
            plugin_dir.mkdir()
            action = "sample.toggle.key"
            (plugin_dir / "manifest.json").write_text(json.dumps({
                "Actions": [{"UUID": action, "States": [{"Title": "Idle"}, {"Title": "Live"}]}],
                "CodePath": "plugin.mjs",
            }))
            (plugin_dir / "plugin.mjs").touch()
            host = PluginHost(root, Workspace(), lambda: None, lambda: None, lambda *_: None)
            self.addCleanup(host.close)
            plugin = host.actions[action]
            plugin.process = Mock()
            plugin.socket = Mock()
            plugin.socket.get_state.return_value = Soup.WebsocketState.OPEN
            binding = Binding("plugin", value=action)
            step = Binding("plugin", value=action, multi_state=1)
            page = Page("Studio", keys={"0,0": binding, "1,0": Binding("sequence", steps=[step])})
            away = Page("Away")
            other = (("second", page, PREVIEWS[0]),)
            host.sync(page, "first", PREVIEWS[0], additional=other)
            slot = host.slots["keys", "0,0"]

            def packets(context):
                recorded = (json.loads(call.args[0]) for call in plugin.socket.send_text.call_args_list)
                return [packet for packet in recorded if packet.get("context") == context]

            host.event("keys", "0,0", "keyDown", source="usb")
            self.assertEqual(packets(slot.context)[-1]["payload"]["state"], 1)
            self.assertEqual(host.display("keys", "0,0", binding).title, "Live")
            self.assertEqual(host.display("keys", "0,0", binding, view="second").title, "Idle")
            host.event("keys", "0,0", "keyDown", source="usb")
            host.event("keys", "0,0", "keyDown", source="panel")
            host.event("keys", "0,0", "keyUp", source="usb")
            self.assertEqual([p["event"] for p in packets(slot.context)], ["willAppear", "keyDown"])

            host.sync(away, "first", PREVIEWS[0], additional=other)
            host.sync(page, "first", PREVIEWS[0], additional=other)
            self.assertEqual([(p["event"], p["payload"]["state"]) for p in packets(slot.context)],
                             [("willAppear", 0), ("keyDown", 1), ("keyUp", 1), ("willDisappear", 1)])
            returned = host.slots["keys", "0,0"]
            self.assertNotEqual(returned.context, slot.context)
            self.assertEqual(packets(returned.context)[0]["payload"]["state"], 1)
            host.event("keys", "0,0", "keyUp", source="panel")
            host.tap("keys", "0,0", source="panel")
            self.assertEqual([(p["event"], p["payload"]["state"]) for p in packets(returned.context)],
                             [("willAppear", 1), ("keyDown", 0), ("keyUp", 0)])

            multi = host.slots["multi", str(id(step))]
            self.assertTrue(host.multi_step(step, "first", False))
            self.assertEqual([(p["event"], p["payload"]["state"], p["payload"]["userDesiredState"])
                              for p in packets(multi.context) if p["event"] in {"keyDown", "keyUp"}],
                             [("keyDown", 0, 1), ("keyUp", 0, 1)])

    def test_encoder_keeps_hardware_and_software_canvas_feedback_separate(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            plugin_dir = root / "sample.canvas.sdPlugin"
            plugin_dir.mkdir()
            action = "sample.canvas.dial"
            (plugin_dir / "manifest.json").write_text(json.dumps({
                "Actions": [{"Name": "Canvas", "UUID": action, "Controllers": ["Encoder"], "Encoder": {"layout": "$X1"}}],
                "CodePath": "plugin.mjs",
            }))
            (plugin_dir / "plugin.mjs").touch()
            host = PluginHost(root, Workspace(), lambda: None, lambda: None, lambda *_: None)
            self.addCleanup(host.close)
            plugin = host.actions[action]
            plugin.process = Mock()
            plugin.socket = Mock()
            plugin.socket.get_state.return_value = Soup.WebsocketState.OPEN
            binding = Binding("plugin", "Canvas", action)
            page = Page("Studio", dials={"0:press": binding})
            host.sync(page, "preview", PREVIEWS[0])
            slot = host.slots["dials", "0:press"]

            def receive(event, **payload):
                message = {"event": event, "context": slot.context, "payload": payload}
                host._message(plugin.socket, Soup.WebsocketDataType.TEXT, GLib.Bytes.new(json.dumps(message).encode()))

            default = host.feedback_frame("dials", "0:press", binding, hardware=True)
            receive("setTitle", title="Software", target=2)
            software = host.feedback_frame("dials", "0:press", binding)
            self.assertNotEqual(software, default)
            self.assertEqual(host.feedback_frame("dials", "0:press", binding, hardware=True), default)
            receive("setImage", image='<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32">'
                                      '<rect width="32" height="32" fill="#33ccaa"/></svg>', target=1)
            hardware = host.feedback_frame("dials", "0:press", binding, hardware=True)
            self.assertNotEqual(hardware, default)
            self.assertEqual(host.feedback_frame("dials", "0:press", binding), software)
            receive("setTitle", target=2)
            self.assertEqual(host.feedback_frame("dials", "0:press", binding), default)
            receive("setImage", target=1)
            self.assertEqual(host.feedback_frame("dials", "0:press", binding, hardware=True), default)

    def test_title_edit_before_registration_follows_appearance_on_the_same_context(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            plugin_dir = root / "sample.titles.sdPlugin"
            plugin_dir.mkdir()
            action = "sample.titles.key"
            (plugin_dir / "manifest.json").write_text(json.dumps({
                "Actions": [{"Name": "Titles", "UUID": action, "States": [
                    {"Name": "Idle", "FontFamily": "Verdana", "FontStyle": "Regular"},
                    {"Name": "Live", "FontFamily": "Arial", "FontStyle": "Italic", "FontUnderline": True},
                ]}],
                "CodePath": "plugin.mjs",
            }))
            (plugin_dir / "plugin.mjs").touch()
            host = PluginHost(root, Workspace(), lambda: None, lambda: None, lambda *_: None)
            self.addCleanup(host.close)
            plugin = host.actions[action]
            plugin.process = Mock()
            plugin.token = "title-fixture"
            binding = Binding("plugin", "Original", action, settings={"slot": 4})
            page = Page("Studio", keys={"1,0": binding})
            host.sync(page, "preview", PREVIEWS[0])
            slot = host.slots["keys", "1,0"]
            slot.state = 1
            binding.title = "Updated"
            binding.show_title = False
            binding.title_style = TitleStyle("top", 19, "#aabbcc", font_style="Bold", underline=False)
            actual_style = host.display("keys", "1,0", binding).title_style
            self.assertEqual(actual_style, TitleStyle("top", 19, "#aabbcc", "Arial", "Bold", False))
            host.notify_title_changed(binding, text_changed=True)
            self.assertTrue(slot.title_change_pending)

            socket = Mock()
            socket.get_state.return_value = Soup.WebsocketState.OPEN

            def receive(packet):
                host._message(socket, Soup.WebsocketDataType.TEXT, GLib.Bytes.new(json.dumps(packet).encode()))

            receive({"event": "registerPlugin", "uuid": plugin.token})
            packets = [json.loads(call.args[0]) for call in socket.send_text.call_args_list]
            action_packets = [packet for packet in packets if packet.get("context") == slot.context]
            self.assertEqual([packet["event"] for packet in action_packets], ["willAppear", "titleParametersDidChange"])
            self.assertEqual(action_packets[-1], {
                "event": "titleParametersDidChange", "action": action, "context": slot.context, "device": "preview",
                "payload": {"settings": {"slot": 4}, "resources": {}, "controller": "Keypad", "state": 1,
                            "coordinates": {"column": 1, "row": 0}, "title": "Updated",
                            "titleParameters": {"fontFamily": "Arial", "fontSize": 19,
                                                "fontStyle": "Bold", "fontUnderline": False, "showTitle": False,
                                                "titleAlignment": "top", "titleColor": "#aabbcc"}},
            })
            self.assertFalse(slot.title_change_pending)
            calls = socket.send_text.call_count
            receive({"event": "setTitle", "context": slot.context, "payload": {"title": "Plugin output"}})
            self.assertEqual(slot.title, "Plugin output")
            self.assertEqual(socket.send_text.call_count, calls)

    def test_public_dial_presets_keep_their_feedback_keys(self):
        preset_keys = {
            "$X1": {"title", "icon"},
            "$A0": {"title", "canvas", "full-canvas"},
            "$A1": {"title", "icon", "value"},
            "$B1": {"title", "icon", "value", "indicator"},
            "$B2": {"title", "icon", "value", "indicator"},
            "$C1": {"title", "icon1", "icon2", "indicator1", "indicator2"},
        }
        for name, keys in preset_keys.items():
            with self.subTest(preset=name):
                layout = FeedbackLayout(encoder_preset(name), "Encoder")
                self.assertEqual(set(layout.items), keys)
                updated = layout.with_feedback({"title": {"rect": [0, 0, 1, 1], "value": "Live"}})
                self.assertEqual(updated.items["title"]["rect"], layout.items["title"]["rect"])
                self.assertEqual(updated.items["title"]["value"], "Live")
                self.assertEqual(len(updated.render(lambda *_: None)), 200 * 100 * 3)

    def test_archive_cannot_extract_outside_plugin_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            with zipfile.ZipFile(base / "fixture.zip", "w") as archive:
                archive.writestr("sample.sdPlugin/../../outside", "invalid")
            with self.assertRaises(ValueError):
                install(base / "fixture.zip", base / "plugins")
            self.assertFalse((base / "outside").exists())

    def test_native_entry_accepts_elf_and_rejects_windows_executables(self):
        with tempfile.TemporaryDirectory() as work:
            base = Path(work)
            path = base / "native.streamDeckPlugin"
            manifest = {"UUID": "fixture.native", "CodePath": "plugin",
                        "Actions": [{"UUID": "fixture.native.key"}]}
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("fixture.native.sdPlugin/manifest.json", json.dumps(manifest))
                archive.write(Path(sys.executable).resolve(), "fixture.native.sdPlugin/plugin")
            plugin = install(path, base / "plugins")
            self.assertFalse(plugin.uses_node)
            self.assertTrue(os.access(plugin.script, os.X_OK))

            path = base / "windows.streamDeckPlugin"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("fixture.win.sdPlugin/manifest.json", json.dumps(manifest))
                archive.writestr("fixture.win.sdPlugin/plugin", b"MZfixture")
            with self.assertRaisesRegex(ValueError, "Linux executable entry point"):
                install(path, base / "plugins")

    def test_linux_executable_registers_and_receives_key_events_without_node(self):
        action = "fixture.linux.key"
        workspace = Workspace()
        workspace.profile.page.keys["0,0"] = Binding("plugin", value=action)
        messages = []
        with tempfile.TemporaryDirectory() as work:
            base = Path(work)
            path = base / "linux.streamDeckPlugin"
            root = "fixture.linux.sdPlugin"
            manifest = {"UUID": "fixture.linux", "CodePath": "windows.exe", "CodePathLinux": "plugin",
                        "Actions": [{"Name": "Linux action", "UUID": action}]}
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(f"{root}/manifest.json", json.dumps(manifest))
                archive.writestr(f"{root}/windows.exe", b"MZ fixture")
                helper = zipfile.ZipInfo(f"{root}/helper")
                helper.create_system = 3
                helper.external_attr = 0o104755 << 16
                archive.writestr(helper, "#!/bin/sh\nexit 0\n")
                script = f"#!{sys.executable}\n" + textwrap.dedent(r"""
                    import json
                    import os
                    import sys
                    import gi
                    gi.require_version("Soup", "3.0")
                    from gi.repository import GLib, Soup

                    assert os.access("helper", os.X_OK)
                    args = dict(zip(sys.argv[1::2], sys.argv[2::2], strict=True))
                    client = Soup.Session()
                    loop = GLib.MainLoop()
                    sockets = []

                    def received(conn, kind, packet):
                        data = json.loads(packet.get_data())
                        event = data["event"]
                        context = data.get("context")
                        if event in ("willAppear", "keyUp"):
                            conn.send_text(json.dumps({
                                "event": "setTitle", "context": context,
                                "payload": {"title": "Released" if event == "keyUp" else "Linux ready"},
                            }))
                        if event == "keyDown":
                            conn.send_text(json.dumps({
                                "event": "setSettings", "context": context,
                                "payload": {"received": True},
                            }))

                    def connected(session, result):
                        connection = session.websocket_connect_finish(result)
                        sockets.append(connection)
                        connection.connect("message", received)
                        connection.connect("closed", lambda *_: loop.quit())
                        connection.send_text(json.dumps({
                            "event": args["-registerEvent"], "uuid": args["-pluginUUID"],
                        }))

                    client.websocket_connect_async(
                        Soup.Message.new("GET", "ws://127.0.0.1:" + args["-port"]),
                        None, None, GLib.PRIORITY_DEFAULT, None, connected,
                    )
                    loop.run()
                """)
                archive.writestr(f"{root}/plugin", script)
            directory = base / "plugins"
            plugin = install(path, directory)
            self.assertEqual(plugin.script.name, "plugin")
            self.assertFalse(plugin.uses_node)
            self.assertFalse((plugin.root / "helper").stat().st_mode & 0o4000)
            host = PluginHost(directory, workspace, lambda: None, lambda: None,
                              lambda message, error: messages.append(message))
            self.addCleanup(host.close)
            binding = workspace.profile.page.keys["0,0"]
            with patch("streamlux.plugins.plugin_node", side_effect=AssertionError("Native plugin requested Node.js")):
                host.sync(workspace.profile.page, "preview", PREVIEWS[0])
                self.wait_for(lambda: host.display("keys", "0,0", binding).title == "Linux ready")
                self.assertTrue(host.event("keys", "0,0", "keyDown"))
                self.assertTrue(host.event("keys", "0,0", "keyUp"))
                self.wait_for(lambda: host.display("keys", "0,0", binding).title == "Released")
                installed = host.installed[plugin.identity]
                process = installed.process
                host.restart(installed)
                self.wait_for(lambda: installed.process is not None and installed.process is not process
                              and host.display("keys", "0,0", binding).title == "Linux ready")
            self.assertEqual(binding.settings, {"received": True})
            self.assertEqual(messages, [])

    def test_press_ends_with_the_plugin_context_that_received_it(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            plugin_dir = directory / "sample.controls.sdPlugin"
            plugin_dir.mkdir()
            action = "sample.controls.button"
            (plugin_dir / "manifest.json").write_text(json.dumps({
                "Actions": [{"Name": "Controls", "UUID": action, "Controllers": ["Keypad", "Encoder"]}],
                "CodePath": "plugin.mjs",
            }))
            (plugin_dir / "plugin.mjs").touch()
            host = PluginHost(directory, Workspace(), lambda: None, lambda: None, lambda *_: None)
            self.addCleanup(host.close)
            plugin = host.actions[action]
            plugin.process = Mock()
            plugin.socket = Mock()
            plugin.socket.get_state.return_value = Soup.WebsocketState.OPEN
            page = Page("First", keys={"0,0": Binding("plugin", "", action)},
                        dials={"0:press": Binding("plugin", "", action)})
            other = Page("Second", keys={"0,0": Binding("plugin", "", action)},
                         dials={"0:press": Binding("plugin", "", action)})

            host.sync(page, "preview", PREVIEWS[0])
            first = {address: slot.context for address, slot in host.slots.items()}
            for group, address, control in (("keys", "0,0", "key"), ("dials", "0:press", "dial")):
                host.event(group, address, control + "Down")
                host.event(group, address, control + "Down")
            host.sync(other, "preview", PREVIEWS[0])
            second = {address: slot.context for address, slot in host.slots.items()}
            for group, address, control in (("keys", "0,0", "key"), ("dials", "0:press", "dial")):
                host.event(group, address, control + "Up")
                host.event(group, address, control + "Down")
                host.event(group, address, control + "Up")

            packets = [json.loads(call.args[0]) for call in plugin.socket.send_text.call_args_list]
            for address, first_context in first.items():
                control = "key" if address[0] == "keys" else "dial"
                for context, tail in ((first_context, ["willDisappear"]), (second[address], [])):
                    events = [packet["event"] for packet in packets if packet.get("context") == context]
                    self.assertEqual(events, ["willAppear", control + "Down", control + "Up"] + tail)

    def test_encoder_containers_use_active_sdk_settings_and_controller(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            plugin_dir = directory / "sample.stack.sdPlugin"
            plugin_dir.mkdir()
            action = "sample.stack.dial"
            key_action = "sample.stack.key"
            (plugin_dir / "manifest.json").write_text(json.dumps({
                "Actions": [{"Name": "Stackable dial", "UUID": action, "Controllers": ["Encoder"]},
                            {"Name": "Wheel action", "UUID": key_action, "Controllers": ["Keypad"]}],
                "CodePath": "plugin.mjs",
            }))
            (plugin_dir / "plugin.mjs").touch()
            host = PluginHost(directory, Workspace(), lambda: None, lambda: None, lambda *_: None)
            self.addCleanup(host.close)
            plugin = host.actions[action]
            plugin.process = Mock()
            plugin.socket = Mock()
            plugin.socket.get_state.return_value = Soup.WebsocketState.OPEN
            stack = DialStack([{"press": Binding("plugin", value=action, settings={"channel": i})}
                               for i in range(2)])
            page = Page("Studio", dial_stacks={"0": stack})

            host.sync(page, "preview", PREVIEWS[0])
            first = host.slots["dials", "0:press"].context
            host.event("dials", "0:press", "dialRotate", ticks=2)
            stack.selected = 1
            host.sync(page, "preview", PREVIEWS[0])
            second = host.slots["dials", "0:press"].context
            self.assertNotEqual(first, second)
            host.event("dials", "0:press", "touchTap", tapPos=[42, 30], hold=False)
            packets = [json.loads(call.args[0]) for call in plugin.socket.send_text.call_args_list]
            self.assertEqual([(p["event"], p["context"]) for p in packets if "context" in p],
                             [("willAppear", first), ("dialRotate", first), ("willDisappear", first),
                              ("willAppear", second), ("touchTap", second)])
            tap = packets[-1]["payload"]
            self.assertEqual(tap["settings"], {"channel": 1})
            self.assertEqual(tap["tapPos"], [42, 30])

            wheel = page.dial_stacks["0"] = DialStack([
                {"press": Binding("plugin", value=key_action, settings={"choice": "one"})},
                {"press": Binding("plugin", value=key_action, settings={"choice": "two"})},
            ], wheel=True)
            host.sync(page, "preview", PREVIEWS[0])
            first = host.slots["dials", "0:press"].context
            host.tap("dials", "0:press")
            host.event("dials", "0:press", "keyDown")
            host.tap("dials", "0:press")
            wheel.selected = 1
            host.sync(page, "preview", PREVIEWS[0])
            host.event("dials", "0:press", "keyUp")
            second = host.slots["dials", "0:press"].context
            host.tap("dials", "0:press")
            packets = [json.loads(call.args[0]) for call in plugin.socket.send_text.call_args_list]
            events = [p for p in packets if p.get("context") in {first, second}]
            self.assertEqual([p["event"] for p in events],
                             ["willAppear", "keyDown", "keyUp", "keyDown", "keyUp", "willDisappear",
                              "willAppear", "keyDown", "keyUp"])
            self.assertTrue(all(p["payload"]["controller"] == "Keypad" for p in events))
            self.assertEqual(events[-1]["payload"]["settings"], {"choice": "two"})

    def test_expanded_profile_keeps_separate_usb_and_virtual_sdk_coordinates(self):
        with tempfile.TemporaryDirectory() as temp:
            plugin_dir = Path(temp) / "sample.large.sdPlugin"
            plugin_dir.mkdir()
            action, another = "sample.large.button", "sample.large.second"
            (plugin_dir / "manifest.json").write_text(json.dumps({
                "Actions": [{"Name": "First", "UUID": action, "Controllers": ["Keypad", "Encoder", "Neo"]},
                            {"Name": "Second", "UUID": another}],
                "CodePath": "plugin.mjs",
            }))
            (plugin_dir / "plugin.mjs").touch()
            workspace = Workspace()
            host = PluginHost(Path(temp), workspace, lambda: None, lambda: None, lambda *_: None)
            self.addCleanup(host.close)
            plugin = host.actions[action]
            plugin.process = Mock()
            plugin.socket = Mock()
            plugin.socket.get_state.return_value = Soup.WebsocketState.OPEN
            profile, page = workspace.profile, workspace.profile.page
            page.keys = {address: Binding("plugin", value=action) for address in ("0,1", "8,3")}
            page.dial_stacks["5"] = DialStack([{"press": Binding("plugin", value=action)}])
            base = PREVIEWS[0]
            physical, virtual = "usb-deck", "streamlux-controls"

            host.sync(page, physical, base)
            usb_slot = host.slots["keys", "0,1"]
            fitted = fit_profile(base, profile)
            host.sync(page, physical, base, controls=fitted)
            self.assertIs(host.slots["keys", "0,1"], usb_slot)
            self.assertEqual(host.slots["keys", "8,3"].device, virtual)
            self.assertEqual(host.slots["dials", "5:press"].device, virtual)
            self.assertEqual([item["size"] for item in host.registration_info(plugin)["devices"]],
                             [{"columns": 4, "rows": 2}, {"columns": 9, "rows": 4}])

            host.event("keys", "0,1", "keyDown")
            host.event("keys", "0,1", "keyDown", source="panel")
            host.event("keys", "0,1", "keyUp", source="panel")
            host.event("dials", "5:press", "dialRotate", ticks=2, source="panel")
            host.event("keys", "0,1", "keyUp")
            host.sync(page, physical, base)
            self.assertIs(host.slots["keys", "0,1"], usb_slot)
            packets = [json.loads(call.args[0]) for call in plugin.socket.send_text.call_args_list]
            self.assertEqual([(p["event"], p["device"]) for p in packets if p["event"].startswith("deviceDid")],
                             [("deviceDidConnect", physical), ("deviceDidConnect", virtual),
                              ("deviceDidDisconnect", virtual)])
            inputs = [p for p in packets if p["event"] in {"keyDown", "keyUp", "dialRotate"}]
            self.assertEqual([(p["event"], p["device"]) for p in inputs],
                             [("keyDown", physical), ("dialRotate", virtual), ("keyUp", physical)])
            self.assertEqual(inputs[1]["payload"]["coordinates"], {"column": 5, "row": 0})

            host._closed(plugin.socket)
            plugin.token = "launch-token"
            host.sync(page, physical, base, controls=fitted)
            connection = Mock()
            connection.get_state.return_value = Soup.WebsocketState.OPEN
            host._message(connection, Soup.WebsocketDataType.TEXT, GLib.Bytes.new(
                json.dumps({"event": "registerPlugin", "uuid": plugin.token}).encode()))
            packets = [json.loads(call.args[0]) for call in connection.send_text.call_args_list]
            self.assertEqual([(p["event"], p["device"]) for p in packets], [
                ("deviceDidConnect", virtual), ("willAppear", physical),
                ("willAppear", virtual), ("willAppear", virtual),
            ])

            page.infobar = Binding("plugin", value=action)
            controls = fit_profile(base, profile)
            host.sync(page, physical, base, controls=controls)
            self.assertEqual(host.slots["infobar", "1,0"].device, virtual)
            self.assertFalse(host.devices[physical].infobar)
            self.assertTrue(host.devices[virtual].infobar)
            host.sync(page, physical, PREVIEWS[4], controls=controls)
            self.assertEqual(host.slots["infobar", "1,0"].device, physical)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required")
    def test_node_plugin_registers_renders_and_receives_key_events(self):
        workspace = Workspace()
        workspace.profile.page.keys["0,0"] = Binding("plugin", "", "sample.signal.key")
        messages = []
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            with zipfile.ZipFile(base / "fixture.zip", "w") as archive:
                archive.writestr("sample.signal.sdPlugin/manifest.json", json.dumps({
                    "Actions": [{"Name": "Signal", "UUID": "sample.signal.key"}],
                    "CodePath": "plugin.mjs"
                }))
                archive.writestr("sample.signal.sdPlugin/plugin.mjs", """
                    const options = Object.fromEntries(Array.from(
                        {length: (process.argv.length - 2) / 2},
                        (_, i) => process.argv.slice(2 + i * 2, 4 + i * 2)));
                    const ws = new WebSocket('ws://127.0.0.1:' + options['-port']);
                    ws.onopen = () => ws.send(JSON.stringify({
                        event: options['-registerEvent'], uuid: options['-pluginUUID']
                    }));
                    ws.onmessage = ({ data }) => {
                        const { context, event, payload } = JSON.parse(data);
                        if (event === 'willAppear') {
                            ws.send(JSON.stringify({event: 'logMessage', payload: {message: 'Fixture connected'}}));
                        }
                        if (event === 'willAppear' || event === 'keyUp') {
                            ws.send(JSON.stringify({context, event: 'setTitle',
                                payload: {title: event === 'willAppear' ? 'Connected' : 'Released'}}));
                        }
                        if (event === 'keyDown') {
                            ws.send(JSON.stringify({context, event: 'setSettings',
                                payload: {column: payload.coordinates.column}}));
                        }
                    };
                """)
            directory = base / "plugins"
            install(base / "fixture.zip", directory)
            host = PluginHost(directory, workspace, lambda: None, lambda: None,
                              lambda message, error: messages.append(message))
            self.addCleanup(host.close)
            page = workspace.profile.page
            binding = page.keys["0,0"]
            host.sync(page, "preview", PREVIEWS[0])
            self.assertTrue(host.event("keys", "0,0", "keyDown"))
            self.assertTrue(host.event("keys", "0,0", "keyUp"))
            self.wait_for(lambda: host.display("keys", "0,0", binding).title == "Released")
            self.assertEqual(binding.settings, {"column": 0})
            self.assertIn("SDK  [1.0.0] Fixture connected", host.actions[binding.value].log.text())
            self.assertEqual(messages, [])

    @unittest.skipUnless(shutil.which("node"), "Node.js is required")
    def test_browser_inspector_exchanges_plugin_settings_and_files_and_closes_with_its_binding(self):
        workspace = Workspace()
        workspace.profile.page.keys["0,0"] = Binding("plugin", "", "sample.inspector.key",
                                                       settings={"initial": True})
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "plugins"
            plugin = directory / "sample.inspector.sdPlugin"
            (plugin / "ui").mkdir(parents=True)
            (plugin / "manifest.json").write_text(json.dumps({
                "Actions": [{"Name": "Inspector", "UUID": "sample.inspector.key",
                             "PropertyInspectorPath": "ui/settings.html", "VisibleInActionsList": False}],
                "CodePath": "plugin.mjs"
            }))
            (plugin / "ui/settings.html").write_text('<html><body><script src="panel.js"></script></body></html>')
            (plugin / "ui/panel.js").write_text('window.connectElgatoStreamDeckSocket = () => {};')
            (plugin / "sample.txt").write_text("bundled resource")
            private = Path(temp) / "separate.txt"
            private.write_text("outside inspector")
            (plugin / "plugin.mjs").write_text("""
                const options = Object.fromEntries(Array.from(
                    {length: (process.argv.length - 2) / 2},
                    (_, i) => process.argv.slice(2 + i * 2, 4 + i * 2)));
                const ws = new WebSocket('ws://127.0.0.1:' + options['-port']);
                ws.onopen = () => ws.send(JSON.stringify({
                    event: options['-registerEvent'], uuid: options['-pluginUUID']
                }));
                ws.onmessage = ({ data }) => {
                    const { context, event, payload } = JSON.parse(data);
                    if (['propertyInspectorDidAppear', 'didReceiveSettings', 'sendToPlugin',
                            'didReceiveResources'].includes(event)) {
                        ws.send(JSON.stringify({context, event: 'sendToPropertyInspector', payload: {
                            event, fromPlugin: event === 'didReceiveResources' ? payload.resources : payload?.settings ?? payload
                        }}));
                    }
                };
            """)
            errors = []
            host = PluginHost(directory, workspace, lambda: None, lambda: None,
                              lambda message, error: errors.append(message) if error else None)
            self.addCleanup(host.close)
            page = workspace.profile.page
            self.assertEqual(host.choices("keys"), [])
            host.sync(page, "preview", PREVIEWS[0])
            self.wait_for(lambda: host.actions["sample.inspector.key"].socket is not None)

            url = host.open_inspector("keys", "0,0")
            inspector = host.inspector
            response = self.http_get(url)
            self.assertIn(b'window.connectElgatoStreamDeckSocket(...args)', response)
            self.assertIn(inspector.token.encode(), response)
            self.assertEqual(self.http_get(url.rsplit("/", 1)[0] + "/panel.js"), (plugin / "ui/panel.js").read_bytes())
            self.http_get(inspector.origin + "/ui/settings.html", expected_status=400)

            session, client = self.browser_socket(inspector.origin)
            received = []
            client.connect("message", lambda _, __, data: received.append(json.loads(bytes(data.get_data()))))
            client.send_text(json.dumps({"event": "registerPropertyInspector", "uuid": inspector.token}))
            self.wait_for(lambda: any(m.get("payload", {}).get("event") == "propertyInspectorDidAppear"
                                      for m in received))
            context = inspector.slot.context

            def send(event, payload=None, **extra):
                client.send_text(json.dumps({"event": event, "context": context, "payload": payload, **extra}))

            send("getSettings", id="read-action")
            self.wait_for(lambda: any(m.get("id") == "read-action" for m in received))
            initial = next(m for m in received if m.get("id") == "read-action")
            self.assertEqual(initial["payload"]["settings"], {"initial": True})
            send("setSettings", {"source": "inspector"})
            self.wait_for(lambda: any(m.get("payload", {}).get("fromPlugin") == {"source": "inspector"}
                                      for m in received))
            self.assertEqual(page.keys["0,0"].settings, {"source": "inspector"})
            send("sendToPlugin", ["payload"])
            self.wait_for(lambda: any(m.get("payload", {}).get("fromPlugin") == ["payload"] for m in received))
            send("setGlobalSettings", {"plugin-wide": 1})
            send("getGlobalSettings", id="read-global")
            self.wait_for(lambda: any(m.get("id") == "read-global" for m in received))
            self.assertEqual(workspace.plugin_settings["sample.inspector"], {"plugin-wide": 1})
            send("setResources", {"sample": "sample.txt"})
            self.wait_for(lambda: page.keys["0,0"].resources.get("sample") is not None)
            send("getResources", id="read-files")
            self.wait_for(lambda: any(m.get("id") == "read-files" for m in received))
            result = next(m for m in received if m.get("id") == "read-files")["payload"]["resources"]
            path = Path(result["sample"])
            self.assertTrue(path.is_relative_to(Path(temp) / "plugin-resources"))
            self.assertEqual(path.read_text(), "bundled resource")
            self.wait_for(lambda: any(m.get("payload", {}).get("fromPlugin") == result for m in received))
            send("setResources", {"outside": str(private)})
            self.wait_for(lambda: errors)
            self.assertEqual(host.resource_paths(page.keys["0,0"]), result)
            send("setResources", {})
            self.wait_for(lambda: not page.keys["0,0"].resources)

            host.sync(Page("Other page"), "preview", PREVIEWS[0])
            self.wait_for(lambda: client.get_state() != Soup.WebsocketState.OPEN)
            self.assertIsNone(host.inspector)
            session.abort()

    def http_get(self, url, expected_status=200):
        session = Soup.Session()
        message = Soup.Message.new("GET", url)
        result = []
        session.send_and_read_async(message, GLib.PRIORITY_DEFAULT, None,
                                    lambda caller, value: result.append(caller.send_and_read_finish(value)))
        self.wait_for(lambda: bool(result))
        self.assertEqual(message.get_status(), expected_status)
        return bytes(result[0].get_data())

    def browser_socket(self, origin):
        session = Soup.Session()
        message = Soup.Message.new("GET", origin.replace("http://", "ws://", 1) + "/")
        result = []
        session.websocket_connect_async(message, origin, None, GLib.PRIORITY_DEFAULT, None,
                                        lambda caller, value: result.append(caller.websocket_connect_finish(value)))
        self.wait_for(lambda: bool(result))
        return session, result[0]

    def wait_for(self, condition):
        context = GLib.MainContext.default()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if condition():
                return
            time.sleep(.01)
        self.fail("Timed out waiting for plugin event")
