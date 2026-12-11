"""One trial read from the files both run paths write, and its class and signature (`references/classes.md`)."""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

from adapter import Limits

CLASSES = ("pass", "time_limit", "exception", "no_score", "step_limit", "output_limit", "verifier_failed")
TIMEOUT_TYPE = "AgentTimeoutError"
NUMBER = re.compile(r"\b[0-9a-f]{8,}\b|\d+(?:\.\d+)?")
FAILING_LINE = re.compile(r"\b(FAIL(?:ED|URE)?|ERROR|Error|AssertionError|assert)\b")
#: a log line below error level: the level at the start of the line (`DEBUG:name:message`), or after a leading
#: timestamp, between bars as loguru writes it or not (`2026-01-02 03:04:05.678 | DEBUG    | module:f:12 - message`);
#: the timestamp may end in a time zone, `Z`, `+00:00` or `-0500`, directly or after one space
LOW_LEVEL = re.compile(r"\s*(?:\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?: ?(?:Z|[+-]\d{2}:?\d{2}))?"
                       r"\s+(?:\|\s*)?)?"
                       r"(?:TRACE|DEBUG|INFO|SUCCESS|WARNING)(?::|\s)")
SCORE_TEXT_KEYS = ("reason", "error")
#: exception types of the benchmark's check by their name; `_in_check` finds the other exceptions of the check
VERIFIER_TYPE_PREFIX = "Verifier"
DETAIL_CHARS = 200
EXAMPLE_CHARS = 500
#: an opening quote: a quote mark that does not follow a letter or digit, so the apostrophe of "agent's" opens nothing
QUOTE_OPEN = re.compile(r"(?<!\w)(['\"])")
SECRETS = re.compile(r"sk-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]{8,}")


class TrialError(Exception):
    """A trial file cannot be read; the message names it."""


@dataclass(frozen=True)
class TrialRow:
    trial: str
    task: str
    dir: str
    reward: Optional[float]
    passed: bool
    exception_type: Optional[str]
    exception_message: Optional[str]
    agent_s: Optional[float]
    model_calls: Optional[int]
    max_completion_tokens: Optional[int]
    cost_usd: Optional[float]
    agent: Optional[str]
    verifier_ran: bool
    unit: Optional[str]
    #: the check had begun when the trial ended, and its exception is not recorded as earlier than the check
    exception_in_check: bool


def read_json(path: str) -> object:
    """A JSON file; a file that is not JSON raises with its path."""
    with open(path, encoding="utf-8") as fh:
        try:
            return json.load(fh)
        except json.JSONDecodeError as exc:
            raise TrialError(f"{path} is not JSON: {exc}") from exc


def _time(value: object) -> Optional[dt.datetime]:
    if not value:
        return None
    t = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if t.tzinfo is not None:
        t = t.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return t


def _span(block: object) -> Optional[float]:
    if not isinstance(block, dict):
        return None
    a, b = _time(block.get("started_at")), _time(block.get("finished_at"))
    return (b - a).total_seconds() if a and b else None


def primary_reward(result: dict) -> Optional[float]:
    """`rewards.reward`, else the first numeric reward: the rule of run-analysis."""
    rewards = (result.get("verifier_result") or {}).get("rewards") or {}
    if not isinstance(rewards, dict):
        return None
    numeric = {k: v for k, v in rewards.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    if "reward" in numeric:
        return float(numeric["reward"])
    return float(next(iter(numeric.values()))) if numeric else None


def _usage(trial_dir: str) -> Tuple[Optional[int], Optional[int]]:
    """Model calls and the largest completion of one reply, from the ATIF trajectory.

    Model calls follow run-analysis: per-call usage records (`extra.raw_usage` or steps with metrics, whichever is
    more), else the agent's steps."""
    path = os.path.join(trial_dir, "agent", "trajectory.json")
    if not os.path.isfile(path):
        return None, None
    data = read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        return None, None
    agent_steps, with_metrics, outputs = 0, 0, []
    for step in data["steps"]:
        if not isinstance(step, dict) or step.get("source") != "agent":
            continue
        agent_steps += 1
        metrics = step.get("metrics")
        if isinstance(metrics, dict) and metrics.get("prompt_tokens") is not None:
            with_metrics += 1
        if isinstance(metrics, dict) and isinstance(metrics.get("completion_tokens"), int):
            outputs.append(metrics["completion_tokens"])
    raw = (data.get("extra") or {}).get("raw_usage") if isinstance(data.get("extra"), dict) else None
    raw = [u for u in raw if isinstance(u, dict)] if isinstance(raw, list) else []
    outputs += [u["output_tokens"] for u in raw if isinstance(u.get("output_tokens"), int)]
    calls = max(len(raw), with_metrics) or agent_steps or None
    return calls, (max(outputs) if outputs else None)


def unit_of(result: dict) -> Optional[str]:
    """The unit id a job of the standard gives a trial; a Harbor trial has none."""
    unit = (result.get("standard") or {}).get("unit") if isinstance(result.get("standard"), dict) else None
    return unit if isinstance(unit, str) and unit else None


def runs_on_standard(job_dir: str) -> bool:
    """Whether a job ran on the Nullius standard, by the runner its config.json names."""
    path = os.path.join(job_dir, "config.json")
    if not os.path.isfile(path):
        raise TrialError(f"{path} is missing; the loop reads the kind of a job from that file")
    config = read_json(path)
    if not isinstance(config, dict):
        raise TrialError(f"{path} is not an object")
    return config.get("runner") == "standard"


def run_names(rows: List[TrialRow], tasks: List[str], standard: bool) -> List[str]:
    """The names a runner takes for `tasks`: on a job of the standard the one unit id of each task, else the task
    names."""
    if not standard:
        return list(tasks)
    units: Dict[str, Set[Optional[str]]] = {}
    for r in rows:
        units.setdefault(r.task, set()).add(r.unit)
    names = []
    for task in tasks:
        given = units.get(task, {None})
        ids = sorted(u for u in given if u is not None)
        if not ids:
            raise TrialError(f"config.json names the standard as the runner of the job, and no trial of {task} gives "
                             "a unit id; the runner takes one unit id per task")
        if len(ids) < len(given):
            raise TrialError(f"a trial of {task} gives no unit id while other trials of the job give one; the runner "
                             "takes one unit id per task")
        names.append(ids[0])
    return names


def _check_time(path: str, block: dict, key: str, field: str) -> Optional[dt.datetime]:
    """A time of `block`; one that is not ISO 8601 raises with the file and the field."""
    try:
        return _time(block.get(key))
    except ValueError as exc:
        raise TrialError(f"{path}: {field} is {block.get(key)!r}, which is not an ISO 8601 time; the loop reads it to "
                         "tell an exception of the check from an earlier one") from exc


def _in_check(path: str, result: dict, exc: dict) -> bool:
    """Whether an exception may come from the benchmark's check: `verifier.started_at` is set, and `occurred_at` is
    absent or not before it."""
    verifier = result.get("verifier")
    if not exc or not isinstance(verifier, dict):
        return False
    began = _check_time(path, verifier, "started_at", "verifier.started_at")
    if began is None:
        return False
    occurred = _check_time(path, exc, "occurred_at", "exception_info.occurred_at")
    return occurred is None or occurred >= began


def read_trial(trial_dir: str, pass_threshold: float) -> TrialRow:
    path = os.path.join(trial_dir, "result.json")
    result = read_json(path)
    if not isinstance(result, dict) or "task_name" not in result:
        raise TrialError(f"{trial_dir}/result.json has no task_name")
    reward = primary_reward(result)
    exc = result.get("exception_info") or {}
    calls, max_out = _usage(trial_dir)
    info = result.get("agent_info") or {}
    agent_result = result.get("agent_result") or {}
    cost = agent_result.get("cost_usd")
    if cost is not None and (isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost)
                             or cost < 0):
        raise TrialError(f"{trial_dir}/result.json: the trial {result.get('trial_name') or os.path.basename(trial_dir)} "
                         f"records a cost of {cost!r}, which is not a finite amount of 0 or more")
    counted = agent_result.get("n_model_calls")
    # a job of the standard counts its model calls; its trajectory has one step per message, not per call
    if isinstance(counted, int) and not isinstance(counted, bool):
        calls = counted
    return TrialRow(
        trial=str(result.get("trial_name") or os.path.basename(trial_dir)), task=str(result["task_name"]),
        dir=trial_dir, reward=reward, passed=reward is not None and reward >= pass_threshold,
        exception_type=str(exc.get("exception_type") or "Exception") if exc else None,
        exception_message=str(exc.get("exception_message") or "") if exc else None,
        agent_s=_span(result.get("agent_execution")), model_calls=calls, max_completion_tokens=max_out,
        cost_usd=float(cost) if cost is not None else None, agent=info.get("name"),
        verifier_ran=reward is not None, unit=unit_of(result), exception_in_check=_in_check(path, result, exc))


def classify(row: TrialRow, limits: Limits) -> str:
    """The first class of `CLASSES` whose rule holds; a null limit switches its rule off."""
    if row.passed:
        return "pass"
    if row.exception_type == TIMEOUT_TYPE or (
            limits.time_limit_s is not None and row.agent_s is not None and row.agent_s >= limits.time_limit_s):
        return "time_limit"
    if row.exception_type is not None:
        return "exception"
    if row.reward is None:
        return "no_score"
    if limits.step_limit is not None and row.model_calls is not None and row.model_calls >= limits.step_limit:
        return "step_limit"
    if (limits.output_token_limit is not None and row.max_completion_tokens is not None
            and row.max_completion_tokens >= limits.output_token_limit):
        return "output_limit"
    return "verifier_failed"


def rules_off(limits: Limits, rows: List[TrialRow]) -> List[str]:
    """The rules a null limit switches off, and output_limit on the trials that record no tokens of one reply."""
    off = []
    if limits.time_limit_s is None:
        off.append("time_limit by the agent phase")
    if limits.step_limit is None:
        off.append("step_limit")
    if limits.output_token_limit is None:
        off.append("output_limit")
    else:
        unread = sum(r.max_completion_tokens is None for r in rows)
        if rows and unread == len(rows):
            off.append("output_limit: no trial records the tokens of one reply")
        elif unread:
            off.append(f"output_limit: {unread} of {len(rows)} trials record no tokens of one reply, and output_limit "
                       "is not checked on them")
    return off


def mask_quotes(text: str) -> str:
    """Each quoted string as a quote, # and the closing quote; a quote that is not closed masks to the end."""
    out, i = [], 0
    while True:
        m = QUOTE_OPEN.search(text, i)
        if m is None:
            out.append(text[i:])
            return "".join(out)
        q = m.group(1)
        out.append(text[i:m.start()] + q + "#")
        close = re.compile(re.escape(q) + r"(?!\w)").search(text, m.end())
        if close is None:
            return "".join(out)
        out.append(q)
        i = close.end()


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def cut_at_word(text: str, limit: int) -> str:
    """`text` cut to at most `limit` characters at the last space, or at the limit when that space lies in the first
    half of it."""
    if len(text) <= limit:
        return text
    space = text.rfind(" ", 0, limit + 1)
    return text[:space].rstrip() if space > limit // 2 else text[:limit]


def mask(text: str, quotes: bool) -> str:
    """The detail of a signature: quoted strings when `quotes`, then numbers and long ids, masked; then cut."""
    return cut_at_word(_collapse(NUMBER.sub("#", mask_quotes(text) if quotes else text)), DETAIL_CHARS)


def _last_line(message: str) -> str:
    lines = [ln.strip() for ln in message.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def _exception_detail(row: TrialRow) -> str:
    line = _last_line(row.exception_message or "")
    prefix = f"{row.exception_type}: "
    if line.startswith(prefix):
        line = line[len(prefix):]
    return f"{row.exception_type}: {line}" if line else str(row.exception_type)


def _ctrf_failure(path: str) -> Optional[str]:
    data = read_json(path)
    tests = ((data or {}).get("results") or {}).get("tests") if isinstance(data, dict) else None
    for test in tests if isinstance(tests, list) else []:
        if isinstance(test, dict) and test.get("status") in ("failed", "error"):
            return str(test.get("name") or "")
    return None


def _verifier_detail(trial_dir: str) -> str:
    """The first failing line of the verifier's text: ctrf.json, then test-stdout.txt, then score.json."""
    verifier = os.path.join(trial_dir, "verifier")
    ctrf = os.path.join(verifier, "ctrf.json")
    if os.path.isfile(ctrf):
        name = _ctrf_failure(ctrf)
        if name:
            return name
    stdout = os.path.join(verifier, "test-stdout.txt")
    if os.path.isfile(stdout):
        with open(stdout, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if FAILING_LINE.search(line) and not LOW_LEVEL.match(line):
                    return line
    score = os.path.join(verifier, "score.json")
    if os.path.isfile(score):
        data = read_json(score)
        for key in SCORE_TEXT_KEYS:
            value = data.get(key) if isinstance(data, dict) else None
            if isinstance(value, str) and value.strip():
                return _last_line(value)
    return ""


@dataclass(frozen=True)
class Signature:
    text: str
    example: str


def signature(row: TrialRow, cls: str, hidden: bool) -> Signature:
    """The class and its masked detail; `example` is the detail as written, with secrets masked. With eval info
    `hidden` no verifier output is read, and no message of a Verifier exception or of one from the check."""
    raw = ""
    if row.exception_type is not None and cls in ("time_limit", "exception"):
        of_check = row.exception_type.startswith(VERIFIER_TYPE_PREFIX) or row.exception_in_check
        raw = row.exception_type if hidden and of_check else _exception_detail(row)
    elif cls == "verifier_failed" and not hidden:
        raw = _verifier_detail(row.dir)
    detail = mask(raw, cls == "exception")
    return Signature(text=f"{cls}: {detail}" if detail else cls,
                     example=_collapse(SECRETS.sub("[redacted]", raw))[:EXAMPLE_CHARS])


def trial_dirs(job_dir: str) -> List[str]:
    """The trial folders of a job: each child holding a result.json with a task_name."""
    out = []
    for name in sorted(os.listdir(job_dir)):
        path = os.path.join(job_dir, name, "result.json")
        if os.path.isfile(path):
            data = read_json(path)
            if isinstance(data, dict) and "task_name" in data:
                out.append(os.path.join(job_dir, name))
    return out


def solved_tasks(rows: List[TrialRow]) -> Tuple[Dict[str, bool], Dict[str, List[TrialRow]]]:
    """A task is solved when at least half of its trials pass: the rule of run-analysis."""
    by_task: Dict[str, List[TrialRow]] = {}
    for r in rows:
        by_task.setdefault(r.task, []).append(r)
    return {t: sum(r.passed for r in v) / len(v) >= 0.5 for t, v in by_task.items()}, by_task
