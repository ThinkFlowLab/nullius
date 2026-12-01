"""A comparison's flag filters, read from each run's failure analysis: what /compare's Exclude and ``nullius
compare --exclude`` set aside."""
from __future__ import annotations

from nullius.compare import comparison
from nullius.runs import failure_analysis


def flag_filter(selected, exclude=()) -> dict:
    """The flag filters of a comparison: one list of tasks set aside in every column, the union of the runs'
    accepted flags of the kinds in ``exclude``, keyed as the comparison keys a task (`comparison.task_key`). A flag
    counts only on the task version it names, and a task is set aside only when every column holding it ran the
    same version; otherwise it stays, and is named in `differ` with the tasks the runs flag differently.
    `flagged` counts each kind over all runs, for the switches; `unreadable` names runs whose file is broken."""
    on = [k for k in failure_analysis.KINDS if k in exclude]
    runs, unreadable = [], []                 # per run: {task key: version}, {task key: kind}
    for selection in selected:
        job = selection.job
        try:
            analysis = failure_analysis.load(job.dir)
        except failure_analysis.FailureAnalysisError:
            analysis = failure_analysis.Analysis()
            unreadable.append(job.job_id)
        analysis = failure_analysis.for_job(job, analysis)
        versions = failure_analysis.task_versions(job, analysis.flags) if analysis.flags else {}
        tasks = {}                            # each task of the job to its comparison keys: one per identity it ran
        for t in job.trials:
            tasks.setdefault(failure_analysis.task_of(t), set()).add(comparison.task_key(selection, t))
        kinds = {key: kind for kind in failure_analysis.KINDS
                 for task in analysis.set_aside([kind], versions) & set(tasks) for key in tasks[task]}
        runs.append((selection, tasks, kinds, set().union(*tasks.values())))
    flagged_keys = set().union(*(kinds for _, _, kinds, _ in runs))
    # the versions every column holding a flagged task ran, read once per run for those tasks
    ran = {}
    for selection, tasks, _, _ in runs:
        names = {task for task, keys in tasks.items() if keys & flagged_keys}
        for task, version in failure_analysis.task_versions(selection.job, names).items():
            for key in tasks[task]:
                ran.setdefault(key, set()).add(version)
    holders = {key: [r for r in runs if key in r[3]] for key in flagged_keys}
    differ = sorted(key[1] for key in flagged_keys
                    if len(ran.get(key, set())) > 1 or len({kinds.get(key) for _, _, kinds, _ in holders[key]}) > 1)
    set_aside = frozenset(key for key in flagged_keys if len(ran.get(key, set())) <= 1
                          and any(kinds.get(key) in on for _, _, kinds, _ in holders[key]))
    return {"on": on, "flagged": {k: sum(1 for key in flagged_keys if any(kinds.get(key) == k for _, _, kinds, _ in runs))
                                  for k in failure_analysis.KINDS},
            "set_aside": set_aside, "differ": differ, "unreadable": unreadable}
