"""Verify SDK application lifecycle events using real Linux processes."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

MONITOR = "fixture.lifecycle.monitor"
OTHER = "fixture.lifecycle.other"


def make_plugin(path, identity, applications):
    with zipfile.ZipFile(path, "w") as archive:
        root = identity + ".sdPlugin/"
        archive.writestr(root + "manifest.json", json.dumps({
            "Name": identity, "UUID": identity, "CodePath": "plugin.mjs",
            "Actions": [{"Name": "Application status", "UUID": identity + ".status"}],
            "ApplicationsToMonitor": applications,
        }))
        archive.writestr(root + "plugin.mjs", """
            const args = process.argv.slice(2);
            const options = Object.fromEntries(args.filter((_, n) => n % 2 === 0)
                .map((key, n) => [key, args[n * 2 + 1]]));
            const ws = new WebSocket('ws://127.0.0.1:' + options['-port']);
            const send = packet => ws.send(JSON.stringify(packet));
            const active = new Set();
            const history = [];
            let context;
            const update = () => {
                if (context) send({event: 'setTitle', context, payload: {title: active.size + ' running'}});
            };
            ws.onopen = () => send({event: options['-registerEvent'], uuid: options['-pluginUUID']});
            ws.onmessage = ({ data }) => {
                const packet = JSON.parse(data);
                const { event, payload } = packet;
                if (event === 'willAppear') {
                    context = packet.context;
                    update();
                } else if (event === 'willDisappear') {
                    context = undefined;
                } else if (event === 'applicationDidLaunch' || event === 'applicationDidTerminate') {
                    if (event === 'applicationDidLaunch') active.add(payload.application);
                    else active.delete(payload.application);
                    history.push(packet);
                    send({event: 'setGlobalSettings', payload: {history}});
                    update();
                }
            };
        """)


def exercise(folder, desktop, compact):
    from streamlux.model import Binding, Page, Store, Workspace
    from streamlux.plugins import install
    from streamlux.ui import Application, GLib

    unique = uuid4().hex[:12]
    native_name = f"streamlux-lifecycle-native-{unique}"
    windows_name = f"Streamlux-Lifecycle-Camera-{unique}.exe"
    camera_name = windows_name.casefold().removesuffix(".exe")
    private_name = f"streamlux-lifecycle-private-{unique}"
    executables = {}
    for label in (native_name, camera_name, private_name):
        executable = folder / label
        shutil.copy2(shutil.which("sleep"), executable)
        executables[label] = executable
    store = Store(folder / "workspace.json")
    workspace = Workspace()
    home = workspace.profile.page
    home.keys["0,0"] = Binding("plugin", "Application status", MONITOR + ".status")
    home.keys["1,0"] = Binding("plugin", "Private status", OTHER + ".status")
    another_page = Page("Other page")
    workspace.profile.pages.append(another_page)
    store.save(workspace)
    for identity, monitored in (
        (MONITOR, {"linux": [native_name, native_name], "windows": [windows_name], "mac": [private_name]}),
        (OTHER, {"linux": [private_name]}),
    ):
        archive = folder / (identity + ".streamDeckPlugin")
        make_plugin(archive, identity, monitored)
        install(archive, store.plugins)

    processes = []

    def run(name):
        process = subprocess.Popen([executables[name], "60"])
        processes.append(process)
        return process

    def stop(process):
        process.terminate()
        process.wait(timeout=4)

    first = run(native_name)
    app = Application(SimpleNamespace(config=store.path, preview=True, background=False))
    try:
        app.register(None)
        app.activate()
        win = app.window
        assert desktop in type(win.get_display()).__name__.casefold()
        if compact:
            win.set_default_size(960, 660)
        context = GLib.MainContext.default()

        def wait_until(predicate):
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                while context.pending():
                    context.iteration(False)
                if predicate():
                    return
                time.sleep(.005)
            raise AssertionError(f"Lifecycle fixture timed out. {win.workspace.plugin_settings}")

        def history(identity):
            return win.workspace.plugin_settings.get(identity, {}).get("history", [])

        def title(identity, address):
            slot = win.plugins.slots.get(("keys", address))
            return slot.title if slot and slot.binding.value == identity + ".status" else None

        def packet(event, name):
            return {"event": event, "payload": {"application": name}}

        launched, terminated = "applicationDidLaunch", "applicationDidTerminate"
        wait_until(lambda: title(MONITOR, "0,0") == "1 running")
        assert history(MONITOR) == [packet(launched, native_name)]
        assert history(OTHER) == []
        second = run(native_name)
        camera = run(camera_name)
        private = run(private_name)
        wait_until(lambda: title(MONITOR, "0,0") == "2 running" and title(OTHER, "1,0") == "1 running")
        expected_launches = [packet(launched, native_name), packet(launched, windows_name)]
        assert history(MONITOR) == expected_launches
        monitor = win.plugins.actions[MONITOR + ".status"]

        # A plugin keeps monitoring after its action leaves the visible page.
        win.choose_page(win.profile.pages[1])
        wait_until(lambda: not win.plugins.slots)
        original_socket = monitor.socket
        stop(first)
        stop(private)
        wait_until(lambda: history(OTHER) == [packet(launched, private_name), packet(terminated, private_name)])
        assert history(MONITOR) == expected_launches
        stop(second)
        wait_until(lambda: len(history(MONITOR)) == 3)
        stop(camera)
        wait_until(lambda: len(history(MONITOR)) == 4)
        assert history(MONITOR)[2:] == [packet(terminated, native_name), packet(terminated, windows_name)]
        assert monitor.socket is original_socket
        win.choose_page(win.profile.pages[0])
        wait_until(lambda: title(MONITOR, "0,0") == "0 running" and title(OTHER, "1,0") == "0 running")
        print(f"{desktop}: SDK application startup, launch, last-instance exit, and plugin isolation passed")
    finally:
        app.close_application()
        for process in processes:
            if process.poll() is None:
                stop(process)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), default="x11")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.payload.resolve()))
    with tempfile.TemporaryDirectory(prefix="streamlux-lifecycle-") as directory:
        exercise(Path(directory), args.desktop, args.compact)


if __name__ == "__main__":
    main()
