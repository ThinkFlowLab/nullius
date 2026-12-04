"""Suites: a fixed selection of tasks from several benchmarks, run as ordinary runs, one after the other.

An entry is ``suites/<key>/suite.json`` in the catalogue, the user's folder
over the bundled one of the same name (``catalogue.storage``). It is a
catalogue kind of its own: it has no driver, no upstream and no proofs. It
names its versions, each dated (``2026-12``) and frozen: a version is one
list of tasks, kept in a file of its own beside the entry (``tasks``), and
what the suite fixes for a member benchmark (``settings``).

The task file holds ``{"tasks": [{benchmark, version, dataset, task}, ...]}``;
any other field is ignored. ``version`` is the member benchmark's pin: its
catalogue version, or the commit its definition was tested at. A task without
an id (a place drawn later) is left out and counted (``left_out``).

A member is one dataset of one benchmark at its pin, with its unit ids. What
runs is the member benchmark's own definition and driver: ``freeze`` makes of
each benchmark's tasks an ordinary task set (``sets.frozen``), and ``plan``
says, for the participants chosen, what runs each member, for the recipe's
compile and the command alike. An agent runs the chosen members it fits, on
the backend each run gets (``backend_for``); each other member that takes an
agent is unsupported for it (``UNSUPPORTED``), with why: no run, and a record
in the suite block of each of its runs. One that fits none is refused.

A suite's key is no benchmark's: one that is, is left out and said (``load``).

``settings``, by benchmark: ``setup`` (``model`` or ``original``) for a member
that takes no agent, which then runs its own procedure with the run's model, once;
``backend`` and ``bench_options``, the member's own over the run's.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import uuid
from typing import Dict, List, Optional, Tuple

from nullius.catalogue import storage
from nullius.standard.contract import definitions, match
from nullius.standard.runner import sets

SCHEMA = "nullius.suite/v1"
GROUP = "suites"
FILE = "suite.json"
SETTINGS = ("setup", "backend", "bench_options")
_VERSION = re.compile(r"^\d{4}-\d{2}(?:-\d{2})?(?:\.\d+)?$")
_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\.json$")
_NAMESPACE = uuid.UUID("6f1c2d3e-5b7a-4c8d-9e0f-1a2b3c4d5e6f")
# a member an agent does not fit: never run, no trial takes it (so it is no outcome of ``classify.ORDER``)
UNSUPPORTED, UNSUPPORTED_LABEL = "unsupported", "Unsupported"


class Refused(Exception):
    """The suite cannot be read or run as asked; the message says why."""


def _members(path: str) -> Tuple[List[dict], int]:
    """(members, tasks left out) of a task file: a member per benchmark and dataset, in the file's order."""
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    tasks = doc.get("tasks") if isinstance(doc, dict) else None
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("no tasks")
    found: Dict[tuple, dict] = {}
    left_out = 0
    for t in tasks:
        if not isinstance(t, dict) or not all(isinstance(t.get(k), str) and t[k] for k in ("benchmark", "version", "dataset")):
            raise ValueError("a task names its benchmark, version and dataset")
        if t.get("task") is None:
            left_out += 1
            continue
        if not isinstance(t["task"], str) or not t["task"]:
            raise ValueError("a task's id is text")
        m = found.setdefault((t["benchmark"], t["dataset"]), {"id": f"{t['benchmark']}.{t['dataset']}", "benchmark": t["benchmark"],
                                                              "version": t["version"], "dataset": t["dataset"], "units": []})
        if m["version"] != t["version"]:
            raise ValueError(f"{t['benchmark']} is pinned twice")
        if t["task"] in m["units"]:
            raise ValueError(f"{m['id']} lists {t['task']} twice")
        m["units"].append(t["task"])
    pins = {}
    for m in found.values():
        if pins.setdefault(m["benchmark"], m["version"]) != m["version"]:
            raise ValueError(f"{m['benchmark']} is pinned twice")
    return list(found.values()), left_out


def content_hash(members: List[dict], settings: Optional[dict] = None) -> str:
    """The sha256 over what a version runs: each member's benchmark, pin, dataset and ids, sorted, and what it
    fixes for a benchmark (``settings``)."""
    doc = [sorted((m["benchmark"], m["version"], m["dataset"], sorted(m["units"])) for m in members),
           {k: v for k, v in sorted((settings or {}).items()) if v}]
    # keys sorted at every depth: the same settings written in another order are the same version
    return hashlib.sha256(json.dumps(doc, separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode()).hexdigest()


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
    if not isinstance(versions, dict) or not versions or not isinstance(d.get("default"), str) or d["default"] not in versions:
        raise ValueError("versions, and the default among them")
    out = []
    for v, block in versions.items():
        if not _VERSION.match(v):
            raise ValueError(f"version {v}: a date, YYYY-MM")
        if not isinstance(block, dict) or set(block) - {"tasks", "settings"} or not _FILE.match(str(block.get("tasks") or "")):
            raise ValueError(f"version {v}: tasks, a file beside {FILE}, and settings")
        settings = block.get("settings") or {}
        if not isinstance(settings, dict) or any(not isinstance(s, dict) or set(s) - set(SETTINGS) for s in settings.values()):
            raise ValueError(f"version {v}: settings are {', '.join(SETTINGS)}, by benchmark")
        try:
            members, left_out = _members(os.path.join(folder, block["tasks"]))
        except (OSError, ValueError) as e:
            raise ValueError(f"version {v}: {block['tasks']}: {e}")
        for b, s in settings.items():
            if b not in {m["benchmark"] for m in members}:
                raise ValueError(f"version {v}: settings of {b}, which is no member")
            if s.get("setup", "model") not in definitions.SETUPS or s.get("backend", "local") not in definitions.names.BACKENDS \
                    or not isinstance(s.get("bench_options", {}), dict):
                raise ValueError(f"version {v}: settings of {b}")
        out.append({"key": key, "label": d["label"], "summary": d["summary"], "version": v, "versions": list(versions),
                    "default": d["default"], "ref": key if v == d["default"] else f"{key}@{v}", "members": members,
                    "settings": settings, "left_out": left_out, "hash": content_hash(members, settings), "_here": folder})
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


def set_name(s: dict) -> str:
    """The name of the task set each member benchmark runs: the suite's key and version."""
    return f"{s['key']}-{s['version']}"


def workspace(s: dict) -> str:
    """The workspace a suite's jobs go into: its own, so a run of some of a benchmark's tasks sets no other aside."""
    return "suite-" + re.sub(r"[^a-z0-9]+", "-", set_name(s))


def bench_of(benches: List[dict], member: dict) -> Optional[dict]:
    """The member's benchmark at its pin among the resolved definitions (every version), or None."""
    return next((b for b in benches if b["key"] == member["benchmark"]
                 and member["version"] in (b.get("_version"), (b.get("upstream") or {}).get("tested"))), None)


def groups(s: dict, benches: List[dict], chosen: Optional[List[str]] = None) -> List[dict]:
    """The suite's members by benchmark, in order: [{bench, members, settings}], ``chosen`` the member ids taken
    (all when None). Refused: a member no definition of the standard has at its pin."""
    out: Dict[str, dict] = {}
    for m in s["members"]:
        if chosen is not None and m["id"] not in chosen:
            continue
        b = bench_of(benches, m)
        if b is None:
            has = any(x["key"] == m["benchmark"] for x in benches)
            raise Refused(f"{s['label']} pins {m['benchmark']} at {m['version'][:12]}, " + (
                "which its definition no longer has: a moved pin is another version of the suite" if has
                else "which has no definition of the standard: a suite's members run through the Nullius standard"))
        if m["dataset"] not in {d["id"] for d in b["datasets"]}:
            raise Refused(f"{b['label']} has no dataset {m['dataset']} at {m['version'][:12]}")
        out.setdefault(m["benchmark"], {"bench": b, "members": [], "settings": s["settings"].get(m["benchmark"]) or {}})["members"].append(m)
    return list(out.values())


def freeze(s: dict, benches: List[dict], chosen: Optional[List[str]] = None, *, save: bool = True,
           root: Optional[str] = None) -> Dict[str, dict]:
    """By benchmark with a member taken, its tasks in the suite as its task set ``set_name`` (the entry): made or
    reused under the benchmark's sets lock, its id from the suite's hash, so the same version makes the same set
    anywhere. ``save=False``: as it would be, nothing written (a preview). Refused where the name holds another list."""
    taken = {g["bench"]["key"] for g in groups(s, benches, chosen)}
    out = {}
    # the set is the benchmark's whole selection, whichever of its members are taken; a benchmark with none taken is not resolved
    for g in groups(s, benches, [m["id"] for m in s["members"] if m["benchmark"] in taken]):
        b = g["bench"]
        try:
            out[b["key"]] = sets.frozen(b, set_name(s), f"{s['label']} {s['version']}", {m["dataset"]: m["units"] for m in g["members"]},
                                        set_id=uuid.uuid5(_NAMESPACE, f"{s['hash']}:{b['key']}").hex,
                                        description=f"{b['label']}'s tasks in the suite {s['label']}, version {s['version']}.",
                                        root=root, save=save)
        except sets.Refused as e:
            raise Refused(str(e))
    return out


def backend_for(settings: dict, other: Optional[dict], asked: str = "local") -> Tuple[str, str]:
    """(backend, why not) of one run: the suite's for the member's benchmark (``settings``), else the one its agent
    needs (``backends``, the first of them when ``asked`` is not one), else ``asked``."""
    fixed, needs = settings.get("backend") or "", list((other or {}).get("backends") or [])
    if fixed and needs and fixed not in needs:
        return fixed, f"{other['label']} runs on the {' or '.join(needs)} backend alone, and the suite runs this member on {fixed}"
    return fixed or (asked if not needs or asked in needs else needs[0]), ""


def plan(s: dict, defs: Dict[str, List[dict]], refs: List[str], *, chosen: Optional[List[str]] = None,
         model: str = "", provider: str = "", backend: str = "local") -> dict:
    """What a run of the suite with the participants ``refs`` (agents, ``nop``, ``oracle``) does:
    {rows, agents, unfit, unsupported, mixed}. ``rows``, by benchmark: {bench, members, settings, tasks, setup, why, controls, fit,
    backend}. ``setup``: the procedure a member that takes no agent runs with ``model``, once, when an agent is
    chosen, and ``why`` it cannot (""); ``controls``: the checks chosen that it declares; ``fit``: by agent, why it
    cannot run this member (empty: it can), the backend its run gets (``backend``, by agent) included.
    ``agents``: those that fit a member taking one (every agent when none does), the only ones that run, each on
    the members it fits; ``unsupported``: by agent that runs, the others, [(benchmark label, why)]; ``unfit``: the
    same by agent that fits none. ``mixed``: why nothing runs when members that take an agent and members that take
    a Module are chosen together, "" else: no participant is both, so none runs and none is unfit."""
    rows = []
    asked = [r for r in refs if r not in definitions.CONTROLS]
    for g in groups(s, defs["benchmark"], chosen):
        b, setup, why = g["bench"], g["settings"].get("setup") or "", ""
        fit, backends = {}, {}
        if setup and asked and model:            # no model yet: the recipe's own error
            orig = (b.get("setups") or {}).get("original") or {}
            o, why_not = definitions.setup(b, setup, definitions.upstream_name(orig, model, provider) if setup == "original" else model, provider)
            why = "" if o is not None else why_not
        for r in asked if not setup else ():
            o = definitions.find(defs["agent" if b["family"] == "agent" else "module"], r)
            backends[r], wrong = backend_for(g["settings"], o, backend)
            fit[r] = ([f"takes {'an agent' if b['family'] == 'agent' else 'a Module'}"] if o is None else match.fit(b, o)) + ([wrong] if wrong else [])
        rows.append(dict(g, tasks=tasks(s, g["members"]), setup=setup, why=why, fit=fit, backend=backends,
                         controls=[r for r in refs if r in definitions.CONTROLS and definitions.control(b, r)]))
    kinds = {f: [row["bench"]["label"] for row in rows if not row["setup"] and row["bench"]["family"] == f] for f in ("agent", "module")}
    if kinds["agent"] and kinds["module"]:
        takes = lambda f: f"{', '.join(kinds[f])} take{'s' if len(kinds[f]) == 1 else ''} {'an agent' if f == 'agent' else 'a Module'}"
        return {"rows": rows, "agents": [], "unfit": {}, "unsupported": {},
                "mixed": f"{takes('agent')} and {takes('module')}: untick one kind, they run in launches of their own"}
    no = {r: [(row["bench"]["label"], "; ".join(row["fit"][r])) for row in rows if row["fit"].get(r)] for r in asked}
    takes = sum(1 for row in rows if not row["setup"])
    runs = [r for r in asked if not takes or len(no[r]) < takes]
    return {"rows": rows, "agents": runs, "unfit": {r: w for r, w in no.items() if r not in runs},
            "unsupported": {r: no[r] for r in runs if no[r]}, "mixed": ""}


def shares(cap: float, runs: List[Tuple[int, bool]]) -> List[Optional[float]]:
    """One ceiling shared between a suite's runs, ``runs`` each (its tasks, whether it pays - a model, or a paid
    judge): by task count, rounded down to a millionth so the shares never pass ``cap``; None for a run that pays
    nothing, 0.0 for a share too small to hold."""
    total = sum(n for n, pays in runs if pays)
    return [math.floor(cap * n / total * 1e6) / 1e6 if pays else None for n, pays in runs]


def pin(bench: dict, other: Optional[dict] = None) -> str:
    """The sha256 of what a run resolves its benchmark and its participant to: each definition whole at its
    version - commit, judge, user simulator, options and limits included - so a run that would resolve another
    is told from the one reviewed (``run --suite``). ``other``: the agent or Module, None for a check or the
    benchmark's own procedure, which are the benchmark's."""
    whole = lambda d: {k: v for k, v in d.items() if not k.startswith("_") or k == "_version"} if d else None
    doc = {"benchmark": whole(bench), "other": whole(other)}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()).hexdigest()


def mark(s: dict, digest_: str, pinned: str) -> str:
    """A run's suite mark, as its command carries it (``run --suite``): KEY@VERSION:DIGEST:HASH:PIN."""
    return f"{s['key']}@{s['version']}:{digest_}:{s['hash']}:{pinned}"


def marked(text: str) -> Optional[dict]:
    """``mark`` read back: {key, version, digest, hash, pin}, None when it is not one."""
    ref, *rest = str(text or "").split(":")
    key, _, version = ref.partition("@")
    if not (key and version and len(rest) == 3 and all(len(x) == 64 and not set(x) - set("0123456789abcdef") for x in rest)):
        return None
    return {"key": key, "version": version, "digest": rest[0], "hash": rest[1], "pin": rest[2]}


def recorded(value) -> Optional[List[dict]]:
    """A record of the members unsupported for a run's agent (``unsupported`` in its suite block), as a job keeps
    it: [{member, why}] by member, [] for none; None when it is no list of members."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(x, dict) and isinstance(x.get("member"), str) and x["member"] for x in value):
        return None
    return sorted(({"member": x["member"], "why": str(x.get("why") or "")} for x in value), key=lambda x: x["member"])


def digest(s: dict, runs: List[dict], unsupported: Optional[List[dict]] = None) -> str:
    """The sha256 of what one launch of the suite was reviewed to run (its manifest): the suite's key, version and
    hash, and each run - its member, its units, its recipe (the name left out) and what its benchmark and
    participant resolve to (``pin``) - and the members unsupported for an agent, when there are some, whatever
    their order in the suite's file."""
    unsupported = sorted(unsupported or (), key=lambda x: (x["who"], x["member"]))
    doc = {"key": s["key"], "version": s["version"], "hash": s["hash"], **({"unsupported": unsupported} if unsupported else {}),
           "runs": [{"member": r["member"], "units": r["units"], "pin": r["pin"],
                     "recipe": {k: v for k, v in r["recipe"].items() if k not in ("name", "suite")}} for r in runs]}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
