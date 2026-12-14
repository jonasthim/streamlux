"""Discover and control MPRIS players on the desktop session bus."""

import re
from time import monotonic

from gi.repository import Gio, GLib

from .action_status import PlaybackStatus
from .actions import PLAYBACK_ACTIONS

NAMESPACE = "org.mpris.MediaPlayer2"
PREFIX = NAMESPACE + "."
PLAYERCTLD = PREFIX + "playerctld"
PLAYER_INTERFACE = NAMESPACE + ".Player"
OBJECT_PATH = "/org/mpris/MediaPlayer2"
DBUS = "org.freedesktop.DBus"
DBUS_PATH = "/org/freedesktop/DBus"
TIMEOUT_MS = 3000
METHODS = {"play": "PlayPause", "prev_track": "Previous", "next_track": "Next", "media_stop": "Stop"}
CAPABILITIES = {"prev_track": "CanGoPrevious", "next_track": "CanGoNext"}
PLAYBACK_STATES = {
    "Playing": PlaybackStatus.PLAYING,
    "Paused": PlaybackStatus.PAUSED,
    "Stopped": PlaybackStatus.STOPPED,
}
WATCHED_PROPERTIES = {"PlaybackStatus", "CanControl", "CanPlay", "CanPause", *CAPABILITIES.values()}


def player_preference(settings):
    name = settings.get("media_player", "")
    if name == "" or isinstance(name, str) and Gio.dbus_is_name(PREFIX + name):
        return name


def family(bus_name):
    return re.sub(r"\.instance_?[0-9]+(?:_[0-9]+)*$", "", bus_name.removeprefix(PREFIX))


def property_value(proxy, name):
    value = proxy.get_cached_property(name)
    return value.unpack() if value is not None else None


def playback_state(proxy):
    state = property_value(proxy, "PlaybackStatus")
    if isinstance(state, str):
        return PLAYBACK_STATES.get(state, PlaybackStatus.UNAVAILABLE)
    return PlaybackStatus.UNAVAILABLE


def can_deliver(proxy, kind):
    if property_value(proxy, "CanControl") is not True:
        return False
    if kind == "play":
        state = playback_state(proxy)
        if state is PlaybackStatus.UNAVAILABLE:
            return False
        capability = "CanPause" if state is PlaybackStatus.PLAYING else "CanPlay"
        return property_value(proxy, capability) is True
    capability = CAPABILITIES.get(kind)
    return capability is None or property_value(proxy, capability) is True


class MediaRequest:
    def __init__(self):
        self.cancellable = Gio.Cancellable.new()
        self.callback = None

    def cancel(self):
        self.cancellable.cancel()
        self.callback = None


class MediaPlayers:
    def __init__(self, changed):
        self.changed = changed
        self.connection = None
        self.subscription = None
        self.lifetime = Gio.Cancellable.new()
        self.players = {}
        self.last_active = {}
        self.loading = {}
        self.requests = set()

    def start(self):
        Gio.bus_get(Gio.BusType.SESSION, self.lifetime, self.connected)

    def connected(self, _source, result):
        try:
            connection = Gio.bus_get_finish(result)
        except GLib.Error:
            return
        if self.lifetime.is_cancelled():
            return
        self.attach(connection)

    def attach(self, connection):
        self.connection = connection
        self.subscription = connection.signal_subscribe(
            DBUS, DBUS, "NameOwnerChanged", DBUS_PATH, NAMESPACE,
            Gio.DBusSignalFlags.MATCH_ARG0_NAMESPACE, self.owner_changed,
        )
        connection.call(DBUS, DBUS_PATH, DBUS, "ListNames", None, GLib.VariantType.new("(as)"),
                        Gio.DBusCallFlags.NONE, TIMEOUT_MS, self.lifetime, self.discovered)

    def discovered(self, connection, result):
        try:
            names, = connection.call_finish(result).unpack()
        except GLib.Error:
            return
        if not self.lifetime.is_cancelled():
            for name in sorted(names):
                if name.startswith(PREFIX):
                    self.add(name)

    def owner_changed(self, _connection, _sender, _path, _interface, _signal, parameters, *_):
        name, _, owner = parameters.unpack()
        if self.lifetime.is_cancelled() or not name.startswith(PREFIX):
            return
        if request := self.loading.pop(name, None):
            request.cancel()
        if self.players.pop(name, None) is not None:
            self.last_active.pop(name, None)
            self.changed()
        if owner:
            self.add(name)

    def add(self, name):
        if name in self.players or name in self.loading:
            return
        request = self.loading[name] = Gio.Cancellable.new()

        def loaded(_source, result):
            try:
                proxy = Gio.DBusProxy.new_finish(result)
            except GLib.Error:
                proxy = None
            if self.loading.get(name) is not request:
                return
            self.loading.pop(name)
            if proxy is not None and proxy.get_name_owner() is not None:
                self.players[name] = proxy
                proxy.connect("g-properties-changed", self.properties_changed)
                self.changed()

        flags = Gio.DBusProxyFlags.DO_NOT_AUTO_START | Gio.DBusProxyFlags.GET_INVALIDATED_PROPERTIES
        Gio.DBusProxy.new(self.connection, flags, None, name, OBJECT_PATH, PLAYER_INTERFACE, request, loaded)

    def properties_changed(self, proxy, changed, invalidated):
        names = set(changed.unpack()).union(invalidated)
        name = proxy.get_name()
        if self.players.get(name) is proxy and WATCHED_PROPERTIES.intersection(names):
            if "PlaybackStatus" in names:
                self.last_active[name] = monotonic()
            self.changed()

    def options(self):
        return sorted({family(name) for name, player in self.players.items()
                       if name != PLAYERCTLD and player.get_name_owner()}, key=str.casefold)

    def select(self, preference):
        if preference is None:
            return None
        if preference == "" and (daemon := self.players.get(PLAYERCTLD)) is not None:
            if daemon.get_name_owner() and property_value(daemon, "CanControl") is True:
                return daemon
        players = [player for name, player in self.players.items()
                   if name != PLAYERCTLD and (not preference or family(name) == preference)
                   and player.get_name_owner()]

        def rank(player):
            return (property_value(player, "CanControl") is not True,
                    playback_state(player) is not PlaybackStatus.PLAYING,
                    -self.last_active.get(player.get_name(), 0), player.get_name())

        return min(players, key=rank, default=None)

    def status(self, binding):
        if binding is not None and binding.kind in PLAYBACK_ACTIONS:
            player = self.select(player_preference(binding.settings))
            if player is not None and can_deliver(player, binding.kind):
                return playback_state(player)
            return PlaybackStatus.UNAVAILABLE

    def run(self, binding):
        preference = player_preference(binding.settings)
        if preference is None:
            raise ValueError("Choose a media player in the binding editor")
        player = self.select(preference)
        if player is None or not (owner := player.get_name_owner()):
            raise ValueError(f"Media player {preference} is unavailable" if preference else "No media player is running")
        if not can_deliver(player, binding.kind):
            raise ValueError("The media player cannot perform this action")
        request = MediaRequest()
        self.requests.add(request)

        def completed(connection, result):
            self.requests.discard(request)
            error = None
            try:
                connection.call_finish(result)
            except GLib.Error:
                error = "The media player did not confirm the action"
            if (error is None and not request.cancellable.is_cancelled()
                    and self.players.get(player.get_name()) is player):
                self.last_active[player.get_name()] = monotonic()
                self.changed()
            if request.callback is not None:
                request.callback(error)

        self.connection.call(owner, OBJECT_PATH, PLAYER_INTERFACE, METHODS[binding.kind], None, None,
                             Gio.DBusCallFlags.NO_AUTO_START, TIMEOUT_MS, request.cancellable, completed)
        return request

    def close(self):
        self.lifetime.cancel()
        if self.subscription is not None:
            self.connection.signal_unsubscribe(self.subscription)
            self.subscription = None
        for request in (*self.loading.values(), *self.requests):
            request.cancel()
        self.loading.clear()
        self.requests.clear()
        self.players.clear()
        self.last_active.clear()
