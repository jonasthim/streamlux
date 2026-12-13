import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from streamlux.actions import command
from streamlux.importer import read_profiles
from streamlux.model import Binding
from streamlux.web_links import ELGATO_WEBSITE, browser_target, plugin_link, website_url


class WebsiteTest(unittest.TestCase):
    def test_plugin_links_keep_the_relative_uri_and_detect_passive_requests(self):
        prefix = "streamdeck://plugins/message/org.example.plugin"
        suffix = "/oauth%2Freturn?code=a%2Bb&state=a%20b&streamdeck=hidden#done"
        self.assertEqual(plugin_link(prefix + suffix), ("org.example.plugin", suffix, True))
        self.assertEqual(plugin_link("STREAMDECK://PLUGINS/message/org.example.plugin?code=a#"),
                         ("org.example.plugin", "?code=a#", False))
        for value in ("https://plugins/message/org.example.plugin", "streamdeck://plugins:80/message/plugin",
                      "streamdeck://somebody@plugins/message/plugin", "streamdeck://plugins/message/",
                      prefix + "\n?code=secret", prefix + "/bad path", prefix + "/" + "a" * 8192):
            with self.subTest(value=value[:80]), self.assertRaises(ValueError):
                plugin_link(value)
        with self.assertRaises(ValueError):
            website_url("example.test", scheme=None)

    def test_validate_and_normalize_website_targets(self):
        examples = {
            " Example.org/path?next=https://other.example ": "https://Example.org/path?next=https://other.example",
            "localhost:8080/a": "https://localhost:8080/a",
            "[::1]:8080/a": "https://[::1]:8080/a",
            "http://example.org/": "http://example.org/",
        }
        for value, expected in examples.items():
            with self.subTest(value=value):
                self.assertEqual(website_url(value), expected)
                self.assertEqual(command(Binding("url", value=value), 1), ["xdg-open", expected])
        for value in ("", "file:///example.org", "//example.org", "microsoft-edge:", "https:///example.org",
                      "javascript:alert(0)", "./local", "foo@example.org", "https://example.org:65536",
                      "https://bad\\host.example", "http://exa\nmple.org"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                website_url(value)

    def test_website_imports_and_upgrades_browser_targets(self):
        foreign = r"C:\Program Files\Mozilla Firefox\firefox.exe"
        samples = {
            "0,0": {"path": "Discord.com", "browser": ""},
            "1,0": {"path": "microsoft-edge:", "openInBrowser": True},
            "2,0": {"path": "https://example.org", "browser": foreign},
            "3,0": {"path": "https://example.org", "openInBrowser": False},
        }
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "Sites.streamDeckProfile"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("profile.sdProfile/manifest.json", json.dumps({
                    "Actions": {address: {"UUID": ELGATO_WEBSITE, "Settings": settings}
                                for address, settings in samples.items()},
                }))
            profile, = read_profiles(path)
        bindings = profile.page.keys
        self.assertEqual((bindings["0,0"].kind, bindings["0,0"].value), ("url", "http://Discord.com"))
        self.assertEqual((bindings["1,0"].kind, bindings["1,0"].value), ("app", ""))
        self.assertEqual(bindings["1,0"].settings["app_name"], "Microsoft Edge")
        self.assertEqual(bindings["2,0"].settings["browser"], foreign)
        with self.assertRaisesRegex(ValueError, "Choose a Linux browser"):
            browser_target(bindings["2,0"].settings)
        self.assertEqual(browser_target({**bindings["2,0"].settings, "browser_id": ""}), "")
        self.assertEqual(bindings["3,0"].kind, "unavailable")
        for address, settings in list(samples.items())[:3]:
            with self.subTest(address=address):
                saved = Binding.from_data({"kind": "url", "value": settings["path"], "settings": settings})
                self.assertEqual((saved.kind, saved.value, saved.settings),
                                 (bindings[address].kind, bindings[address].value, bindings[address].settings))
