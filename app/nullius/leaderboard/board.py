"""One workspace's Leaderboard: its rows, each axis over its labelled tasks (``projection``), ranks and the selection.

One input contract, for the page, the command, the API and the MCP tool. ``rows``: the keys of the rows compared
on shared tasks; None is every row with an evaluated task, and an unknown key is refused. ``tasks``: the view asked,
``shared`` or ``every``; a row holds both. The selection: ``hide_axes``, ``show_axes`` for those hidden unless asked
(``labels.HIDDEN``), ``hide_versions`` as ``benchmark@version``, ``hide_runs``. A hidden run or version is left out
before anything is scored, so another run may count; a hidden axis leaves Overall. ``unchecked``: ``labels.UNCHECKED``.
``about``: each shown axis's definition.

``suite``: one version of a suite (``runner.suites``). The board is then that suite's: only the runs that record
it at its hash, only its tasks, and only the rows that ran it; every other rule is the board's own. A run that
records the version with another list is left out and said. There alone, an agent is one row whatever backend each
member's run got, and each row holds ``suite``: its rates over the suite's every task, those of its versions not
hidden, the members its runs record as unsupported for it (``unsupported``) and the tasks it did not measure counted
as misses, beside its ``adjusted`` rates over the tasks it fits (``projection``). Its Suite Resolved ranks the rows
in either view (``rank``, and ``suite.rank``) and orders them; the axes and Overall compare as anywhere, Overall's
rank kept as ``suite.shared_rank``.

A row is ranked in the shared view alone, by its family's Overall Resolved: asked for ``every``, no row has a rank.
Runs set aside are said once per benchmark
version.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from math import isfinite
from nullius.standard.contract import definitions
from nullius.standard.runner import suites

from . import labels as labelling, projection, weighting, weights

TASKS = ("shared", "every")


def _pinned(suite, benchmarks) -> dict:
    """The suite's members by id: (benchmark, version, dataset), the member's pin read as the version identity its
    definition in ``benchmarks`` records, and its units."""
    def at(m):
        b = suites.bench_of(benchmarks, m)
        return (m["benchmark"], definitions.version_identity(b) if b else m["version"], m["dataset"])
    return {m["id"]: (at(m), m["units"]) for m in suite["members"]}


def _members(job, members) -> list:
    """The members a run of the suite names that are its own: its benchmark, version and dataset are theirs."""
    named = job.suite.get("members")
    at = (job.identity.get("benchmark"), job.identity.get("benchmark_version"), job.dataset)
    return [m for m in named if isinstance(m, str) and m in members and members[m][0] == at] if isinstance(named, list) else []


def scoped(jobs, suite, benchmarks=()) -> tuple[list, int]:
    """The runs that record ``suite`` at its hash, each with its trials on the suite's tasks alone, and how many
    record the version with another list. A trial counts when its run's benchmark, version and dataset are those of
    a member the run names (``_members``)."""
    members = _pinned(suite, benchmarks)
    of = [j for j in jobs if (j.suite.get("key"), j.suite.get("version")) == (suite["key"], suite["version"])]
    same = [j for j in of if j.suite.get("hash") == suite["hash"]]
    out = []
    for j in same:
        units = {u for m in _members(j, members) for u in members[m][1]}
        out.append(replace(j, trials=[t for t in j.trials if t.unit in units]))
    return out, len(of) - len(same)


def unsupported(suite, benchmarks, rows) -> dict:
    """By row, the tasks (benchmark, version, dataset, unit) of the suite's members its runs record as unsupported
    for its agent (``Job.suite``); a member one of its runs has (``_members``) is not, whatever a record says."""
    members = _pinned(suite, benchmarks)
    out = {}
    for key, runs in rows.items():
        ran = {m for j in runs for m in _members(j, members)}
        said = [x["member"] for j in runs if isinstance(j.suite.get("unsupported"), list) for x in j.suite["unsupported"]
                if isinstance(x, dict) and isinstance(x.get("member"), str)]
        ids = {(*members[x][0], u) for x in dict.fromkeys(said) if x in members and x not in ran for u in members[x][1]}
        if ids:
            out[key] = ids
    return out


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
            "backend": identity.get("backend") or job.launch.get("environment"), "limits": limits,
            # a judge or user simulator on a provider of its own is another row; a run without one keeps its key
            **({"role_providers": identity["role_providers"]} if identity.get("role_providers") else {})}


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


def _rows(jobs, agents, never_run=True, backend=True):
    """The agents ranked, and each row's runs and identity by its key: a catalogue agent never run is a row too,
    unless ``never_run`` is False. ``backend`` False: the backend of a run is no part of its row (a suite's board)."""
    agents = [a for a in agents if not a.get("example") and a["key"] not in ("nop", "oracle")]
    agents_by = {a["key"]: a for a in agents}
    grouped, identities = {}, {}
    for job in jobs:
        identity = {k: v for k, v in row_identity(job).items() if backend or k != "backend"}
        if not projection.eligible(job) or identity["agent"] not in agents_by:
            continue
        key = key_for(identity)
        grouped.setdefault(key, []).append(job)
        identities[key] = identity
    measured_agents = {identity["agent"] for identity in identities.values()}
    for agent in agents if never_run else ():
        if agent.get("_version", "") != agent.get("_default", agent.get("_version", "")):
            continue
        if agent["key"] in measured_agents:
            continue
        identity = {"agent": agent["key"], "version": agent.get("_version", ""), "catalogue_only": True}
        key = key_for(identity)
        grouped[key], identities[key] = [], identity
    return agents, grouped, identities


def _refuse(grouped, *, rows, tasks, hide_axes, show_axes, unchecked, function):
    if function not in weighting.FUNCTIONS:
        raise ValueError(f"function: {' or '.join(weighting.FUNCTIONS)}")
    if tasks not in TASKS:
        raise ValueError(f"tasks: {' or '.join(TASKS)}")
    unknown = [a for a in (*hide_axes, *show_axes) if a not in labelling.AXES]
    if unknown:
        raise ValueError(f"unknown axis {unknown[0]}")
    if unchecked not in labelling.UNCHECKED:
        raise ValueError(f"unchecked labels: {' or '.join(labelling.UNCHECKED)}")
    unknown = [k for k in rows or () if k not in grouped]
    if unknown:
        raise ValueError(f"unknown row {unknown[0]}")


def check(jobs, agents, *, rows=None, tasks="shared", hide_axes=(), show_axes=(), unchecked="omit", function="counts", suite=None, benchmarks=(), **_):
    """What ``build`` refuses, scoring nothing: an unknown function, view, axis, mode or row."""
    _refuse(_rows(scoped(jobs, suite, benchmarks)[0] if suite else jobs, agents, not suite, not suite)[1] if rows else {}, rows=rows, tasks=tasks, hide_axes=hide_axes, show_axes=show_axes, unchecked=unchecked, function=function)


def build(jobs, agents, benchmarks, labels, *, rows=None, tasks="shared", hide_axes=(), show_axes=(), hide_versions=(),
          hide_runs=(), unchecked="omit", listings=None, workspace_open=True, metric_sources=None, function="counts", saved=None, vector=None,
          suite=None):
    """Pure board projection. Inputs belong to a single workspace and profile. ``function``: the scoring function
    (``weighting.FUNCTIONS``), over ``saved``, the matrix, or ``vector``:
    Overall, and so the ranks, follow it."""
    jobs, other = scoped(jobs, suite, benchmarks) if suite else (jobs, 0)
    agents, grouped, identities = _rows(jobs, agents, not suite, not suite)
    _refuse(grouped, rows=rows, tasks=tasks, hide_axes=hide_axes, show_axes=show_axes, unchecked=unchecked, function=function)
    shown = [a for a in labelling.AXES if a not in hide_axes and (a not in labelling.HIDDEN or a in show_axes)]
    agents_by = {a["key"]: a for a in agents}
    at = lambda j: (j.identity.get("benchmark") or "", j.identity.get("benchmark_version") or "")
    kept = lambda j: j.job_id not in hide_runs and "@".join(at(j)) not in hide_versions
    trials = {}
    shown_runs = {key: [j for j in runs if kept(j)] for key, runs in grouped.items()}
    # what a run records unsupported holds whatever version is hidden: a hidden run alone leaves it out; each task
    # is then shown by its own version
    apart = unsupported(suite, benchmarks, {key: [j for j in runs if j.job_id not in hide_runs] for key, runs in grouped.items()}) if suite else {}
    shown_version = lambda t: "@".join(t[:2]) not in hide_versions
    pinned = _pinned(suite, benchmarks) if suite else {}
    every = [(*at, u) for at, units in pinned.values() for u in units if shown_version(at)] if suite else None
    got = projection.project(shown_runs, benchmarks, labels, suite=every,
                             unsupported={key: [t for t in ids if shown_version(t)] for key, ids in apart.items()},
                             cohort=rows, axes=shown, unchecked=unchecked, listings=listings, trials=trials,
                             weights=(saved or {}) if function == "matrix" else None,
                             vector=(vector or {}) if function == "vector" else None)
    names = {(b["key"], definitions.version_identity(b)): (b["label"], definitions.version_label(b)) for b in benchmarks}

    def name(benchmark, version):
        # a reader names a version by its release or short commit, never the whole pin
        label, said = names.get((benchmark, version), (benchmark, ""))
        return " ".join(filter(None, (label, said or version[:7])))

    # the matrix: a cell only where the view's tasks give the benchmark the axis; the vector: a weight per shown axis
    saved, vector, held, labels_of = saved or {}, vector or {}, got["held"][tasks], {b["key"]: b["label"] for b in benchmarks}
    cells = sorted(({"key": b, "name": labels_of.get(b, b), "cells": {a: {"weight": saved.get(b, {}).get(a, 1)} for a in shown if b in held[a]}}
                    for b in {b for own in held.values() for b in own}), key=lambda b: (b["name"], b["key"]))
    shown_by = {family: [a for a in names if a in shown] for family, names in labelling.FAMILIES.items()}
    matrix = {"name": weighting.FUNCTIONS[function], "note": weighting.NOTES[function],
              "axes": shown, "benchmarks": cells, "vector": {a: vector.get(a, 1) for a in shown},
              # weights that sum to 0 have no share to give: the matrix's axis, the vector's Overall, is not
              # scored, and Normalize leaves it
              "zero": [a for a in shown if held[a] and not any(b["cells"][a]["weight"] for b in cells if a in b["cells"])] if function == "matrix"
                      else [f"{family.capitalize()} overall" for family, names in shown_by.items() if any(held[a] for a in names) and not any(vector.get(a, 1) for a in names if held[a])] if function == "vector" else [],
              "unused": [{"benchmark": b, "name": labels_of.get(b, b), "axis": a, "weight": own[a]}
                         for b, own in sorted(saved.items()) for a in shown if a in own and b not in held[a]]}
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
               "coverage": projected["coverage"], "shared": projected["shared"], "every": projected["every"],
               "suite": projected["suite"] and dict(projected["suite"], benchmarks=[dict(b, name=name(b["benchmark"], b["version"]))
                                                                                     for b in projected["suite"]["benchmarks"]])}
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
    # a suite's board leads with the Suite line: every row over one denominator, so ranked in either view. Its rank
    # is the row's (the table's, the command's); Overall's is kept apart as the Shared Overall rank
    ranks = weights.competition([r for r in out if r["suite"]], lambda r: r["suite"]["resolved"]) if suite else {}
    for row in out:
        if row["suite"]:
            row["suite"].update(rank=ranks.get(row["key"]), shared_rank=row["rank"])
            row["rank"] = dict.fromkeys(labelling.FAMILIES, ranks.get(row["key"]))
    out.sort(key=lambda r: (r["rank"]["capabilities"] is None, r["rank"]["capabilities"] or 0, not r["evaluated"], r["name"], r["key"]))
    compared = next((r["shared"] for r in out if r["shared"]), None)
    recorded = sorted({(at(j), j.job_id, key, j.dataset) for key, runs in grouped.items() for j in runs if all(at(j))})
    counted = {id for r in out for id in r["runs"]}
    ref = f"{suite['key']}@{suite['version']}" if suite else ""
    # what the rank and Overall show, named alike by the table's heads and the command's lines
    heads = {"rank": "Suite rank" if suite else "#", "overall": "Shared Overall" if suite and tasks == "shared" else "Overall",
             "lead": "Suite score" if suite else "Overall"}
    return {"rows": out, "tasks": tasks, "suite": ref, "heads": heads, "unchecked": got["unchecked"], "cohort": got["cohort"],
            "axes": shown, "hidden": [a for a in labelling.AXES if a not in shown], "function": function, "weights": matrix,
            "about": {a: {"definition": labelling.DEFINITIONS[a]} for a in shown},
            **shown_by,
            "n": got["n"], "n_overall": {family: compared["overall"][family]["n"] if compared else 0 for family in labelling.FAMILIES},
            "warnings": got["warnings"] + [f"{other} {'run records' if other == 1 else 'runs record'} {ref} with another task list: left out."] * bool(other)
                        + [f"{name(*version)}: {len(ids)} {'run' if len(ids) == 1 else 'runs'} set aside. Hide a run to count another."
                                           for version, ids in sorted(aside.items())],
            "set_aside": [{"benchmark": b, "version": v, "runs": sorted(ids)} for (b, v), ids in sorted(aside.items())],
            "versions": [{"id": "@".join(version), "name": name(*version), "hidden": "@".join(version) in hide_versions}
                         # each version the suite pins is one of its board, whether or not a row ran it
                         for version in sorted({version for version, *_ in recorded} | {at[:2] for at, _ in pinned.values()})],
            "runs": [{"id": id, "row": key, "benchmark": name(*version), "version": "@".join(version), "dataset": dataset,
                      "hidden": id in hide_runs, "counts": id in counted} for version, id, key, dataset in recorded],
            "selected": out[0]["key"] if out else None,
            "empty": "No workspace open" if not workspace_open else f"No scored runs{' of ' + ref if ref else ''} in this workspace" if not any(r["has_runs"] for r in out)
                     else "" if any(r["every"]["overall"][family]["n"] for r in out for family in labelling.FAMILIES) else "No labelled task in the runs shown"}
