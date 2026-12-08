"""A workspace's runs as its pages show them: grouped by the launch that made them, and counted, its checks apart.
The Runs page, Workspaces, the start page and ``nullius workspace list`` count with it."""
from __future__ import annotations

import os

from nullius import execution
from nullius.runs import feasibility, launches, parse


def grouped(jobs, recs, real, memo=None) -> tuple:
    """A workspace's *jobs* (less those a merge stands for), the folder of
    each it parsed by id, the run records of *recs* that belong to it, the
    launches By launch shows: the runs grouped by the launch that made them
    (``launches.group``) - the builder's run record, else the same dataset
    within half an hour - each of their jobs' run, the record that placed it
    in its launch, and the jobs whose run is not known: two of those records
    name it, or two folders here have its id (the first is the one read).
    A folder that started when an earlier one of its id did is that run again,
    a copy: it is left out. ``real``, ``memo``: as ``launched_here``'s."""
    seen = {}
    jobs = [j for j in jobs if j.started_at is None or seen.setdefault((j.job_id, j.started_at), j) is j]
    have, twice = {}, set()
    for j in jobs:
        if have.setdefault(j.job_id, j.dir) != j.dir and os.path.realpath(have[j.job_id]) != os.path.realpath(j.dir):
            twice.add(j.job_id)
    # The run records are the app's, not the workspace's: only those launched
    # into this workspace's roots, or with a job already written here, belong.
    mine = [e for e in recs if launched_here(e, have, real, memo)]
    merged = launches.merged_sources(jobs)
    jobs = [j for j in jobs if j.job_id not in merged]
    records = {e.id: record(e, merged, have) for e in mine}
    runs = {}
    for e in mine:                                # as launches.group places them: the first record that names a job
        twice.update(n for n in records[e.id][1] if runs.setdefault(n, e) is not e)
    return jobs, have, mine, launches.group(list(first(jobs, have).values()), records), runs, twice


def counts(grouping: tuple) -> dict:
    """The runs and the checks (nop, oracle) of a workspace, *grouping* its
    ``grouped``: summed over its launches (``tally``), and the folders no
    launch reads (``_apart``)."""
    jobs, have, _, groups, runs, _ = grouping
    by_id = first(jobs, have)
    tallies = [tally(g, by_id, runs.get) for g in groups] + [_apart(jobs, by_id)]
    return {"runs": sum(t["n_runs"] for t in tallies), "checks": sum(t["n_checks"] for t in tallies)}


def first(jobs, have) -> dict:
    """Job id -> job, of two folders of one id the first (``have``): the one a launch lists and a link opens."""
    return {j.job_id: j for j in jobs if have[j.job_id] == j.dir}


def writes(ex, job_id, have) -> bool:
    """Whether the folder a workspace holds under that name, ``have``, is the one this run writes."""
    return job_id in have and execution.writing([ex], job_id, have[job_id]) is not None


def record(ex, merged=(), have=()) -> tuple:
    """A run record as ``launches.group`` reads it, less the jobs a merge stands
    for and those a workspace holds, ``have``, in a folder that is not the run's."""
    names = [n for n in (str(x.get("name")) for x in ex.plan.jobs) if n not in merged and (n not in have or writes(ex, n, have))]
    return ex.plan.name, names, ex.started, {str(x.get("launch") or "") for x in ex.plan.jobs}


def tally(g, by_id, owner) -> dict:
    """A launch's runs, its checks (nop, oracle) apart, as the Runs page and
    the Launches page count them: its jobs written (less those a merge stands
    for) and those its records name and that are not written yet, each shard
    one. ``owner``: as ``control_planned``'s."""
    merged = launches.merged_sources([by_id[i] for i in g.job_ids])
    written, pending = [i for i in g.job_ids if i not in merged], [i for i in g.pending if i not in merged]
    checks = sum(1 for i in written if feasibility.control_of(by_id[i])) + sum(1 for i in pending if control_planned(i, owner))
    return {"n_runs": len(written) + len(pending) - checks, "n_checks": checks}


def _apart(jobs, by_id) -> dict:
    """``tally`` of the folders no launch reads: of two folders of one id
    (``grouped``'s, less copies), the other is a run of its own."""
    others = [j for j in jobs if by_id[j.job_id] is not j]
    checks = sum(1 for j in others if feasibility.control_of(j))
    return {"n_runs": len(others) - checks, "n_checks": checks}


def launched_here(ex, have, real, memo=None) -> bool:
    """A run record belongs to a workspace when its job root is one of the
    workspace's roots, ``real`` (links resolved; a Run adopts it there), or
    the folder of one of its jobs is here, ``have``. ``memo``: each record's
    root resolved once in it, however many workspaces ask."""
    if any(writes(ex, str(x.get("name")), have) for x in ex.plan.jobs):
        return True
    jobs_dir = getattr(ex, "jobs", None)
    if not jobs_dir:
        return False
    memo = {} if memo is None else memo
    if jobs_dir not in memo:
        memo[jobs_dir] = os.path.realpath(jobs_dir)
    return memo[jobs_dir] in real


def control_planned(job_id, owner) -> str:
    """``nop`` or ``oracle`` when a job not written yet is one of the run's
    controls by its plan, else ''. A standard plan names a declared control
    by that word; its setups are ``original`` or ``model``, never one.
    ``owner``: job id -> its run, or None."""
    ex = owner(job_id)
    return "" if ex is None else next((_control_of(j) for j in ex.plan.jobs if str(j.get("name")) == job_id), "")


def _control_of(job: dict) -> str:
    """``nop`` or ``oracle`` when a plan's job is a control, else ''."""
    agent = str(job.get("agent") or "").lower()
    return agent if agent in parse.CONTROL_AGENTS else ""
