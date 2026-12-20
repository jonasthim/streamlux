"""Read Streamlux release metadata without downloading or installing software."""

import json
import re
from http.client import HTTPException
from itertools import count
from urllib.request import Request, urlopen

from . import __version__

RELEASES = "https://github.com/jonasthim/streamlux/releases"
API = "https://api.github.com/repos/jonasthim/streamlux/releases"
VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(?:-?rc\.?([0-9]+))?\Z")
MAX_RESPONSE = 8 * 1024 * 1024
PAGE_SIZE = 100


def version_key(version):
    match = VERSION.fullmatch(version) if isinstance(version, str) else None
    if match is None:
        return None
    major, minor, patch, rc = match.groups()
    return int(major), int(minor), int(patch), rc is None, int(rc or 0)


def release_tag(release):
    if not isinstance(release, dict) or release.get("draft") is not False:
        return None
    tag = release.get("tag_name")
    key = version_key(tag)
    if key is None or release.get("prerelease") is not (not key[3]):
        return None
    canonical = f"v{key[0]}.{key[1]}.{key[2]}"
    if not key[3]:
        canonical += f"-rc.{key[4]}"
    return tag if tag == canonical else None


def read_json(url):
    request = Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "Streamlux"})
    try:
        with urlopen(request, timeout=10) as response:
            data = response.read(MAX_RESPONSE + 1)
    except HTTPException as error:
        raise OSError("Could not read release metadata.") from error
    if len(data) > MAX_RESPONSE:
        raise ValueError("Release response is too large.")
    return json.loads(data)


def latest_release(include_prereleases=False):
    stable = release_tag(read_json(f"{API}/latest"))
    if stable is None or not version_key(stable)[3]:
        raise ValueError("The stable release response is invalid.")
    latest = stable
    if include_prereleases:
        for page in count(1):
            releases = read_json(f"{API}?per_page={PAGE_SIZE}&page={page}")
            if not isinstance(releases, list) or len(releases) > PAGE_SIZE:
                raise ValueError("The release list is invalid.")
            tags = (tag for release in releases if (tag := release_tag(release)))
            latest = max((latest, *tags), key=version_key)
            if len(releases) < PAGE_SIZE:
                break
    return latest


def check_result(tag, current=__version__):
    current_key, available_key = version_key(current), version_key(tag)
    if current_key is None or available_key is None:
        raise ValueError("The release version is invalid.")
    if available_key > current_key:
        return f"Streamlux {tag[1:]} is available.", f"{RELEASES}/tag/{tag}"
    if available_key == current_key:
        return "Streamlux is up to date.", None
    return f"This build is newer than the latest selected release ({tag[1:]}).", None
