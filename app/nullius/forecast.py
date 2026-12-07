"""A run's cost and time before it starts, from the trials of the runs before it: what Review and
``standard run`` say, computed here once.

Tokens a task takes are the benchmark's and the agent's; a token's price is the model's. So each task
is forecast from this agent's past trials of it, in the same dataset, best first:

1. with the same model, by the name the run sends: their recorded cost, the tries a retry replaced included;
2. with another model: their tokens, at the chosen model's rates (``nullius.prices``).

A task with no trial of its own counts at the agent's mean task in that dataset, else on the benchmark.
Another agent's trials are never used: an agent that never ran the benchmark has no forecast. An
infrastructure failure says nothing of its task and is left out. A model with no price forecasts time alone.

What a trial records is its agent's calls: a judge's and a simulated user's are not in it, and a trial
does not say what its prompts wrote to a cache nor how large each prompt was, so step 2 prices cache
writes as input and leaves out the rates of a prompt past a size.

Time: each task's mean duration, times attempts, over the tasks at a time and the machines, never less
than the longest task. Several jobs of one run go one after the other: their times add.
"""
from __future__ import annotations

import json
import math
import os
from typing import Dict, Iterable, List, Optional, Tuple


def past(jobs: Iterable, benchmark: str, agent: str) -> List[Tuple[str, object]]:
    """(dataset, trial) of every trial ``agent`` ran of ``benchmark`` in a standard job, an infrastructure
    failure and a trial with no unit left out. ``agent``: who ran, as a job names it (``job.agent_name``)."""
    return [(j.dataset, t) for j in jobs
            if j.standard and j.identity.get("benchmark") == benchmark and j.agent_name == agent
            for t in j.trials if t.unit is not None and not t.is_infra]


def from_folder(root: str, benchmark: str, agent: str) -> List[Tuple[str, object]]:
    """``past`` over the jobs in folder ``root``: a job of another benchmark is not read past its
    ``config.json``, and one that does not read is left out."""
    from nullius.runs import parse
    out = []
    for d in parse.find_job_dirs([root]):
        try:
            with open(os.path.join(d, "config.json"), encoding="utf-8") as f:
                std = json.load(f).get("standard")
            if not isinstance(std, dict) or std.get("benchmark") != benchmark:
                continue
            out += past([parse.parse_job(d)], benchmark, agent)
        except Exception:            # a job folder half written, or by hand: no forecast is worth a failed run
            continue
    return out


def _number(v) -> Optional[float]:
    """``v`` as an amount: a number, finite and not below zero; else None."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return None
    try:
        v = float(v)
    except OverflowError:            # an integer past any float
        return None
    return v if math.isfinite(v) and v >= 0 else None


def _usd(t, model: str, row: Optional[dict]) -> Optional[float]:
    """What ``t`` would cost with ``model``: what it cost when it ran with that model, the tries a retry
    replaced included; else its tokens at the model's rates (input less what a cache served, the cached,
    the output). None without either."""
    cost = _number(t.cost_usd)
    if t.model_name == model and cost is not None:
        return cost + (_number(getattr(t, "retried_cost_usd", None)) or 0.0)
    tokens = [_number(x) for x in (t.n_input_tokens, t.n_cache_tokens, t.n_output_tokens)]
    if not row or tokens[0] is None or tokens[2] is None:
        return None
    cached = min(tokens[1] or 0.0, tokens[0])
    return ((tokens[0] - cached) * row["input"] + cached * row.get("cached", row["input"]) + tokens[2] * row["output"]) / 1e6


def _mean(xs: list) -> Optional[float]:
    return sum(xs) / len(xs) if xs else None


def _task(trials: list, model: str, row: Optional[dict]) -> Tuple[Optional[float], Optional[float], bool]:
    """One task's (usd, seconds, other) from its own trials: the same model's when it has any. A trial
    with no cost leaves the others' mean; other: they are another model's."""
    use = [t for t in trials if t.model_name == model] or trials
    usd = [u for u in (_usd(t, model, row) for t in use) if u is not None]
    secs = [s for s in (_number(t.dur_total) for t in use) if s]
    return _mean(usd), _mean(secs), any(t.model_name != model for t in use)


def forecast(trials: List[Tuple[str, object]], *, model: str, row: Optional[dict], dataset: str,
             units: Optional[Iterable[str]] = None, count: Optional[int] = None, whole: bool = False,
             attempts: int = 1, concurrency: Optional[int] = 1, machines: int = 1) -> Optional[dict]:
    """One job's forecast: {tasks, own, guessed, attempts, usd, seconds, other}; None without history.
    ``other``: some of it is from another model's trials.

    ``trials``: ``past``. ``model``: the name the run sends; ``row``: its price (``prices.table``), None for
    none. The tasks of ``dataset``: ``units``, their ids; else ``count`` of them, the dataset's whole when
    ``whole`` (its tasks with a trial count as their own), else unknown ones, each at the mean.
    ``concurrency`` None: not known, so no time. ``usd`` is None when a task has no cost and no mean
    gives it one; ``seconds`` None unless some trial recorded a duration."""
    if not trials:
        return None
    by_task: Dict[Tuple[str, str], list] = {}
    for ds, t in trials:
        by_task.setdefault((ds, t.unit), []).append(t)
    each = {k: _task(ts, model, row) for k, ts in by_task.items()}
    mine = {u: v for (ds, u), v in each.items() if ds == dataset}
    if units is not None:
        units = list(dict.fromkeys(units))
        own, n = [u for u in units if u in mine], len(units)
    elif whole:
        n = count or 0
        own = list(mine)[:n]
    else:
        own, n = [], count or 0
    if not n:
        return None
    guessed = n - len(own)
    pool = list(mine.values()) or list(each.values())          # the dataset's tasks, else the benchmark's
    mean_usd = _mean([v[0] for v in pool if v[0] is not None])
    mean_s = _mean([v[1] for v in pool if v[1] is not None])
    usd = [mine[u][0] if mine[u][0] is not None else mean_usd for u in own] + [mean_usd] * guessed
    secs = [mine[u][1] if mine[u][1] is not None else mean_s for u in own] + [mean_s] * guessed
    attempts = max(1, attempts)
    total_s = None if None in secs or not concurrency else max(sum(secs) * attempts / (concurrency * max(1, machines)), max(secs))
    return {"tasks": n, "own": len(own), "guessed": guessed, "attempts": attempts,
            "usd": None if None in usd else sum(usd) * attempts, "seconds": total_s,
            "other": any(mine[u][2] for u in own) or bool(guessed) and any(v[2] for v in pool)}


def add(parts: Iterable[Optional[dict]]) -> Optional[dict]:
    """Several jobs' forecasts as one run's, the jobs one after the other: None when one has none."""
    parts = list(parts)
    if not parts or None in parts:
        return None
    usd = [p["usd"] for p in parts]
    secs = [p["seconds"] for p in parts]
    return {"tasks": sum(p["tasks"] for p in parts), "own": sum(p["own"] for p in parts),
            "guessed": sum(p["guessed"] for p in parts), "attempts": max(p["attempts"] for p in parts),
            "usd": None if None in usd else sum(usd), "seconds": None if None in secs else sum(secs),
            "other": any(p["other"] for p in parts)}


def _money(v: float) -> str:
    return "under $0.01" if v < 0.005 else f"${v:,.2f}"


def _time(s: float) -> str:
    m = round(s / 60)
    return "under 1 min" if m < 1 else f"{m} min" if m < 60 else f"{m // 60} h" + (f" {m % 60} min" if m % 60 else "")


def said(f: Optional[dict], noun: str = "task", nouns: str = "tasks", agent_only: bool = False) -> Tuple[str, str]:
    """(the forecast, its basis) as Review and the command say them; ("", "") for none, or for one with
    neither a cost nor a time. ``agent_only``: the run also calls a judge or a simulated user, whose
    calls the cost leaves out."""
    if not f or f["usd"] is None and f["seconds"] is None:
        return "", ""
    what = " and ".join(x for x in (_money(f["usd"]) if f["usd"] is not None else "",
                                    _time(f["seconds"]) if f["seconds"] is not None else "") if x)
    n = f"{f['tasks']} {noun if f['tasks'] == 1 else nouns}" + (f" × {f['attempts']} attempts" if f["attempts"] > 1 else "")
    basis = [", ".join(x for x in (f"{f['own']} from their own history" if f["own"] else "",
                                   f"{f['guessed']} at this agent's average" if f["guessed"] else "") if x)]
    if f["other"]:
        basis.append("other models' runs" + (" at this model's prices" if f["usd"] is not None else ""))
    if f["usd"] is not None and agent_only:
        basis.append("the agent's calls only")
    return f"about {what} for {n}", " · ".join(basis)
