"""Verify SDK browser handoff and callback delivery through the desktop launcher."""

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

PLUGIN = "fixture.browser-links"
ACTION = PLUGIN + ".open"
BROWSER = "dev.streamlux.QaSdkBrowser.desktop"
PLUGIN_URL = "https://example.test/authorize?next=a%2Fb#confirm"
INSPECTOR_URL = "http://example.test/help?topic=setup%20guide"
PASSIVE = "/authorize%2Freturn?code=example%2Bcode&state=a%20b&streamdeck=hidden#done"
ACTIVE = "/finish?code=second&state=a%20b#complete"


def executable(path, commands):
    path.write_text("#!/bin/sh\n" + commands + "\n")
    path.chmod(0o755)


def install_desktop_fixtures(work, payload):
    repository = Path(__file__).resolve().parents[1]
    apps = work / "data/applications"
    apps.mkdir(parents=True)
    config = work / "config"
    config.mkdir()
    binaries = work / "bin"
    binaries.mkdir()
    os.environ["XDG_DATA_HOME"] = str(apps.parent)
    os.environ["XDG_CONFIG_HOME"] = str(config)
    os.environ["PATH"] = str(binaries) + os.pathsep + os.environ["PATH"]
    launcher = payload.parent.parent / "bin/streamlux"
    if (payload / "entrypoint.py").is_file() and launcher.is_file():
        executable(binaries / "streamlux", f'exec {shlex.quote(str(launcher))} "$@"')
        native_entry = payload.parent.parent / "share/applications/dev.streamlux.Streamlux.desktop"
    else:
        executable(binaries / "streamlux", f'PYTHONPATH={shlex.quote(str(payload))} '
                   f'exec {shlex.quote(sys.executable)} -m streamlux "$@"')
        native_entry = repository / "packaging/dev.streamlux.Streamlux.desktop"
    entry = apps / native_entry.name
    entry.write_bytes(native_entry.read_bytes())
    browser = binaries / "record-browser"
    log = work / "browser.log"
    executable(browser, "printf '%s\\n' \"$1\" >> " + shlex.quote(str(log)))
    types = ("x-scheme-handler/http", "x-scheme-handler/https")
    (apps / BROWSER).write_text(
        "[Desktop Entry]\nType=Application\nName=SDK browser fixture\n"
        f"Exec={browser} %u\nMimeType={';'.join(types)};\n")
    associations = "".join(f"{kind}={BROWSER};\n" for kind in types)
    (config / "mimeapps.list").write_text(f"[Default Applications]\n{associations}")
    subprocess.run(["update-desktop-database", str(apps)], check=True)
    return entry, log


def install_plugins(store, callback_log):
    for identity in (PLUGIN, PLUGIN + ".other"):
        root = store.plugins / f"{identity}.sdPlugin"
        root.mkdir(parents=True)
        (root / "manifest.json").write_text(json.dumps({
            "Name": identity, "UUID": identity, "SDKVersion": 3, "CodePath": "plugin.mjs",
            "PropertyInspectorPath": "inspector.html", "Actions": [{"UUID": identity + ".open"}],
        }))
        (root / "inspector.html").write_text("<html><body></body></html>")
        (root / "plugin.mjs").write_text(f"""
            import {{ appendFileSync }} from "node:fs";
            const args = process.argv.slice(2);
            const options = Object.fromEntries(args.filter((_, n) => n % 2 === 0)
                .map((key, n) => [key, args[n * 2 + 1]]));
            const ws = new WebSocket("ws://127.0.0.1:" + options["-port"]);
            ws.onopen = () => setTimeout(() => ws.send(JSON.stringify({{
                event: options["-registerEvent"], uuid: options["-pluginUUID"]
            }})), 150);
            ws.onmessage = ({{ data }}) => {{
                const packet = JSON.parse(data);
                if (packet.event === "didReceiveDeepLink")
                    appendFileSync({json.dumps(str(callback_log))}, JSON.stringify(packet) + "\\n");
                if (packet.event === "keyDown")
                    ws.send(JSON.stringify({{event: "openUrl", payload: {{url: {json.dumps(PLUGIN_URL)}}}}}));
            }};
        """)


def exercise(entry, browser_log, callback_log, desktop, compact):
    from streamlux.model import Binding
    from streamlux.plugins import Gio, GLib, Soup
    from streamlux.ui import Application

    app = Application(SimpleNamespace(config=None, preview=False, background=True))
    workspace = app.store.load()
    workspace.preferred_deck = ""
    app.store.save(workspace)
    install_plugins(app.store, callback_log)
    app.register(None)
    context = GLib.MainContext.default()

    def wait_until(predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(.01)
        activity = app.window.activity[-5:] if app.window is not None else []
        raise AssertionError(f"SDK browser fixture did not settle. {activity}")

    def callbacks():
        if not callback_log.is_file():
            return []
        return [json.loads(line) for line in callback_log.read_text().splitlines()]

    def opened():
        return browser_log.read_text().splitlines() if browser_log.is_file() else []

    info = Gio.AppInfo.get_default_for_uri_scheme("streamdeck")
    try:
        assert info.get_id() == entry.name and info.supports_uris() and app.window is None
        prefix = f"streamdeck://plugins/message/{PLUGIN}"
        assert Gio.AppInfo.launch_default_for_uri(prefix + PASSIVE, None)
        wait_until(lambda: len(callbacks()) == 1)
        win = app.window
        if compact:
            win.set_default_size(960, 660)
        assert desktop in type(win.get_display()).__name__.casefold()
        assert not win.get_mapped()
        assert not win.plugins.slots and win.plugins.installed[PLUGIN + ".other"].process is None
        assert info.launch_uris([prefix + ACTIVE], None)
        wait_until(lambda: win.get_mapped() and len(callbacks()) == 2)
        assert callbacks() == [{"event": "didReceiveDeepLink", "payload": {"url": url}}
                               for url in (PASSIVE, ACTIVE)]

        win.deck_page.keys["0,0"] = Binding("plugin", "Open browser", ACTION)
        win.refresh()
        assert win.plugins.tap("keys", "0,0")
        wait_until(lambda: opened() == [PLUGIN_URL])

        inspector_url = win.plugins.open_inspector("keys", "0,0")
        inspector = win.plugins.inspector
        session = Soup.Session()
        message = Soup.Message.new("GET", f"ws://127.0.0.1:{inspector.port}/")
        sockets = []
        session.websocket_connect_async(message, inspector.origin, None, GLib.PRIORITY_DEFAULT, None,
                                        lambda obj, result, *_: sockets.append(obj.websocket_connect_finish(result)))
        wait_until(lambda: sockets)
        socket = sockets[0]
        socket.send_text(json.dumps({"event": "registerPropertyInspector", "uuid": inspector.token}))
        wait_until(lambda: inspector.socket is not None)
        socket.send_text(json.dumps({"event": "openUrl", "payload": {"url": INSPECTOR_URL}}))
        wait_until(lambda: opened() == [PLUGIN_URL, INSPECTOR_URL])
        socket.send_text(json.dumps({"event": "openUrl", "payload": {"url": "file:///tmp/private-callback"}}))
        wait_until(lambda: any("Expected an HTTP or HTTPS address" in text for text, _ in win.activity))
        assert opened() == [PLUGIN_URL, INSPECTOR_URL]
        assert "private-callback" not in repr(win.activity)
        assert inspector_url.startswith(inspector.origin)
    finally:
        app.close_application()
    print(f"{desktop}: opened SDK links in the default browser and returned desktop callbacks to their plugin")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--desktop", choices=("x11", "wayland"), required=True)
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    payload = args.payload.resolve()
    sys.path.insert(0, str(payload))
    with tempfile.TemporaryDirectory(prefix="streamlux-sdk-links-") as directory:
        work = Path(directory)
        entry, browser_log = install_desktop_fixtures(work, payload)
        exercise(entry, browser_log, work / "callbacks.log", args.desktop, args.compact)


if __name__ == "__main__":
    main()
