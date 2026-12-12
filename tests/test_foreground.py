import unittest
from types import SimpleNamespace
from unittest.mock import patch

from streamlux.foreground import Identity, match_profile
from streamlux.model import Profile, Workspace
from streamlux.window_layout import application_aliases


class ForegroundTest(unittest.TestCase):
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
