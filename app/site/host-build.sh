#!/usr/bin/env bash
# The build the host runs from main, and the check runs the same way.
#
# Builds main and each release for SITE_URL, the address the host sets (the
# manual check reads it from the repository variable DOCS_SITE_URL; a local
# run without it builds for http://localhost/), each under its own folder of
# the URL's path in app/site/deploy/, beside the version picker's list and
# the redirects to the newest release (versions.py). Each version's links,
# assets, anchors and search targets are checked. The site may be served at a
# path of a shared domain that forwards the path to the host unchanged; the
# homepage and the 404 page use absolute paths under the site URL, so the host
# serves the site under the same path.
#
# usage: host-build.sh            output in app/site/deploy/
set -euo pipefail
cd "$(dirname "$0")/../.."
export SITE_URL="${SITE_URL:-http://localhost/}"
# The host's and the checks' clones may hold no tags.
git fetch --quiet --force --tags origin || echo "Could not fetch tags; building those present." >&2
python3 app/site/versions.py
