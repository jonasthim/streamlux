import unittest
from time import monotonic, sleep

from gi.repository import Gio, GLib

from streamlux.action_status import MediaControlStatus, PlaybackStatus
from streamlux.media_players import DBUS, DBUS_PATH, OBJECT_PATH, PLAYER_INTERFACE, PREFIX, MediaPlayers
from streamlux.model import Binding
from streamlux.native_rack import media_dial_controls
from streamlux.profile_templates import stream_deck_plus_starter

INTERFACE = Gio.DBusNodeInfo.new_for_xml(f"""<node>
  <interface name="{PLAYER_INTERFACE}">
    <method name="PlayPause"/>
    <method name="Next"/>
    <method name="Previous"/>
    <method name="Stop"/>
    <method name="Seek"><arg name="Offset" type="x" direction="in"/></method>
    <method name="SetPosition"><arg name="TrackId" type="o" direction="in"/><arg name="Position" type="x" direction="in"/></method>
    <property name="PlaybackStatus" type="s" access="read"/>
    <property name="CanControl" type="b" access="read"/>
    <property name="CanPlay" type="b" access="read"/>
    <property name="CanPause" type="b" access="read"/>
    <property name="CanGoNext" type="b" access="read"/>
    <property name="CanGoPrevious" type="b" access="read"/>
    <property name="CanSeek" type="b" access="read"/>
    <property name="Position" type="x" access="read"/>
    <property name="Volume" type="d" access="readwrite"/>
    <property name="LoopStatus" type="s" access="readwrite"/>
    <property name="Shuffle" type="b" access="readwrite"/>
    <property name="Metadata" type="a{{sv}}" access="read"/>
  </interface>
</node>""").interfaces[0]


def connect(address):
    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    return Gio.DBusConnection.new_for_address_sync(address, flags, None, None)


def wait_until(predicate):
    context = GLib.MainContext.default()
    deadline = monotonic() + 5
    while monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        if predicate():
            return
        sleep(.005)
    raise AssertionError("MPRIS state did not arrive")


class FixturePlayer:
    def __init__(self, address, name, playback="Stopped"):
        self.connection = connect(address)
        self.methods = []
        self.unanswered = False
        self.properties = {"PlaybackStatus": playback, "CanControl": True, "CanPlay": True, "CanPause": True,
                           "CanGoPrevious": True, "CanGoNext": True, "CanSeek": True, "Position": 20_000_000,
                           "Volume": .5, "LoopStatus": "None", "Shuffle": False,
                           "Metadata": {"xesam:title": GLib.Variant("s", "One"),
                                        "xesam:artist": GLib.Variant("as", ["A", "B"]),
                                        "mpris:trackid": GLib.Variant("o", "/fixture/tracks/one"),
                                        "mpris:length": GLib.Variant("x", 100_000_000)}}
        self.registration = self.connection.register_object(OBJECT_PATH, INTERFACE, self.invoke,
                                                           self.get_property, self.set_property)
        reply = self.connection.call_sync(DBUS, DBUS_PATH, DBUS, "RequestName", GLib.Variant("(su)", (PREFIX + name, 0)),
                                          None, Gio.DBusCallFlags.NONE, 1500, None)
        assert reply.unpack() == (1,)

    @staticmethod
    def variant(name, value):
        return GLib.Variant(INTERFACE.lookup_property(name).signature, value)

    def get_property(self, _connection, _sender, _path, _interface, name):
        return self.variant(name, self.properties[name])

    def set_property(self, _connection, _sender, _path, _interface, name, value):
        self.changed(**{name: value.unpack()})
        return True

    def changed(self, **properties):
        self.properties.update(properties)
        self.connection.emit_signal(None, OBJECT_PATH, DBUS + ".Properties", "PropertiesChanged",
                                    GLib.Variant("(sa{sv}as)", (PLAYER_INTERFACE, {
                                        name: self.variant(name, value) for name, value in properties.items()
                                    }, ())))

    def invoke(self, _connection, _sender, _path, _interface, method, parameters, call):
        self.methods.append(method)
        if self.unanswered:
            return
        if method == "PlayPause":
            state = "Paused" if self.properties["PlaybackStatus"] == "Playing" else "Playing"
            self.changed(PlaybackStatus=state)
        elif method == "Stop":
            self.changed(PlaybackStatus="Stopped")
        elif method in ("Seek", "SetPosition"):
            if method == "SetPosition":
                track, position = parameters.unpack()
                if track != self.properties["Metadata"]["mpris:trackid"].unpack():
                    call.return_value(None)
                    return
                self.properties["Position"] = position
            else:
                offset, = parameters.unpack()
                self.properties["Position"] += offset
            self.connection.emit_signal(None, OBJECT_PATH, PLAYER_INTERFACE, "Seeked",
                                        GLib.Variant("(x)", (self.properties["Position"],)))
        call.return_value(None)

    def close(self):
        if not self.connection.is_closed():
            self.connection.unregister_object(self.registration)
            self.connection.close_sync()


class MediaPlayerTests(unittest.TestCase):
    def setUp(self):
        self.bus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
        self.bus.up()
        self.addCleanup(self.bus.down)
        self.address = self.bus.get_bus_address()
        self.connection = connect(self.address)
        self.addCleanup(self.connection.close_sync)
        self.media = MediaPlayers(lambda: None)
        self.addCleanup(self.media.close)
        self.alpha = self.player("alpha")
        self.beta = self.player("beta.instance42", "Playing")
        self.media.attach(self.connection)
        wait_until(lambda: self.media.options() == ["alpha", "beta"])

    def player(self, *args):
        player = FixturePlayer(self.address, *args)
        self.addCleanup(player.close)
        return player

    def run_action(self, kind, *, selected="", value="", direction=1):
        results = []
        request = self.media.run(Binding(kind, value=value, settings={"media_player": selected}), direction)
        request.callback = results.append
        wait_until(lambda: results)
        self.assertEqual(results, [None])

    def test_native_player_controls_and_metadata(self):
        binding = Binding("media_now_playing", settings={"media_player": "alpha"})
        self.assertEqual(self.media.track(binding), ("One", "A, B", None))
        self.assertEqual(self.media.progress(binding), .2)
        self.run_action("media_seek", selected="alpha", value="5", direction=-2)
        wait_until(lambda: self.media.progress(binding) == .1)
        self.run_action("media_volume", selected="alpha", value="10", direction=-2)
        self.assertAlmostEqual(self.alpha.properties["Volume"], .3)
        self.run_action("media_shuffle", selected="alpha")
        self.assertTrue(self.alpha.properties["Shuffle"])
        self.run_action("media_repeat", selected="alpha")
        self.assertEqual(self.alpha.properties["LoopStatus"], "Playlist")
        self.run_action("media_repeat", selected="alpha")
        self.assertEqual(self.alpha.properties["LoopStatus"], "Track")
        self.run_action("media_repeat", selected="alpha", direction=-1)
        self.assertEqual(self.alpha.properties["LoopStatus"], "Playlist")
        self.run_action("media_repeat", selected="alpha", direction=-2)
        self.assertEqual(self.alpha.properties["LoopStatus"], "Track")
        wait_until(lambda: self.media.strip_labels(binding) ==
                   ("Track · Stopped", "Seek", "Volume · 30%", "Shuffle on · Repeat track"))

    def test_seek_preview_commits_to_the_captured_track_and_restart_sets_zero(self):
        binding = Binding("media_seek", settings={"media_player": "alpha"})
        identity = self.media.track_identity(binding)
        results = []
        request = self.media.seek(binding, identity, 105_000_000)
        request.callback = results.append
        wait_until(lambda: results and self.media.progress(binding) == 1)
        self.assertEqual(self.alpha.methods, ["SetPosition"])
        self.run_action("media_restart", selected="alpha")
        wait_until(lambda: self.media.progress(binding) == 0)
        self.alpha.changed(Metadata={**self.alpha.properties["Metadata"],
                                     "mpris:trackid": GLib.Variant("o", "/fixture/tracks/two")})
        wait_until(lambda: self.media.track_identity(binding) != identity)
        with self.assertRaisesRegex(ValueError, "track changed"):
            self.media.seek(binding, identity, 10_000_000)
        self.assertEqual(self.alpha.methods, ["SetPosition", "SetPosition"])

    def test_player_mute_restores_each_player_and_never_uses_playerctld(self):
        daemon = self.player("playerctld", "Paused")
        self.alpha.changed(Volume=.37)
        self.beta.changed(Volume=.62)
        wait_until(lambda: self.media.status(Binding("play")) is PlaybackStatus.PAUSED)
        beta_mute = Binding("media_mute")
        self.run_action("media_mute")
        wait_until(lambda: self.media.status(beta_mute) is MediaControlStatus.MUTED)
        self.assertEqual(self.beta.properties["Volume"], 0)
        self.assertEqual((self.alpha.properties["Volume"], daemon.properties["Volume"]), (.37, .5))
        self.assertEqual(self.media.strip_labels(beta_mute)[2], "Volume · Muted")
        self.run_action("media_mute", selected="alpha")
        self.run_action("media_mute")
        self.assertEqual((self.alpha.properties["Volume"], self.beta.properties["Volume"]), (0, .62))
        self.run_action("media_mute", selected="alpha")
        self.assertEqual(self.alpha.properties["Volume"], .37)

        self.run_action("media_mute", selected="alpha")
        self.alpha.close()
        wait_until(lambda: "alpha" not in self.media.options())
        replacement = self.player("alpha")
        replacement.changed(Volume=0)
        wait_until(lambda: "alpha" in self.media.options())
        self.run_action("media_mute", selected="alpha")
        self.assertEqual(replacement.properties["Volume"], .5)

    def test_quick_turns_in_both_directions_preserve_volume_step_order(self):
        self.alpha.changed(Volume=.95)
        volume = Binding("media_volume", value="10", settings={"media_player": "alpha"})
        results = []
        requests = [self.media.run(volume, ticks) for ticks in (1, -1, -1, 1)]
        for request in requests:
            request.callback = results.append
        wait_until(lambda: len(results) == 4)
        self.assertEqual(results, [None] * 4)
        self.assertAlmostEqual(self.alpha.properties["Volume"], .9)

    def test_playback_state_follows_automatic_selection_and_explicit_targets(self):
        play = Binding("play")
        self.assertIs(self.media.status(play), PlaybackStatus.PLAYING)
        self.run_action("play")
        wait_until(lambda: self.media.status(play) is PlaybackStatus.PAUSED)
        self.run_action("play")
        self.assertEqual(self.beta.methods, ["PlayPause", "PlayPause"])
        self.assertEqual(self.alpha.methods, [])

        self.run_action("prev_track", selected="alpha")
        self.run_action("next_track", selected="alpha")
        self.run_action("media_stop")
        self.assertEqual(self.alpha.methods, ["Previous", "Next"])
        self.assertEqual(self.beta.methods[-1], "Stop")
        wait_until(lambda: self.media.status(play) is PlaybackStatus.STOPPED)
        self.alpha.changed(PlaybackStatus="Playing", CanGoNext=False)
        wait_until(lambda: self.media.status(play) is PlaybackStatus.PLAYING)
        with self.assertRaisesRegex(ValueError, "cannot perform"):
            self.media.run(Binding("next_track"))

    def test_starter_media_keys_and_dials_use_the_same_direct_player(self):
        daemon = self.player("playerctld", "Paused")
        beta_art = "file:///fixture/beta.png"
        daemon_art = "file:///fixture/proxy.png"
        self.beta.changed(Metadata={**self.beta.properties["Metadata"],
                                    "mpris:artUrl": GLib.Variant("s", beta_art)})
        daemon.changed(Metadata={**daemon.properties["Metadata"],
                                 "mpris:artUrl": GLib.Variant("s", daemon_art)})
        wait_until(lambda: self.media.track(Binding("play"))[2] == daemon_art
                   and self.media.track(Binding("play", settings={"media_player": "beta"}))[2] == beta_art)
        starter = stream_deck_plus_starter("Controls")
        media_page = media_dial_controls(next(page for page in starter.pages if page.name == "Media"))
        keys = [binding for binding in media_page.keys.values() if binding.kind != "page"]
        transport = next(binding for binding in keys if binding.kind == "next_track")
        cover = next(binding for binding in keys if binding.kind == "media_cover")

        self.assertTrue(all(self.media.binding_player(binding).get_name() == PREFIX + "beta.instance42"
                            for binding in (*keys, *media_page.dials.values())))
        self.assertIs(self.media.status(cover), PlaybackStatus.PLAYING)
        self.assertEqual(self.media.track(cover)[2], beta_art)
        results = []
        request = self.media.run(transport)
        request.callback = results.append
        wait_until(lambda: results)
        self.assertEqual(results, [None])
        self.assertEqual(self.beta.methods, ["Next"])
        self.assertEqual(self.alpha.methods, [])
        self.assertEqual(daemon.methods, [])

    def test_playerctld_is_automatic_and_a_saved_player_does_not_redirect_after_disconnect(self):
        daemon = self.player("playerctld", "Paused")
        wait_until(lambda: self.media.status(Binding("play")) is PlaybackStatus.PAUSED)
        self.run_action("play")
        self.assertEqual(daemon.methods, ["PlayPause"])

        self.beta.unanswered = True
        play = Binding("play", settings={"media_player": "beta"})
        errors = []
        request = self.media.run(play)
        request.callback = errors.append
        wait_until(lambda: self.beta.methods)
        self.beta.close()
        wait_until(lambda: errors and self.media.status(play) is PlaybackStatus.UNAVAILABLE)
        self.assertIn("did not confirm", errors[0])
        self.assertEqual(self.alpha.methods, [])
        self.assertEqual(daemon.methods, ["PlayPause"])
        with self.assertRaisesRegex(ValueError, "beta is unavailable"):
            self.media.run(play)

        replacement = self.player("beta.instance_2_91", "Paused")
        wait_until(lambda: self.media.status(play) is PlaybackStatus.PAUSED)
        self.assertEqual(replacement.methods, [])
        self.run_action("play", selected="beta")
        self.assertEqual(replacement.methods, ["PlayPause"])
