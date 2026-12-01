"""A run's failure analysis: why each failed trial failed, and which tasks a person found flawed or ambiguous.

One file per job, ``failure-analysis.json`` beside the job's ``result.json``. A person writes it from the trial
page's User judge tab or the ``nullius flags`` command; nothing here calls a model. Every writer goes through
:func:`update`, which holds a lock for the whole read, change and write, so the tab and the command never drop each
other's changes.

- A *label* belongs to one trial (its ``trial_name``, a retry's ``.try-N`` included): the cause of its failure, one
  of ``LABELS``.
- A *flag* belongs to one task of the job's dataset (``task_of``): ``flawed`` (its expected outcome is wrong) or
  ``ambiguous`` (more than one reading is defensible). A task has at
  most one flag. A flag can name the task's version, and the benchmark versions it holds for; it applies to the
  trials of those alone (``holds``). A flag that names neither applies to every trial of its task.
- A flag is saved under its task's ``task_base``, or, marked ``unit``, under a standard trial's raw unit. An
  unmarked one, as every flag was once, applies while one task of the job has that name (``slots``).

A flag a person sets is accepted at once. A flag that comes from elsewhere (an import, a copy from another run, a
proposal such as an agent's) starts ``pending``, counts only once a person accepts it, and never replaces a flag a person accepted.
"""

from __future__ import annotations

import getpass
import json
import os
import subprocess
from functools import lru_cache
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, Optional, Set, Tuple

from nullius import ondisk
from nullius.runs import parse

FILE = "failure-analysis.json"
SCHEMA = "nullius.failure-analysis/v1"

LABELS = ("agent", "model", "environment", "evaluator")
KINDS = ("flawed", "ambiguous")
STATUSES = ("pending", "accepted")

# The judge's failure_cause answer (judge/questions.py), read as a suggestion for a label. agent_error covers both
# the agent and the model, so it suggests both and the person picks.
JUDGE_CAUSE = {
    "agent_error": ("agent", "model"),
    "environment_error": ("environment",),
    "rate_limit_or_timeout": ("environment",),
    "task_ambiguous": ("evaluator",),
    "verifier_disagrees": ("evaluator",),
}


class FailureAnalysisError(ValueError):
    """A label, a flag or a file that does not follow the rules above."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _source_ok(source: str) -> bool:
    prefixes = ("import:", "copy:", "proposed:")
    return source == "person" or (source.startswith(prefixes) and len(source.split(":", 1)[1]) > 0)


@dataclass
class Label:
    label: str
    note: str = ""
    by: str = ""
    at: str = ""
    judge_cause: Optional[str] = None   # the judge's failure_cause when the label was set, if any


@dataclass
class Flag:
    kind: str
    category: str
    evidence: str = ""                  # a pointer (a document, a tool), never the expected outcome
    task_version: Optional[str] = None  # the task_checksum its trial recorded when the flag was set
    status: str = "accepted"
    source: str = "person"              # person | import:<what> | copy:<job> | proposed:<who>, e.g. an agent
    by: str = ""                        # who set or proposed it
    at: str = ""
    accepted_by: str = ""
    accepted_at: str = ""
    unit: bool = False                  # saved under a raw unit whose display name another task shares; left out of the file when not
    # the benchmark versions it holds for, when its job ran the task at others too (a copy, an import); left out when None
    benchmark_versions: Optional[list] = None


@dataclass
class Analysis:
    labels: Dict[str, Label] = field(default_factory=dict)   # by trial name
    flags: Dict[Any, Flag] = field(default_factory=dict)     # by saved key; by task (`task_of`) from `for_job`

    def set_label(self, trial: str, label: str, *, by: str, note: str = "", judge_cause: Optional[str] = None) -> Label:
        if not trial:
            raise FailureAnalysisError("a label needs a trial name")
        if label not in LABELS:
            raise FailureAnalysisError(f"label {label!r} is not one of {', '.join(LABELS)}")
        self.labels[trial] = Label(label, note, by, _now(), judge_cause)
        return self.labels[trial]

    def clear_label(self, trial: str) -> None:
        self.labels.pop(trial, None)

    def set_flag(self, task: str, kind: str, category: str, *, by: str, evidence: str = "",
                 task_version: Optional[str] = None, source: str = "person", unit: bool = False,
                 benchmark_versions: Optional[list] = None) -> Optional[Flag]:
        """Set the task's flag. A flag from elsewhere never replaces one a person accepted for the same task version: it
        returns None. An accepted flag on another version is inert, so a flag for the current one replaces it.
        *unit*: *task* is a raw unit."""
        if not task:
            raise FailureAnalysisError("a flag needs a task")
        if kind not in KINDS:
            raise FailureAnalysisError(f"kind {kind!r} is not one of {', '.join(KINDS)}")
        if not category:
            raise FailureAnalysisError("a flag needs a category")
        if not _source_ok(source):
            raise FailureAnalysisError(f"source {source!r} is not person, import:<what>, copy:<job> or proposed:<who>")
        old = self.flags.get(task)
        stale = (old is not None and old.task_version is not None and task_version is not None
                 and old.task_version != task_version)
        if source != "person" and old is not None and old.status == "accepted" and not stale:
            return None
        now = _now()
        person = source == "person"
        self.flags[task] = Flag(kind, category, evidence, task_version, "accepted" if person else "pending", source,
                                by, now, by if person else "", now if person else "", unit, benchmark_versions)
        return self.flags[task]

    def accept(self, task: str, *, by: str) -> Flag:
        flag = self.flags.get(task)
        if flag is None:
            raise FailureAnalysisError(f"no flag on task {task!r}")
        flag.status, flag.accepted_by, flag.accepted_at = "accepted", by, _now()
        return flag

    def remove_flag(self, task: str) -> None:
        """Remove the task's flag: how a person rejects a pending flag or withdraws an accepted one."""
        self.flags.pop(task, None)

    def set_aside(self, kinds: Iterable[str]) -> Set[str]:
        """The tasks whose accepted flag is of the chosen kinds: what the filtered score leaves out, on the trials each
        flag holds for (``holds``)."""
        chosen = set(kinds)
        return {task for task, flag in self.flags.items() if flag.status == "accepted" and flag.kind in chosen}


def holds(flag: Flag, trial, versions: Optional[Dict[str, str]] = None) -> bool:
    """Whether *flag* applies to *trial*, a trial of its task: one of the benchmark versions it names and, with
    *versions* (``trial_versions``), the task version it names. A flag that names neither applies to each."""
    return ((flag.benchmark_versions is None or trial.benchmark_version in flag.benchmark_versions)
            and (versions is None or flag.task_version is None or versions.get(trial.trial_name) == flag.task_version))


def task_of(trial):
    """The trial's task among its job's (``parse.local_task``): its raw unit, as a tuple, else its ``task_base``."""
    return parse.local_task(trial)


def name_of(task) -> str:
    """A task (``task_of``) as a person reads and types it."""
    return task if isinstance(task, str) else task[0]


def _shown(job) -> Dict[str, Set]:
    """The job's tasks (``task_of``) by the name its pages once showed them under: their ``task_base``."""
    shown: Dict[str, Set] = {}
    for t in job.trials:
        shown.setdefault(t.task_base, set()).add(task_of(t))
    return shown


def slots(job, flags: Dict[str, Flag]) -> Dict[Any, Tuple[str, Optional[Flag]]]:
    """Each task of the job (``task_of``) to the key its flag is saved under and that flag, None without one. A unit's
    is the one marked ``unit`` under it. Else an unmarked flag under its display name (``task_base``) while it is the
    one task shown so: a name two tasks share names neither. A new flag goes under that name while it is free and the
    task's alone, as it always did; else under the unit, marked (``_marked``); a task with no unit whose name another
    shares takes none."""
    shown = _shown(job)
    out = {}
    for name, tasks in shown.items():
        old = flags.get(name) if len(tasks) == 1 else None
        for task in tasks:
            own = None if isinstance(task, str) else flags.get(task[0])
            if own is not None and own.unit:
                out[task] = task[0], own
            elif old is not None and not old.unit:
                out[task] = name, old
            elif len(tasks) == 1 and (isinstance(task, str) or name not in flags):
                out[task] = name, None
            elif not isinstance(task, str):
                out[task] = task[0], None
    return out


def _marked(shown: Dict[str, Set], task, key: str) -> bool:
    """Whether the task's flag saved under *key* (``slots``) is marked ``unit``: not under the display name it alone
    has, which a release that knows no mark reads too."""
    return shown.get(key) != {task}


def named(job) -> Dict[str, Any]:
    """Each name a person may give a task of the job, to that task: a raw unit, and a display name one task has."""
    shown = _shown(job)
    return {**{name: next(iter(tasks)) for name, tasks in shown.items() if len(tasks) == 1},
            **{task[0]: task for tasks in shown.values() for task in tasks if not isinstance(task, str)}}


def put_flag(analysis: Analysis, job, task, kind: str, category: str, **how) -> Optional[Flag]:
    """``Analysis.set_flag`` on a task of the job (``task_of``), saved where ``slots`` says, its version included."""
    slot = slots(job, analysis.flags).get(task)
    if slot is None:
        raise FailureAnalysisError(f"{name_of(task)!r} names more than one task of {job.job_id}, and this one records no unit")
    how.setdefault("task_version", task_versions(job, [task]).get(task))
    return analysis.set_flag(slot[0], kind, category, unit=_marked(_shown(job), task, slot[0]), **how)


def for_job(job, analysis: Analysis) -> Analysis:
    """*analysis* with its flags by the job's tasks (``task_of``). A flag that names no single task of the job is
    left out. One already so is returned as it is."""
    if any(not isinstance(key, str) for key in analysis.flags):
        return analysis
    return Analysis(analysis.labels, {task: flag for task, (_, flag) in slots(job, analysis.flags).items() if flag})


def across(job) -> Dict[Any, Any]:
    """Each key another job can share (``parse.task_ref``) to the job's task that carries it."""
    refs = (parse.task_ref(job, t) for t in job.trials)
    return {ref.key: ref.local for ref in refs if ref.shared}


def _identities(job) -> Dict[Any, Set]:
    """Each task of the job (``task_of``) to the keys its trials ran under (``parse.task_ref``)."""
    out: Dict[Any, Set] = {}
    for t in job.trials:
        ref = parse.task_ref(job, t)
        out.setdefault(ref.local, set()).add(ref.key)
    return out


def _bound(ran: Set, keys: Set) -> Optional[list]:
    """The benchmark versions a flag on a task that *ran* under those keys holds for, to cover *keys* alone: None when
    they are all it ran under. Its keys differ by benchmark version only (``Job.task_id``)."""
    return None if ran <= keys else sorted({key[1] for key in ran & keys if isinstance(key, tuple)})


@lru_cache(maxsize=1)
def who() -> str:
    """The name a label or a flag is recorded under: git's global user.name on this machine, else the login name.
    Read once per process."""
    try:
        name = subprocess.run(["git", "config", "--global", "--get", "user.name"], capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        name = ""
    if name:
        return name
    try:
        return getpass.getuser()
    except (OSError, KeyError):
        return "unknown"


def suggestion(judge_cause: Optional[str]) -> Tuple[str, ...]:
    """The labels a judge's failure_cause points to: none, one, or two for the person to pick from."""
    return JUDGE_CAUSE.get(judge_cause or "", ())


def path(job_dir: str) -> str:
    return os.path.join(job_dir, FILE)


def _records(raw: dict, name: str, cls):
    block = raw.get(name) or {}
    if not isinstance(block, dict):
        raise FailureAnalysisError(f"{FILE}: {name} is not an object")
    out = {}
    for key, value in block.items():
        if not isinstance(value, dict):
            raise FailureAnalysisError(f"{FILE}: {name} {key!r} is not an object")
        try:
            out[key] = cls(**value)
        except TypeError as e:
            raise FailureAnalysisError(f"{FILE}: {name} {key!r}: {e}") from e
    return out


def load(job_dir: str) -> Analysis:
    """The job's analysis; an empty one when the job has none yet."""
    try:
        with open(path(job_dir), encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        return Analysis()
    except (OSError, json.JSONDecodeError) as e:
        raise FailureAnalysisError(f"{FILE} cannot be read: {e}") from e
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        raise FailureAnalysisError(f"{FILE} is not a {SCHEMA} file")
    labels = _records(raw, "labels", Label)
    flags = _records(raw, "flags", Flag)
    for key, lab in labels.items():
        if lab.label not in LABELS:
            raise FailureAnalysisError(f"trial {key!r}: label {lab.label!r} is not one of {', '.join(LABELS)}")
    for key, fl in flags.items():
        versions = fl.benchmark_versions
        if (fl.kind not in KINDS or fl.status not in STATUSES or not fl.category or not _source_ok(fl.source)
                or not (versions is None or isinstance(versions, list) and all(isinstance(v, str) for v in versions))):
            raise FailureAnalysisError(f"task {key!r}: kind, status, category, source or benchmark versions is not allowed")
    return Analysis(labels, flags)


def record(flag: Flag) -> dict:
    """A flag as its file holds it: ``unit`` and ``benchmark_versions`` only when set, so any other flag is written as
    it always was."""
    return {name: value for name, value in asdict(flag).items()
            if (name, value) not in (("unit", False), ("benchmark_versions", None))}


def _save(job_dir: str, analysis: Analysis) -> None:
    body = {"schema": SCHEMA,
            "labels": {k: asdict(v) for k, v in sorted(analysis.labels.items())},
            "flags": {k: record(v) for k, v in sorted(analysis.flags.items())}}
    ondisk.write_whole(path(job_dir), lambda fh: (json.dump(body, fh, indent=1, ensure_ascii=False), fh.write("\n")))


def update(job_dir: str, change: Callable[[Analysis], object]) -> object:
    """Read the job's analysis, apply *change*, write it back, all under one lock. Returns what *change* returns."""
    # the lock is a file of its own: the analysis file is replaced on every write, so a lock on it would be lost
    with ondisk.locked(path(job_dir) + ".lock"):
        analysis = load(job_dir)
        result = change(analysis)
        _save(job_dir, analysis)
        return result


@dataclass(frozen=True)
class Filtered:
    """What the job page needs for its Filtered score."""
    flagged: Dict[str, int]       # accepted flags on this job's tasks, by kind: what the switches offer
    other_version: int            # accepted flags that name another version of their task: they do not count
    kinds: Tuple[str, ...]        # the switches that are on
    set_aside: Dict[str, int]     # tasks left out, by kind
    filtered_score: Optional[float] = None  # the adjusted rate without those tasks; None if no switch is on or none left
    solved: int = 0
    ran: int = 0                  # trials left that ran (infra left out, as in the adjusted rate)


def filtered(job, analysis: Analysis, kinds: Iterable[str], versions: Optional[Dict[str, str]] = None) -> Filtered:
    """The job's adjusted rate with the chosen filters on. It is computed by the job's own code on a copy that keeps
    every trial except those a set-aside task's flag applies to (``holds``); only the rate and its counts are read
    from that copy. With *versions* (`trial_versions`), a flag applies to the trials of the task version it names."""
    analysis = for_job(job, analysis)
    accepted = analysis.set_aside(KINDS) & {task_of(t) for t in job.trials}
    tasks = {task for t in job.trials if (task := task_of(t)) in accepted and holds(analysis.flags[task], t, versions)}
    on = tuple(k for k in KINDS if k in set(kinds))
    flagged = {k: len(analysis.set_aside([k]) & tasks) for k in KINDS}
    stale = len(accepted - tasks)
    if not on:
        return Filtered(flagged, stale, on, {})
    out = analysis.set_aside(on) & tasks
    by_kind = {k: sum(1 for t in out if analysis.flags[t].kind == k) for k in on}
    rest = replace(job, trials=[t for t in job.trials
                                if task_of(t) not in out or not holds(analysis.flags[task_of(t)], t, versions)])
    return Filtered(flagged, stale, on, by_kind, rest.adjusted_solve_rate, rest.n_resolved,
                    len(rest.trials) - rest.n_infra)


def version_of(trial) -> Optional[str]:
    """The trial's task version: the ``task_checksum`` Harbor records in its ``result.json``; None without one."""
    try:
        with open(os.path.join(trial.dir, "result.json"), encoding="utf-8") as fh:
            checksum = (json.load(fh) or {}).get("task_checksum")
    except (OSError, ValueError, AttributeError):
        return None
    return checksum if isinstance(checksum, str) and checksum else None


def task_versions(job, tasks: Optional[Iterable[str]] = None) -> Dict[str, str]:
    """Each task's version, by ``task_of``: its first trial's that records one (``version_of``). Only *tasks* when
    given; a task whose trials record none is left out."""
    wanted = None if tasks is None else set(tasks)
    out: Dict[str, str] = {}
    for t in job.trials:
        task = task_of(t)
        if task in out or (wanted is not None and task not in wanted):
            continue
        checksum = version_of(t)
        if checksum:
            out[task] = checksum
    return out


def trial_versions(job, tasks: Optional[Iterable[Any]] = None) -> Dict[str, str]:
    """Each trial's task version (``version_of``), by its trial name: the trials of *tasks* (``task_of``) alone when
    given. A trial that records none is left out."""
    wanted = None if tasks is None else set(tasks)
    return {t.trial_name: checksum for t in job.trials
            if (wanted is None or task_of(t) in wanted) and (checksum := version_of(t))}


def copy_flags(source: Analysis, target: Analysis, source_job, target_job, *, by: str) -> Tuple[list, list, list]:
    """Copy *source*'s accepted flags into *target* as pending flags, keeping each flag's task version. A flag is read
    in its own job (``slots``) and goes to the target job's task of a key it applies to (``across``), there for
    those keys alone (``_bound``): never to another unit of that name. A flag on no task of a Harbor job goes by its
    saved name; on no task, or none resolved, of a standard job, nowhere. Returns the saved names copied, those the
    target job does not hold, and those skipped because *target* already holds an accepted flag."""
    held = {key: task for task, (key, flag) in slots(source_job, source.flags).items() if flag}
    refs: Dict[Any, list] = {}                # each task of the source job to its trials and their keys
    for t in source_job.trials:
        ref = parse.task_ref(source_job, t)
        refs.setdefault(ref.local, []).append((t, ref))
    by_name = all(ref.key == ref.local for pairs in refs.values() for _, ref in pairs)    # a Harbor job's keys
    there, ran = across(target_job), _identities(target_job)
    where, shown = slots(target_job, target.flags), _shown(target_job)
    copied, unknown, skipped = [], [], []
    for saved, flag in sorted(source.flags.items()):
        if flag.status != "accepted":
            continue
        if saved in held:
            keys = {ref.key for t, ref in refs[held[saved]] if ref.shared and holds(flag, t)}
        else:                                 # a name, as it was saved: a unit's names nothing elsewhere
            keys = {saved} if by_name and not flag.unit else set()
        tasks = {there[key] for key in keys if there.get(key) in where}
        if not tasks:
            unknown.append(saved)
        for task in tasks:
            got = target.set_flag(where[task][0], flag.kind, flag.category, by=by, evidence=flag.evidence,
                                  task_version=flag.task_version, source=f"copy:{source_job.job_id}",
                                  unit=_marked(shown, task, where[task][0]), benchmark_versions=_bound(ran[task], keys))
            (copied if got is not None else skipped).append(saved)
    return copied, unknown, skipped


def _key(value):
    """A record's ``id``: a task's key across runs (``parse.task_ref``), as JSON holds it."""
    if isinstance(value, str) or isinstance(value, (list, tuple)) and value and all(isinstance(v, str) for v in value):
        return value if isinstance(value, str) else tuple(value)
    raise FailureAnalysisError(f"a flag's id {value!r} is no task's")


def import_flags(target: Analysis, job, records: Iterable[dict], *, source: str, by: str,
                 prefix: str = "") -> Tuple[list, list, list]:
    """Add flags from *records* (each with ``task``, ``kind``, ``category`` and an optional ``evidence``) as pending
    flags on the job's tasks, each with its version and saved where ``slots`` says. A record with ``id``, its task's
    key across runs (``parse.task_ref``), goes to the job's task of that key alone, there for the keys the records
    give it (``_bound``). Else its task is named (``named``) by *prefix* plus the record's ``task``: a raw unit
    alone when it is marked ``unit``. A name the job does not hold is not guessed. Returns the names added, those
    not found, and those skipped because they hold an accepted flag."""
    known, exact, ran = named(job), across(job), _identities(job)
    where, shown = slots(job, target.flags), _shown(job)
    asked, keys = [], {}
    for rec in records:
        if not isinstance(rec, dict):
            raise FailureAnalysisError("each flag to import is an object")
        if not rec.get("task"):
            raise FailureAnalysisError("each flag to import names a task")
        name = prefix + str(rec["task"])
        if rec.get("id") is not None:
            key = _key(rec["id"])
            task = exact.get(key)
            keys.setdefault(task, set()).add(key)
            asked.append((rec, str(rec["task"]), task, True))
        elif rec.get("unit"):                  # a raw unit, never another task shown under that name
            asked.append((rec, name, (name,) if (name,) in ran else None, False))
        else:
            asked.append((rec, name, known.get(name), False))
    versions, trials = trial_versions(job, {task for _, _, task, _ in asked if task in where}), {}
    for t in job.trials:
        trials.setdefault(task_of(t), []).append(t)
    added, unknown, skipped = [], [], []
    for rec, name, task, exactly in asked:
        if task not in where:
            unknown.append(name_of(name))
            continue
        bound = _bound(ran[task], keys[task]) if exactly else None
        # its task version: that of the first trial it applies to
        version = next((versions[t.trial_name] for t in trials[task] if t.trial_name in versions
                        and (bound is None or t.benchmark_version in bound)), None)
        got = target.set_flag(where[task][0], str(rec.get("kind", "")), str(rec.get("category", "")), by=by,
                              evidence=str(rec.get("evidence", "") or ""), source=source, task_version=version,
                              unit=_marked(shown, task, where[task][0]), benchmark_versions=bound)
        (added if got is not None else skipped).append(name_of(name))
    return added, unknown, skipped


def categories(analyses: Iterable[Analysis]) -> list:
    """The categories of the accepted flags in *analyses*, most used first: what the tab suggests next to its
    defaults. A pending flag does not count, so an unreviewed proposal never promotes its own category."""
    counts: Dict[str, int] = {}
    for a in analyses:
        for f in a.flags.values():
            if f.status == "accepted":
                counts[f.category] = counts.get(f.category, 0) + 1
    return sorted(counts, key=lambda c: (-counts[c], c))
