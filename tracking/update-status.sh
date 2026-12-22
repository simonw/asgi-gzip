#!/bin/bash
# Record when Starlette's gzip.py was last checked, in tracking/status.json
#
# The file is updated if this is the first check of the month, or if gzip.py
# has a new commit. Prints a commit message if it changed, otherwise nothing.
#
# Needs the gh CLI, with GH_TOKEN set when run in GitHub Actions
set -euo pipefail
cd "$(dirname "$0")"

repo="encode/starlette"
path="starlette/middleware/gzip.py"
today="$(date -u +%Y-%m-%d)"

commit="$(gh api "repos/$repo/commits?path=$path&per_page=1" \
  --jq '.[0] | {sha, date: .commit.committer.date[:10]}')"
sha="$(jq -er .sha <<< "$commit")"
date="$(jq -er .date <<< "$commit")"

if [ -f status.json ]; then
  old_month="$(jq -r '.last_checked[:7]' status.json)"
  old_sha="$(jq -r .starlette_commit status.json)"
  if [ "$old_month" = "${today:0:7}" ] && [ "$old_sha" = "$sha" ]; then
    exit 0
  fi
fi

release="$(gh api "repos/$repo/releases/latest" --jq .tag_name)"

jq -n --arg checked "$today" --arg sha "$sha" --arg date "$date" \
  --arg release "$release" '{
    last_checked: $checked,
    starlette_commit: $sha,
    starlette_commit_date: $date,
    starlette_release: $release
  }' > status.json.tmp
mv status.json.tmp status.json

echo "Checked Starlette $release: gzip.py last changed $date"
