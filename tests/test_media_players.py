import unittest
from time import monotonic, sleep

from gi.repository import Gio, GLib

from streamlux.action_status import PlaybackStatus
from streamlux.media_players import DBUS, DBUS_PATH, OBJECT_PATH, PLAYER_INTERFACE, PREFIX, MediaPlayers
from streamlux.model import Binding

INTERFACE = Gio.DBusNodeInfo.new_for_xml(f"""<node>
  <interface name="{PLAYER_INTERFACE}">
    <method name="PlayPause"/>
    <method name="Next"/>
    <method name="Previous"/>
    <method name="Stop"/>
    <property name="PlaybackStatus" type="s" access="read"/>
    <property name="CanControl" type="b" access="read"/>
    <property name="CanPlay" type="b" access="read"/>
    <property name="CanPause" type="b" access="read"/>
    <property name="CanGoNext" type="b" access="read"/>
    <property name="CanGoPrevious" type="b" access="read"/>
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
                           "CanGoPrevious": True, "CanGoNext": True}
        self.registration = self.connection.register_object(OBJECT_PATH, INTERFACE, self.invoke, self.get_property)
        reply = self.connection.call_sync(DBUS, DBUS_PATH, DBUS, "RequestName", GLib.Variant("(su)", (PREFIX + name, 0)),
                                          None, Gio.DBusCallFlags.NONE, 1500, None)
        assert reply.unpack() == (1,)

    @staticmethod
    def variant(name, value):
        return GLib.Variant("s" if name == "PlaybackStatus" else "b", value)

    def get_property(self, _connection, _sender, _path, _interface, name):
        return self.variant(name, self.properties[name])

    def changed(self, **properties):
        self.properties.update(properties)
        self.connection.emit_signal(None, OBJECT_PATH, DBUS + ".Properties", "PropertiesChanged",
                                    GLib.Variant("(sa{sv}as)", (PLAYER_INTERFACE, {
                                        name: self.variant(name, value) for name, value in properties.items()
                                    }, ())))

    def invoke(self, _connection, _sender, _path, _interface, method, _parameters, call):
        self.methods.append(method)
        if self.unanswered:
            return
        if method == "PlayPause":
            state = "Paused" if self.properties["PlaybackStatus"] == "Playing" else "Playing"
            self.changed(PlaybackStatus=state)
        elif method == "Stop":
            self.changed(PlaybackStatus="Stopped")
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

    def run_action(self, kind, *, selected=""):
        results = []
        request = self.media.run(Binding(kind, settings={"media_player": selected}))
        request.callback = results.append
        wait_until(lambda: results)
        self.assertEqual(results, [None])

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
