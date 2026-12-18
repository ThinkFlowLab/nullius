"""What a round leaves out of its search: tasks with an accepted flag and trials labelled environment or evaluator,
read from the run's failure analysis by Nullius's own module, and recorded once as `round-NN/left-out.json`."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from rounds import LEFT_OUT, LoopError, read_json, sha256_of, write_json
from trials import TrialRow

APP = Path(__file__).resolve().parents[5] / "app"
if not (APP / "nullius").is_dir():
    sys.exit(f"run-to-fix: run-to-fix reads task flags with Nullius, from the checkout it is in, and {APP / 'nullius'} "
             "is missing. Run the skill from .agents/skills/run-to-fix of a Nullius checkout.")
sys.path.insert(0, str(APP))
from nullius.runs import failure_analysis, parse  # noqa: E402  (the Nullius checkout this skill is in)

SCHEMA = "run-to-fix.left-out/v1"
#: the labels that put a trial's failure outside the agent; `agent` and `model` leave the trial in
OUTSIDE_LABELS = ("environment", "evaluator")
#: the label of APPLIED.json for a task /fix-flawed-tasks left unchanged
NO_FIX = "no-fix"


@dataclass(frozen=True)
class LeftOut:
    """Task names (as `trials.py` names them) and trial names of the round's run, each to its reason, and the tasks
    with a pending flag, which stay in."""
    tasks: Dict[str, str]
    trials: Dict[str, str]
    pending: Set[str]

    def reason(self, row: TrialRow) -> str:
        """Why a trial of the round's run is out of the search; empty when it is in. A task's flag comes first."""
        return self.tasks.get(row.task) or self.trials.get(row.trial) or ""

    def searched(self, rows: List[TrialRow]) -> List[TrialRow]:
        """The trials of the round's run in the search for causes: no flagged task, no trial labelled out."""
        return [r for r in rows if not self.reason(r)]

    def unflagged(self, rows: List[TrialRow]) -> List[TrialRow]:
        """The trials of any run whose task has no flag that leaves it out: what every stage after classify reads."""
        return [r for r in rows if r.task not in self.tasks]


def _job(job_dir: str) -> parse.Job:
    path = os.path.realpath(job_dir)
    found = [j for j in parse.load_all([job_dir]) if os.path.realpath(j.dir) == path]
    if len(found) != 1:
        raise LoopError(f"Nullius reads {len(found)} jobs in {job_dir}, not one, so its task flags cannot be matched")
    return found[0]


def fixed_copy(copy: str, job: parse.Job) -> Tuple[dict, Dict[object, List[str]]]:
    """The fixed copy /fix-flawed-tasks wrote, as the record holds it, and the labels of its records by the job's task
    (`failure_analysis.task_of`). APPLIED.json names a task by its folder, matched as `nullius flags` names a task
    (`failure_analysis.named`); a name the job does not hold is not guessed."""
    path = os.path.join(copy, "APPLIED.json")
    if not os.path.isfile(path):
        raise LoopError(f"{copy} holds no APPLIED.json, so it is no fixed copy of /fix-flawed-tasks")
    try:
        records = read_json(path)
    except (OSError, ValueError) as exc:
        raise LoopError(f"{path} cannot be read as JSON: {exc}") from exc
    if not isinstance(records, list) or not all(
            isinstance(r, dict) and isinstance(r.get("task"), str) and isinstance(r.get("label"), str) for r in records):
        raise LoopError(f"{path} is not a list of records with a task and a label")
    named = failure_analysis.named(job)
    labels: Dict[object, List[str]] = {}
    for r in records:
        if r["task"] in named:
            labels.setdefault(named[r["task"]], []).append(r["label"])
    given = sorted({r["task"] for r in records})
    if not labels:
        raise LoopError(f"the fixed copy {copy} names no task of the run. APPLIED.json names: {', '.join(given)}. "
                        f"The run's tasks, as nullius flags names them: {', '.join(sorted(named))}.")
    manifest = os.path.join(copy, "MANIFEST.json")
    digest, total = None, None
    if os.path.isfile(manifest):
        try:
            data = read_json(manifest)
        except ValueError as exc:
            raise LoopError(f"{manifest} is not JSON: {exc}") from exc
        total = data.get("hash") if isinstance(data, dict) else None
        if not isinstance(total, str) or not total:
            raise LoopError(f"{manifest} holds no hash of the copy; freeze the copy with /fix-flawed-tasks again")
        digest = sha256_of(manifest)
    return ({"dir": copy, "manifest_sha256": digest, "manifest_hash": total,
             "not_in_run": [name for name in given if name not in named]}, labels)


def build(job_dir: str, rows: List[TrialRow], copy: Optional[str]) -> dict:
    """The record of what the round leaves out, from the run's `failure-analysis.json`. A task is out when an
    accepted flag covers one of its trials (`failure_analysis.applies`); then all of its trials are out. With
    *copy*, the fixed copy the person states the run used, a flagged task it fixed stays in."""
    file = failure_analysis.path(job_dir)
    try:
        analysis = failure_analysis.load(job_dir)
    except failure_analysis.FailureAnalysisError as exc:
        raise LoopError(f"{file}: {exc}. Correct it with nullius flags, or move it away to read the run "
                        "without flags and labels.") from exc
    job = _job(job_dir)
    copy_record, fixes = fixed_copy(copy, job) if copy is not None else (None, {})
    flags = failure_analysis.for_job(job, analysis).flags
    by_dir = {os.path.realpath(t.dir): t for t in job.trials}
    tasks: Dict[str, dict] = {}
    trials: Dict[str, dict] = {}
    kept: Dict[str, dict] = {}
    pending: Set[str] = set()
    units: Dict[str, Set[str]] = {}
    for row in rows:
        trial = by_dir.get(os.path.realpath(row.dir))
        if trial is None:
            raise LoopError(f"Nullius reads no trial in {row.dir}, so its task flags cannot be matched")
        task = failure_analysis.task_of(trial)
        units.setdefault(row.task, set()).add(failure_analysis.name_of(task))
        flag = flags.get(task)
        if flag is not None and flag.status == "pending":
            pending.add(row.task)
        if flag is not None and flag.status == "accepted" and failure_analysis.applies(flag, trial):
            name = failure_analysis.name_of(task)
            if any(label != NO_FIX for label in fixes.get(task, [])):
                kept[row.task] = {"name": name, "labels": sorted(set(fixes[task]))}
            else:
                tasks[row.task] = {"name": name, "reason": f"flag:{flag.kind}"}
        label = analysis.labels.get(row.trial)
        if label is not None and label.label in OUTSIDE_LABELS:
            trials[row.trial] = {"task": row.task, "reason": f"label:{label.label}"}
    for name, held in sorted(units.items()):
        if len(held) > 1:
            raise LoopError(f"the task {name} of the run holds the units {', '.join(sorted(held))}. Every stage of "
                            "run-to-fix counts by task name, so these units cannot be told apart, and the run is "
                            "refused.")
    return {"schema": SCHEMA, "job_dir": job_dir,
            "failure_analysis": file if os.path.isfile(file) else None, "fixed_copy": copy_record,
            "tasks": dict(sorted(tasks.items())), "trials": dict(sorted(trials.items())),
            "kept": dict(sorted(kept.items())), "pending": sorted(pending)}


def write(round_dir: str, record: dict) -> None:
    write_json(os.path.join(round_dir, LEFT_OUT), record)


def load(round_dir: str) -> LeftOut:
    """The round's record, as `read` wrote it."""
    path = os.path.join(round_dir, LEFT_OUT)
    data = read_json(path)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise LoopError(f"{path} is not a record of schema {SCHEMA}")
    return LeftOut(tasks={t: v["reason"] for t, v in data["tasks"].items()},
                   trials={t: v["reason"] for t, v in data["trials"].items()}, pending=set(data["pending"]))


def summary(record: dict, rows: List[TrialRow]) -> List[str]:
    """What `read` prints about the record: what is left out, and the pending flags."""
    out_tasks = set(record["tasks"])
    flagged = sum(r.task in out_tasks for r in rows)
    labelled = sum(r.task not in out_tasks for r in rows if r.trial in record["trials"])
    noun = "task" if len(out_tasks) == 1 else "tasks"
    copy = record["fixed_copy"]
    fixed = ([f"kept by the fixed copy: {len(record['kept'])} flagged task"
              + ("" if len(record["kept"]) == 1 else "s") + f" it fixed ({', '.join(record['kept']) or 'none'}); "
              + (f"its tasks not in the run: {', '.join(copy['not_in_run'])}" if copy["not_in_run"]
                 else "every task of it is in the run")] if copy is not None else [])
    return fixed + [f"left out: {len(out_tasks)} {noun} with an accepted flag ({flagged} trials), {labelled} other trials "
            "labelled environment or evaluator; see left-out.json",
            f"tasks of the run with a pending flag: {len(record['pending'])}; a pending flag leaves nothing out "
            "until a person accepts it"]
