#!/usr/bin/env bash
# The build the host runs from main, and the check runs the same way.
#
# Builds main for SITE_URL, the address the host sets (the manual check reads
# it from the repository variable DOCS_SITE_URL; a local run without it builds
# for http://localhost/), checks its links, assets, anchors and search
# targets, and lays it out under the URL's path in app/site/deploy/ beside the
# releases built once on the docs-releases branch (versions.py). The site may
# be served at a path of a shared domain that forwards the path to the host
# unchanged; the homepage and the 404 page use absolute paths under the site
# URL, so the host serves the site under the same path.
#
# usage: host-build.sh            output in app/site/deploy/
set -euo pipefail
cd "$(dirname "$0")/../.."
export SITE_URL="${SITE_URL:-http://localhost/}"
releases="$(mktemp -d)"
trap 'rm -rf "$releases"' EXIT
git fetch --quiet --depth 1 origin docs-releases
git archive FETCH_HEAD | tar -x -C "$releases"
python3 app/site/versions.py site --releases "$releases"
