"""Check every task id ENTRY/labels.json names, before the file is committed, for a benchmark whose data may not be
redistributed (``units.redistribute: false``).

    PY SKILL/scripts/public_ids.py ENTRY

Such a benchmark's labels may name tasks only under ``units.public_ids``, the path in the upstream repository where
it publishes the ids, and only ids that are, at each version a rule or a map of ``copies`` is ``checked`` at:
- listed by ``units`` for that dataset (the listing Nullius cached when the skill listed it);
- published: the upstream fetched at its pinned commit over HTTPS, with no credential, no user configuration and an
  empty home (a private repository fails here), and the id found under that path as a tracked file or folder name
  or a whole string value of a tracked ``.json`` or ``.jsonl`` file. Untracked files, a gated download among them,
  prove nothing.
The file must also have no ``labels.check`` problem, and the definition on disk must be the one proposed.

Prints counts, never an id. Exit 0: every id passes, or the benchmark's ids may be named anyway; 1: refused.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

app = Path(__file__).resolve().parents[5] / "app"
if (app / "nullius").is_dir():
    sys.path.insert(0, str(app))                  # a checkout: its own source

from nullius.leaderboard import labels
from nullius.standard.contract import definitions
from nullius.standard.runner import units


def refusals(document, versions, listed, published) -> list:
    """Why the ids of ``document`` may not be named; [] when they may. ``versions``: the benchmark at each version;
    ``listed``: {(version, dataset): ids or None}; ``published``: {version: ids}. Counts, never an id."""
    if not versions:
        return ["the benchmark: no version of it loads from ENTRY"]
    problems = list(labels.check(document, versions).problems)
    if problems:
        return [f"labels.check: {len(problems)} problems; run the hand-over check"]
    unit = versions[0].get("units") or {}
    if unit.get("redistribute") is not False:
        return []
    named = _named(document)
    if named and not unit.get("public_ids"):
        return ["units.public_ids: not set, so no task id may be named"]
    out = []
    for (v, ds), ids in sorted(named.items()):
        there = listed.get((v, ds))
        if there is None:
            out.append(f"{v} {ds}: no cached listing; list its units first")
            continue
        if ids - set(there):
            out.append(f"{v} {ds}: {len(ids - set(there))} of {len(ids)} ids not listed")
        if ids - published.get(v, set()):
            out.append(f"{v} {ds}: {len(ids - published.get(v, set()))} of {len(ids)} ids not published under {unit['public_ids']}")
    return out


def _named(document) -> dict:
    """Every task id the document names, by (version, dataset): its ``tasks`` rules' and both sides of its maps."""
    out = {}
    for r in document["labels"]:
        for v in r.get("checked", []) if "tasks" in r else []:
            out.setdefault((v, r["dataset"]), set()).update(r["tasks"])
    for c in document.get("copies", []):
        for v in c["checked"]:
            for side, ds in enumerate((c["dataset"], c["of"])):
                out.setdefault((v, ds), set()).update(p[side] for p in c["tasks"])
    return out


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, x in value.items():
            yield k
            yield from _strings(x)
    elif isinstance(value, list):
        for x in value:
            yield from _strings(x)


def published(repository, commit, path) -> set:
    """Every name and JSON string the repository tracks under ``path`` at ``commit``, fetched with no credential."""
    if not repository.startswith("https://"):
        sys.exit(f"{repository}: an https repository is needed, so that no credential is used")
    with tempfile.TemporaryDirectory() as here, tempfile.TemporaryDirectory() as home:
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": home, "XDG_CONFIG_HOME": home,
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
               "GIT_ASKPASS": "true", "SSH_ASKPASS": "true", "GIT_LFS_SKIP_SMUDGE": "1"}
        git = lambda *a: subprocess.run(["git", "-c", "credential.helper=", *a], cwd=here, env=env,
                                        capture_output=True, timeout=900, check=True).stdout
        git("init", "--quiet")
        try:
            git("fetch", "--quiet", "--depth", "1", "--no-recurse-submodules", repository, commit)
        except subprocess.CalledProcessError:
            sys.exit(f"{repository} at {commit}: not fetched without credentials, so not public")
        entries = [e.split(b"\t", 1) for e in git("ls-tree", "-r", "-z", "FETCH_HEAD", "--", path).split(b"\0") if e]
        files = [name.decode() for meta, name in entries if meta.split()[1] == b"blob"]
        if not files:
            sys.exit(f"units.public_ids: {path} tracks no file at {commit}")
        found = {part for f in files for part in f.split("/")}
        for f in files:
            if f.endswith((".json", ".jsonl")):
                text = git("show", f"FETCH_HEAD:{f}").decode("utf-8", errors="replace")
                try:
                    docs = [json.loads(text)] if f.endswith(".json") else [json.loads(x) for x in text.splitlines() if x.strip()]
                except ValueError:
                    continue
                for doc in docs:
                    found.update(_strings(doc))
        return found


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: public_ids.py ENTRY")
    entry = os.path.abspath(sys.argv[1])
    key = os.path.basename(entry)
    versions = [b for b in definitions.load("benchmark", os.path.dirname(os.path.dirname(entry)), every=True)[0] if b["key"] == key]
    with open(os.path.join(entry, "labels.json"), encoding="utf-8") as f:
        document = json.load(f)
    by = {definitions.version_identity(b): b for b in versions}
    unit = (versions[0].get("units") or {}) if versions else {}
    listed, seen = {}, {}
    if versions and not labels.check(document, versions).problems and unit.get("redistribute") is False and unit.get("public_ids"):
        named = _named(document)
        for v in {v for v, _ in named}:
            b = by[v]
            for ds in {ds for at, ds in named if at == v}:
                d = next(x for x in b["datasets"] if x["id"] == ds)
                try:
                    with open(units.cache_path(b, d, units.option_values(b, ds)), encoding="utf-8") as f:
                        listed[v, ds] = [t["id"] for t in json.load(f)["tasks"]]
                except (OSError, ValueError, KeyError, TypeError, units.Refused):
                    listed[v, ds] = None
            where = (b["upstream"]["repository"], b["upstream"]["tested"], unit["public_ids"])
            seen[v] = published(*where)
    out = refusals(document, versions, listed, seen)
    ids = sum(map(len, _named(document).values())) if not labels.check(document, versions).problems else 0
    if not out and unit.get("redistribute") is not False:
        print("units.redistribute is not false in ENTRY: its ids may be named; apply a proposed change first")
    else:
        print("\n".join(out) or f"{ids} named ids: every one listed and published")
    sys.exit(1 if out else 0)


if __name__ == "__main__":
    main()
