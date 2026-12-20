import unittest
from unittest.mock import patch

from streamlux.release_check import API, PAGE_SIZE, RELEASES, check_result, latest_release, release_tag, version_key


def release(tag, prerelease=False, draft=False):
    return {"tag_name": tag, "prerelease": prerelease, "draft": draft}


class ReleaseCheckTests(unittest.TestCase):
    def test_numeric_version_order_and_stable_supersession(self):
        versions = ["v1.1.0", "1.1.0rc9", "v1.1.0-rc.20", "v1.0.0", "1.1.0rc10"]
        self.assertEqual(sorted(versions, key=version_key), [versions[3], versions[1], versions[4], versions[2], versions[0]])

    def test_only_canonical_published_tags(self):
        for item in (None, {}, release("v1.0.0", draft=True), release("v1.1.0-rc.20"),
                     release("v1.0.0", True), release("v1.1.0rc20", True), release("v1.0.0/../../other")):
            self.assertIsNone(release_tag(item))

    @patch("streamlux.release_check.read_json")
    def test_stable_and_prerelease_checks(self, read):
        stable = release("v1.1.0")
        read.return_value = stable
        self.assertEqual(latest_release(), "v1.1.0")
        read.assert_called_once_with(f"{API}/latest")
        read.side_effect = [stable, [release("v1.2.0-rc.9", True), release("v1.1.0-rc.100", True),
                                    release("v1.2.0-rc.10", True), release("v9.0.0", draft=True)]]
        self.assertEqual(latest_release(True), "v1.2.0-rc.10")

    @patch("streamlux.release_check.read_json")
    def test_prerelease_on_later_page(self, read):
        first_page = [release(f"v1.2.0-rc.{number}", True) for number in range(1, PAGE_SIZE + 1)]
        read.side_effect = [release("v1.1.0"), first_page, [release("v1.2.0-rc.101", True)]]
        self.assertEqual(latest_release(True), "v1.2.0-rc.101")
        self.assertEqual([call.args[0] for call in read.call_args_list],
                         [f"{API}/latest", f"{API}?per_page={PAGE_SIZE}&page=1",
                          f"{API}?per_page={PAGE_SIZE}&page=2"])

    @patch("streamlux.release_check.read_json", return_value={})
    def test_invalid_stable_response(self, _read):
        with self.assertRaises(ValueError):
            latest_release()

    def test_result_links_only_newer_releases(self):
        self.assertEqual(check_result("v1.1.0", "1.1.0rc20"),
                         ("Streamlux 1.1.0 is available.", f"{RELEASES}/tag/v1.1.0"))
        self.assertEqual(check_result("v1.1.0-rc.20", "1.1.0rc20"), ("Streamlux is up to date.", None))
        self.assertIsNone(check_result("v1.0.0", "1.1.0rc20")[1])
