"""A short-lived browser property inspector for one installed plugin action."""

import json
import mimetypes
import re
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import gi

gi.require_version("Soup", "3.0")
from gi.repository import GLib, Soup

MAX_WEB_ASSET = 8 * 1024 * 1024
EVENT = "registerPropertyInspector"
WEB_ASSETS = {
    ".css", ".gif", ".ico", ".jpeg", ".jpg", ".js", ".json", ".mjs", ".png", ".svg", ".ttf", ".webp",
    ".woff", ".woff2",
}


class Inspector:
    def __init__(self, slot, root, entry, registration, action_info, dispatch, state):
        self.slot = slot
        self.root = root.resolve()
        self.entry = entry
        self.token = uuid4().hex
        self.prefix = f"/inspector/{uuid4().hex}/"
        self.dispatch = dispatch
        self.state = state
        self.socket = None
        self.pending = set()
        self.expiry = None
        self.server = Soup.Server()
        self.server.add_handler(self.prefix, self.serve)
        self.server.add_websocket_handler(None, None, None, self.connect)
        self.server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
        self.port = self.server.get_uris()[0].get_port()
        self.origin = f"http://127.0.0.1:{self.port}"
        self.url = self.origin + self.prefix + quote(entry.relative_to(self.root).as_posix())
        self.arguments = [str(self.port), self.token, EVENT, json.dumps(registration), json.dumps(action_info)]
        self.expiry = GLib.timeout_add_seconds(90, self.expire)

    def serve(self, server, message, path, query):
        if (message.get_method() != "GET" or not path.startswith(self.prefix)
                or message.get_request_headers().get_one("Host") != f"127.0.0.1:{self.port}"):
            message.set_status(404, None)
            return
        target = (self.root / path.removeprefix(self.prefix)).resolve()
        entry_page = target == self.entry
        if not target.is_relative_to(self.root) or (not entry_page and target.suffix.lower() not in WEB_ASSETS):
            message.set_status(404, None)
            return

        try:
            with target.open("rb") as source:
                data = source.read(MAX_WEB_ASSET + 1)
            if len(data) > MAX_WEB_ASSET:
                message.set_status(413, None)
                return
            if entry_page:
                data = self.bootstrap(data.decode("utf-8-sig")).encode()
        except (OSError, UnicodeError):
            message.set_status(404, None)
            return

        headers = message.get_response_headers()
        headers.replace("Referrer-Policy", "no-referrer")
        headers.replace("Cache-Control", "no-store")
        headers.replace("X-Content-Type-Options", "nosniff")
        content_type = "text/html; charset=utf-8" if entry_page else mimetypes.guess_type(target)[0]
        message.set_response(content_type or "application/octet-stream", Soup.MemoryUse.COPY, data)
        message.set_status(200, None)

    def bootstrap(self, document):
        arguments = json.dumps(self.arguments).replace("<", "\\u003c")
        script = f"""
<script>
window.addEventListener("load", () => {{
    const args = {arguments};
    let attempts = 0;
    function connect() {{
        if (typeof window.connectElgatoStreamDeckSocket === "function") {{
            window.connectElgatoStreamDeckSocket(...args);
        }} else if (++attempts < 100) {{
            setTimeout(connect, 100);
        }}
    }}
    connect();
}}, {{ once: true }});
</script>
"""
        end = re.search(r"</body\s*>", document, re.IGNORECASE)
        return document[:end.start()] + script + document[end.start():] if end else document + script

    def connect(self, server, message, path, connection):
        origin = message.get_request_headers().get_one("Origin")
        if origin != self.origin or path != "/" or len(self.pending) >= 4:
            connection.close(Soup.WebsocketCloseCode.POLICY_VIOLATION, "Inspector origin required")
            return
        self.pending.add(connection)
        connection.set_max_incoming_payload_size(MAX_WEB_ASSET)
        connection.connect("message", self.receive)
        connection.connect("closed", self.closed)

    def receive(self, connection, encoding, data):
        if encoding != Soup.WebsocketDataType.TEXT:
            return
        try:
            body = json.loads(bytes(data.get_data()))
        except (UnicodeError, ValueError):
            return
        if not isinstance(body, dict):
            return
        if self.socket is connection:
            self.dispatch(self, body)
        elif body.get("event") == EVENT and body.get("uuid") == self.token and not self.socket:
            self.pending.discard(connection)
            self.socket = connection
            if self.expiry:
                GLib.source_remove(self.expiry)
                self.expiry = None
            self.state(self, True)
        else:
            connection.close(Soup.WebsocketCloseCode.POLICY_VIOLATION, "Inspector registration required")

    def send(self, body):
        if self.socket and self.socket.get_state() == Soup.WebsocketState.OPEN:
            self.socket.send_text(json.dumps(body))

    def closed(self, connection):
        self.pending.discard(connection)
        if self.socket is connection:
            self.close()

    def expire(self):
        self.expiry = None
        self.close()
        return GLib.SOURCE_REMOVE

    def close(self):
        if not self.server:
            return
        server, self.server = self.server, None
        socket, self.socket = self.socket, None
        if self.expiry:
            GLib.source_remove(self.expiry)
            self.expiry = None
        self.state(self, False if socket else None)
        if socket and socket.get_state() == Soup.WebsocketState.OPEN:
            socket.close(Soup.WebsocketCloseCode.GOING_AWAY, None)
        for connection in tuple(self.pending):
            if connection.get_state() == Soup.WebsocketState.OPEN:
                connection.close(Soup.WebsocketCloseCode.GOING_AWAY, None)
        self.pending.clear()
        server.disconnect()


def inspector_entry(plugin, action):
    filename = plugin.actions[action].get("PropertyInspectorPath") or plugin.inspector
    if not isinstance(filename, str):
        return None
    root = plugin.root.resolve()
    target = (root / Path(filename)).resolve()
    if target.is_relative_to(root) and target.suffix.lower() in {".htm", ".html"} and target.is_file():
        return target
    return None
