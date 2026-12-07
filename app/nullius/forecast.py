"""A run's cost and time before it starts, from the trials of the runs before it: what Review and
``standard run`` say, computed here once.

Tokens a task takes are the benchmark's and the agent's; a token's price is the model's. So each task
is forecast from this agent's past trials of it on this benchmark, best first:

1. with the same model, by the name the run sends: their recorded cost;
2. with another model: their tokens, at the chosen model's rates (``nullius.prices``).

A task with no trial of its own counts at the agent's mean task on that benchmark. Another agent's
trials are never used: an agent that never ran the benchmark has no forecast. An infrastructure failure
says nothing of its task and is left out. A model with no price forecasts time alone.

Time: each task's mean duration, times attempts, over the tasks at a time and the machines, never less
than the longest task. Several jobs of one run go one after the other: their times add.
"""
from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Tuple


def past(jobs: Iterable, benchmark: str, agent: str) -> List[Tuple[str, object]]:
    """(dataset, trial) of every trial ``agent`` ran of ``benchmark`` in a standard job, an infrastructure
    failure and a trial with no unit left out. ``agent``: who ran, as a job names it (``job.agent_name``)."""
    return [(j.dataset, t) for j in jobs
            if j.standard and j.identity.get("benchmark") == benchmark and j.agent_name == agent
            for t in j.trials if t.unit is not None and not t.is_infra]


def _usd(t, model: str, row: Optional[dict]) -> Optional[float]:
    """What ``t`` would cost with ``model``: its recorded cost when it ran with that model, else its tokens at
    the model's rates (input less what a cache served, the cached, the output). None without either."""
    if t.model_name == model and t.cost_usd is not None:
        return t.cost_usd
    if not row:
        return None
    cached = min(t.n_cache_tokens or 0, t.n_input_tokens or 0)
    return ((t.n_input_tokens - cached) * row["input"] + cached * row.get("cached", row["input"])
            + (t.n_output_tokens or 0) * row["output"]) / 1e6


def _mean(xs: list) -> Optional[float]:
    return sum(xs) / len(xs) if xs else None


def _task(trials: list, model: str, row: Optional[dict]) -> Tuple[Optional[float], Optional[float], bool]:
    """One task's (usd, seconds, repriced) from its own trials: the same model's when it has any."""
    same = [t for t in trials if t.model_name == model]
    use = same or trials
    usd = [_usd(t, model, row) for t in use]
    return (None if None in usd else _mean(usd), _mean([t.dur_total for t in use if t.dur_total]),
            any(t.model_name != model or t.cost_usd is None for t in use))


def forecast(trials: List[Tuple[str, object]], *, model: str, row: Optional[dict], dataset: str,
             units: Optional[Iterable[str]] = None, count: Optional[int] = None, whole: bool = False,
             attempts: int = 1, concurrency: int = 1, machines: int = 1) -> Optional[dict]:
    """One job's forecast: {tasks, own, guessed, attempts, usd, seconds, repriced}; None without history.

    ``trials``: ``past``. ``model``: the name the run sends; ``row``: its price (``prices.table``), None for
    none. The tasks: ``units``, their ids; else ``count`` of them, which are ``dataset``'s whole when
    ``whole`` (its tasks with a trial count as their own), else unknown ones, each at the mean.
    ``usd`` is None unless every task has one; ``seconds`` None unless some trial recorded a duration."""
    if not trials:
        return None
    by_unit: Dict[str, list] = {}
    for _, t in trials:
        by_unit.setdefault(t.unit, []).append(t)
    each = {u: _task(ts, model, row) for u, ts in by_unit.items()}
    if units is not None:
        units = list(dict.fromkeys(units))
        own, n = [u for u in units if u in each], len(units)
    elif whole:
        seen = list(dict.fromkeys(t.unit for ds, t in trials if ds == dataset))
        n = count if count is not None else 0
        own = seen[:n]
    else:
        own, n = [], count or 0
    if not n:
        return None
    guessed = n - len(own)
    mean_usd = _mean([v[0] for v in each.values() if v[0] is not None])
    mean_s = _mean([v[1] for v in each.values() if v[1] is not None])
    usd = [each[u][0] for u in own] + [mean_usd] * guessed
    secs = [each[u][1] if each[u][1] is not None else mean_s for u in own] + [mean_s] * guessed
    attempts, at_once = max(1, attempts), max(1, concurrency) * max(1, machines)
    total_s = None if None in secs else max(sum(secs) * attempts / at_once, max(secs))
    return {"tasks": n, "own": len(own), "guessed": guessed, "attempts": attempts,
            "usd": None if None in usd else sum(usd) * attempts, "seconds": total_s,
            "repriced": any(each[u][2] for u in own) or bool(guessed and any(v[2] for v in each.values() if v[0] is not None))}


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
            "repriced": any(p["repriced"] for p in parts)}


def _money(v: float) -> str:
    return f"${v:,.2f}" if v >= 1 else f"${float(f'{v:.2g}'):g}"


def _time(s: float) -> str:
    m = max(1, round(s / 60))
    return f"{m} min" if m < 60 else f"{m // 60} h" + (f" {m % 60} min" if m % 60 else "")


def said(f: Optional[dict], noun: str = "task", nouns: str = "tasks") -> Tuple[str, str]:
    """(the forecast, its basis) as Review and the command say them; ("", "") for none, or for one with
    neither a cost nor a time."""
    if not f or f["usd"] is None and f["seconds"] is None:
        return "", ""
    what = " and ".join(x for x in (_money(f["usd"]) if f["usd"] is not None else "",
                                    _time(f["seconds"]) if f["seconds"] is not None else "") if x)
    n = f"{f['tasks']} {noun if f['tasks'] == 1 else nouns}" + (f" × {f['attempts']} attempts" if f["attempts"] > 1 else "")
    basis = ", ".join(x for x in (f"{f['own']} from their own history" if f["own"] else "",
                                  f"{f['guessed']} at this agent's average" if f["guessed"] else "") if x)
    if f["repriced"] and f["usd"] is not None:
        basis += " · other models' tokens at this model's prices"
    return f"about {what} for {n}", basis
