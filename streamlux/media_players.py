"""Discover and control MPRIS players on the desktop session bus."""

import re
from collections import deque
from math import isfinite
from time import monotonic

from gi.repository import Gio, GLib

from .action_status import MediaControlStatus, PlaybackStatus
from .actions import MEDIA_PLAY_PAUSE, PLAYBACK_ACTIONS

NAMESPACE = "org.mpris.MediaPlayer2"
PREFIX = NAMESPACE + "."
PLAYERCTLD = PREFIX + "playerctld"
PLAYER_INTERFACE = NAMESPACE + ".Player"
OBJECT_PATH = "/org/mpris/MediaPlayer2"
DBUS = "org.freedesktop.DBus"
PROPERTIES = DBUS + ".Properties"
DBUS_PATH = "/org/freedesktop/DBus"
TIMEOUT_MS = 3000
METHODS = {"play": "PlayPause", "prev_track": "Previous", "next_track": "Next", "media_stop": "Stop"}
CAPABILITIES = {"prev_track": "CanGoPrevious", "next_track": "CanGoNext"}
REPEAT_MODES = ("None", "Playlist", "Track")
REPEAT_STATUSES = dict(zip(REPEAT_MODES, (MediaControlStatus.REPEAT_OFF, MediaControlStatus.REPEAT_PLAYLIST,
                                        MediaControlStatus.REPEAT_TRACK), strict=True))
MEDIA_SETTINGS_ACTIONS = {"media_mute", "media_repeat", "media_shuffle"}
MEDIA_LEGEND = ("Track", "Seek", "Volume", "Mode")
MEDIA_DIAL_ROLES = ("track", "seek", "vol", "mode")
MEDIA_DIAL_ACTIONS = {
    "track": ("prev_track", "play", "next_track"),
    "seek": ("media_seek", "media_restart", "media_seek"),
    "vol": ("media_volume", "media_mute", "media_volume"),
    "mode": ("media_repeat", "media_shuffle", "media_repeat"),
}
NO_TRACK = OBJECT_PATH + "/TrackList/NoTrack"
PLAYBACK_STATES = {
    "Playing": PlaybackStatus.PLAYING,
    "Paused": PlaybackStatus.PAUSED,
    "Stopped": PlaybackStatus.STOPPED,
}
WATCHED_PROPERTIES = {"PlaybackStatus", "CanControl", "CanPlay", "CanPause", "CanSeek", "Metadata",
                      "LoopStatus", "Shuffle", "Volume", *CAPABILITIES.values()}


def media_step(kind, value):
    amount = int(value or 5)
    if not 1 <= abs(amount) <= (600 if kind == "media_seek" else 100):
        raise ValueError("Enter a nonzero step within the player's range")
    return amount


def media_dial_role(settings):
    role = settings.get("media_dial_role")
    return role if role in MEDIA_DIAL_ROLES else MEDIA_DIAL_ROLES[0]


def player_operation(player, binding, direction, *, restore_volume=.5):
    kind = binding.kind
    if kind in MEDIA_PLAY_PAUSE:
        kind = "play"
    if not can_deliver(player, kind):
        raise ValueError("The media player cannot perform this action")
    if kind in METHODS:
        return PLAYER_INTERFACE, METHODS[kind], None
    if kind == "media_seek":
        if property_value(player, "CanSeek") is not True:
            raise ValueError("This player does not support seeking")
        return PLAYER_INTERFACE, "Seek", GLib.Variant("(x)", (direction * media_step(kind, binding.value) * 1_000_000,))
    if kind == "media_restart":
        return seek_position_operation(player, 0)
    if kind == "media_shuffle" and type(current := property_value(player, "Shuffle")) is bool:
        name, signature, value = "Shuffle", "b", not current
    elif kind == "media_repeat" and (current := property_value(player, "LoopStatus")) in REPEAT_MODES:
        index = (REPEAT_MODES.index(current) + direction) % len(REPEAT_MODES)
        name, signature, value = "LoopStatus", "s", REPEAT_MODES[index]
    elif kind in {"media_volume", "media_mute"} and (current := volume_level(player)) is not None:
        name, signature = "Volume", "d"
        if kind == "media_mute":
            value = 0.0 if current > 0 else restore_volume
        else:
            value = max(0.0, min(1.0, current + direction * media_step(kind, binding.value) / 100))
    else:
        raise ValueError("This player does not expose that control")
    return PROPERTIES, "Set", GLib.Variant("(ssv)", (PLAYER_INTERFACE, name, GLib.Variant(signature, value)))


def player_preference(settings):
    name = settings.get("media_player", "")
    if name == "" or isinstance(name, str) and Gio.dbus_is_name(PREFIX + name):
        return name


def family(bus_name):
    return re.sub(r"\.instance_?[0-9]+(?:_[0-9]+)*$", "", bus_name.removeprefix(PREFIX))


def property_value(proxy, name):
    value = proxy.get_cached_property(name)
    return value.unpack() if value is not None else None


def seek_position_operation(player, position):
    metadata = property_value(player, "Metadata")
    track = metadata.get("mpris:trackid") if isinstance(metadata, dict) else None
    if (property_value(player, "CanSeek") is not True or not isinstance(track, str) or track == NO_TRACK
            or not GLib.Variant.is_object_path(track)):
        raise ValueError("The media player does not expose a seekable track")
    return PLAYER_INTERFACE, "SetPosition", GLib.Variant("(ox)", (track, position))


def volume_level(player):
    value = property_value(player, "Volume")
    if type(value) in (float, int) and isfinite(value) and value >= 0:
        return value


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
        self.positions = {}
        self.position_requests = set()
        self.loading = {}
        self.requests = set()
        self.property_queues = {}
        self.muted_volumes = {}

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
            self.positions.pop(name, None)
            self.muted_volumes.pop(name, None)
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
                proxy.connect("g-signal", self.player_signal)
                self.positions[name] = (property_value(proxy, "Position") or 0, monotonic())
                self.changed()

        flags = Gio.DBusProxyFlags.DO_NOT_AUTO_START | Gio.DBusProxyFlags.GET_INVALIDATED_PROPERTIES
        Gio.DBusProxy.new(self.connection, flags, None, name, OBJECT_PATH, PLAYER_INTERFACE, request, loaded)

    def properties_changed(self, proxy, changed, invalidated):
        names = set(changed.unpack()).union(invalidated)
        name = proxy.get_name()
        if self.players.get(name) is proxy and WATCHED_PROPERTIES.intersection(names):
            if "PlaybackStatus" in names:
                self.last_active[name] = monotonic()
            values = changed.unpack()
            if names.intersection({"Metadata", "PlaybackStatus"}):
                position = values.get("Position", property_value(proxy, "Position"))
                self.positions[name] = (position if type(position) is int else 0, monotonic())
            self.changed()

    def player_signal(self, proxy, _sender, signal, parameters):
        name = proxy.get_name()
        if signal == "Seeked" and self.players.get(name) is proxy:
            position, = parameters.unpack()
            self.positions[name] = (position, monotonic())
            self.changed()

    def options(self):
        return sorted({family(name) for name, player in self.players.items()
                       if name != PLAYERCTLD and player.get_name_owner()}, key=str.casefold)

    def select(self, preference, *, direct=False):
        if preference is None:
            return None
        if not direct and preference == "" and (daemon := self.players.get(PLAYERCTLD)) is not None:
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

    def binding_player(self, binding):
        direct = binding.kind == "media_mute" or binding.settings.get("media_direct") is True
        return self.select(player_preference(binding.settings), direct=direct)

    def status(self, binding):
        if binding is None:
            return None
        kind = binding.kind
        if kind in (*PLAYBACK_ACTIONS, *MEDIA_PLAY_PAUSE, *MEDIA_SETTINGS_ACTIONS, "media_restart"):
            player = self.binding_player(binding)
            operation = "play" if kind in MEDIA_PLAY_PAUSE else kind
            if player is None or not can_deliver(player, operation):
                return PlaybackStatus.UNAVAILABLE
            if kind == "media_restart":
                try:
                    seek_position_operation(player, 0)
                except ValueError:
                    return PlaybackStatus.UNAVAILABLE
            if kind == "media_mute":
                if (volume := volume_level(player)) is not None:
                    return MediaControlStatus.AUDIBLE if volume else MediaControlStatus.MUTED
            elif kind == "media_shuffle":
                if type(shuffle := property_value(player, "Shuffle")) is bool:
                    return MediaControlStatus.SHUFFLE_ON if shuffle else MediaControlStatus.SHUFFLE_OFF
            elif kind == "media_repeat":
                if (repeat := property_value(player, "LoopStatus")) in REPEAT_MODES:
                    return REPEAT_STATUSES[repeat]
            else:
                return playback_state(player)
            return PlaybackStatus.UNAVAILABLE

    def strip_labels(self, binding):
        player = self.binding_player(binding)
        if player is None:
            return MEDIA_LEGEND
        playback = playback_state(player)
        volume = volume_level(player)
        shuffle = property_value(player, "Shuffle")
        repeat = property_value(player, "LoopStatus")
        track_label, seek_label, volume_label, mode_label = MEDIA_LEGEND
        if playback is not PlaybackStatus.UNAVAILABLE:
            track_label = f"Track · {playback.name.title()}"
        if volume is not None:
            volume_label = "Volume · Muted" if volume == 0 else f"Volume · {volume:.0%}"
        mode = []
        if type(shuffle) is bool:
            mode.append("Shuffle on" if shuffle else "Shuffle off")
        if repeat in REPEAT_MODES:
            mode.append(REPEAT_STATUSES[repeat].value)
        return track_label, seek_label, volume_label, " · ".join(mode) if mode else mode_label

    def track(self, binding):
        player = self.binding_player(binding)
        metadata = property_value(player, "Metadata") if player is not None else None
        if not isinstance(metadata, dict):
            return "No track", "", None
        title, artists, art = (metadata.get(key) for key in ("xesam:title", "xesam:artist", "mpris:artUrl"))
        subtitle = ", ".join(artist for artist in artists if isinstance(artist, str)) if isinstance(artists, list) else ""
        return (title[:180] if isinstance(title, str) and title else "No track",
                subtitle[:180], art if isinstance(art, str) else None)

    def track_identity(self, binding):
        player = self.binding_player(binding)
        if player is None:
            return None
        metadata = property_value(player, "Metadata")
        if isinstance(metadata, dict):
            return (player.get_name_owner(), metadata.get("mpris:trackid"), metadata.get("xesam:title"))

    def can_preview_seek(self, binding):
        player = self.binding_player(binding)
        if player is None or not can_deliver(player, "media_seek"):
            return False
        try:
            seek_position_operation(player, 0)
        except ValueError:
            return False
        return True

    def position_and_length(self, binding):
        player = self.binding_player(binding)
        metadata = property_value(player, "Metadata") if player is not None else None
        if not isinstance(metadata, dict) or type(length := metadata.get("mpris:length")) is not int or length <= 0:
            return None
        position, instant = self.positions.get(player.get_name(), (0, monotonic()))
        if playback_state(player) is PlaybackStatus.PLAYING:
            rate = property_value(player, "Rate")
            position += (monotonic() - instant) * 1_000_000 * (rate if type(rate) in (float, int) and isfinite(rate) else 1)
        return int(max(0, min(length, position))), length

    def progress(self, binding, *, preview=None):
        if result := self.position_and_length(binding):
            position, length = result
            return max(0, min(length, position if preview is None else preview)) / length

    def refresh_position(self, binding):
        player = self.binding_player(binding)
        if player is None or not (owner := player.get_name_owner()):
            return
        name = player.get_name()
        if name in self.position_requests:
            return
        self.position_requests.add(name)
        previous = self.positions.get(name)

        def loaded(connection, result):
            self.position_requests.discard(name)
            try:
                value, = connection.call_finish(result).unpack()
            except GLib.Error:
                return
            if (type(value) is int and self.players.get(name) is player
                    and self.positions.get(name) is previous):
                self.positions[name] = (value, monotonic())

        self.connection.call(owner, OBJECT_PATH, PROPERTIES, "Get",
                             GLib.Variant("(ss)", (PLAYER_INTERFACE, "Position")), GLib.VariantType.new("(v)"),
                             Gio.DBusCallFlags.NO_AUTO_START, TIMEOUT_MS, self.lifetime, loaded)

    def run(self, binding, direction=1):
        preference = player_preference(binding.settings)
        if preference is None:
            raise ValueError("Choose a media player in the binding editor")
        player = self.binding_player(binding)
        if player is None or not (owner := player.get_name_owner()):
            raise ValueError(f"Media player {preference} is unavailable" if preference else "No media player is running")
        interface, method, parameters = player_operation(player, binding, direction)
        if interface == PROPERTIES:
            name = parameters.get_child_value(1).get_string()
            key = owner, name
            queue = self.property_queues.setdefault(key, deque())
            if len(queue) >= 32:
                raise ValueError("Wait for the pending media controls")
            request = MediaRequest()
            self.requests.add(request)
            queue.append((request, player, binding, direction))
            if len(queue) == 1:
                self.change_property(key)
            return request
        return self.send_to_player(player, owner, (interface, method, parameters))

    def seek(self, binding, identity, position):
        player = self.binding_player(binding)
        if player is None or self.track_identity(binding) != identity or not (owner := player.get_name_owner()):
            raise ValueError("The track changed before seeking")
        if not can_deliver(player, "media_seek"):
            raise ValueError("The media player cannot seek")
        bounds = self.position_and_length(binding)
        if bounds is None:
            raise ValueError("The media player did not report the track length")
        return self.send_to_player(player, owner, seek_position_operation(player, max(0, min(position, bounds[1]))))

    def send_to_player(self, player, owner, operation):
        request = MediaRequest()
        self.requests.add(request)
        self.deliver(owner, operation, request, lambda error: self.finished(player, request, error))
        return request

    def deliver(self, owner, operation, request, done):
        interface, method, parameters = operation

        def completed(connection, result):
            error = None
            try:
                connection.call_finish(result)
            except GLib.Error:
                error = "The media player did not confirm the action"
            done(error)

        self.connection.call(owner, OBJECT_PATH, interface, method, parameters, None,
                             Gio.DBusCallFlags.NO_AUTO_START, TIMEOUT_MS, request.cancellable, completed)

    def finished(self, player, request, error):
        self.requests.discard(request)
        if (error is None and not request.cancellable.is_cancelled()
                and self.players.get(player.get_name()) is player):
            self.last_active[player.get_name()] = monotonic()
            self.changed()
        if request.callback is not None:
            request.callback(error)

    def change_property(self, key):
        owner, name = key
        queue = self.property_queues[key]
        while queue and queue[0][0].cancellable.is_cancelled():
            self.requests.discard(queue.popleft()[0])
        if not queue:
            self.property_queues.pop(key)
            return
        request, player, binding, direction = queue[0]

        def finish(error):
            if self.property_queues.get(key) is not queue:
                return
            queue.popleft()
            if not queue:
                self.property_queues.pop(key)
            self.finished(player, request, error)
            if queue and self.property_queues.get(key) is queue:
                self.change_property(key)

        def received(connection, result):
            try:
                reading = connection.call_finish(result).get_child_value(0).get_variant()
            except GLib.Error:
                finish("The media player did not report its current setting")
                return
            if request.cancellable.is_cancelled() or player.get_name_owner() != owner:
                finish("The media player is unavailable")
                return
            player.set_cached_property(name, reading)
            try:
                player_name = player.get_name()
                operation = player_operation(player, binding, direction,
                                             restore_volume=self.muted_volumes.get(player_name, .5))
            except ValueError as error:
                finish(str(error))
                return

            def applied(error):
                if (error is None and binding.kind == "media_mute" and not request.cancellable.is_cancelled()
                        and self.players.get(player_name) is player and player.get_name_owner() == owner):
                    if volume := reading.unpack():
                        self.muted_volumes[player_name] = volume
                    else:
                        self.muted_volumes.pop(player_name, None)
                finish(error)

            # Use the player's confirmed value between changes, including when it clamps a step.
            self.deliver(owner, operation, request, applied)

        self.connection.call(owner, OBJECT_PATH, PROPERTIES, "Get",
                             GLib.Variant("(ss)", (PLAYER_INTERFACE, name)), GLib.VariantType.new("(v)"),
                             Gio.DBusCallFlags.NO_AUTO_START, TIMEOUT_MS, request.cancellable, received)

    def close(self):
        self.lifetime.cancel()
        if self.subscription is not None:
            self.connection.signal_unsubscribe(self.subscription)
            self.subscription = None
        for request in (*self.loading.values(), *self.requests):
            request.cancel()
        self.loading.clear()
        self.requests.clear()
        self.property_queues.clear()
        self.muted_volumes.clear()
        self.players.clear()
        self.last_active.clear()
        self.positions.clear()
