import json
import shutil
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from streamlux.hardware import PREVIEWS
from streamlux.model import Binding, Workspace
from streamlux.plugins import GLib, PluginHost, install


class PluginTest(unittest.TestCase):
    def test_archive_cannot_extract_outside_plugin_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            with zipfile.ZipFile(base / "fixture.zip", "w") as archive:
                archive.writestr("sample.sdPlugin/../../outside", "invalid")
            with self.assertRaises(ValueError):
                install(base / "fixture.zip", base / "plugins")
            self.assertFalse((base / "outside").exists())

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
            self.wait_for(lambda: host.display("keys", "0,0", binding).title == "Connected")
            self.assertTrue(host.event("keys", "0,0", "keyDown"))
            self.assertTrue(host.event("keys", "0,0", "keyUp"))
            self.wait_for(lambda: host.display("keys", "0,0", binding).title == "Released")
            self.assertEqual(binding.settings, {"column": 0})
            self.assertEqual(messages, [])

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
