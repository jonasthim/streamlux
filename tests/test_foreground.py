import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from streamlux.foreground import Gio, GLib, GnomeTextFocus, Identity, match_profile
from streamlux.model import Profile, Workspace
from streamlux.window_layout import application_aliases


class ForegroundTest(unittest.TestCase):
    def test_gnome_text_focus_ignores_stale_replies_and_other_displays(self):
        bus = Mock()
        observed = []
        display = "wayland-test"
        owner = ":1.20"
        with patch.object(Gio, "bus_watch_name_on_connection", return_value=9):
            focus = GnomeTextFocus(display, observed.append, bus=bus)
        focus.appeared(bus, "org.gnome.Shell", owner)
        current = bus.call.call_args.args[-1]
        signal = bus.signal_subscribe.call_args.args[-1]

        def emit(sender, socket, window, available=True):
            signal(bus, sender, "", "", "", GLib.Variant("(ssb)", (socket, window, available)))

        emit(":1.99", display, "1")
        emit(owner, "other-display", "2")
        self.assertEqual(observed, [])
        emit(owner, display, "3")
        bus.call_finish.return_value = GLib.Variant("(ss)", (display, "2"))
        current(bus, None)
        self.assertEqual(observed, [f"{owner}/3"])

        emit(owner, display, "")
        emit(owner, display, "", available=False)
        self.assertEqual(observed[-2:], ["", None])
        focus.vanished(bus, "org.gnome.Shell")
        current(bus, None)
        self.assertIsNone(observed[-1])
        with patch.object(Gio, "bus_unwatch_name") as unwatch:
            focus.close()
        bus.signal_unsubscribe.assert_called_once()
        unwatch.assert_called_once_with(9)

    def test_close_only_uses_window_classes_unique_to_the_selected_application(self):
        target = SimpleNamespace(get_id=lambda: "org.example.Target.desktop", get_startup_wm_class=lambda: "Shared")
        other = SimpleNamespace(get_id=lambda: "org.example.Other.desktop", get_startup_wm_class=lambda: "Shared")
        with patch("streamlux.window_layout.Gio.AppInfo.get_all", return_value=[target]):
            self.assertEqual(application_aliases(target), {"org.example.target", "shared"})
        with patch("streamlux.window_layout.Gio.AppInfo.get_all", return_value=[target, other]):
            self.assertEqual(application_aliases(target), {"org.example.target"})

    def test_exact_desktop_id_precedes_window_class(self):
        editor = Profile("Editor", application_id="org.example.Editor.desktop")
        terminal = Profile("Terminal", application_id="org.example.Terminal.desktop")
        apps = {
            editor.application_id: SimpleNamespace(get_startup_wm_class=lambda: "Editor"),
            terminal.application_id: SimpleNamespace(get_startup_wm_class=lambda: "Shared"),
            "org.example.Other.desktop": object(),
        }
        with patch("streamlux.foreground.desktop_application", apps.get):
            profiles = [editor, terminal]
            self.assertIs(match_profile(profiles, Identity("/usr/share/applications/" + editor.application_id,
                                                           "Shared")), editor)
            self.assertIs(match_profile(profiles, Identity(window_class="shared")), terminal)
            self.assertIsNone(match_profile(profiles, Identity("org.example.Other", "Shared")))
            self.assertIsNone(match_profile(profiles, Identity()))
            duplicate = Profile("Second terminal", application_id=terminal.application_id)
            self.assertIsNone(match_profile([*profiles, duplicate], Identity(window_class="Shared")))
            self.assertIsNone(match_profile([*profiles, duplicate], Identity("org.example.Terminal")))

    def test_workspace_accepts_older_profiles_and_preserves_links(self):
        workspace = Workspace()
        data = workspace.to_data()
        del data["follow_applications"]
        del data["profiles"][0]["application_id"]
        self.assertEqual(Workspace.from_data(data), workspace)
        workspace.follow_applications = True
        workspace.profile.application_id = "org.example.Terminal.desktop"
        self.assertEqual(Workspace.from_data(workspace.to_data()), workspace)
