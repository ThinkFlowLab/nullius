"""Suites: a fixed selection of tasks from several benchmarks.

An entry is ``suites/<key>/suite.json`` in the catalogue, the user's folder
over the bundled one of the same name (``catalogue.storage``). It is a
catalogue kind of its own: it has no driver, no upstream and no proofs. It
names its versions, each frozen: a version is one
list of tasks, kept in a file of its own beside the entry (``tasks``), and
what the suite fixes for a member benchmark (``settings``).

The task file holds ``{"tasks": [{benchmark, version, dataset, task}, ...]}``;
any other field is ignored. ``version`` is the member benchmark's pin: its
catalogue version, or the commit its definition was tested at.

A member is one dataset of one benchmark at its pin, with its unit ids.

A suite's key is no benchmark's: one that is, is left out and said (``load``).

``settings``, by benchmark: ``setup`` (``model`` or ``original``) for a member
that takes no agent, which then runs its own procedure; ``bench_options``, the
member's own.
"""
from __future__ import annotations

import json
import os
import re
from typing import Dict, List, Optional, Tuple

from nullius.catalogue import storage
from nullius.standard.contract import definitions

SCHEMA = "nullius.suite/v1"
GROUP = "suites"
FILE = "suite.json"
SETTINGS = ("setup", "bench_options")
_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\.json$")


def _members(path: str) -> List[dict]:
    """The members of a task file: one per benchmark and dataset, in the file's order."""
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    tasks = doc.get("tasks") if isinstance(doc, dict) else None
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("no tasks")
    found: Dict[tuple, dict] = {}
    pins: Dict[str, str] = {}
    for t in tasks:
        if not isinstance(t, dict) or not all(isinstance(t.get(k), str) and t[k] for k in ("benchmark", "version", "dataset", "task")):
            raise ValueError("a task names its benchmark, version, dataset and id")
        if pins.setdefault(t["benchmark"], t["version"]) != t["version"]:
            raise ValueError(f"{t['benchmark']} is pinned twice")
        m = found.setdefault((t["benchmark"], t["dataset"]), {"id": f"{t['benchmark']}.{t['dataset']}", "benchmark": t["benchmark"],
                                                              "version": t["version"], "dataset": t["dataset"], "units": []})
        if t["task"] in m["units"]:
            raise ValueError(f"{m['id']} lists {t['task']} twice")
        m["units"].append(t["task"])
    return list(found.values())


def _read(folder: str, key: str) -> List[dict]:
    """Every version of the entry in ``folder``, resolved; ValueError says what is wrong with it."""
    with open(os.path.join(folder, FILE), encoding="utf-8") as f:
        d = json.load(f)
    if not isinstance(d, dict) or d.get("schema") != SCHEMA:
        raise ValueError(f"schema {SCHEMA}")
    if d.get("key") != key or not definitions._KEY.match(key):
        raise ValueError("its key is its folder's name")
    for k in ("label", "summary"):
        if not isinstance(d.get(k), str) or not d[k]:
            raise ValueError(f"no {k}")
    versions = d.get("versions")
    if not isinstance(versions, dict) or not versions or d.get("default") not in versions:
        raise ValueError("versions, and the default among them")
    out = []
    for v, block in versions.items():
        if not definitions._VERSION.match(v):
            raise ValueError(f"version {v}: a version's key, as a benchmark's")
        if not isinstance(block, dict) or set(block) - {"tasks", "settings"} or not _FILE.match(str(block.get("tasks") or "")):
            raise ValueError(f"version {v}: tasks, a file beside {FILE}, and settings")
        settings = block.get("settings") or {}
        if not isinstance(settings, dict) or any(not isinstance(s, dict) or set(s) - set(SETTINGS) for s in settings.values()):
            raise ValueError(f"version {v}: settings are {', '.join(SETTINGS)}, by benchmark")
        try:
            members = _members(os.path.join(folder, block["tasks"]))
        except (OSError, ValueError) as e:
            raise ValueError(f"version {v}: {block['tasks']}: {e}")
        for b, s in settings.items():
            if b not in {m["benchmark"] for m in members}:
                raise ValueError(f"version {v}: settings of {b}, which is no member")
            if s.get("setup", "model") not in definitions.SETUPS or not isinstance(s.get("bench_options", {}), dict):
                raise ValueError(f"version {v}: settings of {b}")
        out.append({"key": key, "label": d["label"], "summary": d["summary"], "version": v, "versions": list(versions),
                    "default": d["default"], "ref": key if v == d["default"] else f"{key}@{v}", "members": members,
                    "settings": settings, "_here": folder})
    return out


def load(root: Optional[str] = None) -> Tuple[List[dict], List[str]]:
    """Every version of every suite, in folder order, and what is wrong with the entries left out."""
    out, bad = [], []
    benchmarks = storage.folders(definitions.KINDS["benchmark"]["dir"], definitions.CATALOGUE, root)
    for key, folder in storage.folders(GROUP, definitions.CATALOGUE, root).items():
        if key in benchmarks:                    # else a recipe or a command naming the benchmark would run the suite
            bad.append(f"suite {key}: a benchmark has this key: give the suite another")
            continue
        try:
            out += _read(folder, key)
        except (OSError, ValueError) as e:
            bad.append(f"suite {key}: {e}")
    return out, bad


def find(ref: str, root: Optional[str] = None) -> Optional[dict]:
    """The suite ``ref`` names: ``key`` for its default version, or ``key@version``."""
    return next((s for s in load(root)[0] if ref in (s["ref"], f"{s['key']}@{s['version']}")), None)


def tasks(s: dict, members: Optional[List[dict]] = None) -> int:
    return sum(len(m["units"]) for m in (s["members"] if members is None else members))


def bench_of(benches: List[dict], member: dict) -> Optional[dict]:
    """The member's benchmark at its pin among the resolved definitions (every version), or None."""
    return next((b for b in benches if b["key"] == member["benchmark"]
                 and member["version"] in (b.get("_version"), (b.get("upstream") or {}).get("tested"))), None)


def groups(s: dict, benches: List[dict]) -> List[dict]:
    """The suite's members by benchmark, in order: [{bench, members, settings, gone}]. ``gone``, by member id: why no
    run takes it, a pin or a dataset its benchmark no longer has, or a benchmark that is not the standard's (no
    ``bench`` then)."""
    out: Dict[str, dict] = {}
    for m in s["members"]:
        b = bench_of(benches, m)
        g = out.setdefault(m["benchmark"], {"bench": b, "members": [], "settings": s["settings"].get(m["benchmark"]) or {}, "gone": {}})
        g["members"].append(m)
        if b is None:
            g["gone"][m["id"]] = "its pin is gone" if any(x["key"] == m["benchmark"] for x in benches) else "not a standard benchmark"
        elif m["dataset"] not in {d["id"] for d in b["datasets"]}:
            g["gone"][m["id"]] = "dataset gone"
    return list(out.values())
