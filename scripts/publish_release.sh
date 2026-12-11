#!/usr/bin/env bash
set -euo pipefail
assets=$(realpath "$1")
tag=$2
source=$3
accepted=$4
repo=${GITHUB_REPOSITORY:-jonasthim/streamlux}
[[ $tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+$ ]]
[[ $source =~ ^[0-9a-f]{40}$ && $accepted =~ ^[0-9a-f]{64}$ ]]
python3 scripts/check_candidate.py "$assets" "$source" --accepted-sha256 "$accepted"
[[ $(git rev-parse HEAD) == "$source" && $(jq -er .tag "$assets/release.json") == "$tag" ]]
git fetch origin main
git merge-base --is-ancestor "$source" origin/main
if gh release view "$tag" --repo "$repo" >/dev/null 2>&1; then
    printf 'A release or draft already exists for %s\n' "$tag" >&2
    exit 1
fi
if git ls-remote --exit-code origin "refs/tags/$tag" >/dev/null 2>&1; then
    printf 'A tag already exists for %s\n' "$tag" >&2
    exit 1
fi
git -c user.name='Streamlux Release' -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
    tag -a "$tag" "$source" -m "Streamlux $tag" -m "Streamlux-Candidate-SHA256: $accepted"
git push origin "refs/tags/$tag"
gh release create "$tag" --repo "$repo" --draft --prerelease --verify-tag \
    --title "Streamlux $tag" --notes-file "$assets/RELEASE_NOTES.md"
gh release upload "$tag" "$assets"/* --repo "$repo"
gh release view "$tag" --repo "$repo" --json assets | python3 -c '
import hashlib,json,sys
from pathlib import Path
root=Path(sys.argv[1])
expected={entry.name:"sha256:"+hashlib.file_digest(entry.open("rb"),"sha256").hexdigest()
          for entry in root.iterdir()}
remote={asset["name"]:asset["digest"] for asset in json.load(sys.stdin)["assets"]}
if remote != expected:
    raise SystemExit("Hosted draft assets differ from the accepted package bytes")
' "$assets"
gh release edit "$tag" --repo "$repo" --draft=false
