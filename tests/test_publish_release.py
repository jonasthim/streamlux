import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    import check_candidate
    from check_candidate import FILES, PAYLOADS, RELEASE, sha, write_checksums
    from package_release import ARCH_PACKAGE
    from publish_release import publish


class ReleasePublicationTests(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        checkout = work / "checkout"
        remote = work / "remote"
        subprocess.run(["git", "init", "--quiet", "--bare", remote], check=True)
        subprocess.run(["git", "init", "--quiet", "-b", "main", checkout], check=True)
        self.enterContext(chdir(checkout))
        self.git("remote", "add", "origin", str(remote))
        self.git("config", "user.name", "Publication Test")
        self.git("config", "user.email", "publication@example.test")
        self.git("commit", "--quiet", "--allow-empty", "-m", "Accepted source")
        self.git("push", "origin", "main")
        self.source = self.git("rev-parse", "HEAD")

        self.work = work
        self.prepare_candidate("v1.0.0-rc.137")
        self.release = None
        self.writes = []
        self.creation_interrupted = False
        self.upload_interrupted = False
        self.read_interrupted = False
        self.real_run = subprocess.run
        self.enterContext(patch.object(subprocess, "run", side_effect=self.run_command))

    def prepare_candidate(self, tag):
        self.tag = tag
        release = tag.removeprefix("v")
        arch_package = f"streamlux-{release.replace('-', '')}-1-x86_64.pkg.tar.zst"
        files = {arch_package if name == ARCH_PACKAGE else name.replace(RELEASE, release) for name in FILES}
        self.enterContext(patch.multiple(check_candidate, TAG=tag, FILES=files))
        self.candidate = self.work / tag
        self.candidate.mkdir()
        for name in files:
            (self.candidate / name).write_text(f"Test asset {name}\n")
        (self.candidate / "ACCEPTANCE.json").write_text(json.dumps({
            "source": self.source, "tag": tag, "packages": sorted(PAYLOADS), "desktops": ["x11", "wayland"],
            "native_payload": True, "arch_upgrade": "1.1.0", "appimage_registration_upgrade": "1.1.0",
        }))
        manifest = {"source": self.source, "tag": tag, "runtime":"rust", "architecture":"x86_64", "glibc_max":"2.39",
                    "assets": {path.name: sha(path) for path in self.candidate.iterdir()}}
        (self.candidate / "release.json").write_text(json.dumps(manifest))
        self.accepted = write_checksums(self.candidate, manifest)

    @staticmethod
    def git(*args):
        return subprocess.check_output(["git", *args], text=True, stderr=subprocess.PIPE).strip()

    def run_command(self, command, **kwargs):
        if command[0] != "gh":
            return self.real_run(command, **kwargs)
        operation, tag = command[2:4]
        self.assertEqual(tag, self.tag)
        if operation == "view":
            if self.read_interrupted:
                return subprocess.CompletedProcess(command, 1, "", "HTTP 503")
            if self.release is None:
                return subprocess.CompletedProcess(command, 1, "", "release not found\n")
            return subprocess.CompletedProcess(command, 0, json.dumps(self.release), "")

        self.writes.append(command)
        if operation == "create":
            self.assertIsNone(self.release)
            self.assertIn("--verify-tag", command)
            if self.creation_interrupted:
                raise subprocess.CalledProcessError(1, command)
            self.release = {"tagName": tag, "name": command[command.index("--title") + 1],
                            "body": Path(command[command.index("--notes-file") + 1]).read_text(),
                            "isDraft": True, "isPrerelease": "--prerelease=true" in command, "assets": []}
        elif operation == "upload":
            self.assertTrue(self.release["isDraft"])
            self.assertNotIn("--clobber", command)
            files = [Path(name) for name in command[6:]]
            existing = {asset["name"] for asset in self.release["assets"]}
            self.assertFalse(existing.intersection(path.name for path in files))
            for path in files[:1] if self.upload_interrupted else files:
                self.release["assets"].append({"name": path.name, "digest": "sha256:" + sha(path),
                                               "size": path.stat().st_size, "state": "uploaded"})
            if self.upload_interrupted:
                raise subprocess.CalledProcessError(1, command)
        elif operation == "edit":
            self.assertTrue(self.release["isDraft"])
            self.assertIn("--draft=false", command)
            if self.release["isPrerelease"]:
                self.assertIn("--prerelease=true", command)
                self.assertIn("--latest=false", command)
            else:
                self.assertIn("--prerelease=false", command)
                self.assertIn("--latest=true", command)
            self.release["name"] = command[command.index("--title") + 1]
            self.release["isDraft"] = False
        else:
            self.fail(f"Unexpected write operation {operation}")
        return subprocess.CompletedProcess(command, 0)

    def publish(self, channel="prerelease"):
        publish(self.candidate, self.tag, self.source, self.accepted, "fixture/streamlux", channel=channel)

    def test_retry_after_tag_creation_and_exact_published_retry_are_safe(self):
        self.creation_interrupted = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish()
        ref = f"refs/tags/{self.tag}"
        original_tag = self.git("ls-remote", "--refs", "origin", ref)
        self.assertTrue(original_tag)
        self.creation_interrupted = False
        self.publish()
        self.assertEqual(self.git("ls-remote", "--refs", "origin", ref), original_tag)
        self.assertFalse(self.release["isDraft"])
        writes = len(self.writes)
        self.publish()
        self.assertEqual(len(self.writes), writes)

    def test_retry_uploads_only_missing_files(self):
        self.upload_interrupted = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish()
        self.assertEqual(len(self.release["assets"]), 1)
        self.upload_interrupted = False
        self.publish()
        self.assertEqual([command[2] for command in self.writes], ["create", "upload", "upload", "edit"])
        self.assertEqual({asset["name"] for asset in self.release["assets"]},
                         {item.name for item in self.candidate.iterdir()})
        self.assertFalse(self.release["isDraft"])

    def test_rejects_different_draft_asset_without_replacing_it(self):
        self.upload_interrupted = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish()
        self.release["assets"][0]["digest"] = "sha256:" + "0" * 64
        writes = len(self.writes)
        with self.assertRaisesRegex(ValueError, "different asset"):
            self.publish()
        self.assertEqual(len(self.writes), writes)
        self.assertTrue(self.release["isDraft"])

    def test_rejects_existing_lightweight_tag(self):
        self.git("tag", self.tag, self.source)
        self.git("push", "origin", f"refs/tags/{self.tag}")
        with self.assertRaisesRegex(ValueError, "annotated tag"):
            self.publish()
        self.assertFalse(self.writes)

    def test_rejects_an_annotated_tag_for_different_accepted_bytes(self):
        self.git("tag", "-a", self.tag, self.source, "-m", f"Streamlux {self.tag}",
                 "-m", "Streamlux-Candidate-SHA256: " + "0" * 64)
        self.git("push", "origin", f"refs/tags/{self.tag}")
        with self.assertRaisesRegex(ValueError, "different source or candidate digest"):
            self.publish()
        self.assertFalse(self.writes)

    def test_read_error_and_mismatched_release_tag_stop_before_remote_writes(self):
        self.read_interrupted = True
        with self.assertRaisesRegex(ValueError, "HTTP 503"):
            self.publish()
        with self.assertRaisesRegex(ValueError, "differs from the candidate tag"):
            publish(self.candidate, "v9.9.9-rc.1", self.source, self.accepted, "fixture/streamlux")
        self.assertEqual(self.git("ls-remote", "--tags", "origin"), "")
        self.assertFalse(self.writes)

    def test_release_channel_must_match_the_reviewed_tag(self):
        with self.assertRaisesRegex(ValueError, "stable release channel"):
            self.publish("stable")
        self.prepare_candidate("v1.0.0")
        with self.assertRaisesRegex(ValueError, "prerelease release channel"):
            self.publish()
        self.assertEqual(self.git("ls-remote", "--tags", "origin"), "")
        self.assertFalse(self.writes)

    def test_stable_release_uses_reviewed_assets_and_is_safe_to_retry(self):
        self.prepare_candidate("v1.0.0")
        self.upload_interrupted = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish("stable")
        self.assertTrue(self.release["isDraft"])
        self.assertFalse(self.release["isPrerelease"])
        self.upload_interrupted = False
        self.publish("stable")
        self.assertFalse(self.release["isDraft"])
        expected_assets = {path.name for path in self.candidate.iterdir()}
        self.assertEqual({asset["name"] for asset in self.release["assets"]}, expected_assets)
        writes = len(self.writes)
        self.publish("stable")
        self.assertEqual(len(self.writes), writes)
