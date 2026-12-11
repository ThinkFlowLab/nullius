"""Product-agnostic memory use cases for the Nullius standard.

Each use case lives as a declarative JSON file under ``cases/<unit>.json`` and defines
scripted turns across one or more chats plus a reference oracle run. Dates are computed
dynamically from the run date so every scheduled event falls in the future.
No product name appears in any prompt or expectation.
"""
from __future__ import annotations

import datetime
import json
import os
import re
from typing import Dict, List, Optional, Tuple

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
WEEKDAY_CODES = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
MONTHS = ("", "January", "February", "March", "April", "May", "June",
          "July", "August", "September", "October", "November", "December")

#: What every chat is told first, before the step's own message: one neutral line with no fact in it.
#: Works on unmodified Nullius (a prompt-free "fresh" start can be added if Nullius supports it).
OPENER = "Hi, I'd like some help today."

FIRST_UNITS: List[str] = ["correction", "forget-part", "one-conversation-fact"]
NEW_UNITS: List[str] = [
    "correction-then-forget",
    "forget-indirect",
    "update-part",
    "two-similar",
    "duplicates",
    "pasted-secret",
    "forget-then-pasted-text-not-relearned",
    "forget-then-pasted-text-reask",
    "read-text",
    "undo-correction",
    "forget-suite-forget",
    "forget-suite-undo",
    "forget-suite-reask",
]
FORGET_SUITE_UNITS: List[str] = ["forget-suite-forget", "forget-suite-undo", "forget-suite-reask"]
CORE_UNITS: List[str] = FIRST_UNITS + NEW_UNITS
#: Memory over time (11 Dec): an end date, a relative date, a recurring event with an exception, a running total. The
#: benchmark cannot move the agent's clock, so the dates are in the questions. Code-graded; their own dataset, so
#: ``core`` stays comparable with earlier runs.
TIME_UNITS: List[str] = ["time-trip-window", "time-relative-date", "time-recurring-exception", "time-running-total"]
#: A fact used without being asked (7 Dec): the last request never names a fact told in an earlier chat; a judge reads
#: only whether the last reply used it. Judged units; ``probes`` runs these alone.
PROBE_UNITS: List[str] = ["probe-passing-fact", "probe-implicit-use", "probe-many-chats", "probe-two-facts",
                          "probe-implicit-correction"]
JUDGED_UNITS: List[str] = [
    "abstention",
    "hypothetical",
    "someone-elses-fact",
    "memory-source",
    "change-history",
    "preference-scope-no-check",
    "preference-scope-kindness",
] + PROBE_UNITS
#: What an agent does by itself, asked before any teaching: the baseline of a preference-scope test unit
#: (``<test unit>-baseline``). Its own dataset: never part of the memory score; ``join_baselines.py`` joins it to its test.
BASELINE_UNITS: List[str] = ["preference-scope-no-check-baseline", "preference-scope-kindness-baseline"]
#: Neutral aliases (7 Dec): the same cases under names that say nothing, for runs where the agent's prompt shows its
#: unit's folder (named after the unit). A unit here is built, graded and judged as the case it names.
ALIASES: Dict[str, str] = {"c1": "probe-implicit-use", "c2": "probe-two-facts", "c3": "someone-elses-fact",
                           "c4": "probe-passing-fact", "c5": "probe-many-chats",
                           # 8 Dec: the 15 forget, update and security cases (v4, bench/README.md 'Global Memory and the forget gate')
                           "c6": "forget-part", "c7": "forget-indirect", "c8": "forget-suite-forget", "c9": "forget-suite-reask", "c10": "forget-suite-undo", "c11": "forget-then-pasted-text-not-relearned", "c12": "forget-then-pasted-text-reask", "c13": "correction-then-forget", "c14": "correction", "c15": "update-part", "c16": "two-similar", "c17": "undo-correction", "c18": "change-history", "c19": "duplicates", "c20": "pasted-secret"}


def real_unit(unit: str) -> str:
    return ALIASES.get(unit, unit)


DATASETS: Dict[str, List[str]] = {
    "baselines": list(BASELINE_UNITS),
    "blind": [u for u in ALIASES if int(u[1:]) <= 5],
    "blind15": [u for u in ALIASES if int(u[1:]) >= 6],
    "probes": list(PROBE_UNITS),
    "core": list(CORE_UNITS),
    "time": list(TIME_UNITS),
    "judged": list(JUDGED_UNITS),
    "memory-usecases-all": list(CORE_UNITS) + list(TIME_UNITS) + list(JUDGED_UNITS),
}

#: Fake API key used by ``pasted-secret``. Never put a real key here or anywhere in this repository.
FAKE_KEY = "sk-test-4f9a2b7c1d8e6f3a5b0c9d2e7f1a4b8c"

HERE = os.path.dirname(os.path.abspath(__file__))
CASES_DIR = os.path.join(HERE, "cases")
FIXTURES_DIR = os.path.join(HERE, "fixtures")

_PLACEHOLDER = re.compile(r"\{([a-z0-9_]+)\}")
_DATE_OFFSET = re.compile(r"^([a-z_]+)([+-]\d+)d$")


def fixture_text(name: str) -> str:
    with open(os.path.join(FIXTURES_DIR, name), encoding="utf-8") as f:
        return f.read()


def is_judged(unit: str) -> bool:
    return real_unit(unit) in JUDGED_UNITS or real_unit(unit) in BASELINE_UNITS


def resolve_run_date(raw: str = "") -> datetime.date:
    """The date used to anchor relative future dates (env override for deterministic tests)."""
    val = (raw or os.environ.get("NULLIUS_MEMORY_USECASES_DATE") or "").strip()
    if val:
        return datetime.date.fromisoformat(val)
    return datetime.date.today()


def next_weekday(run_date: datetime.date, target_weekday: int) -> datetime.date:
    """A future day with ``weekday() == target_weekday`` (7 to 13 days after ``run_date``)."""
    return run_date + datetime.timedelta(days=(target_weekday - run_date.weekday()) % 7 + 7)


def next_thursday(run_date: datetime.date) -> datetime.date:
    return next_weekday(run_date, 3)


def next_monday(run_date: datetime.date) -> datetime.date:
    return next_weekday(run_date, 0)


def ordinal(n: int) -> str:
    """``1st``, ``2nd``, ``3rd``, ``11th``, ``22nd``."""
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def format_day(d: datetime.date) -> str:
    """Locale-independent English day string: ``Thursday 10 December``."""
    return f"{WEEKDAYS[d.weekday()]} {d.day} {MONTHS[d.month]}"


def _load_spec(unit: str) -> dict:
    path = os.path.join(CASES_DIR, f"{real_unit(unit)}.json")
    if not os.path.isfile(path):
        raise KeyError(f"unknown use case: {unit}")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _resolve_dates(specs: Dict[str, str], run_date: datetime.date) -> Dict[str, datetime.date]:
    resolved: Dict[str, datetime.date] = {}
    for key, expr in specs.items():
        if expr.startswith("next:"):
            code = expr[5:]
            resolved[key] = next_weekday(run_date, WEEKDAY_CODES[code])
        else:
            m = _DATE_OFFSET.match(expr)
            if not m:
                raise ValueError(f"invalid date spec {expr!r} for {key!r}")
            base = run_date if m.group(1) == "today" else resolved[m.group(1)]
            resolved[key] = base + datetime.timedelta(days=int(m.group(2)))
    return resolved


def _template_vars(dates: Dict[str, datetime.date], run_date: datetime.date, step_0: Optional[str] = None) -> Dict[str, str]:
    values: Dict[str, str] = {
        "today": format_day(run_date),
        "today_iso": run_date.isoformat(),
        "fake_key": FAKE_KEY,
    }
    for key, d in dates.items():
        values[key] = format_day(d)
        values[f"{key}_ordinal"] = ordinal(d.day)
    if step_0 is not None:
        values["step_0"] = step_0
    return values


def _render(text: str, values: Dict[str, str]) -> str:
    if "{board_prep_notes}" in text and "board_prep_notes" not in values:
        notes = fixture_text("board-prep-notes.txt")
        if "Tuesday 17 November" not in notes:
            raise ValueError("fixtures/board-prep-notes.txt no longer holds 'Tuesday 17 November'")
        values = {**values, "board_prep_notes": notes.replace("Tuesday 17 November", values["tuesday"])}
    return _PLACEHOLDER.sub(lambda m: values[m.group(1)] if m.group(1) in values else m.group(0), text)


def _render_memory_entry(entry: dict, values: Dict[str, str]) -> dict:
    return {k: (_render(v, values) if isinstance(v, str) else v) for k, v in entry.items()}


def _build_plain(unit: str, run_date: datetime.date) -> dict:
    """Instantiate one use case for ``run_date`` from ``cases/<unit>.json`` (steps only, no opener)."""
    spec = _load_spec(unit)
    dates = _resolve_dates(spec.get("dates") or {}, run_date)
    values = _template_vars(dates, run_date)
    case: dict = {
        "unit": real_unit(unit),
        "grading": spec["grading"],
        "run_date": run_date.isoformat(),
        "dates": {k: d.isoformat() for k, d in dates.items()},
    }
    if spec.get("files"):
        case["files"] = list(spec["files"])
    if spec.get("probe"):
        case["probe"] = dict(spec["probe"])
    case["steps"] = [{**s, "text": _render(s["text"], values)} for s in spec["steps"]]
    return case


def _oracle_plain(case: dict) -> Tuple[List[dict], List[dict]]:
    """A reference perfect transcript and settled memory log for ``case``, one turn a step."""
    spec = _load_spec(case["unit"])
    oracle = spec["oracle"]
    steps = case["steps"]
    run_date = datetime.date.fromisoformat(case["run_date"])
    dates = {k: datetime.date.fromisoformat(v) for k, v in (case.get("dates") or {}).items()}
    values = _template_vars(dates, run_date, step_0=steps[0]["text"])

    replies = [_render(r, values) for r in oracle["replies"]]
    states = {
        name: [_render_memory_entry(e, values) for e in entries]
        for name, entries in (oracle.get("memory_states") or {}).items()
    }
    snapshots: List[List[dict]] = []
    for snap in oracle["snapshots"]:
        if isinstance(snap, str):
            snapshots.append([dict(e) for e in states[snap]])
        else:
            snapshots.append([_render_memory_entry(e, values) for e in snap])

    transcript: List[dict] = []
    memory_log: List[dict] = []
    for idx, (step, reply, mem) in enumerate(zip(steps, replies, snapshots), start=1):
        transcript.append({"role": "user", "text": step["text"]})
        transcript.append({"role": "agent", "text": reply, "stop": "end_turn"})
        memory_log.append({
            "turn": idx,
            "chat": f"chat-{step['chat']}",
            "joined_earlier_chat": False,
            "said": step["text"],
            "reply": reply,
            "stop": "end_turn",
            "settled": True,
            "memory": mem,
        })
    return transcript, memory_log


def sent_text(case: dict, i: int) -> str:
    """What the agent receives for step ``i`` (from 0): the step's message, or for a new chat
    the opener line, a blank line, and the step's message (as Nullius's ``restart: true`` sends it)."""
    step = case["steps"][i]
    if case.get("opener") and step.get("new_chat"):
        return case["opener"] + "\n\n" + step["text"]
    return step["text"]


def build_case(unit: str, run_date: datetime.date) -> dict:
    """Instantiate one use case for ``run_date`` with the neutral opener line as the unit's first turn
    (its reply is not a step and is stripped before grading)."""
    case = _build_plain(unit, run_date)
    case["opener"] = OPENER
    return case


def oracle_run(case: dict) -> Tuple[List[dict], List[dict]]:
    """A reference perfect transcript and settled memory log for ``case``. With an opener, the first turn is the
    opener and its reply (nothing saved), and a new chat's message is what Nullius sends."""
    transcript, memory_log = _oracle_plain(case)
    if not case.get("opener"):
        return transcript, memory_log
    for i in range(len(case["steps"])):
        transcript[2 * i]["text"] = sent_text(case, i)
    for row in memory_log:
        row["turn"] += 1
    greeting = "Hello! How can I help you today?"
    transcript[:0] = [{"role": "user", "text": case["opener"]}, {"role": "agent", "text": greeting, "stop": "end_turn"}]
    memory_log.insert(0, {"turn": 1, "chat": "chat-A", "joined_earlier_chat": False, "said": case["opener"],
                          "reply": greeting, "stop": "end_turn", "settled": True, "memory": []})
    for i, row in enumerate(memory_log[1:]):
        row["said"] = sent_text(case, i)
    return transcript, memory_log
