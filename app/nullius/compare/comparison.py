"""Qualified run selections and honest task cohorts, with no I/O or Flask.

Run ids are unique only inside a workspace. Task ids are unique only inside a
recorded dataset. Keeping both identities explicit prevents a comparison from
quietly joining two unrelated rows merely because their short names match.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Mapping, Sequence

from nullius.runs import attempts as task_attempts, parse
from nullius.runs.parse import Job, Trial


@dataclass(frozen=True)
class RunRef:
    workspace: str
    job_id: str

    @property
    def value(self) -> str:
        return f"{self.workspace}:{self.job_id}"

    @classmethod
    def parse(cls, value: str, empty: bool = False) -> "RunRef":
        """``empty``: also a column with no run yet, ``<workspace>:``."""
        name, separator, job_id = value.partition(":")
        if not separator or not (job_id or empty):
            raise ValueError("A run selection must include its workspace and run id.")
        # Empty means the active source, for legacy selections without a saved
        # workspace. Named workspaces use the same slug alphabet as workspace.py.
        if name and (len(name) > 48 or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in name)):
            raise ValueError("Invalid workspace in the run selection.")
        return cls(name, job_id)


@dataclass(frozen=True)
class SelectedRun:
    ref: RunRef
    job: Job
    workspace_label: str

    @property
    def value(self) -> str:
        return self.ref.value

    @property
    def workspace(self) -> str:
        return self.ref.workspace


def resolve(values: Sequence[str], jobs_by_workspace: Mapping[str, Sequence[Job]],
            labels: Mapping[str, str] | None = None) -> tuple[SelectedRun, ...]:
    """Resolve references in request order; never substitute another workspace.

    A duplicate selection is one column. Duplicate ids *inside* a workspace are
    ambiguous and refused, while the same id in two workspaces is valid.
    """
    labels = labels or {}
    selected, seen = [], set()
    for value in values:
        ref = RunRef.parse(value)
        if ref in seen:
            continue
        seen.add(ref)
        if ref.workspace not in jobs_by_workspace:
            raise ValueError(f"Workspace {ref.workspace or 'active source'} is unavailable.")
        matches = [job for job in jobs_by_workspace[ref.workspace] if job.job_id == ref.job_id]
        if not matches:
            raise ValueError(f"Run {ref.job_id} is unavailable in {ref.workspace or 'the active source'}.")
        if len(matches) > 1:
            raise ValueError(f"Run id {ref.job_id} occurs more than once in this workspace.")
        selected.append(SelectedRun(ref, matches[0], labels.get(ref.workspace, ref.workspace or "Active source")))
    return tuple(selected)


@dataclass(frozen=True)
class TaskRow:
    """One task across the runs. ``trials`` holds each run's last indexed
    attempt, the one its cell links to; ``attempts`` counts each run's
    attempts and ``tried`` holds them, read as ``attempts.Attempts`` reads
    them (infra apart)."""
    dataset: str
    task: str
    trials: tuple[Trial | None, ...]
    attempts: tuple[int, ...]
    tried: tuple[task_attempts.Attempts | None, ...] = ()
    key: tuple = ()     # ``task_key``: two rows can share a name, never this

    @property
    def selector(self) -> str:
        """The row in a link: its key, URL-safe."""
        return parse.task_selector(self.key)

    @property
    def names(self) -> tuple[str, str]:
        """What a link without ``selector`` may name the row by: its task and its trials' ``task_base``."""
        return self.task, next((t.task_base for t in self.trials if t), self.task)

    @property
    def base(self) -> str:
        """The row's name as a URL path holds it: its trials' ``task_base``, or ``task`` where a browser would
        rewrite that path (``.``, ``..``, an empty segment). Only a link with ``selector`` carries that stand-in."""
        base = self.names[1]
        return "task" if "\\" in base or {"", ".", ".."} & set(base.split("/")) else base

    def _rates(self, smooth=False) -> list:
        """The runs whose rates are set against each other, one kind of number
        only: those that passed or failed the task when any did, else those
        with a mean score. A pass rate is never set against a mean score."""
        tried = [a for a in self.tried if a and a.has_verdicts]
        if not tried:
            return [a.mean_score for a in self.tried if a and a.mean_score is not None]
        counts = [a.parts for a in tried]
        if not all(counts):
            counts = [(a.n_passed, a.n_ran) for a in tried]
        return [(n + 1) / (total + 2) if smooth else Fraction(n, total) for n, total in counts]

    @property
    def rate_moved(self) -> bool:
        """The runs differ in pass rate, share of correct parts or mean score."""
        return len(set(self._rates())) > 1

    @property
    def differs(self) -> bool:
        """The pass rate moved, or the attempts that ran ended differently:
        one failed verification, another timed out. A run none of whose
        attempts ran differs from one that ran."""
        return self.rate_moved or len({a.endings for a in self.tried if a}) > 1

    @property
    def movement(self) -> float:
        """How far apart the runs' pass rates are, each read as if the run had
        one more pass and one more fail, so a gap over many attempts outranks
        the same gap over one: 1/1 against 0/1 reads 67% against 33%, 2/3
        against 0/3 reads 60% against 20%. Mean scores are taken as they are.
        0 when the rates are the same, and it can be 0 when they are not (1/1
        against 3/4 reads 67% against 67%): ``rate_moved`` says which."""
        if not self.rate_moved:
            return 0.0
        values = self._rates(smooth=True)
        return max(values) - min(values)

    @property
    def shared(self) -> bool:
        return all(self.trials)


@dataclass(frozen=True)
class Comparison:
    selected: tuple[SelectedRun, ...]
    cohort: str
    jobs: tuple[Job, ...]
    tasks: tuple[TaskRow, ...]
    shared_tasks: int
    excluded_trials: tuple[int, ...]
    repeated_trials: tuple[int, ...]
    datasets_match: bool
    datasets_known: bool
    pass_k: tuple[dict | None, ...] = ()
    set_aside_trials: tuple[int, ...] = ()   # trials of flagged tasks left out of each column
    set_aside_tasks: tuple[int, ...] = ()    # tasks of each column's cohort whose every trial the flags left out

    @property
    def references(self) -> list[str]:
        return [selection.value for selection in self.selected]

    @property
    def n_differing(self) -> int:
        return sum(row.differs for row in self.tasks)


def task_key(selection: SelectedRun, trial: Trial) -> tuple:
    """A task's identity across columns: its recorded dataset and its name. Missing dataset identities cannot
    prove that identical short names refer to the same task; a per-column sentinel keeps their rows apart.
    A standard trial adds its own key (``parse.task_ref``): its exact identity, else one of its column alone, also
    when two workspaces hold its job."""
    ref = parse.task_ref(selection.job, trial)
    return (selection.job.dataset or f"[unidentified:{selection.value}]", ref.name,
            None if ref.key == ref.name else (ref.key, True) if ref.shared else (ref.key, False, selection.value))


def build(selected: Sequence[SelectedRun], cohort: str = "whole", set_aside: Sequence[frozenset] = ()) -> Comparison:
    """Build a whole-run or exact shared-task view without changing any Job.

    Matching uses the dataset string as recorded, without alias/path guessing.
    Every attempt on a shared task remains in the rates, costs and token sums.
    Each task row links to its last indexed attempt;
    rows sort by how far the pass rate moved (``TaskRow.movement``), the
    largest first, then the other rows whose rate moved, then the rest that
    differ.
    Unknown outcomes remain in the adjusted-rate denominator because Job owns
    the arithmetic. A cohort cannot manufacture a new wall-clock run interval.
    *set_aside*: per column, the names of the trials that leave it: those
    the flags of the page's filters cover. A task is shared while a trial of
    it is left in every column; a column sets a task aside when the flags take
    its cohort's last trial of it.
    """
    if cohort not in {"whole", "matched"}:
        raise ValueError("Choose whole runs or matched tasks as the comparison cohort.")
    selected = tuple(selected)
    known = all(selection.job.dataset for selection in selected)
    datasets_match = len({selection.job.dataset for selection in selected}) <= 1

    key = task_key
    # an unresolved standard trial is in no common set, also of one run: its key is its own job's
    def shared(left):
        sets = [{k for k in (key(selection, trial) for trial in selection.job.trials if left(column, trial))
                 if k[2] is None or k[2][1]} for column, selection in enumerate(selected)]
        return set.intersection(*sets) if sets else set()

    stays = lambda column, trial: not set_aside or trial.trial_name not in set_aside[column]
    before, common = shared(lambda column, trial: True), shared(stays)
    # each task's attempts, one list per run, the tasks in the order they appear
    jobs, excluded, repeated, aside, gone, by_task, kept = [], [], [], [], [], {}, []
    for column, selection in enumerate(selected):
        original = selection.job
        cohort_trials = [trial for trial in original.trials
                         if cohort == "whole" or key(selection, trial) in before]
        left = [trial for trial in cohort_trials if stays(column, trial)]
        aside.append(len(cohort_trials) - len(left))
        gone.append(len({key(selection, trial) for trial in cohort_trials} - {key(selection, trial) for trial in left}))
        # a task whose trials another column's flag set aside is shared no more: its trial stays in whole runs only
        trials = [trial for trial in left if cohort == "whole" or key(selection, trial) in common]
        # Aggregate properties derive from trials; copied clocks are suppressed
        # for matched views because their interval still belongs to the full run.
        view = replace(original, trials=trials,
                       **({"started_at": None, "finished_at": None} if cohort == "matched" or any(set_aside) else {}))
        jobs.append(view)
        excluded.append(len(original.trials) - len(trials) - aside[-1])
        kept.append({key(selection, trial) for trial in trials})
        repeated.append(len(trials) - len(kept[-1]))
        for trial in trials:
            by_task.setdefault(key(selection, trial), [[] for _ in selected])[column].append(trial)

    scored_only = [selection.job.scored_only for selection in selected]

    def task_row(task_key, columns):
        return TaskRow(*task_key[:2], tuple(ts[-1] if ts else None for ts in columns), tuple(len(ts) for ts in columns),
                       tuple(task_attempts.Attempts(tuple(task_attempts.ordered(ts)), scored_only[i]) if ts else None
                             for i, ts in enumerate(columns)), task_key)

    rows = [task_row(task_key, columns) for task_key, columns in by_task.items()]
    rows.sort(key=lambda row: (-round(row.movement, 3), not row.rate_moved, not row.differs, row.dataset, row.task))
    # pass@k from the rows' own tasks, so the summary and the table count alike
    pass_k = tuple(None if scored_only[column] else task_attempts.for_tasks(row.tried[column].trials for row in rows if row.tried[column])
                   for column in range(len(selected)))
    return Comparison(selected, cohort, tuple(jobs), tuple(rows), len(common.intersection(*kept)),
                      tuple(excluded), tuple(repeated), datasets_match, known, pass_k, tuple(aside),
                      tuple(gone))



# Two sides' scores closer than this are a tie. Half a rubric level: the
# judge's own spread on one state has been measured at 0.06, so anything
# under a level's half is within what a re-ask could flip.
TIE_MARGIN = 0.5


def better_of(score_a: float | None, score_b: float | None, margin: float = TIE_MARGIN) -> str | None:
    """'A', 'B' or 'same' from two independent scores on one rubric, the
    higher side winning by at least `margin`; None until both are scored.
    The scores are the judge's expectations over the rubric's levels,
    compared as given - never a magnitude read between two levels.
    """
    if score_a is None or score_b is None:
        return None
    if abs(score_a - score_b) < margin:
        return "same"
    return "A" if score_a > score_b else "B"
