import unittest
from pathlib import Path

from scripts.site_downloads import render_downloads


class SiteDownloadsTests(unittest.TestCase):
    def setUp(self):
        self.index = (Path(__file__).resolve().parents[1] / "site" / "index.html").read_text()

    @staticmethod
    def release(tag, *, draft=False):
        version = tag[1:]
        return {"tag_name": tag, "draft": draft, "prerelease": "-rc." in version, "assets": [
            {"name": f"streamlux-{version.replace('-', '')}-1-any.pkg.tar.zst"},
            {"name": f"streamlux_{version}_all.deb"},
            {"name": f"streamlux-{version}-1.noarch.rpm"},
            {"name": f"Streamlux-{version}-x86_64.AppImage"},
        ]}

    def test_links_stable_and_the_newest_public_prerelease(self):
        stable = self.release("v1.0.0")
        first = self.release("v1.1.0-rc.2")
        newest = self.release("v1.1.0-rc.10")
        draft = self.release("v1.2.0-rc.1", draft=True)
        html = render_downloads(self.index, stable, [draft, first, newest, stable])
        self.assertIn("/download/v1.0.0/streamlux-1.0.0-1-any.pkg.tar.zst", html)
        self.assertIn("/download/v1.1.0-rc.10/streamlux-1.1.0rc.10-1-any.pkg.tar.zst", html)
        self.assertIn("/download/v1.1.0-rc.10/Streamlux-1.1.0-rc.10-x86_64.AppImage", html)
        self.assertNotIn("v1.2.0-rc.1", html)
        self.assertNotIn("v1.1.0-rc.2", html)

    def test_hides_superseded_prereleases_and_omits_missing_assets(self):
        stable = self.release("v1.1.0")
        stable["assets"].pop()
        html = render_downloads(self.index, stable, [self.release("v1.1.0-rc.10"), stable])
        self.assertIn("/tag/v1.1.0", html)
        self.assertNotIn("Prerelease", html)
        self.assertNotIn("Streamlux-1.1.0-x86_64.AppImage", html)
        self.assertNotIn("download-links:", html)
