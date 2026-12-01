"""A comparison's flag filters, read from each run's failure analysis: what /compare's Exclude and ``nullius
compare --exclude`` set aside."""
from __future__ import annotations

from nullius.compare import comparison
from nullius.runs import failure_analysis


def flag_filter(selected, exclude=()) -> dict:
    """The flag filters of a comparison: one list of tasks set aside in every column, the union of the runs'
    accepted flags of the kinds in ``exclude``, keyed as the comparison keys a task (`comparison.task_key`). A flag
    counts only on the trials it applies to (`failure_analysis.holds`), and a task is set aside only when all its
    trials, in every column, ran the same version; otherwise it stays, and is named in `differ` with the tasks the
    runs flag differently. `flagged` counts each kind over all runs, for the switches; `unreadable` names runs whose
    file is broken."""
    on = [k for k in failure_analysis.KINDS if k in exclude]
    runs, unreadable = [], []                 # per run: its trials and their keys, {task key: kind}, its keys
    for selection in selected:
        job = selection.job
        try:
            analysis = failure_analysis.load(job.dir)
        except failure_analysis.FailureAnalysisError:
            analysis = failure_analysis.Analysis()
            unreadable.append(job.job_id)
        analysis = failure_analysis.for_job(job, analysis)
        versions = failure_analysis.trial_versions(job, analysis.flags) if analysis.flags else {}
        trials, kinds = [(t, comparison.task_key(selection, t)) for t in job.trials], {}
        for t, key in trials:
            flag = analysis.flags.get(failure_analysis.task_of(t))
            if flag is not None and flag.status == "accepted" and failure_analysis.holds(flag, t, versions):
                kinds[key] = flag.kind
        runs.append((selection, trials, kinds, {key for _, key in trials}))
    flagged_keys = set().union(*(kinds for _, _, kinds, _ in runs))
    # the versions the trials of a flagged task ran in every column, read once per run for its tasks
    ran = {}
    for selection, trials, _, _ in runs:
        flagged = [(t, key) for t, key in trials if key in flagged_keys]
        versions = failure_analysis.trial_versions(selection.job, {failure_analysis.task_of(t) for t, _ in flagged})
        for t, key in flagged:
            if t.trial_name in versions:
                ran.setdefault(key, set()).add(versions[t.trial_name])
    holders = {key: [r for r in runs if key in r[3]] for key in flagged_keys}
    differ = sorted(key[1] for key in flagged_keys
                    if len(ran.get(key, set())) > 1 or len({kinds.get(key) for _, _, kinds, _ in holders[key]}) > 1)
    set_aside = frozenset(key for key in flagged_keys if len(ran.get(key, set())) <= 1
                          and any(kinds.get(key) in on for _, _, kinds, _ in holders[key]))
    return {"on": on, "flagged": {k: sum(1 for key in flagged_keys if any(kinds.get(key) == k for _, _, kinds, _ in runs))
                                  for k in failure_analysis.KINDS},
            "set_aside": set_aside, "differ": differ, "unreadable": unreadable}
