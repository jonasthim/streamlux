"""Publish or resume an exact, reviewed Streamlux release."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from check_candidate import CHANNEL_TAGS, verify

RELEASE_FIELDS = "tagName,name,body,isDraft,isPrerelease,assets"


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def validate_tag(revision, tag, source, accepted):
    if output("git", "cat-file", "-t", revision) != "tag":
        raise ValueError(f"{tag} must be an annotated tag for the reviewed candidate.")
    headers, _, message = output("git", "cat-file", "tag", revision).partition("\n\n")
    expected = f"object {source}\ntype commit\ntag {tag}\n"
    if not headers.startswith(expected) or message != f"Streamlux {tag}\n\nStreamlux-Candidate-SHA256: {accepted}":
        raise ValueError(f"{tag} points to a different source or candidate digest.")


def ensure_tag(tag, source, accepted, *, create):
    ref = f"refs/tags/{tag}"
    if output("git", "ls-remote", "--refs", "origin", ref):
        subprocess.run(["git", "fetch", "--no-tags", "origin", ref], check=True)
        validate_tag("FETCH_HEAD", tag, source, accepted)
        return
    if not create:
        raise ValueError(f"The existing release has no reviewed tag for {tag}.")
    result = subprocess.run(["git", "show-ref", "--verify", "--quiet", ref], check=False)
    if result.returncode == 0:
        validate_tag(ref, tag, source, accepted)
    elif result.returncode == 1:
        subprocess.run(["git", "-c", "user.name=Streamlux Release",
                        "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                        "tag", "-a", tag, source, "-m", f"Streamlux {tag}",
                        "-m", f"Streamlux-Candidate-SHA256: {accepted}"], check=True)
    else:
        result.check_returncode()
    subprocess.run(["git", "push", "origin", ref], check=True)


def read_release(tag, repo):
    result = subprocess.run(["gh", "release", "view", tag, "--repo", repo, "--json", RELEASE_FIELDS],
                            capture_output=True, text=True, check=False)
    if result.returncode == 0:
        return json.loads(result.stdout)
    if result.returncode == 1 and result.stderr.strip() == "release not found":
        return None
    raise ValueError(f"Could not inspect release {tag}. {result.stderr.strip()}")


def expected_assets(directory, accepted):
    manifest = (directory / "SHA256SUMS").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != accepted:
        raise ValueError("The reviewed checksum manifest changed after validation.")
    digests = {name: digest for digest, name in (line.split("  ", 1) for line in manifest.decode().splitlines())}
    digests["SHA256SUMS"] = accepted
    return {name: (f"sha256:{digest}", (directory / name).stat().st_size) for name, digest in digests.items()}


def missing_assets(release, tag, title, draft_title, notes, expected, *, prerelease):
    if release is None:
        raise ValueError(f"GitHub did not return the release for {tag}.")
    draft = release["isDraft"]
    if (type(draft) is not bool or release["tagName"] != tag or release["isPrerelease"] is not prerelease
            or release["name"] != (draft_title if draft else title) or release["body"] != notes):
        raise ValueError(f"Release {tag} has different metadata from the reviewed release.")
    seen = set()
    for asset in release["assets"]:
        name = asset["name"]
        if (name in seen or name not in expected or asset["state"] != "uploaded"
                or (asset["digest"], asset["size"]) != expected[name]):
            raise ValueError(f"Release {tag} has an unexpected or different asset. {name}")
        seen.add(name)
    missing = sorted(expected.keys() - seen)
    if missing and not draft:
        raise ValueError(f"Published release {tag} is missing one or more reviewed assets.")
    return missing


def publish(directory, tag, source, accepted, repo, *, channel="prerelease"):
    if not re.fullmatch(r"[0-9a-f]{40}", source) or not re.fullmatch(r"[0-9a-f]{64}", accepted):
        raise ValueError("The source commit or accepted digest is invalid.")
    if channel not in CHANNEL_TAGS:
        raise ValueError(f"Unknown release channel {channel}.")
    verify(directory, source, accepted, channel=channel, expected_tag=tag)
    if output("git", "rev-parse", "HEAD") != source:
        raise ValueError("Check out the reviewed candidate before publishing.")
    subprocess.run(["git", "fetch", "origin", "main"], check=True)
    subprocess.run(["git", "merge-base", "--is-ancestor", source, "origin/main"], check=True)

    title = f"Streamlux {tag}"
    draft_title = f"{title} ({accepted})"
    notes_file = directory / "RELEASE_NOTES.md"
    notes = notes_file.read_text()
    expected = expected_assets(directory, accepted)
    prerelease = channel == "prerelease"
    prerelease_flag = "--prerelease=true" if prerelease else "--prerelease=false"
    latest_flag = "--latest=false" if prerelease else "--latest=true"
    release = read_release(tag, repo)
    if release is not None:
        missing_assets(release, tag, title, draft_title, notes, expected, prerelease=prerelease)
    ensure_tag(tag, source, accepted, create=release is None)
    if release is None:
        subprocess.run(["gh", "release", "create", tag, "--repo", repo, "--draft", prerelease_flag, "--verify-tag",
                        "--title", draft_title, "--notes-file", str(notes_file)], check=True)
        release = read_release(tag, repo)
    missing = missing_assets(release, tag, title, draft_title, notes, expected, prerelease=prerelease)
    if not release["isDraft"]:
        print(f"Release {tag} already contains the reviewed assets.")
        return
    if missing:
        subprocess.run(["gh", "release", "upload", tag, "--repo", repo,
                        *(str(directory / name) for name in missing)], check=True)
    release = read_release(tag, repo)
    if missing_assets(release, tag, title, draft_title, notes, expected, prerelease=prerelease):
        raise ValueError(f"Draft {tag} has incomplete uploads. Retry with the same candidate.")
    if release["isDraft"]:
        subprocess.run(["gh", "release", "edit", tag, "--repo", repo, "--title", title, "--draft=false",
                        prerelease_flag, latest_flag], check=True)
        release = read_release(tag, repo)
        missing_assets(release, tag, title, draft_title, notes, expected, prerelease=prerelease)
        if release["isDraft"]:
            raise ValueError(f"Release {tag} is still a draft.")
    print(f"Published {tag} with {len(expected)} reviewed assets.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("tag")
    parser.add_argument("source")
    parser.add_argument("accepted_sha256")
    parser.add_argument("--channel", choices=CHANNEL_TAGS, default="prerelease")
    args = parser.parse_args()
    try:
        publish(args.directory.resolve(strict=True), args.tag, args.source, args.accepted_sha256,
                os.environ.get("GITHUB_REPOSITORY", "jonasthim/streamlux"), channel=args.channel)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
