"""Check that every task id ENTRY/labels.json names is one the upstream publishes, before it is written.

    PYTHONPATH=REPO/app python3 SKILL/scripts/public_ids.py ENTRY

For a benchmark whose data may not be redistributed (``units.redistribute: false``), ``labels.json`` may name
tasks only under ``units.public_ids``: the path in the upstream repository where it publishes the ids. For each
version a ``tasks`` rule is ``checked`` at, this fetches the upstream at its pinned commit over HTTPS with no
credentials (a private repository fails here), and finds each id there, under that path, as a tracked file or
folder name or a whole word of a tracked file. Untracked files, a gated download among them, prove nothing.

Prints counts, never an id. Exit 0: every id found; 1: not; 2: usage.
"""
import json
import os
import re
import subprocess
import sys
import tempfile

from nullius.standard.contract import definitions

WORD = re.compile(rb"[A-Za-z0-9_.\-]+")
QUIET = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true", "SSH_ASKPASS": "true",
         "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(*args, cwd):
    return subprocess.run(["git", "-c", "credential.helper=", *args], cwd=cwd, env=QUIET, capture_output=True,
                          timeout=900, check=True).stdout


def published(repository, commit, path):
    """Every name and word the repository tracks under ``path`` at ``commit``, fetched with no credentials."""
    if not repository.startswith("https://"):
        sys.exit(f"{repository}: an https repository is needed, so that no credential is used")
    with tempfile.TemporaryDirectory() as here:
        git("init", "--quiet", cwd=here)
        try:
            git("fetch", "--quiet", "--depth", "1", repository, commit, cwd=here)
        except subprocess.CalledProcessError:
            sys.exit(f"{repository} at {commit}: not fetched without credentials, so not public")
        files = git("ls-tree", "-r", "-z", "--name-only", "FETCH_HEAD", "--", path, cwd=here).split(b"\0")
        files = [f for f in files if f]
        if not files:
            sys.exit(f"units.public_ids: {path} is not tracked at {commit}")
        found = {part for f in files for part in f.split(b"/")}
        for f in files:
            found |= set(WORD.findall(git("show", f"FETCH_HEAD:{f.decode()}", cwd=here)))
        return {w.decode(errors="replace") for w in found}


def main():
    if len(sys.argv) != 2:
        sys.exit(2)
    entry = os.path.abspath(sys.argv[1])
    key = os.path.basename(entry)
    versions = {definitions.version_identity(b): b for b in definitions.load("benchmark", os.path.dirname(os.path.dirname(entry)), every=True)[0]
                if b["key"] == key}
    with open(os.path.join(entry, "labels.json"), encoding="utf-8") as f:
        rules = [r for r in json.load(f)["labels"] if isinstance(r, dict) and "tasks" in r]
    wanted = {}
    for r in rules:
        for v in r.get("checked") or []:
            wanted.setdefault(v, set()).update(r["tasks"])
    missing, checked = 0, 0
    for v, ids in sorted(wanted.items()):
        b = versions.get(v)
        units = (b or {}).get("units") or {}
        if units.get("redistribute") is not False:
            continue                             # ids of such a version may be named anyway
        if not units.get("public_ids"):
            sys.exit(f"{v}: units.redistribute is false and no units.public_ids: no task id may be named")
        there = published(b["upstream"]["repository"], b["upstream"]["tested"], units["public_ids"])
        lost = len(ids - there)
        print(f"{v}: {len(ids)} ids, {len(ids) - lost} found under {units['public_ids']} at {b['upstream']['tested'][:12]}")
        missing += lost
        checked += len(ids)
    print(f"{checked} ids checked, {missing} not published")
    sys.exit(1 if missing else 0)


main()
