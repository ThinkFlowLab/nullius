"""Shard jobs of one launch put back together as one job.

A launch run over several machines (``shard``) leaves one job per shard. The
pages would read each as a run of its own, so ``cli merge`` makes the one
job a reader expects: every shard's trials in it, under the names they had
(a trial's tag is its unit's place in the whole dataset, so shards never
share one), its ``result.json`` recomputed from them - the trials, the
verdicts, the earliest start and the latest end - and its ``config.json``
the shards' with ``shard`` taken out and ``merged_from`` put in.

What is merged must be one launch: the same launch id, benchmark and
version, dataset, agent or Module and model, the same provider, judge and simulator and their providers,
agent options (``options``), forced limits (``timeouts``, ``max_turns``, ``max_calls``), the same serving providers
pinned for each model (``served_by``), the same reasoning (``reasoning``), the same network tier (``network``), the same ``repeat`` and the same number of shards - else it
is refused, naming what differs, unless ``force``. Trials of one unit in
two shards are always refused, with the units named: one of them would be
counted twice. So are shards whose lists of units (``run.units_file``) hold
different units, or a shard of a list and one of none: the merged job
records one list. The units are compared in any order; a list's name,
comments, line endings and sha256 may differ from shard to shard, and the
merged job records the first shard's list. Shards of different task sets
(``sets``), of different revisions of one, or of a set and none, are refused
as the other differences are, unless ``force``; the merged job keeps the
first shard's set. So are shards that installed different builds of a wheel of the agent's or Module's folder
(``wheels``), or whose benchmark's or participant's definition folder differed (``definitions``; a shard that
recorded none is not compared). Units no shard ran
are not a refusal - a shard may be missing, or stopped early - and are said:
the shards absent, and the units a shard planned and has no trial for. A
trial whose record names another job, benchmark, version, control or agent
than its shard, or a job itself merged despite differences, is refused
unless ``force``. Shards run with different benchmark options keep them each
in ``merged_from``.

Files are hard-linked into the merged job where the file system allows (a
copy where it does not); each trial's ``result.json`` is a copy of its own,
rewritten to name the merged job. The shards are left as they were.
"""
from __future__ import annotations

import json
import os
import shutil
import uuid
from typing import Dict, List, Optional

from nullius import ondisk
from nullius.standard.runner import job
from nullius.standard.contract.names import backend as backend_name


# What every shard of one launch shares, as (what a refusal calls it, where it is in config.json).
SAME = (("launch", ("standard", "launch")), ("benchmark", ("standard", "benchmark")),
        ("benchmark version", ("standard", "benchmark_version")), ("dataset", ("datasets", 0, "name")),
        ("agent or Module", ("standard", "plugged")), ("model", ("agents", 0, "model_name")),
        ("backend", ("standard", "backend")), ("network tier", ("standard", "network")),
        ("serving providers", ("standard", "served_by")), ("reasoning", ("standard", "reasoning")),
        ("number of shards", ("standard", "shard", "of")), ("retries per attempt", ("standard", "retries")),
        ("task set", ("standard", "task_set")), ("provider", ("standard", "provider")),
        ("judge", ("standard", "judge")), ("judge's provider", ("standard", "judge_provider")),
        ("simulator", ("standard", "simulator")), ("simulator's provider", ("standard", "simulator_provider")),
        ("agent options", ("standard", "options")), ("time limits", ("standard", "timeouts")),
        ("most turns", ("standard", "max_turns")), ("most model calls", ("standard", "max_calls")),
        ("repeat", ("standard", "repeat")), ("wheels", ("standard", "wheels")),
        ("definitions", ("standard", "definitions")))


LISTED = 1000
OWN = (("benchmark", ("standard", "benchmark")), ("benchmark version", ("standard", "benchmark_version")),
       ("control", ("standard", "control", "name")), ("agent or Module", ("standard", "plugged")))


class Refused(Exception):
    """The jobs cannot be merged as asked; the message says why."""


def _read(path: str) -> dict:
    if not os.path.isfile(path):                 # a pipe or a device in its place would hold the reader for a writer
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            got = json.load(f)
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _at(d, path):
    for k in path:
        if isinstance(d, dict):
            d = d.get(k)
        elif isinstance(d, list) and isinstance(k, int) and k < len(d):
            d = d[k]
        else:
            return None
    return d


def _same(cfg: dict, path) -> object:
    """What a shard's config says at ``path`` (``SAME``); ``retries`` absent reads as none, ``repeat`` as 1.
    A task set is its name, revision, id and hash: the record's other fields follow from them."""
    got = _at(cfg, path)
    if path == ("standard", "task_set"):
        return (tuple(got.get(k) for k in ("name", "revision", "id", "hash"))
                if isinstance(got, dict) else None)
    return got or 0 if path == ("standard", "retries") else got or 1 if path == ("standard", "repeat") else got


def _shown(cfg: dict, path) -> object:
    got = _same(cfg, path)
    if path == ("standard", "task_set") and got is not None:
        name, revision, identity, digest = got
        return f"{name}@{revision} ({str(identity)[:8]}, {str(digest)[:12]})"
    if path == ("standard", "wheels") and isinstance(got, list):      # as a job's Wheel rows say them
        return ", ".join(f"{str(w.get('path')).rpartition('/')[2]} {str(w.get('sha256'))[:12]}" for w in got if isinstance(w, dict))
    if path == ("standard", "definitions") and isinstance(got, dict):  # each side's folder, by its digest's start
        return ", ".join(f"{side} {str(sha)[:12]}" for side, sha in sorted(got.items()))
    return got


def _listed(cfg: dict) -> Optional[tuple]:
    """The units a shard's list holds (``standard.units_file``), sorted; None for a shard of no list."""
    units = _at(cfg, ("standard", "units_file", "units"))
    return tuple(sorted(str(u) for u in units)) if isinstance(units, list) else None


def _served(shards: List[dict], results: List[dict]) -> Optional[dict]:
    """The merged job's ``served`` (``job.served_total``), made of each shard's whole one - its trials' and its
    benchmark relay's calls, an ``unknown`` kept - else, for a shard that has none, of its trials'. A model the
    shards pinned differently - merged with ``force`` - reads ``unknown``: the merged config keeps the first
    shard's pin, which the others' calls were never held to."""
    parts = []
    for s in shards:
        whole = (s.get("result") or {}).get("served")
        if isinstance(whole, dict):
            parts.append(whole)
        else:
            parts.append(job.served_total([r for r in results if (r.get("standard") or {}).get("shard_job") == s.get("name")]))
    who = job.served_total([{"standard": {"served": p}} for p in parts if p])
    pins = [_at(s["config"], ("standard", "served_by")) or {} for s in shards]
    pins = [p if isinstance(p, dict) else {} for p in pins]
    differ = sorted(m for m in {m for p in pins for m in p} if len({json.dumps(p.get(m)) for p in pins}) > 1)
    if differ:
        who = who or {"calls": {}, "unnamed": 0}
        who["held"] = dict(who.get("held") or {}, **{m: "unknown" for m in differ})
    return who


def _trials(job_dir: str) -> List[str]:
    return sorted(n for n in os.listdir(job_dir)
                  if not n.startswith(".") and os.path.isfile(os.path.join(job_dir, n, "result.json")))


def _tries(job_dir: str, trial: str) -> List[str]:
    """The tries of ``trial`` before its last, kept in the job's ``retried/`` (``run.run_again``): their folders' names."""
    kept = os.path.join(job_dir, "retried")
    if not os.path.isdir(kept):
        return []
    return sorted(n for n in os.listdir(kept) if n.startswith(trial + ".try-") and n[len(trial) + 5:].isdigit()
                  and os.path.isfile(os.path.join(kept, n, "result.json")))


def _link_tree(src: str, dest: str) -> None:
    """``src`` into ``dest``, each file hard-linked (copied across devices), each link a link, never followed."""
    for d, dirs, files in os.walk(src):
        rel = os.path.relpath(d, src)
        os.makedirs(os.path.join(dest, rel), exist_ok=True)
        for f in files + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
            a, b = os.path.join(d, f), os.path.join(dest, rel, f)
            if os.path.islink(a):
                os.symlink(os.readlink(a), b)
                continue
            try:
                os.link(a, b)
            except OSError:
                shutil.copy2(a, b)


def check(job_dirs: List[str], force: bool = False) -> dict:
    """What merging ``job_dirs`` would make, without writing: the shards read,
    the trials by unit, the notes; ``Refused`` when they cannot be merged."""
    if not job_dirs:
        raise Refused("no jobs to merge")
    shards = []
    for d in job_dirs:
        d = os.path.abspath(d.rstrip("/"))
        cfg, res = _read(os.path.join(d, "config.json")), _read(os.path.join(d, "result.json"))
        if isinstance(cfg.get("standard"), dict) and "backend" in cfg["standard"]:
            cfg["standard"]["backend"] = backend_name(cfg["standard"]["backend"])
        if cfg.get("runner") != "standard":
            raise Refused(f"{d}: not a job of the Nullius standard (no config.json naming it)")
        sh = _at(cfg, ("standard", "shard"))
        if not isinstance(sh, dict) and not force:
            raise Refused(f"{d}: not a shard (its config has no standard.shard); --force merges it anyway")
        shards.append({"dir": d, "name": os.path.basename(d), "config": cfg, "result": res, "shard": sh or {}})
    if len({s["dir"] for s in shards}) != len(shards):
        raise Refused("a job is named twice")
    # one unit list even with ``force``
    lists = [_listed(s["config"]) for s in shards]
    if len(set(lists)) > 1:
        odd = sorted({u for got in lists for u in got or ()} - set.intersection(*(set(got or ()) for got in lists)))
        raise Refused("the shards' units files hold different units - "
                      + "; ".join(f"{s['name']} {f'{len(got)} units' if got is not None else 'no list'}" for s, got in zip(shards, lists))
                      + (f"; not in every list: {', '.join(odd[:10])}" + (" and more" if len(odd) > 10 else "") if odd else "")
                      + " (--force does not merge them)")
    differ = []
    for label, path in SAME:
        # a shard from before definitions were recorded is unknown there, not different
        some = [s for s in shards if path != ("standard", "definitions") or isinstance(_same(s["config"], path), dict)]
        seen = {json.dumps(_same(s["config"], path), sort_keys=True) for s in some}      # a mapping by its content
        if len(seen) > 1:
            differ.append(f"{label}: " + ", ".join(f"{s['name']} {_shown(s['config'], path)!r}" for s in some))
    if differ and not force:
        raise Refused("the shards are not of one launch - " + "; ".join(differ) + " (--force merges them anyway)")
    # every trial by its unit: two of one unit are never merged, force or not
    by_unit: Dict[str, List[tuple]] = {}
    names: Dict[str, List[str]] = {}
    foreign = []
    for s in shards:
        s["trials"] = _trials(s["dir"])
        s["results"] = [_read(os.path.join(s["dir"], t, "result.json")) for t in s["trials"]]
        for t, res in zip(s["trials"], s["results"]):
            unit = _at(res, ("standard", "unit")) or t
            by_unit.setdefault(str(unit), []).append((s["name"], t))
            names.setdefault(t, []).append(s["name"])
            wrong = [label for label, path in OWN if _at(res, path) != _at(s["config"], path)]
            if _at(res, ("standard", "job")) != (s["config"].get("job_name") or s["name"]):
                wrong.append("job")
            if wrong:
                foreign.append(f"{s['name']}/{t} names another {', '.join(wrong)} than its job")
    inherited = [f"{s['name']}: {w}" for s in shards for w in _at(s["config"], ("standard", "merged_despite")) or []]
    if inherited:
        if not force:
            raise Refused("a job given was itself merged despite differences - " + "; ".join(inherited[:5])
                          + " (--force merges it anyway, and the merge says so)")
        differ += inherited
    if foreign:
        shown = f"{len(foreign)} trial(s) not of the job they are in: " + "; ".join(foreign[:5]) + (" ..." if len(foreign) > 5 else "")
        if not force:
            raise Refused(shown + " (--force merges them anyway, and the merge says so)")
        differ.append(shown)
    twice = {u: w for u, w in by_unit.items() if len({j for j, _ in w}) > 1}     # a repeat's attempts share their shard
    if twice:
        shown = "; ".join(f"{u} in {', '.join(f'{j}/{t}' for j, t in w)}" for u, w in sorted(twice.items())[:10])
        raise Refused(f"{len(twice)} unit(s) have a trial in more than one shard: {shown}"
                      + (" and more" if len(twice) > 10 else ""))
    clash = {t: w for t, w in names.items() if len(w) > 1}
    if clash:
        raise Refused("trials of the same name in several shards: " + ", ".join(sorted(clash)[:10]))
    notes, missing = [], []
    of = {s["shard"].get("of") for s in shards if s["shard"]}
    totals = {s["shard"].get("units_total") for s in shards if s["shard"]}
    if len(of) == 1:
        n = of.pop()
        have = sorted(s["shard"].get("index") for s in shards if s["shard"])
        if isinstance(n, int) and n <= LISTED:
            absent = [i for i in range(1, n + 1) if i not in have]
            if absent:
                notes.append(f"shard{'s' if len(absent) > 1 else ''} {', '.join(f'{i}/{n}' for i in absent)} not in the merge")
        dup = sorted({i for i in have if have.count(i) > 1})
        if dup:
            notes.append(f"shard{'s' if len(dup) > 1 else ''} {', '.join(f'{i}/{n}' for i in dup)} given more than once (their units differ)")
    for s in shards:
        planned = s["shard"].get("planned")
        if isinstance(planned, list):
            ran = {u for u, w in by_unit.items() if any(j == s["name"] for j, _ in w)}
            left = [u for u in planned if u not in ran]
            if left:
                missing += left
                notes.append(f"{s['name']}: {len(left)} planned unit(s) with no trial: {', '.join(left[:5])}" + (" ..." if len(left) > 5 else ""))
        if s["shard"].get("limit"):
            notes.append(f"{s['name']}: limited to its first {s['shard']['limit']} units")
    total = totals.pop() if len(totals) == 1 else None
    if isinstance(total, int):
        short = total - len(by_unit)
        if short > 0:
            # a shard of a list of units counts the listed ones as its whole (run.units_file)
            listed = any(_at(s["config"], ("standard", "units_file")) or _at(s["config"], ("standard", "task_set")) for s in shards)
            whole = f"{total} listed units" if listed else f"dataset's {total} units"
            notes.append(f"{short} of the {whole} are not in the merge")
    return {"shards": shards, "by_unit": by_unit, "notes": notes, "missing": missing, "units_total": total, "differ": differ}


def _budget(budgets: list) -> Optional[dict]:
    """The shards' spending caps as one (``run.Run.budget``): the caps and what was spent added up, stopped
    when any shard was, their units cut off and not run together; a cap per unit, the same on every shard, is
    kept with the units that reached it. None unless every shard had a cap: a cap over part of a launch is
    not the launch's."""
    number = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
    if not budgets or not all(isinstance(x, dict) for x in budgets):
        return None
    whole = all(number(x.get("max_usd")) for x in budgets)
    each = {x.get("unit_max_usd") for x in budgets}
    each = each.pop() if len(each) == 1 else None
    if not whole and not number(each):
        return None
    spent = [x.get("spent_usd") for x in budgets]
    totals = [x["spent_total_usd"] if number(x.get("spent_total_usd")) else
              x["spent_usd"] + (x.get("unsettled_usd") or 0) if number(x.get("spent_usd")) else None for x in budgets]
    unsettled = round(sum(x.get("unsettled_usd") or 0 for x in budgets), 6)
    return {"max_usd": round(sum(x["max_usd"] for x in budgets), 6) if whole else None,
            "spent_usd": None if any(not isinstance(v, (int, float)) for v in spent) else round(sum(spent), 6),
            **({"spent_total_usd": sum(totals)} if all(number(v) for v in totals)
               and any(number(x.get("spent_total_usd")) for x in budgets) else {}),
            **({"unsettled_usd": unsettled} if unsettled else {}), "stopped": whole and any(x.get("stopped") for x in budgets),
            # how many shards there were and how many stopped: each at its own share, not the launch at the sum
            **({"shards": len(budgets), "shards_stopped": sum(1 for x in budgets if x.get("stopped"))} if whole else {}),
            "cut_off": [u for x in budgets for u in x.get("cut_off") or []],
            "not_run": [u for x in budgets for u in x.get("not_run") or []],
            **({"unit_max_usd": each, "over_unit": [u for x in budgets for u in x.get("over_unit") or []]} if number(each) else {})}


def result_of(shards: list, results: List[dict]) -> dict:
    """The merged job's ``result.json``, but its ``id`` and its ``served`` (``_served``, which ``merge`` adds):
    ``shards`` as ``check`` reads them, ``results`` every trial's record."""
    planned = sum(int(s["result"].get("n_total_trials") or len(s["trials"])) for s in shards)
    starts = [s["result"].get("started_at") for s in shards if s["result"].get("started_at")]
    ends = [s["result"].get("finished_at") for s in shards if s["result"].get("finished_at")]
    errored = sum(1 for r in results if r.get("exception_info"))
    rewards = [(r.get("verifier_result") or {}).get("rewards") or {} for r in results]
    scores = [w["score"] for w in rewards if "score" in w]
    budget = _budget([s["result"].get("budget") for s in shards])
    if budget and all("dir" in s for s in shards):
        # The same accounting as a shard's next run: recovered ledgers, retained bookings and later runs.
        # Re-runs also use result_of for their trial totals, without shard directories.
        from nullius.standard.runner import rerun
        spent, unknown = [], []
        for s in shards:
            why = []
            spent.append(rerun._spent(s["dir"], s["result"], why))
            if why:
                unknown.append(s["name"])
        budget["spent_total_usd"] = sum(spent)
        if unknown:
            budget.update(spent_usd=None, spent_unknown=unknown)
    repeat = max(((s.get("config") or {}).get("standard") or {}).get("repeat") or
                 (s["result"].get("score_summary") or {}).get("attempts") or 1 for s in shards)
    summary = job.score_summary(results, repeat)
    hat = job.pass_hat(results)
    # ISO stamps in UTC sort as their instants
    return {"started_at": min(starts) if starts else None, "finished_at": max(ends) if ends else None,
            "n_total_trials": planned,
            "stats": {"n_completed_trials": len(results) - errored, "n_errored_trials": errored,
                      "n_cancelled_trials": max(0, planned - len(results)), "n_running_trials": 0, "n_pending_trials": 0,
                      "n_retries": job.n_retries(results)},
            "standard": {"passed": sum(1 for w in rewards if w.get("reward") == 1.0),
                         "scored": len(scores), "mean_score": job.mean_score(results)},
            **({"pass_hat_k": hat} if hat else {}), **({"score_summary": summary} if summary else {}),
            **({"budget": budget} if budget else {})}


def merge(job_dirs: List[str], out: str, force: bool = False) -> dict:
    """Merge the shard jobs ``job_dirs`` into the new job ``out``.
    {out, trials, merged_from, notes, missing}."""
    got = check(job_dirs, force)
    out = os.path.abspath(out.rstrip("/"))
    if os.path.exists(out) and os.listdir(out):
        raise Refused(f"{out} exists already and is not empty")
    shards = got["shards"]
    name = os.path.basename(out)
    os.makedirs(out, exist_ok=True)
    results = []
    for s in shards:
        for t in s["trials"]:
            # the trial, and each of its tries before it a retry kept (``retried/``)
            for src, dest in [(os.path.join(s["dir"], t), os.path.join(out, t))] + [
                    (os.path.join(s["dir"], "retried", k), os.path.join(out, "retried", k)) for k in _tries(s["dir"], t)]:
                _link_tree(src, dest)
                # the record is its own copy, naming the merged job and the shard it came from
                res = _read(os.path.join(src, "result.json"))
                std = dict(res.get("standard") or {}, job=name, shard_job=s["name"])
                res["standard"] = std
                ondisk.write_whole(os.path.join(dest, "result.json"), json.dumps(res, indent=1))
            results.append(_read(os.path.join(out, t, "result.json")))
    summary = result_of(shards, results)
    planned = summary["n_total_trials"]
    cfg = json.loads(json.dumps(shards[0]["config"]))
    cfg["job_name"] = name
    std = cfg.setdefault("standard", {})
    std.pop("shard", None)
    own = len({json.dumps(_at(s["config"], ("standard", "benchmark_options")), sort_keys=True) for s in shards}) > 1
    if own:
        std.pop("benchmark_options", None)
    std["uuid"] = str(uuid.uuid4())       # a merge is a job of its own, not shard 0
    std["merged_from"] = [{"job": s["name"], "trials": len(s["trials"]),
                           **({"shard": f"{s['shard'].get('index')}/{s['shard'].get('of')}"} if s["shard"] else {}),
                           **({"benchmark_options": _at(s["config"], ("standard", "benchmark_options")) or {}} if own else {}),
                           **({"merged_from": _at(s["config"], ("standard", "merged_from"))}
                              if _at(s["config"], ("standard", "merged_from")) else {})}
                          for s in shards]
    if got["units_total"] is not None:
        std["units_total"] = got["units_total"]
    if got["differ"]:
        std["merged_despite"] = got["differ"]
    if cfg.get("datasets"):
        cfg["datasets"][0]["n_tasks"] = planned
    # the config first, whole: a reader never sees the merged result without the merge's own uuid
    ondisk.write_whole(os.path.join(out, "config.json"), json.dumps(cfg, indent=2))
    ondisk.write_whole(os.path.join(out, "result.json"),
                       json.dumps({"id": name, **summary, **({"served": who} if (who := _served(shards, results)) else {})}, indent=1))
    return {"out": out, "trials": len(results), "merged_from": [s["name"] for s in shards], "notes": got["notes"],
            "missing": got["missing"]}
