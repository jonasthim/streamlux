"""Home Assistant state, room discovery, and services over its WebSocket API."""

import json
import re
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit, urlunsplit

import gi

gi.require_version("Soup", "3.0")
from gi.repository import Gio, GLib, Soup

from .storage import atomic_file

ENTITY_SWITCH_SERVICES = {"ha_toggle": "toggle", "ha_on": "turn_on", "ha_off": "turn_off"}
ENTITY_STATE_ACTIONS = {*ENTITY_SWITCH_SERVICES, "ha_brightness", "ha_cycle", "ha_sensor"}
HA_ACTIONS = (*ENTITY_SWITCH_SERVICES, "ha_brightness", "ha_cycle", "ha_scene", "ha_sensor",
              "ha_room", "ha_room_toggle", "ha_room_channel")
HA_CONTROL_ACTIONS = tuple(kind for kind in HA_ACTIONS if kind not in {"ha_room", "ha_room_channel"})
ROOM_ACTIONS = {"ha_room", "ha_room_toggle", "ha_room_channel"}
ROOM_DOMAINS = {"light", "switch"}
CONTROL_DOMAINS = {kind: ROOM_DOMAINS | {"fan", "input_boolean"} for kind in ENTITY_SWITCH_SERVICES}
CONTROL_DOMAINS.update(ha_brightness={"light"}, ha_cycle={"light"}, ha_scene={"scene"})
ENTITY_ID = re.compile(r"[a-z][a-z0-9_]*\.[a-z0-9_]+\Z")


def websocket_url(value):
    invalid = "Enter the Home Assistant server URL, such as https://homeassistant.example.org"
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError as error:
        raise ValueError(invalid) from error
    if (parts.scheme not in {"http", "https", "ws", "wss"} or not parts.hostname or parts.username is not None
            or port == 0 or parts.query or parts.fragment or any(char.isspace() for char in parts.netloc)):
        raise ValueError(invalid)
    endpoint = parts.path.rstrip("/")
    if not endpoint.endswith("/api/websocket"):
        endpoint += "/api/websocket"
    return urlunsplit(("wss" if parts.scheme in {"https", "wss"} else "ws", parts.netloc, endpoint, "", ""))


def entity_domain(value):
    if not isinstance(value, str) or not ENTITY_ID.fullmatch(value):
        raise ValueError("Enter a Home Assistant entity ID such as light.desk")
    return value.split(".", 1)[0]


def validate_entity(kind, value):
    if kind in ROOM_ACTIONS:
        if not value.strip() and kind != "ha_room_channel":
            raise ValueError("Enter an area ID, area name, or dashboard room title")
        return
    domain = entity_domain(value)
    if kind in CONTROL_DOMAINS and domain not in CONTROL_DOMAINS[kind]:
        raise ValueError("The entity type does not support this Home Assistant action")


def matching_room(rooms, target):
    exact = next((name for name in rooms if name.casefold() == target.casefold()), None)
    if exact is not None or not target.startswith("card:"):
        return exact
    # StreamController exports the slug of a dashboard card title as its room ID.
    candidates = [name for name in rooms
                  if (re.sub(r"[^a-z0-9]+", "_", name.casefold()).strip("_") or "card") == target[5:]]
    return candidates[0] if len(candidates) == 1 else None


@dataclass
class HomeAssistantAction:
    kind: str
    target: str
    brightness: dict[str, int]
    callback: Callable[[str | None, str | None], None] | None = None
    canceled: bool = False

    def cancel(self):
        self.callback = None
        self.canceled = True


def dashboard_rooms(document, view_path=""):
    rooms = {}

    def entities(value, depth=0):
        if depth > 12:
            return
        if isinstance(value, str) and ENTITY_ID.fullmatch(value):
            yield value, ""
        elif isinstance(value, list):
            for item in value:
                yield from entities(item, depth + 1)
        elif isinstance(value, dict):
            entity, name = value.get("entity"), value.get("name")
            if isinstance(entity, str) and ENTITY_ID.fullmatch(entity):
                yield entity, " ".join(name.split()) if isinstance(name, str) else ""
            for key in ("entities", "cards", "sections"):
                yield from entities(value.get(key), depth + 1)

    def collect(cards, depth=0, *, titled=True):
        if depth > 12 or not isinstance(cards, list):
            return
        for card in cards:
            if not isinstance(card, dict):
                continue
            title = card.get("title")
            if titled and isinstance(title, str) and title.strip():
                controls = {}
                for entity, name in entities(card):
                    if entity_domain(entity) in ROOM_DOMAINS and not controls.get(entity):
                        controls[entity] = name
                if controls:
                    rooms.setdefault(title.strip(), controls)
            collect(card.get("cards"), depth + 1)
            collect(card.get("sections"), depth + 1, titled=not view_path)

    views = document.get("views")
    views = [view for view in views if isinstance(view, dict)] if isinstance(views, list) else []
    if view_path:
        views = [view for view in views if view.get("path") == view_path]
        if not views:
            raise ValueError(f"Home Assistant dashboard has no view named {view_path}")
    collect(views, titled=not view_path)
    return rooms


def light_brightness(state):
    attributes = state.get("attributes")
    if state.get("state") == "on" and isinstance(attributes, dict):
        value = attributes.get("brightness")
        if type(value) is int and 0 <= value <= 255:
            return round(value * 100 / 255)


class HomeAssistant:
    def __init__(self, path, changed):
        self.path = Path(path) if path is not None else None
        self.changed = changed
        self.url = self.token = self.dashboard = ""
        try:
            if self.path is not None:
                saved = json.loads(self.path.read_text())
                self.url, self.token, self.dashboard = (str(saved.get(key, "")) for key in ("url", "token", "dashboard"))
                if self.url:
                    websocket_url(self.url)
        except (OSError, ValueError, AttributeError):
            self.url = self.token = self.dashboard = ""
        self.soup = Soup.Session(timeout=8)
        self.socket = None
        self.connecting = None
        self.ready = False
        self.states = {}
        self.waiting = []
        self.pending = {}
        self.next_id = 1
        self.timeout = None
        self.observed_at = float("-inf")
        self.control_queue = deque()
        self.active_control = None
        self.control_source = None
        self.connection_probe = None

    def configure(self, url, token, dashboard=""):
        url, token, dashboard = (text.strip() for text in (url, token, dashboard))
        if url or token:
            websocket_url(url)
            if not token or len(token) > 4096 or any(char.isspace() for char in token):
                raise ValueError("Enter a Home Assistant long-lived access token")
        if self.path is not None:
            with atomic_file(self.path, "w") as handle:
                json.dump({"url": url, "token": token, "dashboard": dashboard}, handle)
        self.close()
        self.url, self.token, self.dashboard = url, token, dashboard
        self.observed_at = float("-inf")

    def save_connection(self, url, token, dashboard, done):
        if not (url.strip() or token.strip()):
            self.configure("", "", "")
            done(None)
            return

        probe = HomeAssistant(None, lambda: None)
        probe.configure(url, token, dashboard)
        self.cancel_connection_probe()
        self.connection_probe = probe

        def finish(error, states=None):
            if self.connection_probe is not probe:
                return
            self.connection_probe = None
            probe.close()
            if not error:
                try:
                    self.configure(probe.url, probe.token, probe.dashboard)
                    self.state_snapshot(states, None)
                    self.observe()
                except (OSError, ValueError, GLib.Error) as failure:
                    error = str(failure)
            done(error)

        def states_loaded(states, error):
            if error or not isinstance(states, list):
                finish(error or "Home Assistant returned invalid states")
            elif probe.dashboard:
                probe.rooms(lambda _rooms, failure: finish(failure, states))
            else:
                finish(None, states)

        probe.request({"type": "get_states"}, states_loaded)

    def cancel_connection_probe(self):
        probe, self.connection_probe = self.connection_probe, None
        if probe is not None:
            probe.close()

    def observe(self):
        if self.url and self.token and not (self.socket or self.connecting) and monotonic() - self.observed_at >= 10:
            self.observed_at = monotonic()
            self.connect()

    def request(self, payload, callback, *, available=None):
        if not self.url or not self.token:
            raise ValueError("Connect Home Assistant in Streamlux Settings")
        if len(self.waiting) + len(self.pending) >= 32:
            raise ValueError("Wait for the pending Home Assistant requests")
        if self.ready:
            self.send(payload, callback, available)
        else:
            self.waiting.append((payload, callback, available))
            if self.connecting is None and self.socket is None:
                self.connect()

    def connect(self):
        message = Soup.Message.new("GET", websocket_url(self.url))
        if message is None:
            self.disconnect("Could not use the Home Assistant server URL")
            return
        connection = self.connecting = Gio.Cancellable.new()
        message.add_flags(Soup.MessageFlags.NO_REDIRECT)
        self.timeout = GLib.timeout_add_seconds(8, self.expire)

        def established(session, result):
            try:
                socket = session.websocket_connect_finish(result)
            except GLib.Error:
                if self.connecting is connection:
                    self.disconnect("Could not connect to Home Assistant")
                return
            if self.connecting is not connection:
                socket.close(Soup.WebsocketCloseCode.GOING_AWAY, None)
                return
            self.connecting = None
            self.socket = socket
            socket.set_max_incoming_payload_size(8 * 1024 * 1024)
            socket.connect("message", self.on_message)
            socket.connect("closed", self.disconnected)

        self.soup.websocket_connect_async(message, None, None, GLib.PRIORITY_DEFAULT, connection, established)

    def expire(self):
        self.timeout = None
        self.disconnect("Home Assistant authentication timed out")
        return GLib.SOURCE_REMOVE

    def send(self, payload, callback, available=None):
        if available is not None and not available():
            callback(None, None)
            return
        request = self.next_id
        self.next_id += 1
        timeout = GLib.timeout_add_seconds(8, self.expire_request, request)
        self.pending[request] = callback, timeout
        self.socket.send_text(json.dumps({**payload, "id": request}))

    def expire_request(self, request):
        if entry := self.pending.pop(request, None):
            entry[0](None, "Home Assistant did not confirm the request")
        return GLib.SOURCE_REMOVE

    def on_message(self, socket, data_type, data):
        if socket is not self.socket or data_type != Soup.WebsocketDataType.TEXT:
            return
        try:
            message = json.loads(data.get_data())
        except (ValueError, UnicodeError):
            return
        if not isinstance(message, dict):
            return
        kind = message.get("type")
        if kind == "auth_required" and not self.ready:
            self.socket.send_text(json.dumps({"type": "auth", "access_token": self.token}))
        elif kind == "auth_invalid":
            self.disconnect("Home Assistant rejected the access token")
        elif kind == "auth_ok" and not self.ready:
            if self.timeout is not None:
                GLib.source_remove(self.timeout)
                self.timeout = None
            self.ready = True
            if self.path is not None:
                self.send({"type": "subscribe_events", "event_type": "state_changed"}, lambda *_: None)
                self.send({"type": "get_states"}, self.state_snapshot)
            waiting, self.waiting = self.waiting, []
            for payload, callback, available in waiting:
                self.send(payload, callback, available)
        elif kind == "result" and type(request := message.get("id")) is int:
            if entry := self.pending.pop(request, None):
                callback, timeout = entry
                GLib.source_remove(timeout)
                success = message.get("success") is True
                callback(message.get("result") if success else None,
                         None if success else "Home Assistant rejected the request")
        elif kind == "event" and isinstance(event := message.get("event"), dict):
            if event.get("event_type") == "state_changed" and isinstance(change := event.get("data"), dict):
                entity = change.get("entity_id")
                if isinstance(entity, str):
                    if isinstance(state := change.get("new_state"), dict):
                        self.states[entity] = state
                    else:
                        self.states.pop(entity, None)
                    self.changed()

    def state_snapshot(self, result, error):
        if not error and isinstance(result, list):
            self.states = {state["entity_id"]: state for state in result
                           if isinstance(state, dict) and isinstance(state.get("entity_id"), str)}
            self.changed()

    def state_text(self, entity):
        state = self.states.get(entity, {})
        attributes = state.get("attributes")
        if not isinstance(attributes, dict):
            attributes = {}
        name = str(attributes.get("friendly_name") or entity)
        text = str(state.get("state", "Unknown"))
        if unit := attributes.get("unit_of_measurement"):
            text = f"{text} {unit}"
        elif entity.startswith("light.") and (brightness := light_brightness(state)) is not None:
            text = f"{text} · {brightness}%"
        return name, text

    def service(self, domain, service, targets, callback, *, available=None, **data):
        self.request({"type": "call_service", "domain": domain, "service": service,
                      "target": {"entity_id": targets}, "service_data": data}, callback, available=available)

    def control(self, kind, target, settings, direction):
        if not self.url or not self.token:
            raise ValueError("Connect Home Assistant in Streamlux Settings")
        if kind not in HA_CONTROL_ACTIONS:
            raise ValueError("Choose a Home Assistant control")
        if len(self.control_queue) >= 32:
            raise ValueError("Wait for the pending Home Assistant controls")
        validate_entity(kind, target)
        brightness = {}
        if kind == "ha_brightness":
            if settings.get("ha_brightness_pct") == 100:
                brightness = {"brightness_pct": 100}
            else:
                step = settings.get("ha_step", 10)
                if type(step) is not int or not 1 <= step <= 100:
                    raise ValueError("Set a brightness step from 1 to 100 percent")
                brightness = {"brightness_step_pct": max(-100, min(100, step * direction))}
        action = HomeAssistantAction(kind, target, brightness)
        self.control_queue.append(action)
        self.schedule_control()
        return action

    def schedule_control(self):
        if self.control_source is None and self.active_control is None and self.control_queue:
            self.control_source = GLib.idle_add(self.advance_control)

    def advance_control(self):
        self.control_source = None
        while self.control_queue:
            action = self.control_queue.popleft()
            if action.canceled:
                continue
            self.active_control = action
            try:
                if action.kind == "ha_room_toggle":
                    self.rooms(self.control_reply(action, self.toggle_room),
                               available=lambda: self.active_control is action and not action.canceled)
                elif action.kind in {"ha_sensor", "ha_cycle"}:
                    self.control_states(action, self.read_or_cycle)
                else:
                    service = ENTITY_SWITCH_SERVICES.get(action.kind, "turn_on")
                    self.control_service(action, entity_domain(action.target), service, action.target, **action.brightness)
            except (ValueError, GLib.Error) as error:
                self.finish_control(action, error=str(error))
            break
        return GLib.SOURCE_REMOVE

    def control_reply(self, action, callback):
        def received(value, error):
            if self.active_control is not action:
                return
            if error or action.canceled:
                self.finish_control(action, error=error)
                return
            try:
                callback(action, value)
            except (ValueError, GLib.Error) as failure:
                self.finish_control(action, error=str(failure))
        return received

    def control_service(self, action, domain, service, targets, **data):
        def applied(control, _result):
            self.finish_control(control)
        self.service(domain, service, targets, self.control_reply(action, applied),
                     available=lambda: self.active_control is action and not action.canceled, **data)

    def control_states(self, action, callback):
        def states_loaded(control, states):
            if not isinstance(states, list):
                raise ValueError("Home Assistant returned invalid states")
            self.state_snapshot(states, None)
            callback(control, self.states)
        self.request({"type": "get_states"}, self.control_reply(action, states_loaded),
                     available=lambda: self.active_control is action and not action.canceled)

    def read_or_cycle(self, action, states):
        state = states.get(action.target)
        if state is None:
            raise ValueError("Home Assistant entity is unavailable")
        if action.kind == "ha_sensor":
            name, value = self.state_text(action.target)
            self.finish_control(action, message=f"{name} · {value}")
            return
        percentage = light_brightness(state) or 0
        target = next((level for level in (25, 50, 75, 100) if level > percentage), 25)
        self.control_service(action, "light", "turn_on", action.target, brightness_pct=target)

    def toggle_room(self, action, rooms):
        targets = rooms.get(matching_room(rooms, action.target))
        if not targets:
            raise ValueError("No lights or switches found in that room")

        def toggle(control, states):
            any_on = any(states.get(target, {}).get("state") == "on" for target in targets)
            self.control_service(control, "homeassistant", "turn_off" if any_on else "turn_on", list(targets))

        self.control_states(action, toggle)

    def finish_control(self, action, *, message=None, error=None):
        self.active_control = None
        self.schedule_control()
        if action.callback is not None:
            action.callback(message, error)

    def rooms(self, done, *, available=None):
        if self.dashboard:
            path, _, view = self.dashboard.strip("/").partition("/")

            def dashboard_loaded(result, error):
                if error or not isinstance(result, dict):
                    done({}, error or "Home Assistant returned an invalid dashboard")
                    return
                try:
                    rooms = dashboard_rooms(result, view)
                except ValueError as failure:
                    done({}, str(failure))
                    return
                done(rooms, None)

            self.request({"type": "lovelace/config", "url_path": path}, dashboard_loaded,
                         available=available)
            return
        tables = {}

        def loaded(name, records, error):
            if "error" in tables:
                return
            if error or not isinstance(records, list):
                tables["error"] = True
                done({}, error or "Home Assistant returned an invalid room registry")
                return
            tables[name] = records
            if len(tables) != 3:
                return
            rooms = {}
            device_areas = {item.get("id"): item.get("area_id") for item in tables["device"] if isinstance(item, dict)}
            for area in tables["area"]:
                if not isinstance(area, dict) or not isinstance(area.get("area_id"), str):
                    continue
                identity = area["area_id"]
                controls = {}
                for item in tables["entity"]:
                    if not isinstance(item, dict) or item.get("disabled_by"):
                        continue
                    entity = item.get("entity_id")
                    item_area = item.get("area_id") or device_areas.get(item.get("device_id"))
                    if item_area == identity and isinstance(entity, str) and ENTITY_ID.fullmatch(entity):
                        if entity_domain(entity) in ROOM_DOMAINS:
                            controls[entity] = ""
                rooms[identity] = controls
                if isinstance(area.get("name"), str):
                    rooms.setdefault(area["name"], controls)
            done(rooms, None)

        for name in ("area", "device", "entity"):
            self.request({"type": f"config/{name}_registry/list"},
                         lambda result, error, table=name: loaded(table, result, error), available=available)

    def disconnected(self, socket):
        if socket is self.socket:
            self.disconnect("Home Assistant disconnected")

    def close(self):
        self.cancel_connection_probe()
        self.disconnect("Home Assistant connection changed")

    def disconnect(self, error):
        if self.connecting is not None:
            self.connecting.cancel()
            self.connecting = None
        if self.timeout is not None:
            GLib.source_remove(self.timeout)
            self.timeout = None
        socket, self.socket = self.socket, None
        self.ready = False
        if socket is not None and socket.get_state() == Soup.WebsocketState.OPEN:
            socket.close(Soup.WebsocketCloseCode.GOING_AWAY, None)
        waiting, self.waiting = self.waiting, []
        pending, self.pending = self.pending, {}
        if self.control_source is not None:
            GLib.source_remove(self.control_source)
            self.control_source = None
        controls = [self.active_control, *self.control_queue]
        self.active_control = None
        self.control_queue.clear()
        if self.states:
            self.states.clear()
            self.changed()
        for action in controls:
            if action is not None and action.callback is not None:
                action.callback(None, error)
        for callback, timeout in pending.values():
            with suppress(ValueError):
                GLib.source_remove(timeout)
            callback(None, error)
        for _, callback, _ in waiting:
            callback(None, error)
