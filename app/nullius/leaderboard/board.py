"""One workspace's Leaderboard: its rows, each axis over its labelled tasks (``projection``), ranks and the selection.

One input contract, for the page, the command, the API and the MCP tool. ``rows``: the keys of the rows compared
on shared tasks; None is every row with an evaluated task, and an unknown key is refused. ``tasks``: the view asked,
``shared`` or ``every``; a row holds both. The selection: ``hide_axes``, ``show_axes`` for those hidden unless asked
(``labels.HIDDEN``), ``hide_versions`` as ``benchmark@version``, ``hide_runs``. A hidden run or version is left out
before anything is scored, so another run may count; a hidden axis leaves Overall. ``unchecked``: ``labels.UNCHECKED``.

A row is ranked in the shared view alone, by its family's Overall Resolved: asked for ``every``, no row has a rank.
Runs set aside are said once per benchmark
version.
"""
from __future__ import annotations

import hashlib
import json
from math import isfinite
from nullius.standard.contract import definitions

from . import labels as labelling, projection, weights

TASKS = ("shared", "every")


def row_identity(job):
    identity = job.identity
    # a run names its agent as the user chose it: "codex", or "codex@2.2.2" for a version of it
    agent, version = definitions.split(identity.get("agent", job.agent_name))
    # which tasks, how many at a time, the whole run's spending cap and retries after an infrastructure
    # failure change coverage, never how a task is done
    limits = {k: v for k, v in identity.get("limits", {}).items()
              if k not in ("repeat", "n_tasks", "task_names", "sample", "seed", "concurrency", "max_usd", "retries")}
    return {"agent": agent, "version": version or identity.get("agent_version", job.agent_version),
            "model": identity.get("model", job.model_name), "effort": job.reasoning_effort,
            "provider": identity.get("provider"), "options": identity.get("agent_options"),
            "backend": identity.get("backend") or job.launch.get("environment"), "limits": limits}


def key_for(identity):
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _metrics(trials):
    """Time and cost per attempt over these trials, each with how many recorded it; steps and calls are read later."""
    out = {name: {"value": None, "count": 0} for name in ("time", "cost", "steps", "calls")}
    for metric, field in (("time", "dur_agent"), ("cost", "cost_usd")):
        values = [v for v in (getattr(t, field) for t in trials) if v is not None and isfinite(v) and v >= 0]
        mean = sum(values) / len(values) if values else None
        out[metric] = {"value": mean if mean is None or isfinite(mean) else None, "count": len(values)}
    return out


def _pass3(estimate, name):
    """pass^3 as a row or an axis shows it, ``[{name, value, n}]``: over all the tasks when they recorded three attempts
    (``name`` ""), else each benchmark version that did, apart; none is too few attempts."""
    reads = lambda e: bool(e) and 3 in e["hat"]
    if reads(estimate["all"]):
        return [{"name": "", "value": estimate["all"]["hat"][3], "n": estimate["all"]["units"]}]
    return [{"name": name(b["benchmark"], b["version"]), "value": b["pass_k"]["hat"][3], "n": b["pass_k"]["units"]}
            for b in estimate["benchmarks"] if reads(b["pass_k"])]


def build(jobs, agents, benchmarks, labels, *, rows=None, tasks="shared", hide_axes=(), show_axes=(), hide_versions=(),
          hide_runs=(), unchecked="omit", listings=None, workspace_open=True, metric_sources=None):
    """Pure board projection. Inputs belong to a single workspace and profile."""
    if tasks not in TASKS:
        raise ValueError(f"tasks: {' or '.join(TASKS)}")
    unknown = [a for a in (*hide_axes, *show_axes) if a not in labelling.AXES]
    if unknown:
        raise ValueError(f"unknown axis {unknown[0]}")
    shown = [a for a in labelling.AXES if a not in hide_axes and (a not in labelling.HIDDEN or a in show_axes)]
    agents = [a for a in agents if not a.get("example") and a["key"] not in ("nop", "oracle")]
    agents_by = {a["key"]: a for a in agents}
    grouped, identities = {}, {}
    for job in jobs:
        identity = row_identity(job)
        if not projection.eligible(job) or identity["agent"] not in agents_by:
            continue
        key = key_for(identity)
        grouped.setdefault(key, []).append(job)
        identities[key] = identity
    measured_agents = {identity["agent"] for identity in identities.values()}
    for agent in agents:
        if agent.get("_version", "") != agent.get("_default", agent.get("_version", "")):
            continue
        if agent["key"] in measured_agents:
            continue
        identity = {"agent": agent["key"], "version": agent.get("_version", ""), "catalogue_only": True}
        key = key_for(identity)
        grouped[key], identities[key] = [], identity
    at = lambda j: (j.identity.get("benchmark") or "", j.identity.get("benchmark_version") or "")
    kept = lambda j: j.job_id not in hide_runs and "@".join(at(j)) not in hide_versions
    trials = {}
    got = projection.project({key: [j for j in runs if kept(j)] for key, runs in grouped.items()}, benchmarks, labels,
                             cohort=rows, axes=shown, unchecked=unchecked, listings=listings, trials=trials)
    names = {(b["key"], definitions.version_identity(b)): (b["label"], definitions.version_label(b)) for b in benchmarks}

    def name(benchmark, version):
        # a reader names a version by its release or short commit, never the whole pin
        label, said = names.get((benchmark, version), (benchmark, ""))
        return " ".join(filter(None, (label, said or version[:7])))

    out, aside = [], {}
    for key, runs in grouped.items():
        identity, projected = identities[key], got["rows"][key]
        agent = agents_by[identity["agent"]]
        matching = next((a for a in agents if a["key"] == identity["agent"] and a.get("_version", "") == identity["version"]), None)
        row = {"key": key, "agent": identity["agent"], "name": agent["label"], "company": agent.get("company", ""),
               "version": identity["version"], "version_label": definitions.version_label(matching) if matching else identity["version"],
               "identity": identity, "has_runs": bool(runs), "runs": projected["runs"], "evaluated": projected["evaluated"], "rank": {},
               # a run set aside is said once for its benchmark version, below
               "warnings": [w for w in projected["warnings"] if ": set aside, " not in w],
               "coverage": projected["coverage"], "shared": projected["shared"], "every": projected["every"]}
        for view in TASKS:
            if row[view]:
                row[view]["metrics"] = {family: _metrics(ts) for family, ts in trials[key][view].items()}
                row[view]["pass3"] = _pass3(row[view]["pass_k"], name)
                row[view]["evidence"]["pass3"] = {a: _pass3(e, name) for a, e in row[view]["evidence"]["pass_k"].items()}
        if metric_sources is not None:
            metric_sources[key] = {view: {family: tuple(dict.fromkeys(t.trajectory_path for t in ts)) for family, ts in families.items()}
                                   for view, families in trials[key].items() if row[view]}
        for j in runs:
            if kept(j) and all(at(j)) and j.job_id not in projected["runs"]:
                aside.setdefault(at(j), []).append(j.job_id)
        out.append(row)
    for family in labelling.FAMILIES:
        # the every-task view is never ranked: its rows come evaluated first, then by name
        ranks = weights.competition([r for r in out if r["shared"]], lambda r: r["shared"]["overall"][family]["resolved"]) if tasks == "shared" else {}
        for row in out:
            row["rank"][family] = ranks.get(row["key"])
    out.sort(key=lambda r: (r["rank"]["capabilities"] is None, r["rank"]["capabilities"] or 0, not r["evaluated"], r["name"], r["key"]))
    compared = next((r["shared"] for r in out if r["shared"]), None)
    recorded = sorted({(at(j), j.job_id, key, j.dataset) for key, runs in grouped.items() for j in runs if all(at(j))})
    counted = {id for r in out for id in r["runs"]}
    return {"rows": out, "tasks": tasks, "unchecked": got["unchecked"], "cohort": got["cohort"],
            "axes": shown, "hidden": [a for a in labelling.AXES if a not in shown],
            **{family: [a for a in axes if a in shown] for family, axes in labelling.FAMILIES.items()},
            "n": got["n"], "n_overall": {family: compared["overall"][family]["n"] if compared else 0 for family in labelling.FAMILIES},
            "warnings": got["warnings"] + [f"{name(*version)}: {len(ids)} {'run' if len(ids) == 1 else 'runs'} set aside. Hide a run to count another."
                                           for version, ids in sorted(aside.items())],
            "set_aside": [{"benchmark": b, "version": v, "runs": sorted(ids)} for (b, v), ids in sorted(aside.items())],
            "versions": [{"id": "@".join(version), "name": name(*version), "hidden": "@".join(version) in hide_versions}
                         for version in sorted({version for version, *_ in recorded})],
            "runs": [{"id": id, "row": key, "benchmark": name(*version), "version": "@".join(version), "dataset": dataset,
                      "hidden": id in hide_runs, "counts": id in counted} for version, id, key, dataset in recorded],
            "selected": out[0]["key"] if out else None,
            "empty": "No workspace open" if not workspace_open else "No scored runs in this workspace" if not any(r["has_runs"] for r in out)
                     else "" if any(r["every"]["overall"][family]["n"] for r in out for family in labelling.FAMILIES) else "No labelled task in the runs shown"}
