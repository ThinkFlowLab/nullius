"""A comparison's flag filters, read from each run's failure analysis: what /compare's Exclude and ``nullius
compare --exclude`` set aside."""
from __future__ import annotations

from nullius.compare import comparison
from nullius.runs import failure_analysis


def flag_filter(selected, exclude=()) -> dict:
    """The flag filters of a comparison: the tasks set aside in every column, the union of the runs' accepted
    flags of the kinds in ``exclude``, keyed as the comparison keys a task (`comparison.task_key`). In each column such
    a flag sets aside the trials it covers (`failure_analysis.applies`): `trials`, their names per column. Apart
    from that, a task is set aside only when every column holding it ran the same versions; otherwise it stays, and is
    named in `differ` with the tasks the runs flag differently: another kind, or other trials of the columns
    (`covered`).
    `flagged` counts each kind over all runs, for the switches; `unreadable` names runs whose file is broken."""
    on = [k for k in failure_analysis.KINDS if k in exclude]
    runs, unreadable = [], []                 # per run: each trial's key, each covered key's flag, its keys
    for selection in selected:
        job = selection.job
        try:
            analysis = failure_analysis.load(job.dir)
        except failure_analysis.FailureAnalysisError:
            analysis = failure_analysis.Analysis()
            unreadable.append(job.job_id)
        analysis = failure_analysis.for_job(job, analysis)
        keys, flags = {}, {}                  # each trial's comparison key, and those a flag covers: one per identity
        for t in job.trials:
            keys[t.trial_name] = comparison.task_key(selection, t)
            flag = analysis.flags.get(failure_analysis.task_of(t))
            if flag is not None and flag.status == "accepted" and failure_analysis.applies(flag, t):
                flags[keys[t.trial_name]] = flag
        runs.append((selection, keys, flags, set(keys.values())))
    flagged_keys = set().union(*(flags for _, _, flags, _ in runs))
    # the versions each column's trials of a flagged task ran: columns differ, attempts of one column do not
    ran = {}
    for selection, keys, _, _ in runs:
        mine = {}
        for t in selection.job.trials:
            version = failure_analysis.version_of(t) if keys[t.trial_name] in flagged_keys else None
            if version:
                mine.setdefault(keys[t.trial_name], set()).add(version)
        for key, versions in mine.items():
            ran.setdefault(key, set()).add(frozenset(versions))
    holders = {key: [r for r in runs if key in r[3]] for key in flagged_keys}
    kind = lambda flags, key: flags[key].kind if key in flags else None

    def covered(flags, key):
        """What a column's flag on the task does: its kind, and the trials it covers in the columns holding the task."""
        return key in flags and (flags[key].kind, frozenset(
            (selection.value, t.trial_name) for selection, keys, _, _ in holders[key] for t in selection.job.trials
            if keys[t.trial_name] == key and failure_analysis.applies(flags[key], t)))
    differ = sorted(key[1] for key in flagged_keys
                    if len(ran.get(key, ())) > 1 or len({covered(flags, key) for _, _, flags, _ in holders[key]}) > 1)
    set_aside = frozenset(key for key in flagged_keys if len(ran.get(key, ())) <= 1
                          and any(kind(flags, key) in on for _, _, flags, _ in holders[key]))
    chosen = {key: [flags[key] for _, _, flags, _ in runs if kind(flags, key) in on] for key in set_aside}
    trials = tuple(frozenset(t.trial_name for t in selection.job.trials
                             if any(failure_analysis.applies(flag, t) for flag in chosen.get(keys[t.trial_name], ())))
                   for selection, keys, _, _ in runs)
    return {"on": on, "flagged": {k: sum(1 for key in flagged_keys if any(kind(flags, key) == k for _, _, flags, _ in runs))
                                  for k in failure_analysis.KINDS},
            "set_aside": set_aside, "trials": trials, "differ": differ, "unreadable": unreadable}
